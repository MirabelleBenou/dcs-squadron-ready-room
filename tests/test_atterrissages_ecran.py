"""Lot « Le profil d'atterrissage » -- le bouton de la fiche du vol et sa fenêtre, dans un vrai navigateur.

Hors ligne : le navigateur reçoit les fichiers de `app/static` tels quels et des réponses factices (la fiche du vol et ses
atterrissages, dans la forme que sert la route). Sauté sans Playwright ou sans Chromium ; `PLAYWRIGHT_BROWSERS_PATH/chromium`
sert de repli.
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

playwright = pytest.importorskip("playwright.sync_api")
expect = playwright.expect

STATIQUE = Path(__file__).resolve().parent.parent / "app" / "static"
ORIGINE = "http://rr.test"
HORS_LIGNE = ["--no-proxy-server", "--host-resolver-rules=MAP * ~NOTFOUND"]
SEANCE, VOL, AUTRE_VOL = "S1", "V1", "V2"
GRAND, TELEPHONE = (1280, 900), (390, 844)


def _points(portee, apres, pas, hmax, vitesse, ecart):
    """Des points de relevé : une descente droite de `hmax` à 0, une vitesse et un écart qui vont vers le toucher."""
    points = []
    for d in range(-portee, apres + 1, pas):
        reste = max(0.0, -d / portee)
        e = None if ecart is None else round(ecart[0] + (ecart[1] - ecart[0]) * reste, 1)
        points.append([float(d), round(hmax * reste, 1), round(vitesse + 30 * reste, 1), e])
    return points


def _atterrissage(*, helico=False, piste=True, navire=False, lieu="Çukurova", t=1284.0, hmax=148.0, ecart=(8.6, 40.0),
                  seuil=181, descente=1.21, lent=0.0, reperes=None):
    portee, apres = (1000, 60) if helico else (3000, 900)
    if helico and piste:
        apres = 200
    if reperes is None:
        reperes = [{"d": 500, "h": 23.1, "v": 124.9}] if helico else [
            {"d": 2000, "h": 112.4, "v": 141.0}, {"d": 1000, "h": 57.0, "v": 129.6}]
    return {
        "t": t, "lieu": lieu, "helico": helico, "navire": navire,
        "piste": {"aerodrome": "Cukurova", "nom": "03L", "longueur": 3418, "largeur": 60, "seuil": seuil} if piste else None,
        "portee": portee, "apres": apres,
        "points": _points(portee, apres, 100 if helico else 300, hmax, 112.8, ecart if piste else None),
        "faits": {"vitesse": 112.8, "descente": descente, "reperes": reperes,
                  "ecart": ecart[0] if piste else None, "lent": lent},
    }


def _vol(ident, atterrissages):
    return {"id": ident, "session_id": SEANCE, "object_id": "a01", "aircraft_type": "F-16C_50", "coalition": "Allies",
            "pilote_profile_id": None, "pilot_callsign": "Kestrel", "pilote_nom": None, "identity_state": "identifie",
            "identity_source": "acmi", "t_start": 100.0, "t_end": 1500.0, "stats": {}, "crest": None, "periode": None,
            "periode_corrigee": False, "equipage": [], "multiplace": False, "periode_modifiable": False,
            "pistes_impacts": [], "efficacite": [], "atterrissages": atterrissages}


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
    """`ecran(liste, ...)` ouvre la fiche du vol. `.listes[vol]` est relu à chaque lecture ; `.echecs` fait échouer autant
    de lectures ; `.retenir` garde les demandes du premier vol sans répondre (`.retenues`) ; `.lectures` les compte."""
    contextes, erreurs = [], []

    def ouvrir(liste, *, taille=GRAND, langue="fr", autre=None):
        moi = {"id": "700000000000000901", "name": "Kestrel", "avatar_hash": None, "lang": langue, "squadron": None,
               "capabilities": ["debrief.access"], "is_admin": False, "name_prefixes": [], "command_rank": None,
               "invite": None, "wing": {"designation": "Ready Room", "full_name": None, "period": None, "sigle": None,
                                        "tag": "Ready Room", "emblem_sha": None},
               "fuseau": "Europe/Paris", "tuiles_partagees": "", "escadrilles_amies": []}
        semaine = {"start": "2026-12-28", "end": "2027-01-03", "occurrences": []}
        fixes = {"/api/me": moi, "/api/version": {"version": "essai"}, "/api/seen": {"previous": None},
                 "/api/referentiels/libelles": {"types": {}, "armes": {}}, "/api/events": [],
                 "/api/hebdo": {"current_week": semaine, "next_week": semaine, "members": []}}
        vu = SimpleNamespace(listes={VOL: liste, AUTRE_VOL: autre or []}, echecs=0, retenir=False, retenues=[],
                             lectures=[])

        def repondre(route):
            url = urlsplit(route.request.url)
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
            vol = re.fullmatch(rf"/api/debrief/sessions/{SEANCE}/flights/([^/]+)(/atterrissages)?", chemin)
            if vol and not vol[2]:
                return rendre(_vol(vol[1], len(vu.listes[vol[1]])))
            if vol:
                vu.lectures.append(vol[1])
                if vu.retenir and vol[1] == VOL:
                    vu.retenues.append(route)
                    return None
                if vu.echecs:
                    vu.echecs -= 1
                    return rendre({"detail": "Lecture impossible."}, 500)
                return rendre({"atterrissages": vu.listes[vol[1]]})
            if chemin in fixes:
                return rendre(fixes[chemin])
            return rendre({"detail": "Introuvable."}, 404)

        contexte = navigateur.new_context(viewport={"width": taille[0], "height": taille[1]},
                                          has_touch=taille == TELEPHONE, locale="fr-FR" if langue == "fr" else "en-GB")
        contextes.append(contexte)
        page = contexte.new_page()
        page.set_default_timeout(8000)
        page.on("pageerror", lambda e: erreurs.append(str(e)))
        page.add_init_script("window.EventSource = class { close(){} };")
        page.route("**/*", repondre)
        page.goto(f"{ORIGINE}/#debrief/vol/{SEANCE}/{VOL}")
        expect(page.locator('#flight-mount [data-decor="timeline"]')).to_be_visible()
        vu.page = page
        return vu

    yield ouvrir
    for contexte in contextes:
        contexte.close()
    assert erreurs == []


def ouvrir_fenetre(page):
    page.locator("#flight-mount [data-att-ouvrir]").click()
    expect(page.locator("#modal-atterrissage")).to_be_visible()


def mots(locator):
    """Les textes des éléments, les blancs (insécables compris) ramenés à une espace."""
    return [" ".join(texte.split()) for texte in locator.all_text_contents()]


def faits(page):
    """Les quatre faits : `(libellé, valeur, lignes sous la valeur)`."""
    return page.evaluate("""() => [...document.querySelectorAll('#att-corps .att-fait')].map(f => {
        const propre = s => s.replace(/\\s+/g, ' ').trim(), val = f.querySelector('.att-val').cloneNode(true);
        val.querySelectorAll('.att-sous').forEach(e => e.remove());
        return [propre(f.querySelector('.att-lib').textContent), propre(val.textContent),
                [...f.querySelectorAll('.att-sous')].map(e => propre(e.textContent))];
      })""")


def echelles(page, figure):
    """Les deux échelles d'un graphique, de gauche et de droite."""
    cadre = page.locator(f'#att-corps figure[aria-labelledby="att-g-{figure}"]')
    return [mots(cadre.locator(".att-ech").nth(i).locator("span")) for i in range(cadre.locator(".att-ech").count())]


