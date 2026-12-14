"""Utbyttesparing: et fast beløp hver måned i utbytteaksjer som er billige akkurat nå.

Regelen, bestemt før tilbaketesten:

1. Kandidater: aksjer som kan ligge på aksjesparekonto (src/ask.py), med
   minst 5 millioner kroner i snittlig dagsomsetning (så kursforskjellen
   mellom kjøp og salg er liten) og utbytte i hvert av de fem siste årene.
   Siste års utbytte må være minst halvparten av de to årene før (ikke kuttet),
   og beløpet må være noenlunde jevnt (variasjonskoeffisient over de fem
   årene, høyst 0,75), så ekstraordinære utbytter ikke ser ut som høy direkteavkastning.
   Lagt til etter første test, da Aker Solutions toppet listen på et engangsutbytte.
2. «Normalt utbytte» = medianen av de tre siste tolvmånedersperiodene, så et
   enkelt ekstraordinært utbytte ikke gir et falskt bilde.
3. Normal direkteavkastning = normalt utbytte / kurs. Godtas mellom 3 og 12 %
   (høyere enn 12 % betyr ofte at markedet venter kutt).
4. Prising: dagens normale direkteavkastning delt på aksjens egen median de
   siste fem årene. Over 1 = billigere enn vanlig for denne aksjen.
5. Poeng = direkteavkastning × relativ prising (begrenset til 0,5–1,5).
6. Hver måned kjøpes én aksje (kurtasjen er fast per handel): den med høyest
   poeng som ikke allerede er over 1/12 av porteføljen, i en sektor under 25 %.
   Utbytte som kommer inn, legges til neste kjøp. Ingenting selges.

Data: hele historikken fra Yahoo (sluttkurs per måned, snittomsetning og alle
utbytter), lagret i maanedsdata/utbytte_hist. Kildeskatt på utbytte fra
Sverige, Finland og Danmark regnes som 15 % (avtalesats; på ASK må det kreves
tilbake for å komme ned dit), norsk utbytte uten skatt.
"""
from __future__ import annotations

import json
import math
import statistics as st
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from src import ask, marked
from src.config import KURTASJE_KR, SLIPPAGE_ETTER_OMSETNING, TZ, env

BELOP = float(env("UTBYTTE_BELOP", "3000"))
MIN_OMSETNING = 5_000_000
YIELD_MIN, YIELD_MAKS = 0.03, 0.12
MAKS_SVINGNING = float(env("UTBYTTE_MAKS_SVINGNING", "0.75"))  # variasjonskoeffisient for de fem årene
MAKS_ANDEL_AKSJE = 1 / 12
MAKS_ANDEL_SEKTOR = 0.25
KILDESKATT = {".OL": 0.0, ".ST": 0.15, ".HE": 0.15, ".CO": 0.15}
FOND_KOSTNAD_AAR = 0.002  # indeksfond, årlig forvaltningshonorar (bare OSEBX; URTH har det i kursen)
ETTER_KJOP = True  # grensene gjelder andelen etter kjøpet (fra OPPSTART_AKSJER aksjer)
OPPSTART_AKSJER = 12
MIN_KJOP = 1000  # kr; mindre kjøp enn dette lønner seg ikke med kurtasjen
UTBETALING_DAGER = 21  # utbytte regnes som utbetalt ca. tre uker etter eksdato
TILBAKETEST_V = 3  # økes når tilbaketesten endres, så lagret resultat regnes på nytt

