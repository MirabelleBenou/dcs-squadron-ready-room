"""Lot « Le F-104, et une liste d'appareils toujours alignée » (rr-v2.0.1+30).

Le F-104G est au référentiel des types ; une liste d'appareils garde la place vide de celui qui n'a pas de dessin ; le nom
d'une escadrille ne se coupe pas à son tiret. Navigateur hors ligne, mêmes fixtures que « L'Escadre devient un carnet » ;
les noms sont inventés.
"""
from __future__ import annotations

from app.debrief.categorize import categorize
from test_carnet_escadre import ESCADRE, PC, REPONSES, TELEPHONE, DOSSIER, FICHE, _ouvre
from test_escadre_centre_acces import ecran, navigateur  # noqa: F401 -- fixtures de ce module, importées


def test_le_f_104g_est_un_avion():
    assert categorize("F-104G") == ("F-104G", "Avion", "object_db")


def _liste(ecran, nom, taille, types):
    """Les lignes des appareils servis : [abscisse du nom, place vide visible, place vide dans la page]."""
    appareils = [{"type": t, "missions": 2, "heures": 1.5} for t in types]
    reponses = {**REPONSES, "/api/debrief/membres/P1": {**FICHE, "appareils": appareils},
                "/api/debrief/dossier": {**DOSSIER, "appareils": appareils}}
    page = _ouvre(ecran, nom, taille, reponses=reponses).page
    mount = {"membre": "#membre-mount", "dossier": "#pilotes-mount"}[nom]
    lignes = page.locator(f"{mount} .li").filter(has_text="msn")
    assert lignes.count() == len(types)
    return lignes.evaluate_all("""l => l.map(e => { const vide = e.querySelector('.ic.sans-dessin');
        return [Math.round(e.querySelector('.t2').getBoundingClientRect().left), !!vide && vide.getClientRects().length > 0, !!vide]; })""")


def test_une_liste_melee_garde_la_place_vide_au_pc_pas_au_telephone(ecran):
    for nom in ("membre", "dossier"):
        melee = _liste(ecran, nom, PC, ["Mi-24P", "A-4E-C", "F-104G"])
        assert [v[1] for v in melee] == [False, True, False] and len({v[0] for v in melee}) == 1, (nom, melee)
        assert [v[1] for v in _liste(ecran, nom, TELEPHONE, ["Mi-24P", "A-4E-C", "F-104G"])] == [False] * 3, nom
        assert [v[2] for v in _liste(ecran, nom, PC, ["A-4E-C", "Un-Mod"])] == [False, False], nom


def test_le_nom_d_une_escadrille_ne_se_coupe_pas_a_son_tiret(ecran):
    # Deux appareils dessinés et un troisième sans dessin : sa liste prend la place qui faisait couper le nom.
    premiere = {**ESCADRE["squadrons"][0], "designation": "CHARLIE-33", "aircraft": ["Mi-24P", "F-104", "A-4E-C"]}
    reponses = {**REPONSES, "/api/debrief/escadre": {**ESCADRE, "squadrons": [premiere] + ESCADRE["squadrons"][1:]}}
    page = _ouvre(ecran, "escadrilles", (1157, 640), reponses=reponses).page
    nom = page.locator("#view-escadrilles .es-ob .es-tag").first
    assert nom.inner_text() == "CHARLIE-33" and page.locator("#view-escadrilles .es-ob").first.locator(".es-sil").count() == 2
    assert nom.evaluate("""e => { const r = document.createRange(); r.selectNodeContents(e);
        return new Set([...r.getClientRects()].map(q => Math.round(q.top))).size; }""") == 1
