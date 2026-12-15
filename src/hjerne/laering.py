"""Etterprøv første vurdering med samme måleregler for valgte og utelatte aksjer."""
from __future__ import annotations

import calendar
import json
import math
import os
from collections import defaultdict
from contextlib import contextmanager
from datetime import date, datetime, timedelta

from src import marked
from src.config import INDEKS_UTBYTTE_AAR, POSISJON_KR, TZ

MOMENTUM = ("1d", "5d", "20d", "50d", "3m")
UTBYTTE = ("20d", "50d", "3m", "6m", "12m", "24m")
UTVALG = ("1d", "5d", "20d", "3m")


@contextmanager
def isolert(con):
    """En feil i målingen skal ikke avbryte varslingen eller lagre halve utvalg."""
    con.execute("SAVEPOINT laering")
    try:
        yield
    except Exception as feil:
        con.execute("ROLLBACK TO laering")
        print(f"::warning::Læringsloggen ble ikke oppdatert ({type(feil).__name__}).")
    finally:
        con.execute("RELEASE laering")


def init(con):
    # execute hver for seg, så registrering kan skje i samme transaksjon som månedsvalget.
    con.execute("""CREATE TABLE IF NOT EXISTS laering_valg (
        id INTEGER PRIMARY KEY, type TEXT NOT NULL, nokkel TEXT NOT NULL, yahoo TEXT NOT NULL,
        navn TEXT NOT NULL, tidspunkt TEXT NOT NULL, versjon TEXT NOT NULL, gruppe TEXT NOT NULL,
        rang INTEGER, grunn TEXT, prognose REAL, kostnad REAL NOT NULL, indeks TEXT, tillegg REAL,
        original TEXT NOT NULL, UNIQUE(type,nokkel,yahoo))""")
    con.execute("""CREATE TABLE IF NOT EXISTS laering_maal (
        valg INTEGER REFERENCES laering_valg(id), periode TEXT, gruppe TEXT NOT NULL,
        prognose REAL, kostnad REAL NOT NULL, status TEXT DEFAULT 'venter', inn_dato TEXT, ut_dato TEXT,
        inn REAL, ut REAL, utbytte REAL, netto REAL, referanse REAL, mer REAL,
        PRIMARY KEY(valg,periode)) WITHOUT ROWID""")
    con.execute("CREATE INDEX IF NOT EXISTS laering_venter ON laering_maal(status,valg)")


def _frys(con, type_, nokkel, rad, tid, gruppe, grunn, belop, perioder, versjon, rang=None, prognose=None):
    y = rad["yahoo"]
    oms = rad.get("omsetning")
    kost = marked.kostnad(oms if _pris(oms) else None, belop)
    cur = con.execute("""INSERT INTO laering_valg
        (type,nokkel,yahoo,navn,tidspunkt,versjon,gruppe,rang,grunn,prognose,kostnad,indeks,tillegg,original)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(type,nokkel,yahoo) DO NOTHING""",
        (type_, nokkel, y, rad.get("navn") or y, tid, versjon, gruppe, rang, grunn, prognose, kost,
         marked.indeks_for(y), INDEKS_UTBYTTE_AAR.get(marked.suffiks(y), 0.0),
         json.dumps(rad, ensure_ascii=False, allow_nan=False)))
    if cur.rowcount:
        for h, (g, p) in perioder.items():
            modell = rad.get("modeller", {}).get(int(h[:-1])) if h.endswith("d") else None
            sum_kr = modell.get("belop") if modell else None
            kostnad = marked.kostnad(oms if _pris(oms) else None, sum_kr) if _pris(sum_kr) else kost
            con.execute("INSERT INTO laering_maal (valg,periode,gruppe,prognose,kostnad) VALUES (?,?,?,?,?)",
                        (cur.lastrowid, h, g, p, kostnad))


def versjon():
    return (os.environ.get("GITHUB_SHA") or "lokal")[:12]


def utbytte(con, rapport, kandidater, valg, eldre=False):
    """Kalles ved endelig vurdering. Tidligere årsanslag rekonstrueres aldri."""
    if rapport["type"] == "forelopig":
        return
    init(con)
    tid = rapport["tidspunkt"]
    rangert = {f["yahoo"]: (i, f) for i, f in enumerate(valg, 1)}
    for k in kandidater:
        rang, rad = rangert.get(k["yahoo"], (None, k))
        grunn = ", ".join(rad["utelatt"])
        if rang == 1:
            gruppe = "førstevalg"
        elif rang:
            gruppe = "alternativ"
        elif eldre and not grunn:
            gruppe, grunn = "ukjent", "Mangler opprinnelig sluttvurdering"
        else:
            gruppe = "utelatt"
            grunn = grunn or "ingen endelig plassering"
        belop = rapport["budsjett"]
        original = {**rad, "budsjett": belop, "kun_sammenligning": rapport["allerede_kjopt"],
                    "eldre_utvalg": eldre, "beslutning": rapport["type"]}
        original["maalebelop"] = belop if _pris(belop) else POSISJON_KR
        _frys(con, "utbytte", tid[:7], original, tid, gruppe, grunn or None, original["maalebelop"],
              {h: (gruppe, None) for h in UTBYTTE}, "eldre" if eldre else versjon(), rang, rad.get("forventet"))