SKJEMA = """
CREATE TABLE IF NOT EXISTS maanedsdata (
    yahoo     TEXT NOT NULL,
    maaned    TEXT NOT NULL,      -- YYYY-MM
    close     REAL NOT NULL,      -- siste sluttkurs i måneden (lokal valuta, splittjustert)
    omsetning REAL,               -- snitt dagsomsetning i måneden, NOK
    PRIMARY KEY (yahoo, maaned)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS utbytte_hist (
    yahoo TEXT NOT NULL,
    dato  TEXT NOT NULL,          -- eksdato
    belop REAL NOT NULL,          -- per aksje, lokal valuta, splittjustert
    PRIMARY KEY (yahoo, dato)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS utbytte_kjop (
    dato     TEXT NOT NULL,
    yahoo    TEXT NOT NULL,
    antall   REAL NOT NULL,
    kurs     REAL NOT NULL,       -- lokal valuta
    belop    REAL NOT NULL,       -- NOK inkl. kurtasje
    kilde    TEXT NOT NULL,       -- forslag | bekreftet
    PRIMARY KEY (dato, yahoo)
);
CREATE TABLE IF NOT EXISTS utbytte_status (id INTEGER PRIMARY KEY CHECK (id = 1), data TEXT NOT NULL, oppdatert TEXT);
"""
FX_SYM = {"EURNOK": "EURNOK=X", "USDNOK": "USDNOK=X", "USDSEK": "USDSEK=X", "EURDKK": "EURDKK=X"}
REFERANSER = {"OSEBX.OL": "Oslo Børs (OSEBX, indeksfond)", "URTH": "Verden (MSCI World, indeksfond)"}


# ---------------------------------------------------------------- henting

def _symboler(con) -> list[str]:
    status = ask.beregn(con)
    fersk = {r[0] for r in con.execute("SELECT yahoo FROM kurser WHERE dato >= date('now', '-14 days') GROUP BY yahoo")}
    return sorted({r[1] for r in con.execute("SELECT slug, yahoo FROM selskaper WHERE aktiv = 1 AND yahoo LIKE '%.%'")
                   if status.get(r[0], (None,))[0] == ask.JA and r[1] in fersk})


def hent(con) -> dict:
    """Hele historikken fra Yahoo: månedskurser, snittomsetning og utbytter."""
    import pandas as pd
    import yfinance as yf

    con.executescript(SKJEMA)
    syms = _symboler(con)
    fx = yf.download(list(FX_SYM.values()), period="max", interval="1d", progress=False, auto_adjust=False)["Close"]
    fxm = fx.resample("ME").last().ffill()
    nok = {".OL": None, ".ST": fxm["USDNOK=X"] / fxm["USDSEK=X"], ".CO": fxm["EURNOK=X"] / fxm["EURDKK=X"],
           ".HE": fxm["EURNOK=X"], ".US": fxm["USDNOK=X"]}
    rader_m, rader_u = [], []
    for start in range(0, len(syms), 120):
        gruppe = syms[start:start + 120]
        df = yf.download(gruppe, period="max", interval="1d", actions=True, auto_adjust=False, group_by="ticker",
                         progress=False, threads=True)
        for s in gruppe:
            try:
                d = df[s].dropna(subset=["Close"])
            except KeyError:
                continue
            if d.empty:
                continue
            d.index = d.index.tz_localize(None) if d.index.tz is not None else d.index
            m = pd.DataFrame({"close": d["Close"].resample("ME").last(),
                              "oms": (d["Close"] * d["Volume"]).resample("ME").mean()}).dropna(subset=["close"])
            kurs = nok.get(marked.suffiks(s) or ".OL")
            if kurs is not None:
                m["oms"] = m["oms"] * kurs.reindex(m.index, method="ffill")
            rader_m += [(s, i.strftime("%Y-%m"), float(r.close), None if pd.isna(r.oms) else float(r.oms))
                        for i, r in m.iterrows()]
            rader_u += [(s, i.date().isoformat(), float(v)) for i, v in d["Dividends"].items() if v and v > 0]
    for s, navn in REFERANSER.items():
        d = yf.download(s, period="max", interval="1d", progress=False, auto_adjust=True)["Close"]
        d = (d[s] if hasattr(d, "columns") else d).dropna()
        d.index = d.index.tz_localize(None) if d.index.tz is not None else d.index
        mm = d.resample("ME").last().dropna()
        if s == "URTH":  # USD -> NOK
            mm = mm * fxm["USDNOK=X"].reindex(mm.index, method="ffill")
        rader_m += [(s, i.strftime("%Y-%m"), float(v), None) for i, v in mm.items()]
    rader_m += [(f"FX:{k}", i.strftime("%Y-%m"), float(v), None) for k in ("SEK", "DKK", "EUR")
                for i, v in {"SEK": nok[".ST"], "DKK": nok[".CO"], "EUR": nok[".HE"]}[k].dropna().items()]
    con.executemany("INSERT OR REPLACE INTO maanedsdata VALUES (?,?,?,?)", rader_m)
    con.executemany("INSERT OR REPLACE INTO utbytte_hist VALUES (?,?,?)", rader_u)
    con.commit()
    return {"aksjer": len(syms), "maaneder": len(rader_m), "utbytter": len(rader_u)}


