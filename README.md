# Schulmanager-API (inoffiziell)

> **Inoffizielles Projekt ohne Verbindung zur Schulmanager Online GmbH.** Es nutzt keine offizielle Schnittstelle und kann jederzeit kaputtgehen. Nutzung auf eigenes Risiko und nur mit dem eigenen Account.

Eine kleine JSON-API für eigene Projekte, zum Beispiel ein Dashboard. Sie läuft auf deinem Rechner oder Homeserver, meldet sich mit deinem Schulmanager-Account an und liefert Stundenplan, Hausaufgaben und Schulkalender.

- **Nur auf Anfrage:** Ohne Anfrage an die API geht nichts an Schulmanager raus. Wann und wie oft abgefragt wird, entscheidet dein Projekt.
- **Nur lesen:** Nachrichten, Elternbriefe, Krankmeldungen und Zahlungen fasst sie nicht an.
- **Nichts wird gespeichert:** Zugangsdaten gehen nur an Schulmanager, der letzte Stand liegt nur im Arbeitsspeicher.
- **Änderungen werden erkannt:** EVA, Raumwechsel, Vertretung, Entfall, Klausuren und Sonderstunden.

## Einrichtung

Du brauchst Docker mit Compose ab Version 2.30 (`docker compose version`).

1. Projekt holen und Einstellungen anlegen:

   ```bash
   git clone https://github.com/jan-kulik/schulmanager-api.git
   cd schulmanager-api
   cp .env.example .env
   chmod 600 .env
   openssl rand -hex 32
   nano .env
   ```

   Trage E-Mail und Passwort ein, und bei `API_KEY` die Ausgabe von `openssl`.

2. Fertiges Image laden und starten:

   ```bash
   docker compose pull
   docker compose up -d
   ```

   Oder selbst bauen, zum Beispiel nach eigenen Änderungen:

   ```bash
   docker compose up -d --build
   ```

3. Testen:

   ```bash
   KEY=$(grep '^API_KEY=' .env | cut -d= -f2)
   curl -H "Authorization: Bearer $KEY" http://127.0.0.1:8000/stundenplan
   ```

Klappt etwas nicht, steht der Grund in der Antwort. Nach einem abgelehnten Login versucht es der Dienst absichtlich nicht noch einmal: `.env` korrigieren und `docker compose up -d --force-recreate` ausführen.

## Einstellungen

| Name | Pflicht | Bedeutung |
|---|---|---|
| `SCHULMANAGER_EMAIL` | ja | E-Mail oder Benutzername wie auf der Webseite |
| `SCHULMANAGER_PASSWORT` | ja | Passwort, ohne Anführungszeichen |
| `API_KEY` | ja | Schützt deine API. Lang und zufällig wählen |
| `SCHUELER_ID` | nur bei mehreren Kindern | Die möglichen IDs nennt die Antwort von `/stundenplan` |
| `INSTITUTION_ID` | nur bei mehreren Schulen | Die möglichen IDs nennt die Antwort von `/stundenplan` |
| `EVA_BEGRIFFE` | nein | Kommentare, die EVA bedeuten, durch Komma getrennt. Standard: `EVA,Eigenverantwortliches Arbeiten` |
| `KLAUSURRAUM_BEGRIFFE` | nein | Eine Sonderstunde gilt als Klausur, wenn der Raumname eines dieser Wörter enthält. Standard: `Klausur` |

Enthält dein Passwort ein `$`, kann Compose eine Warnung ausgeben, in der ein Teil des Passworts steht. Der Wert kommt trotzdem richtig an. Gib diese Warnung nicht weiter.

## Endpunkte

Alle außer `/health` und `/docs` verlangen `Authorization: Bearer <API_KEY>`.

