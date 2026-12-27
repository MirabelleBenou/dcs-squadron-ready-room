"""Lot « La Planification plus lisible » -- la Planche et le Tableau hebdo dans un vrai navigateur.

Hors ligne : le navigateur reçoit les fichiers de `app/static` tels quels et des réponses factices ; le flux temps réel
est une doublure et l'horloge est figée. Sauté sans Playwright ou sans Chromium ; `PLAYWRIGHT_BROWSERS_PATH/chromium`
sert de repli. Le dernier test, hors navigateur, lit les sources.
"""
from __future__ import annotations

import datetime as dt
import json
import mimetypes
import os
import re
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, unquote, urlsplit

import pytest

from app.main import _INDEX_HTML

STATIQUE = Path(__file__).resolve().parent.parent / "app" / "static"
ORIGINE = "http://rr.test"
HORS_LIGNE = ["--no-proxy-server", "--host-resolver-rules=MAP * ~NOTFOUND"]
MOI = "700000000000000901"
FLUX = "window.EventSource = class { constructor(){ window.__flux = this; } close(){} };"
TITRES = ["Raid sur la base aérienne, frappe de piste et couverture haute",
          "Campagne des plaines du nord, mission cinq de reconnaissance armée",
          "Entraînement au ravitaillement en vol de nuit par mauvais temps",
          "Jeu libre du dimanche avec les escadrilles amies et les invités",
          "Convoi"]
TYPES = ["mission", "campagne", "entrainement", "jeulibre", "mission"]


def occurrence(jour, rang=0, *, titre=None, reponses=(5, 2, 2), mienne="present", cree="2020-01-01T00:00:00+00:00",
               recurrent=False):
    """Une occurrence du jour `AAAA-MM-JJ` ; `rang` choisit le type, le titre et l'heure."""
    return {"event_id": f"E{jour}-{rang}", "occ_date": jour, "type": TYPES[rang % len(TYPES)],
            "title": titre or TITRES[rang % len(TITRES)], "start_at_utc": f"{jour}T{18 + rang % 5:02d}:30:00+00:00",
            "duration_min": None, "recurring": recurrent, "prive": False, "created_at": cree, "game_label": "DCS",
            "map_name": "Syria", "my_state": mienne,
            "presence_counts": dict(zip(("present", "maybe", "absent"), reponses))}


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
    """`ecran(evenements, ...)` ouvre la Planche. `.evenements` est relu à chaque lecture ; `.panne` (vrai) fait
    répondre 500 à `/api/events`, `.panne_hebdo` à `/api/hebdo` ; `.retenues` (une liste) retient les réponses aux
    lectures d'un mois, sous la forme `(de, au, route)`, au lieu de les rendre."""
    contextes, erreurs = [], []

    def ouvrir(evenements=(), *, largeur=1600, hauteur=900, langue="fr", theme="light", jour="2026-12-15",
               hebdo=None, panne=False, panne_hebdo=False, adresse="#planif"):
        moi = {"id": MOI, "name": "Kestrel", "avatar_hash": None, "lang": langue, "squadron": None,
               "capabilities": [], "is_admin": False, "name_prefixes": [], "command_rank": None, "invite": None,
               "wing": {"designation": "Ready Room", "full_name": None, "period": None, "sigle": None,
                        "tag": "Ready Room", "emblem_sha": None},
               "fuseau": "Europe/Paris", "tuiles_partagees": "", "escadrilles_amies": []}
        vide = {"start": "2026-12-14", "end": "2026-12-20", "occurrences": []}
        fixes = {"/api/me": moi, "/api/version": {"version": "essai"},
                 "/api/seen": {"previous": "2026-12-01T00:00:00+00:00"},
                 "/api/referentiels/libelles": {"types": {}, "armes": {}}}
        vu = SimpleNamespace(evenements=list(evenements), panne=panne, panne_hebdo=panne_hebdo, retenues=None,
                             hebdo=hebdo or {"current_week": vide, "next_week": vide, "members": []}, demandes=[])

        def rendre(route, corps, statut=200):
            route.fulfill(status=statut, content_type="application/json", body=json.dumps(corps))

        def periode(de, au):
            return [o for o in vu.evenements if de <= o["occ_date"] <= au]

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
            if chemin == "/api/events":
                requete = parse_qs(url.query)
                de, au = requete["from"][0], requete["to"][0]
                vu.demandes.append((de, au))
                if vu.retenues is not None and (dt.date.fromisoformat(au) - dt.date.fromisoformat(de)).days >= 27:
                    vu.retenues.append((de, au, route))
                    return None
                if vu.panne:
                    return rendre(route, {"detail": "Panne."}, 500)
                return rendre(route, periode(de, au))
            if chemin == "/api/hebdo":
                if vu.panne_hebdo:
                    return rendre(route, {"detail": "Panne."}, 500)
                return rendre(route, vu.hebdo)
            if chemin in fixes:
                return rendre(route, fixes[chemin])
            return rendre(route, {"detail": "Introuvable."}, 404)

        contexte = navigateur.new_context(viewport={"width": largeur, "height": hauteur}, has_touch=largeur < 1024,
                                          color_scheme=theme, locale="fr-FR" if langue == "fr" else "en-GB",
                                          timezone_id="Europe/Paris")
        contextes.append(contexte)
        page = contexte.new_page()
        page.set_default_timeout(8000)
        page.on("pageerror", lambda e: erreurs.append(str(e)))
        page.add_init_script(FLUX)
        page.clock.set_fixed_time(dt.datetime.fromisoformat(jour + "T12:00:00+01:00"))
        page.route("**/*", repondre)
        page.goto(f"{ORIGINE}/{adresse}")
        page.wait_for_selector("#screen-app:not(.hidden) #cal-grid .cal-day", state="attached")
        page.evaluate("document.fonts.ready")
        vu.page, vu.rendre, vu.periode = page, rendre, periode
        return vu

    yield ouvrir
    for contexte in contextes:
        contexte.close()
    assert erreurs == []


