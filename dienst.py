"""Ruft Schulmanager regelmäßig ab und stellt den letzten Stand als JSON-API bereit."""

import hmac
import json
import logging
import os
import random
import tempfile
import threading
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from auswertung import (BERLIN, EVA_BEGRIFFE, KLAUSURRAUM_BEGRIFFE, begriffe, hausaufgaben_auswerten,
                        kalender_auswerten, stunden_auswerten)
from push import Ntfy, meldbar, nachricht
from schulmanager import AnmeldungGestoppt, SchulmanagerFehler, client_aus_umgebung

log = logging.getLogger("dienst")
ZWEI_STUNDEN = timedelta(hours=2)


def jetzt():
    return datetime.now(BERLIN)


def pause(zeit):
    """Abstand zum nächsten Abruf: werktags 6 bis 18 Uhr 15 Minuten, sonst 2 Stunden."""
    if zeit.weekday() < 5 and 6 <= zeit.hour < 18:
        return timedelta(minutes=15)
    sechs = zeit.replace(hour=6, minute=0, second=0, microsecond=0)
    if zeit.weekday() < 5 and zeit < sechs:
        return min(ZWEI_STUNDEN, sechs - zeit)
    return ZWEI_STUNDEN


class Dienst:
    def __init__(self, client, datei, ntfy=None, eva=EVA_BEGRIFFE, klausurraum=KLAUSURRAUM_BEGRIFFE):
        self.client, self.datei, self.ntfy = client, Path(datei), ntfy
        self.eva, self.klausurraum = eva, klausurraum
        self.stand = json.loads(self.datei.read_text("utf-8")) if self.datei.exists() else {}
        self.fehler = dict.fromkeys(("stundenplan", "hausaufgaben", "kalender"), False)
        self.angehalten = False
        self._rest_ab = None
        self._ende = threading.Event()

    def starten(self):
        threading.Thread(target=self._schleife, daemon=True).start()

    def beenden(self):
        self._ende.set()

    def _schleife(self):
        fehlversuche = 0
        while not self.angehalten:
            if self.abrufen():
                fehlversuche = 0
                warten = pause(jetzt()).total_seconds()
            elif self.angehalten:
                return
            else:
                fehlversuche += 1
                warten = min(60 * 2 ** min(fehlversuche, 6), 3420)  # mit Zufallsanteil höchstens 1 Stunde
            if self._ende.wait(warten + random.uniform(0, 180)):
                return

    def abrufen(self):
        """Ein Durchgang. False, wenn der Stundenplan nicht geholt werden konnte."""
        ok = self._versuchen("stundenplan", self._stundenplan_holen)
        if ok:
            self._pushen()
            if self._rest_ab is None or jetzt() >= self._rest_ab:
                self._rest_ab = jetzt() + ZWEI_STUNDEN
                self._versuchen("hausaufgaben", self._hausaufgaben_holen)
                if not self.angehalten:
                    self._versuchen("kalender", self._kalender_holen)
        return ok

    def _versuchen(self, bereich, holen):
        try:
            neu = holen()
            self._speichern({bereich: {**neu, "aktualisiertAm": jetzt().isoformat(timespec="seconds")}})
        except AnmeldungGestoppt as fehler:
            self.angehalten = True
            self.fehler = dict.fromkeys(self.fehler, True)
            log.error("Angehalten bis zum Neustart: %s", fehler)
            if self.ntfy:
                self.ntfy.senden("Anmeldung bei Schulmanager fehlgeschlagen. Der Dienst ruft nichts mehr ab, "
                                 "bis er neu gestartet wird. Details stehen im Log.")
            return False
        except SchulmanagerFehler as fehler:
            log.warning("%s: %s", bereich, fehler)
        except Exception as fehler:
            # Nur der Typ: die Meldung könnte Schuldaten enthalten
            log.error("%s: unerwarteter Fehler %s", bereich, type(fehler).__name__)
        else:
            self.fehler[bereich] = False
            return True
        self.fehler[bereich] = True
        return False

    def _stundenplan_holen(self):
        heute = jetzt().date()
        montag = heute - timedelta(days=heute.weekday())
        wochen = [(montag + timedelta(days=t), montag + timedelta(days=t + 6)) for t in (0, 7)]
        roh, zeiten, ab_wochen = self.client.stundenplan(*wochen)
        return {"von": str(montag), "bis": str(wochen[-1][1]),
                "stunden": stunden_auswerten(roh, zeiten, ab_wochen, self.eva, self.klausurraum)}

    def _hausaufgaben_holen(self):
        return {"hausaufgaben": hausaufgaben_auswerten(self.client.hausaufgaben())}

    def _kalender_holen(self):
        heute = jetzt().date()
        return {"termine": kalender_auswerten(*self.client.kalender(heute, heute + timedelta(days=90)))}

    def _pushen(self):
        if not self.ntfy:
            return
        heute, stunden = jetzt().date(), self.stand["stundenplan"]["stunden"]
        text = nachricht(stunden, self.stand.get("gemeldet", []), heute)
        if text and not self.ntfy.senden(text):
            log.warning("Push fehlgeschlagen, neuer Versuch beim nächsten Abruf")
            return
        self._speichern({"gemeldet": meldbar(stunden, heute)})

    def _speichern(self, neu):
        stand = {**self.stand, **neu}
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=self.datei.parent, delete=False) as f:
            json.dump(stand, f, ensure_ascii=False)
        os.replace(f.name, self.datei)
        self.stand = stand

    def lesen(self, bereich):
        """Letzter guter Stand. Ohne Daten ein Fehler, damit das nie wie 'keine Stunden' aussieht."""
        daten = self.stand.get(bereich)
        if daten is None:
            raise HTTPException(503, "Noch keine Daten abgerufen")
        return daten, {"aktualisiertAm": daten["aktualisiertAm"], "veraltet": self.veraltet(bereich)}

    def veraltet(self, bereich):
        daten = self.stand.get(bereich)
        return (daten is None or self.fehler[bereich]
                or jetzt() - datetime.fromisoformat(daten["aktualisiertAm"]) > timedelta(hours=3))