| Endpunkt | Inhalt |
|---|---|
| `GET /stundenplan?von=&bis=` | Stunden, höchstens 5 Wochen am Stück. Ohne Angaben von heute bis Ende nächster Woche |
| `GET /aenderungen` | Nur Stunden mit Markierung, von heute bis Ende nächster Woche |
| `GET /hausaufgaben` | Neueste zuerst. `aufgegebenAm` ist nicht das Abgabedatum |
| `GET /kalender?von=&bis=` | Termine und Ferien, höchstens 1 Jahr. Ohne Angaben die nächsten 90 Tage |
| `GET /health` | Zustand des Dienstes. Löst nie einen Abruf aus |
| `GET /docs` | Dokumentation zum Ausprobieren |

Ein Datum hat die Form `2026-02-13`. Fehlt nur `bis`, reicht der Stundenplan bis zum Ende der Woche nach `von` und der Kalender 90 Tage weit.

Eine Stunde sieht so aus:

```json
{"datum": "2026-02-13", "stunde": 3, "von": "10:00", "bis": "10:45", "woche": "Woche A",
 "fach": "Mathematik", "kurs": "Ma G1", "raum": "R2", "lehrer": ["L1"],
 "markierungen": ["EVA", "RAUMWECHSEL"], "frei": false,
 "original": {"raum": "R1", "lehrer": ["L1"]}, "kommentar": "EVA"}
```

Mögliche Markierungen: `EVA`, `RAUMWECHSEL`, `VERTRETUNG`, `ENTFALL`, `KLAUSUR`, `SONDERSTUNDE`, `UNBEKANNT`. Liefert die Schule keine Stundenzeiten oder A/B-Wochen, sind `von`, `bis` oder `woche` `null`.

Bei ganztägigen Terminen sind `von` und `bis` reine Daten, `bis` ist der letzte Tag.

### Aktualität und Fehler

- `aktualisiertAm` sagt, wann die Daten wirklich bei Schulmanager geholt wurden. Ist dieselbe Abfrage jünger als 60 Sekunden, kommt die gemerkte Antwort.
- `veraltet: true` heißt: Der letzte Abruf ist fehlgeschlagen, das ist der Stand davor.

| Status | Bedeutung |
|---|---|
| 401 | API-Key fehlt oder ist falsch |
| 404 | Dieses Modul ist für deinen Account nicht freigeschaltet |
| 422 | Zeitraum ungültig oder zu lang |
| 502 | Abruf fehlgeschlagen und kein älterer Stand vorhanden |
| 503 | Login abgelehnt oder Einstellung falsch. Bis zum Neustart wird nichts mehr abgerufen |

`/health` zeigt als `status`: `bereit` (noch nichts abgefragt), `ok`, `fehler` (letzter Abruf fehlgeschlagen) oder `angehalten` (Login abgelehnt oder Einstellung falsch).

Bremst Schulmanager selbst mit HTTP 429, ruft der Dienst 5 Minuten lang nichts ab, oder so lange, wie Schulmanager verlangt.

## In andere Projekte einbinden

| Dein Projekt läuft | Adresse |
|---|---|
| direkt auf dem Server | `http://127.0.0.1:8000` |
| in einem anderen Container auf dem Server | `http://schulmanager-api:8000` |

Für einen anderen Container sieht dessen `compose.yaml` so aus. Die Schulmanager-API muss vorher einmal gestartet sein, damit es das Netzwerk gibt:

```yaml
services:
  mein-dashboard:
    build: .
    environment:
      SCHULMANAGER_API_URL: http://schulmanager-api:8000
      SCHULMANAGER_API_KEY: ${SCHULMANAGER_API_KEY}
    networks: [default, schulmanager]

networks:
  schulmanager:
    external: true
```

Der Key steht dabei in der `.env` des anderen Projekts.

Den Abstand legt dein Projekt fest. Unter 60 Sekunden bringt nichts, alle paar Minuten reichen für einen Stundenplan. Ein Beispiel in Python:

