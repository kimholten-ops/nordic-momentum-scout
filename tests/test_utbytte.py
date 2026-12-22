from src import utbytte as u


def _data(utb, kurs=100.0, oms=1e7):
    mnd = [u._maaned("2015-01", k) for k in range(0, 140)]
    return u.Data(kurs={"A.OL": {m: kurs for m in mnd}, "B.OL": {m: kurs for m in mnd}},
                  oms={"A.OL": {m: oms for m in mnd}, "B.OL": {m: oms for m in mnd}},
                  utb={"A.OL": utb, "B.OL": [(f"{y}-05-01", 5.0) for y in range(2014, 2026)]},
                  fx={}, sektor={"A.OL": "Energy", "B.OL": "Energy"}, navn={"A.OL": "A", "B.OL": "B"})


def test_maaned_og_tolvmnd():
    assert u._maaned("2026-01", -1) == "2025-12" and u._maaned("2025-12", 1) == "2026-01"
    d = _data([(f"{y}-05-01", 4.0) for y in range(2014, 2026)])
    assert u.tolvmnd(d, "A.OL", "2025-06-01") == [4.0] * 5


def test_stabil_utbytter_godtas_og_engangsutbytte_avvises():
    d = _data([(f"{y}-05-01", 4.0) for y in range(2014, 2026)])
    v = u.vurder(d, "A.OL", "2025-06")
    assert v["utelatt"] == [] and abs(v["yield"] - 0.04) < 1e-9 and abs(v["rel"] - 1) < 1e-9
    spesial = [(f"{y}-05-01", 1.0) for y in range(2014, 2025)] + [("2025-05-01", 1.0), ("2025-05-02", 9.0)]
    assert "utbyttet svinger for mye (ekstraordinære utbytter)" in u.vurder(_data(spesial), "A.OL", "2025-06")["utelatt"]
    kutt = [(f"{y}-05-01", 4.0) for y in range(2014, 2025)] + [("2025-05-01", 1.0)]
    assert "utbyttet er kuttet" in u.vurder(_data(kutt), "A.OL", "2025-06")["utelatt"]
    assert "for lav omsetning" in u.vurder(_data([(f"{y}-05-01", 4.0) for y in range(2014, 2026)], oms=1e6),
                                         "A.OL", "2025-06")["utelatt"]


def test_velg_respekterer_sektorgrense():
    d = _data([(f"{y}-05-01", 4.0) for y in range(2014, 2026)])
    kand = [{"yahoo": "A.OL", "sektor": "Energy", "poeng": 0.05, "utelatt": []},
            {"yahoo": "B.OL", "sektor": "Energy", "poeng": 0.04, "utelatt": []}]
    p = u.Portefolje(antall={"B.OL": 10})
    assert u.velg(kand, p, d, "2025-05") is None  # Energy er allerede 100 %
    assert u.velg(kand, u.Portefolje(), d, "2025-05")["yahoo"] == "A.OL"


def test_irr_flat():
    kurve = [{"v": 3000 * 12}] * 12
    assert abs(u.irr(kurve, "v")) < 0.01


def test_varsle_hold_sender_bare_nye(monkeypatch):
    import sqlite3

    from src import hjerne_kjor as hk
    from src.hjerne import simuler

    sendt = []
    monkeypatch.setattr(hk, "send", lambda t, **k: sendt.append(t) or True)
    con = sqlite3.connect(":memory:")
    f = lambda n: {"nokkel": n, "anbefalt": 1, "pred": 0.02, "navn": n, "yahoo": "X.OL", "ut_dato": "2027-02-10",  # noqa: E731
                   "inn_dato": "2026-12-02", "limit": 10.0, "stopp": 8.0, "sikkerhet": 0.7, "beskrivelse": "test"}
    p = simuler.Param(horisont=50, stopp_atr=4.0)
    assert hk.varsle_hold(con, simuler.Resultat(forslag=[f("a")]), p) == 0  # første gang: bare merk
    assert hk.varsle_hold(con, simuler.Resultat(forslag=[f("a"), f("b")]), p) == 1
    assert "Langsiktig forslag: kjøp b" in sendt[0] and "Hold i 50 børsdager" in sendt[0]
    assert hk.varsle_hold(con, simuler.Resultat(forslag=[f("a"), f("b")]), p) == 0


