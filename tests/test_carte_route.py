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
        self.routes_s2 = {"id": "S2", "jour": None, "peut_choisir": False, "routes": [], "vols": {}}
        self.ecriture = None          # (statut, corps) des `PUT` et `DELETE`
        self.retenir = False
        self.retenues = []            # (route, statut, corps)
        self.demandes = []            # (méthode, chemin, corps)

    def rendre(self, rang=0):
        route, statut, corps = self.retenues.pop(rang)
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
                 "/api/debrief/sessions/S2/carte": {**self.reponse, "id": "S2"}, "/api/debrief/sessions/S2/pistes": {**self.pistes, "id": "S2"}}
        if chemin.startswith("/api/debrief/sessions/S") and chemin.endswith(("/routes", "/route")):
            self.demandes.append((methode, chemin, route.request.post_data))
            if methode == "GET":
                lues = self.routes if "/S1/" in chemin else self.routes_s2
                statut, corps = (lues, {"detail": "Panne."}) if isinstance(lues, int) else (200, lues)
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
    ligne = page.locator('.carte-leg:has(input[data-k="couche:route"])')
    assert ligne.count() == 1 and ligne.is_hidden()
    assert page.locator("#carte-profil .carte-profil-titre").inner_text().upper() == "PROFIL D'ALTITUDE"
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
        assert page.locator(".carte-onglets").count() == 0
    relire(_routes())
    page.locator(".carte-onglets").wait_for()
    for corps in (500, {"vols": {}}):
        relire(corps)
        assert page.locator(".carte-onglets").count() == 1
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
    # La case paraît, l'onglet « Route » est choisi d'office dans le tiroir déjà ouvert.
    assert page.locator('.carte-leg:has(input[data-k="couche:route"])').is_visible()
    assert page.locator(".carte-route .carte-rt").is_visible()
    assert page.locator('[data-carte-profil="route"]').get_attribute("aria-expanded") == "true"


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
    assert page.locator(".carte-rt").count() == 1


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
    page.locator('#carte-mount input[data-k="couche:route"]').uncheck()
    assert dedans()                                             # masquer ne recadre rien
    page.locator('[data-carte-cmd="ensemble"]').click()
    page.wait_for_timeout(1500)
    assert not dedans()                                         # masquée, la route ne cadre plus
    page.locator('#carte-mount input[data-k="couche:route"]').check()
    page.wait_for_timeout(300)
    assert not dedans()                                         # l'afficher non plus
    page.locator('[data-carte-cmd="ensemble"]').click()
    assert dedans()


def _tableau(page):
    """Les rangs du tableau : `[titre, cases…]`."""
    return page.evaluate("""() => [...document.querySelectorAll('.carte-rt tr')].map(r => [...r.children].map(c => c.textContent.trim()))""")


def _tete(page):
    return " ".join(page.locator(".carte-rt-tete").inner_text().split())


def test_le_curseur_et_la_lecture(ouvrir) -> None:
    page = ouvrir(Serveur(), TELEPHONE)
    page.locator(".carte-onglets").wait_for()
    _alpha(page, 50)
    assert _tableau(page)[2:4] == [["Réel", "…", "…", "non passé", "…", "…"], ["Écart", "–", "–", "–", "–", "–"]]
    assert _tableau(page)[4] == ["Au plus près", "décollage", "< 100 m", "2,3 km", "1,0 km", "posé"]
    assert not any("+0:47" in r[2] for r in _reperes(page))      # l'écart attend le passage
    _curseur(page, 100)
    assert any("+0:47" in r[2] for r in _reperes(page))
    assert _tableau(page)[2:4] == [["Réel", "10:01:00", "10:01:40", "non passé", "…", "…"], ["Écart", "+0:47", "−0:20", "–", "–", "–"]]
    # Pendant la lecture : ni le tableau ni les repères ne sont refaits tant qu'aucun passage ne change ; le défilement reste.
    page.evaluate("""() => { const c = document.querySelector('.carte-rt-cadre'); c.scrollLeft = 90;
        window.__table = document.querySelector('.carte-rt'); window.__repere = document.querySelector('.carte-rp'); }""")
    assert page.evaluate("() => document.querySelector('.carte-rt-cadre').scrollLeft") == 90
    page.locator('[data-carte-vitesse="10"]').click()
    page.locator("[data-carte-jouer]").click()
    page.wait_for_function("() => +document.querySelector('#carte-t').value >= 120")
    assert page.evaluate("() => window.__table === document.querySelector('.carte-rt') && window.__repere === document.querySelector('.carte-rp')")
    page.wait_for_function("() => +document.querySelector('#carte-t').value >= 202", timeout=20000)
    page.locator("[data-carte-jouer]").click()
    assert _tableau(page)[2][4] == "10:04:00"
    assert page.evaluate("() => window.__table === document.querySelector('.carte-rt') && window.__repere !== document.querySelector('.carte-rp')")
    assert page.evaluate("() => document.querySelector('.carte-rt-cadre').scrollLeft") == 90


