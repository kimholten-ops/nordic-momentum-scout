import json
import sqlite3
from datetime import date, datetime
from types import SimpleNamespace

import pytest

from src import marked, utbytte
from src.config import TZ
from src.hjerne import laering as l, signallogg


@pytest.fixture
def con():
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    c.executescript(signallogg.SKJEMA + utbytte.SKJEMA)
    l.init(c)
    yield c
    c.close()


def serie(datoer, siste=105):
    n = len(datoer)
    return marked.Serie(datoer, [100]*n, [110]*n, [90]*n, [100]*(n-1)+[siste], [1e6]*n,
                        [0]*(n-2)+[8, 2])


def kandidat(y="A.OL"):
    return dict(yahoo=y, navn="A", utelatt=[], forventet=2, omsetning=7e6)


def rapport():
    return dict(type="valg", tidspunkt="2026-12-15T11:10+01:00", budsjett=3000,
                alternativer=[kandidat()], allerede_kjopt=False)


def test_utbytte_bevarer_alle_og_fryser_arsanslaget(con):
    r = rapport()
    alle = [kandidat(f"{n}.OL") for n in "ABCDE"]
    alle[-1]["utelatt"] = ["for lav omsetning"]
    l.utbytte(con, {**r, "type": "forelopig"}, alle, alle[:4])
    assert not l.sammendrag(con)["oversikt"]
    l.utbytte(con, r, alle, alle[:4])
    alle[0]["forventet"] = 3
    l.utbytte(con, r, alle, alle[::-1])
    assert con.execute("SELECT COUNT(*) FROM laering_maal").fetchone()[0] == 30
    assert [tuple(x) for x in con.execute("SELECT rang,gruppe,prognose,grunn FROM laering_valg ORDER BY yahoo")] == [
        (1, "førstevalg", 2, None), (2, "alternativ", 2, None), (3, "alternativ", 2, None),
        (4, "alternativ", 2, None), (None, "utelatt", 2, "for lav omsetning")]
    assert con.execute("SELECT COUNT(*) FROM utbytte_kjop").fetchone()[0] == 0


@pytest.mark.parametrize("samme,antall", [(True, 2), (False, 1)])
def test_ingen_etterkonstruert_rangering(con, samme, antall):
    r = rapport()
    status = dict(oppdatert=r["tidspunkt"] if samme else "2026-12-16T18:00+01:00", vurdering=r,
                  kandidater=[kandidat(), dict(kandidat("B.OL"), forventet=None)])
    con.execute("INSERT INTO utbytte_vurdering VALUES ('2026-12','valg',?,NULL)", (json.dumps(r),))
    con.execute("INSERT INTO utbytte_status VALUES (1,?,NULL)", (json.dumps(status),))
    l.importer_utbytte(con)
    l.importer_utbytte(con)
    assert con.execute("SELECT COUNT(*) FROM laering_valg").fetchone()[0] == antall
    if samme:
        assert con.execute("SELECT gruppe FROM laering_valg WHERE yahoo='B.OL'").fetchone()[0] == "ukjent"


def test_en_hendelse_og_samme_maleregler(con):
    na = datetime(2026, 12, 15, 15, tzinfo=TZ)
    f = dict(nokkel="nyhet:1", slug="a", navn="A", yahoo="A.OL", publisert="2026-12-12",
             pred=0.02, sikkerhet=0.7, filter=None, anbefalt=0, siste_kurs=11, inn_dato="2026-12-14",
             limit=12, stopp=9, belop=10000, bidrag=[])
    modeller = [(SimpleNamespace(horisont=h), SimpleNamespace(forslag=[dict(f, anbefalt=int(h==20))]))
                for h in (5, 20, 50)]
    signallogg.logg(con, "kort", [f], modeller[0][0], na)
    signallogg.logg(con, "hold", [f], modeller[-1][0], na)
    l.oppdater(con, {}, modeller, [], na)
    signallogg.logg(con, "kort", [dict(f, anbefalt=1, pred=.7)], modeller[0][0], na.replace(hour=16))
    l.oppdater(con, {}, modeller, [], na.replace(hour=16))
    assert [tuple(x) for x in con.execute("SELECT periode,gruppe,prognose FROM laering_maal ORDER BY periode")] == [
        ("1d", "utelatt", None), ("20d", "valgt", .02), ("3m", "utelatt", None),
        ("50d", "utelatt", .02), ("5d", "utelatt", .02)]
    datoer = ["2026-12-14","2026-12-15","2026-12-16","2026-12-17"]
    kurser = {"A.OL": serie(datoer)}
    l.evaluer(con, kurser, na.replace(day=17, hour=17))
    assert not con.execute("SELECT 1 FROM laering_maal WHERE status!='venter'").fetchone()
    l.evaluer(con, kurser, na.replace(day=17, hour=19))
    r = con.execute("SELECT * FROM laering_maal WHERE periode='1d'").fetchone()
    assert r["inn_dato"] == "2026-12-16" and r["utbytte"] == 2
    assert r["status"] == "mangler indeks" and r["mer"] is None
    k = con.execute("SELECT kostnad FROM laering_valg").fetchone()[0]
    assert r["netto"] == pytest.approx(.07 - k)
    kurser["OSEBX.OL"] = serie(datoer, 102)
    l.evaluer(con, kurser, na.replace(day=17, hour=19))
    kurser["A.OL"].close[-1] = 55
    l.evaluer(con, kurser, na.replace(day=18, hour=19))
    g = next(x for x in l.sammendrag(con)["grupper"] if x["periode"] == "1d")
    assert g["mer"] == pytest.approx(.05 - k) and g["slo_bors"] == 1 and g["treff"] == 1


