#!/usr/bin/env python3
"""Coletor de vento a 10 m — Canal Vista da Terra (live Norte e Nordeste).

ICON Global (DWD, U_10M e V_10M, grade icosaédrica) → grade regular 0,5° do Norte/Nordeste + Atlântico tropical.
Independente do coletor de pressão: código, agendamento, cache e ramo próprios. Nenhuma consulta ao Open-Meteo.

Saída (ramo vento-data, sempre só a rodada mais recente):
  latest.json              estado, rodada, grade, horas válidas
  vento/AAAAMMDDHH.json    u e v (m/s × 10, inteiros) por hora válida
  cache/pesos_vento.npz    pesos de interpolação (reaproveitados entre rodadas)
"""
import bz2, json, math, os, time, datetime as dt
import numpy as np
import requests
from scipy.spatial import cKDTree
import eccodes

UTC = dt.timezone.utc
OUT = os.environ.get('VENTO_DATA_DIR', '.')
VERSAO = 'V1'
LAT = np.round(np.arange(13.0, -26.0 - 1e-9, -0.5), 2)
LON = np.round(np.arange(-78.0, -12.0 + 1e-9, 0.5), 2)
HORAS = list(range(0, 25)) + list(range(27, 49, 3))   # margem para atrasos do agendamento do GitHub
ICON_URL = 'https://opendata.dwd.de/weather/nwp/v1/m/icon/p/{VAR}/r/{d}T{hh}%3A00/s/PT{f}H00M.grib2'
S = requests.Session(); S.headers['User-Agent'] = 'VistaDaTerra-vento/1 (GitHub Actions)'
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
            if head:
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


def url(run, f, var):
    return ICON_URL.format(VAR=var.upper(), d=f'{run[:4]}-{run[4:6]}-{run[6:8]}', hh=run[8:10], f=f'{f:03d}')


def desbz(b):
    return bz2.decompress(b) if b[:3] == b'BZh' else b


def valores(raw):
    gid = eccodes.codes_new_from_message(raw)
    try:
        v = eccodes.codes_get_values(gid).astype(np.float64)
        try: uuid = eccodes.codes_get(gid, 'uuidOfHGrid')
        except Exception: uuid = ''
        return v, uuid
    finally:
        eccodes.codes_release(gid)


def xyz(lat, lon):
    la, lo = np.radians(lat), np.radians(lon)
    return np.c_[np.cos(la) * np.cos(lo), np.cos(la) * np.sin(lo), np.sin(la)]


def pesos(run, uuid):
    p = os.path.join(OUT, 'cache', 'pesos_vento.npz')
    if os.path.exists(p):
        z = np.load(p, allow_pickle=False)
        if str(z['uuid']) == uuid and z['idx'].shape[0] == LAT.size * LON.size:
            return z['idx'], z['w']
    cc = {}
    for v in ('clat', 'clon'):
        r = get(url(run, 0, v))
        if r is None: raise RuntimeError('ICON: arquivo fixo ausente: ' + v)
        cc[v], _ = valores(desbz(r.content))
    clat, clon = cc['clat'], cc['clon']
    if np.nanmax(np.abs(clat)) <= math.pi + 1e-6: clat, clon = np.degrees(clat), np.degrees(clon)
    tree = cKDTree(xyz(clat, clon))
    LO2, LA2 = np.meshgrid(LON, LAT)
    d, idx = tree.query(xyz(LA2.ravel(), LO2.ravel()), k=3)
    w = 1.0 / np.maximum(d, 1e-9) ** 2; w /= w.sum(1, keepdims=True)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    np.savez_compressed(p, uuid=np.array(uuid), idx=idx.astype(np.int32), w=w.astype(np.float32))
    log('  pesos recalculados (grade', uuid, ')')
    return idx.astype(np.int32), w.astype(np.float32)


def rodada_disponivel(agora):
    base = agora.replace(minute=0, second=0, microsecond=0, hour=agora.hour // 6 * 6)
    for k in range(0, 5):
        r0 = base - dt.timedelta(hours=6 * k); run = r0.strftime('%Y%m%d%H')
        if get(url(run, 24, 'u_10m'), head=True) is not None and get(url(run, 24, 'v_10m'), head=True) is not None:
            return run
    return None


def main():
    t0 = time.time(); agora = dt.datetime.now(UTC)
    st = jload('latest.json', {})
    run = rodada_disponivel(agora)
    log('ICON disponível:', run)
    if not run:
        log('nenhuma rodada disponível — mantém os dados anteriores'); return 0
    if st.get('rodada') == run and st.get('versao') == VERSAO and len(st.get('horas_validas', [])) >= len(HORAS) - 2:
        log('rodada já publicada — sai sem baixar nada'); return 0
    idx = w = None; horas = []; mb = 0
    os.makedirs(os.path.join(OUT, 'vento'), exist_ok=True)
    for f in HORAS:
        ru, rv = get(url(run, f, 'u_10m')), get(url(run, f, 'v_10m'))
        if ru is None or rv is None: log('  sem f%03d' % f); continue
        mb += len(ru.content) + len(rv.content)
        u, uuid = valores(desbz(ru.content)); v, _ = valores(desbz(rv.content))
        if idx is None: idx, w = pesos(run, uuid or 'sem-uuid')
        ug = (u[idx] * w).sum(1); vg = (v[idx] * w).sum(1)
        valid = dt.datetime.strptime(run, '%Y%m%d%H').replace(tzinfo=UTC) + dt.timedelta(hours=f)
        vs = valid.strftime('%Y-%m-%dT%H:00Z')
        jsave(f"vento/{valid.strftime('%Y%m%d%H')}.json", {
            'modelo': 'ICON Global (DWD)', 'rodada': run, 'passo_h': f, 'valido_utc': vs,
            'nivel': '10 m', 'unidade': 'm/s x 10',
            'u': np.round(ug * 10).astype(int).tolist(), 'v': np.round(vg * 10).astype(int).tolist()})
        horas.append(vs)
    if not horas:
        log('nenhum passo baixado — mantém os dados anteriores'); return 0
    keep = {h[:13].replace('-', '').replace('T', '') + '.json' for h in horas}
    for fn in os.listdir(os.path.join(OUT, 'vento')):
        if fn.endswith('.json') and fn not in keep: os.remove(os.path.join(OUT, 'vento', fn))
    jsave('latest.json', {'versao': VERSAO, 'gerado_utc': agora.strftime('%Y-%m-%dT%H:%MZ'), 'modelo': 'ICON Global (DWD)',
                          'rodada': run, 'nivel': '10 m',
                          'grade': {'lat0': float(LAT[0]), 'lon0': float(LON[0]), 'dlat': -0.5, 'dlon': 0.5, 'ny': int(LAT.size), 'nx': int(LON.size)},
                          'horas_validas': horas, 'mb_baixados': round(mb / 1048576, 1),
                          'duracao_s': round(time.time() - t0, 1), 'log': LOG[-30:]})
    log(f'fim em {time.time() - t0:.1f} s, {len(horas)} horas')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