# ---------------------------------------------------------------- data og poeng

@dataclass
class Data:
    kurs: dict[str, dict[str, float]]            # yahoo -> maaned -> close
    oms: dict[str, dict[str, float]]             # yahoo -> maaned -> NOK
    utb: dict[str, list[tuple[str, float]]]      # yahoo -> [(dato, belop)]
    fx: dict[str, dict[str, float]]              # "SEK"/"DKK"/"EUR" -> maaned -> NOK
    sektor: dict[str, str] = field(default_factory=dict)
    navn: dict[str, str] = field(default_factory=dict)
    _cache: dict = field(default_factory=dict, repr=False)


def last(con) -> Data:
    kurs, oms, utb, fx = {}, {}, {}, {}
    for y, m, c, o in con.execute("SELECT yahoo, maaned, close, omsetning FROM maanedsdata"):
        if y.startswith("FX:"):
            fx.setdefault(y[3:], {})[m] = c
        else:
            kurs.setdefault(y, {})[m] = c
            if o is not None:
                oms.setdefault(y, {})[m] = o
    for y, d, b in con.execute("SELECT yahoo, dato, belop FROM utbytte_hist ORDER BY dato"):
        utb.setdefault(y, []).append((d, b))
    sektor = {y: s for y, s in con.execute("SELECT yahoo, sektor FROM selskapsinfo WHERE sektor IS NOT NULL")}
    navn = {y: n for y, n in con.execute("SELECT yahoo, navn FROM selskaper WHERE yahoo IS NOT NULL")}
    return Data(kurs, oms, utb, fx, sektor, navn)


def _maaned(m: str, delta: int) -> str:
    a, b = int(m[:4]), int(m[5:]) + delta
    a += (b - 1) // 12
    return f"{a:04d}-{(b - 1) % 12 + 1:02d}"


def nok_kurs(d: Data, yahoo: str, m: str) -> float:
    valuta = {".ST": "SEK", ".CO": "DKK", ".HE": "EUR"}.get(marked.suffiks(yahoo) or "")
    if not valuta:
        return 1.0
    serie = d.fx.get(valuta) or {}
    for k in range(4):
        if _maaned(m, -k) in serie:
            return serie[_maaned(m, -k)]
    return marked.INNSIDE_FX_NOK.get(valuta, 1.0) if hasattr(marked, "INNSIDE_FX_NOK") else 1.0


def tolvmnd(d: Data, yahoo: str, til: str) -> list[float]:
    """Utbytte i de fem siste tolvmånedersperiodene før `til` (YYYY-MM-DD, eksklusiv)."""
    liste = d.utb.get(yahoo) or []
    t = date.fromisoformat(til)
    ut = []
    for k in range(5):
        slutt = t.replace(year=t.year - k)
        start = t.replace(year=t.year - k - 1)
        ut.append(sum(b for dd, b in liste if start.isoformat() <= dd < slutt.isoformat()))
    return ut


def normal_yield(d: Data, yahoo: str, m: str, kurs: float | None = None) -> tuple[float | None, list[float]]:
    """(normal direkteavkastning, de fem tolvmånedersbeløpene) ved inngangen til måned m."""
    if kurs is None and (yahoo, m) in d._cache:
        return d._cache[(yahoo, m)]
    til = f"{m}-01"
    p = kurs if kurs is not None else d.kurs.get(yahoo, {}).get(_maaned(m, -1))
    aar = tolvmnd(d, yahoo, til)
    ut = (None, aar) if not p or p <= 0 else (st.median(aar[:3]) / p, aar)
    if kurs is None:
        d._cache[(yahoo, m)] = ut
    return ut


