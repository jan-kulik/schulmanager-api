"""Verbindungstest. Zeigt nur Anzahlen und Feldnamen, keine Schuldaten.

python probe.py [YYYY-MM-DD]    Anzahl je Stundentyp in dieser Woche
python probe.py --struktur      Aufbau der übrigen Antworten (Kalender, Hausaufgaben, Zeiten)
"""

import re
import sys
from collections import Counter
from datetime import date, timedelta

from schulmanager import SchulmanagerFehler, client_aus_umgebung


def form(wert):
    """Ersetzt jeden Inhalt durch seinen Typ. Von Datum und Uhrzeit bleibt nur das Muster."""
    if isinstance(wert, dict):
        return {k: form(v) for k, v in wert.items()}
    if isinstance(wert, list):
        return [f"{len(wert)}x", *_eindeutig(form(w) for w in wert)]
    if isinstance(wert, str):
        return re.sub(r"\d", "9", wert) if re.fullmatch(r"[\d:.TZ+-]*\d[:-]\d[\d:.TZ+-]*", wert) else "Text"
    return wert if wert is None or isinstance(wert, bool) else type(wert).__name__


def _eindeutig(werte):
    ergebnis = []
    for w in werte:
        if w not in ergebnis:
            ergebnis.append(w)
    return ergebnis


def zeigen(name, wert, einzug=0):
    rand = "  " * einzug
    if isinstance(wert, dict):
        print(f"{rand}{name}:")
        for k, v in wert.items():
            zeigen(k, v, einzug + 1)
    elif isinstance(wert, list):
        print(f"{rand}{name}: Liste, {wert[0]}, {len(wert) - 1} verschiedene Formen")
        for i, v in enumerate(wert[1:6], 1):
            zeigen(f"Form {i}", v, einzug + 1)
    else:
        print(f"{rand}{name}: {wert}")


def woche_zaehlen(client, tag):
    montag = tag - timedelta(days=tag.weekday())
    sonntag = montag + timedelta(days=6)
    stunden, _, _ = client.stundenplan((montag, sonntag))
    print(f"Woche {montag} bis {sonntag}: {len(stunden)} Einträge")
    for typ, anzahl in Counter(s.get("type") for s in stunden).most_common():
        print(f"  {typ}: {anzahl}")


def struktur(client):
    heute = date.today()
    start, ende = heute - timedelta(days=60), heute + timedelta(days=60)
    _, zeiten, ab_wochen = client.stundenplan((heute, heute))
    zeigen("Stundenzeiten", form(zeiten[:1]))
    zeigen("A/B-Wochen", form(ab_wochen))
    zeigen("Hausaufgaben", form(client.hausaufgaben()))
    ohne, mit = client.kalender(start, ende)
    zeigen("Kalender ohne Ferien", form(ohne))
    zeigen("Nur mit Ferien zusätzlich", form({k: [e for e in v if e not in ohne.get(k, [])]
                                              for k, v in mit.items() if isinstance(v, list)}))


def main():
    try:
        client = client_aus_umgebung()
        if sys.argv[1:] == ["--struktur"]:
            struktur(client)
        else:
            woche_zaehlen(client, date.fromisoformat(sys.argv[1]) if sys.argv[1:] else date.today())
    except SchulmanagerFehler as fehler:
        sys.exit(f"Fehler: {fehler}")


if __name__ == "__main__":
    main()
