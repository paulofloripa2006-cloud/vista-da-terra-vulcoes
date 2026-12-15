#!/usr/bin/env python3
"""Coletor de pressão ao nível do mar — Canal Vista da Terra (Fase 0, só teste).

ICON Global (DWD, PMSL, grade icosaédrica) → grade regular 0,25° da América do Sul → isóbaras de 4 hPa + centros A/B.
GFS 0,25° (NOAA/NOMADS, PRMSL) como reserva/comparação. Nenhuma consulta ao Open-Meteo.

Saída (branch pressao-data, sempre só a rodada mais recente — sem crescer o histórico):
  latest.json            estado, modelo, rodada, latência medida, lista de horas válidas
  icon/AAAAMMDDHH.json   isóbaras e centros por hora válida (ICON)
  gfs/AAAAMMDDHH.json    idem (GFS, reserva)
  comparacao.json        ICON × GFS e ICON 0,25° × grade grossa (~4°, como a das lives atuais)
  latencias.json         histórico das latências medidas (últimas 120 rodadas)
  preview.png            figura de conferência (ICON, hora válida mais próxima de agora)
  cache/pesos_icon.npz   pesos de interpolação (reaproveitados entre rodadas)
"""
import bz2, io, json, math, os, sys, time, datetime as dt
import numpy as np
import requests
from scipy.spatial import cKDTree
from scipy.ndimage import maximum_filter, minimum_filter, gaussian_filter
import eccodes

UTC = dt.timezone.utc
OUT = os.environ.get('PRESSAO_DATA_DIR', '.')
# grade de destino (América do Sul + oceanos vizinhos), 0,25°
LAT = np.round(np.arange(16.0, -61.0 - 1e-9, -0.25), 2)
LON = np.round(np.arange(-100.0, -20.0 + 1e-9, 0.25), 2)
NIVEIS = list(range(960, 1052, 4))
HORAS = list(range(0, 13))            # passos baixados por rodada (f000–f012)
ICON_URL = 'https://opendata.dwd.de/weather/nwp/icon/grib/{hh}/{var}/icon_global_icosahedral_{tipo}_{run}_{f}_{VAR}.grib2.bz2'
GFS_URL = ('https://nomads.ncep.noaa.gov/cgi-bin/filter_gfs_0p25_1hr.pl?dir=%2Fgfs.{d}%2F{hh}%2Fatmos&file=gfs.t{hh}z.pgrb2.0p25.f{f:03d}'
           '&var_PRMSL=on&lev_mean_sea_level=on&subregion=&toplat=17&leftlon=259&rightlon=341&bottomlat=-62')
S = requests.Session(); S.headers['User-Agent'] = 'VistaDaTerra-pressao/0.1 (GitHub Actions; contato via repositorio)'
LOG = []


def log(*a):
    t = ' '.join(str(x) for x in a); LOG.append(t); print(t, flush=True)


def jload(p, d):
    try:
        with open(os.path.join(OUT, p)) as f: return json.load(f)
    except Exception: return d


def jsave(p, o):
    q = os.path.join(OUT, p); os.makedirs(os.path.dirname(q) or '.', exist_ok=True)
    with open(q, 'w') as f: json.dump(o, f, ensure_ascii=False, separators=(',', ':'))


def get(url, tries=3, head=False):
    for k in range(tries):
        try:
            if head:  # alguns servidores recusam HEAD: pede só o 1º byte
                r = S.get(url, timeout=60, headers={'Range': 'bytes=0-0'}, stream=True); r.close()
                if r.status_code in (200, 206): return r
            else:
                r = S.get(url, timeout=120)
                if r.status_code == 200: return r
            if r.status_code == 404: return None
            log('  HTTP', r.status_code, url.split('/')[-1][:90])
        except Exception as e:
            log('  rede:', str(e)[:160])
        time.sleep(5 * (k + 1))
    return None


