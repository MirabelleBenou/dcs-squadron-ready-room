"""Lot « La fenêtre d'un évènement réorganisée » -- la fiche d'un évènement dans un vrai navigateur.

Hors ligne : le navigateur reçoit les fichiers de `app/static` tels quels et des réponses factices (la fiche, les
réponses, les dépôts) ; le flux temps réel est une doublure que le test fait parler. Sauté sans Playwright ou sans
Chromium ; `PLAYWRIGHT_BROWSERS_PATH/chromium` sert de repli.
"""
from __future__ import annotations

import json
import mimetypes
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import unquote, urlsplit

import pytest

from app.main import _INDEX_HTML

playwright = pytest.importorskip("playwright.sync_api")
expect = playwright.expect

STATIQUE = Path(__file__).resolve().parent.parent / "app" / "static"
ORIGINE = "http://rr.test"
HORS_LIGNE = ["--no-proxy-server", "--host-resolver-rules=MAP * ~NOTFOUND"]
MOI, AUTRE = "700000000000000901", "700000000000000902"
EVENEMENT, JOUR = "E1", "2026-12-28"
FICHE = f"/api/events/{EVENEMENT}/occurrences/{JOUR}"
# Le flux temps réel : le test le fait parler par `window.__flux`.
FLUX = ("window.EventSource = class { constructor(){ window.__flux = this; } close(){} };")
HOSTILE = "<img src=x onerror=alert(1)>"


def _pilote(ident, nom, **choix):
    return {"profile_id": ident, "name": nom, "avatar_hash": None, "squadron": "CHARLIE-33",
            "aircraft": choix.get("aircraft", []), "mission_types": choix.get("mission_types", [])}


def _occurrence(mien=None, description="Escorte d'un convoi.", **choix):
    roster = {"present": [_pilote(AUTRE, "Raven")], "maybe": [], "absent": []}
    if mien:
        roster[mien].append(_pilote(MOI, "Kestrel", **choix))
    return {"event_id": EVENEMENT, "occ_date": JOUR, "type": "mission", "title": "Sable rouge", "description": description,
            "game_label": "DCS", "map_name": "Syria", "start_at_utc": "2099-12-28T20:00:00+00:00", "recurring": True,
            "created_by": AUTRE, "created_by_nom": "Raven", "prive": False, "duration_min": None, "amies": [],
            "roster": roster, "presence_counts": {st: len(roster[st]) for st in roster}}


def _depot(rang, kind, qui, nom, *, mien=False, retirer=False):
    return {"id": f"d{rang}", "kind": kind, "nom": f"fichier-{rang}", "par": {"profile_id": qui, "nom": nom},
            "le": "2026-12-25T20:41:00+00:00", "mien": mien, "peut_retirer": retirer}


BRIEFING = _depot(1, "briefing", MOI, "Kestrel", mien=True, retirer=True)
TRAVAIL = _depot(3, "travail", AUTRE, "Raven")


