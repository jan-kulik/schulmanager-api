"""Lesender Client für Schulmanager Online. Inoffiziell, unabhängig von FastAPI nutzbar.

Fehlermeldungen enthalten absichtlich nie Rohantworten, Passwort oder JWT.
"""

import base64
import json
import logging
import os
import re
import time
from email.utils import parsedate_to_datetime

import httpx

log = logging.getLogger("schulmanager")

BASIS_URL = "https://login.schulmanager-online.de"

# Nur lesende Endpunkte. Alles andere wird abgelehnt.
ERLAUBT = frozenset({
    ("schedules", "get-actual-lessons"),
    ("schedules", "get-class-hours"),
    ("schedules", "get-occurrences-of-current-term"),
    ("classbook", "get-homework"),
    ("calendar", "get-events-for-user"),
})


class SchulmanagerFehler(Exception):
    """Abruf fehlgeschlagen, ein späterer Versuch kann klappen."""


class ZuVieleAnfragen(SchulmanagerFehler):
    """HTTP 429. `warten` sagt, wie viele Sekunden Ruhe sein soll."""

    def __init__(self, warten):
        super().__init__("Schulmanager bremst gerade (HTTP 429)")
        self.warten = warten


class ModulGesperrt(SchulmanagerFehler):
    """Der Endpunkt selbst antwortet mit 403: Das Modul ist für den Account nicht freigeschaltet."""


class AnmeldungGestoppt(SchulmanagerFehler):
    """Anmeldung oder Konfiguration passt nicht. Erst nach Neustart wieder versuchen."""


def client_aus_umgebung(env=os.environ):
    # Leerzeichen am Rand sind in einer .env schnell passiert und führen sonst zu einem 401
    email, passwort = env.get("SCHULMANAGER_EMAIL", "").strip(), env.get("SCHULMANAGER_PASSWORT", "")
    if not email or not passwort:
        raise AnmeldungGestoppt("SCHULMANAGER_EMAIL und SCHULMANAGER_PASSWORT müssen in der .env stehen.")
    if passwort != passwort.strip():
        log.warning("SCHULMANAGER_PASSWORT beginnt oder endet mit einem Leerzeichen. Ist das Absicht?")
    try:
        schueler_id, institution_id = (int(env.get(n) or 0) or None for n in ("SCHUELER_ID", "INSTITUTION_ID"))
    except ValueError:
        raise AnmeldungGestoppt("SCHUELER_ID und INSTITUTION_ID müssen Zahlen sein.") from None
    return SchulmanagerClient(email, passwort, schueler_id, institution_id)


