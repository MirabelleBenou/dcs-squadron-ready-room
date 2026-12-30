"""Lot « Missions et Campagnes dans le carnet » (rr-v2.0.1+31), dans un vrai navigateur.

La liste à gauche, la fiche de la ligne choisie à droite : le geste, la lecture de la session, la suppression, les
campagnes. Hors ligne, sur les fixtures et les lectures factices de « L'Escadre devient un carnet » ; les noms sont
inventés.
"""
from __future__ import annotations

import json
import re
from types import SimpleNamespace

from app.debrief.api import _types_des_vols
from test_carnet_escadre import CAMPAGNE, PC, REPONSES, SEANCE, TABLETTE_DEBOUT, TELEPHONE, VOL
from test_escadre_centre_acces import ecran, navigateur  # noqa: F401 -- fixtures de ce module, importées

MISSIONS, CAMPAGNES = "#debrief/missions", "#debrief/campagnes"


def _ligne(ident, titre, jour):
    return {"id": ident, "title": titre, "display_title": titre, "mission_date": jour, "sim": "dcs", "squadrons": ["Alpha"],
            "n_flights": 1, "n_kills": 1, "n_pilots": 1, "n_anon": 0, "n_a_identifier": 0, "n_uploads": 1,
            "duration_s": 3600, "doc_ratio": 0.5, "nature": "mission", "serveur_fait_foi": False, "acmi_present": True,
            "campaign": None, "appareils": [{"type": "Mi-24P", "vols": 1}]}


def _seance(ident, titre, **champs):
    return {**SEANCE, "id": ident, "title": titre, "display_title": titre, "flights": [{**VOL, "session_id": ident}], **champs}


TITRES = {"S1": "Essai Un", "S2": "Essai Deux", "S3": "Essai Trois"}


def _campagne(ident, nom):
    return {**CAMPAGNE, "id": ident, "name": nom, "appareils": [{"type": "Mi-24P", "vols": 3}]}


FACTICES = {
    **REPONSES,
    "/api/debrief/sessions": {"annee": "2026", "sessions": [
        _ligne(i, t, f"2026-12-{12 - n:02d}") for n, (i, t) in enumerate(TITRES.items())]},
    "/api/debrief/sessions/periodes": {"annees": [{"annee": "2026", "n": 3}], "sims": ["dcs"], "escadrilles": ["Alpha"],
                                       "sans_date": 0},
    **{f"/api/debrief/sessions/{i}": _seance(i, t) for i, t in TITRES.items()},
    "/api/debrief/campagnes": {"campagnes": [
        {"id": i, "rang": n, "name": nom, "status": "en_cours", "map_name": "Caucasus", "sim": "dcs",
         "periode": {"debut": "2026-08-17"}, "missions": 1} for n, (i, nom) in enumerate(((9, "Operation Essai"), (10, "Operation Deux")), 1)]},
    "/api/debrief/campagnes/9": _campagne(9, "Operation Essai"),
    "/api/debrief/campagnes/10": _campagne(10, "Operation Deux"),
}


def _ouvre(ecran, adresse=MISSIONS, taille=PC, **options):
    vu = ecran(adresse, taille=taille, droits=["debrief.access"], reponses=options.pop("reponses", FACTICES), **options)
    vu.page.locator(".mis-li[data-open-session], .cmp-li").locator("visible=true").first.wait_for()
    return vu


def _lectures(vu):
    return [c.rsplit("/", 1)[1] for c in vu.demandes if c.startswith("/api/debrief/sessions/S") and c.count("/") == 4]


def _titre(page, vue="missions"):
    return page.locator(f"#view-{vue} .fiche .callsign")


