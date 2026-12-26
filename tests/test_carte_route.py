"""Lot « La route prévue », l'écran (`rr-v2.0.1+18`) -- la carte d'opérations dans un vrai navigateur.

Hors ligne : les fichiers de `app/static` tels quels et des lectures factices, sur les doubles de `test_carte_lecture.py` ;
`/routes` répond à la forme du contrat du serveur. Sauté sans Playwright ou sans Chromium."""
from __future__ import annotations

import copy
import json
import mimetypes
from urllib.parse import unquote, urlsplit

import pytest

from app.debrief import carte
from app.main import _INDEX_HTML
from test_carte_lecture import HORS_LIGNE, ORIGINE, RELAIS, STATIQUE, _lonlat, _morceau, _xy, navigateur  # noqa: F401
from test_debrief_carte import ENTETE, _e, _vol

playwright = pytest.importorskip("playwright.sync_api")

LARGE = {"width": 1280, "height": 900}
TELEPHONE = {"width": 390, "height": 844}
# Un nom porteur d'une balise et d'un motif de remplacement.
PIEGE = "<b>$&</b>"
MIDI = 36000   # l'heure de mission de la route : 10:00:00


def _point(nom, pos, t=None, ecoule=None):
    lon, lat = _lonlat(pos)
    return {"nom": nom, "lat": lat, "lon": lon, "alt": 100, "ref": "AGL", "t": t, "ecoule": ecoule}


def _passage(t=None, km=0.4, ecart=None):
    return {"t": t, "km": km, "ecart": ecart}


# La boucle d'Alpha : départ et arrivée à quelques centaines de mètres ; le troisième point n'est pas passé.
BOUCLE = [_point("DÉPART", _xy(500, 0), MIDI + 13, 0), _point("COL", _xy(2500, 1200), MIDI + 120, 107),
          _point("BUT", _xy(9000, 2400), MIDI + 150, 137), _point("", _xy(3000, 2400), MIDI + 170, 157),
          _point("RETOUR", _xy(520, 80), MIDI + 190, 177)]
PASSAGES = [_passage(60, 0, 47), _passage(100, 0.02, -20), _passage(None, 2.345, None), _passage(200, 0.95, 70), _passage(220, 0, 3723)]
DROITE = [_point("A", _xy(500, 0), 86390, 0), _point("B", _xy(500, 2400), 86395, 5), _point("C", _xy(3000, 3600), None, None)]


def _route(cle, vol, points, *, route="", par="Hunter"):
    return {"cle": cle, "vol": vol, "route": route, "types": ["Mi-24P"], "par": par, "points": points}


def _info(cle, passages, *, mode="heure", depuis=None, droit=False, origine="trace"):
    return {"cle": cle, "origine": origine, "peut_choisir": droit, "mode": mode, "depuis": depuis, "passages": passages}


def _routes(droit=False, **vols):
    """La réponse du serveur : la boucle « BISON » (Alpha, F1) et la droite « SHARK » (Bravo, F2)."""
    infos = {"F1": _info("d1/v:a", copy.deepcopy(PASSAGES), droit=droit),
             "F2": _info("d2/v:b", [_passage(50, 0, 10), _passage(70, 0.3, 25), _passage(90, 0.2, None)], droit=droit),
             "F3": _info(None, [], droit=droit, origine=None, mode=None)}
    infos.update(vols)
    return {"id": "S1", "jour": "2026-11-27", "peut_choisir": droit, "vols": infos,
            "routes": [_route("d1/v:a", "BISON", copy.deepcopy(BOUCLE)), _route("d2/v:b", "SHARK", copy.deepcopy(DROITE), par="Rover")]}