def test_les_trois_modes_d_heure(ouvrir) -> None:
    serveur = Serveur()
    # Mode `heure` à cheval sur minuit ; un point passé sans heure prévue : l'horloge de la mission, lue au premier point qui la dit.
    serveur.routes["vols"]["F2"] = _info("d2/v:b", [_passage(50, 0, 10), _passage(70, 0.04, None), _passage(None, None, None)])
    serveur.routes["routes"][1]["points"][1]["t"] = None
    page = ouvrir(serveur)
    page.locator(".carte-onglets").wait_for()
    _complet(page)
    _pilote(page, "Bravo")
    assert _tableau(page)[1:] == [["Prévu", "23:59:50", "–", "–"], ["Réel", "00:00:00", "00:00:20", "non passé"],
                                  ["Écart", "+0:10", "–", "–"], ["Au plus près", "décollage", "< 100 m", "–"]]
    assert "temps depuis" not in _tete(page)

    def relire(info):
        serveur.routes["vols"]["F1"] = info
        page.locator('[data-module-nav="debrief"] button[data-nav="missions"]').click()
        page.evaluate("location.hash = '#debrief/carte/S1'")
        page.wait_for_timeout(100)
        _attendre_carte(page)
        _complet(page)
        _alpha(page, 800) if info is None else _alpha(page, 300)

    # Mode `ecoule`, depuis le deuxième point : un temps négatif avant lui, l'écart de plus d'une heure.
    relire(_info("d1/v:a", [_passage(None, 3, None), _passage(100, 0, 0), _passage(150, 0.5, -3723), _passage(200, 0, 70),
                            _passage(None, None, None)], mode="ecoule", depuis=1))
    assert _tableau(page)[1:4] == [["Prévu", "−0:01:47", "0:00:00", "0:00:30", "0:00:50", "0:01:10"],
                                   ["Réel", "non passé", "0:00:00", "−1:01:33", "0:02:00", "non passé"],
                                   ["Écart", "–", "0:00", "−1:02:03", "+1:10", "–"]]
    assert "temps depuis COL" in _tete(page)
    assert _reperes(page)[1] == ["1", "", "COL | 0:00:00 | 0:00:00 0:00"]
    # Sans mode : le prévu qui se sait, le temps de la séance, aucun écart.
    relire(_info("d1/v:a", [_passage(60, 0.1), _passage(100, 0.1), _passage(None, None), _passage(200, 0.1), _passage(220, 0.1)], mode=None))
    assert _tableau(page)[1:4] == [["Prévu", "10:00:13", "10:02:00", "10:02:30", "10:02:50", "10:03:10"],
                                   ["Réel", "t+1 min", "t+1 min", "non passé", "t+3 min", "t+3 min"], ["Écart", "–", "–", "–", "–", "–"]]
    assert _reperes(page)[0] == ["0", "", "DÉPART | 10:00:13 | t+1 min"]


