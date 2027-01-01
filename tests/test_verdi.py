import json
import sqlite3
import unittest
from datetime import datetime, timedelta
from contextlib import closing
from unittest.mock import Mock, patch

from src import utbytte as u, verdi as v
from src.config import TZ


class VerdiTest(unittest.TestCase):
    def setUp(self):
        self.na = datetime(2026, 12, 15, 19, tzinfo=TZ)
        self.k = dict(yahoo="A.OL", navn="A", sektor="Industry", kurs=70, kursdato="2026-12-15",
                      valuta="NOK", aar=[8]*5, rel=100/70, utelatt=[], payout=.6, roe=.15, fcf_dekning=1.2)
        self.k["yield"] = 8/70
        self.q = dict(hentet=self.na.isoformat(), currency="NOK", financialCurrency="NOK",
                      dividendRate=8, trailingEps=10)
        self.con = sqlite3.connect(":memory:")
        self.addCleanup(self.con.close)

    def test_pris_og_forsiktighet(self):
        r = v.vurder(self.k, self.q, self.na)
        self.assertEqual(r["status"], "Innenfor")
        self.assertAlmostEqual(r["maks"], 75)
        self.assertEqual(self.k["utelatt"], [])
        r = v.vurder(self.k, {**self.q, "dividendRate": 7}, self.na)
        self.assertEqual(r["status"], "Følg")
        self.assertAlmostEqual(r["maks"], 65.625)
        self.assertEqual(v.pris({**self.k, "aar": [18, 8, 8, 8, 8]}, 70)["grunnlag"], 8)

    def test_profiler_og_tak(self):
        k = {**self.k, "aar": [8, 8, 7, 6.5, 6]}
        self.assertEqual(v.pris(k, 70)["profil"], "Utbyttevekst")
        self.assertEqual(v.pris({**k, "aar": [8, 8, 7, 7, 6.5]}, 70)["profil"], "Stabil")
        bank = {**self.k, "sektor": "Financial Services", "fcf_dekning": None}
        r = v.vurder(bank, {**self.q, "bookValue": 40}, self.na)
        self.assertEqual((r["status"], r["maks"]), ("Følg", 60))
        self.assertEqual(v.vurder(bank, self.q, self.na)["status"], "Utelatt")

    def test_stopp(self):
        for endring in ({"kursdato": "2026-12-14"}, {"fcf_dekning": .7}, {"payout": 1.2}, {"roe": None},
                        {"utelatt": ["du har allerede 20 % i aksjen"]}, {"aar": [6, 8, 8, 8, 8]}, {"rel": None}):
            r = v.vurder({**self.k, **endring}, self.q, self.na)
            self.assertEqual(r["status"], "Utelatt", endring)
            self.assertNotIn("20 % i aksjen", str(r))
        for endring in ({"currency": "EUR"}, {"financialCurrency": "SEK"}, {"trailingEps": -1},
                        {"dividendRate": float("nan")}, {"dividendRate": 4}, {"hentet": "ukjent"},
                        {"hentet": (self.na - timedelta(days=8)).isoformat()}):
            self.assertEqual(v.vurder(self.k, {**self.q, **endring}, self.na)["status"], "Utelatt", endring)

    def test_prisvarsel(self):
        send = Mock(side_effect=[False, True, True])
        r = v.vurder(self.k, self.q, self.na)
        def les(status, dag):
            v.kryss(self.con, [{**r, "status": status}], f"2026-12-{dag}", send)
        les("Innenfor", 15)
        les("Utelatt", 16)
        les("Innenfor", 17)
        send.assert_not_called()
        les("Følg", 18)
        for _ in range(3):
            les("Innenfor", 19)
        les("Innenfor", 20)
        self.assertEqual(send.call_count, 2)
        les("Følg", 21)
        les("Innenfor", 22)
        self.assertEqual(send.call_count, 3)

    def test_daglig_isolasjon(self):
        c = self.con
        self.assertEqual(v.les(c), {})
        c.executescript(u.SKJEMA + u.kvalitet.SKJEMA)
        c.execute("CREATE TABLE selskapsinfo(yahoo TEXT, sektor TEXT)")
        c.execute("CREATE TABLE selskaper(yahoo TEXT, navn TEXT)")
        status = json.dumps(dict(oppdatert=self.na.isoformat(), kandidater=[self.k]))
        c.execute("INSERT INTO utbytte_status VALUES (1,?,?)", (status, self.na.isoformat()))
        c.execute("INSERT INTO utbytte_kvalitet VALUES ('A.OL',?,?)", (self.q["hentet"], json.dumps(self.q)))
        with patch.object(u, "_symboler", return_value=["A.OL", "B.OL"]):
            send = Mock()
            with closing(sqlite3.connect(":memory:")) as arkiv:
                resultat = v.kjor(arkiv, self.na + timedelta(days=1), send, kilde=c)
                self.assertIn("historisk", resultat["status"])
                self.assertEqual(v.les(arkiv)["oppdatert"], self.na.isoformat())
                self.assertEqual(arkiv.execute("SELECT COUNT(*) FROM verdi_logg").fetchone()[0], 0)
                send.assert_not_called()
            for _ in range(2):
                self.assertEqual(v.kjor(c, self.na)["innenfor"], 1)
            self.assertIn("status", v.kjor(c, self.na + timedelta(days=1)))
        self.assertEqual(len(v.les(c)["rader"]), 2)
        self.assertEqual(c.execute("SELECT COUNT(*) FROM verdi_logg").fetchone()[0], 1)
        self.assertEqual(c.execute("SELECT data FROM utbytte_status").fetchone()[0], status)

    def test_historikk_med_og_uten_fremtidige_utbytter(self):
        mnd = [u._maaned("2012-01", i) for i in range(12 * 14)]
        priser = {m: 100 if m < "2024-12" else 70 for m in mnd}
        d = u.Data(kurs={"A.OL": priser, **{s: dict.fromkeys(mnd, 100) for s in u.REFERANSER}},
                   oms={"A.OL": dict.fromkeys(mnd, 1e8)}, fx={},
                   utb={"A.OL": [(f"{y}-05-01", 8) for y in range(2011, 2025)]})
        a = v.sammenlign(d, "2025-03", "2025-01")
        self.assertEqual(len(a["rader"]), 4)
        self.assertLess(a["rader"][0]["vent"], 3)
        self.assertEqual(a["innskutt"], 3 * u.BELOP)
        d.utb["A.OL"].append(("2025-04-01", 99))
        d._cache.clear()
        self.assertEqual(a, v.sammenlign(d, "2025-03", "2025-01"))
        del d.kurs["URTH"]["2025-02"]
        self.assertIn("feil", v.sammenlign(d, "2025-03", "2025-01"))