def importer_utbytte(con):
    """Bruk kun samtidige, lagrede data ved oppstart på en eksisterende database."""
    if not con.execute("SELECT 1 FROM sqlite_master WHERE name='utbytte_vurdering'").fetchone():
        return
    for _, data in con.execute("""SELECT maaned,data FROM utbytte_vurdering r
            WHERE type IN ('valg','avvent') AND NOT EXISTS (
            SELECT 1 FROM laering_valg WHERE type='utbytte' AND nokkel=r.maaned)"""):
        rapport = json.loads(data)
        lagret = con.execute("SELECT data FROM utbytte_status WHERE id=1").fetchone()
        status = json.loads(lagret[0]) if lagret else {}
        samtidig = (status.get("oppdatert", "")[:16] == rapport["tidspunkt"][:16]
                    and status.get("vurdering") == rapport)
        topp = rapport["alternativer"]
        utbytte(con, rapport, status["kandidater"] if samtidig else topp, topp, eldre=True)


def utvalg(con, kandidater, tid, kilde):
    """Det brukeren ser på Utvalg. Kan avvike fra papirforslag ved f.eks. full portefølje."""
    for k in kandidater:
        if k["status"] == "sen":
            continue
        gruppe = "filtrert" if k.get("filter") else k["anbefaling"]
        prognoser = {str(k[h]["dager"]) + "d": k[h]["forventet"] for h in ("kort", "lang")}
        data = {felt: k.get(felt) for felt in (
            "navn", "yahoo", "publisert", "kilde", "status", "score", "anbefaling", "kjop_horisont",
            "kort", "lang", "siste_kurs", "siste_kursdag", "naa", "limit", "stopp", "posisjon",
            "for_liten", "egenskaper", "regelscore", "regelsjekk", "aksjescore", "ask", "grunner")}
        data["omsetning"] = k.get("omsetning_nok")
        _frys(con, "utvalg", k["nokkel"], data, tid, gruppe, k.get("filter"),
              k.get("posisjon") or POSISJON_KR, {h: (gruppe, prognoser.get(h)) for h in UTVALG},
              kilde, k["rang"])


def momentum(con, kurser, modeller, hendelser, na):
    """Ta første registrerte vurdering per hendelse. Ikke bland inn senere oppgraderinger."""
    nye = defaultdict(dict)
    for r in con.execute("""SELECT s.* FROM signal_logg s WHERE NOT EXISTS (
        SELECT 1 FROM laering_valg v WHERE v.type='momentum' AND v.nokkel=s.nokkel AND v.yahoo=s.yahoo)
        ORDER BY s.logget,s.rowid"""):
        nye[r["nokkel"], r["yahoo"]].setdefault(r["strategi"], dict(r))
    if not nye:
        return
    egenskaper = {h.nokkel: h.egenskaper for h in hendelser}
    ferske = {(f["nokkel"], f["yahoo"], p.horisont): f for p, res in modeller for f in res.forslag}
    for (nokkel, y), strategi in nye.items():
        forste = next(iter(strategi.values()))
        tid = forste["logget"]
        samtidig = tid == na.isoformat(timespec="seconds")
        data = {"navn": forste["navn"], "yahoo": y, "publisert": forste["publisert"],
                "siste_kurs": forste["siste_kurs"], "modeller": {}}
        if samtidig:
            data["egenskaper"] = egenskaper.get(nokkel, {})
        s = kurser.get(y)
        if s:
            i = s.indeks_etter(tid[:10]) if tid[11:16] >= "18:00" else s.indeks_etter(
                (date.fromisoformat(tid[:10]) - timedelta(days=1)).isoformat())
            data["omsetning"] = marked.til_nok(marked.omsetning_nok(s, i), y)
        for r in strategi.values():
            if r["logget"] != tid:
                continue
            data["modeller"][r["horisont"]] = {k: r[k] for k in (
                "pred", "sikkerhet", "filter", "anbefalt", "inn_dato", "limit_pris", "stopp", "belop", "param")}
        if samtidig:
            for p, _ in modeller:
                f = ferske.get((nokkel, y, p.horisont))
                if f:
                    data["modeller"][p.horisont] = {k: f[k] for k in (
                        "pred", "sikkerhet", "filter", "anbefalt", "inn_dato", "limit", "stopp", "belop", "bidrag")}
                    data["modeller"][p.horisont]["grunn"] = f.get("grunn")
                    data["modeller"][p.horisont]["param"] = vars(p)
        def gruppe(r):
            return "valgt" if r["anbefalt"] else "utelatt"
        kort = data["modeller"].get(5, data["modeller"][forste["horisont"]])
        grunn = kort["filter"] or kort.get("grunn")
        valgte = {h: ("ukjent", None) for h in MOMENTUM}
        if 5 in data["modeller"]:
            for h in ("1d", "3m"):
                valgte[h] = (gruppe(data["modeller"][5]), None)
        for dager, modell in data["modeller"].items():
            valgte[f"{dager}d"] = (gruppe(modell), modell["pred"])
        _frys(con, "momentum", nokkel, data, tid, gruppe(kort), grunn,
              kort["belop"] or POSISJON_KR, valgte, forste["versjon"])