@pytest.fixture(scope="module")
def navigateur():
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
    """`ecran(occurrence, depots, ...)` ouvre la fiche. `.occurrence` et `.depots` sont relus à chaque lecture (un
    `depots` à `None` : la liste est refusée, 403) ; `.refus` fait refuser le prochain `PUT` ; `.ecritures` les note."""
    contextes, erreurs = [], []

    def ouvrir(occurrence, depots=(), *, lecteur=True, admin=False, largeur=390, hauteur=844, langue="fr",
               responsable=False):
        moi = {"id": MOI, "name": "Kestrel", "avatar_hash": None, "lang": langue, "squadron": None,
               "capabilities": [], "is_admin": admin, "name_prefixes": [], "command_rank": None, "invite": None,
               "wing": {"designation": "Ready Room", "full_name": None, "period": None, "sigle": None,
                        "tag": "Ready Room", "emblem_sha": None},
               "fuseau": "Europe/Paris", "tuiles_partagees": "", "escadrilles_amies": []}
        semaine = {"start": "2026-12-28", "end": "2027-01-03", "occurrences": []}
        fixes = {"/api/me": moi, "/api/version": {"version": "essai"}, "/api/seen": {"previous": None},
                 "/api/referentiels/libelles": {"types": {}, "armes": {}}, "/api/events": [],
                 "/api/hebdo": {"current_week": semaine, "next_week": semaine, "members": []}}
        vu = SimpleNamespace(occurrence=occurrence, depots=None if depots is None else list(depots), refus=False,
                             ecritures=[], retraits=[])

        def repondre(route):
            requete = route.request
            url = urlsplit(requete.url)
            chemin = url.path

            def rendre(corps, statut=200):
                route.fulfill(status=statut, content_type="application/json", body=json.dumps(corps))

            if chemin == "/":
                return route.fulfill(status=200, content_type="text/html; charset=utf-8", body=_INDEX_HTML)
            if chemin.startswith("/static/"):
                fichier = STATIQUE / unquote(chemin[len("/static/"):])
                if not fichier.is_file():
                    return route.fulfill(status=404, body="")
                genre = "text/javascript" if fichier.suffix in (".js", ".mjs") else mimetypes.guess_type(fichier.name)[0]
                return route.fulfill(status=200, body=fichier.read_bytes(),
                                     content_type=genre or "application/octet-stream")
            if chemin == FICHE:
                return rendre(vu.occurrence)
            if chemin == FICHE + "/depots":
                if vu.depots is None:
                    return rendre({"detail": "Réservé aux inscrits."}, 403)
                return rendre({"depots": vu.depots, "lecteur": lecteur, "responsable": responsable})
            if chemin.startswith("/api/depots/") and requete.method == "DELETE":
                vu.retraits.append(chemin)
                vu.depots = [d for d in vu.depots if not chemin.endswith("/" + d["id"])]
                return route.fulfill(status=204, body="")
            if chemin == "/api/presences" and requete.method == "PUT":
                vu.ecritures.append(json.loads(requete.post_data))
                if vu.refus:
                    vu.refus = False
                    return rendre({"detail": "Refus."}, 500)
                return rendre({})
            if chemin.endswith("/prevenir"):
                return rendre({"salons": [{"id": "1", "nom": "briefings"}], "roles": [], "salon": "1", "role": None})
            if chemin in fixes:
                return rendre(fixes[chemin])
            return rendre({"detail": "Introuvable."}, 404)

        contexte = navigateur.new_context(viewport={"width": largeur, "height": hauteur}, has_touch=largeur < 1024,
                                          locale="fr-FR" if langue == "fr" else "en-GB")
        contextes.append(contexte)
        page = contexte.new_page()
        page.set_default_timeout(8000)
        page.on("pageerror", lambda e: erreurs.append(str(e)))
        page.add_init_script(FLUX)
        page.route("**/*", repondre)
        page.goto(f"{ORIGINE}/#planif/evenement/{EVENEMENT}/{JOUR}")
        expect(page.locator("#modal-title")).to_have_text("Sable rouge")
        if vu.depots:
            expect(page.locator("#modal-depots-section")).to_be_visible()
        vu.page = page
        return vu

    yield ouvrir
    for contexte in contextes:
        contexte.close()
    assert erreurs == []


def repondre_a(page, etat):
    page.locator(f'#rsvp-control [data-state="{etat}"]').click()


def boite(page):
    """`(visible, ouverte)` pour « Mes choix »."""
    el = page.locator("#rsvp-prefs")
    return el.is_visible(), el.evaluate("e => e.open")


def sections(page):
    """Les blocs montrés du corps de la fiche, dans l'ordre de l'écran, et la largeur du trait au-dessus de chacun."""
    return page.evaluate("""() => [...document.querySelectorAll(
          '#modal-rsvp-section, #modal-desc, #modal-creator, .fiche-section, #modal-roster-section')]
        .filter(e => e.getClientRects().length)
        .sort((a, b) => a.getBoundingClientRect().top - b.getBoundingClientRect().top)
        .map(e => [e.id, getComputedStyle(e).borderTopWidth])""")


def ouvrirs(page):
    """Le bord droit de chaque « Ouvrir » et celui de sa section, au pixel entier."""
    return page.evaluate("""() => [...document.querySelectorAll('#modal-depots-section .depots-actions a')]
        .map(a => [Math.round(a.getBoundingClientRect().right),
                   Math.round(a.closest('.fiche-section').getBoundingClientRect().right)])""")


def test_ordre_des_sections_et_un_trait_entre_elles(ecran):
    vu = ecran(_occurrence("present"), [BRIEFING, TRAVAIL])
    page = vu.page
    assert sections(page) == [["modal-rsvp-section", "0px"], ["modal-desc", "1px"], ["modal-creator", "0px"],
                              ["depots-preparer", "1px"], ["depots-briefings", "1px"], ["depots-liste", "1px"],
                              ["modal-roster-section", "1px"]]
    assert page.locator("#modal-depots-section .modal-section-title").all_text_contents() == [
        "Briefing", "Fichiers partagés"]
    assert page.locator("#rsvp-statut").text_content() == "Enregistré. Touchez à nouveau pour retirer."
    assert page.locator("#rsvp-series-label").text_content() == "↻ « Présent » à toute la série"
    # Une description vide : « Créé par » seul, sous son trait, sans trou.
    vu = ecran(_occurrence("present", description=""), [BRIEFING])
    page = vu.page
    trait = page.locator("#modal-desc").bounding_box()
    assert page.locator("#modal-creator").bounding_box()["y"] == pytest.approx(trait["y"] + trait["height"], abs=1)


