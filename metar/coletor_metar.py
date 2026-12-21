"""METAR da área comum Granizo Sul+Sudeste: AWC/NOAA e, se faltar, arquivos horários do NWS. Grava metar.json."""
import argparse, json, os, re, time
from datetime import datetime, timedelta, timezone
import requests
UA = {"User-Agent": "vista-da-terra-metar/1.0"}
PREF = re.compile(r"^S[ABDINWGUL][A-Z]{2}$")
VAL = 4 * 3600_000
TEMP = re.compile(r"\sM?\d{2}/(?:M?\d{2}|//)(?=\s|=|$)")
T = {}  # última observação com temperatura válida, separada da mais recente

def poe(d, icao, ms, raw):
    raw = re.sub(r"^(METAR|SPECI)\s+(COR\s+)?", "", " ".join(raw.split()))
    if PREF.match(icao) and raw and (icao not in d or ms > d[icao][0]):
        d[icao] = [ms, raw]
    if PREF.match(icao) and TEMP.search(raw) and ms <= time.time() * 1000 + 600_000 and (icao not in T or ms > T[icao][0]):
        T[icao] = [ms, raw]

def awc(d):
    r = requests.get("https://aviationweather.gov/api/data/metar?bbox=-37,-65,-10.5,-30.5&format=json&hours=3", headers=UA, timeout=40)
    r.raise_for_status()
    for o in r.json():
        poe(d, str(o.get("icaoId", "")).upper(), int(o["obsTime"]) * 1000, str(o.get("rawOb", "")))

def nws_texto(d, txt):
    data = None
    for ln in txt.splitlines():
        if re.match(r"^\d{4}/\d\d/\d\d \d\d:\d\d$", ln.strip()):
            data = datetime.strptime(ln.strip(), "%Y/%m/%d %H:%M").replace(tzinfo=timezone.utc)
        elif data and ln.strip():
            raw = re.sub(r"^(METAR|SPECI)\s+(COR\s+)?", "", ln.strip())
            m = re.match(r"^([A-Z]{4}) \d{6}Z ", raw)
            if m: poe(d, m.group(1), int(data.timestamp() * 1000), raw)
            data = None

def nws(d):
    ok = 0
    for h in (0, 1):
        z = (datetime.now(timezone.utc) - timedelta(hours=h)).strftime("%H")
        r = requests.get(f"https://tgftp.nws.noaa.gov/data/observations/metar/cycles/{z}Z.TXT", headers=UA, timeout=60)
        if r.ok: nws_texto(d, r.text); ok += 1
    if not ok: raise RuntimeError("NWS sem arquivo")

def main():
    out = argparse.ArgumentParser(); out.add_argument("--out", required=True); out = out.parse_args().out
    now = int(time.time() * 1000); novo = {}; fontes = []
    for nome, f in (("AWC", awc), ("NWS", nws)):
        try:
            n = len(novo); f(novo); fontes.append(nome); print(nome, "ok", len(novo) - n, "novas")
        except Exception as e: print(nome, "falhou:", type(e).__name__, str(e)[:120])
    if not novo: raise SystemExit("nenhuma fonte respondeu; mantido o arquivo anterior")
    p = os.path.join(out, "metar.json")
    try:
        ant = json.load(open(p))
        for g in ("d", "t"):
            for k, v in ant.get(g, {}).items(): poe(novo, k, v[0], v[1])
    except Exception: pass
    d = {k: v for k, v in sorted(novo.items()) if -600_000 <= now - v[0] <= VAL}
    t = {k: v for k, v in sorted(T.items()) if now - v[0] <= VAL}
    json.dump({"v": 2, "gerado": now, "fontes": fontes, "d": d, "t": t}, open(p, "w"), ensure_ascii=False, separators=(",", ":"))
    print(len(d), "estações,", len(t), "com temperatura;", {k: d.get(k, ["—", "—"])[1][:30] for k in ("SBCT", "SBSP", "SBCF", "SBGO", "SBCG", "SBFL", "SBPA", "SGAS")})
if __name__ == "__main__": main()