def test_le_bouton_seulement_avec_un_atterrissage(ecran):
    page = ecran([]).page
    expect(page.locator("[data-att-ouvrir]")).to_have_count(0)
    assert page.locator('#flight-mount [data-decor="timeline"] .sec').get_attribute("class") == "sec ink"
    vu = ecran([_atterrissage()], taille=TELEPHONE)
    bouton = vu.page.locator('#flight-mount [data-decor="timeline"] .sec [data-att-ouvrir]')
    expect(bouton).to_have_text("Profil d'atterrissage")
    assert bouton.bounding_box()["height"] >= 44
    assert vu.lectures == []                      # rien n'est lu avant l'ouverture


def test_les_quatre_faits_selon_l_appareil_et_la_piste(ecran):
    liste = [_atterrissage(), _atterrissage(piste=False, t=1300.0, seuil=None),
             _atterrissage(helico=True, t=1400.0, seuil=-12, ecart=(-2.0, 30.0)),
             _atterrissage(helico=True, piste=False, t=1500.0, lieu=None, lent=9.6, descente=None, reperes=[])]
    page = ecran(liste).page
    ouvrir_fenetre(page)
    expect(page.locator("#att-titre")).to_have_text("Çukurova · piste 03L")
    assert faits(page) == [
        ["Vitesse au toucher", "113 km/h", ["61 kt"]],
        ["Toucher après le seuil", "180 m", ["piste de 3 418 m"]],
        ["Écart à l'axe", "9 m", ["à droite"]],
        ["Descente, 20 dernières s", "1,2 m/s", ["240 ft/min"]]]
    assert page.locator("#att-corps figure").count() == 3
    choix = page.locator("#att-corps [data-att-choix]")
    choix.nth(1).click()
    assert faits(page)[1:3] == [
        ["À 2 000 m du toucher", "112 m de haut", ["369 ft", "141 km/h · 76 kt"]],
        ["À 1 000 m du toucher", "57 m de haut", ["187 ft", "130 km/h · 70 kt"]]]
    assert page.locator("#att-corps figure").count() == 2      # sans piste, pas d'écart à l'axe
    expect(page.locator("#att-titre")).to_have_text("Çukurova")
    choix.nth(2).click()
    assert faits(page)[1:] == [
        ["À 500 m du toucher", "23 m de haut", ["76 ft", "125 km/h · 67 kt"]],
        ["Écart à l'axe", "2 m", ["dans l'axe"]],
        ["Descente, 10 derniers m", "1,2 m/s", ["240 ft/min"]]]
    choix.nth(3).click()
    assert faits(page)[1:] == [
        ["À 500 m du toucher", "–", []],
        ["Sous 20 km/h", "10 s", ["avant le toucher"]],
        ["Descente, 10 derniers m", "–", []]]
    expect(page.locator("#att-titre")).to_have_text("Hors aérodrome")
    # Titres et libellés sont en capitales, leurs unités non.
    choix.nth(0).click()
    assert page.locator("#att-corps figcaption").all_inner_texts()[:2] == [
        "HAUTEUR AU-DESSUS DU TOUCHER (m · ft)", "VITESSE SOL (km/h · kt)"]
    assert page.locator("#att-corps .att-lib").last.inner_text() == "DESCENTE, 20 DERNIÈRES\u00a0s"
    choix.nth(3).click()
    assert page.locator("#att-corps .att-lib").all_inner_texts()[1:] == [
        "À 500\u00a0m DU TOUCHER", "SOUS 20 km/h", "DESCENTE, 10 DERNIERS\u00a0m"]