def test_mes_choix_s_ouvre_apres_une_premiere_reponse_et_se_resume(ecran):
    vu = ecran(_occurrence(None, description=""), None, hauteur=600)
    page = vu.page
    assert boite(page)[0] is False
    repondre_a(page, "present")
    expect(page.locator("#rsvp-prefs")).to_have_attribute("open", "")
    resume = page.locator("#prefs-resume")
    expect(resume).to_have_text("facultatif")
    page.locator('#mission-chips [data-code="CAS"]').click()
    expect(resume).to_have_text("CAS")
    page.locator("#aircraft-add-btn").click()
    menu = page.locator("#aircraft-dropdown")
    expect(menu).to_be_visible()
    # Le menu s'affiche entier, fiche courte comprise : la fenêtre défile au besoin, rien n'en est coupé.
    assert page.evaluate("""() => { const m = document.querySelector('#aircraft-dropdown'),
        r = m.getBoundingClientRect(), b = m.closest('.modal-body').getBoundingClientRect();
        return r.top >= b.top - 1 && r.bottom <= b.bottom + 1; }""")
    page.locator('#rsvp-prefs > summary').click()
    expect(menu).to_be_hidden()
    assert boite(page) == (True, False)
    page.locator('#rsvp-prefs > summary').click()
    page.locator("#aircraft-add-btn").click()
    page.locator('#aircraft-options [data-code="Mi-24P"]').click()
    expect(resume).to_have_text("Mi-24P · CAS")
    assert vu.ecritures[-1]["aircraft"] == ["Mi-24P"]
    repondre_a(page, "absent")
    expect(page.locator("#rsvp-prefs")).to_be_hidden()


def test_mes_choix_reste_replie_quand_des_choix_existent(ecran):
    vu = ecran(_occurrence("present", aircraft=["Mi-24P"], mission_types=["CAS"]), [])
    page = vu.page
    assert boite(page) == (True, False)
    expect(page.locator("#prefs-resume")).to_have_text("Mi-24P · CAS")
    repondre_a(page, "maybe")
    expect(page.locator("#rsvp-statut")).to_have_text("Enregistré. Touchez à nouveau pour retirer.")
    assert boite(page) == (True, False)
    # Un PUT refusé rend l'état d'avant, boîte comprise : une réponse sans choix ne la laisse pas ouverte.
    vu = ecran(_occurrence("present"), [])
    page = vu.page
    vu.refus = True
    repondre_a(page, "maybe")
    expect(page.locator(".toast.erreur")).to_be_visible()
    assert boite(page) == (True, False)


def test_mes_choix_garde_son_etat_au_rechargement_et_le_resume_est_du_texte(ecran):
    vu = ecran(_occurrence("present", aircraft=[HOSTILE]), [])
    page = vu.page
    expect(page.locator("#prefs-resume")).to_have_text(HOSTILE)
    assert page.locator("#prefs-resume img").count() == 0
    page.locator("#rsvp-prefs > summary").click()
    signal = {"type": "invalidate", "scope": "presences", "event_id": EVENEMENT, "occ_date": JOUR}
    for ouverte, choix in ((True, "CAS"), (False, "CAP")):
        vu.occurrence = _occurrence("present", mission_types=[choix])
        page.evaluate("m => window.__flux.onmessage({data: JSON.stringify(m)})", signal)
        expect(page.locator("#prefs-resume")).to_have_text(choix)
        assert boite(page) == (True, ouverte)
        page.locator("#rsvp-prefs > summary").click()


def test_la_langue_changee_fiche_ouverte_retraduit_mes_choix(ecran):
    for choix, avant, apres in ((["ESCORTE"], "Escorte", "Escort"), ([], "facultatif", "optional")):
        vu = ecran(_occurrence("present", mission_types=choix), [])
        page = vu.page
        expect(page.locator("#prefs-resume")).to_have_text(avant)
        page.evaluate("""() => document.querySelector('.lang-toggle button[data-lang="en"]').click()""")
        expect(page.locator("#prefs-resume")).to_have_text(apres)
        expect(page.locator('#mission-chips [data-code="ESCORTE"]')).to_have_text("Escort")
        assert boite(page) == (True, False)


