"""Forsøksmodell for utbyttepris. Leser sparemodellens data, skriver bare egne tabeller."""
from __future__ import annotations

import argparse
import json
import sqlite3
import statistics
import time
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

from src import utbytte as u
from src.config import TZ, env, ROOT, DATA_DIR
from src.utbytte_anslag import positiv
from src.verdi_test import TESTVERSJON, pris, prioritet, sammenlign


def fersk(tid, na):
    try:
        return timedelta(0) <= na - datetime.fromisoformat(tid) <= u.kvalitet.MAKS_ALDER
    except (ValueError, TypeError):
        return False


def vurder(k, q, na):
    kurs = k.get("kurs")
    grunner = ["Porteføljegrense nådd" if g.startswith("du har allerede") else g for g in k["utelatt"]]
    r = {f: k.get(f) for f in ("yahoo", "navn", "sektor", "valuta", "kurs", "kursdato")}
    r.update(status="Utelatt", grunner=grunner, poeng=0, hentet=q.get("hentet"))
    if k.get("kursdato") != na.date().isoformat():
        grunner.append("Mangler dagens kurs")
    gyldig = fersk(q.get("hentet"), na) and k.get("valuta") and q.get("currency") == k["valuta"]
    anslag = q.get("dividendRate") if gyldig else None
    p = pris(k, kurs, anslag)
    if not p:
        grunner.append("Mangler sammenlignbar kurs- eller utbyttehistorikk")
        return r
    if p["kutt"]:
        grunner.append("Fallende utbytte over perioden eller over 20 % kutt siste år")
    if not positiv(anslag):
        grunner.append("Mangler ferskt årsanslag i handelsvaluta")
    elif anslag < 0.8 * min(k["aar"][0], statistics.median(k["aar"][:3])):
        grunner.append("Anslaget tyder på utbyttekutt")
    else:
        r["anslag"] = anslag
    finans = "Financial Services" in (q.get("sector"), k.get("sektor"))
    if not gyldig or q.get("financialCurrency") != k.get("valuta"):
        grunner.append("Regnskapstall mangler, er gamle eller har annen valuta")
    else:
        payout, roe, fcf = k.get("payout"), k.get("roe"), k.get("fcf_dekning")
        r.update(payout=payout, roe=roe, fcf=None if finans else fcf)
        if not positiv(payout) or payout > 1 or not positiv(roe):
            grunner.append("Krever positiv egenkapitalavkastning og utbetalingsgrad over 0 og høyst 100 %")
        eps = q.get("trailingEps")
        if not positiv(eps) or p["grunnlag"] > eps:
            grunner.append("Mangler positiv inntjening som dekker utbyttet")
        elif finans:
            bok = q.get("bookValue")
            if positiv(bok):
                p["tak"]["P/B 1,5"] = bok * 1.5
                r["pb"] = kurs / bok
            else:
                grunner.append("Mangler bokført egenkapital per aksje")
        else:
            p["tak"][f'P/E {p["pe_tak"]}'] = eps * p["pe_tak"]
            r["pe"] = kurs / eps
        if not finans and (not positiv(fcf) or fcf < 1):
            grunner.append("Fri kontantstrøm må dekke utbyttet")
    maks = min(p["tak"].values())
    r.update(p, maks=maks, avstand=maks / kurs - 1, poeng=prioritet(p, kurs))
    if not grunner:
        r["status"] = "Innenfor" if kurs <= maks else "Følg"
    return r


def les(con):
    if not con.execute("SELECT 1 FROM sqlite_master WHERE name='verdi_status'").fetchone():
        return {}
    rad = con.execute("SELECT data FROM verdi_status WHERE id=1").fetchone()
    return json.loads(rad[0]) if rad else {}