def mois(annee_mois, effectifs=(1, 2, 3, 5)):
    """Un mois où les jours portent tour à tour 1, 2, 3 et 5 évènements aux titres longs ; un jour sur cinq reste
    sans réponse comptée."""
    occs = []
    for n in range(1, 29):
        jour = f"{annee_mois}-{n:02d}"
        for rang in range(effectifs[n % len(effectifs)]):
            reponses = (0, 0, 0) if n % 5 == 0 else (5, 2, 2)
            occs.append(occurrence(jour, rang, reponses=reponses, recurrent=rang == 2,
                                   cree="2026-12-10T00:00:00+00:00" if rang == 0 else "2020-01-01T00:00:00+00:00"))
    return occs


# Chaque case du mois : ce qu'elle montre, ce qui en dépasse, ce qui est coupé en hauteur.
CASES = """() => [...document.querySelectorAll('#cal-grid .cal-day:not(.outside)')].map(c => {
  const vu = e => e.getClientRects().length > 0, boite = c.getBoundingClientRect();
  const chips = [...c.querySelectorAll('.cal-chip')], montrees = chips.filter(vu);
  const plus = [...c.querySelectorAll('.cal-more, .cal-replie')].filter(vu).map(e =>
    e.classList.contains('cal-more') ? e.textContent : getComputedStyle(e, '::after').content.replaceAll('"', ''))
    .filter(x => x && x !== 'none' && x !== 'normal');
  const dehors = [...c.querySelectorAll('.cal-daynum, .cal-chip, .cal-more, .cal-replie, .cal-presence')].filter(vu)
    .filter(e => { const r = e.getBoundingClientRect(); return r.bottom > boite.bottom - .5 || r.right > boite.right + .5; })
    .map(e => e.className);
  const coupes = [];
  montrees.forEach(chip => {
    const r = chip.getBoundingClientRect();
    if(chip.scrollHeight > chip.clientHeight + 1) coupes.push('étiquette');
    chip.querySelectorAll('.mr-time, .mr-titre').forEach(t => {
      const s = t.getBoundingClientRect(), ligne = parseFloat(getComputedStyle(t).lineHeight) * r.width / chip.offsetWidth;
      if(s.top < r.top - .5 || s.bottom > r.bottom + .5 || s.height < ligne - 1
         || Math.abs(s.height / ligne - Math.round(s.height / ligne)) * ligne > 1) coupes.push(t.className);
    });
  });
  const presence = c.querySelector('.cal-presence');
  if(presence && vu(presence) && (presence.scrollHeight > presence.clientHeight + 1
     || presence.scrollWidth > presence.clientWidth + 1)) coupes.push('présences');
  return {jour: c.querySelector('.cal-daynum').textContent, total: chips.length, montrees: montrees.length, plus,
          dehors, coupes, presence: !!presence && vu(presence), haut: Math.round(boite.height),
          titres: chips.map(x => x.title)};
})"""