def test_choisir_puis_ouvrir_au_carnet_un_toucher_sur_une_seule_page(ecran):
    page = _ouvre(ecran).page
    assert _titre(page).inner_text() == "Essai Un"   # la plus récente à l'arrivée
    page.locator("#view-missions .fiche .framed").first.wait_for()
    assert page.locator('[data-fiche-ouvre="carte"]').count() == 0   # lue, sans théâtre : pas de carte
    page.locator(".mis-li").nth(1).locator(".mis-j").click()
    assert _titre(page).inner_text() == "Essai Deux" and page.url.endswith("missions")
    page.locator(".mis-li").nth(1).locator(".mis-j").click()
    page.wait_for_url("**#debrief/session/S2")
    for taille in (TABLETTE_DEBOUT, TELEPHONE):
        vu = _ouvre(ecran, taille=taille)
        assert vu.page.locator("#view-missions .page.d").locator("visible=true").count() == 0 and _lectures(vu) == []
        vu.page.locator(".mis-li").nth(2).locator(".mis-j").click()
        vu.page.wait_for_url("**#debrief/session/S3")


def test_entree_choisit_puis_ouvre_et_le_focus_reste(ecran):
    page = _ouvre(ecran).page
    lien = page.locator(".mis-li").nth(2).locator(".mis-t a")
    lien.focus()
    lien.press("Enter")
    assert _titre(page).inner_text() == "Essai Trois" and page.url.endswith("missions")
    assert lien.get_attribute("aria-current") == "true" and lien.evaluate("a => a === document.activeElement")
    lien.press("Enter")
    page.wait_for_url("**#debrief/session/S3")


def test_une_lecture_par_choix_la_derniere_demandee_l_emporte(ecran):
    vu = _ouvre(ecran, admin=True)
    page = vu.page
    page.locator("#view-missions .fiche .framed").first.wait_for()
    assert _lectures(vu) == ["S1"]
    retenue = []
    page.route("**/api/debrief/sessions/S2", lambda route: retenue.append(route))
    page.locator(".mis-li").nth(1).locator(".mis-j").click()
    corbeille = page.locator("#view-missions .fiche [data-delete-session]")
    assert corbeille.is_disabled()   # la session se lit encore
    page.locator(".mis-li").nth(2).locator(".mis-j").click()
    page.locator("#view-missions .fiche .framed").first.wait_for()
    assert corbeille.is_enabled()
    assert len(retenue) == 1
    retenue[0].fulfill(status=200, content_type="application/json", body=json.dumps(FACTICES["/api/debrief/sessions/S2"]))
    page.wait_for_timeout(300)
    assert _titre(page).inner_text() == "Essai Trois" and _lectures(vu) == ["S1", "S3"]
    # Une panne garde la tête de la fiche ; la relecture réussie au retour d'un autre écran l'efface.
    panne = lambda route: route.fulfill(status=500, content_type="application/json", body="{}")
    page.locator(".mis-li").nth(0).locator(".mis-j").click()
    page.locator("#view-missions .fiche .framed").first.wait_for()
    page.route("**/api/debrief/sessions/S1", panne)
    page.evaluate("location.hash = '#debrief'")
    page.locator("#view-accueil .framed").first.wait_for()
    page.evaluate("location.hash = '#debrief/missions'")
    page.locator("#view-missions .fiche [data-fiche-retry]").wait_for()
    assert _titre(page).inner_text() == "Essai Un"
    page.unroute("**/api/debrief/sessions/S1", panne)
    page.evaluate("location.hash = '#debrief'")
    page.locator("#view-accueil .framed").first.wait_for()
    page.evaluate("location.hash = '#debrief/missions'")
    page.locator("#view-missions .fiche .framed").first.wait_for()
    assert page.locator("#view-missions .fiche [data-fiche-retry]").count() == 0
    # La tablette tournée : une seule page ne lit rien ; le carnet qui s'ouvre lit une fois ; ouvert, il ne relit pas.
    vu = _ouvre(ecran, taille=TABLETTE_DEBOUT)
    page = vu.page
    assert _lectures(vu) == []
    page.set_viewport_size({"width": 1180, "height": 820})
    page.locator("#view-missions .fiche .framed").first.wait_for()
    page.set_viewport_size({"width": 1700, "height": 1000})
    page.wait_for_function("document.documentElement.dataset.layout === 'wide'")
    page.wait_for_timeout(300)
    assert _lectures(vu) == ["S1"]