class SchulmanagerClient:
    def __init__(self, email, passwort, schueler_id=None, institution_id=None, transport=None):
        self._email = email
        self._passwort = passwort
        self._schueler_id = schueler_id
        self._institution_id = institution_id
        self._http = httpx.Client(base_url=BASIS_URL, timeout=30, transport=transport)
        self._jwt = None
        self._jwt_bis = 0
        self._gestoppt = None
        self._gewarnt = set()
        self.schueler = None
        self.bundle_version = None
        self._neu_gesucht = None

    def anmelden(self):
        if self._gestoppt:
            raise AnmeldungGestoppt(self._gestoppt)
        try:
            self._anmelden()
        except AnmeldungGestoppt as fehler:
            self._gestoppt = str(fehler)
            raise

    def _anmelden(self):
        antwort = self._senden("POST", "/api/login", json={
            "emailOrUsername": self._email,
            "password": self._passwort,
            "mobileApp": False,
            "userId": None,
            "twoFactorCode": None,
            "institutionId": self._institution_id,
        })
        if antwort.status_code == 401:
            raise AnmeldungGestoppt("Login abgelehnt (401). Bitte E-Mail bzw. Benutzername und Passwort prüfen.")
        daten = _json(antwort, "Login")
        if daten.get("multipleAccounts"):
            auswahl = ", ".join(f"{a.get('id')} ({a.get('label')})" for a in daten["multipleAccounts"])
            raise AnmeldungGestoppt(f"Mehrere Schulen gefunden. Bitte INSTITUTION_ID setzen: {auswahl}")
        if daten.get("requireTwoFactorEmailCode") or daten.get("requireTOTP"):
            raise AnmeldungGestoppt("Accounts mit Zwei-Faktor-Anmeldung werden nicht unterstützt.")
        if not daten.get("jwt"):
            raise AnmeldungGestoppt(f"Login ohne Token beantwortet. Felder: {sorted(daten)}")
        self.schueler = self._schueler_waehlen(daten.get("user") or {})
        self._jwt = daten["jwt"]
        self._jwt_bis = _ablauf(self._jwt)

    def _schueler_waehlen(self, user):
        kandidaten = [e.get("student") for e in user.get("associatedParents") or []]
        kandidaten += [user.get("associatedStudent"), *(user.get("associatedStudents") or [])]
        nach_id = {s["id"]: s for s in kandidaten if s}
        if not nach_id:
            raise AnmeldungGestoppt("Im Account wurde kein Schüler gefunden.")
        auswahl = ", ".join(f"{i} ({s.get('firstname')})" for i, s in nach_id.items())
        if self._schueler_id is not None:
            if self._schueler_id not in nach_id:
                raise AnmeldungGestoppt(f"SCHUELER_ID passt nicht zum Account. Möglich: {auswahl}")
            return nach_id[self._schueler_id]
        if len(nach_id) > 1:
            raise AnmeldungGestoppt(f"Mehrere Kinder gefunden. Bitte SCHUELER_ID setzen: {auswahl}")
        return next(iter(nach_id.values()))

    def abrufen(self, *anfragen, optional=()):
        """Nimmt (modul, endpunkt, parameter) und liefert die Daten in derselben Reihenfolge.

        Schlägt ein Endpunkt fehl, gibt es einen Fehler. Nur die in `optional` liefern dann None.
        """
        for modul, endpunkt, _ in anfragen:
            if (modul, endpunkt) not in ERLAUBT:
                raise ValueError(f"Endpunkt nicht erlaubt: {modul}/{endpunkt}")
        if time.time() > self._jwt_bis - 300:
            self.anmelden()
        if not self.bundle_version:
            self.bundle_version_suchen()
        antwort = self._calls(anfragen)
        if antwort.status_code == 401:
            self.anmelden()
            antwort = self._calls(anfragen)
        elif antwort.status_code == 400:  # so antwortet der Server ohne passende bundleVersion
            # Eine Suche lädt viele Dateien, deshalb nach einem 400 höchstens einmal pro Stunde
            if self._neu_gesucht is None or time.monotonic() - self._neu_gesucht >= 3600:
                self._neu_gesucht = time.monotonic()
                bisher = self.bundle_version
                if self.bundle_version_suchen() != bisher:
                    antwort = self._calls(anfragen)
        ergebnisse = _json(antwort, "Abruf").get("results")
        if not isinstance(ergebnisse, list) or len(ergebnisse) != len(anfragen):
            raise SchulmanagerFehler("Abruf: Anzahl der Ergebnisse passt nicht zur Anfrage")
        daten = []
        for (modul, endpunkt, _), ergebnis in zip(anfragen, ergebnisse):
            ok = ergebnis.get("status") == 200 and "data" in ergebnis
            if not ok and endpunkt not in optional:
                art = ModulGesperrt if ergebnis.get("status") == 403 else SchulmanagerFehler
                raise art(f"{modul}/{endpunkt}: Status {ergebnis.get('status')}")
            daten.append(ergebnis["data"] if ok else None)
        return daten

    def stundenplan(self, *wochen):
        """Nimmt (start, ende) je Woche. Liefert (Stunden, Stundenzeiten, A/B-Wochen)."""
        schueler = self._angemeldeter_schueler()
        nebendaten = ("get-class-hours", "get-occurrences-of-current-term")
        *stunden, zeiten, ab_wochen = self.abrufen(
            *(("schedules", "get-actual-lessons",
               {"student": schueler, "start": str(start), "end": str(ende)}) for start, ende in wochen),
            ("schedules", "get-class-hours", {}),
            ("schedules", "get-occurrences-of-current-term", {}),
            optional=nebendaten,
        )
        if not all(isinstance(woche, list) for woche in stunden):
            raise SchulmanagerFehler("schedules/get-actual-lessons: Antwort ist keine Liste")
        for name, daten in zip(nebendaten, (zeiten, ab_wochen)):
            if not isinstance(daten, list) and name not in self._gewarnt:
                self._gewarnt.add(name)
                log.warning("schedules/%s liefert keine Daten, der Stundenplan kommt ohne sie", name)
        return ([s for woche in stunden for s in woche],
                zeiten if isinstance(zeiten, list) else [], ab_wochen if isinstance(ab_wochen, list) else [])

    def hausaufgaben(self):
        schueler = self._angemeldeter_schueler()
        return self.abrufen(("classbook", "get-homework", {"student": {"id": schueler["id"]}}))[0]

    def kalender(self, start, ende):
        """Liefert den Kalender (ohne Ferien, mit Ferien). Ferien erkennt man nur am Unterschied."""
        return tuple(self.abrufen(*(("calendar", "get-events-for-user", {
            "start": str(start), "end": str(ende), "includeHolidays": ferien}) for ferien in (False, True))))

    def _angemeldeter_schueler(self):
        if self.schueler is None:
            self.anmelden()
        return self.schueler

    def bundle_version_suchen(self):
        """Liest die Version aus den Skripten der Webseite (viele kleine Abrufe)."""
        start = self._text("/")
        haupt = re.findall(r'src="(static/main-[^"]+\.js)"', start)
        for skript in haupt:
            for teil in re.findall(r'from"\./([^"]+\.js)"', self._text(f"/{skript}")):
                js = self._text(f"/static/{teil}")
                name = re.search(r"bundleVersion:([\w$]+)", js)
                wert = name and re.search(rf'(?<![\w$]){re.escape(name[1])}="([0-9a-f]{{10}})"', js)
                if wert:
                    self.bundle_version = wert[1]
                    return self.bundle_version
        raise SchulmanagerFehler("bundleVersion wurde in den Skripten der Webseite nicht gefunden")

    def _calls(self, anfragen):
        return self._senden("POST", "/api/calls", headers={"Authorization": f"Bearer {self._jwt}"}, json={
            "bundleVersion": self.bundle_version,
            "requests": [{"moduleName": m, "endpointName": e, "parameters": p} for m, e, p in anfragen],
        })

    def _text(self, pfad):
        antwort = self._senden("GET", pfad)
        if antwort.status_code != 200:
            raise SchulmanagerFehler(f"Webseite: HTTP {antwort.status_code}")
        return antwort.text

    def _senden(self, methode, pfad, **optionen):
        try:
            antwort = self._http.request(methode, pfad, **optionen)
        except httpx.HTTPError as fehler:
            raise SchulmanagerFehler(f"Netzwerkfehler: {type(fehler).__name__}") from None
        if antwort.status_code == 429:
            raise ZuVieleAnfragen(_wartezeit(antwort.headers.get("Retry-After", "")))
        return antwort


def _json(antwort, was):
    if antwort.status_code != 200:
        raise SchulmanagerFehler(f"{was}: HTTP {antwort.status_code}")
    try:
        daten = antwort.json()
    except ValueError:
        daten = None
    if not isinstance(daten, dict):
        raise SchulmanagerFehler(f"{was}: Antwort ist kein JSON-Objekt")
    return daten


def _wartezeit(retry_after):
    """Sekunden aus Retry-After (Zahl oder Datum), sonst 5 Minuten."""
    if retry_after.isdecimal():
        return int(retry_after)
    try:
        return max(0, parsedate_to_datetime(retry_after).timestamp() - time.time())
    except ValueError:
        return 300


def _ablauf(jwt):
    try:
        teil = jwt.split(".")[1]
        return json.loads(base64.urlsafe_b64decode(teil + "=" * (-len(teil) % 4)))["exp"]
    except (IndexError, KeyError, ValueError):
        raise SchulmanagerFehler("Login: Token hat ein unbekanntes Format") from None