def dienst_aus_umgebung(env=os.environ):
    ntfy = None
    if env.get("NTFY_TOPIC"):
        ntfy = Ntfy(env.get("NTFY_URL") or "https://ntfy.sh", env["NTFY_TOPIC"], env.get("NTFY_TOKEN"))
    return Dienst(
        client_aus_umgebung(env), Path(env.get("DATEN_ORDNER") or "/daten") / "stand.json", ntfy,
        begriffe(env.get("EVA_BEGRIFFE"), EVA_BEGRIFFE),
        begriffe(env.get("KLAUSURRAUM_BEGRIFFE"), KLAUSURRAUM_BEGRIFFE),
    )


@asynccontextmanager
async def lebenszyklus(app):
    logging.basicConfig(level=logging.WARNING, format="%(asctime)s %(levelname)s %(message)s")
    app.state.api_key = os.environ.get("API_KEY", "").strip()
    if not app.state.api_key:
        raise RuntimeError("API_KEY fehlt in der .env")
    app.state.dienst = dienst_aus_umgebung()
    app.state.dienst.starten()
    yield
    app.state.dienst.beenden()


app = FastAPI(title="Schulmanager-API (inoffiziell)", lifespan=lebenszyklus)


def angemeldet(request: Request,
               zugang: HTTPAuthorizationCredentials | None = Depends(HTTPBearer(auto_error=False))):
    if not zugang or not hmac.compare_digest(zugang.credentials.encode(), request.app.state.api_key.encode()):
        raise HTTPException(401, "API-Key fehlt oder ist falsch", {"WWW-Authenticate": "Bearer"})
    return request.app.state.dienst


@app.get("/stundenplan")
def stundenplan(von: date | None = None, bis: date | None = None, dienst: Dienst = Depends(angemeldet)):
    daten, meta = dienst.lesen("stundenplan")
    von, bis = str(von or jetzt().date()), str(bis or daten["bis"])
    if von < daten["von"] or bis > daten["bis"] or von > bis:
        raise HTTPException(422, f"Gespeichert ist nur {daten['von']} bis {daten['bis']}")
    return {**meta, "von": von, "bis": bis, "stunden": [s for s in daten["stunden"] if von <= s["datum"] <= bis]}


@app.get("/aenderungen")
def aenderungen(dienst: Dienst = Depends(angemeldet)):
    daten, meta = dienst.lesen("stundenplan")
    heute = str(jetzt().date())
    if heute > daten["bis"]:
        raise HTTPException(503, f"Gespeichert ist nur {daten['von']} bis {daten['bis']}")
    return {**meta, "stunden": [s for s in daten["stunden"] if s["markierungen"] and s["datum"] >= heute]}


@app.get("/hausaufgaben")
def hausaufgaben(dienst: Dienst = Depends(angemeldet)):
    daten, meta = dienst.lesen("hausaufgaben")
    return {**meta, "hausaufgaben": daten["hausaufgaben"]}


@app.get("/kalender")
def kalender(dienst: Dienst = Depends(angemeldet)):
    daten, meta = dienst.lesen("kalender")
    return {**meta, "termine": daten["termine"]}


@app.get("/health")
def health(request: Request):
    dienst = request.app.state.dienst
    veraltet = dienst.veraltet("stundenplan")
    return {"status": "angehalten" if dienst.angehalten else "veraltet" if veraltet else "ok",
            "aktualisiertAm": dienst.stand.get("stundenplan", {}).get("aktualisiertAm"), "veraltet": veraltet}