def test_deux_atterrissages_le_choix_et_la_langue(ecran):
    liste = [_atterrissage(helico=True, lieu="FARP Samandag", piste=False),
             _atterrissage(helico=True, t=1900.0, seuil=-40, lieu=None)]   # sans lieu, sur une piste
    vu = ecran(liste, taille=TELEPHONE, langue="en")
    page = vu.page
    ouvrir_fenetre(page)
    groupe = page.get_by_role("group", name="Landing shown")
    boutons = groupe.locator("button")
    expect(boutons).to_have_count(2)
    expect(boutons.first).to_have_attribute("aria-pressed", "true")
    expect(boutons.first).to_contain_text("FARP Samandag")
    expect(page.locator("#att-titre")).to_have_text("FARP Samandag")
    boutons.nth(1).click()
    expect(boutons.nth(1)).to_have_attribute("aria-pressed", "true")
    expect(boutons.nth(1)).to_be_focused()
    expect(page.locator("#att-titre")).to_have_text("Cukurova · runway 03L")    # l'aérodrome de la piste
    expect(boutons.nth(1)).to_contain_text("Cukurova")
    assert faits(page)[0] == ["Touchdown speed", "113 km/h", ["61 kt"]]
    # Au compact, un libellé se tient près de sa valeur : au plus 4 px sous la plus haute d'un rang.
    ecarts = page.evaluate("""() => [...document.querySelectorAll('#att-corps .att-fait')].map(f =>
        f.querySelector('.att-lib').getBoundingClientRect().top - f.querySelector('.att-val').getBoundingClientRect().bottom)""")
    assert min(ecarts[:2]) <= 4.5 and min(ecarts[2:]) <= 4.5, ecarts
    for bouton in [boutons.first, boutons.nth(1), page.locator("#modal-atterrissage .modal-close")]:
        assert bouton.bounding_box()["height"] >= 44
    assert page.locator("#att-corps").evaluate("e => e.scrollWidth - e.clientWidth") <= 0
    assert vu.lectures == [VOL]                                # une lecture pour les deux
    # La langue change, fenêtre ouverte : tout se retraduit, le choix reste, rien n'est relu.
    page.evaluate("""() => document.querySelector('.lang-toggle [data-lang="fr"]').click()""")
    expect(page.locator("#att-titre")).to_have_text("Cukurova · piste 03L")
    expect(page.get_by_role("group", name="Atterrissage affiché").locator("button").nth(1)).to_have_attribute(
        "aria-pressed", "true")
    assert faits(page)[0] == ["Vitesse au toucher", "113 km/h", ["61 kt"]]
    assert page.locator("#att-corps figcaption").first.inner_text() == "HAUTEUR AU-DESSUS DU TOUCHER (m · ft)"
    assert vu.lectures == [VOL]


