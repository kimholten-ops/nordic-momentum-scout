"""Utbyttekvalitet: dekker overskudd og kontantstrøm utbyttet, og er selskapet lønnsomt?

Forskningen peker på utbetalingsgrad (andel av overskuddet som betales ut) som
den beste varsleren om utbyttekutt, og på lønnsomhet som det som skiller gode
høyutbytteaksjer fra feller. Tallene hentes fra Yahoo Finance (siste tolv
måneder, beregnet likt for alle selskaper), lagres i utbytte_kvalitet og
fornyes ukentlig. De kan ikke tilbaketestes (Yahoo gir bare dagens tall), så
reglene er bevisst forsiktige:

- Utelat: utbyttet er større enn overskuddet OG kontantstrømmen dekker det
  ikke (for banker og finans: bare overskuddet), eller underskudd uten
  kontantstrøm som dekker utbyttet.
- Rangering: avkastning på egenkapital (ROE) 15 % eller mer gir ×1,1,
  under 5 % gir ×0,9.
- Vis: utbetalingsgrad, ROE, kontantstrømdekning og tilbakekjøp siste år.
"""
from __future__ import annotations

import json
import math
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta

from src.config import TZ

SKJEMA = "CREATE TABLE IF NOT EXISTS utbytte_kvalitet (yahoo TEXT PRIMARY KEY, hentet TEXT NOT NULL, data TEXT NOT NULL)"
MAKS_ALDER = timedelta(days=7)
INFO_FELT = ("payoutRatio", "returnOnEquity", "profitMargins", "debtToEquity", "freeCashflow", "operatingCashflow",
             "sharesOutstanding", "dividendRate", "trailingEps", "bookValue", "marketCap", "currency", "financialCurrency", "sector")
ROE_HOY, ROE_LAV = 0.15, 0.05


def _tall(x):
    return float(x) if isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x) else None


def _hent_en(symbol: str) -> tuple[str, dict | None]:
    import yfinance as yf

    try:
        t = yf.Ticker(symbol)
        info = t.get_info()
        if info.get("symbol") != symbol:
            return symbol, None
        data = {k: info.get(k) for k in INFO_FELT}
        # Tilbakekjøp siste regnskapsår (negativt tall i kontantstrømoppstillingen), i regnskapsvaluta.
        try:
            cf = t.get_cashflow(freq="yearly")
            if "RepurchaseOfCapitalStock" in cf.index and cf.shape[1]:
                data["tilbakekjop"] = -float(cf.loc["RepurchaseOfCapitalStock"].iloc[0] or 0)
        except Exception:  # noqa: BLE001 — kontantstrøm er bonus, ikke krav
            pass
        return symbol, data
    except Exception as feil:  # noqa: BLE001
        print(f"Mangler kvalitetstall for {symbol} ({type(feil).__name__}).")
        return symbol, None


def hent(con, symboler: list[str], na: datetime | None = None) -> int:
    """Henter tall for symboler som mangler eller er eldre enn en uke."""
    con.executescript(SKJEMA)
    na = na or datetime.now(TZ)
    grense = (na - MAKS_ALDER).isoformat(timespec="seconds")
    ferske = {r[0] for r in con.execute("SELECT yahoo FROM utbytte_kvalitet WHERE hentet >= ?", (grense,))}
    mangler = sorted(set(symboler) - ferske)
    if not mangler:
        return 0
    try:  # mange nordiske selskaper rapporterer i USD
        from src import utbytte_anslag

        usd = utbytte_anslag.valutakurser({"USD"}, na).get("USD")
        if usd:
            con.execute("INSERT OR REPLACE INTO utbytte_kvalitet VALUES ('FX:USD', ?, ?)",
                        (na.isoformat(timespec="seconds"), json.dumps({"nok": usd})))
    except Exception as feil:  # noqa: BLE001
        print(f"Mangler USDNOK ({type(feil).__name__}).")
    with ThreadPoolExecutor(max_workers=3) as pool:
        res = list(pool.map(_hent_en, mangler))
    n = 0
    for symbol, data in res:
        if data:
            con.execute("INSERT OR REPLACE INTO utbytte_kvalitet VALUES (?, ?, ?)",
                        (symbol, na.isoformat(timespec="seconds"), json.dumps(data, default=str)))
            n += 1
    con.commit()
    return n


def les(con) -> dict[str, dict]:
    con.executescript(SKJEMA)
    return {y: {**json.loads(d), "hentet": h} for y, h, d in con.execute(
        "SELECT yahoo, hentet, data FROM utbytte_kvalitet WHERE yahoo NOT LIKE 'FX:%'")}


def fx_til_nok(con) -> dict[str, float]:
    """Siste valutakurser mot NOK: SEK/DKK/EUR fra månedsdata, USD lagret av hent()."""
    fx = {"NOK": 1.0}
    for kode in ("SEK", "DKK", "EUR"):
        r = con.execute("SELECT close FROM maanedsdata WHERE yahoo = ? ORDER BY maaned DESC LIMIT 1", (f"FX:{kode}",)).fetchone()
        if r and r[0]:
            fx[kode] = r[0]
    con.executescript(SKJEMA)
    r = con.execute("SELECT data FROM utbytte_kvalitet WHERE yahoo = 'FX:USD'").fetchone()
    if r:
        fx["USD"] = json.loads(r[0])["nok"]
    return fx


def vurder(k: dict, q: dict | None, fx: dict[str, float]) -> None:
    """Legger kvalitetstall, grunner og rangeringsfaktor på kandidaten k."""
    k["kvalitet_faktor"] = 1.0
    if not q:
        return
    payout, roe, eps = _tall(q.get("payoutRatio")), _tall(q.get("returnOnEquity")), _tall(q.get("trailingEps"))
    k.update(payout=payout, roe=roe, margin=_tall(q.get("profitMargins")))
    # Kontantstrømdekning: fri kontantstrøm / samlet utbytte, regnet om til samme valuta.
    fin, kurs_v = q.get("financialCurrency") or q.get("currency"), q.get("currency")
    rate = (fx.get(fin) / fx.get(kurs_v)) if fx.get(fin) and fx.get(kurs_v) else None
    fcf, aksjer, dps = _tall(q.get("freeCashflow")), _tall(q.get("sharesOutstanding")), _tall(q.get("dividendRate"))
    utbytte_tot = aksjer * dps if aksjer and dps else None
    k["fcf_dekning"] = fcf * rate / utbytte_tot if fcf is not None and rate and utbytte_tot else None
    tb, mcap = _tall(q.get("tilbakekjop")), _tall(q.get("marketCap"))
    k["tilbakekjop_yield"] = tb * rate / mcap if tb and rate and mcap else None
    finans = (k.get("sektor") or q.get("sector")) == "Financial Services"
    dekket_av_kontanter = (not finans) and k["fcf_dekning"] is not None and k["fcf_dekning"] >= 1.0
    if payout is not None and payout > 1.0 and not dekket_av_kontanter:
        k["utelatt"].append(f"utbyttet er {payout * 100:.0f} % av overskuddet siste år"
                            + ("" if finans else " og kontantstrømmen dekker det ikke"))
    elif eps is not None and eps < 0 and not dekket_av_kontanter:
        k["utelatt"].append("underskudd siste år, og kontantstrømmen dekker ikke utbyttet")
    if roe is not None:
        k["kvalitet_faktor"] = 1.1 if roe >= ROE_HOY else 0.9 if roe < ROE_LAV else 1.0
