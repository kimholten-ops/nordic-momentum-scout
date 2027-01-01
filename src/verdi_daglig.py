"""Daglig skyjobb. Analyse i minnet, kun krypterte varselnivåer mellom kjøringer."""
import argparse
import base64
import json
import sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from src import notify, verdi
from src.config import TELEGRAM_CHAT_ID, TELEGRAM_TOKEN, TZ


def kryptering(token, chat):
    key = HKDF(algorithm=hashes.SHA256(), length=32, salt=b"scout-verdi-v1",
               info=b"price-alert-state:" + chat.encode()).derive(token.encode())
    return Fernet(base64.urlsafe_b64encode(key))


def gjenopprett(con, sti, boks):
    verdi.kryss(con, [], "")
    if sti.exists():
        try:
            rader = json.loads(boks.decrypt(sti.read_bytes()))
        except InvalidToken:
            print("Tidligere nivåer kunne ikke leses. Etablerer nytt utgangspunkt uten varsler.")
            return
        con.executemany("INSERT INTO verdi_nivaa VALUES (?,?,?,?,?)", rader)
        con.commit()


def lagre(con, sti, boks):
    rader = con.execute("SELECT yahoo, innenfor, sist, kryss, sendt FROM verdi_nivaa").fetchall()
    sti.write_bytes(boks.encrypt(json.dumps(rader).encode()))


def daglig(kilde, na, sti=None, send=None, boks=None):
    levert = []
    def varsle(melding):
        ok = send(melding)
        levert.append(ok)
        return ok

    with closing(sqlite3.connect(":memory:")) as con:
        if send:
            gjenopprett(con, sti, boks)
        resultat = verdi.kjor(con, na, varsle if send else None, kilde=kilde)
        data = verdi.les(con)
        if not data:
            raise RuntimeError("Ingen utbyttedata å behandle")
        dag = data["oppdatert"][:10]
        antall = len(data["rader"])
        ferske = sum(r.get("kursdato") == dag for r in data["rader"])
        innenfor = sum(r["status"] == "Innenfor" for r in data["rader"])
        print(f"{dag} · {antall} vurdert · {ferske} med kurs fra vurderingsdagen · {innenfor} innenfor")
        if not antall:
            raise RuntimeError("Tomt univers")
        if "status" in resultat:
            print(resultat["status"])
        if send:
            if False in levert:
                raise RuntimeError("Telegram kunne ikke levere. Kjør jobben på nytt samme dag.")
            lagre(con, sti, boks)
            print("Telegram aktivert. Meldinger levert i denne kjøringen", len(levert))
        else:
            print("Test uten varsling")
        return antall, innenfor, len(levert)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("database", type=Path)
    parser.add_argument("--nivaa", type=Path, help="Aktiver Telegram og lagre kryptert tilstand")
    args = parser.parse_args()
    if args.nivaa and not (TELEGRAM_TOKEN and TELEGRAM_CHAT_ID):
        raise SystemExit("Mangler Telegram-konfigurasjon")
    with closing(sqlite3.connect(args.database.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        if args.nivaa:
            daglig(db, datetime.now(TZ), args.nivaa, notify.send, kryptering(TELEGRAM_TOKEN, TELEGRAM_CHAT_ID))
        else:
            daglig(db, datetime.now(TZ))