def test_les_onglets_les_deux_vols_et_la_memoire(ouvrir) -> None:
    serveur = Serveur()
    del serveur.routes["vols"]["F2"]                              # Bravo : aucune route, son vol n'a pas de trajectoire
    serveur.retenir = True
    page = ouvrir(serveur)
    page.locator(".carte-bande > [data-carte-profil]").focus()    # les routes arrivent : le focus reste au profil
    serveur.retenir = False
    serveur.rendre()
    page.locator(".carte-onglets").wait_for()
    assert page.evaluate("() => document.activeElement.dataset.carteProfil") == "alt"
    route, profil = page.locator('[data-carte-profil="route"]'), page.locator('[data-carte-profil="alt"]')
    tiroir = page.locator("#carte-profil")
    assert tiroir.is_hidden() and route.inner_text().upper() == "ROUTE" and profil.inner_text().upper() == "PROFIL D'ALTITUDE"
    route.click()                                                 # sans pilote affiché
    assert tiroir.inner_text() == "Choisissez un pilote (« Pilote affiché ») pour voir sa route prévue."
    _pilote(page, "Bravo")                                        # aucune route : le profil d'office
    assert page.locator(".carte-profil-svg").count() == 1 and profil.get_attribute("aria-expanded") == "true"
    route.click()
    assert "Aucune route de Mission Plan ne correspond à ce vol." in tiroir.inner_text()
    assert page.locator("[data-carte-route-voir], #carte-route-choix-lb").count() == 0
    _alpha(page, 20)                                              # avant son premier vol : la route de celui-ci
    assert _tete(page).startswith("ROUTE PRÉVUE Alpha Vol BISON · travail de Hunter")
    _curseur(page, 700)                                           # son second vol n'en a pas
    assert "Aucune route de Mission Plan" in tiroir.inner_text() and page.locator("[data-carte-route-voir]").count() == 0
    _curseur(page, 300)
    profil.click()                                                # touché à la main : il tient, curseur compris
    _curseur(page, 310)
    assert page.locator(".carte-profil-svg").count() == 1
    profil.click()
    assert tiroir.is_hidden() and profil.get_attribute("aria-expanded") == "false"
    route.click()
    # « Masquer » et la case : un seul état, gardé sur l'appareil.
    case = page.locator('#carte-mount input[data-k="couche:route"]')
    memoire = lambda: page.evaluate("() => localStorage.getItem('rr_carte_route_v1')")
    page.locator("[data-carte-route-voir]").click()
    assert memoire() == "0" and not case.is_checked() and _tracee(page) == [] and _reperes(page) == []
    assert page.locator("[data-carte-route-voir]").inner_text().upper() == "AFFICHER" and page.locator(".carte-rt").is_visible()
    assert page.evaluate("() => document.activeElement.matches('[data-carte-route-voir]')")
    page.reload()
    _attendre_carte(page)
    page.locator(".carte-onglets").wait_for()
    _alpha(page)
    assert not case.is_checked() and _tracee(page) == []
    case.check()
    assert memoire() == "1" and _tracee(page) == [5]
    assert page.locator("[data-carte-route-voir]").inner_text().upper() == "MASQUER"
    page.evaluate("() => localStorage.setItem('rr_carte_route_v1', 'abîmé')")
    page.reload()
    _attendre_carte(page)
    page.locator(".carte-onglets").wait_for()
    assert case.is_checked()                                      # une valeur abîmée : montrée


def _options(page):
    return page.evaluate("() => [...document.querySelector('#carte-route-choix').options].map(o => (o.selected ? '> ' : '') + o.textContent)")


def _choisir(page, texte, rang=0):
    page.locator("#carte-route-choix-lb").click()
    page.locator(".rr-liste li", has_text=texte).nth(rang).click()