def test_une_seule_rangee_pour_les_fichiers_et_la_colonne_du_menu_commune(ecran):
    vu = ecran(_occurrence("present"), [BRIEFING, TRAVAIL])
    page = vu.page
    rangees = page.locator("#modal-depots-section .depots-ligne")
    expect(rangees).to_have_count(3)
    assert [r.locator(".depots-nom").text_content() for r in rangees.all()] == [
        "Kestrel", "Carte de la mission", "Travail de Raven"]
    assert rangees.nth(1).locator(".depots-quand").text_content() == "Mission Map"
    briefing, carte, travail = (rangees.nth(i).locator(".depots-actions a") for i in range(3))
    assert [a.text_content() for a in (briefing, carte, travail)] == ["Ouvrir"] * 3
    assert "btn-accent" in briefing.get_attribute("class")
    assert "btn-accent" not in carte.get_attribute("class") + travail.get_attribute("class")
    assert carte.get_attribute("href") == f"/outils/mission-map/?event={EVENEMENT}&occ={JOUR}"
    assert carte.get_attribute("target") == "_blank"
    assert carte.get_attribute("aria-label") == "Carte de la mission · Ouvrir dans Mission Map"
    assert travail.get_attribute("href") == "/outils/mission-plan/?partage=d3"
    # Seul le briefing a un ⋯ : la colonne se réserve pourtant dans les deux sections.
    bords = ouvrirs(page)
    assert len({droit for droit, _ in bords}) == 1 and bords[0][1] - bords[0][0] >= 44
    # La note « Poster sur Discord » : 12 px entre la phrase et « Salon », et entre les champs.
    rangees.nth(0).locator(".depots-plus > summary").click()
    page.locator("[data-depot-prevenir]").click()
    expect(page.locator(".rr-confirm")).to_be_visible()
    assert page.locator(".rr-confirm .form-field").evaluate_all(
        "f => f.map(x => [getComputedStyle(x).marginTop, getComputedStyle(x).marginBottom])") == [["12px", "0px"]] * 2
    # Sans aucun ⋯, « Ouvrir » touche le bord droit.
    vu = ecran(_occurrence("present"), [TRAVAIL])
    assert all(droit == bord for droit, bord in ouvrirs(vu.page))


def test_non_inscrit_puis_responsable_non_inscrit(ecran):
    vu = ecran(_occurrence(None), None)
    page = vu.page
    expect(page.locator("#modal-depots-section")).to_be_hidden()
    assert sections(page) == [["modal-rsvp-section", "0px"], ["modal-desc", "1px"], ["modal-creator", "0px"],
                              ["modal-roster-section", "1px"]]
    vu = ecran(_occurrence(None), [_depot(1, "briefing", AUTRE, "Raven", retirer=True)], lecteur=False)
    page = vu.page
    expect(page.locator("#modal-depots-section .depots-ligne")).to_have_count(1)
    assert page.locator("#modal-depots-section .depots-actions a").count() == 0
    assert page.locator("#modal-depots-section .depots-plus").count() == 1
    assert page.locator("#depots-liste").count() == 0


def test_la_vue_de_l_administrateur_au_meme_gabarit(ecran):
    cartes = [_depot(5, "paquet", AUTRE, "Raven", retirer=True), _depot(6, "calque", AUTRE, "Raven")]
    vu = ecran(_occurrence("present"), [TRAVAIL, *cartes], admin=True)
    page = vu.page
    page.locator(".depots-admin > summary").click()
    rangees = page.locator(".depots-admin-corps .depots-ligne")
    expect(rangees).to_have_count(2)
    assert rangees.evaluate_all("l => l.map(x => getComputedStyle(x).borderTopWidth)") == ["0px", "0px"]
    # La liste repliable réserve sa colonne du ⋯ sur son propre corps : les deux sections n'en ont pas, et « Ouvrir »
    # touche le bord droit, avec un travail comme avec la seule carte.
    assert page.locator(".depots-admin-corps.depots-bloc-menu").count() == 1
    assert page.locator("#modal-depots-section.depots-bloc-menu").count() == 0
    assert all(droit == bord for droit, bord in ouvrirs(page))
    vu = ecran(_occurrence("present"), [cartes[0]], admin=True)
    page = vu.page
    expect(page.locator(".depots-admin")).to_have_count(1)
    bords = ouvrirs(page)
    assert len(bords) == 1 and bords[0][0] == bords[0][1]