def _monde():
    """Alpha vole deux fois (F1 dès 40 s, F3 dès 600 s, sans route), Bravo une fois (F2)."""
    depart = _e(1.0, "takeoff", "100", itype="Mi-24P", place="Frankfurt")
    vols = [_vol(1, "100", nom="Alpha", t=40.0), _vol(2, "200", nom="Bravo", t=40.0), _vol(3, "300", nom="Alpha", t=600.0)]
    reponse = carte.construire_carte({**ENTETE, "duration_s": 800}, vols, [depart], [], {})
    traces = {"F1": ("100", [40, 60, 100, 200, 220], [_xy(500, 0), _xy(500, 100), _xy(2500, 1200), _xy(3000, 2400), _xy(520, 80)]),
              "F2": ("200", [40, 70, 90], [_xy(500, 100), _xy(500, 2300), _xy(2900, 3600)]),
              "F3": ("300", [600, 700], [_xy(520, 80), _xy(3000, 3600)])}
    pistes = {"id": "S1", "theatre": "germanycw", "objets": [
        {"id": oid, "categorie": "helico", "type": "Mi-24P", "coalition": "2", "vol": vol, "morceaux": [_morceau(t, p)]}
        for vol, (oid, t, p) in traces.items()]}
    return reponse, pistes


class Serveur:
    """Les lectures factices. `routes` : le corps de `GET /routes` (un nombre : ce statut) ; `retenir` : la réponse attend `rendre`."""

    def __init__(self):
        self.reponse, self.pistes = _monde()
        self.routes = _routes()
        self.ecriture = None          # (statut, corps) des `PUT` et `DELETE`
        self.retenir = False
        self.retenues = []            # (route, statut, corps)
        self.demandes = []            # (méthode, chemin, corps)

    def rendre(self):
        route, statut, corps = self.retenues.pop(0)
        route.fulfill(status=statut, content_type="application/json", body=json.dumps(corps))

    def repondre(self, route):
        url = urlsplit(route.request.url)
        chemin, methode = url.path, route.request.method
        if chemin == "/":
            return route.fulfill(status=200, content_type="text/html; charset=utf-8", body=_INDEX_HTML)
        if chemin.endswith("/maplibre-gl.mjs") and url.query != "reel":
            return route.fulfill(status=200, content_type="text/javascript", body=RELAIS)
        if chemin.startswith("/static/"):
            fichier = STATIQUE / unquote(chemin[len("/static/"):])
            if not fichier.is_file():
                return route.fulfill(status=404, body="")
            genre = "text/javascript" if fichier.suffix in (".js", ".mjs") else mimetypes.guess_type(fichier.name)[0]
            return route.fulfill(status=200, body=fichier.read_bytes(), content_type=genre or "application/octet-stream")
        moi = {"id": "111", "name": "Kestrel", "avatar_hash": None, "lang": "fr", "squadron": None,
               "capabilities": ["debrief.access"], "is_admin": False, "name_prefixes": [], "command_rank": None, "invite": None,
               "wing": {"designation": "Ready Room", "full_name": None, "period": None, "sigle": None, "tag": "Ready Room",
                        "emblem_sha": None},
               "fuseau": "Europe/Paris", "tuiles_partagees": "", "escadrilles_amies": []}
        semaine = {"start": "2026-10-05", "end": "2026-10-11", "occurrences": []}
        fixes = {"/api/me": moi, "/api/version": {"version": "essai"}, "/api/seen": {"previous": None},
                 "/api/referentiels/libelles": {"types": {}, "armes": {}}, "/api/events": [],
                 "/api/hebdo": {"current_week": semaine, "next_week": semaine, "members": []},
                 "/api/debrief/sessions/S1/carte": self.reponse, "/api/debrief/sessions/S1/pistes": self.pistes,
                 "/api/debrief/sessions/S2/carte": {**self.reponse, "id": "S2"}, "/api/debrief/sessions/S2/pistes": {**self.pistes, "id": "S2"},
                 "/api/debrief/sessions/S2/routes": {"id": "S2", "jour": None, "peut_choisir": False, "routes": [], "vols": {}}}
        if chemin.startswith("/api/debrief/sessions/S1/") and chemin.endswith(("/routes", "/route")):
            self.demandes.append((methode, chemin, route.request.post_data))
            if methode == "GET":
                statut, corps = (self.routes, {"detail": "Panne."}) if isinstance(self.routes, int) else (200, self.routes)
            else:
                statut, corps = self.ecriture
            if self.retenir:
                return self.retenues.append((route, statut, copy.deepcopy(corps)))
            return route.fulfill(status=statut, content_type="application/json", body=json.dumps(corps))
        if chemin in fixes:
            return route.fulfill(status=200, content_type="application/json", body=json.dumps(fixes[chemin]))
        return route.fulfill(status=404, content_type="application/json", body='{"detail": "Introuvable."}')


