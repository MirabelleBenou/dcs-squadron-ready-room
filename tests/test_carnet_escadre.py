"""Lot « L'Escadre devient un carnet » (rr-v2.0.1+26), dans un vrai navigateur.

Deux pages face à face au palier large, une seule dans la même couverture sur une tablette tenue debout, rien de changé au
téléphone. Hors ligne, mêmes fixtures de navigateur que « L'Escadre, le Centre et l'accueil » ; les noms sont inventés.
"""
from __future__ import annotations

import pytest

from test_escadre_centre_acces import ecran, navigateur  # noqa: F401 -- fixtures de ce module, importées

PC, TABLETTE_PAYSAGE, TABLETTE_DEBOUT, TELEPHONE = (1920, 1080), (1024, 768), (800, 1180), (390, 844)
CARTES = ["Syria", "Caucasus", "Germany (Cold War)"]


def _membre(ident, nom, role=None, cartes=CARTES):
    return {"id": ident, "name": nom, "role": role, "avatar_hash": None, "cartes_dcs": cartes}


def _escadrille(ident, nom, membres, statut="actif"):
    return {"id": ident, "designation": nom, "full_name": None, "callsign": None, "status": statut, "reserve": False,
            "aircraft": ["Mi-24P"], "members": membres, "crest_sha": None,
            "activite": {"missions": 2, "heures_jour": 2.0, "heures_nuit": 0.5, "sorties": 5, "pilotes": 3},
            "bilan": {"kills_by_category": [{"category": "tank", "count": 4}], "n_kills_validated": 4, "n_fratricides": 0}}


ESCADRE = {
    "wing": {"designation": "Ready Room"}, "activity": {"hours": 3, "missions": 2, "campaigns": 1},
    "squadrons": [_escadrille(1, "Alpha", [_membre("P1", "MistyHeron0042", "leader"), _membre("P2", "Nomad", "deputy"),
                                           _membre("P3", "Kestrel")]),
                  _escadrille(2, "Bravo", [_membre("P4", "Osprey", "leader"), _membre("P5", "Merlin", cartes=None)]),
                  _escadrille(3, "Charlie", [_membre("P6", "Harrier")]),
                  _escadrille(4, "Delta", [], "sommeil")],
    "free_agents": [_membre("P7", "Falcon")],
}
BILAN = {"kills_by_category": [{"category": "tank", "count": 12}, {"category": "helicopter", "count": 3}],
         "n_kills_validated": 15, "n_fratricides": 0}
ACCUEIL = {"campagnes": [{"id": 9, "name": "Operation Essai", "sim": "dcs", "missions": 2}],
           "missions": [{"session_id": "S1", "date": "2026-12-12", "duree_s": 3600, "pilotes": 4, "titre": "Essai"}],
           "destructions": {**BILAN, "jours": 30}}
PARTICIPATION = {"missions": 2, "heures_jour": 2.0, "heures_nuit": 0.5, "appareils": 1, "depuis": "2026-08-17"}
FICHE = {"id": "P1", "name": "Heron", "avatar_hash": None, "wing": "Ready Room", "archived_at": None,
         "squadrons": [{"id": 1, "designation": "Alpha", "crest_sha": None}], "participation": PARTICIPATION,
         "appareils": [{"type": "Mi-24P", "missions": 2, "heures": 2.5}],
         "campagnes": [{"id": 9, "name": "Operation Essai", "rang": 1}], "cartes_dcs": CARTES, "comptes_dcs": None}
ARMES = [{"arme": "9M114", "tirs": 12, "touches": 9, "cibles_touchees": 5, "detruites": 4}]
DOSSIER = {**FICHE, "cartes_dcs_le": "2026-12-01T10:00:00+00:00", "dossier": {
    "vols": 2, "vols_fiables": 2, "victoires": {"air": 0, "sol": 8}, "pertes": {"appareils": 1, "ejections": 0},
    "ratio": 8.0, "bilan": BILAN, "precision": ARMES, "canon": [], "familles": {},
    "menaces": [{"type": "BMP-1", "engagements": 2, "touche": 1, "abattu": 1}], "par_appareil": {},
    "carnet_total": 2,
    "carnet": [{"flight_id": "F1", "session_id": "S1", "date": "2026-12-12", "titre": "Essai", "appareil": "Mi-24P",
                "duree_s": 3480, "victoires": 4, "stats": {}, "campagne": None, "siege": None},
               {"flight_id": "F2", "session_id": "S1", "date": "2026-08-17", "appareil": "Mi-24P", "duree_s": 600,
                "titre": "Un titre de mission assez long pour passer à la ligne dans le carnet de vol du Dossier",
                "victoires": 0, "stats": {}, "campagne": None, "siege": None}]}}