def test_a_360_px_les_cibles_font_44_px_sans_debordement(ecran):
    for langue in ("fr", "en"):
        vu = ecran(_occurrence("present", aircraft=["Mi-24P", "Mi-8", "F-4E"], mission_types=["CAS", "INTERCEPT"]),
                   [BRIEFING, TRAVAIL], largeur=360, langue=langue)
        page = vu.page
        assert page.evaluate("""() => [...document.querySelectorAll(
                '#modal-overlay .modal-body :is(a, button, summary)')]
            .filter(e => e.getClientRects().length && e.getBoundingClientRect().height < 43.5)
            .map(e => e.className + ':' + e.textContent.trim())""") == []
        corps = page.locator("#modal-overlay .modal-body")
        assert corps.evaluate("e => e.scrollWidth - e.clientWidth") <= 0
        assert page.evaluate("document.documentElement.scrollWidth - innerWidth") <= 0
        boutons = page.locator("#rsvp-control .rsvp-opt")
        assert [round(b.bounding_box()["height"]) for b in boutons.all()] == [44] * 3
        # L'icône à gauche du mot, les deux dans le bouton, sur une ligne.
        assert boutons.evaluate_all("""l => l.every(b => { const i = b.querySelector('svg').getBoundingClientRect(),
            m = b.querySelector(':scope > span').getBoundingClientRect(), r = b.getBoundingClientRect();
            return i.width === 20 && i.right <= m.left && m.right <= r.right && i.left >= r.left
                && b.scrollWidth <= b.clientWidth; })""")
        resume = page.locator("#prefs-resume")
        assert resume.evaluate("e => e.scrollWidth > e.clientWidth && e.getBoundingClientRect().height < 24")


# --- Lot « Préparer dans Mission Plan » ----------------------------------------------------------

BOUTON = "#modal-depots-section [data-outil]"


def _signal(page, scope):
    message = {"type": "invalidate", "scope": scope, "event_id": EVENEMENT, "occ_date": JOUR}
    page.evaluate("m => window.__flux.onmessage({data: JSON.stringify(m)})", message)


def test_preparer_l_adresse_la_place_et_la_cible(ecran):
    for langue, libelle in (("fr", "Préparer dans Mission Plan"), ("en", "Prepare in Mission Plan")):
        vu = ecran(_occurrence("present"), [BRIEFING, TRAVAIL], largeur=360, langue=langue)
        page = vu.page
        bouton = page.locator(BOUTON)
        expect(bouton).to_have_text(libelle)
        assert bouton.get_attribute("href") == f"/outils/mission-plan/?event={EVENEMENT}&occ={JOUR}"
        assert bouton.get_attribute("target") == "_blank"
        assert bouton.get_attribute("rel") == "noopener noreferrer"
        assert bouton.get_attribute("class") == "btn"   # pas d'accent
        assert [s[0] for s in sections(page)] == [
            "modal-rsvp-section", "modal-desc", "modal-creator", "depots-preparer", "depots-briefings",
            "depots-liste", "modal-roster-section"]
        assert page.locator("#depots-preparer .modal-section-title").count() == 0
        cible, section = bouton.bounding_box(), page.locator("#depots-preparer").bounding_box()
        assert cible["height"] >= 44 and cible["width"] == pytest.approx(section["width"], abs=1)
        assert page.locator("#modal-overlay .modal-body").evaluate("e => e.scrollWidth - e.clientWidth") <= 0
        assert page.evaluate("document.documentElement.scrollWidth - innerWidth") <= 0
    # La langue changée fiche ouverte : le bouton se retraduit sur place.
    page.evaluate("""() => document.querySelector('.lang-toggle button[data-lang="fr"]').click()""")
    expect(page.locator(BOUTON)).to_have_text("Préparer dans Mission Plan")