def _etter_maaneder(dag, antall):
    aar, m = divmod(dag.month - 1 + antall, 12)
    aar += dag.year
    return dag.replace(year=aar, month=m+1, day=min(dag.day, calendar.monthrange(aar, m+1)[1]))


def _pris(tall):
    return tall is not None and math.isfinite(tall) and tall > 0


def maal(r, kurser, til):
    """Lik, hypotetisk kjøp-og-hold fra neste åpning. Ingen stopp eller kjøpsgrense."""
    s = kurser.get(r["yahoo"])
    fra = date.fromisoformat(r["tidspunkt"][:10])
    i = s.indeks_etter(fra.isoformat()) if s else 0
    frist = (fra + timedelta(days=marked.MAKS_DAGER_TIL_INNGANG)).isoformat()
    if not s or i >= len(s.datoer) or s.datoer[i] > til or s.datoer[i] > frist:
        return {"status": "mangler kurs"} if til >= frist else None
    idx = kurser.get(r["indeks"])
    if idx:
        start = idx.indeks_etter(fra.isoformat())
        if start < len(idx.datoer) and idx.datoer[start] < s.datoer[i]:
            return {"status": "mangler kurs"}
    inn = s.open[i]
    if not _pris(inn):
        return {"status": "mangler kurs"}
    h = r["periode"]
    n = int(h[:-1])
    if h.endswith("d"):
        j = i + n
    else:
        maal_dag = _etter_maaneder(date.fromisoformat(s.datoer[i]), n)
        j = s.indeks_etter((maal_dag - timedelta(days=1)).isoformat())
        if maal_dag.isoformat() > til:
            return None
        if j < len(s.datoer) and s.datoer[j] > (maal_dag + timedelta(days=7)).isoformat():
            return {"status": "mangler kurs"}
    if j >= len(s.datoer) or s.datoer[j] > til:
        if s.datoer[-1] < (date.fromisoformat(til) - timedelta(days=10)).isoformat():
            return {"status": "mangler kurs"}
        return None
    ut = s.close[j]
    if not _pris(ut) or any(not _pris(k) for k in s.close[i:j]):
        return {"status": "mangler kurs"}
    utbytte = s.utbytte_mellom(i, j)
    if not math.isfinite(utbytte):
        return {"status": "mangler kurs"}
    netto = (ut + utbytte) / inn - 1 - r["kostnad"]
    svar = dict(inn_dato=s.datoer[i], ut_dato=s.datoer[j], inn=inn, ut=ut, utbytte=utbytte, netto=netto,
                status="mangler indeks", referanse=None, mer=None)
    if not idx:
        return svar
    a, b = idx.indeks_til_og_med(s.datoer[i]), idx.indeks_til_og_med(s.datoer[j])
    if (a < 0 or b < a or idx.datoer[a] != s.datoer[i] or idx.datoer[b] != s.datoer[j]
            or not _pris(idx.open[a]) or not _pris(idx.close[b])):
        return svar
    # Et hull i serien kan f.eks. skjule en eksdato. Vent på etterfylling.
    if not set(idx.datoer[a:b+1]).issubset(s.datoer[i:j+1]):
        return {"status": "mangler kurs"}
    referanse = idx.close[b] / idx.open[a] - 1 + r["tillegg"] * (j - i) / 252
    return {**svar, "status": "ferdig", "referanse": referanse, "mer": netto - referanse}


