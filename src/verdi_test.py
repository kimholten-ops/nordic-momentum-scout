"""Prisregler og sammenligning på en skrivebeskyttet kopi. Kun modellresultater."""
from __future__ import annotations

import argparse
import sqlite3
import statistics
import json
from datetime import datetime
from pathlib import Path

from src import utbytte as u
from src.config import TZ
from src.utbytte_anslag import positiv

# min. vekst, navn, min. direkteavkastning, rabatt, P/E-tak
PROFILER = ((0.07, "Utbyttevekst", 0.03, 0.10, 18),
            (0.04, "Stabil", 0.05, 0.15, 15),
            (0.00, "Høyutbytte", 0.08, 0.25, 12))
TESTVERSJON = 1


def pris(k, kurs, anslag=None):
    """Felles prising. Årsbeløp ligger nyeste først. Ingen nåtidsdata i historisk modus."""
    aar = k.get("aar") or []
    if len(aar) != 5 or not all(map(positiv, aar)) or not all(map(positiv, (kurs, k.get("yield"), k.get("rel")))):
        return None
    vekst = (aar[0] / aar[-1]) ** 0.25 - 1
    _, profil, krav, rabatt, pe = next((p for p in PROFILER if vekst + 1e-12 >= p[0]), PROFILER[-1])
    base = min(aar[0], statistics.median(aar[:3]))
    if positiv(anslag):
        base = min(base, anslag)
    normal = k["yield"] / k["rel"]
    tak = {"Historisk pris": base / normal * (1 - rabatt), "Avkastningskrav": base / krav}
    return dict(profil=profil, vekst=vekst, krav=krav, rabatt=rabatt, pe_tak=pe, grunnlag=base,
                direkte=base / kurs, normal=normal, tak=tak, kutt=aar[0] < 0.8 * aar[1] or vekst < -1e-12)


def prioritet(p, kurs):
    # Rangér etter margin opp til det strengeste taket, med moderat vekt på vekst.
    return min(p["tak"].values()) / kurs * (1 + max(0, min(0.15, p["vekst"])))


def historisk(kandidater, d, forrige):
    ut = []
    for k in kandidater:
        if k["utelatt"]:
            continue
        kurs = d.kurs[k["yahoo"]].get(forrige)
        p = pris(k, kurs)
        if p and not p["kutt"] and kurs <= min(p["tak"].values()):
            ut.append({**k, "poeng": prioritet(p, kurs)})
    return ut


def sammenlign(d, til, fra="2013-04"):
    # Begge referansene må kunne kjøpe og verdsettes i alle måneder.
    m = u._maaned(fra, -1)
    while m <= til:
        if any(not positiv(d.kurs.get(s, {}).get(m)) for s in u.REFERANSER):
            return {"feil": f"Ufullstendig referansehistorikk for {m}"}
        m = u._maaned(m, 1)
    if til < fra or not any(y in d.oms for y in d.utb):
        return {"feil": "Mangler aksjehistorikk"}
    rader = []
    for modus, navn in (("verdi", "Verdi · prisregler"), ("regel", "Utbytte · grunnmodell")):
        resultat = u.tilbaketest(d, fra, til, modus=modus)
        kurve = resultat["kurve"]
        rader.append(dict(navn=navn, slutt=kurve[-1]["verdi"], aar=u.irr(kurve, "verdi"),
                          vent=len(kurve) - len(resultat["kjop"]), utbytte=resultat["utbytte_mottatt"]))
    for s, navn in u.REFERANSER.items():
        rader.append(dict(navn=navn, slutt=kurve[-1][s], aar=u.irr(kurve, s)))
    return dict(fra=fra, til=til, belop=u.BELOP, innskutt=kurve[-1]["innskutt"], rader=rader, v=TESTVERSJON)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("test", type=Path, help="SQLite-kopi av Scout")
    args = parser.parse_args()
    with sqlite3.connect(args.test.resolve().as_uri() + "?mode=ro", uri=True) as con:
        d = u.last(con)
        til = min(u._maaned(datetime.now(TZ).strftime("%Y-%m"), -1), *(max(d.kurs[s]) for s in u.REFERANSER))
        test = sammenlign(d, til)
        print(json.dumps(test, ensure_ascii=False, indent=2))
        if "feil" in test:
            raise SystemExit(1)
