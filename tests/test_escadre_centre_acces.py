"""Lot « L'Escadre, le Centre et l'accueil » (rr-v2.0.1+23), dans un vrai navigateur.

Hors ligne : le navigateur reçoit les fichiers de `app/static` tels quels et des réponses factices ; les noms sont
inventés. Sauté sans Playwright ou sans Chromium ; `PLAYWRIGHT_BROWSERS_PATH/chromium` sert de repli.
"""
from __future__ import annotations

import json
import mimetypes
import os
import re
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import unquote, urlsplit

import pytest

from app.main import _INDEX_HTML

STATIQUE = Path(__file__).resolve().parent.parent / "app" / "static"
ORIGINE = "http://rr.test"
HORS_LIGNE = ["--no-proxy-server", "--host-resolver-rules=MAP * ~NOTFOUND"]
FLUX = "window.EventSource = class { close(){} };"
SEANCE = "S1"
GRAND, TELEPHONE = (1600, 900), (390, 844)
# Lot « L'Escadre devient un carnet » : le Roster garde sa table quand sa page fait 760 px au moins (carnet ouvert).
LARGE = (1920, 1080)


@pytest.fixture(scope="module")
def navigateur():
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as p:
        try:
            nav = p.chromium.launch(args=HORS_LIGNE)
        except playwright.Error:
            repli = Path(os.environ.get("PLAYWRIGHT_BROWSERS_PATH") or "/nulle-part") / "chromium"
            if not repli.exists():
                pytest.skip("pas de Chromium pour Playwright")
            nav = p.chromium.launch(executable_path=str(repli), args=HORS_LIGNE)
        yield nav
        nav.close()


@pytest.fixture
def ecran(navigateur):
    """`ecran(adresse, ...)` ouvre l'App à cette adresse. `reponses` : `{chemin: corps}` en plus des réponses communes ;
    tout autre chemin d'API répond 404. `.demandes` liste les chemins lus."""
    contextes, erreurs = [], []

    def ouvrir(adresse, *, taille=GRAND, langue="fr", theme="light", droits=(), admin=False, reponses=None, doigt=None):
        moi = {"id": "700000000000000901", "name": "Kestrel", "avatar_hash": None, "lang": langue, "squadron": None,
               "capabilities": list(droits), "is_admin": admin, "name_prefixes": [], "command_rank": None,
               "invite": None, "wing": {"designation": "Ready Room", "full_name": None, "period": None, "sigle": None,
                                        "tag": "Ready Room", "emblem_sha": None},
               "fuseau": "Europe/Paris", "tuiles_partagees": "", "escadrilles_amies": []}
        semaine = {"start": "2026-12-14", "end": "2026-12-20", "occurrences": []}
        fixes = {"/api/me": moi, "/api/version": {"version": "essai"}, "/api/seen": {"previous": None},
                 "/api/referentiels/libelles": {"types": {}, "armes": {}}, "/api/events": [],
                 "/api/hebdo": {"current_week": semaine, "next_week": semaine, "members": []}}
        fixes.update(reponses or {})
        vu = SimpleNamespace(demandes=[])

        def repondre(route):
            url = urlsplit(route.request.url)
            chemin = url.path
            if chemin == "/":
                return route.fulfill(status=200, content_type="text/html; charset=utf-8", body=_INDEX_HTML)
            if chemin.startswith("/static/"):
                fichier = STATIQUE / unquote(chemin[len("/static/"):])
                if not fichier.is_file():
                    return route.fulfill(status=404, body="")
                genre = "text/javascript" if fichier.suffix in (".js", ".mjs") else mimetypes.guess_type(fichier.name)[0]
                return route.fulfill(status=200, body=fichier.read_bytes(),
                                     content_type=genre or "application/octet-stream")
            vu.demandes.append(chemin)
            if chemin in fixes:
                return route.fulfill(status=200, content_type="application/json", body=json.dumps(fixes[chemin]))
            return route.fulfill(status=404, content_type="application/json", body='{"detail": "Introuvable."}')

        contexte = navigateur.new_context(viewport={"width": taille[0], "height": taille[1]}, has_touch=taille[0] < 1024 if doigt is None else doigt,
                                          color_scheme=theme, locale="fr-FR" if langue == "fr" else "en-GB",
                                          timezone_id="Europe/Paris")
        contextes.append(contexte)
        contexte.add_init_script(FLUX)
        contexte.route("**/*", repondre)   # sur le contexte : un onglet ouvert par le navigateur en profite aussi
        page = contexte.new_page()
        page.set_default_timeout(8000)
        page.on("pageerror", lambda e: erreurs.append(str(e)))
        page.goto(f"{ORIGINE}/{adresse}")
        page.evaluate("document.fonts.ready")
        vu.page, vu.contexte = page, contexte
        return vu

    yield ouvrir
    for contexte in contextes:
        contexte.close()
    assert erreurs == []