def test_preparer_qui_le_voit_et_quand(ecran):
    def fiche(mien, depots=(), *, lecteur=True, jeu="DCS", depuis=None):
        occurrence = _occurrence(mien)
        occurrence["game_label"] = jeu
        if depuis is not None:
            occurrence["start_at_utc"] = (datetime.now(timezone.utc) - depuis).isoformat()
        vu = ecran(occurrence, depots, lecteur=lecteur)
        vu.page.wait_for_load_state("networkidle")   # la liste est lue
        return vu.page

    for etat in ("present", "maybe"):
        expect(fiche(etat, []).locator(BOUTON)).to_have_count(1)
    # Un responsable non inscrit, sans aucun fichier : la zone paraît pour le seul bouton.
    page = fiche(None, [], lecteur=False)
    expect(page.locator(BOUTON)).to_be_visible()
    assert page.locator("#modal-depots-section > section").count() == 1
    # Un non-inscrit : la liste lui est refusée.
    page = fiche(None, None)
    expect(page.locator(BOUTON)).to_have_count(0)
    expect(page.locator("#modal-depots-section")).to_be_hidden()
    # Une autre plateforme : la fiche d'avant.
    expect(fiche("present", [], jeu="IL-2 GB").locator(BOUTON)).to_have_count(0)
    expect(fiche(None, [], lecteur=False, jeu="IL-2 GB").locator("#modal-depots-section")).to_be_hidden()
    # Commencé depuis moins de douze heures, puis plus de douze.
    expect(fiche("present", [], depuis=timedelta(hours=11, minutes=59)).locator(BOUTON)).to_have_count(1)
    expect(fiche("present", [], depuis=timedelta(hours=12, minutes=1)).locator(BOUTON)).to_have_count(0)


def test_preparer_suit_la_fiche_et_garde_le_focus(ecran):
    vu = ecran(_occurrence("present"), [TRAVAIL])
    page = vu.page
    bouton = page.locator(BOUTON)
    bouton.focus()
    vu.depots = [BRIEFING, TRAVAIL]
    _signal(page, "depots")
    expect(page.locator("#depots-briefings")).to_be_visible()   # redessiné
    assert page.evaluate("document.activeElement.dataset.outil") == "Mission Plan"
    # La plateforme de l'évènement change sous la fiche ouverte : le bouton part, puis revient.
    for jeu, compte in (("IL-2 GB", 0), ("DCS", 1)):
        vu.occurrence = {**_occurrence("present"), "game_label": jeu}
        _signal(page, "presences")
        expect(bouton).to_have_count(compte)
    # « Absent » pour qui n'est pas responsable : le serveur refuse la liste, le bouton part avec elle.
    vu.occurrence, vu.depots = _occurrence("absent"), None
    repondre_a(page, "absent")
    _signal(page, "presences")
    expect(bouton).to_have_count(0)
    expect(page.locator("#modal-depots-section")).to_be_hidden()



# --- Lot « Préparer dans Mission Generator » -----------------------------------------------------

# 3,4 Mo, remise le 5 janvier à 21 h 41, heure de l'escadre.
MISSION = {"id": "d9", "kind": "mission", "nom": "fichier-9", "par": {"profile_id": AUTRE, "nom": "Raven"},
           "le": "2027-01-05T20:41:00+00:00", "taille": 3_565_158, "mien": False, "peut_retirer": True}
GENERATEUR = '#modal-depots-section [data-outil="Mission Generator"]'


def test_mission_qui_la_voit(ecran):
    # Un responsable : le second bouton, la section ; sans mission remise, le bouton seul.
    vu = ecran(_occurrence("present"), [MISSION, TRAVAIL], responsable=True)
    expect(vu.page.locator(GENERATEUR)).to_have_count(1)
    expect(vu.page.locator("#depots-missions .depots-ligne")).to_have_count(1)
    vu = ecran(_occurrence("present"), [TRAVAIL], responsable=True)
    expect(vu.page.locator(GENERATEUR)).to_have_count(1)
    assert vu.page.locator("#depots-missions").count() == 0
    # Un responsable non inscrit : le bouton, la section, et « Télécharger ».
    vu = ecran(_occurrence(None), [MISSION], lecteur=False, responsable=True)
    expect(vu.page.locator("#depots-missions .depots-actions a")).to_have_text("Télécharger")
    assert vu.page.locator("#modal-depots-section > section").evaluate_all("l => l.map(x => x.id)") == [
        "depots-preparer", "depots-missions"]
    # Un inscrit qui n'est pas responsable : ni bouton ni section, une ligne reçue par erreur comprise.
    vu = ecran(_occurrence("present"), [MISSION, TRAVAIL])
    expect(vu.page.locator("#depots-liste")).to_be_visible()
    assert vu.page.locator(GENERATEUR).count() == 0 and vu.page.locator("#depots-missions").count() == 0
    assert "Mission de" not in vu.page.locator("#modal-depots-section").text_content()
    # Une autre plateforme : pas de bouton, la mission remise reste.
    autre = {**_occurrence("present"), "game_label": "IL-2 GB"}
    vu = ecran(autre, [MISSION], responsable=True)
    expect(vu.page.locator("#depots-missions")).to_be_visible()
    assert vu.page.locator(BOUTON).count() == 0


