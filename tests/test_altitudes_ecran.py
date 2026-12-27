"""Lot « Les altitudes dans les deux unités » (`rr-v2.0.1+21`) -- la Synthèse de la fiche du vol, le profil d'altitude de la
carte d'opérations et la fiche d'une épave, en mètres et en pieds, dans un vrai navigateur.

Hors ligne : les fichiers de `app/static` tels quels et des lectures factices, sur les doubles de `test_carte_route.py` et de
`test_atterrissages_ecran.py`. Sauté sans Playwright ou sans Chromium."""
from __future__ import annotations

import json
from urllib.parse import urlsplit

import pytest

from app.debrief import carte
from test_atterrissages_ecran import _vol as _fiche
from test_carte_lecture import ORIGINE, _cliquer, _xy, navigateur  # noqa: F401 -- `navigateur` est une fixture pytest
from test_carte_route import Serveur, _attendre_carte, _curseur, _pilote
from test_debrief_carte import ENTETE, _e, _g

playwright = pytest.importorskip("playwright.sync_api")
expect = playwright.expect

LARGE = {"width": 1280, "height": 900}
ETROIT = {"width": 360, "height": 780}
MILLE = "\u202f"   # le séparateur des milliers en français
NBSP = "\u00a0"


class _Serveur(Serveur):
    """Les lectures de la carte, et la fiche du vol `V1` dont `stats` porte les altitudes."""

    stats: dict = {}
    langue = "fr"

    def repondre(self, route):
        chemin = urlsplit(route.request.url).path
        if chemin == "/api/me" and self.langue == "en":
            moi = {"id": "111", "name": "Kestrel", "avatar_hash": None, "lang": "en", "squadron": None,
                   "capabilities": ["debrief.access"], "is_admin": False, "name_prefixes": [], "command_rank": None, "invite": None,
                   "wing": {"designation": "Ready Room", "full_name": None, "period": None, "sigle": None, "tag": "Ready Room",
                            "emblem_sha": None}, "fuseau": "Europe/Paris", "tuiles_partagees": "", "escadrilles_amies": []}
            return route.fulfill(status=200, content_type="application/json", body=json.dumps(moi))
        if chemin == "/api/debrief/sessions/S1/flights/V1":
            corps = {**_fiche("V1", 0), "stats": self.stats}
            return route.fulfill(status=200, content_type="application/json", body=json.dumps(corps))
        return super().repondre(route)

    def a_l_altitude(self, metres):
        for o in self.pistes["objets"]:
            for m in o["morceaux"]:
                m["alt"] = [metres] * len(m["t"])


@pytest.fixture
def ouvrir(navigateur):  # noqa: F811
    contextes, erreurs = [], []

    def _ouvrir(serveur, vue, taille=LARGE):
        contexte = navigateur.new_context(viewport=taille, locale="fr-FR", has_touch=taille == ETROIT)
        contextes.append(contexte)
        page = contexte.new_page()
        page.set_default_timeout(15000)
        page.on("pageerror", lambda e: erreurs.append(str(e)))
        page.route("**/*", serveur.repondre)
        page.goto(f"{ORIGINE}/#debrief/{vue}")
        return page

    yield _ouvrir
    for c in contextes:
        c.close()
    assert erreurs == []


def _altitudes(page):
    """Les cases d'altitude de la Synthèse (« Alt. max », et « Haut. sol max » quand elle existe) : pour chacune,
    `(classes, texte)` de chaque ligne au-dessus du libellé."""
    cases = page.locator('#flight-mount [data-decor="summary"] .stat')
    expect(cases.nth(3)).to_be_visible()
    return cases.evaluate_all("""l => l.filter(c => /^(Alt|Haut)/.test(c.querySelector('.l').textContent)).map(c => {
        const x = [...c.children]; return x.slice(0, x.findIndex(e => e.classList.contains('l'))).map(e => [e.className, e.textContent]); })""")


def test_la_synthese_avec_et_sans_hauteur_sol(ouvrir) -> None:
    asl = [["v", f"1{MILLE}590{NBSP}m"], ["v2", f"5{MILLE}217{NBSP}ft{NBSP}ASL"]]
    for stats, attendu in (
        ({"alt_max": 1590, "agl_max": 727}, [asl, [["v", f"727{NBSP}m"], ["v2", f"2{MILLE}385{NBSP}ft{NBSP}AGL"]]]),
        ({"alt_max": 1590}, [asl]),
        ({}, [[["v", "—"]]]),
    ):
        serveur = _Serveur()
        serveur.stats = stats
        assert _altitudes(ouvrir(serveur, "vol/S1/V1")) == attendu, stats