def grib_values(raw):
    gid = eccodes.codes_new_from_message(raw)
    try:
        v = eccodes.codes_get_values(gid).astype(np.float64)
        info = {k: eccodes.codes_get(gid, k) for k in ('dataDate', 'dataTime', 'step')}
        try: info['uuid'] = eccodes.codes_get(gid, 'uuidOfHGrid')
        except Exception: info['uuid'] = ''
        try:
            info['lats'] = eccodes.codes_get_array(gid, 'latitudes'); info['lons'] = eccodes.codes_get_array(gid, 'longitudes')
        except Exception: pass
        return v, info
    finally:
        eccodes.codes_release(gid)


def xyz(lat, lon):
    la, lo = np.radians(lat), np.radians(lon)
    return np.c_[np.cos(la) * np.cos(lo), np.cos(la) * np.sin(lo), np.sin(la)]


# ---------------- ICON ----------------
def icon_url(run, f, var='pmsl', tipo='single-level'):
    return ICON_URL.format(hh=run[8:10], var=var, tipo=tipo, run=run, f=f'{f:03d}', VAR=var.upper())


def icon_pesos(run, uuid):
    """Pesos IDW (3 vizinhos mais próximos) da grade icosaédrica para a grade regular. Reaproveitados enquanto a grade não mudar."""
    p = os.path.join(OUT, 'cache', 'pesos_icon.npz')
    if os.path.exists(p):
        z = np.load(p, allow_pickle=False)
        if str(z['uuid']) == uuid and z['idx'].shape[0] == LAT.size * LON.size:
            return z['idx'], z['w'], z['hsurf'], False
    t0 = time.time()
    cc = {}
    for v in ('clat', 'clon', 'hsurf'):
        r = get(icon_url(run, 0, v, 'time-invariant').replace('_000_', '_'))
        if r is None: raise RuntimeError('ICON: arquivo fixo ausente: ' + v)
        cc[v], _ = grib_values(bz2.decompress(r.content))
    # CLAT/CLON vêm em graus (ou radianos em versões antigas)
    clat, clon = cc['clat'], cc['clon']
    if np.nanmax(np.abs(clat)) <= math.pi + 1e-6: clat, clon = np.degrees(clat), np.degrees(clon)
    tree = cKDTree(xyz(clat, clon))
    LO2, LA2 = np.meshgrid(LON, LAT)
    d, idx = tree.query(xyz(LA2.ravel(), LO2.ravel()), k=3)
    w = 1.0 / np.maximum(d, 1e-9) ** 2; w /= w.sum(1, keepdims=True)
    hs = (cc['hsurf'][idx] * w).sum(1).reshape(LAT.size, LON.size)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    np.savez_compressed(p, uuid=np.array(uuid), idx=idx.astype(np.int32), w=w.astype(np.float32), hsurf=hs.astype(np.float32))
    log(f'  pesos ICON calculados em {time.time() - t0:.1f} s (grade {uuid})')
    return idx.astype(np.int32), w.astype(np.float32), hs.astype(np.float32), True


# ---------------- GFS ----------------
def gfs_campo(run, f):
    r = get(GFS_URL.format(d=run[:8], hh=run[8:10], f=f))
    if r is None or len(r.content) < 1000: return None, 0
    v, info = grib_values(r.content)
    la, lo = info['lats'], info['lons']; lo = np.where(lo > 180, lo - 360, lo)
    ula, ulo = np.unique(la)[::-1], np.unique(lo)
    g = v.reshape(ula.size, ulo.size) / 100.0
    ia = np.searchsorted(-ula, -LAT); io_ = np.searchsorted(ulo, LON)
    return g[np.ix_(np.clip(ia, 0, ula.size - 1), np.clip(io_, 0, ulo.size - 1))], len(r.content)