# --- Les mots affichés, sans navigateur ----------------------------------------------------------------------------

# Un commentaire, ou (gardé) une chaîne, un gabarit, une expression régulière : `//` dans une chaîne n'en est pas un.
_SCRIPT = re.compile(r"""//[^\n]*|/\*.*?\*/|("(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*'|`(?:\\.|[^`\\])*`"""
                     r"""|(?<=[(,=:\[!&|?;{}])[ \t]*/(?![/*])(?:\\.|\[(?:\\.|[^\]\\\n])*\]|[^/\\\n\[])+/)""", re.S)


def test_les_textes_affiches_disent_evenement_accent_grave_et_command_center():
    script = _SCRIPT.sub(lambda m: m.group(1) or "", (STATIQUE / "app.js").read_text(encoding="utf-8"))
    page = re.sub(r"<!--.*?-->", "", (STATIQUE / "index.html").read_text(encoding="utf-8"), flags=re.S)
    for nom, texte in (("app.js", script), ("index.html", page)):
        fautes = [ligne.strip()[:100] for ligne in texte.splitlines()
                  if re.search(r"[ée]vénement|command centre", ligne, re.I)]
        assert fautes == [], nom
    assert "Command Center" in script and "évènement" in script   # les textes sont bien restés sous les yeux


# --- Le Roster du compte rendu -------------------------------------------------------------------------------------

def _vol(ident, depart, *, nom=None, dcs=None, etat="nomme", equipage=()):
    return {"id": ident, "session_id": SEANCE, "object_id": "o-" + ident, "aircraft_type": "Mi-24P", "coalition": "2",
            "pilote_profile_id": "P-" + nom if nom else None, "pilot_callsign": dcs, "pilote_nom": nom,
            "identity_state": etat, "identity_source": "acmi", "t_start": depart, "t_end": depart + 600.0, "stats": {},
            "crest": None, "periode": None, "periode_corrigee": False, "equipage": list(equipage),
            "multiplace": bool(equipage), "periode_modifiable": False, "pistes_impacts": [], "efficacite": [],
            "atterrissages": 0}


VOLS = [_vol("F1", 100.0, dcs="Heron", etat="rattachable"),
        _vol("F2", 200.0, nom="Nomad", dcs="Nomad"),
        _vol("F3", 900.0, nom="Nomad", dcs="Nomad"),
        _vol("F4", 1000.0, nom="Kestrel", dcs="Kestrel",
             equipage=[{"siege": 2, "nom": "Osprey", "profil": None, "complet": True, "t_debut": 0, "t_fin": 1}]),
        _vol("F5", 1100.0, etat="anonyme")]

