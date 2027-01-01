import json
import sqlite3
import unittest
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from src import utbytte as u, verdi_daglig as v
from src.config import TZ


class Daglig(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.sti = Path(tmp.name) / "nivaa.enc"
        self.boks = v.kryptering("test", "rom")
        self.send = Mock(return_value=True)
        self.con = sqlite3.connect(":memory:")
        self.addCleanup(self.con.close)
        self.con.executescript(u.SKJEMA + u.kvalitet.SKJEMA)

    def kjor(self, dag, kurs):
        na = datetime(2026, 12, dag, 20, tzinfo=TZ)
        k = dict(yahoo="TEST.OL", navn="Test", sektor="Industry", kurs=kurs, kursdato=na.date().isoformat(),
                 valuta="NOK", aar=[8]*5, rel=100/kurs, utelatt=[], payout=.6, roe=.15, fcf_dekning=1.2)
        k["yield"] = 8/kurs
        q = dict(currency="NOK", financialCurrency="NOK", dividendRate=8, trailingEps=10)
        self.con.execute("INSERT OR REPLACE INTO utbytte_status VALUES (1,?,?)",
                         (json.dumps(dict(oppdatert=na.isoformat(), kandidater=[k])), na.isoformat()))
        self.con.execute("INSERT OR REPLACE INTO utbytte_kvalitet VALUES ('TEST.OL',?,?)",
                         (na.isoformat(), json.dumps(q)))
        with patch("builtins.print"), patch.object(u, "_symboler", return_value=["TEST.OL"]), patch.object(u, "last"), \
             patch.object(v.verdi, "sammenlign", return_value={}):
            return v.daglig(self.con, na, self.sti, self.send, self.boks)

    def test_gjenbruk(self):
        self.assertEqual(self.kjor(14, 80), (1, 0, 0))
        self.assertNotIn(b"TEST.OL", self.sti.read_bytes())
        self.assertEqual(self.kjor(15, 70), (1, 1, 1))
        self.assertEqual(self.kjor(15, 70), (1, 1, 0))
        self.assertEqual(self.kjor(16, 70), (1, 1, 0))
        self.kjor(17, 80)
        self.boks = v.kryptering("ny", "rom")
        self.assertEqual(self.kjor(18, 70), (1, 1, 0))
        self.send.assert_called_once()

    def test_nytt_forsok(self):
        self.kjor(14, 80)
        self.send.side_effect = [False, True]
        with self.assertRaises(RuntimeError):
            self.kjor(15, 70)
        self.assertEqual(self.kjor(15, 70), (1, 1, 1))