def evaluer(con, kurser, na):
    """Fyll bare uferdige resultater. Se aldri på et påbegynt børsdøgn."""
    til = (na.date() - timedelta(days=int(na.hour < 18))).isoformat()
    rader = con.execute("""SELECT v.id,v.yahoo,v.tidspunkt,v.indeks,v.tillegg,m.*
        FROM laering_maal m JOIN laering_valg v ON m.valg=v.id
        WHERE m.status <> 'ferdig' AND substr(v.tidspunkt,1,10) < ?""", (til,)).fetchall()
    for r in rader:
        svar = maal(r, kurser, til)
        if not svar:
            continue
        felt = ("status", "inn_dato", "ut_dato", "inn", "ut", "utbytte", "netto", "referanse", "mer")
        if all(r[k] == svar.get(k) for k in felt):
            continue
        con.execute("""UPDATE laering_maal SET status=?,inn_dato=?,ut_dato=?,inn=?,ut=?,utbytte=?,
                    netto=?,referanse=?,mer=? WHERE valg=? AND periode=?""",
                    (*[svar.get(f) for f in felt], r["id"], r["periode"]))


def oppdater(con, kurser, modeller, hendelser, na, kandidater=()):
    init(con)
    importer_utbytte(con)
    if not con.execute("SELECT 1 FROM laering_valg WHERE type='utvalg'").fetchone() and con.execute(
            "SELECT 1 FROM sqlite_master WHERE name='hjerne_status'").fetchone():
        sist = con.execute("SELECT oppdatert,data FROM hjerne_status WHERE id=1").fetchone()
        if sist:
            utvalg(con, json.loads(sist["data"]).get("kandidater", []), sist["oppdatert"], "eldre")
    utvalg(con, kandidater, na.isoformat(timespec="seconds"), versjon())
    momentum(con, kurser, modeller, hendelser, na)
    evaluer(con, kurser, na)


def sammendrag(con):
    """Eksporter summer, aldri hele treningsgrunnlaget til nettleseren."""
    if not con.execute("SELECT 1 FROM sqlite_master WHERE name='laering_valg'").fetchone():
        return None
    grupper = [dict(r) for r in con.execute("""
        SELECT v.type, m.periode, m.gruppe, COUNT(*) antall,
               SUM(m.status='venter') venter, SUM(m.status LIKE 'mangler%') mangler,
               COUNT(m.netto) malt, AVG(m.netto>0) treff, AVG(m.netto) netto,
               COUNT(m.mer) sammenlignet, AVG(m.mer>0) slo_bors, AVG(m.mer) mer,
               AVG(CASE WHEN m.mer IS NOT NULL THEN m.prognose END) forventet,
               AVG(CASE WHEN m.prognose IS NOT NULL THEN m.mer END) faktisk,
               AVG(ABS(m.mer-m.prognose)) avvik,
               COUNT(CASE WHEN m.periode='12m' AND v.prognose>0 THEN m.utbytte END) utbytter,
               AVG(CASE WHEN m.periode='12m' AND v.prognose>0 THEN m.utbytte/v.prognose-1 END) utbytteavvik
        FROM laering_valg v JOIN laering_maal m ON m.valg=v.id
        GROUP BY v.type,m.periode,m.gruppe""")]
    oversikt = [dict(r) for r in con.execute("""
        SELECT type, COUNT(*) antall, MIN(tidspunkt) fra, MAX(tidspunkt) sist,
               COUNT(DISTINCT substr(tidspunkt,1,10)) dager, COUNT(DISTINCT yahoo) aksjer,
               COUNT(prognose) anslag FROM laering_valg GROUP BY type""")]
    siste = {}
    for type_, h in (("utbytte", "12m"), ("momentum", "5d"), ("utvalg", "5d")):
        siste[type_] = [dict(r) for r in con.execute("""
            SELECT v.tidspunkt,v.yahoo,v.navn,v.rang,v.grunn,v.versjon,m.gruppe,
                   COALESCE(v.prognose,m.prognose) prognose,m.utbytte,m.status,m.netto,m.mer
            FROM laering_valg v JOIN laering_maal m ON m.valg=v.id
            WHERE v.type=? AND m.periode=?
            ORDER BY v.tidspunkt DESC,v.rang IS NULL,v.rang,m.gruppe='valgt' DESC,v.yahoo LIMIT 12""", (type_, h))]
        for rad in siste[type_]:
            rad["valuta"] = marked.VALUTA_ETTER_SUFFIKS.get(marked.suffiks(rad["yahoo"]))
    return {"oversikt": oversikt, "grupper": grupper, "siste": siste}


def start_fra_arkiv(con):
    """Les kun vurderinger som allerede er lagret. Ingen simulering, nett eller varsling."""
    start = con.total_changes
    oppdater(con, marked.last_kurser(con), [], [], datetime.now(TZ))
    for rad in sammendrag(con)["oversikt"]:
        print(f"{rad['type']} har {rad['antall']} vurderinger fra {rad['dager']} datoer.")
    return con.total_changes > start


if __name__ == "__main__":
    from src import db

    with db.session() as con:
        endret = start_fra_arkiv(con)
    if endret and os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as ut:
            print("endret=ja", file=ut)