def test_au_grand_ecran_aucune_etiquette_n_est_tranchee(ecran):
    for annee_mois, semaines in (("2026-12", 5), ("2027-05", 6)):
        occs = mois(annee_mois)
        attendu = {n: sum(o["occ_date"] == f"{annee_mois}-{n:02d}" for o in occs) for n in range(1, 29)}
        # À chaque taille, la feuille du mois remplit aussi la première colonne de la Planche.
        for largeur, hauteur, langue in ((1600, 900, "fr"), (1920, 1080, "fr"), (2560, 1440, "en")):
            page = ecran(occs, largeur=largeur, hauteur=hauteur, langue=langue, jour=annee_mois + "-15").page
            page.wait_for_selector("#cal-grid .cal-chip")
            assert page.locator("#cal-grid .cal-day").count() == semaines * 7
            feuille, colonne = page.evaluate("""() => {
              const planche = document.querySelector('#view-planche');
              return [planche.querySelector('.stage').offsetWidth,
                      parseFloat(getComputedStyle(planche).gridTemplateColumns)];
            }""")
            assert abs(feuille - colonne) <= 1, (annee_mois, largeur, feuille, colonne)
            for case, n in zip(page.evaluate(CASES), range(1, 29)):
                repere = (annee_mois, largeur, n, case)
                assert case["dehors"] == [] and case["coupes"] == [], repere
                assert len(case["plus"]) <= 1, repere
                assert case["montrees"] >= 1, repere
                assert case["montrees"] + sum(int(x) for x in case["plus"]) == attendu[n], repere
                assert case["titres"] == TITRES[:len(case["titres"])], repere


def flux(page, portee="events"):
    """Le signal du flux temps réel : l'écran relit."""
    page.evaluate("p => window.__flux.onmessage({data: JSON.stringify({type: 'invalidate', scope: p})})", portee)


def attendre(page, condition):
    for _ in range(100):
        if condition():
            return
        page.wait_for_timeout(50)
    assert condition()


def semaines(courante, suivante=()):
    """La réponse de `/api/hebdo` : des occurrences où le pilote connecté s'est dit présent."""
    occs = [[dict(o, states={MOI: "present"}, choices={}) for o in liste] for liste in (courante, suivante)]
    return {"current_week": {"start": "2026-12-14", "end": "2026-12-20", "occurrences": occs[0]},
            "next_week": {"start": "2026-12-21", "end": "2026-12-27", "occurrences": occs[1]},
            "members": [{"id": MOI, "name": "Kestrel", "squadron": "CHARLIE-33"}]}


def test_la_panne_du_mois_se_dit_et_se_reessaie(ecran):
    from playwright.sync_api import expect
    vu = ecran([occurrence("2026-12-15", titre="Convoi")], panne=True)
    page = vu.page
    cadre = page.locator("#planche-erreur .rr-etat-erreur")
    bouton = cadre.get_by_role("button", name="Réessayer")
    expect(cadre).to_be_visible()
    expect(page.locator("#cal-grid")).to_be_hidden()
    expect(page.locator("#toast.show")).to_have_count(0)
    expect(page.locator("#month-label")).to_have_text("Décembre 2026")
    expect(page.locator("#planche-erreur[aria-busy]")).to_have_count(0)
    # Le même échec après un « Réessayer » : le bouton reprend le focus.
    avant = len(vu.demandes)
    bouton.click()
    attendre(page, lambda: len(vu.demandes) > avant)
    expect(page.locator("#planche-erreur[aria-busy]")).to_have_count(0)
    expect(bouton).to_be_focused()
    # La barre d'outils sert encore : un autre mois recharge, et la vue Semaine montre le même cadre.
    page.locator("#month-next").click()
    expect(page.locator("#month-label")).to_have_text("Janvier 2027")
    expect(cadre).to_be_visible()
    assert ("2026-12-28", "2027-01-31") in vu.demandes
    page.locator('.view-toggle [data-viewmode="week"]').click()
    expect(cadre).to_be_visible()
    expect(page.locator("#week-strip")).to_be_hidden()
    page.locator('.view-toggle [data-viewmode="month"]').click()
    page.locator("#month-prev").click()
    expect(page.locator("#month-label")).to_have_text("Décembre 2026")
    vu.panne = False
    bouton.click()
    expect(cadre).to_have_count(0)
    expect(page.locator("#cal-grid")).to_be_visible()
    expect(page.locator("#cal-grid .cal-chip")).to_have_attribute("title", "Convoi")
    # Au téléphone, le cadre prend la place de l'agenda.
    page = ecran(panne=True, largeur=390, hauteur=844).page
    expect(page.locator("#planche-erreur .rr-etat-erreur")).to_be_visible()
    expect(page.locator("#agenda-list")).to_be_hidden()