def test_mission_la_place_et_la_rangee(ecran):
    for langue, textes in (
        ("fr", ("Préparer dans Mission Generator", "Mission (.miz)", "Visible par le propriétaire de l'évènement, les administrateurs, les chefs d'escadrille et leurs adjoints.",
                "Mission de Raven", "05 janv. 2027 à 21:41 · 3,4\u00a0Mo", "Télécharger",
                "Télécharger la mission de Raven", "Autres actions sur la mission de Raven")),
        ("en", ("Prepare in Mission Generator", "Mission (.miz)", "Visible to the event's owner, the administrators, the squadron leaders and their deputies.",
                "Raven's mission", "05 Jan 2027 at 21:41 · 3.4\u00a0MB", "Download",
                "Download Raven's mission", "More actions on Raven's mission")),
    ):
        vu = ecran(_occurrence("present"), [MISSION, BRIEFING, TRAVAIL], responsable=True, langue=langue)
        page = vu.page
        generateur, section = page.locator(GENERATEUR), page.locator("#depots-missions")
        expect(generateur).to_have_text(textes[0])
        assert generateur.get_attribute("href") == f"/outils/mission-generator/?event={EVENEMENT}&occ={JOUR}"
        assert (generateur.get_attribute("target"), generateur.get_attribute("rel"), generateur.get_attribute("class")
                ) == ("_blank", "noopener noreferrer", "btn")
        assert [s[0] for s in sections(page)] == [
            "modal-rsvp-section", "modal-desc", "modal-creator", "depots-preparer", "depots-missions",
            "depots-briefings", "depots-liste", "modal-roster-section"]
        assert section.locator(".modal-section-title").text_content() == textes[1]
        assert section.locator('[data-i18n="depots_mission_note"]').text_content() == textes[2]
        assert section.locator(".depots-nom").text_content() == textes[3]
        assert section.locator(".depots-ligne .depots-quand").text_content() == textes[4]
        lien = section.locator(".depots-actions a")
        assert (lien.text_content(), lien.get_attribute("aria-label")) == (textes[5], textes[6])
        assert lien.get_attribute("href") == "/api/depots/d9" and lien.get_attribute("target") is None
        assert lien.get_attribute("class") == "btn btn-sm"
        assert section.locator(".depots-plus > summary").get_attribute("aria-label") == textes[7]
        # Les deux boutons l'un sous l'autre au téléphone ; la colonne du ⋯ commune aux trois sections.
        plan, gen = page.locator(BOUTON).nth(0).bounding_box(), generateur.bounding_box()
        assert gen["y"] >= plan["y"] + plan["height"] and gen["width"] == pytest.approx(plan["width"], abs=1)
        assert len({droit for droit, _ in ouvrirs(page)}) == 1
    # Sur un écran large, le second bouton est à droite du premier.
    page = ecran(_occurrence("present"), [MISSION], responsable=True, largeur=1157, hauteur=800).page
    plan, gen = page.locator(BOUTON).nth(0).bounding_box(), page.locator(GENERATEUR).bounding_box()
    assert gen["y"] == pytest.approx(plan["y"], abs=1) and gen["x"] >= plan["x"] + plan["width"]


def test_mission_retirer(ecran):
    for langue, titre, texte, message in (
        ("fr", "Retirer cette mission\u00a0?", "Plus personne ne pourra la télécharger.", "Mission retirée"),
        ("en", "Remove this mission?", "No one will be able to download it any more.", "Mission removed"),
    ):
        # Sans droit de retirer, pas de ⋯.
        vu = ecran(_occurrence("present"), [{**MISSION, "peut_retirer": False}], responsable=True, langue=langue)
        assert vu.page.locator("#depots-missions .depots-plus").count() == 0
        vu = ecran(_occurrence("present"), [MISSION], responsable=True, langue=langue)
        page = vu.page
        page.locator("#depots-missions .depots-plus > summary").click()
        entree = page.locator("[data-depot-retirer]")
        assert entree.get_attribute("aria-label") == (
            "Retirer la mission de Raven" if langue == "fr" else "Remove Raven's mission")
        entree.click()
        expect(page.locator(".rr-confirm-titre")).to_have_text(titre)
        expect(page.locator(".rr-confirm")).to_contain_text(texte)
        page.locator(".rr-confirm .btn").last.click()
        expect(page.locator(".toast")).to_contain_text(message)
        expect(page.locator("#depots-missions")).to_have_count(0)
        assert vu.retraits == ["/api/depots/d9"]


