"""JSON-API für andere Projekte. Ruft Schulmanager nur ab, wenn jemand die API anfragt."""

import hmac
import logging
import os
import threading
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from auswertung import (BERLIN, EVA_BEGRIFFE, KLAUSURRAUM_BEGRIFFE, begriffe, hausaufgaben_auswerten,
                        kalender_auswerten, stunden_auswerten)
from schulmanager import (AnmeldungGestoppt, ModulGesperrt, SchulmanagerFehler, ZuVieleAnfragen,
                          client_aus_umgebung)

log = logging.getLogger("dienst")
BREMSE = 60  # Sekunden, in denen dieselbe Abfrage nicht noch einmal zu Schulmanager geht
SPEICHER_MAX = 20


def jetzt():
    return datetime.now(BERLIN)


def sekunden():
    return time.monotonic()


@dataclass
class Eintrag:
    daten: Any = None
    aktualisiert_am: str | None = None  # letzter erfolgreicher Abruf
    versucht: float = 0  # letzter Versuch, auch ein fehlgeschlagener
    fehler: Exception | None = None


class Dienst:
    def __init__(self, client, eva=EVA_BEGRIFFE, klausurraum=KLAUSURRAUM_BEGRIFFE, angehalten=None):
        self.client, self.eva, self.klausurraum = client, eva, klausurraum
        self.angehalten = angehalten  # Grund, warum bis zum Neustart nichts mehr abgerufen wird
        self.aktualisiert_am = None
        self._letzter = "bereit"
        self._speicher = {}
        self._lock = threading.Lock()
        self._pause_bis, self._pause_fehler = 0, None

    @property
    def status(self):
        return "angehalten" if self.angehalten else self._letzter

    def stundenplan(self, von, bis):
        """Ganze Wochen, damit ähnliche Zeiträume denselben Zwischenspeicher nutzen."""
        montag, letzter = von - timedelta(days=von.weekday()), bis - timedelta(days=bis.weekday())
        wochen = [(montag + timedelta(days=t), montag + timedelta(days=t + 6))
                  for t in range(0, (letzter - montag).days + 1, 7)]
        return self._holen(("stundenplan", montag, letzter), lambda: stunden_auswerten(
            *self.client.stundenplan(*wochen), self.eva, self.klausurraum))

    def hausaufgaben(self):
        return self._holen(("hausaufgaben",), lambda: hausaufgaben_auswerten(self.client.hausaufgaben()))

    def kalender(self, von, bis):
        return self._holen(("kalender", von, bis), lambda: kalender_auswerten(*self.client.kalender(von, bis)))

    def _holen(self, schluessel, abruf):
        """Liefert (Daten, Metadaten) oder einen HTTP-Fehler, aber nie leere Daten nach einem Fehler."""
        eintrag = self._gemerkt(schluessel)
        if eintrag is None:
            with self._lock:
                # Wer gewartet hat, findet hier meist schon das Ergebnis der Anfrage davor
                eintrag = self._gemerkt(schluessel) or self._abrufen(schluessel, abruf)
        if isinstance(eintrag.fehler, ModulGesperrt):
            raise HTTPException(404, "Dieses Modul ist für deinen Account nicht freigeschaltet")
        if eintrag.aktualisiert_am is None:
            grund = eintrag.fehler if isinstance(eintrag.fehler, SchulmanagerFehler) else "unerwartete Antwort"
            raise HTTPException(502, f"Abruf bei Schulmanager fehlgeschlagen: {grund}")
        return eintrag.daten, {"aktualisiertAm": eintrag.aktualisiert_am, "veraltet": eintrag.fehler is not None}

    def _gemerkt(self, schluessel):
        """Eintrag, der ohne neuen Abruf gilt, oder None."""
        if self.angehalten:
            raise HTTPException(503, self.angehalten)
        eintrag = self._speicher.get(schluessel)
        if eintrag and sekunden() - eintrag.versucht < BREMSE:
            return eintrag
        if sekunden() < self._pause_bis:
            alt = eintrag or Eintrag()
            return Eintrag(alt.daten, alt.aktualisiert_am, alt.versucht, self._pause_fehler)
        return None

    def _abrufen(self, schluessel, abruf):
        alt = self._speicher.get(schluessel) or Eintrag()
        neu = Eintrag(alt.daten, alt.aktualisiert_am)
        try:
            neu.daten = abruf()
            neu.aktualisiert_am = self.aktualisiert_am = jetzt().isoformat(timespec="seconds")
        except AnmeldungGestoppt as fehler:
            self.angehalten = str(fehler)
            # Der Grund kann Vornamen und IDs enthalten, deshalb steht er nur in der API-Antwort
            log.error("Bis zum Neustart angehalten. Den Grund nennt die Antwort von /stundenplan.")
            raise HTTPException(503, self.angehalten) from None
        except Exception as fehler:
            neu.fehler = fehler
            if isinstance(fehler, SchulmanagerFehler):
                log.warning("%s: %s", schluessel[0], fehler)
            else:
                # Nur der Typ: die Meldung könnte Schuldaten enthalten
                log.error("%s: unerwarteter Fehler %s", schluessel[0], type(fehler).__name__)
            if isinstance(fehler, ZuVieleAnfragen):
                self._pause_bis, self._pause_fehler = sekunden() + fehler.warten, fehler
        # Ein gesperrtes Modul ist eine klare Auskunft und keine Störung
        self._letzter = "fehler" if neu.fehler and not isinstance(neu.fehler, ModulGesperrt) else "ok"
        neu.versucht = sekunden()
        self._speicher.pop(schluessel, None)
        self._speicher[schluessel] = neu
        while len(self._speicher) > SPEICHER_MAX:
            del self._speicher[next(iter(self._speicher))]
        return neu