def test_un_echec_puis_reessayer_et_la_liste_vide(ecran):
    vu = ecran([_atterrissage()])
    page = vu.page
    vu.echecs = 1
    ouvrir_fenetre(page)
    erreur = page.locator("#att-corps .rr-etat-erreur")
    expect(erreur).to_be_visible()
    erreur.locator("[data-att-retry]").click()
    expect(page.locator("#att-corps .att-faits")).to_be_visible()
    expect(page.locator("#modal-atterrissage .modal-close")).to_be_focused()
    expect(page.locator("#att-corps")).not_to_have_attribute("aria-busy", "true")
    assert vu.lectures == [VOL, VOL]
    # Fermée puis rouverte sur le même vol : la même donnée, sans relecture.
    page.keyboard.press("Escape")
    ouvrir_fenetre(page)
    expect(page.locator("#att-corps .att-faits")).to_be_visible()
    assert vu.lectures == [VOL, VOL]
    # Une liste vide (fichier disparu entre-temps).
    vide = ecran([_atterrissage()])
    vide.page.locator("#flight-mount [data-att-ouvrir]").wait_for()
    vide.listes[VOL] = []
    ouvrir_fenetre(vide.page)
    expect(vide.page.locator("#att-corps")).to_have_text("Aucun profil d'atterrissage pour ce vol.")


def test_la_reponse_d_un_autre_vol_est_ignoree(ecran):
    vu = ecran([_atterrissage()], autre=[_atterrissage(lieu="Kutaisi")])
    page = vu.page
    vu.retenir = True
    ouvrir_fenetre(page)
    expect(page.locator("#att-corps")).to_have_attribute("aria-busy", "true")
    page.evaluate(f"location.hash = '#debrief/vol/{SEANCE}/{AUTRE_VOL}'")
    expect(page.locator("#modal-atterrissage")).to_be_hidden()
    ouvrir_fenetre(page)
    expect(page.locator("#att-titre")).to_have_text("Kutaisi · piste 03L")
    assert len(vu.retenues) == 1
    with page.expect_response(lambda r: f"/flights/{VOL}/atterrissages" in r.url):
        vu.retenues[0].fulfill(status=200, content_type="application/json",
                               body=json.dumps({"atterrissages": [_atterrissage()]}))
    page.evaluate("() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))")
    expect(page.locator("#att-titre")).to_have_text("Kutaisi · piste 03L")


def test_fermee_puis_rouverte_l_ancienne_reponse_est_ignoree(ecran):
    vu = ecran([_atterrissage()])
    page = vu.page
    vu.retenir = True
    ouvrir_fenetre(page)
    expect(page.locator("#att-corps")).to_have_attribute("aria-busy", "true")
    page.keyboard.press("Escape")
    expect(page.locator("#modal-atterrissage")).to_be_hidden()
    vu.retenir = False
    ouvrir_fenetre(page)                          # le même vol : une lecture neuve
    expect(page.locator("#att-titre")).to_have_text("Çukurova · piste 03L")
    with page.expect_response(lambda r: f"/flights/{VOL}/atterrissages" in r.url):
        vu.retenues[0].fulfill(status=200, content_type="application/json",
                               body=json.dumps({"atterrissages": [_atterrissage(lieu="Ancienne")]}))
    page.evaluate("() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))")
    expect(page.locator("#att-titre")).to_have_text("Çukurova · piste 03L")
    assert vu.lectures == [VOL, VOL]