JOURNAL = {"phases": [{"t": 100, "kind": "takeoff"}],
           "kills": [{"t": 300, "target_unit_type": "T-72B", "target_coalition": "1", "weapon": "9M114"}],
           "threat_log": [{"t": 200, "gravite": "vise", "initiator_object_id": "x", "initiator_unit_type": "BMP-1",
                           "weapon": "PG-15"}],
           "bursts": [{"t": 250, "weapon": "9M114", "shots": 2}], "shots_by_weapon": {"9M114": {"shots": 4, "hits": 3}}}
VOL = {"id": "F1", "session_id": "S1", "object_id": "o1", "aircraft_type": "Mi-24P", "coalition": "2",
       "pilote_profile_id": "P1", "pilot_callsign": "Heron", "pilote_nom": "Heron", "identity_state": "nomme",
       "identity_source": "acmi", "t_start": 100.0, "t_end": 700.0, "stats": JOURNAL, "crest": None, "periode": None,
       "periode_corrigee": False, "equipage": [], "multiplace": False, "periode_modifiable": False,
       "pistes_impacts": [], "efficacite": [], "atterrissages": 0,
       "kills_by_category": [{"category": "tank", "count": 1}], "n_kills_validated": 1, "n_fratricides": 0}
SEANCE = {"id": "S1", "title": "Essai", "display_title": "Essai", "display_name": None, "wing_note": None,
          "campaign": None, "nature": "mission", "can_edit": False, "stats_stale": False, "a_verifier": False,
          "stale_count": 0, "mission_date": "2026-12-12", "reference_time": None, "horloge_mission_s": None, "jeu": None,
          "duration_s": 3600, "theatre": None, "pistes_impacts": [], "acmi_present": True, "serveur_fait_foi": False,
          "sim": "dcs", "n_named": 1, "n_anon": 0, "n_pilots": 1, "n_a_identifier": 0, "doc_ratio": 0.5,
          "uploads": [], "flights": [VOL], "graveyard": [], **BILAN}
CAMPAGNE = {"id": 9, "rang": 1, "name": "Operation Essai", "status": "en_cours", "map_name": "Caucasus", "sim": "dcs",
            "periode": {"debut": "2026-08-17"}, "description": "", "activite": {"missions": 1, "sorties": 3, "heures": 1.4, "pilotes": 2},
            "missions": [{"session_id": "S1", "date": "2026-12-12", "titre": "Essai", "vols": 3}],
            "participants": [{"id": "P1", "name": "Heron", "escadrille": "Alpha", "missions": 1}], "bilan": BILAN}
REPONSES = {"/api/debrief/escadre": ESCADRE, "/api/debrief/accueil": ACCUEIL, "/api/debrief/dossier": DOSSIER,
            "/api/debrief/sessions/S1": SEANCE, "/api/debrief/sessions/S1/flights/F1": VOL,
            "/api/debrief/membres/P1": FICHE, "/api/debrief/campagnes/9": CAMPAGNE}
# Les huit écrans à deux pages, et le bloc qui dit que leur donnée est là.
ECRANS = {"accueil": "#debrief", "dossier": "#debrief/dossier", "session": "#debrief/session/S1",
          "vol": "#debrief/vol/S1/F1", "escadrilles": "#debrief/escadrilles", "escadrille": "#debrief/escadrille/1",
          "membre": "#debrief/membre/P1", "campagne": "#debrief/campagne/9"}

