import json

import pytest
from daten import AB_WOCHEN, KUNST, ZEITEN, eintrag, ohne_stunde, stunde

from auswertung import (EVA_BEGRIFFE, begriffe, hausaufgaben_auswerten, kalender_auswerten,
                        stunden_auswerten)


def auswerten(*roh, **optionen):
    return stunden_auswerten(roh, ZEITEN, AB_WOCHEN, **optionen)


def marken(*roh, **optionen):
    return [s["markierungen"] for s in auswerten(*roh, **optionen)]


def test_regulaere_stunde_vollstaendig():
    assert auswerten(eintrag("regularLesson", stunde())) == [{
        "datum": "2026-02-13", "stunde": 3, "von": "10:00", "bis": "10:45", "woche": "A",
        "fach": "Mathematik", "kurs": "Ma G1", "raum": "R1", "lehrer": ["L1"],
        "markierungen": [], "frei": False, "original": None, "kommentar": None}]


@pytest.mark.parametrize("text", ["EVA", " eva ", "Eigenverantwortliches Arbeiten"])
def test_eva(text):
    s, = auswerten(eintrag("changedLesson", stunde(), stunde(), text))
    assert (s["markierungen"], s["frei"], s["raum"], s["lehrer"]) == (["EVA"], False, "R1", ["L1"])


def test_raumwechsel_ohne_kommentar():
    s, = auswerten(eintrag("changedLesson", stunde(raum=2), stunde(raum=1)))
    assert s["markierungen"] == ["RAUMWECHSEL"]
    assert (s["raum"], s["original"]) == ("R2", {"raum": "R1", "lehrer": ["L1"]})


def test_eva_und_raumwechsel_gleichzeitig():
    assert marken(eintrag("changedLesson", stunde(raum=2), stunde(raum=1), "EVA")) == [["EVA", "RAUMWECHSEL"]]


def test_vertretung():
    assert marken(eintrag("changedLesson", stunde(lehrer=2), stunde(lehrer=1))) == [["VERTRETUNG"]]


def test_entfall_ohne_ersatz_ist_frei():
    s, = auswerten(eintrag("cancelledLesson", alt=stunde()),)
    assert (s["markierungen"], s["frei"], s["fach"]) == (["ENTFALL"], True, "Mathematik")


def test_entfall_mit_sonderstunde_ist_nicht_frei():
    stunden = auswerten(eintrag("cancelledLesson", alt=stunde()), eintrag("specialLesson", stunde(fach=KUNST)))
    assert [(s["markierungen"], s["frei"]) for s in stunden] == [(["ENTFALL"], False), (["SONDERSTUNDE"], False)]


def test_eintrag_in_anderer_stunde_aendert_nichts_an_frei():
    stunden = auswerten(eintrag("cancelledLesson", alt=stunde()), eintrag("regularLesson", stunde(), nummer=6))
    assert stunden[0]["frei"] is True


def test_klausur_mit_gestrichener_stunde():
    klausur = eintrag("specialLesson", stunde(raumname="X9_Klausur"), kommentar="L1")
    assert marken(eintrag("cancelledLesson", alt=stunde()), klausur) == [["ENTFALL"], ["KLAUSUR"]]


def test_sonderstunde_mit_anderem_lehrer_ist_vertretung():
    roh = eintrag("cancelledLesson", alt=stunde(lehrer=1)), eintrag("specialLesson", stunde(lehrer=2))
    assert marken(*roh)[1] == ["SONDERSTUNDE", "VERTRETUNG"]


def test_drei_parallele_eintraege_bleiben_erhalten():
    roh = (eintrag("regularLesson", stunde()), eintrag("specialLesson", stunde(2)), eintrag("specialLesson", stunde(3)))
    assert marken(*roh) == [[], ["SONDERSTUNDE"], ["SONDERSTUNDE"]]


@pytest.mark.parametrize("roh", [
    eintrag("neuerTyp", stunde(), kommentar="Hallo"),
    eintrag("neuerTyp", kommentar="Hallo"),
    eintrag("changedLesson", stunde(), stunde(), "Hallo"),
])
def test_unbekanntes_wird_mit_originaltext_ausgegeben(roh):
    s, = auswerten(roh)
    assert (s["markierungen"], s["kommentar"]) == (["UNBEKANNT"], "Hallo")


def test_eigene_eva_begriffe():
    eva = begriffe("Selbststudium, SOL", EVA_BEGRIFFE)
    assert marken(eintrag("changedLesson", stunde(), stunde(), "sol"), eva=eva) == [["EVA"]]
    assert begriffe("", EVA_BEGRIFFE) == EVA_BEGRIFFE


def test_stundenzeit_je_wochentag_beginnt_mit_sonntag():
    zeiten = [{"id": 13, "fromByDay": [f"0{t}:00:00" for t in range(7)], "untilByDay": ["09:00:00"] * 7}]
    for datum, von in (("2026-02-09", "01:00"), ("2026-02-14", "06:00"), ("2026-02-15", "00:00")):
        s, = stunden_auswerten([eintrag("regularLesson", stunde(), datum=datum)], zeiten, [])
        assert s["von"] == von


