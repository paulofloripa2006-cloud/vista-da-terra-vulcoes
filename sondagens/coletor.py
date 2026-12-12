#!/usr/bin/env python3
"""Vista da Terra: coletor S12, adaptado do coletor de Claude para UWyo WSGI.
Níveis: pressão hPa, altura m, T/Td °C, direção graus, velocidade nós.
"""
import datetime as dt
import html
import json
import math
import os
from pathlib import Path
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

BASE = Path(__file__).resolve().parent
DATA = Path(os.environ.get("SOND_DATA_DIR", BASE))
EST = json.loads((BASE / "estacoes.json").read_text(encoding="utf-8"))
UTC = dt.timezone.utc
MESES = {m: i+1 for i, m in enumerate("Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split())}

def num(s):
    try:
        x = float(s)
        return x if math.isfinite(x) else None
    except ValueError:
        return None

def analisa(texto, stn, t):
    text = html.unescape(re.sub(r"<[^>]+>", "", texto))
    linhas = text.splitlines()
    head = next((i for i, l in enumerate(linhas) if all(x in l for x in ("PRES", "HGHT", "TEMP", "DWPT", "DRCT"))), None)
    if head is None:
        return None
    # UWyo disponibiliza tabelas em nós e, em alguns produtos, m/s.
    unidades = linhas[head+1] if head+1 < len(linhas) else ""
    ms = bool(re.search(r"\bm/s\b", unidades))
    niv = []
    for l in linhas[head+2:]:
        if not re.match(r"^\s*\d", l):
            if niv and l.strip(): break
            continue
        c = [num(l[i:i+7].strip()) for i in range(0, 56, 7)]
        p,z,T,Td,_,_,d,v = c
        if p is None or z is None or T is None or not 0 < p <= 1100 or not -120 <= T <= 65:
            continue
        if v is not None and ms: v /= 0.514444
        niv.append([p,z,T,Td,d,v])
    if len(niv) < 8: return None
    niv = sorted({x[0]:x for x in niv}.values(), key=lambda x:-x[0])
    if len(niv) < 8: return None
    m = re.search(r"Observations at\s+(\d{2})Z\s+(\d{1,2})\s+(\w{3})\s+(\d{4})", text, re.I)
    if m:
        hh,dd,mon,yy = m.groups()
        t = dt.datetime(int(yy), MESES[mon.title()], int(dd), int(hh), tzinfo=UTC)
    # Nunca atribuir ao posto pedido uma sondagem que identifique outro posto.
    m = re.search(r"Station number:\s*(\d{5})", text, re.I)
    if m and m.group(1) != stn: return None
    e = EST[stn]
    meta = {}
    for k, label in (("lat","latitude"),("lon","longitude"),("elev","elevation")):
        m = re.search(r"Station "+label+r":\s*(-?\d+(?:\.\d+)?)", text, re.I)
        meta[k] = float(m.group(1)) if m else e[k]
    return dict(chave=f"{stn}_{t:%Y%m%d%H}", estacao=stn,nome=e["nome"],**meta,
                utc=t.strftime("%Y-%m-%dT%H:%M:00Z"),fonte="UWyo WSGI TEXT:LIST",niveis=niv)

def coleta(stn,t):
    q=urllib.parse.urlencode({"datetime":t.strftime("%Y-%m-%d %H:%M:%S"),"id":stn,"type":"TEXT:LIST"})
    url="https://weather.uwyo.edu/wsgi/sounding?"+q
    try:
        req=urllib.request.Request(url,headers={"User-Agent":"VistaDaTerra-coletor/1.1 (radiossondagens; pesquisa)"})
        with urllib.request.urlopen(req,timeout=40) as r:
            raw=r.read().decode("utf-8","replace")
        s=analisa(raw,stn,t)
        if s: return s,"ok"
        if re.search(r"no data|no sounding|can't get|not available|not found",raw,re.I): return None,"ausente"
        return None,"resposta indisponivel ou formato desconhecido"
    except urllib.error.HTTPError as e:
        if e.code==429: time.sleep(70)
        return None,f"HTTP {e.code}"
    except (OSError,ValueError,KeyError) as e:
        return None,str(e)[:150]

def grava(path,value):
    path.parent.mkdir(parents=True,exist_ok=True)
    tmp=path.with_suffix(".tmp")
    tmp.write_text(json.dumps(value,ensure_ascii=False,separators=(",",":"),allow_nan=False),encoding="utf-8")
    tmp.replace(path)

def main():
    agora=dt.datetime.now(UTC)
    limite=agora-dt.timedelta(hours=48)
    t0=agora.replace(hour=(agora.hour//3)*3,minute=0,second=0,microsecond=0)
    arq=DATA/"data"
    arq.mkdir(parents=True,exist_ok=True)
    cache=DATA/"ausentes.json"
    ausentes=json.loads(cache.read_text()) if cache.exists() else {}
    ausentes={k:v for k,v in ausentes.items() if dt.datetime.fromisoformat(v)>=limite}
    n=0; erros=0; seguidas=0; pedidos=0
    # Horários sinópticos e intermediários de 3 em 3 horas oferecidos pela interface.
    # Priorizar 00/12 UTC recentes, depois horários extraordinários.
    tempos=[t0-dt.timedelta(hours=3*i) for i in range(17)]
    tempos.sort(key=lambda x:(x.hour not in (0,12),-x.timestamp()))
    stop=False
    for t in tempos:
        if t<limite: continue
        for stn in EST:
            key=f"{stn}_{t:%Y%m%d%H}"
            path=arq/f"{t:%Y}"/f"{t:%m}"/(key+".json")
            if path.exists() or key in ausentes: continue
            s,status=coleta(stn,t)
            pedidos+=1
            if s:
                obs=dt.datetime.fromisoformat(s["utc"].replace("Z","+00:00"))
                if obs>agora+dt.timedelta(minutes=15) or abs((obs-t).total_seconds())>3*3600:
                    status="horario divergente"; s=None
                else:
                    p=arq/f"{obs:%Y}"/f"{obs:%m}"/(s["chave"]+".json")
                    if not p.exists(): grava(p,s); n+=1
            if status in ("ok","ausente"):
                seguidas=0
                if status=="ausente" and agora-t>dt.timedelta(hours=12): ausentes[key]=t.isoformat()
            else:
                erros+=1; seguidas+=1
                print(stn,t.isoformat(),status,flush=True)
            time.sleep(4)
            if seguidas>=8:
                print("Fonte indisponivel: interrompendo consultas desta rodada.",flush=True)
                stop=True; break
        if stop: break
    rec=[]
    for p in arq.rglob("*.json"):
        s=json.loads(p.read_text(encoding="utf-8"))
        if limite<=dt.datetime.fromisoformat(s["utc"].replace("Z","+00:00"))<=agora: rec.append(s)
    rec.sort(key=lambda s:(s["utc"],s["estacao"]))
    print(f"pedidos={pedidos} novas={n} erros={erros} ultimas48h={len(rec)}",flush=True)
    if not rec:
        raise RuntimeError("Nenhuma radiossondagem real nas ultimas 48 h; nao publicar JSON vazio.")
    grava(cache,ausentes)
    grava(DATA/"latest.json",dict(gerado_utc=agora.strftime("%Y-%m-%dT%H:%M:%SZ"),fonte="University of Wyoming upper-air archive",sondagens=rec))
    if erros: print("Aviso: coleta parcial; historico preservado.",flush=True)

if __name__=="__main__": main()
