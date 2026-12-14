import sqlite3
from datetime import datetime
from types import SimpleNamespace

from src.hjerne import signallogg as sl
from src.marked import Serie
from src.sources.prices import uferdig_dag


def _serie(opens, lows, closes):
    n = len(opens)
    return Serie([f"2026-12-{d:02d}" for d in range(1, n + 1)], opens, [None] * n, lows, closes, [10_000_000] * n,
                 [None] * n)


def _forslag(nokkel, limit, stopp):
    return {"nokkel": nokkel, "anbefalt": 1, "slug": "x", "navn": "X", "yahoo": "X.OL", "publisert": "2026-11-30",
            "pred": 0.01, "sikkerhet": 0.7, "siste_kurs": 100, "limit": limit, "stopp": stopp, "belop": 12_500,
            "inn_dato": "2026-12-01"}


def test_logg_fryser_forste_versjon_og_regner_utfall_som_ekte_ordre():
    con = sqlite3.connect(":memory:")
    p = SimpleNamespace(horisont=2, stopp_atr=2.0, min_edge=0.005, min_sikkerhet=0.6)
    assert sl.logg(con, "kort", [_forslag("a", 101, 95), _forslag("b", 99, 95), _forslag("c", 101, 97)], p) == 3
    # Samme forslag med ny kurs: endrer ingenting.
    assert sl.logg(con, "kort", [{**_forslag("a", 120, 90)}], p) == 0
    kurser = {"X.OL": _serie([100, 101, 102], [99, 100, 101], [101, 102, 104])}
    sl.evaluer(con, kurser)
    st = dict(con.execute("SELECT nokkel, status FROM signal_logg"))
    assert st == {"a": "solgt", "b": "ikke fylt", "c": "solgt"}
    ut = con.execute("SELECT ut, limit_pris FROM signal_logg WHERE nokkel = 'a'").fetchone()
    assert ut == (104, 101)
    # Stopp: laveste kurs under stoppnivået.
    kurser = {"X.OL": _serie([100, 96, 102], [99, 94, 101], [101, 95, 104])}
    con.execute("UPDATE signal_logg SET status = 'venter'")
    sl.evaluer(con, kurser)
    assert con.execute("SELECT status, ut FROM signal_logg WHERE nokkel = 'a'").fetchone() == ("stoppet", 95)
    assert sl.sammendrag(con)["kort"]["anbefalt"] == 3


def test_dagens_bar_er_uferdig_til_borsene_har_stengt():
    from src.config import TZ

    assert uferdig_dag(datetime(2026, 12, 15, 15, 2, tzinfo=TZ)) == "2026-12-15"
    assert uferdig_dag(datetime(2026, 12, 15, 20, 30, tzinfo=TZ)) is None
