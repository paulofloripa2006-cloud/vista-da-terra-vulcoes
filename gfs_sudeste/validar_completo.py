#!/usr/bin/env python3
"""Validação pontual autorizada pelo Paulo (16/12/2026): 4 consultas ao Open-Meteo, uma por ponto,
com as 42 variáveis da K1, comparadas à grade GFS pública publicada (mesma hora válida). Nunca roda no agendamento."""
import json,sys,datetime as dt,requests
from pathlib import Path
PONTOS=[('São Paulo',-23.5,-46.5),('Ribeirão Preto',-21,-48),('Belo Horizonte',-20,-44),('Campos dos Goytacazes',-22,-41.5)]
LV=[850,700,650,600,550,500,450,400,350,300,250]
VARS=['freezing_level_height','cape','lifted_index','wind_speed_850hPa','wind_direction_850hPa','wind_speed_500hPa','wind_direction_500hPa','vertical_velocity_700hPa','vertical_velocity_500hPa']+[f'{n}_{p}hPa' for p in LV for n in ('temperature','geopotential_height','relative_humidity')]
assert len(VARS)==42
if '--autorizar-consulta' not in sys.argv:sys.exit('exige --autorizar-consulta')
base=Path(sys.argv[1]);m=json.loads((base/'manifest.json').read_text());now=dt.datetime.now(dt.timezone.utc)
P=lambda t:dt.datetime.fromisoformat(t.replace('Z','+00:00'))
h=min(m['hours'],key=lambda h:abs((P(h['valid'])-now).total_seconds()));g=json.loads((base/h['file']).read_text())
out={'ciclo_noaa':g['cycle'],'valido':g['valid'],'fonte':g['source'],'pontos':[]}
for nome,lat,lon in PONTOS:
    i=round((lat-g['south'])/g['step'])*g['nx']+round((lon-g['west'])/g['step'])
    r=requests.get('https://api.open-meteo.com/v1/gfs',params={'latitude':lat,'longitude':lon,'hourly':','.join(VARS),'models':'gfs_seamless','forecast_hours':4,'past_hours':3,'timezone':'GMT','wind_speed_unit':'kmh'},timeout=40);r.raise_for_status();j=r.json()
    k=j['hourly']['time'].index(g['valid'][:16])
    out['pontos'].append({'nome':nome,'lat':lat,'lon':lon,'om_lat':j.get('latitude'),'om_lon':j.get('longitude'),'om_elev':j.get('elevation'),
        'gfs':{v:g['fields'][v][i] for v in VARS},'om':{v:j['hourly'][v][k] for v in VARS}})
print(json.dumps(out,ensure_ascii=False))