def test_kortsiktige_forslag_sendes_ikke_som_standard(monkeypatch):
    import sqlite3

    from src import hjerne_kjor as hk

    sendt = []
    monkeypatch.setattr(hk, "send", lambda t, **k: sendt.append(t) or True)
    monkeypatch.setattr(hk, "HJERNE_KORT_PUSH", False)
    con = sqlite3.connect(":memory:")
    con.row_factory = sqlite3.Row
    con.execute("CREATE TABLE hjerne_forslag (nokkel TEXT, anbefalt INT, varslet INT, pred REAL)")
    con.execute("INSERT INTO hjerne_forslag VALUES ('a', 1, 0, 0.01), ('b', 0, 0, 0.0)")
    assert hk.varsle(con) == 0 and not sendt
    assert dict(con.execute("SELECT nokkel, varslet FROM hjerne_forslag").fetchall()) == {"a": 2, "b": 0}


def test_kontantkonto_beholder_restbelop():
    from src import utbytte as u

    rader = [{"dato": "2026-12-01", "belop": 2981.0}]
    # Etter desemberkjøpet: 19 kr igjen; januarkjøpet får 3 000 + 19 (+ utbytte).
    assert round(u._kontanter(rader, 0.0, "2026-12"), 2) == 19.0
    assert round(u._kontanter(rader, 50.0, "2027-01"), 2) == 3069.0
    assert u._innskudd([], "2027-01") == 0.0


def test_min_beholdning_stenger_sektor_og_aksje(tmp_path):
    from src import utbytte as u

    f = tmp_path / "b.csv"
    f.write_text("# dato: 2026-12-22\nyahoo,navn,sektor,andel\nENH.OL,SED,Energy,42\nAKRBP.OL,Aker BP,Energy,4\n"
                 "PARB.OL,Pareto,Financial Services,9\n", encoding="utf-8")
    mb = u.min_beholdning(f)
    assert mb["dato"] == "2026-12-22" and round(mb["sektorer"]["Energy"], 2) == 0.46
    k = [{"yahoo": "VAR.OL", "sektor": "Energy", "utelatt": []},
         {"yahoo": "PARB.OL", "sektor": "Financial Services", "utelatt": []},
         {"yahoo": "TEL.OL", "sektor": "Communication Services", "utelatt": []}]
    u.mot_beholdning(k, mb)
    assert "sektoren" in k[0]["utelatt"][0] and "aksjen" in k[1]["utelatt"][0] and not k[2]["utelatt"]


def test_kvalitet_utelater_utbytte_som_ikke_dekkes():
    from src import utbytte_kvalitet as q

    fx = {"NOK": 1.0, "USD": 10.0}
    bank = {"sektor": "Financial Services", "utelatt": []}
    q.vurder(bank, {"payoutRatio": 1.6, "returnOnEquity": 0.04, "freeCashflow": 9e9, "sharesOutstanding": 1e8,
                    "dividendRate": 8, "currency": "NOK", "financialCurrency": "NOK"}, fx)
    assert "160 %" in bank["utelatt"][0] and bank["kvalitet_faktor"] == 0.9
    rederi = {"sektor": "Industrials", "utelatt": []}  # høy utbetaling, men kontantstrømmen dekker (USD-regnskap)
    q.vurder(rederi, {"payoutRatio": 1.2, "returnOnEquity": 0.25, "freeCashflow": 1e9, "sharesOutstanding": 4e8,
                      "dividendRate": 15, "currency": "NOK", "financialCurrency": "USD", "tilbakekjop": 5e7,
                      "marketCap": 6e10}, fx)
    assert not rederi["utelatt"] and rederi["kvalitet_faktor"] == 1.1
    assert round(rederi["fcf_dekning"], 2) == 1.67 and round(rederi["tilbakekjop_yield"], 4) == 0.0083
    ukjent = {"sektor": "Energy", "utelatt": []}
    q.vurder(ukjent, None, fx)
    assert not ukjent["utelatt"] and ukjent["kvalitet_faktor"] == 1.0
