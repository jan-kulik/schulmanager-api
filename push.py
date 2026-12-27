"""Vergleicht Änderungen mit dem zuletzt gemeldeten Stand und schickt sie über ntfy."""

from datetime import date, timedelta

import httpx

TAGE = ("Mo", "Di", "Mi", "Do", "Fr", "Sa", "So")
FELDER = ("datum", "stunde", "fach", "kurs", "raum", "lehrer", "markierungen", "frei", "kommentar")


def meldbar(stunden, heute):
    """Alle markierten Stunden ab heute. Das ist auch die Form, in der Gemeldetes gespeichert wird."""
    return [{f: s[f] for f in FELDER} for s in stunden if s["markierungen"] and s["datum"] >= str(heute)]


def nachricht(stunden, gemeldet, heute):
    """Text zu allem, was sich seit `gemeldet` geändert hat, oder None."""
    aktuell = meldbar(stunden, heute)
    zeilen = [(s, _text(s)) for s in aktuell if s not in gemeldet]
    markiert = {_platz(s) for s in aktuell}
    vorhanden = {_platz(s) for s in stunden}
    for s in gemeldet:
        if s["datum"] >= str(heute) and _platz(s) not in markiert:
            weg = "findet wieder regulär statt" if _platz(s) in vorhanden else "steht nicht mehr im Plan"
            zeilen.append((s, weg))

    gruppen = {}
    for s, text in sorted(zeilen, key=lambda z: (z[0]["datum"], str(z[0]["stunde"]).zfill(2))):
        nummern = gruppen.setdefault((s["datum"], s["fach"], s["kurs"], text), [])
        if s["stunde"] not in nummern:
            nummern.append(s["stunde"])
    return "\n".join(
        f"{_tag(datum, heute)} {'/'.join(f'{n}.' for n in nummern)} Std. {fach or 'Stunde'}: {text}"
        for (datum, fach, _, text), nummern in gruppen.items()
    ) or None


def _platz(s):
    return s["datum"], s["stunde"], s["kurs"]


def _tag(datum, heute):
    tag = date.fromisoformat(datum)
    sonntag = heute + timedelta(days=6 - heute.weekday())
    return TAGE[tag.weekday()] + (f" {tag:%d.%m.}" if tag > sonntag else "")


def _text(s):
    raum = s["raum"] or "unbekannt"
    texte = {
        "EVA": "EVA",
        "RAUMWECHSEL": f"Raumwechsel, jetzt {raum}",
        "VERTRETUNG": f"Vertretung ({', '.join(s['lehrer']) or 'Lehrkraft unbekannt'})",
        "ENTFALL": "Entfall, frei" if s["frei"] else "Entfall, aber anderer Eintrag in dieser Stunde",
        "KLAUSUR": f"Klausur, Raum {raum}",
        "SONDERSTUNDE": f"Sonderstunde, Raum {raum}",
        "UNBEKANNT": f"Änderung ({s['kommentar'] or 'ohne Angabe'})",
    }
    return " + ".join(texte[m] for m in s["markierungen"])


class Ntfy:
    def __init__(self, url, topic, token=None, transport=None):
        self._url, self._topic = url, topic
        self._http = httpx.Client(timeout=15, transport=transport,
                                  headers={"Authorization": f"Bearer {token}"} if token else {})

    def senden(self, text):
        """True, wenn ntfy die Nachricht angenommen hat."""
        try:
            antwort = self._http.post(self._url, json={
                "topic": self._topic, "title": "Stundenplan", "message": text})
        except httpx.HTTPError:
            return False
        return antwort.is_success
