# Schulmanager-API (inoffiziell)

> **Inoffizielles Projekt ohne Verbindung zur Schulmanager Online GmbH.** Es nutzt keine offizielle Schnittstelle und kann jederzeit kaputtgehen. Nutzung auf eigenes Risiko und nur mit dem eigenen Account.

Ein kleiner Dienst für den eigenen Rechner oder Homeserver. Er meldet sich mit deinem Schulmanager-Account an, holt regelmäßig Stundenplan, Hausaufgaben und Schulkalender und stellt sie als JSON-API bereit. Auf Wunsch schickt er bei Änderungen im Stundenplan eine Push-Nachricht über [ntfy](https://ntfy.sh).

- Er liest nur. Nachrichten, Elternbriefe, Krankmeldungen und Zahlungen fasst er nicht an.
- Deine Zugangsdaten bleiben auf deinem Gerät und gehen nur an Schulmanager.
- Er erkennt EVA, Raumwechsel, Vertretung, Entfall, Klausuren und Sonderstunden. `frei` ist nur `true`, wenn in der Stunde wirklich nichts anderes eingetragen ist.

## Einrichtung

Du brauchst Docker mit Compose ab Version 2.30 (`docker compose version`).

1. Diese Seite über den grünen Knopf „Code“ klonen und in den Ordner wechseln.

2. Einstellungen anlegen:

   ```bash
   cp .env.example .env
   chmod 600 .env
   openssl rand -hex 32
   nano .env
   ```

   Trage E-Mail und Passwort ein, und bei `API_KEY` die Ausgabe von `openssl`.

3. Starten:

   ```bash
   docker compose up -d --build
   ```

4. Nach etwa einer Minute prüfen:

   ```bash
   curl http://127.0.0.1:8000/health
   ```

   Steht dort nicht `"status":"ok"`, zeigt `docker compose logs` den Grund. Nach einem abgelehnten Login versucht es der Dienst absichtlich nicht noch einmal: `.env` korrigieren und `docker compose up -d --force-recreate` ausführen.

## Einstellungen

| Name | Pflicht | Bedeutung |
|---|---|---|
| `SCHULMANAGER_EMAIL` | ja | E-Mail oder Benutzername wie auf der Webseite |
| `SCHULMANAGER_PASSWORT` | ja | Passwort, ohne Anführungszeichen |
| `API_KEY` | ja | Schützt deine API. Lang und zufällig wählen |
| `SCHUELER_ID` | nur bei mehreren Kindern | Die möglichen IDs stehen beim ersten Start im Log |
| `INSTITUTION_ID` | nur bei mehreren Schulen | Die möglichen IDs stehen beim ersten Start im Log |
| `EVA_BEGRIFFE` | nein | Kommentare, die EVA bedeuten, durch Komma getrennt. Standard: `EVA,Eigenverantwortliches Arbeiten` |
| `KLAUSURRAUM_BEGRIFFE` | nein | Eine Sonderstunde gilt als Klausur, wenn der Raumname eines dieser Wörter enthält. Standard: `Klausur` |
| `NTFY_TOPIC` | nein | Schaltet Push ein. Lang und zufällig wählen, denn auf ntfy.sh kann jeder mitlesen, der das Topic kennt |
| `NTFY_URL` | nein | Standard: `https://ntfy.sh` |
| `NTFY_TOKEN` | nein | Nur für geschützte Topics |

Enthält dein Passwort ein `$`, kann Compose eine Warnung ausgeben, in der ein Teil des Passworts steht. Der Wert kommt trotzdem richtig an. Gib diese Warnung nicht weiter.

## Benutzung

```bash
KEY=$(grep '^API_KEY=' .env | cut -d= -f2)
curl -H "Authorization: Bearer $KEY" http://127.0.0.1:8000/stundenplan
curl -H "Authorization: Bearer $KEY" "http://127.0.0.1:8000/stundenplan?von=2026-02-09&bis=2026-02-13"
curl -H "Authorization: Bearer $KEY" http://127.0.0.1:8000/aenderungen
```

| Endpunkt | Inhalt |
|---|---|
| `GET /stundenplan?von=&bis=` | Stunden dieser und der nächsten Woche. Ohne Angaben ab heute |
| `GET /aenderungen` | Nur Stunden mit Markierung, ab heute |
| `GET /hausaufgaben` | Neueste zuerst. `aufgegebenAm` ist nicht das Abgabedatum |
| `GET /kalender` | Termine und Ferien der nächsten 90 Tage |
| `GET /health` | Status, ohne API-Key |
| `GET /docs` | Dokumentation zum Ausprobieren, ohne API-Key |

Jede Datenantwort enthält `aktualisiertAm` und `veraltet`. Klappt ein Abruf nicht, bleibt der letzte Stand erhalten und `veraltet` wird `true`. Gibt es noch gar keine Daten, kommt der Status 503.

Eine Stunde sieht so aus:

```json
{"datum": "2026-02-13", "stunde": 3, "von": "10:00", "bis": "10:45", "woche": "A",
 "fach": "Mathematik", "kurs": "Ma G1", "raum": "R2", "lehrer": ["L1"],
 "markierungen": ["EVA", "RAUMWECHSEL"], "frei": false,
 "original": {"raum": "R1", "lehrer": ["L1"]}, "kommentar": "EVA"}
```

Mögliche Markierungen: `EVA`, `RAUMWECHSEL`, `VERTRETUNG`, `ENTFALL`, `KLAUSUR`, `SONDERSTUNDE`, `UNBEKANNT`.

Bei ganztägigen Terminen sind `von` und `bis` reine Daten, `bis` ist der letzte Tag.

Abgerufen wird Montag bis Freitag von 6 bis 18 Uhr etwa alle 15 Minuten, sonst alle 2 Stunden. Hausaufgaben und Kalender immer nur alle 2 Stunden. Bitte nicht häufiger einstellen.

### Nur der Client

`schulmanager.py` braucht nur `httpx` und lässt sich auch ohne den Dienst verwenden:

```python
from schulmanager import SchulmanagerClient

client = SchulmanagerClient("name@example.org", "passwort")
print(client.hausaufgaben())
```

## Sicherheit

- Der Dienst ist nur auf dem eigenen Gerät erreichbar (`127.0.0.1`). **Stelle ihn nicht ohne HTTPS und zusätzlichen Zugriffsschutz ins Internet.** Für unterwegs eignet sich ein VPN.
- **Poste in Issues keine Zugangsdaten und keine Rohantworten.** Den Aufbau der Antworten ohne Inhalte zeigt:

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
