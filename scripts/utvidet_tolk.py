"""Tolker historikken med flere parametere (src/utvidet.py) på PC-en om natten.

Bruker den lokale modellen (helst Qwen4 via llama-server: LOKAL_LLM=llamacpp i
lokal.env). Mens den kjører, står nattfabrikken på pause; den fortsetter når
skriptet er ferdig eller stoppet.

  python -m scripts.utvidet_tolk                       # rapporter og meldinger fra 2024-12-01
  python -m scripts.utvidet_tolk --siden 2025-06-01
  python -m scripts.utvidet_tolk --bare rapporter --til 07:30
  python -m scripts.utvidet_tolk --maks 20 --push-hver 0   # prøverunde

Rekkefølge: rapporter først (nyeste først), så børsmeldinger som ikke er
rutine. Kan avbrytes og startes igjen: det som står i jsonl-filene, hoppes over.
Svarene pushes til grenen «ollama-tolkninger» og importeres av workflowen
«Importer Ollama-tolkninger».
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from scripts import ollama_tolk as ot  # noqa: E402
from src import db, lokal_llm, utvidet  # noqa: E402
from src.klassifisering.forfilter import sjekk_rutine  # noqa: E402


def ko_rapporter(con, siden: str) -> list[dict]:
    """Rapporter for selskaper med kurser, fra og med «siden», nyeste først (samme utvalg som rapporttall)."""
    return [r for r in ot.ko_rapporter_alle(con) if (r["publisert"] or "") >= siden]


def ko_nyheter(con, siden: str) -> list[dict]:
    """Klassifiserte børsmeldinger (ikke rutine) for selskaper med ticker, nyeste først."""
    rader = con.execute(
        "SELECT n.url, h.tittel, h.publisert, n.brodtekst FROM klassifiseringer k "
        "JOIN hendelser h ON h.id = k.hendelse_id JOIN nyheter n ON n.id = h.kanonisk_nyhet_id "
        "JOIN selskaper s ON s.slug = h.selskap_slug "
        "WHERE k.status = 'ok' AND k.kategori IS NOT NULL AND k.kategori <> 'rutine' AND h.publisert >= ? "
        "AND s.yahoo IS NOT NULL AND s.yahoo <> '' "
        "AND k.id = (SELECT MAX(k2.id) FROM klassifiseringer k2 WHERE k2.hendelse_id = h.id AND k2.status = 'ok') "
        "ORDER BY h.publisert DESC", (siden,)).fetchall()
    sett, ut = set(), []
    for r in rader:
        if r["url"] and r["url"] not in sett and sjekk_rutine(r["tittel"] or "") is None:
            sett.add(r["url"])
            ut.append(dict(r))
    return ut


def _for_sent(til: str | None) -> bool:
    return bool(til) and datetime.now().strftime("%H:%M") >= til and datetime.now().hour < 12


def kjor(navn: str, ko: list[dict], fil: Path, nokkel: str, tolk, maks: int | None, push_hver: int,
         til: str | None) -> int:
    gjort = ot.ferdige(fil, nokkel, versjon=utvidet.VERSJON)
    ko = [r for r in ko if r[nokkel] not in gjort][: maks or None]
    print(f"\n{navn}: {len(ko)} i kø ({len(gjort)} allerede gjort). Modell {lokal_llm.navn()}.", flush=True)
    start, nye = time.time(), 0
    with fil.open("a", encoding="utf-8") as f:
        for k, r in enumerate(ko, 1):
            if _for_sent(til):
                print(f"Klokka er {til} – stopper for i dag.", flush=True)
                break
            try:
                rad = tolk(r)
            except ot.OllamaNede:
                print("Mistet kontakten med den lokale modellen.")
                return 1
            f.write(json.dumps(rad, ensure_ascii=False) + "\n")
            f.flush()
            nye += 1
            lokal_llm.hold()
            per = (time.time() - start) / k
            res = rad.get("resultat") or {}
            kort = ("FEIL " + rad["feil"][:60]) if "feil" in rad else (
                f"margin {res.get('margin_retning')}, utbytte {res.get('utbytte')}" if navn == "Rapporter"
                else f"kursdriver {res.get('kursdriver')}, {res.get('bindende') or '-'}")
            print(f"[{k}/{len(ko)}] {(r.get('publisert') or '')[:10]} {(r.get('slug') or r['url'].rsplit('/', 1)[-1])[:30]:<30} "
                  f"{kort}  ~{per:.0f}s/stk, {(len(ko) - k) * per / 3600:.1f} t igjen", flush=True)
            if push_hver and nye % push_hver == 0:
                ot.push(len(gjort) + nye)
    if push_hver and nye:
        ot.push(len(gjort) + nye)
    return 0


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--siden", default="2024-12-01")
    p.add_argument("--bare", choices=["rapporter", "nyheter"], default=None)
    p.add_argument("--maks", type=int, default=None)
    p.add_argument("--push-hver", type=int, default=25, help="0 = ikke push")
    p.add_argument("--til", default=None, help="stopp om morgenen, f.eks. 07:30")
    a = p.parse_args()
    ot.UT.parent.mkdir(parents=True, exist_ok=True)
    if not lokal_llm.start():
        print("Den lokale modellen svarer ikke.")
        return 1
    try:
        with db.session() as con:
            rapp = ko_rapporter(con, a.siden) if a.bare != "nyheter" else []
            nyh = ko_nyheter(con, a.siden) if a.bare != "rapporter" else []
        if rapp and kjor("Rapporter", rapp, ot.UT_UR, "group_id", ot.tolk_utvidet_rapport_rad,
                         a.maks, a.push_hver, a.til):
            return 1
        if nyh and kjor("Børsmeldinger", nyh, ot.UT_UN, "url", ot.tolk_utvidet_nyhet_rad,
                        a.maks, a.push_hver, a.til):
            return 1
    finally:
        lokal_llm.stopp()
    print("Ferdig.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