def vurder(d: Data, yahoo: str, m: str, kurs: float | None = None) -> dict | None:
    """Alt vi vet om aksjen ved inngangen til måned m (eller nå, med `kurs`)."""
    y, aar = normal_yield(d, yahoo, m, kurs)
    oms = d.oms.get(yahoo, {}).get(_maaned(m, -1))
    historikk = [x for k in range(1, 61) if (x := normal_yield(d, yahoo, _maaned(m, -k))[0])]
    info = {"yahoo": yahoo, "navn": d.navn.get(yahoo, yahoo), "sektor": d.sektor.get(yahoo) or "ukjent",
            "yield": y, "aar": aar, "omsetning": oms}
    grunner = []
    if not all(a > 0 for a in aar):
        grunner.append("ikke utbytte alle de fem siste årene")
    elif aar[0] < 0.5 * max(aar[1], aar[2]):
        grunner.append("utbyttet er kuttet")
    elif st.pstdev(aar) / st.mean(aar) > MAKS_SVINGNING:
        grunner.append("utbyttet svinger for mye (ekstraordinære utbytter)")
    if oms is None or oms < MIN_OMSETNING:
        grunner.append("for lav omsetning")
    if y is None or not (YIELD_MIN <= y <= YIELD_MAKS):
        grunner.append("direkteavkastning utenfor 3–12 %")
    if len(historikk) < 36:
        grunner.append("for kort historikk")
    rel = y / st.median(historikk) if y and len(historikk) >= 36 and st.median(historikk) > 0 else None
    info.update(rel=rel, poeng=(y * max(0.5, min(1.5, rel))) if y and rel else None, utelatt=grunner)
    return info


# ---------------------------------------------------------------- portefølje

@dataclass
class Portefolje:
    antall: dict[str, float] = field(default_factory=dict)
    kontanter: float = 0.0
    innskutt: float = 0.0
    kjop: list[dict] = field(default_factory=list)
    utbytte_mottatt: float = 0.0
    opptjent: list = field(default_factory=list)  # (betalingsdato, beløp): utbytte etter eksdato, ikke utbetalt

    def aksjeverdi(self, d: Data, m: str) -> float:
        return sum(a * _kurs(d, y, m) * nok_kurs(d, y, m) for y, a in self.antall.items())

    def verdi(self, d: Data, m: str) -> float:
        return self.kontanter + sum(b for _, b in self.opptjent) + self.aksjeverdi(d, m)

    def andeler(self, d: Data, m: str) -> tuple[dict[str, float], dict[str, float]]:
        tot = self.verdi(d, m) or 1.0
        per = {y: a * _kurs(d, y, m) * nok_kurs(d, y, m) / tot for y, a in self.antall.items()}
        sek: dict[str, float] = {}
        for y, v in per.items():
            sek[d.sektor.get(y) or "ukjent"] = sek.get(d.sektor.get(y) or "ukjent", 0) + v
        return per, sek


def _kurs(d: Data, y: str, m: str) -> float:
    serie = d.kurs.get(y, {})
    for k in range(6):
        if _maaned(m, -k) in serie:
            return serie[_maaned(m, -k)]
    return 0.0


def velg(kandidater: list[dict], p: Portefolje, d: Data, m: str, belop: float | None = None,
         etter_kjop: bool | None = None) -> dict | None:
    """Beste kandidat innenfor grensene. Med `belop` og etter_kjop sjekkes andelene slik de blir
    ETTER kjøpet, men først når porteføljen har OPPSTART_AKSJER aksjer (før det er 1/12 umulig)."""
    etter_kjop = ETTER_KJOP if etter_kjop is None else etter_kjop
    andel, sektor = p.andeler(d, m) if p.antall else ({}, {})
    tot = p.aksjeverdi(d, m) if p.antall else 0.0
    etter = etter_kjop and belop and len(p.antall) >= OPPSTART_AKSJER and tot > 0
    for k in sorted((k for k in kandidater if not k["utelatt"] and k["poeng"]), key=lambda k: -k["poeng"]):
        if etter:
            # Kjøp for høyst så mye at aksjen og sektoren holder seg under grensene etterpå;
            # resten blir stående som kontanter til neste måned.
            nytot, v = tot + belop, p.verdi(d, m)
            rom = min(MAKS_ANDEL_AKSJE * nytot - andel.get(k["yahoo"], 0) * v,
                      MAKS_ANDEL_SEKTOR * nytot - sektor.get(k["sektor"], 0) * v, belop)
            if rom < MIN_KJOP:
                continue
            return {**k, "belop": rom}
        elif andel.get(k["yahoo"], 0) >= MAKS_ANDEL_AKSJE or sektor.get(k["sektor"], 0) >= MAKS_ANDEL_SEKTOR:
            continue
        return k
    return None


