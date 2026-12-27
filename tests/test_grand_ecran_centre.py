"""Lot « Le Centre et la Planche au grand écran » -- dans un vrai navigateur.

Hors ligne : le navigateur reçoit les fichiers de `app/static` tels quels et des réponses factices ; les noms sont
inventés. Sauté sans Playwright ou sans Chromium ; `PLAYWRIGHT_BROWSERS_PATH/chromium` sert de repli.
"""
from __future__ import annotations

import datetime as dt
import json
import mimetypes
import os
from pathlib import Path
from urllib.parse import unquote, urlsplit

import pytest

from app.main import _INDEX_HTML

STATIQUE = Path(__file__).resolve().parent.parent / "app" / "static"
ORIGINE = "http://rr.test"
HORS_LIGNE = ["--no-proxy-server", "--host-resolver-rules=MAP * ~NOTFOUND"]
MOI = "700000000000000901"
FLUX = "window.EventSource = class { constructor(){ window.__flux = this; } close(){} };"
NOM_LONG = "Escadrille de reconnaissance et d'appui des plaines du nord, détachement de nuit"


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


def _reponses(admin: bool) -> dict:
    escadrille = {"nickname": "Les Essais", "status": "actif", "discord_role_id": None, "crest_sha": None,
                  "aircraft": ["Mi-24P"], "liveries": [], "default_liveries": {}, "amie": False, "reserve": False,
                  "member_count": 3, "membership_count": 3}
    escadrilles = [{"id": 1, "designation": "ESSAI-11", "callsign": "KESTREL", "full_name": NOM_LONG, **escadrille},
                   {"id": 2, "designation": "ESSAI-22", "callsign": None, "full_name": None, **escadrille}]
    membre = {"avatar_hash": None, "squadron": "ESSAI-11", "rank": "member", "is_admin": False, "last_login_at": None,
              "deux_actives": False}
    semaine = {"start": "2026-12-14", "end": "2026-12-20", "occurrences": []}
    evenement = {"event_id": "E1", "occ_date": "2026-12-17", "start_at_utc": "2026-12-17T19:30:00+00:00",
                 "type": "mission", "game_label": "DCS", "map_name": "Syria", "title": "Convoi", "description": "",
                 "duration_min": None, "recurring": False, "is_override": False, "prive": False, "created_by": MOI,
                 "created_at": "2020-01-01T00:00:00+00:00", "my_state": None,
                 "presence_counts": {"present": 0, "maybe": 0, "absent": 0}}
    return {
        "/api/version": {"version": "essai"},
        "/api/seen": {"previous": "2026-12-01T00:00:00+00:00"},
        "/api/referentiels/libelles": {"types": {}, "armes": {}},
        "/api/events": [evenement],
        "/api/hebdo": {"current_week": semaine, "next_week": semaine, "members": []},
        "/api/events/E1/occurrences/2026-12-17": {**evenement, "roster": {"present": [], "maybe": [], "absent": []}},
        "/api/command/squadrons": {"squadrons": escadrilles,
                                   "you": [{"is_admin": admin, "squadron_id": 1, "role": "deputy"}]},
        "/api/command/members": {"appel": None, "hors_effectif": [],
                                 "members": [{"id": str(n), "name": f"Pilote {n}", **membre} for n in range(1, 9)]},
        "/api/command/relances": {"retards": [], "destinataires": [], "refus": []},
        "/api/command/campaigns": {"campaigns": []},
        "/api/command/rights": {"you": {"is_admin": admin, "leads_squadron_ids": [], "deputy_squadron_id": None},
                                "chef_role_id": None, "squadrons": [], "role_reference": [],
                                "event_editors": {"role_ids": [], "profile_ids": []},
                                "content_rights": {cle: {"role_ids": []} for cle in
                                                   ("session_edit", "event_edit_any", "campaign_manage",
                                                    "campaign_delete")}},
        "/api/command/reglages": {"cle_presente": True, "reglages": []},
        "/api/command/administrateurs": {"fondateurs": [{"id": MOI, "nom": "Kestrel"}], "nommes": []},
        "/api/command/reglages/dossiers": {"dossiers": []},
    }