MESURES = r"""() => {
  const v = [...document.querySelectorAll('.view:not(.hidden)')].find(e => e.getClientRects().length);
  const vu = e => e.getClientRects().length > 0, R = e => e.getBoundingClientRect();
  const pages = [...v.querySelectorAll('.page')].filter(vu), tete = v.querySelector('.cartouche'), courant = v.querySelector('.courant');
  const textes = [];
  pages.forEach(p => { const w = document.createTreeWalker(p, NodeFilter.SHOW_TEXT);
    while(w.nextNode()){ const e = w.currentNode.parentElement; if(!w.currentNode.textContent.trim() || !vu(e) || e.closest('[aria-hidden=true],svg')) continue;
      const r = document.createRange(); r.selectNodeContents(w.currentNode); [...r.getClientRects()].forEach(q => textes.push(q)); } });
  v.querySelectorAll('.courant > *').forEach(e => { if(vu(e)) textes.push(R(e)); });   // sa boîte : un nom coupé par « … » s'y arrête
  const recouverts = [...v.querySelectorAll('.collees img, .pil-id img, .sheet > .rr-crest')].filter(vu).filter(i => { const r = R(i);
    return textes.some(q => q.left < r.right - 3 && q.right > r.left + 3 && q.top < r.bottom - 3 && q.bottom > r.top + 3); }).length;
  return {ouvert: pages.length >= 2 && R(pages[0]).right <= R(pages[1]).left, boites: pages.length,
          filets: courant && vu(courant) ? Math.abs(R(tete).bottom - R(courant).bottom) : null, recouverts,
          defile: document.documentElement.scrollWidth - document.documentElement.clientWidth};
}"""

NOM_32 = "Heron-des-Grandes-Marees-du-Nord"
assert len(NOM_32) == 32
# Un écusson posé à la main : la suite n'en sert pas l'image.
ECUSSON = """async () => { const c = document.querySelector('#flight-crest'); c.hidden = false;
  c.innerHTML = '<img alt="" src="data:image/svg+xml,<svg xmlns=%22http://www.w3.org/2000/svg%22 width=%22300%22 height=%22340%22><rect width=%22300%22 height=%22340%22/></svg>">';
  await c.querySelector('img').decode(); }"""


def _ouvre(ecran, nom, taille, reponses=REPONSES, **options):
    vu = ecran(ECRANS[nom], taille=taille, droits=["debrief.access"], reponses=reponses, **options)
    vu.page.wait_for_function("""() => [...document.querySelectorAll('.view:not(.hidden)')].some(v =>
        v.getClientRects().length && v.querySelector('.body .framed') && !v.querySelector('[aria-busy], .body .bar'))""")
    return vu


def _repos(vu):
    """Attend que la page ne demande plus rien."""
    lus = -1
    while lus != len(vu.demandes):
        lus = len(vu.demandes)
        vu.page.wait_for_timeout(500)


@pytest.mark.parametrize("taille", [PC, TABLETTE_PAYSAGE], ids=["1920", "1024"])
def test_le_carnet_s_ouvre_les_filets_a_la_meme_hauteur(ecran, taille):
    for nom in ECRANS:
        page = _ouvre(ecran, nom, taille, doigt=taille == TABLETTE_PAYSAGE).page
        m = page.evaluate(MESURES)
        assert m["ouvert"] and m["filets"] is not None and m["filets"] <= 1 and m["defile"] <= 0, (nom, m)


def test_une_page_a_800_px_aucune_au_telephone(ecran):
    for nom in ECRANS:
        debout = _ouvre(ecran, nom, TABLETTE_DEBOUT).page
        feuille = debout.locator(".view:not(.hidden) .stage > .sheet").locator("visible=true")
        assert feuille.evaluate("s => getComputedStyle(s).borderTopWidth") == "12px", nom
        assert debout.evaluate(MESURES)["boites"] == 0, nom
        telephone = _ouvre(ecran, nom, TELEPHONE).page
        assert telephone.evaluate(MESURES)["boites"] == 0, nom
        assert telephone.locator(".courant, .intercalaires, .collees").locator("visible=true").count() == 0, nom


def test_aucune_photo_ni_ecusson_sur_un_texte(ecran):
    for taille in (PC, TABLETTE_PAYSAGE):
        for nom in ("accueil", "dossier", "session", "vol", "campagne"):
            page = _ouvre(ecran, nom, taille).page
            assert page.locator(".view:not(.hidden) .collees img, .view:not(.hidden) .pil-id img").locator("visible=true").count(), nom
            assert page.evaluate(MESURES)["recouverts"] == 0, (nom, taille)
        # L'écusson du vol : dans l'en-tête de la page droite, jamais à cheval sur le pli ni étiré sur la hauteur.
        long = {**REPONSES, "/api/debrief/sessions/S1/flights/F1": {**VOL, "pilote_nom": NOM_32, "pilot_callsign": NOM_32}}
        page = _ouvre(ecran, "vol", taille, reponses=long).page
        assert page.locator("#view-flight .courant b").inner_text() == NOM_32
        page.evaluate(ECUSSON)
        boite = page.evaluate("""() => { const R = s => document.querySelector('#view-flight ' + s).getBoundingClientRect();
            const c = R('.sheet > .rr-crest > img'), t = R('.courant');
            return {large: document.querySelector('#flight-crest img').offsetWidth, gauche: c.left - t.left, droite: t.right - c.right,
                    bas: c.bottom - t.bottom}; }""")
        assert 0 < boite["large"] <= 92 and boite["gauche"] >= 0 and boite["droite"] >= 0 and boite["bas"] <= 8, (boite, taille)
        assert page.evaluate(MESURES)["recouverts"] == 0, taille