def kryss(con, rader, dag, send=None):
    """Første observasjon etablerer nivået. Ingen nullstilling ved manglende data."""
    con.execute("""CREATE TABLE IF NOT EXISTS verdi_nivaa
                   (yahoo TEXT PRIMARY KEY, innenfor INTEGER, sist TEXT, kryss TEXT, sendt TEXT)""")
    nye = []
    for r in rader:
        if r["status"] == "Utelatt":
            continue
        y = r["yahoo"]
        inne = r["status"] == "Innenfor"
        gammel = con.execute("SELECT innenfor,sist,kryss,sendt FROM verdi_nivaa WHERE yahoo=?", (y,)).fetchone()
        var, sist, dato, sendt = gammel or (inne, dag, None, None)
        if dag < sist:
            continue
        if inne and not var:
            dato = dag
        r["ny"] = inne and dato == dag
        if r["ny"] and sendt != dag:
            nye.append(r)
        con.execute("INSERT OR REPLACE INTO verdi_nivaa VALUES (?,?,?,?,?)", (y, inne, dag, dato, sendt))
    if nye and send:
        from src.notify import esc
        linjer = [f'{esc(r["yahoo"])} · {r["kurs"]:.2f} ≤ {r["maks"]:.2f} {esc(r["valuta"])}' for r in nye[:10]]
        if len(nye) > 10:
            linjer.append(f"Se {len(nye) - 10} flere i Verdi")
        if send("Verdi · nye innenfor prisgrensen (simulering)\n" + "\n".join(linjer)):
            con.executemany("UPDATE verdi_nivaa SET sendt=? WHERE yahoo=?", [(dag, r["yahoo"]) for r in nye])


def kjor(con, na, send=None, *, kilde=None):
    # Kilden åpnes skrivebeskyttet av kommandolinjen. Historikk og varsler blir på PC-en.
    kilde = kilde or con
    dag = na.date().isoformat()
    rad = kilde.execute("SELECT data FROM utbytte_status WHERE id=1").fetchone()
    status = json.loads(rad[0]) if rad else {}
    kildedag = status.get("oppdatert", "")[:10]
    arkiv = kildedag != dag
    if arkiv:
        if not kildedag or kildedag > dag or les(con).get("oppdatert", "")[:10] >= kildedag:
            return {"status": "Venter på dagens utbyttedata"}
        # Første kjøring utenfor børsdag. Merk siste øyeblikksbilde og ikke endre varselnivåene.
        dag = kildedag
        na = datetime.fromisoformat(status["oppdatert"])
        send = None
    q = {y: {**json.loads(data), "hentet": tid} for y, tid, data in kilde.execute(
        "SELECT yahoo,hentet,data FROM utbytte_kvalitet WHERE yahoo NOT LIKE 'FX:%'")}
    rader = [vurder(k, q.get(k["yahoo"], {}), na) for k in status["kandidater"]]
    mangler = set(u._symboler(kilde, dag)) - {r["yahoo"] for r in rader}
    rader.extend(dict(yahoo=y, navn=y, status="Utelatt", grunner=["Mangler månedsdata"], poeng=0) for y in mangler)
    rader.sort(key=lambda r: (("Innenfor", "Følg", "Utelatt").index(r["status"]), -r["poeng"], r["yahoo"]))
    test = les(con).get("test") or {}
    til = u._maaned(dag[:7], -1)
    if (test.get("til"), test.get("v"), test.get("belop")) != (til, TESTVERSJON, u.BELOP):
        try:
            test = sammenlign(u.last(kilde), til)
        except (sqlite3.Error, ValueError, ArithmeticError, KeyError) as feil:
            print("Tilbaketest feilet", type(feil).__name__)
            test = {"feil": "Kunne ikke fullføre historisk sammenligning"}
    with con:
        con.execute("CREATE TABLE IF NOT EXISTS verdi_status (id INTEGER PRIMARY KEY, data TEXT)")
        con.execute("CREATE TABLE IF NOT EXISTS verdi_logg (dag TEXT PRIMARY KEY, data TEXT)")
        if les(con).get("rader") and not any(r.get("kursdato") == dag for r in rader):
            return {"status": "Ingen nye kurser"}
        if not arkiv:
            kryss(con, rader, dag, send)
        data = dict(oppdatert=status["oppdatert"], rader=rader, test=test, telegram=bool(send))
        con.execute("INSERT OR REPLACE INTO verdi_status VALUES (1,?)", (json.dumps(data, allow_nan=False),))
        # Frys første gyldige liste per handelsdag for senere evaluering uten etterpåklokskap.
        if not arkiv and any(r["status"] != "Utelatt" for r in rader):
            con.execute("INSERT OR IGNORE INTO verdi_logg VALUES (?,?)",
                        (dag, json.dumps([r for r in rader if r["status"] != "Utelatt"])))
    if arkiv:
        return {"status": f"Viser historisk øyeblikksbilde fra {dag}"}
    return {"vurdert": len(rader), "innenfor": sum(r["status"] == "Innenfor" for r in rader), "test": test}


