"""Bausteine für erfundene Rohdaten im Format von Schulmanager."""

MATHE, KUNST = {"id": 1, "name": "Mathematik"}, {"id": 2, "name": "Kunst"}

ZEITEN = [{"id": 10 + n, "number": str(n),
           "fromByDay": ["00:00:00"] + [f"{7 + n:02}:00:00"] * 6,
           "untilByDay": ["00:00:00"] + [f"{7 + n:02}:45:00"] * 6} for n in range(1, 11)]
AB_WOCHEN = [{"id": 1, "name": "A", "dates": ["2026-02-13"]}]


def stunde(raum=1, lehrer=1, fach=MATHE, raumname=None):
    return {"room": {"id": raum, "name": raumname or f"R{raum}"}, "subject": fach,
            "teachers": [{"id": lehrer, "abbreviation": f"L{lehrer}", "firstname": "Vor", "lastname": "Nach"}],
            "subjectLabel": f"{fach['name'][:2]} G1"}


def eintrag(typ, neu=None, alt=None, kommentar=None, datum="2026-02-13", nummer=3):
    e = {"type": typ, "date": datum, "comment": kommentar, "classHour": {"id": 10 + nummer, "number": str(nummer)}}
    if neu:
        e["actualLesson"] = neu
    if alt:
        e["originalLessons"] = [alt]
    return e


def ohne_stunde(typ, class_hour=None, **angaben):
    return {**eintrag(typ, **angaben), "classHour": class_hour}
