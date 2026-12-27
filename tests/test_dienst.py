import json
from datetime import date, datetime, timedelta

import httpx
import pytest
from daten import AB_WOCHEN, ZEITEN, eintrag, stunde
from fastapi.testclient import TestClient

import dienst as d
from push import Ntfy, nachricht
from schulmanager import AnmeldungGestoppt, SchulmanagerFehler

EVA = [eintrag("changedLesson", stunde(), stunde(), "EVA", nummer=n) for n in (1, 2)]
REGULAER = [eintrag("regularLesson", stunde(), nummer=n) for n in (1, 2)]


class FakeClient:
    def __init__(self, roh):
        self.roh, self.abrufe = roh, 0

    def stundenplan(self, *wochen):
        self.abrufe += 1
        if isinstance(self.roh, Exception):
            raise self.roh
        return self.roh, ZEITEN, AB_WOCHEN

    def hausaufgaben(self):
        return [{"date": "2026-02-12", "subject": "Kunst", "homework": "Malen"}]

    def kalender(self, start, ende):
        leer = {"nonRecurringEvents": [], "recurringEvents": []}
        return leer, leer


class FakeNtfy:
    def __init__(self):
        self.texte, self.ok = [], True

    def senden(self, text):
        self.texte.append(text)
        return self.ok


@pytest.fixture(autouse=True)
def freitag(monkeypatch):
    uhr = {"jetzt": datetime(2026, 2, 13, 7, 0, tzinfo=d.BERLIN)}
    monkeypatch.setattr(d, "jetzt", lambda: uhr["jetzt"])
    return uhr


@pytest.fixture
def dienst(tmp_path):
    return d.Dienst(FakeClient(EVA), tmp_path / "stand.json", FakeNtfy())


@pytest.fixture
def web(dienst):
    d.app.state.dienst, d.app.state.api_key = dienst, "test-key"
    # ohne "with", damit der Lebenszyklus nicht startet
    return TestClient(d.app, headers={"Authorization": "Bearer test-key"})


def test_push_fasst_doppelstunden_zusammen_und_kommt_nur_einmal(dienst):
    dienst.abrufen()
    dienst.abrufen()
    assert dienst.ntfy.texte == ["Fr 1./2. Std. Mathematik: EVA"]


def test_gemeldetes_uebersteht_einen_neustart(dienst):
    dienst.abrufen()
    neu = d.Dienst(FakeClient(EVA), dienst.datei, FakeNtfy())
    neu.abrufen()
    assert neu.ntfy.texte == []


def test_fehlgeschlagener_push_wird_wiederholt(dienst):
    dienst.ntfy.ok = False
    dienst.abrufen()
    dienst.ntfy.ok = True
    dienst.abrufen()
    dienst.abrufen()
    assert len(dienst.ntfy.texte) == 2


def test_zurueckgenommene_aenderung_wird_gemeldet(dienst):
    dienst.abrufen()
    dienst.client.roh = REGULAER
    dienst.abrufen()
    assert dienst.ntfy.texte[1:] == ["Fr 1./2. Std. Mathematik: findet wieder regulär statt"]


def test_regulaere_und_vergangene_stunden_loesen_keinen_push_aus(dienst):
    dienst.client.roh = REGULAER + [eintrag("cancelledLesson", alt=stunde(), datum="2026-02-12")]
    dienst.abrufen()
    assert dienst.ntfy.texte == []


def test_frei_steht_nur_bei_echtem_ausfall_in_der_nachricht(dienst):
    dienst.client.roh = [eintrag("cancelledLesson", alt=stunde())]
    dienst.abrufen()
    assert dienst.ntfy.texte[-1] == "Fr 3. Std. Mathematik: Entfall, frei"
    dienst.client.roh = [eintrag("cancelledLesson", alt=stunde()), eintrag("specialLesson", stunde())]
    dienst.abrufen()
    assert "frei" not in dienst.ntfy.texte[-1]


def test_naechste_woche_steht_mit_datum():
    s = {"datum": "2026-02-16", "stunde": 1, "fach": "Kunst", "kurs": None, "raum": None, "lehrer": [],
         "markierungen": ["EVA"], "frei": False, "kommentar": "EVA"}
    assert nachricht([s], [], date(2026, 2, 13)) == "Mo 16.02. 1. Std. Kunst: EVA"


