"""Tester egenskaper for hendelseshjernen (src/hjerne) på 5 og 50 dager.

Kjører hele walk-forward-simuleringen med og uten hver egenskap og
sammenligner rangkorrelasjon (alle vurderinger ut av utvalget), forskjellen
mellom beste og svakeste femdel, og papirhandlene. Nye kandidater lages her
uten å endre produksjonen:

- panel.tidel: aksjescoren fra faktormodellen slik den var uken før hendelsen
  (walk-forward, ingen fremtidsinformasjon). Finnes fra 2024-07.
- rapport.utsikter / rapport.omsvekst: siste kvartalsrapport (høyst 120 dager
  gammel) før hendelsen, tolket av Ollama.
- rapport.margin / .utbytte / .kapitalrisiko / .markedsutsikter / .forbehold /
  .engangsposter og nyhet.kursdriver / .bindende / .innsidere: flere parametere
  fra den lokale modellen (src/utvidet.py, tabellene utvidet_rapport og
  utvidet_nyhet). Mangler tolkningen, blir verdien «ukjent» / «ingen rapport».

  python -m scripts.test_hjerne_egenskaper [--horisonter 5,50] [--bare-utvidet]
"""
from __future__ import annotations

import json
import statistics as st
import sys
import time
from bisect import bisect_left
from datetime import date

from src import db, marked, rapport, utvidet
from src.hjerne import hendelser as hh
from src.hjerne import simuler
from src.panel import bygg, modell

AV_NAA = list(simuler.HJERNE_EGENSKAPER_AV)
NYE = ["panel.tidel", "rapport.utsikter", "rapport.omsvekst"] + utvidet.RAPPORT_EGENSKAPER + utvidet.NYHET_EGENSKAPER


def _panel_tidel(con) -> dict[str, tuple[list[str], list[int]]]:
    df = modell.forbered(bygg.bygg(bygg.last_data(con)))
    df = df[df["region"] == "Norden"]
    P = modell.walk_forward(df, modell.egenskaper(df))
    P = P.assign(tidel=P.groupby("dato")["p"].rank(pct=True).mul(10).clip(upper=9.999).astype(int) + 1)
    ut: dict[str, tuple[list, list]] = {}
    for (y, d), t in sorted(zip(zip(P["yahoo"], P["dato"]), P["tidel"]), key=lambda x: (x[0][0], x[0][1])):
        ds, ts = ut.setdefault(y, ([], []))
        ds.append(d)
        ts.append(int(t))
    return ut


def _rapporter(con) -> dict[str, list[tuple[str, dict]]]:
    ut: dict[str, list] = {}
    for r in con.execute("SELECT * FROM rapporttall ORDER BY publisert"):
        r = dict(zip([c[0] for c in con.execute("SELECT * FROM rapporttall LIMIT 0").description], r))
        ut.setdefault(r["slug"], []).append((r["publisert"], r))
    return ut


def _utvidet(con) -> tuple[dict[str, list[tuple[str, dict]]], dict[str, dict]]:
    """(rapporter per selskap, utvidet tolkning per nyhetshendelse-nøkkel)."""
    con.executescript(utvidet.SKJEMA)
    rap: dict[str, list] = {}
    for slug, publisert, data in con.execute("SELECT slug, publisert, data FROM utvidet_rapport ORDER BY publisert"):
        rap.setdefault(slug, []).append((publisert, json.loads(data)))
    nyh = {}
    for hid, data in con.execute(
            "SELECT h.id, u.data FROM utvidet_nyhet u JOIN nyheter n ON n.url = u.url "
            "JOIN hendelser h ON h.kanonisk_nyhet_id = n.id"):
        nyh[f"nyhet:{hid}"] = json.loads(data)
    return rap, nyh


def berik_utvidet(H, urap, unyh) -> None:
    for h in H:
        dag = h.publisert[:10]
        liste = [(d, r) for d, r in urap.get(h.slug, []) if d < h.publisert]
        siste = liste[-1] if liste else None
        ny_nok = siste and (date.fromisoformat(dag) - date.fromisoformat(siste[0][:10])).days <= 120
        h.egenskaper.update(utvidet.egenskaper_rapport(siste[1] if ny_nok else None))
        if h.kilde == "nyhet":
            h.egenskaper.update(utvidet.egenskaper_nyhet(unyh.get(h.nokkel)))
        else:
            h.egenskaper.update({k: "ikke nyhet" for k in utvidet.NYHET_EGENSKAPER})


