#!/usr/bin/env python3
"""GFS public regional collector. Run outside the browser. No private APIs."""
import argparse, datetime as dt, json, os, tempfile, time, re, shutil
from pathlib import Path
import numpy as np
import requests

LEVELS=[850,700,650,600,550,500,450,400,350,300,250]
SOUTH,NORTH,WEST,EAST=-36.,-11.5,-64.,-31.5
STEP=.5; NX=66; NY=50
MAX_FHR=24
NOMADS='https://nomads.ncep.noaa.gov/cgi-bin/filter_gfs_0p25.pl'
AWS='https://noaa-gfs-bdp-pds.s3.amazonaws.com/'
UTC=dt.timezone.utc
# Exact GRIB2 discipline/category/number and fixed-surface type, pressure in hPa.
PARAM={'TMP':(0,0,0),'HGT':(0,3,5),'RH':(0,1,1),'UGRD':(0,2,2),'VGRD':(0,2,3),'VVEL':(0,2,8),'CAPE':(0,7,6),'LFTX':(0,7,10)}
REQUIRED={(v,f'{p} mb') for v in ('TMP','HGT','RH') for p in LEVELS}|{(v,f'{p} mb') for v in ('UGRD','VGRD') for p in (850,500)}|{('VVEL',f'{p} mb') for p in (700,500)}|{('CAPE','surface'),('LFTX','surface'),('HGT','0C isotherm')}
S=requests.Session(); S.headers['User-Agent']='VistaDaTerra-GranizoSulSudeste-V10/1.0 (regional scientific prototype)'