def test_la_liste_et_ses_ecritures(ouvrir) -> None:
    serveur = Serveur()
    serveur.routes = _routes(droit=True)
    serveur.routes["routes"].append(_route("d3/v:c", "BISON", copy.deepcopy(DROITE), route="M2"))
    serveur.routes["routes"].append(_route("d4/r:d", "ignoré", copy.deepcopy(DROITE), route="LIBRE", par=None))
    serveur.routes["routes"].append(_route("d5/r:e", "ignoré", copy.deepcopy(DROITE), route="LIBRE", par=None))   # le même texte
    serveur.routes["routes"][0]["route"] = "M1"
    page = ouvrir(serveur)
    page.locator(".carte-onglets").wait_for()
    _alpha(page)
    assert page.locator(".carte-rt-qui").count() == 0
    bouton = page.locator("#carte-route-choix-lb")
    assert bouton.inner_text().upper() == "AUTO · VOL BISON · M1 · TRAVAIL DE HUNTER"
    assert _options(page) == ["> Auto · Vol BISON · M1 · travail de Hunter", "Vol BISON · M1 · travail de Hunter",
                              "Vol SHARK · travail de Rover", "Vol BISON · M2 · travail de Hunter", "Route LIBRE", "Route LIBRE",
                              "Aucune route"]
    assert bouton.get_attribute("aria-labelledby").split() == ["carte-route-choix-etiquette", "carte-route-choix-lb"]

    def ecrire(texte, info):
        serveur.ecriture = (200, copy.deepcopy(serveur.routes))
        serveur.ecriture[1]["vols"]["F1"] = info
        serveur.demandes.clear()
        serveur.retenir = True
        _choisir(page, texte)
        page.wait_for_function("() => document.querySelector('#carte-route-choix-lb').getAttribute('aria-disabled') === 'true'")
        page.locator("#carte-route-choix-lb").click(force=True)    # la liste ne se touche pas pendant l'écriture
        page.keyboard.press("ArrowDown")
        assert page.locator(".rr-liste").count() == 0
        serveur.retenir = False
        serveur.rendre()
        page.wait_for_function("() => !document.querySelector('#carte-route-choix-lb').hasAttribute('aria-disabled')")
        assert page.evaluate("() => document.activeElement.id") == "carte-route-choix-lb"
        assert page.locator("#toast.show").count() == 0
        return serveur.demandes[0]

    chemin = "/api/debrief/sessions/S1/flights/F1/route"
    methode, ou, corps = ecrire("Vol SHARK", _info("d2/v:b", [_passage(60, 0, 1)] * 3, droit=True, origine="main"))
    assert (methode, ou, json.loads(corps)) == ("PUT", chemin, {"cle": "d2/v:b"})
    assert _tracee(page) == [3] and _options(page)[0] == "Automatique" and _options(page)[2] == "> Vol SHARK · travail de Rover"
    methode, ou, corps = ecrire("Aucune route", _info(None, [], droit=True, origine="main", mode=None))
    assert (methode, json.loads(corps)) == ("PUT", {"cle": None})
    assert _tracee(page) == [] and "Aucune route choisie pour ce vol." in page.locator("#carte-profil").inner_text()
    assert bouton.inner_text().upper() == "AUCUNE ROUTE" and page.locator("[data-carte-route-voir]").count() == 0
    methode, ou, corps = ecrire("Automatique", _info(None, [], droit=True, origine=None, mode=None))
    assert (methode, ou, corps) == ("DELETE", chemin, None)
    assert bouton.inner_text().upper() == "AUTO · AUCUNE ROUTE"
    assert page.locator('[data-carte-profil="route"]').get_attribute("aria-expanded") == "true"
    # La liste ouverte et le focus survivent au curseur.
    bouton.click()
    _curseur(page, 310)
    assert page.locator(".rr-liste").count() == 1 and page.evaluate("() => document.activeElement.classList.contains('rr-liste')")
    # Deux routes au même texte : la seconde se choisit bien elle.
    page.keyboard.press("Escape")
    serveur.ecriture = (200, copy.deepcopy(serveur.routes))
    serveur.ecriture[1]["vols"]["F1"] = _info("d5/r:e", [_passage(60, 0, 1)] * 3, droit=True, origine="main")
    serveur.ecriture[1]["vols"]["F3"] = copy.deepcopy(serveur.ecriture[1]["vols"]["F1"])
    serveur.demandes.clear()
    _choisir(page, "Route LIBRE", 1)
    page.wait_for_function("() => document.querySelector('#carte-route-choix-lb').textContent === 'Route LIBRE'")
    assert json.loads(serveur.demandes[0][2]) == {"cle": "d5/r:e"}
    assert _options(page).index("> Route LIBRE") == 5
    # La lecture passe au second vol du même pilote, même route et même source : la liste ouverte se ferme, l'écriture va à ce vol.
    bouton.click()
    _curseur(page, 800)
    assert page.locator(".rr-liste").count() == 0
    serveur.demandes.clear()
    with page.expect_response(lambda r: r.url.endswith("/route")):
        _choisir(page, "Aucune route")
    assert serveur.demandes[0][1] == "/api/debrief/sessions/S1/flights/F3/route"