def test_la_panne_du_tableau_hebdo_se_dit_et_se_reessaie(ecran):
    from playwright.sync_api import expect
    vu = ecran(panne_hebdo=True, hebdo=semaines([occurrence("2026-12-15", titre="Convoi")]))
    page = vu.page
    page.locator('.topbar-nav [data-view="hebdo"]').click()
    cadre = page.locator("#hebdo-sections .rr-etat-erreur")
    bouton = cadre.get_by_role("button", name="Réessayer")
    expect(cadre).to_be_visible()
    expect(page.locator("#toast.show")).to_have_count(0)
    bouton.click()
    expect(page.locator("#hebdo-sections[aria-busy]")).to_have_count(0)
    expect(bouton).to_be_focused()
    vu.panne_hebdo = False
    bouton.click()
    expect(page.locator("#hebdo-sections .hebdo-section")).to_have_count(2)
    expect(cadre).to_have_count(0)


def test_un_rafraichissement_rate_garde_l_ecran(ecran):
    from playwright.sync_api import expect
    vu = ecran([occurrence("2026-12-15", titre="Convoi")],
               hebdo=semaines([occurrence("2026-12-15", titre="Convoi")]))
    page = vu.page
    expect(page.locator("#cal-grid .cal-chip")).to_be_visible()
    vu.panne = True
    flux(page)
    expect(page.locator("#toast.erreur")).to_be_visible()
    expect(page.locator("#cal-grid .cal-chip")).to_be_visible()
    expect(page.locator("#planche-erreur .rr-etat")).to_have_count(0)
    page.locator("#toast").click()
    vu.panne = False
    page.locator('.topbar-nav [data-view="hebdo"]').click()
    expect(page.locator("#hebdo-sections .hebdo-card-title")).to_have_text("Convoi")
    vu.panne_hebdo = True
    flux(page)
    expect(page.locator("#toast.erreur")).to_be_visible()
    expect(page.locator("#hebdo-sections .hebdo-card-title")).to_have_text("Convoi")
    expect(page.locator("#hebdo-sections .rr-etat")).to_have_count(0)


def test_la_reponse_en_retard_d_un_autre_mois_est_ignoree(ecran):
    from playwright.sync_api import expect
    vu = ecran([occurrence(f"{m}-12", titre=f"Vol {m}") for m in
                ("2026-12", "2027-01", "2027-02", "2027-03", "2027-04", "2027-05", "2027-06")])
    page = vu.page
    titres = page.locator("#cal-grid .cal-chip .mr-titre")
    libelle = page.locator("#month-label")
    cadre = page.locator("#planche-erreur .rr-etat-erreur")

    def deux_mois_plus_loin():
        vu.retenues = []
        for rang in (1, 2):
            page.locator("#month-next").click()
            attendre(page, lambda: len(vu.retenues) == rang)
        expect(page.locator("#cal-grid")).to_have_attribute("aria-busy", "true")
        return vu.retenues

    def rendre(retenue, statut=200):
        de, au, route = retenue
        with page.expect_response(lambda r: f"from={de}&to={au}" in r.url):
            vu.rendre(route, vu.periode(de, au) if statut == 200 else {"detail": "Panne."}, statut)
        page.wait_for_timeout(150)

    # Un succès en retard ne remplace pas la grille.
    janvier, fevrier = deux_mois_plus_loin()
    rendre(fevrier)
    expect(titres).to_have_text(["Vol 2027-02"])
    expect(page.locator("#cal-grid[aria-busy]")).to_have_count(0)
    rendre(janvier)
    expect(titres).to_have_text(["Vol 2027-02"])
    expect(libelle).to_have_text("Février 2027")
    # Un échec en retard ne se dit pas.
    mars, avril = deux_mois_plus_loin()
    rendre(avril)
    rendre(mars, 500)
    expect(titres).to_have_text(["Vol 2027-04"])
    expect(cadre).to_have_count(0)
    expect(page.locator("#toast.show")).to_have_count(0)
    # Un succès en retard ne remplace pas le cadre du mois demandé ensuite.
    mai, juin = deux_mois_plus_loin()
    rendre(juin, 500)
    rendre(mai)
    expect(cadre).to_be_visible()
    expect(libelle).to_have_text("Juin 2027")