@pytest.fixture
def ecran(navigateur):
    """`ecran(adresse, largeur)` ouvre l'App à cette adresse ; `admin=False` : un adjoint."""
    contextes, erreurs = [], []

    def ouvrir(adresse, largeur, *, hauteur=900, admin=True):
        moi = {"id": MOI, "name": "Kestrel", "avatar_hash": None, "lang": "fr", "squadron": "ESSAI-11",
               "capabilities": ["command.access", "campaign.manage"], "is_admin": admin, "name_prefixes": [],
               "command_rank": {"rank": "deputy", "squadron": "ESSAI-11"}, "invite": None,
               "wing": {"designation": "Ready Room", "full_name": None, "period": None, "sigle": None,
                        "tag": "Ready Room", "emblem_sha": None},
               "fuseau": "Europe/Paris", "tuiles_partagees": "", "escadrilles_amies": []}
        fixes = {"/api/me": moi, **_reponses(admin)}

        def repondre(route):
            chemin = urlsplit(route.request.url).path
            if chemin == "/":
                return route.fulfill(status=200, content_type="text/html; charset=utf-8", body=_INDEX_HTML)
            if chemin.startswith("/static/"):
                fichier = STATIQUE / unquote(chemin[len("/static/"):])
                if not fichier.is_file():
                    return route.fulfill(status=404, body="")
                genre = "text/javascript" if fichier.suffix in (".js", ".mjs") else mimetypes.guess_type(fichier.name)[0]
                return route.fulfill(status=200, body=fichier.read_bytes(),
                                     content_type=genre or "application/octet-stream")
            if chemin in fixes:
                return route.fulfill(status=200, content_type="application/json", body=json.dumps(fixes[chemin]))
            return route.fulfill(status=404, content_type="application/json", body='{"detail": "Introuvable."}')

        contexte = navigateur.new_context(viewport={"width": largeur, "height": hauteur}, locale="fr-FR",
                                          timezone_id="Europe/Paris")
        contextes.append(contexte)
        page = contexte.new_page()
        page.set_default_timeout(8000)
        page.on("pageerror", lambda e: erreurs.append(str(e)))
        page.add_init_script(FLUX)
        page.clock.set_fixed_time(dt.datetime.fromisoformat("2026-12-15T12:00:00+01:00"))
        page.route("**/*", repondre)
        page.goto(f"{ORIGINE}/{adresse}")
        page.evaluate("document.fonts.ready")
        return page

    yield ouvrir
    for contexte in contextes:
        contexte.close()
    assert erreurs == []


def boite(page, selecteur):
    cible = page.locator(selecteur).first
    cible.wait_for()
    return cible.bounding_box()


def test_le_centre_et_la_planche_prennent_l_echelle_sans_deborder(ecran):
    zoom = "e => getComputedStyle(e).zoom"
    deborde = "() => document.documentElement.scrollWidth - innerWidth"
    for largeur, hauteur, echelle, feuille in ((1920, 950, "1", 1864), (3427, 1290, "1.4", 2610)):
        page = ecran("#centre/escadrilles", largeur, hauteur=hauteur)
        assert abs(boite(page, "#view-cc-escadrilles .sheet")["width"] - feuille) <= 2, largeur
        assert page.locator("#view-cc-escadrilles .stage").evaluate(zoom) == echelle
        assert page.locator(".topbar").first.evaluate(zoom) == "1"
        assert page.evaluate(deborde) <= 0, largeur
        page = ecran("#planif", largeur, hauteur=hauteur)
        boite(page, "#pl-aside .pl-ev")
        assert page.locator("#view-planche").evaluate(zoom) == echelle
        assert page.evaluate(deborde) <= 0, largeur
        assert page.evaluate("() => document.documentElement.scrollHeight - innerHeight") <= 0, largeur