# ---------------- produtos ----------------
def andes_suave(p, hs):
    """Pressão reduzida ao nível do mar é ruidosa sobre terreno alto: suavização leve SÓ onde a altitude > 1500 m (transição até 2500 m)."""
    if hs is None: return p
    a = np.clip((hs - 1500.0) / 1000.0, 0, 1)
    return p * (1 - a) + gaussian_filter(p, 1.5) * a


def isobaras(p, hs):
    import matplotlib; matplotlib.use('Agg'); import matplotlib.pyplot as plt
    fig = plt.figure(); cs = plt.contour(LON, LAT, p, levels=NIVEIS); plt.close(fig)
    out = []
    for lev, segs in zip(cs.levels, cs.allsegs):
        L = []
        for sg in segs:
            if len(sg) < 4: continue
            L.append([[round(float(x), 2), round(float(y), 2)] for x, y in sg])
        if L: out.append({'hpa': int(lev), 'linhas': L})
    return out


def centros(p, hs, raio_cel=16, prom=2.0, anel=32):
    """Extremos locais numa janela de ~8° (raio 4°), com proeminência ≥ 2 hPa sobre a borda de um quadro de ~16° (altas são largas); fora de terreno > 1500 m."""
    out = []
    for tipo, filt, sgn in (('A', maximum_filter, 1), ('B', minimum_filter, -1)):
        ext = filt(p, size=2 * raio_cel + 1, mode='nearest') == p
        for i, j in zip(*np.nonzero(ext)):
            if i < 2 or j < 2 or i > LAT.size - 3 or j > LON.size - 3: continue
            if hs is not None and hs[i, j] > 1500: continue
            i0, i1, j0, j1 = max(0, i - anel), min(LAT.size, i + anel + 1), max(0, j - anel), min(LON.size, j + anel + 1)  # anel de ~8°: altas são largas
            bloco = p[i0:i1, j0:j1]; borda = np.r_[bloco[0], bloco[-1], bloco[:, 0], bloco[:, -1]]
            if sgn * (p[i, j] - borda.mean()) < prom: continue
            out.append({'tipo': tipo, 'lat': float(LAT[i]), 'lon': float(LON[j]), 'hpa': round(float(p[i, j]), 1)})
    # um centro por sistema: remove repetidos a < 3°
    final = []
    for c in sorted(out, key=lambda c: -abs(c['hpa'] - 1013)):
        if not any(c['tipo'] == q['tipo'] and abs(c['lat'] - q['lat']) < 3 and abs(c['lon'] - q['lon']) < 3 for q in final): final.append(c)
    return final


def grossa(p):
    """Amostra a grade 0,25° nos pontos da grade grossa usada hoje pelas lives (25×31 pontos, 68°S–30°N, 125°W–10°E)."""
    la = np.linspace(30, -68, 25); lo = np.linspace(-125, 10, 31)
    ok_la = (la <= LAT[0]) & (la >= LAT[-1]); ok_lo = (lo >= LON[0]) & (lo <= LON[-1])
    la, lo = la[ok_la], lo[ok_lo]
    ia = np.abs(LAT[:, None] - la[None]).argmin(0); io_ = np.abs(LON[:, None] - lo[None]).argmin(0)
    g = p[np.ix_(ia, io_)]
    res = []
    for tipo, filt, sgn in (('A', maximum_filter, 1), ('B', minimum_filter, -1)):
        ext = filt(g, size=3, mode='nearest') == g
        for i, j in zip(*np.nonzero(ext)):
            if 0 < i < g.shape[0] - 1 and 0 < j < g.shape[1] - 1 and sgn * (g[i, j] - np.r_[g[i-1, j-1:j+2], g[i+1, j-1:j+2], g[i, j-1], g[i, j+1]].mean()) >= 1:
                res.append({'tipo': tipo, 'lat': float(la[i]), 'lon': float(lo[j]), 'hpa': round(float(g[i, j]), 1)})
    return res