def test_la_corbeille_quitte_la_liste_et_reste_aux_administrateurs(ecran):
    reponses = {**FACTICES, "/api/debrief/sessions/S1": _seance("S1", "Essai Un", can_edit=True)}
    for admin in (True, False):
        page = _ouvre(ecran, admin=admin, reponses=reponses).page
        page.locator("#view-missions .fiche .framed").first.wait_for()
        assert page.locator(".mis-li [data-delete-session]").count() == 0
        assert page.locator("#view-missions .fiche [data-delete-session]").count() == int(admin)
        page.locator('[data-fiche-ouvre="session"]').click()
        page.locator("#view-session [data-toggle-session-edit]").click()
        page.locator("#view-session [data-save-session-edit]").wait_for()
        assert page.locator("#view-session [data-delete-session]").count() == int(admin)
    # Jusqu'au bout, depuis « Modifier » : la mission quitte la liste et ne se redemande pas.
    vu = _ouvre(ecran, admin=True, reponses=reponses)
    page = vu.page
    supprimee, redemandes = [], []

    def liste(route):
        restantes = [s for s in FACTICES["/api/debrief/sessions"]["sessions"] if not (supprimee and s["id"] == "S1")]
        route.fulfill(status=200, content_type="application/json", body=json.dumps({"annee": "2026", "sessions": restantes}))

    def seance(route):
        if route.request.method == "DELETE":
            supprimee.append(True)
        elif supprimee:
            redemandes.append(True)
            return route.fulfill(status=404, content_type="application/json", body="{}")
        route.fulfill(status=200, content_type="application/json", body=json.dumps(reponses["/api/debrief/sessions/S1"]))

    page.route(re.compile(r"/api/debrief/sessions(\?[^/]*)?$"), liste)
    page.route("**/api/debrief/sessions/S1", seance)
    page.locator("#view-missions .fiche .framed").first.wait_for()
    page.locator('[data-fiche-ouvre="session"]').click()
    page.locator("#view-session [data-toggle-session-edit]").click()
    page.locator("#view-session [data-delete-session]").click()
    page.locator('#view-session .rr-confirm [data-rr="ok"]').click()
    page.wait_for_url("**#debrief/missions")
    page.wait_for_function("document.querySelectorAll('#view-missions .mis-li[data-open-session]').length === 2")
    page.locator("#view-missions .fiche .framed").first.wait_for()
    assert supprimee and redemandes == [] and _titre(page).inner_text() == "Essai Deux"
    page.go_forward()   # « Suivant » : la session supprimée se redemande, elle ne revient pas de la mémoire
    page.wait_for_timeout(1000)
    assert redemandes == [True] and page.url.endswith("#debrief/missions")   # refusée : retour à Missions


def test_campagnes_choisir_puis_ouvrir(ecran):
    vu = _ouvre(ecran, CAMPAGNES)
    page = vu.page
    assert _titre(page, "campagnes").inner_text() == "Operation Essai"
    deuxieme = page.locator("#view-campagnes .cmp-li").nth(1)
    assert deuxieme.get_attribute("href") == "#debrief/campagne/10"
    deuxieme.click(modifiers=["Control"])   # au navigateur : ni choix ni départ
    assert _titre(page, "campagnes").inner_text() == "Operation Essai" and page.url.endswith("campagnes")
    deuxieme.click()
    page.locator("#view-campagnes .fiche .framed").first.wait_for()
    assert _titre(page, "campagnes").inner_text() == "Operation Deux" and page.url.endswith("campagnes")
    assert deuxieme.get_attribute("aria-current") == "true"
    deuxieme.click()
    page.wait_for_url("**#debrief/campagne/10")
    seule = _ouvre(ecran, CAMPAGNES, taille=TELEPHONE)
    assert seule.page.locator("#view-campagnes .fiche").locator("visible=true").count() == 0
    seule.page.locator("#view-campagnes .cmp-li").nth(1).click()
    seule.page.wait_for_url("**#debrief/campagne/10")


def test_les_types_des_vols_du_plus_de_vols_au_moins_puis_par_nom():
    vols = [SimpleNamespace(aircraft_type=t) for t in ("Mi-8MT", "Mi-24P", None, "A-10A", "Mi-24P", "")]
    assert _types_des_vols(vols) == [{"type": "Mi-24P", "vols": 2}, {"type": "A-10A", "vols": 1}, {"type": "Mi-8MT", "vols": 1}]
    assert _types_des_vols([]) == []