def test_les_barres_et_le_texte_du_journal_sont_alignes(ecran):
    for taille in (PC, TABLETTE_PAYSAGE):
        page = _ouvre(ecran, "vol", taille).page
        abscisses = page.evaluate("""() => { const X = (s, c) => [...new Set([...document.querySelectorAll('#view-flight ' + s)]
            .map(e => Math.round(e.getBoundingClientRect()[c])))];
            return {etiquettes: X('.tlrow > .tg', 'left'), textes: X('.tlrow > .tx', 'left'), lignes: document.querySelectorAll('#view-flight .tlrow').length,
                    debuts: X('.page.d :is(.bcat,.wpn) > .tk', 'left'), fins: X('.page.d :is(.bcat,.wpn) > .tk', 'right'),
                    barres: document.querySelectorAll('#view-flight .page.d :is(.bcat,.wpn) > .tk').length}; }""")
        assert abscisses["lignes"] >= 3 and abscisses["barres"] >= 2
        assert [len(abscisses[c]) for c in ("etiquettes", "textes", "debuts", "fins")] == [1, 1, 1, 1], abscisses
        # Une page sans arme : pas de colonne vide entre la barre et son total.
        page = _ouvre(ecran, "session", taille).page
        ecarts = page.evaluate("""() => [...document.querySelectorAll('#view-session .page.d .bcat')].map(l =>
            Math.round(l.querySelector('.v').getBoundingClientRect().left - l.querySelector('.tk').getBoundingClientRect().right))""")
        assert len(ecarts) == 2 and max(ecarts) <= 12, ecarts


def test_les_intercalaires_a_la_souris_au_clavier_et_le_choix_garde(ecran):
    for taille in (TABLETTE_PAYSAGE, PC):
        page = _ouvre(ecran, "escadrilles", taille).page
        groupe = page.get_by_role("group", name="Pages du carnet")
        ordre, org = groupe.get_by_role("button", name="Ordre de bataille"), groupe.get_by_role("button", name="Organigramme")
        assert ordre.get_attribute("aria-pressed") == "true" and page.locator("#view-escadrilles .cd-tab").is_visible()
        for b in (ordre, org):
            boite = b.bounding_box()
            assert boite["width"] >= 44 and boite["x"] >= 0 and boite["x"] + boite["width"] <= taille[0], boite
        droite = page.locator("#view-escadrilles .framed").locator("visible=true").evaluate_all(
            "l => Math.max(...l.map(e => e.getBoundingClientRect().right))")
        assert droite <= ordre.bounding_box()["x"]
        org.click()
        assert org.get_attribute("aria-pressed") == "true" and page.locator("#view-escadrilles .cd-tab").is_hidden()
        traits = page.locator("#view-escadrilles .og-demi .og-rail").evaluate_all("l => l.map(e => e.getBoundingClientRect().top)")
        assert len(traits) == 2 and abs(traits[0] - traits[1]) <= 1, traits
        chefs = page.locator("#view-escadrilles .og-demi .og-col").first.locator(".og-head .og-pil").evaluate_all(
            "l => l.map(e => { const r = e.getBoundingClientRect(), n = e.querySelector('.og-cs'); return [r.left, r.width, r.top, n.scrollWidth - n.clientWidth]; })")
        assert len(chefs) == 2 and chefs[0][:2] == chefs[1][:2] and chefs[1][2] > chefs[0][2], chefs
        assert max(c[3] for c in chefs) <= 0, chefs
        page.evaluate("location.hash = '#debrief'")
        page.locator("#view-accueil .framed").first.wait_for()
        page.evaluate("location.hash = '#debrief/escadrilles'")
        page.locator("#view-escadrilles .og-demi").first.wait_for()
        ordre.press("Enter")
        assert ordre.get_attribute("aria-pressed") == "true" and page.locator("#view-escadrilles .cd-tab").is_visible()


