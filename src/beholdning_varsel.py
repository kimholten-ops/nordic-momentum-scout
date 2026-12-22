"""Varsel når innsidere selger aksjer i selskaper Kim eier.

Forskningen finner lite informasjon i innsidesalg generelt, men salg før
utbyttemeldinger har vært et negativt tegn (John og Lang 1991). For en
utbytteportefølje som skal eies lenge, er det derfor et nyttig tidlig varsel,
ikke et salgsråd. Beholdningen leses fra universe/min_beholdning.csv.
"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta

from src import marked
from src.config import TZ, env

BEHOLDNING_VARSLE = env("BEHOLDNING_VARSLE", "1") == "1"
DAGER = 3  # bare ferske meldinger; arkivimport skal ikke gi varsler
SKJEMA = "CREATE TABLE IF NOT EXISTS beholdning_varslet (nokkel TEXT PRIMARY KEY, tid TEXT)"


def _beholdning() -> dict[str, dict]:
    from src.utbytte import min_beholdning

    return {r["yahoo"]: r for r in (min_beholdning() or {}).get("liste", [])}


def nye_salg(con: sqlite3.Connection, na: datetime | None = None, beholdning: dict | None = None) -> list[dict]:
    """Innsidesalg (aksjer) siste DAGER dager i selskaper du eier, ett per selskap og dag."""
    con.executescript(SKJEMA)
    beholdning = _beholdning() if beholdning is None else beholdning
    if not beholdning:
        return []
    na = na or datetime.now(TZ)
    fra = (na - timedelta(days=DAGER)).isoformat(timespec="seconds")
    yahoo = {r[0]: r[1] for r in con.execute("SELECT slug, yahoo FROM selskaper WHERE yahoo IS NOT NULL")}
    grupper: dict[tuple, dict] = {}
    for h in con.execute(
        "SELECT h.*, n.selskap_navn, n.url FROM innsidehandler h JOIN nyheter n ON n.id = h.nyhet_id "
        "WHERE h.gyldig = 1 AND h.retning = 'salg' AND h.instrument = 'aksje' AND h.er_korreksjon = 0 "
        "AND h.publisert >= ? ORDER BY h.publisert", (fra,),
    ):
        y = yahoo.get(h["selskap_slug"])
        if y not in beholdning:
            continue
        g = grupper.setdefault((h["selskap_slug"], h["publisert"][:10]), {
            "nokkel": f"{h['selskap_slug']}:{h['publisert'][:10]}", "yahoo": y,
            "navn": h["selskap_navn"] or beholdning[y]["navn"], "andel": beholdning[y]["andel"],
            "personer": [], "antall": 0.0, "verdi_nok": 0.0, "url": h["url"]})
        person = f"{h['person'] or 'ukjent'} ({h['rolle_tekst'] or h['rolle'] or 'innsider'})"
        if person not in g["personer"]:
            g["personer"].append(person)
        g["antall"] += h["antall"] or 0
        if h["verdi"]:
            g["verdi_nok"] += h["verdi"] if (h["valuta"] or "NOK") == "NOK" else marked.til_nok(h["verdi"], y)
    gjort = {r[0] for r in con.execute("SELECT nokkel FROM beholdning_varslet")}
    return [g for g in grupper.values() if g["nokkel"] not in gjort]


def tekst(g: dict) -> str:
    from src.notify import esc

    tall = lambda v: f"{v:,.0f}".replace(",", " ")
    verdi = f" for ca. {tall(g['verdi_nok'])} kr" if g["verdi_nok"] else ""
    andel = f"{g['andel']:.1f}".replace(".", ",")
    return (
        f"⚠️ <b>Innsidesalg i {esc(g['navn'])}</b> (du eier {andel} % av kontoen)\n"
        f"{esc(', '.join(g['personer']))} solgte {tall(g['antall'])} aksjer{verdi}.\n"
        "Salg kan ha mange grunner (skatt, diversifisering). Følg med på neste utbyttemelding.\n"
        "Informasjon, ikke salgsråd."
    )


def varsle(con: sqlite3.Connection, na: datetime | None = None, varsle_: bool = BEHOLDNING_VARSLE) -> int:
    from src.notify import send

    n = 0
    for g in nye_salg(con, na):
        sendt = varsle_ and send(tekst(g), push=True, tittel=f"Innsidesalg i {g['navn']}", url=g["url"], bare_kim=True)
        if sendt or not varsle_:
            # Uten varsling markeres de likevel, så de ikke kommer i en klump senere.
            con.execute("INSERT OR IGNORE INTO beholdning_varslet VALUES (?, ?)",
                        (g["nokkel"], (na or datetime.now(TZ)).isoformat(timespec="seconds")))
            n += bool(sendt)
    con.commit()
    return n