SESSION = {"id": SEANCE, "title": "Essai", "display_title": "Essai", "display_name": None, "wing_note": None,
           "campaign": None, "nature": "mission", "can_edit": False, "stats_stale": False, "a_verifier": False,
           "stale_count": 0, "mission_date": "2026-12-12", "reference_time": None, "horloge_mission_s": None, "jeu": None,
           "duration_s": 3600, "theatre": None, "pistes_impacts": [], "acmi_present": True, "serveur_fait_foi": False,
           "sim": "dcs", "n_named": 2, "n_anon": 1, "n_pilots": 2, "n_a_identifier": 1, "doc_ratio": 0.5,
           "uploads": [], "flights": VOLS, "graveyard": [], "kills_by_category": [], "n_kills_validated": 0,
           "n_fratricides": 0}

REPONSES_SEANCE = {f"/api/debrief/sessions/{SEANCE}": SESSION,
                   **{f"/api/debrief/sessions/{SEANCE}/flights/{v['id']}": v for v in VOLS}}

ADRESSE_SEANCE = f"#debrief/session/{SEANCE}"


def _seance(ecran, **options):
    vu = ecran(ADRESSE_SEANCE, droits=["debrief.access"], reponses=REPONSES_SEANCE, **options)
    vu.page.wait_for_selector("#session-mount a.vol-lien", state="attached")
    return vu


def _deplier(page, zone):
    """Déplie le pilote à deux vols, au clavier."""
    page.locator(f"{zone} [data-group-toggle]").press("Enter")
    page.locator(f"{zone} a.vol-lien[aria-label]").first.wait_for()


def _tab_sur_les_vols(page):
    """Les noms des liens de vol que Tab atteint, dans l'ordre, depuis le début de la page."""
    page.evaluate("() => { document.body.tabIndex = -1; document.body.focus(); document.body.removeAttribute('tabindex'); }")
    noms = []
    for _ in range(80):
        page.keyboard.press("Tab")
        nom = page.evaluate("""() => { const a = document.activeElement;
            return a && a.matches('#session-mount a.vol-lien') ? (a.getAttribute('aria-label') || a.textContent) : null; }""")
        if nom:
            if nom in noms:
                break
            noms.append(nom)
    return noms


def _ouvre_une_fois(vu, lien, vol, geste):
    """Le geste ouvre le vol, avec une seule entrée d'historique : un seul retour ramène à la séance."""
    page = vu.page
    geste(lien)
    page.wait_for_url(f"{ORIGINE}/#debrief/vol/{SEANCE}/{vol}")
    page.locator("#flight-mount .idbar").first.wait_for()
    page.go_back()
    page.wait_for_url(f"{ORIGINE}/{ADRESSE_SEANCE}")
    page.locator("#session-mount a.vol-lien").first.wait_for(state="attached")


@pytest.mark.parametrize("taille,langue,zone,noms", [
    (LARGE, "fr", "#session-mount table.rost",
     ["Heron", "Vol 1, Nomad, Mi-24P", "Vol 2, Nomad, Mi-24P", "Kestrel", "Vol Mi-24P anonyme"]),
    (TELEPHONE, "en", "#session-mount .rost-cards",
     ["Heron", "Flight 1, Nomad, Mi-24P", "Flight 2, Nomad, Mi-24P", "Kestrel", "Anonymous Mi-24P flight"]),
], ids=["table", "cartes"])
def test_tab_atteint_chaque_vol_et_entree_l_ouvre(ecran, taille, langue, zone, noms):
    vu = _seance(ecran, taille=taille, langue=langue)
    page = vu.page
    _deplier(page, zone)
    assert _tab_sur_les_vols(page) == noms
    liens = page.locator(f"{zone} a.vol-lien")
    for nom, vol in zip(noms, ["F1", "F2", "F3", "F4", "F5"]):
        lien = page.locator(zone).get_by_role("link", name=nom, exact=True)
        assert lien.get_attribute("href") == f"#debrief/vol/{SEANCE}/{vol}"
        _ouvre_une_fois(vu, lien, vol, lambda e: e.press("Enter"))
    assert liens.count() == 5
    # Les badges, la puce « Multiplace » et la ligne d'équipage restent hors des liens.
    assert page.locator(f"{zone} a.vol-lien .badge2, {zone} a.vol-lien .mbr, {zone} a.vol-lien .sous").count() == 0