def _slipp(oms: float | None) -> float:
    return next(s for g, s in SLIPPAGE_ETTER_OMSETNING if (oms or 0) >= g)


def tilbaketest(d: Data, fra: str, til: str, belop: float = BELOP, hver: int = 1, modus: str = "regel",
                frø: int = 0) -> dict:
    """Månedlig sparing fra `fra` til `til` (YYYY-MM). hver=2: kjøp annenhver måned (dobbelt beløp).
    modus: «regel» (poengene over), «hoyest_yield» (uten relativ prising) eller
    «tilfeldig» (tilfeldig blant kandidatene; viser hva utvalget alene er verdt)."""
    import random

    rng = random.Random(frø)
    p = Portefolje()
    univers = [y for y in d.kurs if "." in y]
    ref = {s: 0.0 for s in REFERANSER}  # andeler i indeksfondene
    m, i, kurve = fra, 0, []
    while m <= til:
        # Utbytte med eksdato forrige måned opptjenes på beholdningen da (før månedens kjøp),
        # og blir kontanter først når det er utbetalt (eksdato + UTBETALING_DAGER).
        forrige = _maaned(m, -1)
        for y, a in p.antall.items():
            skatt = KILDESKATT.get(marked.suffiks(y) or "", 0.15)
            for dd, b in d.utb.get(y, []):
                if dd[:7] == forrige:
                    betalt = (date.fromisoformat(dd) + timedelta(days=UTBETALING_DAGER)).isoformat()
                    p.opptjent.append((betalt, a * b * nok_kurs(d, y, forrige) * (1 - skatt)))
        forste = f"{m}-01"
        for betalt, netto in [x for x in p.opptjent if x[0] < forste]:
            p.kontanter += netto
            p.utbytte_mottatt += netto
        p.opptjent = [x for x in p.opptjent if x[0] >= forste]
        p.innskutt += belop
        p.kontanter += belop
        for s in ref:
            kurs = d.kurs.get(s, {}).get(forrige)
            if kurs:
                # URTH er et fond med kostnadene trukket i kursen; OSEBX er en indeks og får fondskostnad.
                kost = FOND_KOSTNAD_AAR / 12 if s == "OSEBX.OL" else 0.0
                ref[s] = ref[s] * (1 - kost) + belop / kurs
        if i % hver == hver - 1:
            kand = [v for y in univers if (v := vurder(d, y, m))]
            if modus == "hoyest_yield":
                kand = [{**v, "poeng": v["yield"]} for v in kand]
            elif modus == "tilfeldig":
                kand = [{**v, "poeng": rng.random()} for v in kand]
            k = velg(kand, p, d, forrige, belop=p.kontanter)
            if k and p.kontanter > KURTASJE_KR * 3:
                kjop = min(k.get("belop", p.kontanter), p.kontanter)
                kurs_lok = d.kurs[k["yahoo"]][forrige] * (1 + _slipp(k["omsetning"]))
                kr = nok_kurs(d, k["yahoo"], forrige)
                antall = (kjop - KURTASJE_KR) / (kurs_lok * kr)
                p.antall[k["yahoo"]] = p.antall.get(k["yahoo"], 0) + antall
                p.kjop.append({"maaned": m, "yahoo": k["yahoo"], "navn": k["navn"], "yield": k["yield"],
                               "rel": k["rel"], "belop": kjop})
                p.kontanter -= kjop
        kurve.append({"maaned": m, "innskutt": p.innskutt, "verdi": p.verdi(d, m),
                      **{s: ref[s] * d.kurs.get(s, {}).get(m, d.kurs.get(s, {}).get(forrige, 0)) for s in ref}})
        m, i = _maaned(m, 1), i + 1
    return {"kurve": kurve, "kjop": p.kjop, "beholdning": p.antall, "utbytte_mottatt": p.utbytte_mottatt,
            "innskutt": p.innskutt}