def test_keine_namen_von_lehrkraeften():
    text = json.dumps(auswerten(eintrag("changedLesson", stunde(), stunde(lehrer=2))))
    assert "Vor" not in text and "Nach" not in text


def test_hausaufgaben_neueste_zuerst():
    roh = [{"date": d, "subject": "Kunst", "homework": "Malen"} for d in ("2026-02-03", "2026-02-10")]
    assert [h["aufgegebenAm"] for h in hausaufgaben_auswerten(roh)] == ["2026-02-10", "2026-02-03"]


def termin(start, ende, ganztaegig, titel="Fest", **mehr):
    return {"id": 1, "summary": titel, "start": start, "end": ende, "allDay": ganztaegig, **mehr}


def kalender(normal, ferien=(), wiederkehrend=()):
    return kalender_auswerten(
        {"nonRecurringEvents": normal, "recurringEvents": list(wiederkehrend)},
        {"nonRecurringEvents": [*ferien, *normal], "recurringEvents": list(wiederkehrend)})


@pytest.mark.parametrize("tag, exklusiv", [("2026-02-05", "2026-02-06"), ("2026-07-05", "2026-07-06")])
def test_ganztaegiger_termin_bleibt_am_richtigen_tag(tag, exklusiv):
    t, = kalender([termin(f"{tag}T00:00:00.000Z", f"{exklusiv}T00:00:00.000Z", True)])
    assert (t["von"], t["bis"], t["ferien"]) == (tag, tag, False)


def test_termin_mit_uhrzeit_in_ortszeit():
    t, = kalender([termin("2026-07-01T16:00:00.000Z", "2026-07-01T18:00:00.000Z", False)])
    assert (t["von"], t["bis"]) == ("2026-07-01T18:00+02:00", "2026-07-01T20:00+02:00")


def test_ferien_werden_erkannt():
    ferien = termin("2026-04-01T00:00:00.000Z", "2026-04-11T00:00:00.000Z", True, "Ferien")
    normal = termin("2026-02-05T00:00:00.000Z", "2026-02-06T00:00:00.000Z", True)
    assert [(t["titel"], t["bis"], t["ferien"]) for t in kalender([normal], [ferien])] == [
        ("Fest", "2026-02-05", False), ("Ferien", "2026-04-10", True)]


def test_wiederkehrender_termin_behaelt_seine_regel_und_veranstalter_fehlt():
    t, = kalender([], wiederkehrend=[termin("2026-02-05T00:00:00.000Z", "2026-02-06T00:00:00.000Z", True,
                                          recurrencePattern={"frequency": "Weekly"}, organizer="Vor Nach")])
    assert t["wiederholung"] == {"frequency": "Weekly"}
    assert "Vor Nach" not in t.values()


def test_ohne_stundenzeiten_und_ab_wochen():
    s, = stunden_auswerten([eintrag("regularLesson", stunde())], [], [])
    assert (s["stunde"], s["von"], s["bis"], s["woche"]) == (3, None, None, None)


@pytest.mark.parametrize("class_hour", [None, {}, {"id": 13, "number": None}])
@pytest.mark.parametrize("typ, angaben, erwartet", [
    ("regularLesson", {"neu": stunde()}, ["UNBEKANNT"]),
    ("cancelledLesson", {"alt": stunde()}, ["ENTFALL"]),
    ("changedLesson", {"neu": stunde(), "alt": stunde(), "kommentar": "EVA"}, ["EVA"]),
])
def test_eintrag_ohne_stunde(class_hour, typ, angaben, erwartet):
    normal, s = auswerten(ohne_stunde(typ, class_hour, **angaben), eintrag("regularLesson", stunde()))
    assert (normal["stunde"], normal["markierungen"]) == (3, [])
    assert (s["stunde"], s["von"], s["bis"], s["frei"]) == (None, None, None, False)
    assert (s["fach"], s["markierungen"]) == ("Mathematik", erwartet)


def test_eintraege_ohne_stunde_gelten_nicht_als_gleicher_slot():
    roh = (ohne_stunde("cancelledLesson", alt=stunde(lehrer=1)), ohne_stunde("specialLesson", neu=stunde(lehrer=2)),
           eintrag("cancelledLesson", alt=stunde()))
    assert [(s["markierungen"], s["frei"]) for s in auswerten(*roh)] == [
        (["ENTFALL"], True), (["ENTFALL"], False), (["SONDERSTUNDE"], False)]


@pytest.mark.parametrize("class_hour", [None, {"id": 13, "number": "3"}])
def test_fehlendes_datum_bleibt_ein_fehler(class_hour):
    roh = ohne_stunde("regularLesson", class_hour, neu=stunde())
    with pytest.raises(TypeError):
        auswerten({**roh, "date": None})
    del roh["date"]
    with pytest.raises(KeyError):
        auswerten(roh)
