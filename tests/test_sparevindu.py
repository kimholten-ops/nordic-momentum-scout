import json
from datetime import datetime, timezone

import pytest

from src import db, intradag, notify, utbytte as u, utbytte_anslag as kilde, utbytte_vindu as v
from src.config import TZ


def tid(dag=15, time=11):
    return datetime(2026, 12, dag, time, tzinfo=TZ)


@pytest.fixture
def konto(tmp_path, monkeypatch):
    monkeypatch.setattr(u, "BELOP", 3000)
    monkeypatch.setattr(u, "KURTASJE_KR", 29)
    monkeypatch.setattr(kilde, "hent", lambda symboler, na: {y: 5 for y in symboler})
    monkeypatch.setattr(kilde, "valutakurser", lambda koder, na: {"NOK": 1})
    meldinger = []
    monkeypatch.setattr(notify, "send", lambda tekst, push: meldinger.append(tekst) or True)
    with db.session(tmp_path / "test.db") as c:
        c.executescript(u.SKJEMA + intradag.SKJEMA)
        d = u.Data({}, {}, {}, {}, {}, {})
        for y in ("A.OL", "B.OL"):
            d.kurs[y] = {u._maaned("2026-12", -i): 100 for i in range(1, 100)}
            d.oms[y] = {"2026-10": 1e7, "2026-11": 1e7}
            d.utb[y] = [(f"{a}-04-01", 5) for a in range(2014, 2027)]
            d.sektor[y] = y[0]
            c.execute("INSERT INTO kurser(yahoo,dato,close) VALUES (?, '2026-12-14', 100)", (y,))
        c.execute("INSERT INTO intradag(yahoo,dato,tid,sist) VALUES ('A.OL','2026-12-15','10:45', 80)")
        monkeypatch.setattr(u, "_symboler", lambda con, dato: list(d.kurs))
        monkeypatch.setattr(u, "last", lambda con: d)
        monkeypatch.setattr(u, "_trenger_henting", lambda con, na: False)
        yield c, meldinger


def status(c):
    return json.loads(c.execute("SELECT data FROM utbytte_status").fetchone()[0])


def test_vindu_tid_saldo_og_gjentakelse(konto):
    c, sendt = konto
    for dag in (1, 14, 15):
        u.kjor(c, tid(dag, 9))
        assert status(c)["portefolje"]["innskutt"] == (3000 if dag == 15 else 0)
        assert not sendt and not status(c)["portefolje"]["kjop"]
    u.kjor(c, tid(15, 10).astimezone(timezone.utc).replace(minute=50))
    r = status(c)
    assert r["forslag"]["direkte"] == 5/80
    assert r["forslag"]["tid"] == "10:45"
    assert r["portefolje"]["kontanter"] == 11
    assert len(r["vurdering"]["alternativer"]) == 1
    for dag in (15, 16, 17, 18):
        u.kjor(c, tid(dag, 20))
    assert len(sendt) == 1 and "6,25 %" in sendt[0]
    assert status(c)["forslag"] == r["forslag"]
    assert len(status(c)["portefolje"]["kjop"]) == 1


def test_forste_gamle_kjop_staar(konto):
    c, sendt = konto
    c.execute("INSERT INTO utbytte_kjop VALUES ('2026-12-01','B.OL',18,164,2981,'forslag')")
    u.kjor(c, tid())
    assert "Kun sammenligning" in sendt[0]
    assert status(c)["portefolje"]["kontanter"] == 19
    assert status(c)["maanedens_kjop"]["yahoo"] == "B.OL"
    assert status(c)["forslag"]["yahoo"] == "A.OL"
    assert len(status(c)["portefolje"]["kjop"]) == 1


def test_ingen_gyldig_kurs_ingen_fyll(konto):
    c, sendt = konto
    u.kjor(c, tid(15, 16))
    assert status(c)["vurdering"]["type"] == "forelopig"
    assert status(c)["portefolje"]["kjop"] == []
    u.kjor(c, tid(17, 20))
    assert status(c)["vurdering"]["type"] == "avvent"
    assert len(sendt) == 2
    c.execute("INSERT INTO kurser(yahoo,dato,close) VALUES ('A.OL','2026-12-18', 100)")
    u.kjor(c, tid(18, 20))
    assert not status(c)["portefolje"]["kjop"]
    assert v.innskudd(c, datetime(2027, 1, 15), []) == 6000


def test_helg_og_ny_kurs_mandag(konto):
    c, sendt = konto
    c.execute("UPDATE kurser SET dato='2026-11-13'")
    for dag in (15, 15):
        u.kjor(c, datetime(2026, 11, dag, 12, tzinfo=TZ))
    assert len(sendt) == 1 and "Foreløpig" in sendt[0]
    assert "2026-11-13" in sendt[0] and not status(c)["portefolje"]["kjop"]
    c.execute("UPDATE intradag SET dato='2026-11-16'")
    u.kjor(c, datetime(2026, 11, 16, 11, tzinfo=TZ))
    assert len(sendt) == 2 and status(c)["maanedens_kjop"]["dato"] == "2026-11-16"


def test_nytt_varselforsok_uten_nytt_kjop(konto, monkeypatch):
    c, sendt = konto
    with monkeypatch.context() as m:
        m.setattr(notify, "send", lambda *a, **kw: False)
        assert not u.kjor(c, tid())["varslet"]
    for _ in range(2):
        u.kjor(c, tid(), hurtig=True)
    assert len(sendt) == 1 and c.execute("SELECT COUNT(*) FROM utbytte_kjop").fetchone()[0] == 1


def test_arsanslag_og_valuta(konto, monkeypatch):
    c, sendt = konto
    info = dict(symbol="A.OL", currency="NOK", dividendRate=4, regularMarketTime=tid().timestamp())
    assert kilde.les_anslag("A.OL", info, tid()) == 4
    for feil in (dict(currency="USD"), dict(symbol="B.OL"), dict(dividendRate=float("nan")),
                 dict(dividendRate=None, trailingAnnualDividendRate=4), dict(regularMarketTime=1)):
        assert kilde.les_anslag("A.OL", {**info, **feil}, tid()) is None
    monkeypatch.setattr(kilde, "hent", lambda syms, na: {"A.OL": 2})
    u.kjor(c, tid())
    assert not sendt and not status(c)["portefolje"]["kjop"]
    monkeypatch.setattr(kilde, "hent", lambda syms, na: {"A.OL": 4})
    u.kjor(c, tid(15, 12))
    assert status(c)["forslag"]["direkte"] == 0.05


def test_faller_videre_og_begrenser_andel():
    p = u.Portefolje(antall={str(i)+".OL": 10 for i in range(12)})
    siste = {s: ("2026-12-15", 200) for s in p.antall}
    d = u.Data({}, {}, {}, {})
    k = dict(yahoo="A.HE", sektor="Finans", kurs=20, valuta="EUR", forventet=1.2, utelatt=[])
    feil = dict(k, kurs=500, utelatt=[])
    valg = v.forslag([feil, k], p, d, siste, {"NOK": 1, "EUR": 11}, 3000)
    assert len(valg) == 1 and valg[0]["antall"] == 10 and valg[0]["kost"] == 2229
    assert valg[0]["aksjeandel"] <= 1/12 and valg[0]["brutto"] == 132
