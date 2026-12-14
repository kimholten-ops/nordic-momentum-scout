"""Permanent logg over forslagene slik de faktisk ble gitt.

Simuleringen regnes på nytt hver kjøring med dagens modell og dagens data, så
den kan ikke vise hvilke forslag man faktisk fikk. Denne loggen legges bare
til i: første gang et forslag dukker opp (og første gang det blir anbefalt),
fryses tidspunkt, modellversjon, kurs, kjøpsgrense og stopp. Utfallet fylles
inn senere, med de samme reglene som en ekte ordre:

- ingen kjøp hvis aksjen åpner over kjøpsgrensen,
- stopp hvis dagens laveste kurs når stoppnivået (salg på åpning ved kursgap),
- ellers salg på sluttkurs etter `horisont` børsdager.
"""

from __future__ import annotations

import json
import os
from datetime import datetime

from src import marked
from src.config import TZ

SKJEMA = """
CREATE TABLE IF NOT EXISTS signal_logg (
    strategi TEXT, nokkel TEXT, anbefalt INTEGER, logget TEXT, versjon TEXT, param TEXT,
    slug TEXT, navn TEXT, yahoo TEXT, publisert TEXT, pred REAL, sikkerhet REAL, filter TEXT,
    siste_kurs REAL, limit_pris REAL, stopp REAL, belop REAL, inn_dato TEXT, horisont INTEGER,
    status TEXT DEFAULT 'venter', inn REAL, ut_dato TEXT, ut REAL, netto REAL, marked REAL, mer REAL,
    PRIMARY KEY (strategi, nokkel, anbefalt)
);
"""
PARAM_FELT = ("horisont", "stopp_atr", "min_edge", "min_sikkerhet", "halveringstid", "prior", "maks_apne")


def logg(con, strategi: str, forslag: list[dict], p, na: datetime | None = None) -> int:
    """Legger nye forslag i loggen. Eksisterende rader endres aldri."""
    con.executescript(SKJEMA)
    na = (na or datetime.now(TZ)).isoformat(timespec="seconds")
    versjon = (os.environ.get("GITHUB_SHA") or "lokal")[:7]
    param = json.dumps({k: getattr(p, k) for k in PARAM_FELT if hasattr(p, k)})
    n = 0
    for f in forslag:
        cur = con.execute(
            "INSERT OR IGNORE INTO signal_logg (strategi, nokkel, anbefalt, logget, versjon, param, slug, navn, yahoo, "
            "publisert, pred, sikkerhet, filter, siste_kurs, limit_pris, stopp, belop, inn_dato, horisont) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (strategi, f["nokkel"], int(f["anbefalt"]), na, versjon, param, f["slug"], f["navn"], f["yahoo"],
             f["publisert"], f["pred"], f["sikkerhet"], f.get("filter"), f["siste_kurs"], f["limit"], f["stopp"],
             f.get("belop"), f["inn_dato"], p.horisont),
        )
        n += cur.rowcount
    con.commit()
    return n


def _utfall(r: dict, kurser: dict[str, marked.Serie]) -> dict | None:
    s = kurser.get(r["yahoo"])
    if not s or not s.datoer:
        return None
    i = s.indeks_til_og_med(r["inn_dato"] or "")
    if i < 0 or s.datoer[i] != r["inn_dato"]:
        i += 1  # inngangsdagen var ikke børsdag: neste
    if i >= len(s.datoer):
        return None  # inngangsdagen har ikke kommet ennå
    inn = s.open[i]
    if not inn:
        return None
    if r["limit_pris"] and inn > r["limit_pris"]:
        return {"status": "ikke fylt", "inn": inn, "ut_dato": s.datoer[i]}
    slutt = i + r["horisont"]
    for j in range(i, min(slutt, len(s.datoer) - 1) + 1):
        lo, op = s.low[j], s.open[j]
        if r["stopp"] and lo is not None and lo <= r["stopp"]:
            ut, status = min(op or r["stopp"], r["stopp"]), "stoppet"
            break
        if j == slutt:
            ut, status = s.close[j], "solgt"
            break
    else:
        return {"status": "åpen", "inn": inn}
    raa = (ut + s.utbytte_mellom(i, j)) / inn - 1
    mk = None
    idx = kurser.get(marked.indeks_for(r["yahoo"]) or "")
    if idx:
        a, b = idx.indeks_til_og_med(s.datoer[i]), idx.indeks_til_og_med(s.datoer[j])
        if a >= 0 and b >= a and idx.close[b]:
            start = idx.open[a] if idx.datoer[a] == s.datoer[i] and idx.open[a] else idx.close[a]
            if start:
                mk = idx.close[b] / start - 1 + marked.indeks_utbytte(r["yahoo"], j - i)
    kost = marked.kostnad(marked.til_nok(marked.omsetning_nok(s, i), r["yahoo"]), r["belop"] or 12_500)
    netto = raa - kost
    return {"status": status, "inn": inn, "ut_dato": s.datoer[j], "ut": ut, "netto": netto, "marked": mk,
            "mer": netto - (mk or 0.0)}


def evaluer(con, kurser: dict[str, marked.Serie]) -> int:
    """Fyller inn utfall for rader som ikke er ferdige."""
    con.executescript(SKJEMA)
    kol = [c[1] for c in con.execute("PRAGMA table_info(signal_logg)")]
    n = 0
    for rad in con.execute("SELECT * FROM signal_logg WHERE status IN ('venter', 'åpen')").fetchall():
        r = dict(zip(kol, rad))
        u = _utfall(r, kurser)
        if not u:
            continue
        con.execute(
            "UPDATE signal_logg SET status=?, inn=?, ut_dato=?, ut=?, netto=?, marked=?, mer=? "
            "WHERE strategi=? AND nokkel=? AND anbefalt=?",
            (u["status"], u.get("inn"), u.get("ut_dato"), u.get("ut"), u.get("netto"), u.get("marked"), u.get("mer"),
             r["strategi"], r["nokkel"], r["anbefalt"]),
        )
        n += 1
    con.commit()
    return n


def sammendrag(con) -> dict:
    """Per strategi: anbefalte forslag i loggen og hvordan de gikk."""
    con.executescript(SKJEMA)
    ut = {}
    for strategi, start, antall, fylt, ferdig, mer, netto, treff in con.execute(
        "SELECT strategi, MIN(logget), COUNT(*), SUM(status <> 'ikke fylt' AND status <> 'venter'), "
        "SUM(status IN ('solgt','stoppet')), AVG(CASE WHEN status IN ('solgt','stoppet') THEN mer END), "
        "AVG(CASE WHEN status IN ('solgt','stoppet') THEN netto END), "
        "AVG(CASE WHEN status IN ('solgt','stoppet') THEN (mer > 0) END) "
        "FROM signal_logg WHERE anbefalt = 1 GROUP BY strategi"
    ):
        ut[strategi] = {"fra": start, "anbefalt": antall, "fylt": fylt or 0, "ferdige": ferdig or 0,
                        "snitt_mer": mer, "snitt_netto": netto, "slo_bors": treff}
    return ut