def test_login_fehler_haelt_an_und_meldet_einmal(dienst):
    dienst.client.roh = AnmeldungGestoppt("401")
    dienst._schleife()  # kehrt sofort zurück, statt es wieder zu versuchen
    assert dienst.client.abrufe == 1
    assert len(dienst.ntfy.texte) == 1


def test_login_fehler_bei_den_hausaufgaben_meldet_auch_nur_einmal(dienst):
    dienst.client.roh = REGULAER
    def abgelehnt(*_):
        raise AnmeldungGestoppt("401")
    dienst.client.hausaufgaben = dienst.client.kalender = abgelehnt
    dienst.abrufen()
    assert dienst.angehalten and len(dienst.ntfy.texte) == 1


def test_warten_nach_fehlern_waechst_bis_hoechstens_eine_stunde(dienst, monkeypatch):
    zeiten = []
    monkeypatch.setattr(dienst._ende, "wait", lambda s: zeiten.append(s) or len(zeiten) == 12)
    monkeypatch.setattr(d.random, "uniform", lambda a, b: b)
    dienst.client.roh = SchulmanagerFehler("HTTP 503")
    dienst._schleife()
    assert zeiten == sorted(zeiten) and zeiten[0] < zeiten[3] and zeiten[-1] == 3600


@pytest.mark.parametrize("fehler", [SchulmanagerFehler("Status 500"), KeyError("geheim")])
def test_fehler_laesst_alten_stand_stehen(dienst, web, fehler, caplog):
    dienst.abrufen()
    vorher = web.get("/stundenplan").json()
    dienst.client.roh = fehler
    assert dienst.abrufen() is False
    nachher = web.get("/stundenplan").json()
    assert (vorher.pop("veraltet"), nachher.pop("veraltet")) == (False, True)
    assert vorher == nachher
    assert "geheim" not in caplog.text


def test_ohne_daten_kommt_ein_fehler_statt_einer_leeren_liste(web):
    for pfad in ("/stundenplan", "/aenderungen", "/hausaufgaben", "/kalender"):
        assert web.get(pfad).status_code == 503


def test_abgelaufener_stand_sieht_nicht_wie_keine_stunden_aus(dienst, web, freitag):
    dienst.abrufen()
    freitag["jetzt"] += timedelta(days=30)
    assert web.get("/stundenplan").status_code == 422
    assert web.get("/aenderungen").status_code == 503


def test_api_key_ist_pflicht(dienst, web):
    dienst.abrufen()
    for pfad in ("/stundenplan", "/aenderungen", "/hausaufgaben", "/kalender"):
        assert web.get(pfad).status_code == 200
        assert web.get(pfad, headers={"Authorization": "Bearer falsch"}).status_code == 401
    assert web.get("/health", headers={"Authorization": ""}).json() == {
        "status": "ok", "aktualisiertAm": "2026-02-13T07:00:00+01:00", "veraltet": False}


def test_zeitraum_und_aenderungen(dienst, web):
    dienst.client.roh = EVA + [eintrag("regularLesson", stunde(), datum="2026-02-16")]
    dienst.abrufen()
    assert len(web.get("/stundenplan").json()["stunden"]) == 3
    assert len(web.get("/stundenplan?von=2026-02-16&bis=2026-02-16").json()["stunden"]) == 1
    assert len(web.get("/aenderungen").json()["stunden"]) == 2
    assert web.get("/stundenplan?von=2026-01-01").status_code == 422


@pytest.mark.parametrize("zeit, minuten", [
    ("2026-02-13T07:00", 15), ("2026-02-13T17:59", 15), ("2026-02-13T18:00", 120),
    ("2026-02-13T05:30", 30), ("2026-02-14T10:00", 120)])
def test_abstand_zwischen_abrufen(zeit, minuten):
    assert d.pause(datetime.fromisoformat(zeit)) == timedelta(minutes=minuten)


def test_ntfy_anfrage():
    anfragen = []
    def server(anfrage):
        anfragen.append(anfrage)
        return httpx.Response(200 if len(anfragen) == 1 else 403)
    ntfy = Ntfy("https://ntfy.example.org", "topic", "tk", httpx.MockTransport(server))
    assert ntfy.senden("Änderung") is True
    assert json.loads(anfragen[0].content)["message"] == "Änderung"
    assert anfragen[0].headers["Authorization"] == "Bearer tk"
    assert ntfy.senden("x") is False