def test_deux_colonnes_a_1600_une_seule_a_1366(ecran):
    # Dans le formulaire de droite, les deux étiquettes d'une rangée sont à la même hauteur.
    for adresse, champs in (("#centre/escadrilles", ("cc-sqn-new-fullname", "cc-sqn-new-role-wrap")),
                            ("#centre/campagnes", ("cc-camp-theater", "cc-camp-status"))):
        page = ecran(adresse, 1600)
        gauche, droite = (boite(page, f".cc-champ:has(> #{champ}) > .cc-champ-l") for champ in champs)
        assert abs(gauche["y"] - droite["y"]) <= 1, (adresse, gauche, droite)
    page = ecran("#centre/escadrilles", 1600)
    creer, table = boite(page, "#cc-sqn-create"), boite(page, "#cc-sqn-table")
    assert table["x"] + table["width"] <= creer["x"]
    page = ecran("#centre/escadrilles", 1366)
    creer, table = boite(page, "#cc-sqn-create"), boite(page, "#cc-sqn-table")
    assert table["y"] + table["height"] <= creer["y"]
    assert page.locator("#view-cc-escadrilles .cc-cols").evaluate("e => getComputedStyle(e).display") == "contents"
    # Aux Membres, l'ordre d'aujourd'hui : l'appel avant la recherche.
    page = ecran("#centre/membres", 1366)
    assert boite(page, "#view-cc-membres .cc-col.cote > *:visible")["y"] < boite(page, "#cc-mbr-search")["y"]


def test_membres_et_configuration_la_bonne_moitie_a_gauche(ecran):
    page = ecran("#centre/membres", 1600)
    recherche = boite(page, "#cc-mbr-search")
    cote = boite(page, "#view-cc-membres .cc-col.cote")
    assert recherche["x"] + recherche["width"] <= cote["x"]
    page = ecran("#centre/configuration", 1600)
    reglages, admins, dossiers = (boite(page, f"#cc-cfg-{nom}") for nom in ("reg", "adm", "dos"))
    assert reglages["x"] + reglages["width"] <= admins["x"]
    assert abs(dossiers["x"] - admins["x"]) <= 1 and dossiers["y"] >= admins["y"] + admins["height"] - 1


def test_sans_le_droit_de_creer_le_tableau_prend_la_feuille(ecran):
    page = ecran("#centre/escadrilles", 1920, admin=False)
    table, feuille = boite(page, "#cc-sqn-table"), boite(page, "#view-cc-escadrilles .sheet")
    assert not page.locator("#cc-sqn-create").is_visible()
    marge = table["x"] - feuille["x"]
    assert abs((feuille["x"] + feuille["width"]) - (table["x"] + table["width"]) - marge) <= 2
    # Droits sans aucun bloc à gauche : « Rôles Discord » va d'un bord à l'autre.
    page = ecran("#centre/droits", 1920, admin=False)
    bloc, colonnes = boite(page, "#blk-ref"), boite(page, "#view-cc-droits .cc-cols")
    assert abs(bloc["x"] - colonnes["x"]) <= 2 and abs(bloc["width"] - colonnes["width"]) <= 2, (bloc, colonnes)


def test_les_boutons_d_une_rangee_tiennent_sur_une_ligne(ecran):
    for largeur in (1600, 1920):
        page = ecran("#centre/escadrilles", largeur)
        boite(page, "#cc-sqn-table tbody button")
        rangees = page.evaluate("""() => [...document.querySelectorAll('#cc-sqn-table tbody tr')]
            .map(r => [...r.querySelectorAll('button')].map(b => b.offsetTop)).filter(h => h.length)""")
        assert rangees and all(len(set(hauts)) == 1 for hauts in rangees), (largeur, rangees)


def test_la_fiche_d_un_evenement_couvre_a_venir(ecran):
    page = ecran("#planif", 3427, hauteur=1290)
    page.locator("#pl-aside .pl-ev-titre").first.click()
    fiche, panneau = boite(page, "#modal-overlay .modal"), boite(page, "#pl-aside")
    for cle in ("x", "y", "width", "height"):
        assert abs(fiche[cle] - panneau[cle]) <= 2, (cle, fiche, panneau)
    assert page.locator("#modal-overlay .modal").evaluate("e => getComputedStyle(e).zoom") == "1.4"