def test_la_ligne_ouvre_encore_et_le_navigateur_garde_les_clics_modifies(ecran):
    vu = _seance(ecran, taille=LARGE)
    page = vu.page
    table = "#session-mount table.rost"
    _ouvre_une_fois(vu, page.locator(f"{table} a.vol-lien").first, "F1", lambda e: e.click())
    _ouvre_une_fois(vu, page.locator(f"{table} tr[data-open-flight] td.ac").first, "F1", lambda e: e.click())
    lien = page.locator(f"{table} a.vol-lien").first
    # Ctrl, Maj ou bouton du milieu : l'App ne retient pas le geste, le navigateur ouvre l'adresse ailleurs.
    page.evaluate("window.addEventListener('click', e => { window.__retenu = e.defaultPrevented; })")
    for geste in ({"modifiers": ["Control"]}, {"modifiers": ["Shift"]}, {"button": "middle"}):
        page.evaluate("window.__retenu = false")
        with vu.contexte.expect_page() as ouverte:
            lien.click(**geste)
        ouverte.value.close()
        assert page.evaluate("window.__retenu") is False
        assert page.url == f"{ORIGINE}/{ADRESSE_SEANCE}"
    # Au doigt, sur tablette : la page du carnet fait moins de 760 px, les cartes remplacent la table ; chacune fait
    # 44 px au moins et ouvre son vol, et ses valeurs gardent leur libellé pour les lecteurs d'écran.
    vu = _seance(ecran, taille=(1180, 820), doigt=True)
    page = vu.page
    cartes = "#session-mount .rost-cards"
    assert page.locator(table).is_hidden() and page.locator(cartes).is_visible()
    _deplier(page, cartes)
    hauteurs = page.locator(f"{cartes} .hc").evaluate_all("l => l.map(e => e.getBoundingClientRect().height)")
    assert len(hauteurs) == 6 and min(hauteurs) >= 44, hauteurs
    libelle = page.locator(f"{cartes} .h-ac > .hl").first
    assert libelle.evaluate("e => getComputedStyle(e).display !== 'none' && e.getBoundingClientRect().width <= 1")
    assert libelle.text_content() == "Appareil"
    for i, vol in enumerate(["F1", "F2", "F3", "F4", "F5"]):
        _ouvre_une_fois(vu, page.locator(f"{cartes} .hc[data-open-flight]").nth(i), vol, lambda e: e.tap())


# --- Le Centre de Commandement -------------------------------------------------------------------------------------

DROITS_CENTRE = ["command.access", "campaign.manage"]


def test_la_barre_du_centre_ecrit_les_noms_entiers_au_grand_ecran(ecran):
    for langue, entiers, abreges in (
        ("fr", ["Référentiels", "Archives", "Configuration"], ["Réf", "Arch", "Config"]),
        ("en", ["Reference lists", "Archives", "Configuration"], ["Ref", "Arch", "Config"]),
    ):
        for largeur, attendus in ((1600, entiers), (1366, abreges)):
            page = ecran("#centre/campagnes", taille=(largeur, 900), langue=langue, droits=DROITS_CENTRE, admin=True,
                         reponses={"/api/command/campaigns": {"campaigns": []}}).page
            barre = page.locator('.topbar-nav[data-module-nav="command"]')
            barre.locator('[data-cc-nav="configuration"]').wait_for()
            lus = [barre.locator(f'[data-cc-nav="{o}"]').inner_text().strip()
                   for o in ("referentiels", "archives", "configuration")]
            assert lus == attendus, (langue, largeur)
            if largeur == 1600:
                assert barre.evaluate("n => n.scrollWidth <= n.clientWidth"), langue


