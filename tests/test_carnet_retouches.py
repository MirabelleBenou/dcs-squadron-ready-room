"""Lot « Les retouches du carnet » (rr-v2.0.1+27), dans un vrai navigateur.

Le très grand écran, la tête de la session, l'ordre et les photos de la fiche de vol, son filaire et sa hauteur sol, les
intercalaires du Dossier, les appareils d'une escadrille à l'accueil. Hors ligne, sur les fixtures et les lectures
factices de « L'Escadre devient un carnet » ; les noms sont inventés.
"""
from __future__ import annotations

from test_carnet_escadre import ACCUEIL, DOSSIER, ESCADRE, PC, REPONSES, SEANCE, TABLETTE_DEBOUT, TELEPHONE, VOL, _ouvre
from test_escadre_centre_acces import ecran, navigateur  # noqa: F401 -- fixtures de ce module, importées

TRES_GRAND, TABLETTE_PAYSAGE, TABLETTE_EN_LONG = (3427, 1290), (1024, 768), (1180, 820)
MISSIONS = {
    "/api/debrief/sessions": {"annee": "tout", "sessions": [{
        "id": "S1", "title": "Essai", "display_title": "Essai", "mission_date": "2026-12-12", "sim": "dcs", "squadrons": ["Alpha"],
        "n_pilots": 1, "n_named": 1, "n_anon": 0, "duration_s": 3600, "nature": "mission"}]},
    "/api/debrief/sessions/periodes": {"annees": [{"annee": "2026", "n": 1}], "sims": ["dcs"], "escadrilles": ["Alpha"],
                                       "sans_date": 0},
}


def _vol(**champs):
    return {**REPONSES, "/api/debrief/sessions/S1/flights/F1": {**VOL, **champs}}


def test_le_tres_grand_ecran_grandit_par_paliers_la_liste_sous_sa_puce(ecran):
    for largeur, echelle in ((1920, "1"), (2560, "1.1"), (3427, "1.4")):
        page = _ouvre(ecran, "accueil", (largeur, 1290)).page
        assert page.locator("#view-accueil .stage").evaluate("s => getComputedStyle(s).zoom") == echelle, largeur
        assert page.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth") <= 0, largeur
    vu = ecran("#debrief/missions", taille=TRES_GRAND, droits=["debrief.access"], reponses={**REPONSES, **MISSIONS})
    puce = vu.page.locator("#view-missions .chip.simsw .rr-lb").first
    puce.click()
    liste = vu.page.locator(".rr-liste")
    liste.wait_for()
    p, li = puce.bounding_box(), liste.bounding_box()
    assert li["y"] >= p["y"] + p["height"] - 2 and abs(li["x"] - p["x"]) <= 40 and li["x"] + li["width"] <= TRES_GRAND[0], (p, li)
    tailles = liste.locator("li").first.evaluate(
        "l => [parseFloat(getComputedStyle(l).fontSize), parseFloat(getComputedStyle(l).paddingLeft)]")
    assert tailles[0] > 14 and tailles[1] > 14, tailles


def test_la_tete_de_la_session_une_ligne_au_large_les_boutons_ensemble_a_1024(ecran):
    pleine = {**REPONSES, "/api/debrief/sessions/S1": {**SEANCE, "nature": "training", "stale_count": 3, "theatre": "Caucasus",
                                                        "can_edit": True}}
    mesures = """v => { const R = e => e.getBoundingClientRect(), m = v.querySelector('.idbar .meta');
        return {compte: R(m.querySelector('b')), bande: R(m), boutons: [...v.querySelectorAll('.idacts-bloc .btn')].map(R)}; }"""
    for taille, une_ligne in ((TRES_GRAND, True), (TABLETTE_PAYSAGE, False)):
        page = _ouvre(ecran, "session", taille, reponses=pleine, admin=True, doigt=taille[0] < 1400).page
        m = page.locator("#view-session").evaluate(mesures)
        milieux = [b["top"] + b["height"] / 2 for b in m["boutons"]]
        assert len(milieux) == 5 and max(milieux) - min(milieux) <= 1, (taille, m)
        assert abs(max(b["right"] for b in m["boutons"]) - m["bande"]["right"]) <= 2, (taille, m)
        if une_ligne:
            assert abs(m["compte"]["top"] + m["compte"]["height"] / 2 - milieux[0]) <= 6, (taille, m)
        else:
            assert min(b["top"] for b in m["boutons"]) >= m["compte"]["bottom"], (taille, m)
            assert abs(min(b["left"] for b in m["boutons"]) - m["bande"]["left"]) <= 2, (taille, m)


