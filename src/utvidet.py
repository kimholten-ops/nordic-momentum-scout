"""Flere parametere fra rapporter og børsmeldinger (lokal modell, f.eks. Qwen4).

Dette er en egen, utprøvende tolkning ved siden av produksjonen: rapporttall
(src/rapport.py) og klassifiseringer (src/klassifisering/) røres ikke.
Svarene lagres i data/ollama/utvidet_*.jsonl, importeres til tabellene
utvidet_rapport og utvidet_nyhet, og prøves som kandidater i
scripts/test_hjerne_egenskaper.py før noe tas i bruk i hjernen.

Som i klassifiseringen ser modellen bare tittel og tekst, aldri kurser.

Felt som ble droppet etter prøvekjøringen 12.12.2026 (30 rapporter, 40
meldinger): «forventninger» mot analytikere (tom i alle), ordreinngang,
ordrebok, organisk vekst og andel av omsetning (sjelden oppgitt).
"""
from __future__ import annotations

import json
import math

VERSJON = "u1"

RAPPORT_SYSTEM = """Du leser kvartals- og årsrapporter fra nordiske børsselskaper (norsk, svensk, dansk, finsk eller engelsk) for en investor som ser etter kursbevegelser de neste 1-10 handelsdagene. Svar KUN med JSON. Bruk bare det som står i teksten; ukjent = null. Ikke gjett.

Felter:
- "margin_retning": "bedre", "svakere", "uendret" eller null (driftsmargin mot samme periode i fjor, ut fra teksten).
- "engangsposter": true hvis resultatet er vesentlig påvirket av engangsposter/nedskrivninger, ellers false.
- "utsikter": "hevet", "senket", "uendret" eller "ingen" (selskapets prognose/guiding).
- "guiding_konkret": true hvis selskapet gir en tallfestet prognose.
- "utbytte": "hevet", "senket", "uendret", "nytt", "kuttet" eller null.
- "kapitalrisiko": 0 = ingen tegn, 1 = nevner refinansiering/brudd på lånevilkår/likviditetsbehov, 2 = going concern-tvil eller varslet emisjon.
- "tilbakekjop": true hvis nytt eller utvidet tilbakekjøpsprogram nevnes.
- "usikkerhet": heltall 0..2 for hvor mye ledelsen tar forbehold (0 = klar, 2 = mange forbehold).
- "markedsutsikter": heltall -1..1 for hva ledelsen sier om etterspørselen i markedet fremover.
- "driver": den viktigste årsaken til resultatet, maks 12 ord på norsk.
- "risiko": den viktigste risikoen ledelsen nevner, maks 12 ord på norsk, eller null.
"""

NYHET_SYSTEM = """Du vurderer børsmeldinger fra nordiske selskaper for en investor som ser etter kursbevegelser de neste 1-10 handelsdagene. Du ser bare tittel og tekst, aldri kurser. Svar KUN med JSON, på norsk.

Felter:
- "kursdriver": heltall 0-3 for hvor sannsynlig det er at meldingen alene flytter kursen merkbart (0 = rutine/allerede kjent).
- "bindende": "bindende", "intensjon" (LOI/MoU/opsjon/samarbeid uten forpliktelse) eller null når det ikke gjelder en avtale.
- "gjentakende": true hvis det er en rammeavtale/løpende inntekt over flere år.
- "tidshorisont": "umiddelbar" (påvirker inneværende kvartal), "kort" (innen 12 mnd) eller "lang".
- "rabatt_pst": rabatt i prosent ved emisjon/salg av aksjer, ellers null.
- "innsidere_deltar": true hvis ledelse/styre/store eiere kjøper i emisjonen eller transaksjonen.
- "begrunnelse": maks 20 ord på norsk.
"""

_TEKST_MAKS = {"rapport": 60000, "nyhet": 20000}


def _valg(v, lov: tuple, standard=None):
    v = str(v).strip().lower() if v not in (None, "") else None
    return v if v in lov else standard


def _heltall(v, lo: int, hi: int):
    try:
        x = int(round(float(v)))
    except (TypeError, ValueError):
        return None
    return x if lo <= x <= hi else None


