"""Macht aus den Rohdaten von Schulmanager die Stunden, Hausaufgaben und Termine der API."""

from collections import defaultdict
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

BERLIN = ZoneInfo("Europe/Berlin")
EVA_BEGRIFFE = ("EVA", "Eigenverantwortliches Arbeiten")
KLAUSURRAUM_BEGRIFFE = ("Klausur",)


def begriffe(text, standard):
    return tuple(b.strip() for b in (text or "").split(",") if b.strip()) or standard


def stunden_auswerten(roh, zeiten, ab_wochen, eva=EVA_BEGRIFFE, klausurraum=KLAUSURRAUM_BEGRIFFE):
    zeit_nach_id = {z["id"]: z for z in zeiten}
    woche_am = {tag[:10]: w["name"] for w in ab_wochen for tag in w["dates"]}
    slots = defaultdict(list)
    for i, eintrag in enumerate(roh):
        stunde_id, nummer = _stunde(eintrag)
        # Ohne Stunde ist unklar, was gleichzeitig liegt: jeder Eintrag bekommt einen eigenen Slot
        slots[eintrag["date"], stunde_id if nummer else f"ohne Stunde {i}"].append(eintrag)

    ergebnis = []
    for (datum, stunde_id), slot in slots.items():
        belegt = any(e.get("actualLesson") for e in slot)
        # Die Listen je Wochentag beginnen mit Sonntag
        tag = date.fromisoformat(datum).isoweekday() % 7
        zeit = zeit_nach_id.get(stunde_id)
        for eintrag in slot:
            neu, alt = eintrag.get("actualLesson"), eintrag.get("originalLessons") or []
            nummer = _stunde(eintrag)[1]
            ergebnis.append({
                "datum": datum,
                "stunde": int(nummer) if nummer and nummer.isdigit() else nummer,
                "von": zeit["fromByDay"][tag][:5] if zeit else None,
                "bis": zeit["untilByDay"][tag][:5] if zeit else None,
                "woche": woche_am.get(datum),
                **_angaben([neu] if neu else alt),
                "markierungen": _markierungen(eintrag, slot, eva, klausurraum) or ([] if nummer else ["UNBEKANNT"]),
                "frei": eintrag.get("type") == "cancelledLesson" and not belegt and nummer is not None,
                "original": {k: v for k, v in _angaben(alt).items() if k in ("raum", "lehrer")} if alt else None,
                "kommentar": _kommentar(eintrag),
            })
    return sorted(ergebnis, key=lambda s: (s["datum"], s["stunde"] is None, s["von"] or "", str(s["stunde"]).zfill(2)))


def _stunde(eintrag):
    """(ID, Nummer) der Schulstunde, oder (None, None), wenn eins davon fehlt."""
    stunde = eintrag.get("classHour") or {}
    stunde_id, nummer = stunde.get("id"), stunde.get("number")
    return (None, None) if stunde_id is None or nummer in (None, "") else (stunde_id, str(nummer))


def _markierungen(eintrag, slot, eva, klausurraum):
    typ, neu = eintrag.get("type"), eintrag.get("actualLesson") or {}
    alt = eintrag.get("originalLessons") or []
    kommentar = _kommentar(eintrag)
    if typ == "cancelledLesson":
        return ["ENTFALL"]
    if typ not in ("regularLesson", "changedLesson", "specialLesson"):
        return ["UNBEKANNT"]

    marken = []
    if kommentar and kommentar.casefold() in {b.casefold() for b in eva}:
        marken.append("EVA")
    if typ == "changedLesson":
        raum = (neu.get("room") or {}).get("id")
        if raum is not None and raum not in {(a.get("room") or {}).get("id") for a in alt}:
            marken.append("RAUMWECHSEL")
        if _lehrer_ids([neu]) != _lehrer_ids(alt):
            marken.append("VERTRETUNG")
    if typ == "specialLesson":
        raumname = ((neu.get("room") or {}).get("name") or "").casefold()
        if any(b.casefold() in raumname for b in klausurraum):
            marken.append("KLAUSUR")
        else:
            marken.append("SONDERSTUNDE")
            if any(_ersetzt(neu, a) for e in slot if e.get("type") == "cancelledLesson"
                   for a in e.get("originalLessons") or []):
                marken.append("VERTRETUNG")
    if not marken and (typ == "changedLesson" or kommentar):
        marken.append("UNBEKANNT")
    return marken


def _ersetzt(neu, alt):
    fach = (neu.get("subject") or {}).get("id")
    return (fach is not None and fach == (alt.get("subject") or {}).get("id")
            and _lehrer_ids([neu]) != _lehrer_ids([alt]))


def _lehrer_ids(stunden):
    return {l["id"] for s in stunden for l in s.get("teachers") or []}


def _kommentar(eintrag):
    text = eintrag.get("comment") or (eintrag.get("actualLesson") or {}).get("comment") or ""
    return text.strip() or None


def _angaben(stunden):
    """Fach, Kurs, Raum und Lehrerkürzel. Bei mehreren Originalstunden durch Komma getrennt."""
    def text(werte):
        return ", ".join(dict.fromkeys(w for w in werte if w)) or None
    return {
        "fach": text((s.get("subject") or {}).get("name") or s.get("subjectLabel") for s in stunden),
        "kurs": text(s.get("subjectLabel") for s in stunden),
        "raum": text((s.get("room") or {}).get("name") for s in stunden),
        "lehrer": list(dict.fromkeys(l["abbreviation"] for s in stunden for l in s.get("teachers") or [])),
    }


def hausaufgaben_auswerten(roh):
    return sorted(
        ({"aufgegebenAm": h["date"][:10], "fach": h["subject"], "text": h["homework"]} for h in roh),
        key=lambda h: h["aufgegebenAm"], reverse=True,
    )


def kalender_auswerten(ohne_ferien, mit_ferien):
    termine = []
    for liste in ("nonRecurringEvents", "recurringEvents"):
        normal = ohne_ferien[liste]
        termine += [_termin(t, ferien=t not in normal) for t in mit_ferien[liste]]
    return sorted(termine, key=lambda t: t["von"])


def _termin(roh, ferien):
    # `organizer` fehlt absichtlich: dort können volle Namen von Lehrkräften stehen
    von, bis = roh["start"], roh["end"]
    if roh["allDay"]:
        # Reines Datum, nicht umrechnen. Das Ende ist bei Schulmanager exklusiv, hier der letzte Tag.
        von = von[:10]
        bis = max(von, str(date.fromisoformat(bis[:10]) - timedelta(days=1)))
    else:
        von, bis = (datetime.fromisoformat(z).astimezone(BERLIN).isoformat(timespec="minutes") for z in (von, bis))
    return {
        "titel": roh["summary"], "ganztaegig": roh["allDay"], "von": von, "bis": bis, "ferien": ferien,
        "ort": roh.get("location"), "beschreibung": roh.get("description"),
        "wiederholung": roh.get("recurrencePattern"),
    }
