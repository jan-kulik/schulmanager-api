import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta

import httpx
import pytest
from daten import AB_WOCHEN, ZEITEN, eintrag, ohne_stunde, stunde
from fastapi.testclient import TestClient

import dienst as d
from schulmanager import (AnmeldungGestoppt, ModulGesperrt, SchulmanagerClient, SchulmanagerFehler,
                          ZuVieleAnfragen)

PFADE = ("/stundenplan", "/aenderungen", "/hausaufgaben", "/kalender")
STOERUNG = SchulmanagerFehler("HTTP 503")


class FakeClient:
    """Liefert je Tag der angefragten Wochen eine Stunde. `fehler` lässt jeden Abruf scheitern."""

    def __init__(self):
        self.abrufe, self.fehler, self.dauer = [], None, 0

    def _abruf(self, *was):
        self.abrufe.append(was)
        time.sleep(self.dauer)
        if self.fehler:
            raise self.fehler

    def stundenplan(self, *wochen):
        self._abruf("stundenplan", *wochen)
        tage = [str(montag + timedelta(days=t)) for montag, _ in wochen for t in range(7)]
        return [eintrag("changedLesson" if t == "2026-02-13" else "regularLesson", stunde(), stunde(), datum=t,
                        kommentar="EVA" if t == "2026-02-13" else None) for t in tage], ZEITEN, AB_WOCHEN

    def hausaufgaben(self):
        self._abruf("hausaufgaben")
        return [{"date": "2026-02-12", "subject": "Kunst", "homework": "Malen"}]

    def kalender(self, von, bis):
        self._abruf("kalender", von, bis)
        leer = {"nonRecurringEvents": [], "recurringEvents": []}
        return leer, leer


@pytest.fixture(autouse=True)
def uhr(monkeypatch):
    """Freitag, 13.02.2026, 7 Uhr. `vor(n)` stellt n Sekunden weiter."""
    class Uhr:
        jetzt, sekunden = datetime(2026, 2, 13, 7, 0, tzinfo=d.BERLIN), 5000.0

        def vor(self, n):
            self.jetzt += timedelta(seconds=n)
            self.sekunden += n
    u = Uhr()
    monkeypatch.setattr(d, "jetzt", lambda: u.jetzt)
    monkeypatch.setattr(d, "sekunden", lambda: u.sekunden)
    return u


@pytest.fixture
def client():
    return FakeClient()


@pytest.fixture
def web(client):
    return web_fuer(d.Dienst(client))


def web_fuer(dienst):
    d.app.state.dienst, d.app.state.api_key = dienst, "test-key"
    return TestClient(d.app, headers={"Authorization": "Bearer test-key"})


def test_start_und_health_loesen_keinen_abruf_aus(client, monkeypatch):
    monkeypatch.setenv("API_KEY", "test-key")
    monkeypatch.setattr(d, "client_aus_umgebung", lambda env: client)
    with TestClient(d.app) as web:
        assert web.get("/health").json() == {"status": "bereit", "aktualisiertAm": None, "veraltet": False}
    assert client.abrufe == []


def test_ohne_api_key_startet_der_dienst_nicht(monkeypatch):
    monkeypatch.delenv("API_KEY", raising=False)
    with pytest.raises(RuntimeError, match="API_KEY"), TestClient(d.app):
        pass


@pytest.mark.parametrize("pfad", PFADE)
def test_api_key_ist_pflicht_und_ohne_ihn_wird_nichts_abgerufen(web, client, pfad):
    assert web.get(pfad, headers={"Authorization": "Bearer falsch"}).status_code == 401
    assert web.get(pfad, headers={"Authorization": ""}).status_code == 401
    assert client.abrufe == []
    assert web.get(pfad).status_code == 200


@pytest.mark.parametrize("pfad", PFADE)
def test_gleiche_anfrage_ist_60_sekunden_gebremst(web, client, uhr, pfad):
    erste = web.get(pfad).json()
    assert (erste["aktualisiertAm"], erste["veraltet"]) == ("2026-02-13T07:00:00+01:00", False)
    uhr.vor(59)
    assert web.get(pfad).json() == erste
    assert len(client.abrufe) == 1
    uhr.vor(2)
    assert web.get(pfad).json()["aktualisiertAm"] == "2026-02-13T07:01:01+01:00"
    assert len(client.abrufe) == 2


@pytest.mark.parametrize("fehler, status", [(None, 200), (STOERUNG, 502)])
def test_zehn_gleichzeitige_anfragen_ergeben_einen_abruf(web, client, fehler, status):
    client.dauer, client.fehler = 0.2, fehler
    start = threading.Barrier(10)
    def anfrage(_):
        start.wait()
        return web.get("/stundenplan").status_code
    with ThreadPoolExecutor(10) as pool:
        assert list(pool.map(anfrage, range(10))) == [status] * 10
    assert len(client.abrufe) == 1