@pytest.fixture
def ouvrir(navigateur):  # noqa: F811
    contextes, erreurs = [], []

    def _ouvrir(serveur, taille=LARGE):
        contexte = navigateur.new_context(viewport=taille, locale="fr-FR", has_touch=taille == TELEPHONE)
        contextes.append(contexte)
        page = contexte.new_page()
        page.set_default_timeout(15000)
        page.on("pageerror", lambda e: erreurs.append(str(e)))
        page.route("**/*", serveur.repondre)
        page.goto(ORIGINE + "/#debrief/carte/S1")
        _attendre_carte(page)
        return page

    yield _ouvrir
    for c in contextes:
        c.close()
    assert erreurs == []


def _attendre_carte(page):
    page.wait_for_function("() => window.__carte && window.__carte.getLayer('ops-route') && window.__carte.loaded()")


def _pilote(page, nom):
    page.evaluate("""nom => { const s = document.querySelector('#carte-pilote');
        s.value = nom && [...s.options].find(o => o.textContent === nom).value;
        s.dispatchEvent(new Event('change', {bubbles: true})); }""", nom)


def _curseur(page, t):
    page.evaluate("""t => new Promise(fin => {
        const c = document.querySelector('#carte-t');
        c.step = 1; c.value = t; c.dispatchEvent(new Event('input', {bubbles: true}));
        requestAnimationFrame(() => requestAnimationFrame(fin));
    })""", t)


def _alpha(page, t=300):
    """Alpha affiché, le curseur pendant son premier vol (au bout de la séance, c'est son second vol, sans route)."""
    _curseur(page, t)
    _pilote(page, "Alpha")


def _tracee(page):
    return page.evaluate("async () => (await window.__carte.getSource('ops_route').getData()).features.map(f => f.geometry.coordinates.length)")


def _reperes(page):
    """`(rang, classes, texte de l'étiquette)` de chaque repère posé."""
    return page.evaluate("""() => [...document.querySelectorAll('.carte-rp')].map(e => [e.querySelector('.carte-rp-n').textContent,
        ['manque', 'mini'].filter(c => e.classList.contains(c)).join(' '),
        [...(e.querySelector('.carte-rp-lab') || {children: []}).children].map(x => x.textContent).join(' | ')])""")


def _complet(page):
    page.locator('#carte-mount input[data-k="couche:etiquettes"]').check()


def test_sans_route_l_ecran_de_la_base(ouvrir) -> None:
    serveur = Serveur()
    serveur.routes = {"id": "S1", "jour": None, "peut_choisir": False, "routes": [], "vols": {}}
    page = ouvrir(serveur)
    _pilote(page, "Alpha")
    assert page.locator(".carte-onglets, .carte-rp, .carte-route").count() == 0
    bouton = page.locator(".carte-bande > [data-carte-profil]")
    assert bouton.count() == 1 and bouton.get_attribute("data-carte-profil") == ""
    assert bouton.evaluate("b => b.innerHTML") == "Profil d'altitude"
    assert _tracee(page) == []


def test_un_echec_ou_une_reponse_hors_forme_ne_montrent_rien_et_gardent_l_affiche(ouvrir) -> None:
    serveur = Serveur()
    serveur.routes = 500
    page = ouvrir(serveur)

    def relire(corps):
        serveur.routes = corps
        page.locator('[data-module-nav="debrief"] button[data-nav="missions"]').click()
        with page.expect_response(lambda r: r.url.endswith("/S1/routes")):
            page.evaluate("location.hash = '#debrief/carte/S1'")
        _attendre_carte(page)
        page.wait_for_timeout(150)

    for corps in (404, {"routes": "non", "vols": {}}, {"routes": [{"cle": "d/v:x", "points": [{"lat": "1"}]}], "vols": {}}):
        relire(corps)
        _alpha(page)
        assert _tracee(page) == []
    relire(_routes())
    _alpha(page)
    assert _tracee(page) == [5]
    for corps in (500, {"vols": {}}):
        relire(corps)
        assert _tracee(page) == [5]
    assert page.locator("#toast.show").count() == 0


