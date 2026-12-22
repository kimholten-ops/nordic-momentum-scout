"""Månedsvalg og Telegram for modellporteføljen. Én lagret beslutning per måned."""
from __future__ import annotations

import json
import math
import statistics
from datetime import datetime, timedelta

from src import notify, utbytte as u, utbytte_anslag as kilde
from src.config import TZ
from src.hjerne import laering


def i_vindu(na):
    return 15 <= na.day <= 17 and na.hour >= 10


def innskudd(con, na, rader):
    """Ta vare på satsen fra innskuddsdagen, også når hele beløpet blir stående."""
    m = na.strftime("%Y-%m")
    til = m if na.day >= 15 or any(r["dato"][:7] == m for r in rader) else u._maaned(m, -1)
    start = con.execute("SELECT MIN(maaned) FROM utbytte_innskudd").fetchone()[0]
    fra = min([r["dato"][:7] for r in rader] + ([start] if start else [m]))
    while fra <= til:
        con.execute("INSERT OR IGNORE INTO utbytte_innskudd VALUES (?, ?)", (fra, u.BELOP))
        fra = u._maaned(fra, 1)
    return con.execute("SELECT COALESCE(SUM(belop), 0) FROM utbytte_innskudd WHERE maaned <= ?", (til,)).fetchone()[0]


def kurser(con, na):
    """Siste ferdige dagskurs eller fersk intradagkurs for hver enkelt aksje."""
    dato = na.date().isoformat()
    siste = u._siste_kurser(con, dato)
    tider = {}
    if na.hour < 18 and con.execute("SELECT 1 FROM sqlite_master WHERE name='intradag'").fetchone():
        for y, tid, pris in con.execute("SELECT yahoo, tid, sist FROM intradag WHERE dato=?", (dato,)):
            tidspunkt = datetime.fromisoformat(f"{dato}T{tid}").replace(tzinfo=TZ)
            if timedelta(0) <= na - tidspunkt <= timedelta(minutes=75) and kilde.positiv(pris):
                siste[y] = (dato, pris)
                tider[y] = tid
    return siste, tider


def ranger(kandidater, anslag, fx):
    """Bruk det laveste av forventet og normal avkastning til å rangere."""
    ut = []
    for k in kandidater:
        if k["utelatt"]:
            continue
        forventet = anslag.get(k["yahoo"])
        if not kilde.positiv(forventet):
            k["utelatt"].append("mangler årsanslag i handelsvaluta")
            continue
        avk = forventet / k["kurs"]
        normal = statistics.median(k["aar"][:3])
        historisk = k["yield"] / k["rel"]
        k.update(forventet=forventet, direkte=avk, normal=normal, historisk=historisk,
                 referansekurs=forventet / historisk)
        if not u.YIELD_MIN <= avk <= u.YIELD_MAKS:
            k["utelatt"].append("forventet direkteavkastning utenfor 3–12 %")
        if not kilde.positiv(fx.get(k["valuta"])):
            k["utelatt"].append("mangler valutakurs")
        if k["utelatt"]:
            continue
        grunnlag = min(avk, k["yield"])
        k["poeng"] = grunnlag * max(0.5, min(1.5, grunnlag / historisk)) * k.get("kvalitet_faktor", 1.0)
        ut.append(k)
    return sorted(ut, key=lambda k: (-k["poeng"], k["yahoo"]))