def test_verschiedene_anfragen_laufen_nacheinander(web, client):
    gleichzeitig, hoechstens = 0, 0
    def abruf(*was):
        nonlocal gleichzeitig, hoechstens
        gleichzeitig += 1
        hoechstens = max(hoechstens, gleichzeitig)
        time.sleep(0.05)
        gleichzeitig -= 1
    client._abruf = abruf
    with ThreadPoolExecutor(4) as pool:
        assert [a.status_code for a in pool.map(web.get, PFADE)] == [200] * 4
    assert hoechstens == 1


def test_aenderungen_nutzen_den_abruf_vom_stundenplan(web, client):
    assert len(web.get("/stundenplan").json()["stunden"]) == 10  # Fr bis So und nächste Woche
    stunden = web.get("/aenderungen").json()["stunden"]
    assert [(s["datum"], s["markierungen"]) for s in stunden] == [("2026-02-13", ["EVA"])]
    assert client.abrufe == [("stundenplan", (date(2026, 2, 9), date(2026, 2, 15)),
                              (date(2026, 2, 16), date(2026, 2, 22)))]


def test_zeitraum_ueber_wochengrenzen_wird_zugeschnitten(web, client):
    antwort = web.get("/stundenplan?von=2026-01-10&bis=2026-01-13").json()
    assert (antwort["von"], antwort["bis"]) == ("2026-01-10", "2026-01-13")
    assert [s["datum"] for s in antwort["stunden"]] == ["2026-01-10", "2026-01-11", "2026-01-12", "2026-01-13"]
    assert client.abrufe == [("stundenplan", (date(2026, 1, 5), date(2026, 1, 11)),
                              (date(2026, 1, 12), date(2026, 1, 18)))]
    # Andere Tage derselben Wochen brauchen keinen neuen Abruf
    assert len(web.get("/stundenplan?von=2026-01-05&bis=2026-01-18").json()["stunden"]) == 14
    assert len(client.abrufe) == 1


def test_nur_von_reicht_bis_zum_ende_der_folgewoche(web):
    assert web.get("/stundenplan?von=2026-01-07").json()["bis"] == "2026-01-18"


@pytest.mark.parametrize("anfrage, status", [
    ("/stundenplan?von=2026-01-07&bis=2026-02-10", 200),  # genau 35 Tage, 6 Kalenderwochen
    ("/stundenplan?von=2026-01-07&bis=2026-02-11", 422),
    ("/stundenplan?von=2026-01-07&bis=2026-01-06", 422),
    ("/stundenplan?von=morgen", 422),
    ("/stundenplan?von=9999-12-31", 422),
    ("/stundenplan?von=0001-01-01&bis=0001-01-02", 422),
    ("/kalender?von=2026-01-01&bis=2026-12-31", 200),
    ("/kalender?von=2026-01-01&bis=2027-01-01", 200),
    ("/kalender?von=2026-01-01&bis=2027-01-02", 422),
    ("/kalender?von=9999-12-31", 422),
])
def test_grenzen_der_zeitraeume(web, client, anfrage, status):
    assert web.get(anfrage).status_code == status
    assert len(client.abrufe) == (status == 200)


def test_kalender_standard_und_eigener_zeitraum(web, client):
    web.get("/kalender")
    web.get("/kalender?von=2026-03-01&bis=2026-03-31")
    assert client.abrufe == [("kalender", date(2026, 2, 13), date(2026, 5, 14)),
                             ("kalender", date(2026, 3, 1), date(2026, 3, 31))]


def test_speicher_behaelt_hoechstens_20_eintraege(web, client):
    tage = [date(2026, 3, 1) + timedelta(days=n) for n in range(21)]
    for tag in tage:
        web.get(f"/kalender?von={tag}")
    assert len(d.app.state.dienst._speicher) == 20
    web.get(f"/kalender?von={tage[-1]}")
    assert len(client.abrufe) == 21
    web.get(f"/kalender?von={tage[0]}")  # der älteste ist rausgeflogen
    assert len(client.abrufe) == 22


@pytest.mark.parametrize("pfad", PFADE)
@pytest.mark.parametrize("fehler", [STOERUNG, KeyError("geheim")])
def test_fehler_mit_aelterem_stand(web, client, uhr, caplog, pfad, fehler):
    alt = web.get(pfad).json()
    uhr.vor(61)
    client.fehler = fehler
    antwort = web.get(pfad)
    assert (antwort.status_code, antwort.json()) == (200, {**alt, "veraltet": True})
    assert web.get("/health").json() == {
        "status": "fehler", "aktualisiertAm": "2026-02-13T07:00:00+01:00", "veraltet": True}
    client.fehler = None
    uhr.vor(61)
    assert web.get(pfad).json()["veraltet"] is False
    assert web.get("/health").json()["status"] == "ok"
    assert "geheim" not in caplog.text


@pytest.mark.parametrize("pfad", PFADE)
@pytest.mark.parametrize("fehler, text", [(STOERUNG, "HTTP 503"), (KeyError("geheim"), "unerwartete Antwort")])
def test_fehler_ohne_stand_ist_502_und_auch_gebremst(web, client, uhr, pfad, fehler, text):
    client.fehler = fehler
    for _ in range(3):
        antwort = web.get(pfad)
        assert antwort.status_code == 502
        assert text in antwort.json()["detail"] and "geheim" not in antwort.text
    assert len(client.abrufe) == 1
    uhr.vor(61)
    web.get(pfad)
    assert len(client.abrufe) == 2