def irr(kurve: list[dict], felt: str, belop: float = BELOP) -> float | None:
    """Årlig avkastning (pengevektet) for en månedlig sparing med sluttverdi kurve[-1][felt]."""
    n = len(kurve)
    slutt = kurve[-1][felt]
    if not slutt:
        return None
    lo, hi = -0.99, 1.0
    for _ in range(100):
        r = (lo + hi) / 2
        mr = (1 + r) ** (1 / 12) - 1
        fv = sum(belop * (1 + mr) ** (n - k) for k in range(n))
        lo, hi = (r, hi) if fv < slutt else (lo, r)
    return (lo + hi) / 2


# ---------------------------------------------------------------- daglig kjøring

def _siste_kurser(con) -> dict[str, tuple[str, float]]:
    return {y: (dd, c) for y, dd, c in con.execute(
        "SELECT k.yahoo, k.dato, k.close FROM kurser k JOIN (SELECT yahoo, MAX(dato) AS d FROM kurser "
        "WHERE close IS NOT NULL GROUP BY yahoo) s ON s.yahoo = k.yahoo AND s.d = k.dato")}


def _trenger_henting(con, na: datetime) -> bool:
    r = con.execute("SELECT MAX(maaned) FROM maanedsdata WHERE yahoo NOT LIKE 'FX:%'").fetchone()[0]
    return not r or r < _maaned(na.strftime("%Y-%m"), -1)


def kandidater_naa(con, d: Data, na: datetime) -> list[dict]:
    m = na.strftime("%Y-%m")
    siste = _siste_kurser(con)
    panel = {y: t for y, t in con.execute("SELECT yahoo, tidel FROM panel_score")} if con.execute(
        "SELECT name FROM sqlite_master WHERE name = 'panel_score'").fetchone() else {}
    ut = []
    for y in _symboler(con):
        if y not in d.kurs:
            continue
        v = vurder(d, y, m, kurs=(siste.get(y) or (None, None))[1])
        if v:
            v["kurs"] = (siste.get(y) or (None, None))[1]
            v["tidel"] = panel.get(y)
            ut.append(v)
    return sorted(ut, key=lambda v: (bool(v["utelatt"]), -(v["poeng"] or 0)))


def _modellportefolje(con, d: Data, na: datetime) -> tuple[Portefolje, list[dict]]:
    p = Portefolje()
    rader = [dict(r) for r in con.execute("SELECT * FROM utbytte_kjop ORDER BY dato")]
    m = na.strftime("%Y-%m")
    for r in rader:
        p.antall[r["yahoo"]] = p.antall.get(r["yahoo"], 0) + r["antall"]
        p.innskutt += r["belop"]
    # Utbytte etter kjøpsdato, netto kildeskatt (både månedlig historikk og daglige kurser).
    utb = {(y, dd): b for y, dd, b in con.execute("SELECT yahoo, dato, utbytte FROM kurser WHERE utbytte > 0")}
    for y, liste in d.utb.items():
        for dd, b in liste:
            utb.setdefault((y, dd), b)
    i_dag = na.date().isoformat()
    for r in rader:
        skatt = KILDESKATT.get(marked.suffiks(r["yahoo"]) or "", 0.15)
        for (y, dd), b in utb.items():
            if y == r["yahoo"] and dd > r["dato"]:
                netto = r["antall"] * b * nok_kurs(d, y, m) * (1 - skatt)
                betalt = (date.fromisoformat(dd) + timedelta(days=UTBETALING_DAGER)).isoformat()
                if betalt <= i_dag:
                    p.utbytte_mottatt += netto
                else:
                    p.opptjent.append((betalt, netto))
    return p, rader


