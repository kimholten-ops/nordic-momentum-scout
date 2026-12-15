"""Årsanslag per aksje fra Yahoo Finance, i aksjens handelsvaluta."""
from __future__ import annotations

import math
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta

from src import marked
from src.config import TZ


def valuta(symbol):
    return marked.VALUTA_ETTER_SUFFIKS.get(marked.suffiks(symbol))


def positiv(x):
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x) and x > 0


def les_anslag(symbol, info, na):
    """dividendRate er indikert årsbeløp. Regnskapsvaluta og trailing-felt kan avvike."""
    if info.get("symbol") != symbol or not valuta(symbol) or info.get("currency") != valuta(symbol):
        return None
    belop = info.get("dividendRate")
    if not positiv(belop) or not positiv(info.get("regularMarketTime")):
        return None
    sist = datetime.fromtimestamp(info["regularMarketTime"], TZ)
    if not na.date() - timedelta(days=5) <= sist.date() <= na.date():
        return None
    return belop


def hent(symboler, na):
    import yfinance as yf

    def les(symbol):
        try:
            return symbol, les_anslag(symbol, yf.Ticker(symbol).get_info(), na)
        except Exception as feil:
            print(f"Mangler utbytteanslag for {symbol} ({type(feil).__name__}).")
            return symbol, None

    with ThreadPoolExecutor(max_workers=3) as pool:
        return {s: v for s, v in pool.map(les, sorted(symboler)) if v is not None}


def valutakurser(valutaer, na):
    """Spotkurs for størrelsen på modellkjøpet. Manglende kurs skal aldri bli 1:1."""
    import yfinance as yf

    resultat = {"NOK": 1.0}
    for kode in sorted(valutaer - {"NOK"}):
        try:
            serie = yf.Ticker(f"{kode}NOK=X").history(period="5d", auto_adjust=False)["Close"].dropna()
            dato, verdi = serie.index[-1].date(), float(serie.iloc[-1])
            if na.date() - timedelta(days=4) <= dato <= na.date() and positiv(verdi):
                resultat[kode] = verdi
        except Exception as feil:
            print(f"Mangler valutakurs for {kode} ({type(feil).__name__}).")
    return resultat