def test_la_tablette_pivote_sans_rien_relire(ecran):
    vu = _ouvre(ecran, "session", (1180, 820), doigt=True)
    page = vu.page
    assert page.evaluate(MESURES)["ouvert"]
    _repos(vu)
    lus = list(vu.demandes)
    page.evaluate("document.querySelector('#session-mount .framed').dataset.marque = '1'")
    page.set_viewport_size({"width": 820, "height": 1180})
    page.wait_for_function("document.documentElement.dataset.layout === 'intermediate'")
    assert page.evaluate(MESURES)["boites"] == 0
    page.set_viewport_size({"width": 1180, "height": 820})
    page.wait_for_function("document.documentElement.dataset.layout === 'large'")
    _repos(vu)
    assert page.evaluate(MESURES)["ouvert"] and vu.demandes == lus
    assert page.evaluate("document.querySelector('#session-mount .framed').dataset.marque") == "1"


def test_le_tableau_des_cartes_tient_dans_sa_page(ecran):
    for taille in (TABLETTE_PAYSAGE, (1366, 1024), PC):
        page = _ouvre(ecran, "escadrilles", taille).page
        page.locator("#view-escadrilles [data-cd-sq]").first.press("Enter")
        defile = page.locator("#view-escadrilles .cd-defile")
        assert defile.evaluate("d => d.scrollWidth - d.clientWidth") <= 0, taille
        assert page.get_by_role("columnheader", name="Germany (Cold War)").count() == 1
        assert page.locator("#view-escadrilles .cd-pil th").first.evaluate("e => getComputedStyle(e).paddingLeft") == "16px"


def test_dans_une_page_rien_ne_change_de_place(ecran):
    # Une colonne « précision, destructions » bien plus haute que « menaces » : les cadres gardent leur ordre.
    armes = {f"Arme {i:02d}": {"shots": 4, "hits": 3} for i in range(14)}
    charge = {**REPONSES, "/api/debrief/sessions/S1/flights/F1": {**VOL, "stats": {**JOURNAL, "shots_by_weapon": armes}}}
    for taille in (PC, TABLETTE_PAYSAGE):
        page = _ouvre(ecran, "vol", taille, reponses=charge).page
        titres = page.locator("#view-flight .page.d .framed > .sec").all_text_contents()
        assert [t.strip()[:6] for t in titres] == ["Précis", "Bilan ", "Menace"], titres
        colonnes = page.locator("#view-flight .page.d .duo").evaluate(
            "d => [d.children[0].getBoundingClientRect().height, d.children[1].getBoundingClientRect().height, d.children[0].children.length]")
        assert colonnes[0] > 2 * colonnes[1] and colonnes[2] == 2, colonnes
        assert page.locator("#view-flight .page.d .duo > :nth-child(2)").evaluate("e => e.classList.contains('framed')")
    # La tête de la session avec tous ses boutons : un seul bloc, sur une rangée, sous le titre.
    pleine = {**REPONSES, "/api/debrief/sessions/S1": {**SEANCE, "nature": "training", "stale_count": 3, "theatre": "Caucasus",
                                                        "can_edit": True}}
    page = _ouvre(ecran, "session", TABLETTE_PAYSAGE, reponses=pleine, admin=True, doigt=True).page
    bloc = page.locator("#view-session .idacts-bloc")
    boites = bloc.locator(".btn").evaluate_all("l => l.map(e => { const r = e.getBoundingClientRect(); return [r.top + r.height / 2, r.right]; })")
    assert len(boites) == 5, boites
    assert max(b[0] for b in boites) - min(b[0] for b in boites) <= 1, boites
    idbar = page.locator("#view-session .idbar").bounding_box()
    assert max(b[1] for b in boites) <= idbar["x"] + idbar["width"] + 1
    assert bloc.bounding_box()["y"] >= page.locator("#view-session .idbar .callsign").bounding_box()["y"] + 20


def test_un_chargement_en_panne_reste_un_carnet_ferme(ecran):
    vu = ecran("#debrief", taille=PC, droits=["debrief.access"], reponses={"/api/debrief/escadre": ESCADRE})
    page = vu.page
    page.locator("#accueil-mount .rr-etat-erreur").wait_for()
    assert page.locator("#view-accueil .page").count() == 0
    pli = page.locator("#view-accueil .sheet").evaluate("s => getComputedStyle(s, '::before').left")
    assert pli == "0px" and page.locator("#view-accueil .courant").count() == 0