def forslag(liste, p, d, siste, fx, budsjett):
    """Test hele aksjer mot porteføljens verdi etter gebyr. Alternativene er gjensidig utelukkende."""
    verdier, sektorer = {}, {}
    for y, antall in p.antall.items():
        rate = fx.get(kilde.valuta(y))
        if y not in siste or not kilde.positiv(rate):
            return []
        verdi = antall * siste[y][1] * rate
        verdier[y] = verdi
        sektor = d.sektor.get(y) or "ukjent"
        sektorer[sektor] = sektorer.get(sektor, 0) + verdi
    total = sum(verdier.values())
    etter = total + budsjett - u.KURTASJE_KR
    resultat = []
    for k in liste:
        aksje, sektor = verdier.get(k["yahoo"], 0), sektorer.get(k["sektor"], 0)
        rom = budsjett - u.KURTASJE_KR
        if len(verdier) >= u.OPPSTART_AKSJER:
            rom = min(rom, etter * u.MAKS_ANDEL_AKSJE - aksje, etter * u.MAKS_ANDEL_SEKTOR - sektor)
        elif total and (aksje >= u.MAKS_ANDEL_AKSJE * total or sektor >= u.MAKS_ANDEL_SEKTOR * total):
            k["utelatt"].append("aksje- eller sektorgrense i oppstarten")
            continue
        pris = k["kurs"] * fx[k["valuta"]]
        n = math.floor(rom / pris)
        kost = n * pris + u.KURTASJE_KR
        if n < 1 or kost < u.MIN_KJOP or kost > budsjett:
            k["utelatt"].append("for lite rom innenfor budsjett eller andelsgrenser")
            continue
        resultat.append({**k, "antall": n, "kost": kost, "fx": fx[k["valuta"]],
                         "brutto": n * k["forventet"] * fx[k["valuta"]],
                         "aksjeandel": (aksje + n * pris) / etter,
                         "sektorandel": (sektor + n * pris) / etter})
    return resultat


def les(con, m):
    rad = con.execute("SELECT data FROM utbytte_vurdering WHERE maaned=? "
                      "ORDER BY type='valg' DESC, type='avvent' DESC LIMIT 1", (m,)).fetchone()
    return json.loads(rad[0]) if rad else None


def vurder(con, na, d, kand, siste, tider, p, rader, saldo):
    m, dato = na.strftime("%Y-%m"), na.date().isoformat()
    tidligere = les(con, m)
    if not i_vindu(na) or (tidligere and tidligere["type"] in ("valg", "avvent")):
        return tidligere
    # På en stengt dag kan vi vise siste kjente verdier, aldri bokføre dem.
    kandidater = [k for k in kand if not k["utelatt"]]
    ferske = [k for k in kandidater if k["kursdato"] == dato]
    endelig = na.day == 17 and na.hour >= 18
    forelopig = not ferske
    if forelopig and (tidligere or na.day != 15) and not endelig:
        return tidligere
    if forelopig and na.weekday() < 5 and na.hour < 15:
        return tidligere
    # Begrens antall forsøk ved databrudd. Nyhetsjobben kan kjøre hvert tiende minutt.
    forrige = con.execute("SELECT sist FROM utbytte_forsok WHERE maaned=?", (m,)).fetchone()
    if forrige and not endelig and na - datetime.fromisoformat(forrige[0]) < timedelta(hours=1):
        return tidligere
    con.execute("INSERT OR REPLACE INTO utbytte_forsok VALUES (?,?)", (m, na.isoformat()))
    if forelopig:
        grense = (na.date() - timedelta(days=4)).isoformat()
        aktuelle = [k for k in kandidater if grense <= k["kursdato"] < dato]
    else:
        aktuelle = ferske
    for k in kandidater:
        if k not in aktuelle:
            k["utelatt"].append("mangler fersk kurs")
    for k in aktuelle:
        k["tid"] = tider.get(k["yahoo"])
    anslag = kilde.hent([k["yahoo"] for k in aktuelle], na) if aktuelle else {}
    fx = kilde.valutakurser({k["valuta"] for k in aktuelle if k["valuta"]}
                            | {kilde.valuta(y) for y in p.antall if kilde.valuta(y)}, na)
    rangert = ranger(aktuelle, anslag, fx)
    har_kjopt = any(r["dato"][:7] == m for r in rader)
    budsjett = u.BELOP if har_kjopt else saldo
    valg = forslag(rangert, p, d, siste, fx, budsjett)
    if valg and not forelopig:
        type_ = "valg"
    elif endelig:
        type_, valg = "avvent", []
    elif tidligere or na.day != 15 or (na.weekday() < 5 and na.hour < 15):
        return tidligere
    else:
        type_ = "forelopig"
    rapport = dict(type=type_, tidspunkt=na.isoformat(timespec="minutes"), alternativer=valg[:3],
                   allerede_kjopt=har_kjopt, budsjett=budsjett, med_kurs=len(aktuelle),
                   med_anslag=len(anslag), vurdert=len(kandidater), kvalifisert=len(valg))
    con.execute("INSERT INTO utbytte_vurdering (maaned, type, data) VALUES (?,?,?)",
                (m, type_, json.dumps(rapport, ensure_ascii=False, allow_nan=False)))
    with laering.isolert(con):
        laering.utbytte(con, rapport, kand, valg)
    if type_ == "valg" and not har_kjopt:
        f = valg[0]
        con.execute("INSERT INTO utbytte_kjop VALUES (?,?,?,?,?,?)",
                    (dato, f["yahoo"], f["antall"], f["kurs"], f["kost"], "forslag"))
    return rapport