def test_abgelehnter_login_haelt_alles_an(web, client, uhr):
    web.get("/stundenplan")
    uhr.vor(61)
    client.fehler = AnmeldungGestoppt("Login abgelehnt (401).")
    for pfad in PFADE * 3:
        antwort = web.get(pfad)
        assert (antwort.status_code, antwort.json()["detail"]) == (503, "Login abgelehnt (401).")
        uhr.vor(3600)
    assert len(client.abrufe) == 2
    assert web.get("/health").json()["status"] == "angehalten"


def test_401_beim_login_fuehrt_trotz_vieler_anfragen_zu_einem_login(uhr):
    pfade = []
    def server(anfrage):
        pfade.append(anfrage.url.path)
        return httpx.Response(401)
    web = web_fuer(d.Dienst(SchulmanagerClient("a@example.org", "x", transport=httpx.MockTransport(server))))
    with ThreadPoolExecutor(8) as pool:
        assert {a.status_code for a in pool.map(web.get, PFADE * 5)} == {503}
    uhr.vor(7200)
    assert web.get("/stundenplan").status_code == 503
    assert pfade == ["/api/login"]


@pytest.mark.parametrize("env, text", [
    ({}, "SCHULMANAGER_EMAIL"),
    ({"SCHULMANAGER_EMAIL": "a", "SCHULMANAGER_PASSWORT": "x", "SCHUELER_ID": "abc"}, "SCHUELER_ID")])
def test_falsche_konfiguration_ist_503(env, text):
    web = web_fuer(d.dienst_aus_umgebung(env))
    antwort = web.get("/stundenplan")
    assert antwort.status_code == 503 and text in antwort.json()["detail"]
    assert web.get("/health").json()["status"] == "angehalten"


def test_vornamen_und_ids_stehen_nicht_im_log(web, client, caplog):
    client.fehler = AnmeldungGestoppt("Bitte SCHUELER_ID setzen: 1 (Kim)")
    assert "1 (Kim)" in web.get("/stundenplan").json()["detail"]
    assert "Kim" not in caplog.text


@pytest.mark.parametrize("mit_altem_stand", [False, True])
def test_gesperrtes_modul_ist_404(web, client, uhr, mit_altem_stand):
    if mit_altem_stand:
        web.get("/hausaufgaben")
        uhr.vor(61)
    client.fehler = ModulGesperrt("Status 403")
    antwort = web.get("/hausaufgaben")
    assert (antwort.status_code, antwort.json()["detail"]) == (
        404, "Dieses Modul ist für deinen Account nicht freigeschaltet")
    assert web.get("/health").json()["status"] == "ok"
    client.fehler = None
    assert web.get("/stundenplan").status_code == 200


@pytest.mark.parametrize("warten", [300, 900])
def test_nach_429_wird_gar_nichts_abgerufen(web, client, uhr, warten):
    web.get("/hausaufgaben")
    uhr.vor(61)
    client.fehler = ZuVieleAnfragen(warten)
    assert web.get("/stundenplan").status_code == 502
    client.fehler = None
    uhr.vor(warten - 1)
    assert web.get("/stundenplan").status_code == 502
    assert web.get("/kalender").status_code == 502
    alt = web.get("/hausaufgaben")
    assert (alt.status_code, alt.json()["veraltet"]) == (200, True)
    assert len(client.abrufe) == 2
    uhr.vor(1)
    assert [web.get(p).json()["veraltet"] for p in ("/stundenplan", "/hausaufgaben")] == [False, False]


def test_kurzes_retry_after_hebt_die_normale_bremse_nicht_auf(web, client, uhr):
    client.fehler = ZuVieleAnfragen(5)
    web.get("/stundenplan")
    uhr.vor(6)
    assert web.get("/stundenplan").status_code == 502
    assert len(client.abrufe) == 1


def test_eintrag_ohne_stunde_in_der_api(web, client):
    client.stundenplan = lambda *w: ([ohne_stunde("regularLesson", neu=stunde()), eintrag("regularLesson", stunde())],
                                     [], [])
    stunden = web.get("/stundenplan").json()["stunden"]
    assert [(s["stunde"], s["von"], s["woche"], s["markierungen"]) for s in stunden] == [
        (3, None, None, []), (None, None, None, ["UNBEKANNT"])]


def test_health_antwortet_auch_waehrend_eines_langsamen_abrufs(web, client, monkeypatch):
    monkeypatch.setenv("API_KEY", "test-key")
    client.dauer = 1
    with web, ThreadPoolExecutor(60) as pool:  # mehr Anfragen, als der Server Threads hat
        d.app.state.dienst = d.Dienst(client)
        for _ in range(60):
            pool.submit(web.get, "/stundenplan")
        time.sleep(0.3)
        start = time.perf_counter()
        assert web.get("/health").json()["status"] == "bereit"
        assert time.perf_counter() - start < 0.5
