"""Flere parametere fra rapporter og børsmeldinger (src/utvidet.py)."""
from __future__ import annotations

import json

from src import db, utvidet


def test_valider_rapport_rydder_og_avgrenser():
    r = utvidet.valider_rapport({"margin_retning": "Bedre", "engangsposter": "true", "utsikter": "tull",
                                 "guiding_konkret": False, "utbytte": "kuttet", "kapitalrisiko": 7,
                                 "tilbakekjop": None, "usikkerhet": "1", "markedsutsikter": -1,
                                 "driver": "x" * 300, "risiko": "null"})
    assert r["margin_retning"] == "bedre" and r["engangsposter"] is True and r["utsikter"] == "ingen"
    assert r["utbytte"] == "kuttet" and r["kapitalrisiko"] is None and r["usikkerhet"] == 1
    assert r["markedsutsikter"] == -1 and len(r["driver"]) == 120 and r["risiko"] is None


def test_valider_nyhet():
    n = utvidet.valider_nyhet({"kursdriver": 2, "bindende": "intensjon", "rabatt_pst": "-12.5",
                               "innsidere_deltar": "ja", "tidshorisont": "evig"})
    assert n["kursdriver"] == 2 and n["bindende"] == "intensjon" and n["rabatt_pst"] == 12.5
    assert n["innsidere_deltar"] is True and n["tidshorisont"] is None
    assert utvidet.valider_nyhet({"kursdriver": 9, "rabatt_pst": 400})["kursdriver"] is None


def test_egenskaper_grupperes_grovt():
    e = utvidet.egenskaper_rapport({"margin_retning": "svakere", "utbytte": "nytt", "kapitalrisiko": 2,
                                    "markedsutsikter": 0, "usikkerhet": 2, "engangsposter": False})
    assert e == {"rapport.margin": "svakere", "rapport.utbytte": "hevet/nytt", "rapport.kapitalrisiko": "tegn",
                 "rapport.markedsutsikter": "nøytrale", "rapport.forbehold": "mange", "rapport.engangsposter": "nei"}
    assert set(utvidet.egenskaper_rapport(None).values()) == {"ingen rapport siste 120 d"}
    n = utvidet.egenskaper_nyhet({"kursdriver": 3, "bindende": None, "innsidere_deltar": True})
    assert n == {"nyhet.kursdriver": "høy (2-3)", "nyhet.bindende": "ikke avtale", "nyhet.innsidere": "deltar"}
    assert set(utvidet.egenskaper_nyhet(None)) == set(utvidet.NYHET_EGENSKAPER)


def test_tolk_rapport_via_lokal_modell(monkeypatch):
    from src import lokal_llm
    monkeypatch.setattr(lokal_llm, "chat", lambda s, b, **k: 'tekst foran {"margin_retning": "bedre", "kapitalrisiko": 0}')
    r = utvidet.tolk_rapport("Q3", "Omsetningen økte")
    assert r["margin_retning"] == "bedre" and r["kapitalrisiko"] == 0


def test_import_bare_dagens_versjon(tmp_path):
    p = tmp_path / "t.db"
    db.init(p)
    con = db.connect(p)
    stat = utvidet.importer(con, [
        {"group_id": "g1", "slug": "abc", "publisert": "2026-10-01", "versjon": utvidet.VERSJON,
         "modell": "qwen4", "resultat": {"margin_retning": "bedre"}},
        {"group_id": "g2", "slug": "abc", "publisert": "2026-10-02", "versjon": "u0", "resultat": {}},
        {"group_id": "g3", "slug": "abc", "publisert": "2026-10-03", "versjon": utvidet.VERSJON, "feil": "x"},
    ], [{"url": "u1", "versjon": utvidet.VERSJON, "resultat": {"kursdriver": 1}}])
    assert stat == {"rapporter": 1, "nyheter": 1, "hoppet_over": 2}
    data = json.loads(con.execute("SELECT data FROM utvidet_rapport WHERE group_id='g1'").fetchone()[0])
    assert data["margin_retning"] == "bedre"
    con.close()