def test_un_refus_le_dit_et_relit(ouvrir) -> None:
    serveur = Serveur()
    serveur.routes = _routes(droit=True)
    page = ouvrir(serveur)
    page.locator(".carte-onglets").wait_for()
    _alpha(page)
    for statut, corps, message in ((404, {"detail": "Route introuvable"}, "Route introuvable"),
                                   (403, {"detail": "Choix réservé au pilote du vol, aux chefs et aux admins"}, "Choix réservé au pilote"),
                                   (500, {}, "Route non enregistrée")):
        serveur.ecriture = (statut, corps)
        serveur.demandes.clear()
        with page.expect_response(lambda r: r.url.endswith("/S1/routes")):
            _choisir(page, "Vol SHARK")
        assert message in page.locator("#toast.erreur").inner_text()
        assert [d[0] for d in serveur.demandes] == ["PUT", "GET"]
        page.wait_for_function("() => document.querySelector('#carte-route-choix-lb').textContent.startsWith('Auto · Vol BISON')")
        assert page.evaluate("() => document.activeElement.id") == "carte-route-choix-lb"
        page.locator("#toast").click()


def test_la_reponse_d_une_autre_seance_est_ignoree(ouvrir) -> None:
    serveur = Serveur()
    serveur.retenir = True
    page = ouvrir(serveur)
    page.evaluate("location.hash = '#debrief/carte/S2'")
    page.wait_for_function("() => window.__carte.loaded() && location.hash.endsWith('S2')")
    page.wait_for_timeout(300)
    with page.expect_response(lambda r: r.url.endswith("/S1/routes")):
        serveur.rendre()
    page.wait_for_timeout(200)
    _alpha(page)
    assert page.locator(".carte-onglets, .carte-rp").count() == 0
    # Une écriture lente de S1 ne bloque pas la liste de S2, et son retour ne touche pas au tiroir de S2.
    serveur.retenir = False
    serveur.routes = _routes(droit=True)
    serveur.routes_s2 = {**_routes(droit=True), "id": "S2"}

    def aller(seance):
        page.evaluate(f"location.hash = '#debrief/carte/{seance}'")
        page.locator(".carte-onglets").wait_for()
        _attendre_carte(page)
        _alpha(page)

    aller("S1")
    serveur.ecriture = (200, copy.deepcopy(serveur.routes))
    serveur.retenir = True
    _choisir(page, "Vol SHARK")
    page.wait_for_function("() => document.querySelector('#carte-route-choix-lb').getAttribute('aria-disabled') === 'true'")
    serveur.retenir = False
    aller("S2")
    bouton = page.locator("#carte-route-choix-lb")
    assert bouton.get_attribute("aria-disabled") is None
    serveur.ecriture = (200, copy.deepcopy(serveur.routes_s2))
    serveur.demandes.clear()
    with page.expect_response(lambda r: r.url.endswith("/route")):
        _choisir(page, "Vol SHARK")
    assert serveur.demandes[0][:2] == ("PUT", "/api/debrief/sessions/S2/flights/F1/route")
    page.wait_for_function("() => !document.querySelector('#carte-route-choix-lb').hasAttribute('aria-disabled')")
    bouton.click()
    with page.expect_response(lambda r: r.url.endswith("/S1/flights/F1/route")):
        serveur.rendre(-1)                                        # l'écriture de S1, la dernière retenue
    page.wait_for_timeout(200)
    assert page.locator(".rr-liste").count() == 1


