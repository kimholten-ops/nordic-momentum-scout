import sqlite3
from datetime import datetime

from src import beholdning_varsel as bv
from src.config import TZ


def test_innsidesalg_i_beholdning_varsles_en_gang(monkeypatch):
    con = sqlite3.connect(":memory:")
    con.row_factory = sqlite3.Row
    con.executescript("""
    CREATE TABLE selskaper (slug TEXT, yahoo TEXT);
    CREATE TABLE nyheter (id INTEGER, selskap_navn TEXT, url TEXT);
    CREATE TABLE innsidehandler (nyhet_id INTEGER, selskap_slug TEXT, publisert TEXT, gyldig INT, retning TEXT,
      instrument TEXT, er_korreksjon INT, person TEXT, rolle_tekst TEXT, rolle TEXT, antall REAL, verdi REAL, valuta TEXT);
    INSERT INTO selskaper VALUES ('aker-bp', 'AKRBP.OL'), ('equinor', 'EQNR.OL');
    INSERT INTO nyheter VALUES (1, 'Aker BP', 'u1'), (2, 'Equinor', 'u2'), (3, 'Aker BP', 'u3');
    INSERT INTO innsidehandler VALUES
      (1, 'aker-bp', '2026-12-21T09:00', 1, 'salg', 'aksje', 0, 'Ola', 'CFO', 'cfo', 2000, 610000, 'NOK'),
      (2, 'equinor', '2026-12-21T09:00', 1, 'salg', 'aksje', 0, 'Kari', 'CEO', 'ceo', 100, 25000, 'NOK'),
      (3, 'aker-bp', '2026-12-01T09:00', 1, 'salg', 'aksje', 0, 'Per', 'CEO', 'ceo', 100, 30000, 'NOK');
    """)
    beh = {"AKRBP.OL": {"yahoo": "AKRBP.OL", "navn": "Aker BP", "andel": 4.27}}
    monkeypatch.setattr(bv, "_beholdning", lambda: beh)
    sendt = []
    monkeypatch.setattr("src.notify.send", lambda t, **k: sendt.append((t, k)) or True)
    na = datetime(2026, 12, 22, 17, 0, tzinfo=TZ)
    assert bv.varsle(con, na, True) == 1
    assert "Aker BP" in sendt[0][0] and "610 000" in sendt[0][0] and sendt[0][1]["bare_kim"]
    assert bv.varsle(con, na, True) == 0  # ikke to ganger