def _bool(v):
    if isinstance(v, bool):
        return v
    if isinstance(v, str) and v.strip().lower() in ("true", "ja", "yes"):
        return True
    if isinstance(v, str) and v.strip().lower() in ("false", "nei", "no"):
        return False
    return None


def _tekst(v, maks: int):
    return str(v).strip()[:maks] if v not in (None, "", "null") else None


def valider_rapport(d: dict) -> dict:
    return {
        "margin_retning": _valg(d.get("margin_retning"), ("bedre", "svakere", "uendret")),
        "engangsposter": _bool(d.get("engangsposter")),
        "utsikter": _valg(d.get("utsikter"), ("hevet", "senket", "uendret", "ingen"), "ingen"),
        "guiding_konkret": _bool(d.get("guiding_konkret")),
        "utbytte": _valg(d.get("utbytte"), ("hevet", "senket", "uendret", "nytt", "kuttet")),
        "kapitalrisiko": _heltall(d.get("kapitalrisiko"), 0, 2),
        "tilbakekjop": _bool(d.get("tilbakekjop")),
        "usikkerhet": _heltall(d.get("usikkerhet"), 0, 2),
        "markedsutsikter": _heltall(d.get("markedsutsikter"), -1, 1),
        "driver": _tekst(d.get("driver"), 120),
        "risiko": _tekst(d.get("risiko"), 120),
    }


def valider_nyhet(d: dict) -> dict:
    rabatt = d.get("rabatt_pst")
    try:
        rabatt = float(rabatt) if rabatt not in (None, "") else None
        rabatt = rabatt if rabatt is not None and math.isfinite(rabatt) and 0 <= abs(rabatt) <= 90 else None
    except (TypeError, ValueError):
        rabatt = None
    return {
        "kursdriver": _heltall(d.get("kursdriver"), 0, 3),
        "bindende": _valg(d.get("bindende"), ("bindende", "intensjon")),
        "gjentakende": _bool(d.get("gjentakende")),
        "tidshorisont": _valg(d.get("tidshorisont"), ("umiddelbar", "kort", "lang")),
        "rabatt_pst": abs(rabatt) if rabatt is not None else None,
        "innsidere_deltar": _bool(d.get("innsidere_deltar")),
        "begrunnelse": _tekst(d.get("begrunnelse"), 200),
    }


def _parse(svar: str) -> dict:
    from src.klassifisering.llm import _parse_json

    d = _parse_json(svar or "{}")
    if not isinstance(d, dict):
        raise ValueError("svaret er ikke et JSON-objekt")
    return d


def tolk_rapport(tittel: str, tekst: str) -> dict:
    from src import lokal_llm

    svar = lokal_llm.chat(RAPPORT_SYSTEM, f"Tittel: {tittel}\n\nTekst:\n{(tekst or '')[:_TEKST_MAKS['rapport']]}", maks=900)
    return valider_rapport(_parse(svar))


def tolk_nyhet(tittel: str, tekst: str, publisert: str = "") -> dict:
    from src import lokal_llm

    svar = lokal_llm.chat(NYHET_SYSTEM, f"Publisert: {publisert}\nTittel: {tittel}\n\nTekst:\n"
                                        f"{(tekst or '(ikke tilgjengelig)')[:_TEKST_MAKS['nyhet']]}", maks=500)
    return valider_nyhet(_parse(svar))