```python
import os
import time

import httpx

ABSTAND = 10 * 60  # Sekunden

api = httpx.Client(
    base_url=os.environ["SCHULMANAGER_API_URL"],
    headers={"Authorization": f"Bearer {os.environ['SCHULMANAGER_API_KEY']}"},
    timeout=30,
)

while True:
    try:
        antwort = api.get("/stundenplan")
        antwort.raise_for_status()
        daten = antwort.json()
        print("Stand:", daten["aktualisiertAm"], "veraltet:", daten["veraltet"])
        for s in daten["stunden"]:
            print(s["datum"], s["stunde"], s["fach"], s["markierungen"], "frei" if s["frei"] else "")
    except httpx.HTTPError as fehler:
        print("Schulmanager-API nicht erreichbar oder gestört:", fehler)
    time.sleep(ABSTAND)
```

- **Timeout mindestens 30 Sekunden:** Die erste Anfrage nach dem Start dauert wegen Login und Versionssuche länger. Gemessen waren es rund 2 Sekunden, bei langsamer Verbindung kann es mehr sein.
- **Der API-Key gehört ins Backend,** nie in JavaScript im Browser. Dort kann ihn jeder lesen.
- **Für „habe ich frei?“ das Feld `frei` nehmen,** nicht `ENTFALL`. Fällt eine Stunde aus, kann gleichzeitig eine Klausur oder Sonderstunde eingetragen sein.

### Nur der Client

`schulmanager.py` braucht nur `httpx` und lässt sich auch ohne den Dienst verwenden. Die 60-Sekunden-Bremse gibt es dort nicht:

```python
from schulmanager import SchulmanagerClient

client = SchulmanagerClient("name@example.org", "passwort")
print(client.hausaufgaben())
```

## Update von Version 1.0

Version 1.1 ruft nur noch auf Anfrage ab. Push-Nachrichten und den eigenen Zeitplan gibt es nicht mehr, `NTFY_*` in der `.env` wird ignoriert.

```bash
docker compose down
git pull
docker compose up -d --build
```

- **Netzwerk:** Es heißt jetzt immer `schulmanager`, vorher je nach Ordner zum Beispiel `schulmanager-api_default`. Projekte, die das alte Netzwerk nutzen, müssen auf den neuen Namen umgestellt werden. Stoppe sie vor dem Update, sonst kann Docker das alte Netzwerk nicht entfernen.
- **Altes Volume:** Es wird nicht mehr gebraucht und enthält noch den letzten Stundenplan. So findest du es:

  ```bash
  docker volume ls --filter name=schulmanager
  ```

  Es heißt je nach Ordner zum Beispiel `schulmanager-api_daten`. Prüfe den Namen, dann lösche es:

  ```bash
  docker volume rm schulmanager-api_daten
  ```

## Sicherheit

- Der Dienst ist nur auf dem eigenen Gerät erreichbar (`127.0.0.1`) und für Container im Netzwerk `schulmanager`. **Stelle ihn nicht ohne HTTPS und zusätzlichen Zugriffsschutz ins Internet.** Für unterwegs eignet sich ein VPN.
- **Poste in Issues keine Zugangsdaten und keine Antworten der API.** Den Aufbau der Rohdaten ohne Inhalte zeigt:

  ```bash
  docker compose run --rm schulmanager-api python probe.py --struktur
  ```

## Bekannte Grenzen

- Bisher nur an einer Schule und mit einem Schüleraccount getestet.
- Accounts mit Zwei-Faktor-Anmeldung oder Login über IServ/Microsoft funktionieren nicht.
- Das Klausurmodul fehlt, weil der Aufbau seiner Antworten unbekannt ist. Klausuren werden nur am Raumnamen erkannt.
- Mehrere Sonderstunden gleichzeitig werden alle ausgegeben. Welche davon dich betrifft, geht aus den Daten nicht hervor.
- An Tagen mit Kurzstunden stehen die normalen Uhrzeiten.
- Wiederkehrende Termine stehen einmal mit ihrem ersten Datum im Kalender, die Regel dazu in `wiederholung`.

## Tests

```bash
pip install -r requirements-dev.txt
python -m pytest
```

Die Tests brauchen kein Netz und keine Zugangsdaten. Alle Testdaten sind erfunden.

## Lizenz

[MIT](LICENSE)
