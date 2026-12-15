#!/usr/bin/env python3
"""Coletor de temperatura da superfície do mar (TSM) — Canal Vista da Terra (live Norte e Nordeste).

NOAA OISST v2.1 (NCEI, diário, 0,25°) → recorte do Norte/Nordeste + Atlântico tropical.
Independente dos coletores de pressão e de vento. Nenhuma consulta ao Open-Meteo.

Saída (ramo tsm-data):
  latest.json   data de referência, grade e valores (°C × 10, inteiros; null = terra/gelo)
"""
import json, os, time, tempfile, datetime as dt
import numpy as np
import requests
import netCDF4

UTC = dt.timezone.utc
OUT = os.environ.get('TSM_DATA_DIR', '.')
VERSAO = 'V1'
NORTE, SUL, OESTE, LESTE = 13.0, -26.0, -78.0, -12.0
BASE = 'https://www.ncei.noaa.gov/data/sea-surface-temperature-optimum-interpolation/v2.1/access/avhrr/{ym}/oisst-avhrr-v02r01.{ymd}{suf}.nc'
S = requests.Session(); S.headers['User-Agent'] = 'VistaDaTerra-tsm/1 (GitHub Actions)'
LOG = []


def log(*a):
    t = ' '.join(str(x) for x in a); LOG.append(t); print(t, flush=True)


def baixa(dia):
    for suf in ('', '_preliminary'):
        u = BASE.format(ym=dia.strftime('%Y%m'), ymd=dia.strftime('%Y%m%d'), suf=suf)
        for k in range(3):
            try:
                r = S.get(u, timeout=120)
                if r.status_code == 200 and len(r.content) > 100000: return r.content, ('final' if not suf else 'preliminar')
                if r.status_code == 404: break
                log('  HTTP', r.status_code, u.split('/')[-1])
            except Exception as e:
                log('  rede:', str(e)[:160])
            time.sleep(5 * (k + 1))
    return None, None


def main():
    t0 = time.time(); agora = dt.datetime.now(UTC)
    try:
        with open(os.path.join(OUT, 'latest.json')) as f: st = json.load(f)
    except Exception: st = {}
    for k in range(0, 8):
        dia = (agora - dt.timedelta(days=k)).date()
        if st.get('data_ref') == dia.isoformat() and st.get('versao') == VERSAO and st.get('tipo') == 'final':
            log('dado mais recente já publicado:', dia); return 0
        raw, tipo = baixa(dia)
        if raw is None: continue
        if st.get('data_ref') == dia.isoformat() and st.get('tipo') == tipo and st.get('versao') == VERSAO:
            log('sem novidade:', dia, tipo); return 0
        with tempfile.NamedTemporaryFile(suffix='.nc') as tf:
            tf.write(raw); tf.flush()
            ds = netCDF4.Dataset(tf.name)
            lat = np.array(ds['lat'][:]); lon = np.array(ds['lon'][:])
            lon = np.where(lon > 180, lon - 360, lon)
            sst = ds['sst'][0, 0, :, :]
            sst = np.ma.filled(sst.astype(np.float64), np.nan)
            ds.close()
        o = np.argsort(lon); lon = lon[o]; sst = sst[:, o]
        ia = np.where((lat <= NORTE) & (lat >= SUL))[0]; io = np.where((lon >= OESTE) & (lon <= LESTE))[0]
        sub = sst[np.ix_(ia, io)][::-1]          # norte → sul
        la = lat[ia][::-1]; lo = lon[io]
        vals = [None if not np.isfinite(x) else int(round(x * 10)) for x in sub.ravel()]
        out = {'versao': VERSAO, 'produto': 'NOAA OISST v2.1 (NCEI)', 'tipo': tipo, 'data_ref': dia.isoformat(),
               'gerado_utc': agora.strftime('%Y-%m-%dT%H:%MZ'), 'unidade': '°C x 10',
               'grade': {'lat0': float(la[0]), 'lon0': float(lo[0]), 'dlat': -0.25, 'dlon': 0.25, 'ny': int(la.size), 'nx': int(lo.size)},
               'sst': vals, 'duracao_s': round(time.time() - t0, 1), 'log': LOG[-20:]}
        with open(os.path.join(OUT, 'latest.json'), 'w') as f: json.dump(out, f, separators=(',', ':'))
        v = sub[np.isfinite(sub)]
        log(f'publicado {dia} ({tipo}) — {la.size}×{lo.size} pontos, TSM {v.min():.1f} a {v.max():.1f} °C')
        return 0
    log('nenhum arquivo OISST encontrado nos últimos 8 dias — mantém o anterior'); return 0


if __name__ == '__main__':
    raise SystemExit(main())