def dist_km(a, b):
    la1, lo1, la2, lo2 = map(math.radians, (a['lat'], a['lon'], b['lat'], b['lon']))
    return 6371 * math.acos(max(-1, min(1, math.sin(la1) * math.sin(la2) + math.cos(la1) * math.cos(la2) * math.cos(lo1 - lo2))))


def pareia(c1, c2, lim=1000):
    pares = []
    for a in c1:
        cand = [b for b in c2 if b['tipo'] == a['tipo']]
        if not cand: continue
        b = min(cand, key=lambda b: dist_km(a, b)); d = dist_km(a, b)
        if d <= lim: pares.append({'tipo': a['tipo'], 'dist_km': round(d), 'dif_hpa': round(a['hpa'] - b['hpa'], 1), 'a': a, 'b': b})
    return pares


def produto(p, hs, modelo, run, f, extra):
    valid = dt.datetime.strptime(run, '%Y%m%d%H').replace(tzinfo=UTC) + dt.timedelta(hours=f)
    ps = andes_suave(p, hs)
    return {'modelo': modelo, 'rodada': run, 'passo_h': f, 'valido_utc': valid.strftime('%Y-%m-%dT%H:00Z'),
            'gerado_utc': dt.datetime.now(UTC).strftime('%Y-%m-%dT%H:%MZ'), 'intervalo_hpa': 4,
            'centros': centros(ps, hs), 'isobaras': isobaras(ps, hs), **extra}, ps