def tall(x):
    return f"{x:,.2f}".replace(",", " ").replace(".", ",")


def melding(r):
    tittel = {"forelopig": "Foreløpig utbyttevurdering", "avvent": "Utbyttesparing · avvent",
              "valg": "Månedens utbytteforslag"}[r["type"]]
    linjer = [f"<b>{tittel} · {r['tidspunkt'][:10]}</b>"]
    if r["allerede_kjopt"]:
        linjer.append("Modellen har allerede brukt månedens innskudd. Kun sammenligning, ingen ny handel.")
    if r["type"] == "forelopig":
        linjer.append("Venter på ferske kurser og gyldige anslag. Ny sjekk senest den 17.")
    if not r["alternativer"]:
        linjer.append("Ingen bekreftet kandidat med tilgjengelige data og andelsgrenser.")
    for i, f in enumerate(r["alternativer"], 1):
        v = f["valuta"]
        dato = f["kursdato"] + (" kl. " + f["tid"] if f["tid"] else " sluttkurs")
        linjer.append(f"\n<b>{i}. {notify.esc(f['navn'])} ({notify.esc(f['yahoo'])})</b>\n"
                      f"{tall(f['kurs'])} {v} · {dato}\n"
                      f"Anslått årsutbytte {tall(f['forventet'])} {v} per aksje gir {tall(100*f['direkte'])} % brutto.\n"
                      f"Treårsmedian {tall(f['normal'])} {v} · vanlig direkteavkastning {tall(100*f['historisk'])} %.")
        if i == 1:
            linjer.append(f"{f['antall']} aksjer ≈ {tall(f['kost'])} kr med kurtasje. "
                          f"Anslått årsutbytte ≈ {tall(f['brutto'])} kr før skatt.")
    linjer.append(f"\nYahoo Finance · {r['med_anslag']} årsanslag for {r['med_kurs']} kurser. "
                  "Forsinkede kurser. Utbyttet kan endres. Ingen ordre sendes.")
    linjer.append('<a href="https://kimholten-ops.github.io/nordic-momentum-scout/#utbytte">Se Utbytte</a>')
    return "\n".join(linjer)


def varsle(con, na, rapport):
    if not rapport or not i_vindu(na):
        return False
    nokkel = (na.strftime("%Y-%m"), rapport["type"])
    if not con.execute("SELECT 1 FROM utbytte_vurdering WHERE maaned=? AND type=? AND varslet IS NULL",
                       nokkel).fetchone():
        return False
    if notify.send(melding(rapport), push=False):
        con.execute("UPDATE utbytte_vurdering SET varslet=? WHERE maaned=? AND type=?",
                    (na.isoformat(), *nokkel))
        con.commit()
        return True
    print("::warning::Telegram bekreftet ikke levering. Prøver igjen ved neste kjøring i sparevinduet.")
    return False