def test_creer_une_campagne_a_ses_titres(ecran):
    page = ecran("#centre/campagnes", taille=(1366, 900), droits=DROITS_CENTRE,
                 reponses={"/api/command/campaigns": {"campaigns": []}}).page
    page.locator("#cc-camp-create").wait_for()
    titres = page.evaluate("""() => [...document.querySelectorAll('#cc-camp-create label.cc-champ')]
        .map(l => [l.querySelector(':scope > span.cc-champ-l').textContent, l.querySelector('input,select').id])""")
    assert titres == [["Nom de la campagne", "cc-camp-name"], ["Simulateur", "cc-camp-sim"],
                      ["Théâtre", "cc-camp-theater"], ["Statut", "cc-camp-status"], ["Description", "cc-camp-desc"]]


# --- Les heures sous le profil d'altitude --------------------------------------------------------------------------

def test_les_heures_du_profil_ne_se_touchent_pas(navigateur):
    from test_carte_route import Serveur, _attendre_carte, _curseur, _pilote

    cas = [  # (fenêtre, durée de la séance en secondes, repères attendus)
        ((360, 780), 2000, ["t+15 min", "t+30 min"]),
        ((360, 780), 4 * 3600, ["t+1h", "t+2h", "t+3h"]),
        ((1280, 900), 2000, ["t+15 min", "t+30 min"]),
        ((1280, 900), 4 * 3600, ["t+30 min", "t+1h", "t+1h30", "t+2h", "t+2h30", "t+3h", "t+3h30"]),
    ]
    for (largeur, hauteur), duree, attendus in cas:
        serveur = Serveur()
        serveur.reponse["duration_s"] = duree
        contexte = navigateur.new_context(viewport={"width": largeur, "height": hauteur}, locale="fr-FR",
                                          has_touch=largeur < 1024)
        page = contexte.new_page()
        erreurs = []
        page.on("pageerror", lambda e: erreurs.append(str(e)))
        page.set_default_timeout(15000)
        page.route("**/*", serveur.repondre)
        page.goto(f"{ORIGINE}/#debrief/carte/S1")
        _attendre_carte(page)
        _curseur(page, 100)
        _pilote(page, "Alpha")
        page.locator('#carte-mount [data-carte-profil="alt"]').click()
        heures = page.locator(".carte-profil-temps span")
        heures.first.wait_for()
        assert heures.all_text_contents() == attendus, (largeur, duree)
        boites = [heures.nth(i).bounding_box() for i in range(heures.count())]
        assert all(a["x"] + a["width"] < b["x"] for a, b in zip(boites, boites[1:])), (largeur, duree)
        contexte.close()
        assert erreurs == []


# --- L'accueil -----------------------------------------------------------------------------------------------------

def test_la_troisieme_station_tient_au_telephone_bas(ecran):
    droits = ["command.access", "debrief.access"]
    page = ecran("", taille=(360, 740), droits=droits).page
    page.locator("#station-tile-command").wait_for()
    boite = page.locator("#station-tile-command").bounding_box()
    assert boite["y"] + boite["height"] <= 740
    assert round(page.locator("#landing-logout").bounding_box()["height"], 2) >= 44
    petits = page.evaluate("""() => [...document.querySelectorAll('#screen-landing *')]
        .filter(e => e.getClientRects().length && [...e.childNodes].some(n => n.nodeType === 3 && n.textContent.trim()))
        .filter(e => parseFloat(getComputedStyle(e).fontSize) < 12).map(e => e.className)""")
    assert petits == []
    assert page.locator(".landing-logo").evaluate("e => e.offsetWidth") == 64
    haute = ecran("", taille=(360, 800), droits=droits).page   # au-dessus de 780 px, rien ne bouge
    haute.locator("#station-tile-command").wait_for()
    assert haute.locator(".landing-logo").evaluate("e => e.offsetWidth") == 96