def test_le_tableau_hebdo_passe_a_deux_colonnes_a_l_intermediaire(ecran):
    from playwright.sync_api import expect
    long = TITRES[0]
    hebdo = semaines([occurrence("2026-12-15", r, titre=long if r == 0 else f"Vol {r}") for r in range(3)],
                     [occurrence("2026-12-22", titre="Seul")])
    page = ecran(hebdo=hebdo, largeur=800, hauteur=1100, adresse="#planif/hebdo").page
    assert page.locator("html").get_attribute("data-layout") == "intermediate"
    expect(page.locator("#hebdo-sections .hebdo-card")).to_have_count(4)
    a, b, c, seul = page.evaluate("""() => [...document.querySelectorAll('#hebdo-sections .hebdo-card')]
        .map(c => c.getBoundingClientRect().toJSON())""")
    assert a["y"] == b["y"] and b["x"] - (a["x"] + a["width"]) == pytest.approx(8, abs=.5)
    assert c["x"] == a["x"] and c["y"] > a["y"]
    assert [b["width"], c["width"], seul["width"]] == pytest.approx([a["width"]] * 3, abs=.5)
    assert seul["x"] == a["x"]
    expect(page.locator("#hebdo-sections .hebdo-card-title").first).to_have_attribute("title", long)


def test_les_finitions_du_neuf_du_jour_vide_et_des_compteurs(ecran):
    from playwright.sync_api import expect
    page = ecran([occurrence("2026-12-15", titre="Neuf", cree="2026-12-10T00:00:00+00:00"),
                  occurrence("2026-12-16", titre="Ancien")], jour="2026-12-14").page
    neuf, ancien = (page.locator(f'#cal-grid .cal-chip[title="{t}"]') for t in ("Neuf", "Ancien"))
    expect(neuf).to_have_attribute("aria-label", "Neuf, 19:30, NOUVEAU")
    expect(ancien).to_have_attribute("aria-label", "Ancien, 19:30")
    expect(neuf.locator(".new-dot")).to_have_count(1)
    expect(page.locator("#pl-aside .new-tag")).to_have_text(["NOUVEAU"])
    expect(page.locator("#pl-aside .new-dot")).to_have_count(0)
    assert page.locator("#pl-aside .pl-ev-escadre .p").first.text_content() == "5\u00a0✓"
    assert page.locator("#cal-grid .cp-absent").first.text_content() == "2\u00a0✗"
    page.locator('.view-toggle [data-viewmode="week"]').click()
    expect(page.locator("#week-strip[aria-busy]")).to_have_count(0)
    assert page.evaluate("""() => ['.is-today.empty', '.empty:not(.is-today)'].map(s =>
        getComputedStyle(document.querySelector('#week-strip .agenda-day' + s)).opacity)""") == ["1", "0.5"]


def test_aucun_texte_ne_prend_la_couleur_de_fond_d_absent():
    motif = re.compile(r"(?<![-\w])color\s*:\s*var\(\s*--rsvp-absent\s*[,)]")
    for nom in ("styles.css", "app.js"):
        assert motif.findall((STATIQUE / nom).read_text(encoding="utf-8")) == [], nom