def test_kalendermnd_og_forventet_utbytte(con):
    assert l._etter_maaneder(date(2024, 2, 29), 12) == date(2025, 2, 28)
    l.utbytte(con, rapport(), [kandidat()], [kandidat()])
    datoer = ["2026-12-16", "2027-12-16"]
    kurser = {"A.OL": serie(datoer), "OSEBX.OL": serie(datoer)}
    l.evaluer(con, kurser, datetime(2027, 12, 17, 19, tzinfo=TZ))
    g = next(x for x in l.sammendrag(con)["grupper"] if x["periode"] == "12m")
    assert g["utbytter"] == 1 and g["utbytteavvik"] == 0
    assert g["slo_bors"] == 0 and g["treff"] == 1


def test_utvalg_bevarer_forste_observasjon_og_skiller_filtrerte(con):
    na = datetime(2026, 12, 15, 12, tzinfo=TZ)
    k = dict(nokkel="nyhet:3", navn="A", yahoo="A.OL", status="venter", anbefaling="kjøp", rang=1,
             kort=dict(dager=5, forventet=.01), lang=dict(dager=20, forventet=.05))
    kontekst = [k, dict(k, nokkel="nyhet:4", yahoo="B.ST", filter="lav likviditet"),
                dict(k, nokkel="nyhet:5", status="sen")]
    con.execute("CREATE TABLE hjerne_status (id INTEGER, oppdatert TEXT, data TEXT)")
    con.execute("INSERT INTO hjerne_status VALUES (1,?,?)",
                (na.isoformat(), json.dumps({"kandidater": kontekst})))
    l.oppdater(con, {}, [], [], na.replace(hour=14), [dict(k, anbefaling="unngå")])
    s = l.sammendrag(con)
    assert s["oversikt"][0]["antall"] == 2
    assert {r["gruppe"] for r in s["siste"]["utvalg"]} == {"filtrert", "kjøp"}
    assert {r["valuta"] for r in s["siste"]["utvalg"]} == {"NOK", "SEK"}
    assert {r["tidspunkt"] for r in s["siste"]["utvalg"]} == {na.isoformat()}
    assert {tuple(r) for r in con.execute("SELECT periode, prognose FROM laering_maal")} == {
        ("1d", None), ("5d", .01), ("20d", .05), ("3m", None)}


def test_hull_i_kursene_utsetter_resultatet(con):
    na = datetime(2026, 12, 23, 19, tzinfo=TZ)
    l.utbytte(con, rapport(), [kandidat()], [kandidat()])
    r = dict(con.execute("SELECT * FROM laering_valg").fetchone(), periode="1d")
    dager = ["2026-12-16", "2026-12-17", "2026-12-18"]
    kurser = {"OSEBX.OL": serie(dager)}
    for brudd in [dager[1:], dager[::2]]:
        kurser["A.OL"] = serie(brudd)
        assert l.maal(r, kurser, na.date().isoformat()) == {"status": "mangler kurs"}
    kurser["A.OL"] = serie(dager)
    assert l.maal(r, kurser, na.date().isoformat())["status"] == "ferdig"


def test_feil_i_logg_berorer_ikke_maanedsvalget(con, capsys):
    r = rapport()
    con.execute("INSERT INTO utbytte_vurdering VALUES ('2026-12','valg',?,NULL)", (json.dumps(r),))
    with l.isolert(con):
        l.utbytte(con, r, [kandidat(), dict(kandidat("B.OL"), kurs=float("nan"))], [kandidat()])
    assert con.execute("SELECT COUNT(*) FROM utbytte_vurdering").fetchone()[0] == 1
    assert con.execute("SELECT COUNT(*) FROM laering_valg").fetchone()[0] == 0
    assert "Læringsloggen ble ikke oppdatert" in capsys.readouterr().out


def test_avvent_uten_saldo_lagrer_fortsatt_kandidater(con):
    r = dict(rapport(), type="avvent", budsjett=0, alternativer=[])
    l.utbytte(con, r, [kandidat()], [])
    assert l.sammendrag(con)["siste"]["utbytte"][0]["gruppe"] == "utelatt"
    assert con.execute("SELECT COUNT(*) FROM utbytte_kjop").fetchone()[0] == 0
