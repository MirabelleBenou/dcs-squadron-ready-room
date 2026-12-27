"""Lot « Les appareils de la session » (rr-v2.0.1+29), dans un vrai navigateur.

Le cadre « Appareils engagés » d'une session : un filaire par dessin, ses vols, les types sans dessin, sa place selon le
palier. Hors ligne, sur les fixtures et les lectures factices de « L'Escadre devient un carnet » ; les noms sont inventés.
"""
from __future__ import annotations

from test_carnet_escadre import PC, REPONSES, SEANCE, TABLETTE_DEBOUT, TELEPHONE, VOL, _ouvre
from test_escadre_centre_acces import ecran, navigateur  # noqa: F401 -- fixtures de ce module, importées

TABLETTE_PAYSAGE = (1024, 768)


def _seance(types, pilotes=None, foi=True):
    """Un vol par type, dans l'ordre d'entrée en jeu ; `pilotes` indicatifs distincts (un par vol sans lui)."""
    vols = [{**VOL, "id": f"F{i}", "object_id": f"o{i}", "aircraft_type": t, "t_start": 100.0 + i,
             "pilote_profile_id": None, "pilote_nom": None, "pilot_callsign": f"Essai {i % (pilotes or len(types))}"}
            for i, t in enumerate(types)]
    return {**REPONSES, "/api/debrief/sessions/S1": {**SEANCE, "flights": vols, "serveur_fait_foi": foi}}


def _cadre(page):
    return page.locator("#view-session .ses-ac").locator("visible=true")


def test_un_dessin_par_silhouette_du_plus_de_vols_au_moins(ecran):
    types = ["F-16C_50", "Mi-24P", "Mirage-F1EE", "Mi-24P", "Mirage-F1CE", "Mi-24P", "A-10A"]
    cadre = _cadre(_ouvre(ecran, "session", PC, reponses=_seance(types)).page)
    assert cadre.locator("figcaption").all_text_contents() == [
        "Mi-24P 3 vols", "Mirage-F1EE / Mirage-F1CE 2 vols", "F-16C_50 1 vol", "A-10A 1 vol"]
    dessins = cadre.locator(".filaire").evaluate_all("l => l.map(e => e.className.replace('filaire ', ''))")
    assert dessins == ["ac-mi24", "ac-f1", "ac-f16", "ac-a10"], dessins
    assert cadre.locator(".ses-ac-aussi").count() == 0
    # Un même libellé au référentiel ne s'écrit qu'une fois, avec ou sans dessin ; les vols s'additionnent.
    libelles = {"types": {"Mirage-F1EE": "Mirage F1", "Mirage-F1CE": "Mirage F1", "Essai-A": "Essai", "Essai-B": "Essai"},
                "armes": {}}
    reponses = {**_seance(["Mirage-F1EE", "Mirage-F1CE", "Essai-A", "Mirage-F1CE", "Essai-B"]),
                "/api/referentiels/libelles": libelles}
    cadre = _cadre(_ouvre(ecran, "session", PC, reponses=reponses).page)
    assert cadre.locator("figcaption").all_text_contents() == ["Mirage F1 3 vols"]
    assert cadre.locator(".ses-ac-aussi").text_content() == "Aussi : Essai 2 vols"


def test_un_type_sans_dessin_se_lit_dessous_et_aucun_dessin_ne_laisse_pas_de_cadre(ecran):
    cadre = _cadre(_ouvre(ecran, "session", PC, reponses=_seance(["F-104G", "Mi-24P"])).page)
    assert cadre.locator("figcaption").all_text_contents() == ["Mi-24P 1 vol"]
    assert cadre.locator(".ses-ac-aussi").text_content() == "Aussi : F-104G 1 vol"
    page = _ouvre(ecran, "session", PC, reponses=_seance(["F-104G", "F-104G"])).page
    assert page.locator("#view-session .ses-ac").count() == 0


def test_la_place_du_cadre_selon_les_pilotes_et_le_journal_du_serveur(ecran):
    cas = [(TABLETTE_DEBOUT, 11, False, "g"),
           (TABLETTE_PAYSAGE, 4, True, "g"), (TABLETTE_PAYSAGE, 5, True, "d"), (TABLETTE_PAYSAGE, 1, False, "d"),
           (PC, 10, True, "g"), (PC, 11, True, "d"), (PC, 1, False, "d")]
    for taille, pilotes, foi, attendu in cas:
        # Douze vols : les pilotes se comptent comme au roster, pas les vols.
        page = _ouvre(ecran, "session", taille, reponses=_seance(["Mi-24P"] * 12, pilotes, foi)).page
        cadre = _cadre(page)
        assert cadre.count() == 1, (taille, pilotes, foi)
        vu = cadre.evaluate("e => e.closest('.page').classList.contains('g') ? 'g' : 'd'")
        assert vu == attendu, (taille, pilotes, foi, vu)
        if taille != TABLETTE_DEBOUT:
            marge = page.evaluate("""() => getComputedStyle([...document.querySelector('#view-session .page.d').children]
                .find(e => e.getClientRects().length)).marginTop""")
            assert marge == "0px", (taille, pilotes, foi, marge)


def test_rien_au_telephone(ecran):
    page = _ouvre(ecran, "session", TELEPHONE, reponses=_seance(["Mi-24P", "F-104G"])).page
    assert page.locator("#view-session .ses-ac").count() == 2 and _cadre(page).count() == 0