def _innskudd(rader: list[dict], til: str) -> float:
    """Månedsinnskudd fra måneden med første kjøp til og med måneden `til` (ÅÅÅÅ-MM)."""
    if not rader:
        return 0.0
    m, n = min(r["dato"][:7] for r in rader), 0
    while m <= til:
        n, m = n + 1, _maaned(m, 1)
    return BELOP * n


def _kontanter(rader: list[dict], utbytte: float, til: str) -> float:
    return max(0.0, _innskudd(rader, til) + utbytte - sum(r["belop"] for r in rader))


def kjor(con, na: datetime | None = None, varsle: bool = True) -> dict:
    from src.notify import esc, send

    na = na or datetime.now(TZ)
    con.executescript(SKJEMA)
    hentet = hent(con) if _trenger_henting(con, na) else None
    d = last(con)
    m = na.strftime("%Y-%m")
    kand = kandidater_naa(con, d, na)
    p, rader = _modellportefolje(con, d, na)
    # Kontantkonto: alle månedsinnskudd siden første kjøp + utbytte − kjøp (inkl. kurtasje).
    # Restbeløp og måneder uten kjøp blir stående og brukes på neste kjøp.
    kontanter = _kontanter(rader, p.utbytte_mottatt, _maaned(m, -1))
    forslag = velg(kand, p, d, _maaned(m, -1), belop=BELOP + kontanter)
    siste = _siste_kurser(con)

    # Månedens kjøp: første kjøring en børsdag i måneden (det finnes kurser fra i dag,
    # og forslagets kurs er høyst en uke gammel).
    sendt = None
    har_kjopt = any(r["dato"][:7] == m for r in rader)
    i_dag = na.date().isoformat()
    bors_i_dag = any(dd == i_dag for dd, _ in siste.values())
    uke_siden = (na.date() - timedelta(days=7)).isoformat()
    fersk = bool(forslag) and (siste.get(forslag["yahoo"]) or ("",))[0] >= uke_siden
    if forslag and not har_kjopt and forslag.get("kurs") and bors_i_dag and fersk:
        kr = nok_kurs(d, forslag["yahoo"], _maaned(m, -1))
        belop = min(BELOP + kontanter, forslag.get("belop") or BELOP + kontanter)
        antall = math.floor((belop - KURTASJE_KR) / (forslag["kurs"] * kr))
        if antall >= 1:
            kost = antall * forslag["kurs"] * kr + KURTASJE_KR
            con.execute("INSERT OR REPLACE INTO utbytte_kjop VALUES (?,?,?,?,?,?)",
                        (na.date().isoformat(), forslag["yahoo"], antall, forslag["kurs"], kost, "forslag"))
            con.commit()
            p, rader = _modellportefolje(con, d, na)
            sendt = {"yahoo": forslag["yahoo"], "antall": antall, "kost": kost}
            if varsle:
                valuta = marked.VALUTA_ETTER_SUFFIKS.get(marked.suffiks(forslag["yahoo"]) or "", "NOK")
                billig = (forslag["rel"] - 1) * 100
                tall = lambda x, d=1: f"{x:,.{d}f}".replace(",", " ").replace(".", ",")  # noqa: E731
                tekst = (f"💰 <b>Månedens utbyttekjøp: {esc(forslag['navn'])}</b> ({esc(forslag['yahoo'].split('.')[0])})\n"
                         f"Kjøp {antall} aksjer à ca. {tall(forslag['kurs'], 2)} {valuta} ≈ {tall(kost, 0)} kr "
                         f"inkl. kurtasje.\n"
                         f"Normal direkteavkastning {tall(forslag['yield'] * 100)} %"
                         + (f", {tall(billig, 0)} % høyere enn vanlig for denne aksjen de siste fem årene."
                            if billig >= 1 else ", omtrent som vanlig for denne aksjen.")
                         + " Utbytte alle de fem siste årene.\n"
                         "<i>Modellporteføljen regner med at du kjøper. Se fanen Utbytte i appen.</i>")
                send(tekst, push=False, tittel=f"Utbyttekjøp: {forslag['navn']}")

    # Tilbaketest (regnes på nytt én gang i måneden).
    gml = con.execute("SELECT data FROM utbytte_status WHERE id = 1").fetchone()
    gml = json.loads(gml[0]) if gml else {}
    gt = gml.get("tilbaketest") or {}
    test = gt if gt.get("til") == _maaned(m, -1) and gt.get("v") == TILBAKETEST_V else None
    if test is None and d.kurs.get("OSEBX.OL"):
        fra = "2013-04"
        r = tilbaketest(d, fra, _maaned(m, -1))
        tilf = [irr(tilbaketest(d, fra, _maaned(m, -1), modus="tilfeldig", frø=s)["kurve"], "verdi") for s in range(10)]
        k = r["kurve"]
        test = {"v": TILBAKETEST_V, "fra": fra, "til": _maaned(m, -1), "innskutt": k[-1]["innskutt"],
                "regel": {"verdi": k[-1]["verdi"], "aar": irr(k, "verdi")},
                "tilfeldig": {"aar": st.mean(tilf)},
                **{s: {"verdi": k[-1][s], "aar": irr(k, s), "navn": navn} for s, navn in REFERANSER.items()},
                "kurve": [{"m": x["maaned"], "inn": round(x["innskutt"]), "regel": round(x["verdi"]),
                           "osebx": round(x["OSEBX.OL"]), "verden": round(x["URTH"])}
                          for x in k[::3] + ([k[-1]] if (len(k) - 1) % 3 else [])],
                "utbytte_mottatt": r["utbytte_mottatt"]}

    aksjer = sum(a * ((siste.get(y) or (None, 0))[1] or 0) * nok_kurs(d, y, m) for y, a in p.antall.items())
    til = m if any(r["dato"][:7] == m for r in rader) else _maaned(m, -1)
    kontanter = _kontanter(rader, p.utbytte_mottatt, til)
    denne = next((r for r in reversed(rader) if r["dato"][:7] == m), None)
    status = {
        "oppdatert": na.isoformat(timespec="seconds"), "belop": BELOP, "kurtasje": KURTASJE_KR,
        "forslag": forslag and {k: forslag[k] for k in ("yahoo", "navn", "sektor", "yield", "rel", "aar", "kurs", "tidel")},
        # Registrert kjøp denne måneden (fra kjøpsloggen); da er «forslag» bare neste kandidat.
        "maanedens_kjop": denne and {**denne, "navn": d.navn.get(denne["yahoo"], denne["yahoo"])},
        "kandidater": [{k: v[k] for k in ("yahoo", "navn", "sektor", "yield", "rel", "poeng", "aar", "kurs", "tidel",
                                           "omsetning", "utelatt")} for v in kand],
        "portefolje": {"innskutt": _innskudd(rader, til), "aksjer": aksjer, "kontanter": kontanter,
                       "opptjent": sum(b for _, b in p.opptjent),
                       "verdi": aksjer + kontanter + sum(b for _, b in p.opptjent), "utbytte": p.utbytte_mottatt,
                       "kjop": rader,
                       "beholdning": [{"yahoo": y, "navn": d.navn.get(y, y), "antall": a,
                                       "verdi": a * ((siste.get(y) or (None, 0))[1] or 0) * nok_kurs(d, y, m)}
                                      for y, a in sorted(p.antall.items())]},
        "tilbaketest": test,
    }
    con.execute("INSERT OR REPLACE INTO utbytte_status (id, data, oppdatert) VALUES (1, ?, ?)",
                (json.dumps(status, ensure_ascii=False, default=float), na.isoformat(timespec="seconds")))
    con.commit()
    return {"hentet": hentet, "kandidater": sum(1 for v in kand if not v["utelatt"]), "kjøpt": sendt,
            "forslag": forslag and forslag["navn"]}


if __name__ == "__main__":
    import sys

    from src import db

    with db.session() as con:
        print(kjor(con, varsle="--ikke-varsle" not in sys.argv))