# ---------------------------------------------------------------- egenskaper (grove grupper for hjernen)
def egenskaper_rapport(r: dict | None) -> dict[str, str]:
    """Siste rapport (høyst 120 dager gammel) -> kandidategenskaper. r=None: ingen rapport."""
    if not r:
        return {k: "ingen rapport siste 120 d" for k in RAPPORT_EGENSKAPER}
    kr = r.get("kapitalrisiko")
    mu = r.get("markedsutsikter")
    us = r.get("usikkerhet")
    return {
        "rapport.margin": r.get("margin_retning") or "ukjent",
        "rapport.utbytte": {"hevet": "hevet/nytt", "nytt": "hevet/nytt", "kuttet": "senket/kuttet",
                            "senket": "senket/kuttet", "uendret": "uendret"}.get(r.get("utbytte"), "ikke nevnt"),
        "rapport.kapitalrisiko": "ukjent" if kr is None else ("ingen" if kr == 0 else "tegn"),
        "rapport.markedsutsikter": "ukjent" if mu is None else {1: "positive", 0: "nøytrale", -1: "negative"}[mu],
        "rapport.forbehold": "ukjent" if us is None else ("få" if us == 0 else "noen" if us == 1 else "mange"),
        "rapport.engangsposter": {True: "ja", False: "nei"}.get(r.get("engangsposter"), "ukjent"),
    }


def egenskaper_nyhet(n: dict | None) -> dict[str, str]:
    """Utvidet tolkning av en børsmelding -> kandidategenskaper. n=None: ikke tolket / ikke nyhet."""
    if not n:
        return {k: "ukjent" for k in NYHET_EGENSKAPER}
    kd = n.get("kursdriver")
    return {
        "nyhet.kursdriver": "ukjent" if kd is None else ("lav (0-1)" if kd <= 1 else "høy (2-3)"),
        "nyhet.bindende": n.get("bindende") or "ikke avtale",
        "nyhet.innsidere": {True: "deltar", False: "nei"}.get(n.get("innsidere_deltar"), "ukjent"),
    }


RAPPORT_EGENSKAPER = ["rapport.margin", "rapport.utbytte", "rapport.kapitalrisiko", "rapport.markedsutsikter",
                      "rapport.forbehold", "rapport.engangsposter"]
NYHET_EGENSKAPER = ["nyhet.kursdriver", "nyhet.bindende", "nyhet.innsidere"]


# ---------------------------------------------------------------- database
SKJEMA = """
CREATE TABLE IF NOT EXISTS utvidet_rapport (
    group_id  TEXT PRIMARY KEY,   -- = selskapshendelser.group_id
    slug      TEXT NOT NULL,
    publisert TEXT NOT NULL,
    data      TEXT NOT NULL,      -- JSON fra valider_rapport
    modell    TEXT,
    tolket    TEXT
);
CREATE INDEX IF NOT EXISTS idx_utvidet_rapport_slug ON utvidet_rapport(slug, publisert);
CREATE TABLE IF NOT EXISTS utvidet_nyhet (
    url    TEXT PRIMARY KEY,      -- = nyheter.url (kanonisk melding for hendelsen)
    data   TEXT NOT NULL,         -- JSON fra valider_nyhet
    modell TEXT,
    tolket TEXT
);
"""


def importer(con, rapporter: list[dict], nyheter: list[dict]) -> dict:
    """Rader fra utvidet_*.jsonl -> tabellene. Bare dagens VERSJON, siste svar vinner."""
    con.executescript(SKJEMA)
    stat = {"rapporter": 0, "nyheter": 0, "hoppet_over": 0}
    for r in rapporter:
        if r.get("versjon") != VERSJON or not r.get("resultat") or not r.get("group_id"):
            stat["hoppet_over"] += 1
            continue
        con.execute("INSERT OR REPLACE INTO utvidet_rapport (group_id, slug, publisert, data, modell, tolket) "
                    "VALUES (?,?,?,?,?,?)", (r["group_id"], r.get("slug") or "", r.get("publisert") or "",
                                             json.dumps(valider_rapport(r["resultat"]), ensure_ascii=False),
                                             r.get("modell"), r.get("tid")))
        stat["rapporter"] += 1
    for n in nyheter:
        if n.get("versjon") != VERSJON or not n.get("resultat") or not n.get("url"):
            stat["hoppet_over"] += 1
            continue
        con.execute("INSERT OR REPLACE INTO utvidet_nyhet (url, data, modell, tolket) VALUES (?,?,?,?)",
                    (n["url"], json.dumps(valider_nyhet(n["resultat"]), ensure_ascii=False), n.get("modell"), n.get("tid")))
        stat["nyheter"] += 1
    con.commit()
    return stat