def test_l_ordre_des_cadres_du_vol_au_carnet_et_au_telephone(ecran):
    titres = "l => l.filter(e => e.getClientRects().length).map(e => [e.getBoundingClientRect().top, e.textContent.trim().slice(0, 6)])"
    ordre = ["Synthè", "Précis", "Bilan ", "Journa", "Menace"]
    page = _ouvre(ecran, "vol", PC).page
    pages = [[t for _, t in page.locator(f"#view-flight .page.{c} .framed > .sec").evaluate_all(titres)] for c in "gd"]
    assert pages == [ordre[:3], ordre[3:]], pages
    page = _ouvre(ecran, "vol", TELEPHONE).page
    assert [t for _, t in sorted(page.locator("#view-flight .framed > .sec").evaluate_all(titres))] == ordre
    # Des largages : le mot s'arrête à la marge de son cadre.
    largages = {**VOL["stats"], "shots_by_weapon": {"CBU-87": {"releases": 4}}}
    for taille in (PC, TABLETTE_PAYSAGE):
        page = _ouvre(ecran, "vol", taille, reponses=_vol(stats=largages)).page
        reste = page.locator("#view-flight .wpn > .wp").first.evaluate("""e => { const c = e.closest('.framed');
            return c.getBoundingClientRect().right - parseFloat(getComputedStyle(c).paddingRight)
                - parseFloat(getComputedStyle(c).borderRightWidth) - (e.getBoundingClientRect().left + e.scrollWidth); }""")
        assert reste >= -1, (taille, reste)


def test_les_photos_passent_a_gauche_a_partir_de_vingt_lignes(ecran):
    for lignes, cote, autre in ((19, "d", "g"), (20, "g", "d")):
        journal = {"phases": [{"t": 100 + 10 * i, "kind": "takeoff"} for i in range(lignes)]}
        page = _ouvre(ecran, "vol", PC, reponses=_vol(stats=journal)).page
        assert page.locator("#view-flight :is(.tlrow,.tlsub)").count() == lignes
        visibles = {c: page.locator(f"#view-flight .page.{c} .collees img").locator("visible=true").count() for c in "gd"}
        assert visibles[cote] > 0 and visibles[autre] == 0, (lignes, visibles)


def test_un_appareil_sans_dessin_ne_laisse_ni_cadre_ni_mention(ecran):
    page = _ouvre(ecran, "vol", PC).page
    assert page.locator("#view-flight .vol-plan .filaire").is_visible()
    page = _ouvre(ecran, "vol", PC, reponses=_vol(aircraft_type="A-4E-C")).page
    assert page.locator("#view-flight .vol-plan, #view-flight .filaire").count() == 0
    assert page.locator("#view-flight .vol-stats").evaluate("s => s.parentElement.querySelector('.sec') === s.previousElementSibling")


def test_sans_hauteur_sol_la_case_n_existe_pas_la_vitesse_prend_sa_place(ecran):
    cases = "l => l.map(c => [c.querySelector('.l').textContent, c.getBoundingClientRect().left, c.getBoundingClientRect().top])"
    vus = {}
    for nom, stats in (("avec", {"alt_max": 1590, "agl_max": 727, "vitesse_max": 80}), ("sans", {"alt_max": 1590, "vitesse_max": 80})):
        page = _ouvre(ecran, "vol", PC, reponses=_vol(stats=stats)).page
        vus[nom] = page.locator("#view-flight .vol-stats .stat").evaluate_all(cases)
    assert len(vus["avec"]) == 6 and len(vus["sans"]) == 5, vus
    assert vus["avec"][4][0] == "Haut. sol max" and vus["sans"][4][0] == vus["avec"][5][0], vus
    assert vus["sans"][4][1:] == vus["avec"][4][1:], vus