def test_mission_focus_et_cibles_a_360_px(ecran):
    long = {**MISSION, "par": {"profile_id": AUTRE, "nom": "Archibald-Maximilien de la Tour du Faucon Pelerin"}}
    for langue in ("fr", "en"):
        vu = ecran(_occurrence("present"), [long, TRAVAIL], responsable=True, largeur=360, hauteur=740, langue=langue)
        page = vu.page
        assert page.evaluate("""() => [...document.querySelectorAll(
                '#modal-overlay .modal-body :is(a, button, summary)')]
            .filter(e => e.getClientRects().length && e.getBoundingClientRect().height < 43.5)
            .map(e => e.className + ':' + e.textContent.trim())""") == []
        assert page.locator("#modal-overlay .modal-body").evaluate("e => e.scrollWidth - e.clientWidth") <= 0
        assert page.evaluate("document.documentElement.scrollWidth - innerWidth") <= 0
        # Le focus du bouton tient au redessin.
        page.locator(GENERATEUR).focus()
        vu.depots = [long, BRIEFING, TRAVAIL]
        _signal(page, "depots")
        expect(page.locator("#depots-briefings")).to_be_visible()
        assert page.evaluate("document.activeElement.dataset.outil") == "Mission Generator"


def test_mission_diffusion_restreinte(ecran):
    """Lot « Diffusion restreinte » : la phrase fermée à l'ouverture, ouverte puis refermée au toucher et au clavier,
    gardée avec le focus au redessin ; 44 px à toucher sans prendre de place, sans débord."""
    long = {**MISSION, "par": {"profile_id": AUTRE, "nom": "Archibald-Maximilien de la Tour du Faucon Pelerin"}}
    for langue, libelle in (("fr", "Diffusion restreinte"), ("en", "Restricted distribution")):
        vu = ecran(_occurrence("present"), [long, TRAVAIL], responsable=True, largeur=360, hauteur=740, langue=langue)
        page = vu.page
        bouton, phrase = page.get_by_role("button", name=libelle, exact=True), page.locator("#depots-mission-note")

        def etat(ouvert):
            expect(bouton).to_have_attribute("aria-expanded", "true" if ouvert else "false")
            expect(phrase).to_be_visible(visible=ouvert)

        etat(False)
        assert bouton.get_attribute("aria-controls") == "depots-mission-note"
        assert bouton.locator("svg").get_attribute("aria-hidden") == "true"
        # Sur la ligne du titre, à droite ; la ligne garde la hauteur du titre, à 16 px du filet.
        section = page.locator("#depots-missions").bounding_box()
        titre = page.locator("#depots-missions .modal-section-title").bounding_box()
        rangee = page.locator("#depots-missions .depots-ligne").bounding_box()
        cible = bouton.bounding_box()
        assert cible["height"] >= 44 and cible["x"] > titre["x"] + titre["width"]
        assert cible["x"] + cible["width"] == pytest.approx(section["x"] + section["width"], abs=1)
        assert cible["y"] + cible["height"] / 2 == pytest.approx(titre["y"] + titre["height"] / 2, abs=1)
        assert titre["y"] - section["y"] == pytest.approx(17, abs=1)   # le filet et ses 16 px
        assert rangee["y"] == pytest.approx(titre["y"] + titre["height"] + 8, abs=1)
        bouton.click()
        etat(True)
        assert page.locator("#modal-overlay .modal-body").evaluate("e => e.scrollWidth - e.clientWidth") <= 0
        assert page.evaluate("document.documentElement.scrollWidth - innerWidth") <= 0
        bouton.click()
        etat(False)
        bouton.focus()
        for touche, ouvert in (("Enter", True), (" ", False), ("Enter", True)):
            page.keyboard.press(touche)
            etat(ouvert)
        vu.depots = [long, BRIEFING, TRAVAIL]
        _signal(page, "depots")
        expect(page.locator("#depots-briefings")).to_be_visible()   # redessiné
        etat(True)
        expect(bouton).to_be_focused()
    # Une autre fiche repart fermée.
    page.evaluate("""() => document.querySelector('#modal-close').click()""")
    page.evaluate(f"""() => {{ location.hash = '#planif'; }}""")
    expect(page.locator("#modal-overlay")).to_be_hidden()
    page.evaluate(f"""() => {{ location.hash = '#planif/evenement/{EVENEMENT}/{JOUR}'; }}""")
    expect(page.locator("#depots-missions")).to_be_visible()
    etat(False)

