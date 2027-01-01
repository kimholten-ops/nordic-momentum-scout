"""Kjøres i CI med Chrome og syntetiske data. Ingen nettverkstrafikk eller varsling."""
import shutil
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory

from playwright.sync_api import sync_playwright

from src import verdi
from src.config import TZ

na = datetime(2026, 12, 15, 19, tzinfo=TZ)
k = dict(yahoo="A.OL", navn="Test </script><script>throw 1</script>", sektor="Industry", kurs=70,
         kursdato="2026-12-15", valuta="NOK", aar=[8]*5, rel=100/70, utelatt=[], payout=.6,
         roe=.15, fcf_dekning=1.2)
k["yield"] = 8/70
q = dict(hentet=na.isoformat(), currency="NOK", financialCurrency="NOK", dividendRate=8, trailingEps=10)
r = verdi.vurder(k, q, na)
data = dict(oppdatert=na.isoformat(), rader=[r], test=dict(fra="2013-04", til="2026-11",
            belop=3000, innskutt=9000, rader=[dict(navn="Test", slutt=10000, aar=.04)]))
with TemporaryDirectory() as path, sync_playwright() as pw:
    verdi.lokal_visning(data, Path(path))
    browser = pw.chromium.launch(executable_path=shutil.which("google-chrome"))
    for bredde in (375, 1280):
        page = browser.new_page(viewport={"width": bredde, "height": 820})
        page.set_default_timeout(4000)
        feil = []
        page.on("pageerror", lambda e: feil.append(str(e)))
        page.goto((Path(path) / "Verdi.html").as_uri())
        kort = page.locator(".v-aksje summary")
        assert "Innenfor" in kort.inner_text()
        kort.click()
        assert "P/E 12" in page.locator(".v-info").inner_text()
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        page.get_by_label("Utbyttescenario").select_option("0.2")
        assert "Følg" in kort.inner_text()
        page.get_by_label("Søk").fill("ukjent")
        assert kort.count() == 0
        page.evaluate("u => verdiFane(null,u)", dict(oppdatert=na.isoformat(), kandidater=[k]))
        assert "Innenfor" in kort.inner_text()
        page.locator('input[type=file]').set_input_files(str(Path(path) / "verdi.json"))
        page.get_by_text("Historisk sammenligning").wait_for()
        assert not feil, feil
        page.close()
    browser.close()
print("Verdi OK på mobil og desktop")