def test_les_intercalaires_du_dossier_leur_choix_et_la_modification_a_la_rotation(ecran):
    page = _ouvre(ecran, "dossier", PC).page
    dossier = page.locator("#view-pilotes")
    bouton = lambda nom: dossier.get_by_role("button", name=nom, exact=True)
    assert bouton("Carrière").get_attribute("aria-pressed") == "true" and dossier.locator(".onglet-org").first.is_hidden()
    bouton("Cartes DCS").click()
    deux = [dossier.locator(f".page.{c}.onglet-org .cd-insigne").count() for c in "gd"]
    assert deux == [2, 1] and dossier.locator(".page.g.onglet-org .tot").inner_text().upper() == "3 SUR 14", deux
    colonnes = dossier.locator(".page.g.onglet-org .cd-insignes").evaluate("e => getComputedStyle(e).gridTemplateColumns.split(' ').length")
    assert colonnes == 3, colonnes
    filets = dossier.locator(".onglet-org .cd-tete .sec").evaluate_all("l => l.map(e => e.getBoundingClientRect().bottom)")
    assert abs(filets[0] - filets[1]) <= 1, filets
    page.evaluate("location.hash = '#debrief/escadrilles'")
    page.locator("#view-escadrilles .cd-tab").wait_for()
    assert page.locator("#view-escadrilles [data-es-onglet][aria-pressed=true]").inner_text().upper() == "ORDRE DE BATAILLE"
    page.evaluate("location.hash = '#debrief/dossier'")
    dossier.locator(".page.g.onglet-org .cd-insigne").first.wait_for()
    assert bouton("Cartes DCS").get_attribute("aria-pressed") == "true"
    # La modification : payantes à gauche, gratuites et « Enregistrer » à droite ; un choix survit à la rotation.
    dossier.locator("[data-cd-modifier]").locator("visible=true").click()
    assert dossier.locator(".page.d.onglet-org [data-cd-enregistrer]").is_visible()
    carte = dossier.locator('[data-cd-carte="Nevada"]').locator("visible=true")
    carte.click()
    assert dossier.locator('.page.g.onglet-org [data-cd-carte="Nevada"]').get_attribute("aria-pressed") == "true"
    page.set_viewport_size({"width": TABLETTE_DEBOUT[0], "height": TABLETTE_DEBOUT[1]})
    page.wait_for_function("document.documentElement.dataset.layout === 'intermediate'")
    assert carte.get_attribute("aria-pressed") == "true" and dossier.locator(".onglet-org").first.is_hidden()
    # Rien de déclaré : « Carrière » d'abord, la sélection ouverte sous son intercalaire.
    rien = {**REPONSES, "/api/debrief/dossier": {**DOSSIER, "cartes_dcs": None, "cartes_dcs_le": None}}
    page = _ouvre(ecran, "dossier", TABLETTE_PAYSAGE, reponses=rien, doigt=True).page
    assert page.locator("#view-pilotes [data-es-onglet][aria-pressed=true]").inner_text().upper() == "CARRIÈRE"


def test_un_dossier_sans_vol_garde_ses_cartes_au_carnet(ecran):
    neuf = {**DOSSIER, "cartes_dcs": None, "cartes_dcs_le": None, "dossier": {"vols": 0}}
    for taille in (PC, TABLETTE_EN_LONG):
        page = _ouvre(ecran, "dossier", taille, reponses={**REPONSES, "/api/debrief/dossier": neuf},
                      doigt=taille == TABLETTE_EN_LONG).page
        dossier = page.locator("#view-pilotes")
        assert "carnet-ouvert" in dossier.get_attribute("class"), taille
        assert dossier.locator(".cd-dossier").locator("visible=true").count() == 1, taille
        assert dossier.locator("[data-cd-enregistrer]").locator("visible=true").count() == 1, taille
        assert dossier.locator(".intercalaires, .onglet-org").count() == 0, taille


def test_a_l_accueil_les_appareils_sur_leur_ligne_au_telephone(ecran):
    sept = ["F-14B", "F-4E-45MC", "F-5E-3", "Mirage-F1EE", "F-104G", "F-100D", "A-4E-C"]
    premiere = {**ESCADRE["squadrons"][0], "designation": "Charlie-Ouest", "callsign": "Essai", "aircraft": sept}
    sans = {**ESCADRE["squadrons"][1], "aircraft": []}
    reponses = {**REPONSES, "/api/debrief/escadre": {**ESCADRE, "squadrons": [premiere, sans] + ESCADRE["squadrons"][2:]},
                "/api/debrief/accueil": ACCUEIL}
    page = _ouvre(ecran, "accueil", TELEPHONE, reponses=reponses).page
    ligne = page.locator("#view-accueil .acc-esq").first
    m = ligne.evaluate("""l => { const R = e => e.getBoundingClientRect(), n = l.querySelector('.t2'), a = l.querySelector('.a');
        const types = [...l.querySelectorAll('.acc-ac > span')];
        return {nom: R(n), compte: R(a), appareils: R(l.querySelector('.acc-ac')), lignes: types.map(e => e.getClientRects().length),
                fin: types.map(e => e.textContent.trim()), retrait: R(types[0]).left - R(n).left}; }""")
    assert m["nom"]["height"] < 45 and m["compte"]["left"] >= m["nom"]["right"] - 1 and m["compte"]["top"] < m["nom"]["bottom"], m
    assert m["appareils"]["top"] >= m["nom"]["bottom"] - 1 and abs(m["retrait"]) <= 1, m
    assert m["lignes"] == [1] * 7 and all(x.endswith("·") for x in m["fin"][:-1]) and not m["fin"][-1].endswith("·"), m
    # Une seule forme : sans appareil aussi, le nom et le compte sur une ligne.
    nom, compte = (page.locator("#view-accueil .acc-esq").nth(1).locator(c).bounding_box() for c in (".t2", ".a"))
    assert compte["x"] >= nom["x"] + nom["width"] - 1 and abs((compte["y"] + compte["height"] / 2) - (nom["y"] + nom["height"] / 2)) <= 6, (nom, compte)