def berik(H, panel, rap) -> None:
    for h in H:
        dag = h.publisert[:10]
        p = panel.get(h.yahoo)
        if p:
            k = bisect_left(p[0], dag) - 1
            t = p[1][k] if k >= 0 and (date.fromisoformat(dag) - date.fromisoformat(p[0][k])).days <= 10 else None
        else:
            t = None
        h.egenskaper["panel.tidel"] = ("ukjent" if t is None else "svak (1–3)" if t <= 3 else
                                       "middels (4–7)" if t <= 7 else "sterk (8–10)")
        liste = [(d, r) for d, r in rap.get(h.slug, []) if d < h.publisert]
        siste = liste[-1] if liste else None
        if siste and (date.fromisoformat(dag) - date.fromisoformat(siste[0][:10])).days <= 120:
            r = siste[1]
            h.egenskaper["rapport.utsikter"] = r.get("utsikter") or "ingen"
            v = rapport.avledet(r).get("rapport_omsvekst")
            h.egenskaper["rapport.omsvekst"] = ("ukjent" if v is None else "fall" if v < 0 else
                                                "0–10 %" if v < 0.10 else "over 10 %")
        else:
            h.egenskaper["rapport.utsikter"] = h.egenskaper["rapport.omsvekst"] = "ingen rapport siste 120 d"


def kjor_variant(H, kurser, horisont: int, av: list[str]) -> dict:
    simuler.HJERNE_EGENSKAPER_AV = av
    p = simuler.Param(horisont=horisont, stopp_atr=2.0 if horisont <= 20 else 4.0)
    r = simuler.kjor(H, kurser, p)
    k = simuler.kalibrering(r.prediksjoner)
    L = [t for t in r.trades if t.status != "åpen" and t.netto is not None]
    g = k.get("grupper") or []
    return {"rang": k.get("rangkorrelasjon"), "spenn": (g[-1]["faktisk"] - g[0]["faktisk"]) if g else None,
            "topp": g[-1]["faktisk"] if g else None, "handler": len(L),
            "mer": st.mean(t.netto - (t.marked or 0) for t in L) if L else None,
            "kr": sum(t.pnl_kr or 0 for t in L)}


def main() -> int:
    hor = [int(x) for x in (sys.argv[sys.argv.index("--horisonter") + 1] if "--horisonter" in sys.argv
                            else "5,50").split(",")]
    t0 = time.time()
    with db.session() as con:
        kurser = marked.last_kurser(con)
        H = hh.alle(con, kurser)
        berik(H, _panel_tidel(con), _rapporter(con))
        urap, unyh = _utvidet(con)
        berik_utvidet(H, urap, unyh)
        dekning = sum(1 for h in H if h.egenskaper.get("rapport.margin") != "ingen rapport siste 120 d")
        print(f"Utvidet: {sum(len(v) for v in urap.values())} rapporter, {len(unyh)} meldinger; "
              f"{dekning} av {len(H)} hendelser har en utvidet rapport siste 120 d.", flush=True)
    print(f"{len(H)} hendelser, beriket på {time.time() - t0:.0f} s", flush=True)
    varianter = {"dagens": AV_NAA + NYE}
    bare_utvidet = "--bare-utvidet" in sys.argv  # bare de nye parameterne fra src/utvidet.py (raskere)
    for f in [x for x in AV_NAA if x != "selskap.ask" and not bare_utvidet]:  # ASK er et filter, ikke en egenskap
        varianter[f"+ {f}"] = [x for x in AV_NAA if x != f] + NYE
    for f in [x for x in NYE if not bare_utvidet or x in utvidet.RAPPORT_EGENSKAPER + utvidet.NYHET_EGENSKAPER]:
        varianter[f"+ {f}"] = AV_NAA + [x for x in NYE if x != f]
    ut = {}
    for h in hor:
        for navn, av in varianter.items():
            r = kjor_variant(H, kurser, h, av)
            ut[f"{h}|{navn}"] = r
            b = ut[f"{h}|dagens"]
            print(f"{h:3}d {navn:28} rang {r['rang']:+.3f} ({r['rang'] - b['rang']:+.3f})  "
                  f"spenn {r['spenn'] * 100:+5.2f} pp  toppfemdel {r['topp'] * 100:+5.2f} %  "
                  f"handler {r['handler']:3}  mot børsen {r['mer'] * 100:+5.2f} %  {r['kr']:+8,.0f} kr", flush=True)
    json.dump(ut, open("/tmp/test_hjerne_egenskaper.json", "w"), indent=1)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
