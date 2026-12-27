import base64
import json
import time
from email.utils import formatdate

import httpx
import pytest

from schulmanager import (AnmeldungGestoppt, ModulGesperrt, SchulmanagerClient, SchulmanagerFehler,
                          ZuVieleAnfragen, client_aus_umgebung)

KIND_1 = {"id": 1, "firstname": "Kim"}
KIND_2 = {"id": 2, "firstname": "Alex"}
WEBSEITE = {
    "/": '<script src="static/main-AB12.js" type="module"></script>',
    "/static/main-AB12.js": 'import{a}from"./chunk-X.js";import{b}from"./chunk-Y.js";',
    "/static/chunk-X.js": 'var x="ffffffffff"',
    "/static/chunk-Y.js": 'var q,x=1;ax="eeeeeeeeee";$x="abcdef0123";r={bundleVersion:$x,requests:e}',
}


def jwt():
    inhalt = base64.urlsafe_b64encode(json.dumps({"exp": time.time() + 7200}).encode())
    return f"x.{inhalt.decode().rstrip('=')}.x"


def client(user=None, login=None, calls=(), **optionen):
    """Client mit nachgestelltem Server. `calls` sind die Antworten auf /api/calls der Reihe nach."""
    pfade, antworten = [], iter(calls)

    def server(anfrage):
        pfade.append(anfrage.url.path)
        if anfrage.url.path == "/api/login":
            return login or httpx.Response(200, json={"jwt": jwt(), "user": user})
        if anfrage.url.path in WEBSEITE:
            return httpx.Response(200, text=WEBSEITE[anfrage.url.path])
        return next(antworten)

    c = SchulmanagerClient("a@example.org", "geheim", transport=httpx.MockTransport(server), **optionen)
    c.bundle_version = "0123456789"
    return c, pfade


def ergebnis(status, data=None):
    return httpx.Response(200, json={"results": [{"status": status, "data": data}]})


def test_401_beim_login_fuehrt_zu_keinem_weiteren_versuch():
    c, pfade = client(login=httpx.Response(401))
    for _ in range(3):
        with pytest.raises(AnmeldungGestoppt):
            c.hausaufgaben()
    assert pfade == ["/api/login"]


def test_serverfehler_beim_login_darf_spaeter_wiederholt_werden():
    c, pfade = client(login=httpx.Response(503))
    for _ in range(2):
        with pytest.raises(SchulmanagerFehler) as fehler:
            c.anmelden()
        assert not isinstance(fehler.value, AnmeldungGestoppt)
    assert len(pfade) == 2


def test_zwei_kinder_ohne_schueler_id_halten_mit_meldung_an():
    eltern = {"associatedParents": [{"student": KIND_1}, {"student": KIND_2}]}
    c, _ = client(eltern)
    with pytest.raises(AnmeldungGestoppt, match=r"SCHUELER_ID.*1 \(Kim\), 2 \(Alex\)"):
        c.anmelden()
    c, _ = client(eltern, schueler_id=2)
    c.anmelden()
    assert c.schueler == KIND_2


@pytest.mark.parametrize("user", [{"associatedStudent": KIND_1}, {"associatedStudents": [KIND_1]}])
def test_schueleraccount(user):
    c, _ = client(user, calls=[ergebnis(200, [])])
    assert c.hausaufgaben() == []
    assert c.schueler == KIND_1


def test_einzelner_status_ungleich_200_ist_ein_fehler():
    c, _ = client({"associatedStudent": KIND_1}, calls=[ergebnis(500)])
    with pytest.raises(SchulmanagerFehler, match="get-homework: Status 500"):
        c.hausaufgaben()


def test_401_beim_abruf_meldet_genau_einmal_neu_an():
    c, pfade = client({"associatedStudent": KIND_1}, calls=[httpx.Response(401), httpx.Response(401)])
    with pytest.raises(SchulmanagerFehler, match="HTTP 401"):
        c.hausaufgaben()
    assert pfade == ["/api/login", "/api/calls"] * 2


def test_nicht_erlaubter_endpunkt_wird_ohne_anfrage_abgelehnt():
    c, pfade = client({"associatedStudent": KIND_1})
    with pytest.raises(ValueError):
        c.abrufen(("messenger", "get-messages", {}))
    assert pfade == []


def test_veraltete_bundle_version_wird_einmal_neu_gesucht():
    c, pfade = client({"associatedStudent": KIND_1}, calls=[httpx.Response(400), ergebnis(200, [])])
    assert c.hausaufgaben() == []
    assert c.bundle_version == "abcdef0123"
    assert pfade.count("/api/calls") == 2