def rodada_disponivel(modelo, agora):
    """Rodada mais recente cujo passo f012 já existe (HEAD). Mede a latência pelo Last-Modified do f000."""
    base = agora.replace(minute=0, second=0, microsecond=0, hour=agora.hour // 6 * 6)
    for k in range(0, 5):
        r0 = base - dt.timedelta(hours=6 * k); run = r0.strftime('%Y%m%d%H')
        if modelo == 'icon':
            h12 = get(icon_url(run, HORAS[-1]), head=True); h0 = get(icon_url(run, 0), head=True) if h12 else None
        else:
            u = f'https://nomads.ncep.noaa.gov/pub/data/nccf/com/gfs/prod/gfs.{run[:8]}/{run[8:]}/atmos/gfs.t{run[8:]}z.pgrb2.0p25.f{HORAS[-1]:03d}'
            h12 = get(u, head=True); h0 = get(u[:-3] + '000', head=True) if h12 else None
        if h12 is not None:
            lat = None
            try:
                lm = dt.datetime.strptime(h0.headers['Last-Modified'], '%a, %d %b %Y %H:%M:%S GMT').replace(tzinfo=UTC)
                lm12 = dt.datetime.strptime(h12.headers['Last-Modified'], '%a, %d %b %Y %H:%M:%S GMT').replace(tzinfo=UTC)
                lat = {'f000_min': round((lm - r0).total_seconds() / 60), 'f012_min': round((lm12 - r0).total_seconds() / 60)}
            except Exception: pass
            return run, lat
    return None, None


def main():
    t0 = time.time(); agora = dt.datetime.now(UTC)
    st = jload('latest.json', {}); lats = jload('latencias.json', [])
    run_i, lat_i = rodada_disponivel('icon', agora); run_g, lat_g = rodada_disponivel('gfs', agora); vis_i, vis_g = run_i, run_g
    log('ICON disponível:', run_i, lat_i, '| GFS disponível:', run_g, lat_g)
    if not run_i:  # diagnóstico: mostra os nomes reais no servidor da DWD
        try:
            import re
            B = 'https://opendata.dwd.de/weather/nwp/v1/m/icon/p/'
            for u in (B + 'PMSL/', B + 'CLAT/', B + 'HSURF/'):
                r = S.get(u, timeout=60); hs_ = re.findall(r'href="([^"]+)"', r.text); log('  DWD', u[44:], 'HTTP', r.status_code, hs_[:12])
                for sub in [h for h in hs_ if h.endswith('/') and h != '../'][-1:]:
                    r2 = S.get(u + sub, timeout=60); h2 = re.findall(r'href="([^"]+)"', r2.text); log('   ', sub, 'HTTP', r2.status_code, h2[:8], h2[-3:])
                    for sub2 in [h for h in h2 if h.endswith('/') and h != '../'][-1:]:
                        r3 = S.get(u + sub + sub2, timeout=60); h3 = re.findall(r'href="([^"]+)"', r3.text); log('     ', sub2, 'HTTP', r3.status_code, len(h3), h3[:6], h3[-3:])
            for u in ():
                r = S.get(u, timeout=60); log('  DWD', u[27:], 'HTTP', r.status_code, re.findall(r'href="([^"]+)"', r.text)[:40])
            for hh in ('18',):
                r = S.get(f'https://opendata.dwd.de/weather/nwp/icon/grib/{hh}/pmsl/', timeout=60)
                nomes = re.findall(r'href="([^"]+\.bz2)"', r.text)
                log(f'  DWD {hh}/pmsl HTTP {r.status_code}: {len(nomes)} arquivos;', nomes[:2], nomes[-1:] if nomes else '')
        except Exception as e: log('  DWD listagem:', str(e)[:160])
    if run_i and st.get('icon', {}).get('rodada') == run_i and len(st['icon'].get('horas_validas', [])) == len(HORAS): run_i = None
    if run_g and st.get('gfs', {}).get('rodada') == run_g and len(st['gfs'].get('horas_validas', [])) == len(HORAS): run_g = None
    if not run_i and not run_g:
        log('nada novo — sai sem baixar nada'); return 0
    novo = {'gerado_utc': agora.strftime('%Y-%m-%dT%H:%MZ'), 'fase': '0 (teste; nenhuma live lê este arquivo)', 'grade': '0,25° 16N–61S / 100W–20W'}
    comp = {'icon_x_gfs': [], 'icon_x_grossa': []}
    campos_icon = {}
    # ---- ICON ----
    if run_i:
        os.makedirs(os.path.join(OUT, 'icon'), exist_ok=True)
        bytes_tot = 0; uuid = ''; idx = w = hs = None; recalc = False; horas = []
        for f in HORAS:
            r = get(icon_url(run_i, f))
            if r is None: log('  ICON sem f%03d' % f); continue
            bytes_tot += len(r.content)
            v, info = grib_values(bz2.decompress(r.content))
            if idx is None:
                uuid = info.get('uuid') or 'sem-uuid'; idx, w, hs, recalc = icon_pesos(run_i, uuid)
            p = (v[idx] * w).sum(1).reshape(LAT.size, LON.size) / 100.0
            prod, ps = produto(p, hs, 'ICON Global (DWD)', run_i, f, {'interpolacao': 'IDW 3 vizinhos da grade icosaédrica (~13 km)'})
            jsave(f"icon/{prod['valido_utc'][:13].replace('-', '').replace('T', '')}.json", prod)
            campos_icon[f] = (ps, prod); horas.append(prod['valido_utc'])
        novo['icon'] = {'rodada': run_i, 'latencia': lat_i, 'horas_validas': horas, 'mb_baixados': round(bytes_tot / 1048576, 1),
                        'pesos': 'recalculados' if recalc else 'reaproveitados', 'grade_uuid': uuid}
        for f, (ps, prod) in campos_icon.items():
            comp['icon_x_grossa'].append({'valido_utc': prod['valido_utc'], 'pares': pareia(prod['centros'], grossa(ps))})
    elif st.get('icon'): novo['icon'] = st['icon']
    # ---- GFS (reserva + comparação) ----
    if run_g:
        os.makedirs(os.path.join(OUT, 'gfs'), exist_ok=True)
        bytes_tot = 0; horas = []
        for f in HORAS:
            g, nb = gfs_campo(run_g, f)
            if g is None: log('  GFS sem f%03d' % f); continue
            bytes_tot += nb
            prod, ps = produto(g, None, 'GFS 0,25° (NOAA)', run_g, f, {'interpolacao': 'grade nativa 0,25°'})
            jsave(f"gfs/{prod['valido_utc'][:13].replace('-', '').replace('T', '')}.json", prod); horas.append(prod['valido_utc'])
            for fi, (psi, pi) in campos_icon.items():
                if pi['valido_utc'] == prod['valido_utc']:
                    d = psi - ps; m = np.isfinite(d)
                    comp['icon_x_gfs'].append({'valido_utc': prod['valido_utc'], 'dif_media_hpa': round(float(d[m].mean()), 2),
                                               'rms_hpa': round(float(np.sqrt((d[m] ** 2).mean())), 2), 'pares': pareia(pi['centros'], prod['centros'])})
        novo['gfs'] = {'rodada': run_g, 'latencia': lat_g, 'horas_validas': horas, 'mb_baixados': round(bytes_tot / 1048576, 2)}
    elif st.get('gfs'): novo['gfs'] = st['gfs']
    # ---- registros ----
    for m, run, lat in (('icon', vis_i, lat_i), ('gfs', vis_g, lat_g)):
        if run and lat and not any(x['modelo'] == m and x['rodada'] == run for x in lats):
            lats.append({'modelo': m, 'rodada': run, **lat, 'visto_utc': agora.strftime('%Y-%m-%dT%H:%MZ')})
    lats = lats[-120:]
    jsave('latencias.json', lats)
    if comp['icon_x_gfs'] or comp['icon_x_grossa']: jsave('comparacao.json', comp)
    # só a rodada atual de cada modelo fica no branch
    for m in ('icon', 'gfs'):
        keep = {h[:13].replace('-', '').replace('T', '') + '.json' for h in novo.get(m, {}).get('horas_validas', [])}
        d = os.path.join(OUT, m)
        if os.path.isdir(d) and keep:
            for fn in os.listdir(d):
                if fn.endswith('.json') and fn not in keep: os.remove(os.path.join(d, fn))
    novo['duracao_s'] = round(time.time() - t0, 1); novo['log'] = LOG[-40:]
    jsave('latest.json', novo)
    # ---- figura de conferência ----
    try:
        if campos_icon:
            import matplotlib; matplotlib.use('Agg'); import matplotlib.pyplot as plt
            alvo = min(campos_icon, key=lambda f: abs((dt.datetime.strptime(run_i, '%Y%m%d%H').replace(tzinfo=UTC) + dt.timedelta(hours=f) - agora).total_seconds()))
            ps, prod = campos_icon[alvo]
            fig, ax = plt.subplots(figsize=(9, 9), dpi=90)
            if hs is not None: ax.contourf(LON, LAT, hs, levels=[-500, 0.5, 500, 1500, 3000, 7000], colors=['#cfe3f5', '#e8e2c8', '#d8c9a0', '#b9a37a', '#8f7a5a'])
            cs = ax.contour(LON, LAT, ps, levels=NIVEIS, colors='k', linewidths=.7); ax.clabel(cs, fmt='%d', fontsize=7)
            for c in prod['centros']: ax.text(c['lon'], c['lat'], c['tipo'] + '\n%.0f' % c['hpa'], color='b' if c['tipo'] == 'A' else 'r', ha='center', va='center', fontsize=11, weight='bold')
            ax.set_title(f"ICON (DWD) rodada {run_i[8:]}Z {run_i[6:8]}/{run_i[4:6]} • válido {prod['valido_utc']} • teste Fase 0", fontsize=10)
            ax.set_aspect(1 / math.cos(math.radians(22))); fig.tight_layout(); fig.savefig(os.path.join(OUT, 'preview.png')); plt.close(fig)
    except Exception as e:
        log('  figura:', e)
    log(f'fim em {time.time() - t0:.1f} s')
    return 0


if __name__ == '__main__':
    sys.exit(main())