def test_la_pente_de_3_degres_pour_un_avion_hors_navire_seulement(ecran):
    page = ecran([_atterrissage(), _atterrissage(helico=True, t=1400.0),
                  _atterrissage(piste=False, navire=True, lieu="Porte-avions", t=1900.0)]).page
    ouvrir_fenetre(page)
    hauteur = page.locator('#att-corps figure[aria-labelledby="att-g-h"]')
    pente = [hauteur.locator(".att-ref"), hauteur.get_by_text("pente 3°")]
    for i, attendue in enumerate((1, 0, 0)):
        page.locator("#att-corps [data-att-choix]").nth(i).click()
        assert [p.count() for p in pente] == [attendue, attendue], i


def test_retour_echap_voile_croix_et_focus(ecran):
    page = ecran([_atterrissage()]).page
    fenetre = page.locator("#modal-atterrissage")
    bouton = page.locator("#flight-mount [data-att-ouvrir]")
    fermetures = [lambda: page.go_back(), lambda: page.keyboard.press("Escape"),
                  lambda: page.locator("#modal-atterrissage .modal-close").click(),
                  lambda: page.mouse.click(10, 10)]
    for fermer in fermetures:
        ouvrir_fenetre(page)
        expect(page.locator("#modal-atterrissage .modal-close")).to_be_focused()
        fermer()
        expect(fenetre).to_be_hidden()
        expect(bouton).to_be_focused()
        assert page.url.endswith(f"#debrief/vol/{SEANCE}/{VOL}")


def test_un_lieu_hostile_est_un_texte(ecran):
    hostile = "<b>FARP</b> $& $1 {nom}"
    page = ecran([_atterrissage(lieu=hostile), _atterrissage(lieu=hostile, t=1900.0)]).page
    ouvrir_fenetre(page)
    expect(page.locator("#att-titre")).to_have_text(f"{hostile} · piste 03L")
    expect(page.locator("#att-corps [data-att-choix]").first).to_contain_text(hostile)
    assert page.locator("#modal-atterrissage b:not(.att-lb)").count() == 0
    assert page.locator('#att-titre [translate="no"]').text_content() == hostile
    assert page.locator('#att-sujet [translate="no"]').text_content() == "Kestrel"


def test_les_graduations_et_leurs_deux_unites(ecran):
    attendus = {0: (["0", "10"], ["0", "33"]), 54: (["0", "20", "40", "60"], ["0", "66", "131", "197"]),
                600: (["0", "200", "400", "600"], ["0", "656", "1 312", "1 969"]),
                1500: (["0", "500", "1 000", "1 500"], ["0", "1 640", "3 281", "4 921"])}
    liste = [_atterrissage(hmax=float(h), t=1000.0 + i, ecart=(8.6, 640.0 if h == 1500 else 40.0))
             for i, h in enumerate(attendus)]
    page = ecran(liste).page
    ouvrir_fenetre(page)
    for i, (hmax, (metres, pieds)) in enumerate(attendus.items()):
        page.locator("#att-corps [data-att-choix]").nth(i).click()
        assert echelles(page, "h") == [metres, pieds], hmax
        assert echelles(page, "v") == [["0", "50", "100", "150"], ["0", "27", "54", "81"]]
    # L'écart de 640 m : l'axe s'arrête à 200 m, la courbe sort du cadre, ses points hors cadre ne sont pas posés.
    assert echelles(page, "a") == [["200 G", "axe", "200 D"]]
    ecarts = page.locator('#att-corps figure[aria-labelledby="att-g-a"]')
    hauteurs = page.locator('#att-corps figure[aria-labelledby="att-g-h"]')
    assert 0 < ecarts.locator(".att-p").count() < hauteurs.locator(".att-p").count()
    assert mots(page.locator("#att-corps .att-axe span")) == [
        "3 000 m", "2 500 m", "2 000 m", "1 500 m", "1 000 m", "500 m", "toucher"]
    assert page.locator("#att-corps figure .att-ref").count() == 2        # la pente de 3° et l'axe
    for figure in page.get_by_role("figure").all():
        assert figure.locator("figcaption").text_content()
    assert page.locator("#att-corps figure svg:not([aria-hidden='true'])").count() == 0