def test_stundenplan_fasst_wochen_zusammen():
    antwort = httpx.Response(200, json={"results": [
        {"status": 200, "data": d} for d in (["a"], ["b", "c"], ["zeiten"], ["wochen"])]})
    c, _ = client({"associatedStudent": KIND_1}, calls=[antwort])
    assert c.stundenplan((1, 2), (3, 4)) == (["a", "b", "c"], ["zeiten"], ["wochen"])


def test_leerzeichen_hinter_der_email_werden_entfernt():
    c = client_aus_umgebung({"SCHULMANAGER_EMAIL": "a@example.org ", "SCHULMANAGER_PASSWORT": "x "})
    assert (c._email, c._passwort) == ("a@example.org", "x ")


def stundenplan_antwort(*ergebnisse):
    return httpx.Response(200, json={"results": [
        {"status": s, "data": daten} for s, daten in ergebnisse]})


@pytest.mark.parametrize("defekt", [(403, None), (500, None), (200, None), (200, {"x": 1})])
def test_nebendaten_sind_optional_und_warnen_nur_einmal(defekt, caplog):
    c, _ = client({"associatedStudent": KIND_1}, calls=[
        stundenplan_antwort((200, ["a"]), defekt, defekt) for _ in range(3)])
    for _ in range(3):
        assert c.stundenplan((1, 2)) == (["a"], [], [])
    assert len(caplog.records) == 2
    assert "get-class-hours" in caplog.text and "get-occurrences-of-current-term" in caplog.text


@pytest.mark.parametrize("defekt", [(403, []), (500, []), (200, None), (200, {"x": 1})])
def test_stunden_bleiben_pflicht(defekt):
    c, _ = client({"associatedStudent": KIND_1}, calls=[
        stundenplan_antwort((200, ["a"]), defekt, (200, []), (200, []))])
    with pytest.raises(SchulmanagerFehler, match="get-actual-lessons"):
        c.stundenplan((1, 2), (3, 4))


def test_status_403_eines_endpunkts_ist_ein_gesperrtes_modul():
    c, _ = client({"associatedStudent": KIND_1}, calls=[ergebnis(403)])
    with pytest.raises(ModulGesperrt):
        c.hausaufgaben()


@pytest.mark.parametrize("antwort", [ergebnis(500), httpx.Response(403)])
def test_andere_fehler_sind_kein_gesperrtes_modul(antwort):
    c, _ = client({"associatedStudent": KIND_1}, calls=[antwort])
    with pytest.raises(SchulmanagerFehler) as fehler:
        c.hausaufgaben()
    assert not isinstance(fehler.value, ModulGesperrt)


def test_bundle_version_wird_nach_400_hoechstens_einmal_pro_stunde_gesucht(monkeypatch):
    uhr = {"jetzt": 1000.0}
    monkeypatch.setattr("schulmanager.time.monotonic", lambda: uhr["jetzt"])
    c, pfade = client({"associatedStudent": KIND_1}, calls=[httpx.Response(400) for _ in range(20)])
    def versuch():
        with pytest.raises(SchulmanagerFehler, match="HTTP 400"):
            c.hausaufgaben()
        return pfade.count("/")
    assert [versuch(), versuch()] == [1, 1]
    uhr["jetzt"] += 3599
    assert versuch() == 1
    uhr["jetzt"] += 1
    assert versuch() == 2


def test_erste_suche_nach_dem_start_zaehlt_nicht_zur_begrenzung():
    c, pfade = client({"associatedStudent": KIND_1}, calls=[httpx.Response(400) for _ in range(5)])
    c.bundle_version = None
    for _ in range(3):
        with pytest.raises(SchulmanagerFehler, match="HTTP 400"):
            c.hausaufgaben()
    assert pfade.count("/") == 2  # erste Suche und eine erneute nach dem 400


@pytest.mark.parametrize("kopf, sekunden", [
    ({}, 300), ({"Retry-After": "42"}, 42), ({"Retry-After": "900"}, 900), ({"Retry-After": "bald"}, 300),
    ({"Retry-After": "Wed, 01 Jan 2020 00:00:00 GMT"}, 0)])
def test_429_nennt_die_wartezeit(kopf, sekunden):
    for optionen in ({"login": httpx.Response(429, headers=kopf)}, {"calls": [httpx.Response(429, headers=kopf)]}):
        c, _ = client({"associatedStudent": KIND_1}, **optionen)
        with pytest.raises(ZuVieleAnfragen) as fehler:
            c.hausaufgaben()
        assert fehler.value.warten == sekunden


def test_429_mit_datum_in_der_zukunft():
    spaeter = formatdate(time.time() + 600, usegmt=True)
    c, _ = client(login=httpx.Response(429, headers={"Retry-After": spaeter}))
    with pytest.raises(ZuVieleAnfragen) as fehler:
        c.hausaufgaben()
    assert 590 < fehler.value.warten <= 600