def lokal_visning(data, mappe):
    """Selvstendig HTML uten nettverkskall. Alt lagres utenfor site/."""
    site = ROOT / "site"
    mal = (site / "index.html").read_text(encoding="utf-8")
    stil = mal.split("<style>", 1)[1].split("</style>", 1)[0]
    hjelp = mal[mal.index("function el("):mal.index("function forslagKort(")]
    js = (site / "verdi.js").read_text(encoding="utf-8")
    tekst = json.dumps(data, ensure_ascii=False, allow_nan=False)
    html = f"""<!doctype html><html lang="nb"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'">
<title>Scout · Verdi</title><style>{stil}</style>
<main><section id="verdi"></section></main>
<script>{hjelp}
{js}
verdiFane({tekst.replace('<', chr(92) + 'u003c')})</script></html>"""
    for navn, innhold in (("verdi.json", tekst), ("Verdi.html", html)):
        tmp = mappe / (navn + ".tmp")
        tmp.write_text(innhold, encoding="utf-8")
        tmp.replace(mappe / navn)


def oppdater(fil, mappe, na, send=None):
    with closing(sqlite3.connect(fil.resolve().as_uri() + "?mode=ro", uri=True)) as kilde, \
            closing(sqlite3.connect(mappe / "verdi.db")) as con:
        resultat = kjor(con, na, send, kilde=kilde)
        data = les(con)
        if data:
            lokal_visning(data, mappe)
        return resultat


def hoved():
    from scripts import db_lagring
    from src import notify
    parser = argparse.ArgumentParser(description="Privat vurdering av siste Scout-data")
    gruppe = parser.add_mutually_exclusive_group()
    gruppe.add_argument("--db", type=Path, help="Les lokal kilde i stedet for å hente siste Scout-kopi")
    gruppe.add_argument("--daglig", action="store_true", help="Hold prosessen i gang og oppdater etter børsslutt")
    args = parser.parse_args()
    mappe = DATA_DIR / "verdi"
    mappe.mkdir(parents=True, exist_ok=True)
    send = notify.send if env("VERDI_VARSLE", "0") == "1" else None
    sist = None
    while True:
        na = datetime.now(TZ)
        if sist is None or (na.weekday() < 5 and na.hour >= 21 and sist != na.date()):
            try:
                with TemporaryDirectory() as tmp:
                    fil = args.db or Path(tmp) / "scout.db"
                    if not args.db and db_lagring.hent(fil):
                        raise OSError("Nedlasting feilet")
                    resultat = oppdater(fil, mappe, na, send)
                print(resultat.get("status") or f'{resultat["vurdert"]} vurdert · {resultat["innenfor"]} innenfor')
                if (mappe / "Verdi.html").exists():
                    print(mappe / "Verdi.html")
                if not args.daglig:
                    return
                if (na.hour >= 21 and "status" not in resultat) or na.hour >= 23:
                    sist = na.date()
                else:
                    sist = na.date() - timedelta(days=1)
            except (OSError, sqlite3.Error, ValueError) as feil:
                if not args.daglig:
                    raise
                print("Prøver igjen om 30 minutter", type(feil).__name__)
                time.sleep(1800)
                continue
        if not args.daglig:
            return
        time.sleep(900)


if __name__ == "__main__":
    hoved()