def iso(x): return x.astimezone(UTC).isoformat(timespec='seconds').replace('+00:00','Z')
def latest(now):
    t=now-dt.timedelta(hours=5);return t.replace(hour=t.hour//6*6,minute=0,second=0,microsecond=0)
def names(c,h):
    day=c.strftime('%Y%m%d');hh=c.strftime('%H');return f'gfs.{day}/{hh}/atmos',f'gfs.t{hh}z.pgrb2.0p25.f{h:03d}'
def request(url,**kw):
    r=S.get(url,timeout=(20,150),**kw);r.raise_for_status();return r

def nomads(c,h):
    folder,name=names(c,h)
    p={'dir':'/'+folder,'file':name,'subregion':'','leftlon':WEST,'rightlon':EAST,'toplat':NORTH,'bottomlat':SOUTH}
    p.update({'var_'+v:'on' for v,_ in REQUIRED})
    p.update({'lev_'+l.replace(' ','_'):'on' for _,l in REQUIRED})
    r=request(NOMADS,params=p)
    if not r.content.startswith(b'GRIB'): raise ValueError('NOMADS não retornou GRIB2')
    return r.content

def aws_ranges(c,h):
    folder,name=names(c,h);url=AWS+folder+'/'+name
    index=request(url+'.idx').text.splitlines();entries=[]
    for row in index:
        a=row.split(':')
        if len(a)>=6 and a[1].isdigit():entries.append((int(a[1]),a[3],a[4]))
    chosen={};chunks=[]
    for i,(start,v,l) in enumerate(entries):
        if (v,l) not in REQUIRED:continue
        if (v,l) in chosen:raise ValueError(f'AWS campo duplicado {v} {l}')
        end=entries[i+1][0]-1 if i+1<len(entries) else None
        if end is None:raise ValueError('Último registro sem limite de bytes')
        chosen[v,l]=(start,end)
    if REQUIRED-set(chosen):raise ValueError('AWS campos ausentes: '+str(REQUIRED-set(chosen)))
    for start,end in sorted(chosen.values()):
        r=request(url,headers={'Range':f'bytes={start}-{end}'})
        if r.status_code!=206 or len(r.content)!=end-start+1 or not r.content.startswith(b'GRIB'):raise ValueError('AWS intervalo GRIB inválido')
        chunks.append(r.content)
    return b''.join(chunks)

def decode(blob,c,h):
    import eccodes as ec
    target_lat=np.repeat(np.arange(SOUTH,NORTH+.01,STEP),NX)
    target_lon=np.tile(np.arange(WEST,EAST+.01,STEP),NY)
    inv={v:k for k,v in PARAM.items()};inv[(0,7,192)]='LFTX'  # NCEP codifica LFTX (surface lifted index) como 0/7/192 (tabela local); 4LFTX é 0/7/193 e não entra
    out={}
    with tempfile.TemporaryFile() as f:
        f.write(blob);f.seek(0)
        while (g:=ec.codes_grib_new_from_file(f)) is not None:
            try:
                get=lambda k:ec.codes_get(g,k)
                var=inv.get(tuple(int(get(k)) for k in ('discipline','parameterCategory','parameterNumber')))
                if var is None:continue
                typ=ec.codes_get_long(g,'typeOfFirstFixedSurface')
                lev=f'{int(get("level"))} mb' if typ==100 else 'surface' if typ==1 else '0C isotherm' if typ==4 else None
                key=(var,lev)
                if key not in REQUIRED:continue
                if key in out:raise ValueError(f'Duplicata {key}')
                if int(get('dataDate'))!=int(c.strftime('%Y%m%d')) or int(get('dataTime'))!=c.hour*100:raise ValueError('Rodada inconsistente')
                valid=c+dt.timedelta(hours=h)
                if int(get('validityDate'))!=int(valid.strftime('%Y%m%d')) or int(get('validityTime'))!=valid.hour*100:raise ValueError('Hora válida inconsistente')
                # Exact native grid sampling; verify coordinates, not GRIB scan order.
                a=np.asarray(ec.codes_get_array(g,'latitudes'));b=(np.asarray(ec.codes_get_array(g,'longitudes'))+180)%360-180
                vals=np.asarray(ec.codes_get_values(g),dtype=float)
                ii=np.rint((a-SOUTH)/STEP).astype(int);jj=np.rint((b-WEST)/STEP).astype(int)
                ok=(ii>=0)&(ii<NY)&(jj>=0)&(jj<NX)&(np.abs(a-(SOUTH+ii*STEP))<1e-5)&(np.abs(b-(WEST+jj*STEP))<1e-5)
                ind=ii[ok]*NX+jj[ok]
                if len(ind)!=NX*NY or len(np.unique(ind))!=NX*NY:raise ValueError(f'Grade incompleta {key}: {len(ind)}')
                arr=np.full(NX*NY,np.nan);arr[ind]=vals[ok]
                arr[(np.abs(arr)>1e19)|(~np.isfinite(arr))]=np.nan
                if int(get('bitmapPresent')):
                    bm=np.asarray(ec.codes_get_array(g,'bitmap'));arr[ind[bm[ok]==0]]=np.nan
                out[key]=arr
            finally:ec.codes_release(g)
    missing=REQUIRED-set(out)
    if missing:raise ValueError('GRIB sem campos '+str(missing))
    return out

def precision(n):
    if n.startswith(("temperature_","wind_speed_")) or n=="lifted_index":return 1
    if n.startswith("vertical_velocity_"):return 2
    return 0

def convert(d):
    fields={}
    for p in LEVELS:
        for v,n in [('TMP','temperature'),('HGT','geopotential_height'),('RH','relative_humidity')]:
            x=d[v,f'{p} mb'];fields[f'{n}_{p}hPa']=x-273.15 if v=='TMP' else x
    for p in (850,500):
        u,v=d['UGRD',f'{p} mb'],d['VGRD',f'{p} mb']
        fields[f'wind_speed_{p}hPa']=np.hypot(u,v)*3.6
        fields[f'wind_direction_{p}hPa']=(np.degrees(np.arctan2(-u,-v))+360)%360
    for p in (700,500):
        fields[f'vertical_velocity_{p}hPa']=-d['VVEL',f'{p} mb']*287.05*d['TMP',f'{p} mb']/(p*100*9.80665)
    fields.update(cape=d['CAPE','surface'],lifted_index=d['LFTX','surface'],freezing_level_height=d['HGT','0C isotherm'])
    assert len(fields)==42
    # Float values are rounded only for transport; missing data are JSON null, never zero.
    for n,v in fields.items():
        if v.shape!=(NX*NY,) or not np.isfinite(v).any():raise ValueError('Campo vazio: '+n)
    return {n:[round(float(x),precision(n)) if np.isfinite(x) else None for x in v] for n,v in fields.items()}

def get_hour(c,h):
    errors=[]
    for fn,src in [(nomads,'NOMADS'),(aws_ranges,'AWS')]:
        try:return convert(decode(fn(c,h),c,h)),src
        except Exception as e:errors.append(f'{src}: {e}');print(errors[-1],flush=True)
    raise RuntimeError('; '.join(errors))

def dump(p,o):p.write_text(json.dumps(o,ensure_ascii=False,separators=(',',':'),allow_nan=False),encoding='utf-8')
def collect(c,out):
    out=Path(out);out.parent.mkdir(parents=True,exist_ok=True)
    # All 25 hours validated before replacing files. Browser rejects inconsistent cycle metadata.
    with tempfile.TemporaryDirectory(dir=out.parent) as td:
        td=Path(td);hours=[]
        for h in range(MAX_FHR+1):
            print('Rodada',iso(c),'hora',h,flush=True)
            fields,source=get_hour(c,h);valid=iso(c+dt.timedelta(hours=h));name=f'{c:%Y%m%d%H}_f{h:03d}.json'
            dump(td/name,dict(schema=1,cycle=iso(c),valid=valid,source=source,nx=NX,ny=NY,step=STEP,south=SOUTH,west=WEST,fields=fields,definitions={'cape':'surface CAPE','lifted_index':'surface LFTX','vertical_velocity':'dry hydrostatic omega conversion','freezing_level_height':'HGT 0C isotherm'}));hours.append(dict(valid=valid,file=name))
            if h<MAX_FHR:time.sleep(10)
        dump(td/'manifest.json',dict(schema=1,cycle=iso(c),published=iso(dt.datetime.now(UTC)),hours=hours))
        out.mkdir(parents=True,exist_ok=True)
        for p in sorted(td.glob('*_f*.json')):os.replace(p,out/p.name)
        os.replace(td/'manifest.json',out/'manifest.json')
        # Keep only the newly published generation; old manifests fail closed.
        keep={x['file'] for x in hours}
        for p in out.glob('*_f*.json'):
            if p.name not in keep:p.unlink()
        for p in out.glob('f[0-9][0-9][0-9].json'):p.unlink()

def main():
    p=argparse.ArgumentParser();p.add_argument('--cycle',help='UTC ISO time, e.g. 2026-12-16T00:00:00Z');p.add_argument('--out',default='dados');a=p.parse_args();c=dt.datetime.fromisoformat(a.cycle.replace('Z','+00:00')).astimezone(UTC) if a.cycle else latest(dt.datetime.now(UTC))
    if c.hour%6 or c.minute or c.second:raise SystemExit('Rodada precisa ser 00/06/12/18Z')
    m=Path(a.out)/'manifest.json'
    if m.exists() and json.loads(m.read_text()).get('cycle','')>=iso(c):print('Rodada já publicada');return
    collect(c,a.out)
if __name__=='__main__':main()