def _cadrage_sous_le_tiroir(ouvrir, taille):
    serveur = Serveur()
    page = ouvrir(serveur, taille)
    page.locator(".carte-onglets").wait_for()
    _curseur(page, 300)
    page.evaluate("""() => { const c = window.__carte, f = c.fitBounds.bind(c); window.__cadrages = 0;
        c.fitBounds = (...a) => { window.__cadrages++; return f(...a); }; }""")
    _pilote(page, "Alpha")                                        # le tiroir s'ouvre avec ce choix
    page.wait_for_timeout(300)
    page.wait_for_function("() => !window.__carte.isMoving()")
    assert page.evaluate("() => window.__cadrages") == 1
    # La route et les trajectoires du pilote sont toutes au-dessus du tiroir.
    points = [[p["lon"], p["lat"]] for p in serveur.routes["routes"][0]["points"]]
    for o in serveur.pistes["objets"]:
        if o["vol"] in ("F1", "F3"):
            points += [list(c) for m in o["morceaux"] for c in zip(m["lon"], m["lat"])]
    bas = page.evaluate("""ps => Math.max(...ps.map(p => window.__carte.project(p).y)) + window.__carte.getContainer().getBoundingClientRect().top""", points)
    assert bas <= page.locator("#carte-profil").bounding_box()["y"]


def test_le_cadrage_se_fait_sous_le_tiroir_ouvert(ouvrir) -> None:
    for taille in (LARGE, TELEPHONE):
        _cadrage_sous_le_tiroir(ouvrir, taille)


def test_une_lecture_partie_avant_l_ecriture_ne_l_emporte_pas(ouvrir) -> None:
    serveur = Serveur()
    serveur.routes = _routes(droit=True)
    page = ouvrir(serveur)
    page.locator(".carte-onglets").wait_for()
    _alpha(page)
    ancienne = _routes(droit=True)
    ancienne["routes"].append(_route("d9/v:z", "TARDIVE", copy.deepcopy(DROITE)))

    def relire():   # la lecture part et reste en attente
        page.locator('[data-module-nav="debrief"] button[data-nav="missions"]').click()
        with page.expect_request(lambda r: r.url.endswith("/S1/routes")):
            page.evaluate("location.hash = '#debrief/carte/S1'")
        _attendre_carte(page)
        _alpha(page)

    def rendre(rang=0):
        with page.expect_response(lambda r: r.url.endswith(("/routes", "/route"))):
            serveur.rendre(rang)
        page.wait_for_timeout(200)

    serveur.routes = ancienne
    serveur.ecriture = (200, _routes(droit=True, F1=_info("d2/v:b", [_passage(60, 0, 1)] * 3, droit=True, origine="main")))
    serveur.retenir = True
    relire()                                                      # partie avant l'écriture
    _choisir(page, "Vol SHARK")
    page.wait_for_function("() => document.querySelector('#carte-route-choix-lb').getAttribute('aria-disabled') === 'true'")
    rendre()                                                      # revenue pendant l'écriture
    assert not any("TARDIVE" in o for o in _options(page))
    relire()                                                      # partie pendant l'écriture
    rendre()                                                      # l'écriture revient
    assert "> Vol SHARK · travail de Rover" in _options(page)
    rendre()                                                      # puis la lecture, avec ce qui n'est plus
    assert "> Vol SHARK · travail de Rover" in _options(page) and not any("TARDIVE" in o for o in _options(page))


def test_les_noms_s_echappent(ouvrir) -> None:
    serveur = Serveur()
    serveur.routes = _routes(droit=False)
    serveur.routes["routes"][0].update(vol=PIEGE, par=PIEGE)
    serveur.routes["routes"][0]["points"][0]["nom"] = PIEGE
    serveur.routes["vols"]["F1"].update(mode="ecoule", depuis=0)
    page = ouvrir(serveur)
    page.locator(".carte-onglets").wait_for()
    _alpha(page)
    assert page.locator(".carte-route b b, .carte-rp b b").count() == 0
    assert f"Vol {PIEGE} · travail de {PIEGE}" in _tete(page) and f"temps depuis {PIEGE}" in _tete(page)
    assert _tableau(page)[0][1] == "0 " + PIEGE
    assert _reperes(page)[0][2].startswith(PIEGE)
    assert page.locator('.carte-rt-qui [translate="no"]').all_text_contents() == [PIEGE, PIEGE]
    serveur.routes["vols"]["F1"]["peut_choisir"] = True
    page.reload()
    _attendre_carte(page)
    page.locator(".carte-onglets").wait_for()
    _alpha(page)
    assert page.locator("#carte-route-choix-lb").inner_text().upper() == f"AUTO · VOL {PIEGE} · TRAVAIL DE {PIEGE}".upper()
