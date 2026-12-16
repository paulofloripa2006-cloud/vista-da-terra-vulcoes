#!/usr/bin/env python3
"""Explicit one-off comparison. Never called by the live or scheduled collector."""
import argparse,csv,json,datetime as dt
from pathlib import Path
import requests
from coletor_gfs import UTC
POINTS=[('São Paulo',-23.5,-46.5),('Ribeirão Preto',-21,-48),('Belo Horizonte',-20,-44),('Campos dos Goytacazes',-22,-41.5)]
FIELDS=['cape','lifted_index','freezing_level_height','vertical_velocity_700hPa','vertical_velocity_500hPa','relative_humidity_850hPa','relative_humidity_700hPa','relative_humidity_500hPa']
def main():
 p=argparse.ArgumentParser();p.add_argument('--dados',default='dados');p.add_argument('--saida',default='comparacao.csv');p.add_argument('--autorizar-consulta',action='store_true');a=p.parse_args()
 if not a.autorizar_consulta:p.error('Consulta pontual ao Open-Meteo exige --autorizar-consulta')
 base=Path(a.dados);m=json.loads((base/'manifest.json').read_text());now=dt.datetime.now(UTC);parse=lambda t:dt.datetime.fromisoformat(t.replace('Z','+00:00'));h=min(m['hours'],key=lambda h:abs((parse(h['valid'])-now).total_seconds()));g=json.loads((base/h['file']).read_text());assert g['cycle']==m['cycle'] and g['valid']==h['valid']
 if abs((parse(g['valid'])-now).total_seconds())>1860:raise ValueError('Sem grade válida para comparação ao vivo')
 rows=[]
 for name,lat,lon in POINTS:
  i=round((lat-g['south'])/g['step'])*g['nx']+round((lon-g['west'])/g['step'])
  r=requests.get('https://api.open-meteo.com/v1/gfs',params={'latitude':lat,'longitude':lon,'hourly':','.join(FIELDS),'models':'gfs_seamless','forecast_hours':4,'past_hours':3,'timezone':'GMT','wind_speed_unit':'kmh'},timeout=40);r.raise_for_status();j=r.json();hour=j['hourly'];target=g['valid'][:16];idx=hour['time'].index(target)
  for f in FIELDS:
   x=g['fields'][f][i];y=hour[f][idx];rows.append([name,lat,lon,j.get('latitude'),j.get('longitude'),g['cycle'],g['valid'],f,j.get('hourly_units',{}).get(f),x,y,None if x is None or y is None else round(x-y,5)])
 with open(a.saida,'w',newline='',encoding='utf-8-sig') as f:
  w=csv.writer(f,delimiter=';');w.writerow(['local_referencia','lat_grade','lon_grade','lat_open_meteo','lon_open_meteo','rodada_noaa','hora_valida','variavel','unidade_open_meteo','gfs_noaa','open_meteo','diferenca']);w.writerows(rows)
 print('Amostra gerada. Rodada Open-Meteo não informada: comparação não prova igualdade de rodada. Omega bruto não é comparável diretamente a w.')
if __name__=='__main__':main()