def dienst_aus_umgebung(env=os.environ):
    try:
        client, angehalten = client_aus_umgebung(env), None
    except AnmeldungGestoppt as fehler:
        client, angehalten = None, str(fehler)
        log.error("Angehalten: %s", fehler)
    return Dienst(client, begriffe(env.get("EVA_BEGRIFFE"), EVA_BEGRIFFE),
                  begriffe(env.get("KLAUSURRAUM_BEGRIFFE"), KLAUSURRAUM_BEGRIFFE), angehalten)


@asynccontextmanager
async def lebenszyklus(app):
    logging.basicConfig(level=logging.WARNING, format="%(asctime)s %(levelname)s %(message)s")
    app.state.api_key = os.environ.get("API_KEY", "").strip()
    if not app.state.api_key:
        raise RuntimeError("API_KEY fehlt in der .env")
    app.state.dienst = dienst_aus_umgebung()
    yield


app = FastAPI(title="Schulmanager-API (inoffiziell)", lifespan=lebenszyklus)


def angemeldet(request: Request,
               zugang: HTTPAuthorizationCredentials | None = Depends(HTTPBearer(auto_error=False))):
    if not zugang or not hmac.compare_digest(zugang.credentials.encode(), request.app.state.api_key.encode()):
        raise HTTPException(401, "API-Key fehlt oder ist falsch", {"WWW-Authenticate": "Bearer"})
    return request.app.state.dienst


def zeitraum(von, bis, standard_bis, tage_max, grenze):
    """Füllt fehlende Angaben auf: von ist sonst heute, bis ergibt sich sonst aus von."""
    von = von or jetzt().date()
    try:
        bis = bis or standard_bis(von)
        # Beide Wochen müssen ganz im gültigen Bereich von date liegen
        von - timedelta(days=6), bis + timedelta(days=6)
    except OverflowError:
        raise HTTPException(422, "Datum liegt außerhalb des gültigen Bereichs") from None
    if von > bis:
        raise HTTPException(422, "von liegt nach bis")
    if (bis - von).days >= tage_max:
        raise HTTPException(422, f"Höchstens {grenze} am Stück")
    return von, bis


def ende_naechster_woche(tag):
    return tag + timedelta(days=13 - tag.weekday())


@app.get("/stundenplan")
def stundenplan(von: date | None = None, bis: date | None = None, dienst: Dienst = Depends(angemeldet)):
    von, bis = zeitraum(von, bis, ende_naechster_woche, 35, "5 Wochen")
    stunden, meta = dienst.stundenplan(von, bis)
    return {**meta, "von": str(von), "bis": str(bis),
            "stunden": [s for s in stunden if str(von) <= s["datum"] <= str(bis)]}


@app.get("/aenderungen")
def aenderungen(dienst: Dienst = Depends(angemeldet)):
    heute = jetzt().date()
    stunden, meta = dienst.stundenplan(heute, ende_naechster_woche(heute))
    return {**meta, "stunden": [s for s in stunden if s["markierungen"] and s["datum"] >= str(heute)]}


@app.get("/hausaufgaben")
def hausaufgaben(dienst: Dienst = Depends(angemeldet)):
    daten, meta = dienst.hausaufgaben()
    return {**meta, "hausaufgaben": daten}


@app.get("/kalender")
def kalender(von: date | None = None, bis: date | None = None, dienst: Dienst = Depends(angemeldet)):
    termine, meta = dienst.kalender(*zeitraum(von, bis, lambda tag: tag + timedelta(days=90), 366, "1 Jahr"))
    return {**meta, "termine": termine}


@app.get("/health")
async def health(request: Request):  # async, damit wartende Abrufe die Antwort nicht aufhalten
    dienst = request.app.state.dienst
    return {"status": dienst.status, "aktualisiertAm": dienst.aktualisiert_am,
            "veraltet": dienst.status in ("fehler", "angehalten")}