def _profil(ouvrir, metres, taille=LARGE, langue="fr"):
    serveur = _Serveur()
    serveur.langue = langue
    serveur.a_l_altitude(metres)
    page = ouvrir(serveur, "carte/S1", taille)
    _attendre_carte(page)
    _curseur(page, 100)
    _pilote(page, "Alpha")
    page.locator('#carte-mount [data-carte-profil="alt"]').click()
    expect(page.locator(".carte-profil-bulle")).to_be_visible()
    return page


def test_le_profil_son_maximum_et_ses_deux_echelles(ouvrir) -> None:
    page = _profil(ouvrir, 10902)
    deux = f"10{MILLE}902{NBSP}m{NBSP}· 35{MILLE}768{NBSP}ft"
    assert page.locator(".carte-profil-max").text_content() == f"max {deux}"
    assert page.locator(".carte-profil-bulle").text_content() == deux
    metres = page.locator(".carte-profil-alt span").all_text_contents()
    pieds = page.locator(".carte-profil-pieds span").all_text_contents()
    assert [" ".join(m.split()) for m in metres] == ["2 000", "4 000", "6 000", "8 000", "10 000", "12 000"]
    assert [" ".join(p.split()) for p in pieds] == ["6 562", "13 123", "19 685", "26 247", "32 808", "39 370"]
    assert page.locator(".carte-profil-unite").all_text_contents() == ["m", "ft"]
    # Chaque graduation en pieds en face de la sienne en mètres, à droite de la trace.
    mesures = page.evaluate("""() => { const boite = e => e.getBoundingClientRect();
        const trace = boite(document.querySelector('.carte-profil-trace'));
        const g = [...document.querySelectorAll('.carte-profil-alt span')], d = [...document.querySelectorAll('.carte-profil-pieds span')];
        return g.map((e, i) => [Math.abs(boite(e).top - boite(d[i]).top), boite(e).right - trace.left, trace.right - boite(d[i]).left]); }""")
    assert all(ecart < 1 and gauche <= 0 and droite <= 0 for ecart, gauche, droite in mesures)


def test_la_bulle_change_de_cote_et_reste_dans_la_trace(ouvrir) -> None:
    # La bulle la plus large (« 15,240 m · 50,000 ft », plus large en anglais qu'en français), à 360 px ; la séance dure 800 s.
    for langue in ("fr", "en"):
        page = _profil(ouvrir, 15240, ETROIT, langue)
        for t, place in ((40, "droite"), (266, "droite"), (267, "centre"), (400, "centre"), (533, "centre"), (534, "gauche"),
                         (800, "gauche")):
            _curseur(page, t)
            bulle = page.locator(".carte-profil-bulle").bounding_box()
            trace = page.locator(".carte-profil-trace").bounding_box()
            curseur = trace["x"] + trace["width"] * t / 800
            assert bulle["x"] >= trace["x"] and bulle["x"] + bulle["width"] <= trace["x"] + trace["width"], (langue, t, bulle, trace)
            assert bulle["height"] < 24, (langue, t)       # une seule ligne
            if place == "droite":
                assert bulle["x"] > curseur, (langue, t)
            elif place == "gauche":
                assert bulle["x"] + bulle["width"] < curseur, (langue, t)
            else:
                assert bulle["x"] + bulle["width"] / 2 == pytest.approx(curseur, abs=1), (langue, t)


def test_la_fiche_d_une_epave(ouvrir) -> None:
    serveur = _Serveur()
    # Le décollage nomme un aérodrome : la carte y reconnaît son théâtre.
    depart = _e(1.0, "takeoff", "1", itype="Mi-24P", place="Frankfurt")
    serveur.reponse = carte.construire_carte({**ENTETE, "duration_s": 800}, [], [depart],
                                             [_g("T-72B", "1", _xy(6000, 6000), alt=120)], {})
    serveur.pistes = {"id": "S1", "theatre": "germanycw", "objets": []}
    page = ouvrir(serveur, "carte/S1")
    page.wait_for_function("() => window.__carte && window.__carte.getLayer('epaves') && window.__carte.loaded()")
    epave = serveur.reponse["epaves"][0]
    fiche = _cliquer(page, {"geometry": {"coordinates": [epave["lon"], epave["lat"]]}, "properties": {"ia": False}})
    assert f" · 120{NBSP}m{NBSP}· 394{NBSP}ft" in fiche.boite.text_content()