def test_la_carte_n_attend_pas_les_routes(ouvrir) -> None:
    serveur = Serveur()
    serveur.retenir = True
    page = ouvrir(serveur)   # la carte est là, `/routes` sans réponse
    _alpha(page)
    assert page.locator(".carte-onglets").count() == 0
    page.wait_for_function("() => !window.__carte.isMoving()")
    avant = page.evaluate("() => { window.__avant = window.__carte; return window.__carte.project([8.5, 50.0]); }")
    page.locator("#carte-ia-lb").click()
    serveur.rendre()
    page.locator(".carte-rp").first.wait_for(state="attached")
    assert page.locator(".rr-liste").count() == 1                 # la liste ouverte le reste
    assert page.evaluate("() => window.__avant === window.__carte")
    apres = page.evaluate("() => window.__carte.project([8.5, 50.0])")
    assert apres["x"] == pytest.approx(avant["x"], abs=1) and apres["y"] == pytest.approx(avant["y"], abs=1)
    assert _tracee(page) == [5]


def test_la_route_du_pilote_sous_les_trajectoires_et_ses_reperes(ouvrir) -> None:
    page = ouvrir(Serveur())
    assert _tracee(page) == [] and _reperes(page) == []          # sans pilote affiché : aucune route
    _alpha(page)
    _complet(page)
    ordre = page.evaluate("() => window.__carte.getStyle().layers.map(l => l.id)")
    assert ordre.index("ops-grille") < ordre.index("ops-route-halo") < ordre.index("ops-route") < ordre.index("ops-armes")
    assert page.evaluate("() => ['ops-route-halo', 'ops-route'].map(l => window.__carte.getPaintProperty(l, 'line-width'))") == [7, 3]
    assert page.evaluate("() => ['ops-route-halo', 'ops-route'].map(l => window.__carte.getPaintProperty(l, 'line-color'))") == [
        "rgb(244, 236, 216)", "rgb(40, 34, 26)"]
    assert _tracee(page) == [5]
    _curseur(page, 800)
    assert _tracee(page) == []                                  # le second vol d'Alpha n'a pas de route
    _pilote(page, "Bravo")
    assert _tracee(page) == [3]
    _alpha(page, 100)
    # Le départ et l'arrivée à moins de 2 km : un seul repère ; le point non passé est en tirets ; le point sans nom ni le sien.
    assert _reperes(page) == [["0", "", "DÉPART | 10:00:13 | 10:01:00 +0:47"], ["1", "", "COL | 10:02:00 | 10:01:40 −0:20"],
                              ["2", "manque", "BUT | 10:02:30 | non passé"], ["3", "", "10:02:50"]]
    assert page.locator(".carte-rp").first.evaluate("e => getComputedStyle(e).pointerEvents") == "none"
    assert page.locator(".carte-rp-n").first.evaluate("e => e.getBoundingClientRect().width") == 20
    # Le filtre qui cache le vol cache sa route, pas le tableau.
    page.locator('#carte-mount input[data-k="vol:F1"]').uncheck()
    assert _tracee(page) == [] and _reperes(page) == []


def test_les_etiquettes_courtes_et_le_cadrage(ouvrir) -> None:
    serveur = Serveur()
    serveur.routes["routes"][0]["points"][2] = _point("TRÈS LOIN DU RESTE DE LA ROUTE", _xy(150000, 0), MIDI + 150, 137)
    page = ouvrir(serveur)
    _alpha(page)
    loin = _lonlat(_xy(150000, 0))

    def dedans():
        page.wait_for_function("() => !window.__carte.isMoving()")
        return page.evaluate("p => window.__carte.getBounds().contains(p)", loin)

    assert dedans()                                             # le cadrage du pilote affiché prend la route
    assert page.evaluate("() => window.__carte.getZoom()") < 10
    assert ["2", "manque mini", "TRÈS LOIN DU RE… | non passé"] in _reperes(page)
    assert ["0", "mini", "DÉPART | +0:47"] in _reperes(page)
