"""Lot « Plusieurs serveurs DCS : l'écran » -- l'onglet Serveur DCS du Centre dans un vrai navigateur, à deux largeurs.

Hors ligne : le navigateur reçoit les fichiers de `app/static` tels quels, les lectures du démarrage sont factices, et
chaque appel à `/api/command/agent` passe aux vraies routes, sur la base en mémoire de `test_agent_serveurs`. Sauté sans
Playwright ou sans Chromium (la suite n'en dépend pas) ; `PLAYWRIGHT_BROWSERS_PATH/chromium` sert de repli.
"""
from __future__ import annotations

import json
import mimetypes
import os
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import unquote, urlsplit

import pytest

import test_agent_serveurs as serveurs_dcs
from test_agent_serveurs import CENTRE, PILOTE, VERSIONS, AgentServeur, ajouter, bearer, cookie_de_session, lire_les_ordres

from app.main import _INDEX_HTML

banc = serveurs_dcs.banc   # la même fixture : la vraie App sur la base en mémoire

playwright = pytest.importorskip("playwright.sync_api")
expect = playwright.expect

STATIQUE = Path(__file__).resolve().parent.parent / "app" / "static"
ORIGINE = "http://rr.test"
LARGEURS = pytest.mark.parametrize("largeur", [390, 1280])
HORS_LIGNE = ["--no-proxy-server", "--host-resolver-rules=MAP * ~NOTFOUND"]   # le navigateur n'appelle rien de lui-même
EQUIPEMENT = {"designation": "Ready Room", "full_name": None, "period": None, "sigle": None, "tag": "Ready Room", "emblem_sha": None}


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
def ecran(banc, navigateur):
    """`ecran(largeur, pilote=False)` ouvre l'onglet Serveur DCS. `.appels` : les appels à `/api/command/agent` ;
    `.refus` : des réponses à rendre à la place de la route, par `"MÉTHODE chemin"`, une seule fois ; `.jetons` : les
    jetons en clair que les routes ont rendus, dans l'ordre."""
    contextes, erreurs = [], []

    def ouvrir(largeur, *, pilote=False):
        moi = {"id": "111", "name": "Kestrel", "avatar_hash": None, "lang": "fr", "squadron": None,
               "capabilities": ["agent.pilot", "command.access"], "is_admin": not pilote, "name_prefixes": [],
               "wing": EQUIPEMENT, "command_rank": None, "invite": None, "fuseau": "Europe/Paris",
               "tuiles_partagees": "", "escadrilles_amies": []}
        if pilote:
            banc.acteur["user"] = PILOTE
            banc.centre.headers["cookie"] = cookie_de_session(PILOTE)
        vu = SimpleNamespace(appels=[], refus={}, jetons=[])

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
                return route.fulfill(status=200, body=fichier.read_bytes(),
                                     content_type=mimetypes.guess_type(fichier.name)[0] or "application/octet-stream")
            if chemin.startswith(CENTRE):
                adresse = chemin + (f"?{url.query}" if url.query else "")
                vu.appels.append(f"{requete.method} {adresse}")
                refus = vu.refus.pop(f"{requete.method} {chemin}", None)
                if refus:
                    return rendre({"detail": refus}, 409)
                r = banc.centre.request(requete.method, adresse, content=requete.post_data_buffer,
                                        headers={"content-type": "application/json"} if requete.post_data_buffer else {})
                if requete.method == "POST" and r.is_success and "jeton" in r.json():
                    vu.jetons.append(r.json()["jeton"])
                return route.fulfill(status=r.status_code, content_type="application/json", body=r.content)
            fixes = {"/api/me": moi, "/api/version": {"version": "essai"}, "/api/seen": {"previous": None},
                     "/api/referentiels/libelles": {"types": {}, "armes": {}}, "/api/events": [],
                     "/api/hebdo": {"current_week": {"start": "2026-10-05", "end": "2026-10-11", "occurrences": []},
                                    "next_week": {"start": "2026-10-12", "end": "2026-10-18", "occurrences": []},
                                    "members": []}}
            if chemin in fixes:
                return rendre(fixes[chemin])
            return rendre({"detail": "Introuvable."}, 404)

        contexte = navigateur.new_context(viewport={"width": largeur, "height": 900}, locale="fr-FR")
        contextes.append(contexte)
        page = contexte.new_page()
        page.set_default_timeout(8000)
        page.on("pageerror", lambda e: erreurs.append(str(e)))
        page.route("**/*", repondre)
        page.goto(ORIGINE + "/#centre/serveur")
        expect(page.locator("#cc-srv-ordres")).to_be_visible()
        deplier(page)
        vu.page = page
        return vu

    yield ouvrir
    for contexte in contextes:
        contexte.close()
    assert erreurs == []


def deplier(page):
    page.evaluate("""() => document.querySelectorAll('#view-cc-serveur [data-fold][aria-expanded="false"]')
        .forEach(x => x.click())""")
    expect(page.locator('#view-cc-serveur [data-fold][aria-expanded="false"]')).to_have_count(0)


def relire(page):
    """La relecture sans attendre ses 10 s : le retour de l'onglet la relance aussitôt."""
    with page.expect_response(lambda r: r.url.endswith(CENTRE) and r.request.method == "GET"):
        page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")


def bloc(page, boite, ident):
    return page.locator(f'#{boite} .cc-agent-srv[data-serveur="{ident}"]')


def geste(zone, acte):
    return zone.locator(f'[data-act="{acte}"]')


def ecritures(vu):
    return [a for a in vu.appels if not a.startswith("GET ")]


def montre_le_jeton_rendu(vu, zone):
    """Le premier champ de `zone` porte le dernier jeton qu'une route a rendu."""
    champ = zone.locator("input").first
    expect(champ).to_be_visible()                                         # la route a répondu avant qu'on la lise
    assert len(vu.jetons[-1]) > 20
    expect(champ).to_have_value(vu.jetons[-1])


def sans_debordement(page):
    assert page.evaluate("document.documentElement.scrollWidth - innerWidth") <= 0
    dehors = page.evaluate("""() => [...document.querySelectorAll('#cc-srv-jeton *, #cc-srv-version *')].filter(e => {
        const r = e.getBoundingClientRect(), b = e.closest('.cc-block').getBoundingClientRect();
        return r.width && r.right > b.right + 1; }).map(e => e.tagName + '.' + e.className)""")
    assert dehors == []


@LARGEURS
def test_ajouter_un_deuxieme_puis_un_troisieme_serveur(banc, ecran, largeur):
    ajouter(banc, "Alpha")
    vu = ecran(largeur)
    page, boite = vu.page, vu.page.locator("#cc-srv-jeton")
    expect(boite).to_contain_text("Jeton de l'agent")
    geste(boite, "agent-ajouter").click()
    champ = page.locator("#cc-agent-nom")
    expect(champ).to_be_focused()
    champ.press("Enter")
    expect(boite.locator(".champ-erreur")).to_have_text("Nom requis.")
    champ.fill("Alpha")
    expect(boite.locator(".champ-erreur")).to_have_count(0)
    champ.press("Enter")
    expect(boite.locator(".champ-erreur")).to_have_text("Un serveur porte déjà ce nom.")
    assert ecritures(vu) == []
    champ.fill("<b>Bravo")
    geste(boite, "agent-saisie-ok").click()
    expect(boite).to_contain_text("Serveurs et jetons")
    second = bloc(page, "cc-srv-jeton", 2)
    expect(second.locator(".srv-grp")).to_have_text("<b>Bravo")          # échappé, jamais une balise
    montre_le_jeton_rendu(vu, second)
    expect(bloc(page, "cc-srv-jeton", 1).locator("input")).to_have_count(0)
    assert ecritures(vu) == [f"POST {CENTRE}/serveurs"]

    geste(boite, "agent-ajouter").click()
    vu.refus[f"POST {CENTRE}/serveurs"] = "Refus du serveur."
    page.locator("#cc-agent-nom").fill("Charlie")
    page.locator("#cc-agent-nom").press("Enter")
    expect(boite.locator(".champ-erreur")).to_have_text("Refus du serveur.")
    expect(page.locator("#cc-agent-nom")).to_have_value("Charlie")
    page.locator("#cc-agent-nom").press("Enter")
    expect(bloc(page, "cc-srv-jeton", 3).locator("input").first).to_be_visible()
    expect(second.locator("input")).to_have_count(2)                     # le jeton du deuxième, sous sa bande, reste
    expect(page.locator("#cc-srv-version .cc-agent-srv")).to_have_count(3)
    page.keyboard.press("Tab")
    sans_debordement(page)


@LARGEURS
def test_renommer_remplacer_retirer_avec_le_calque_qui_passe(banc, ecran, largeur):
    ajouter(banc, "Alpha")
    ajouter(banc, "Bravo")
    vu = ecran(largeur)
    page = vu.page
    premier, second = bloc(page, "cc-srv-jeton", 1), bloc(page, "cc-srv-jeton", 2)
    geste(second, "agent-renommer").click()
    champ = page.locator("#cc-agent-nom")
    expect(champ).to_have_value("Bravo")
    champ.press("Enter")                                                  # inchangé : sans appel
    expect(champ).to_have_count(0)
    assert ecritures(vu) == []
    geste(second, "agent-renommer").click()
    champ.press("Escape")
    expect(geste(second, "agent-renommer")).to_be_focused()
    geste(second, "agent-renommer").click()
    champ.fill("Charlie")
    champ.press("Enter")
    expect(second.locator(".srv-grp")).to_have_text("Charlie")

    geste(premier, "agent-remplacer").click()
    expect(premier.locator(".rr-confirm.danger")).to_contain_text("Alpha")
    geste(premier, "agent-conf-annuler").press("Escape")
    expect(premier.locator(".rr-confirm")).to_have_count(0)
    expect(geste(premier, "agent-remplacer")).to_be_focused()
    geste(premier, "agent-remplacer").click()
    geste(premier, "agent-conf-ok").click()
    montre_le_jeton_rendu(vu, premier)
    expect(geste(premier, "agent-remplacer")).to_be_focused()

    geste(premier, "agent-retirer").click()
    expect(premier.locator(".rr-confirm.danger")).to_contain_text("viendront de « Charlie »")
    sans_debordement(page)
    geste(premier, "agent-conf-ok").click()
    boite = page.locator("#cc-srv-jeton")
    expect(boite).to_contain_text("Jeton de l'agent")                     # retour à un seul serveur
    expect(boite.locator(".cc-agent-srv")).to_have_count(0)
    expect(geste(boite, "agent-ajouter")).to_be_focused()
    assert ecritures(vu) == [f"PUT {CENTRE}/serveurs/2", f"POST {CENTRE}/jeton?serveur=1", f"DELETE {CENTRE}/serveurs/1"]


@LARGEURS
def test_sans_jeton_ordre_au_serveur_choisi_et_calque(banc, ecran, largeur):
    ajouter(banc, "Alpha")
    ajouter(banc, "Bravo")
    banc.centre.delete(CENTRE + "/jeton?serveur=2")
    vu = ecran(largeur)
    page = vu.page
    second = bloc(page, "cc-srv-jeton", 2)
    expect(second.locator(".cc-note.deny")).to_contain_text("Aucun jeton")
    expect(geste(second, "agent-remplacer")).to_have_count(0)

    ordres = page.locator("#cc-srv-ordres")
    choix = geste(ordres, "agent-ordre-serveur")
    expect(choix).to_have_value("1")
    choix.select_option("2")
    # Lot « Le diagnostic de l'agent » : quatre ordres ; sans jeton actif, le quatrième est grisé comme les autres, sans aide.
    expect(ordres.locator('[data-act="agent-ordre"]:disabled')).to_have_count(4)
    expect(ordres.locator("#cc-agent-diag-requis")).to_have_count(0)
    choix.select_option("1")
    ordres.locator('[data-act="agent-ordre"][data-type="rrlog"]').click()
    expect(ordres.locator("td").filter(has_text="Alpha")).to_have_count(1)
    assert ecritures(vu) == [f"POST {CENTRE}/ordres?serveur=1"]

    geste(second, "agent-emettre").click()                                # sans confirmation
    montre_le_jeton_rendu(vu, second)
    calque = geste(page.locator("#cc-srv-jeton"), "agent-calque")
    expect(calque).to_have_value("1")
    calque.select_option("2")
    note = page.locator("#cc-srv-jeton .rr-confirm")
    expect(note).to_contain_text("Bravo")
    expect(note.locator(".btn-danger")).to_have_count(0)
    geste(note, "agent-conf-ok").click()
    expect(note).to_have_count(0)
    expect(calque).to_have_value("2")
    expect(calque).to_be_focused()
    assert ecritures(vu)[1:] == [f"POST {CENTRE}/jeton?serveur=2", f"PUT {CENTRE}/calque?serveur=2"]
    assert [s.fournit_calque for s in banc.db[AgentServeur]] == [False, True]
    sans_debordement(page)


@LARGEURS
def test_designer_et_changer_le_mode_d_un_serveur_sans_l_autre(banc, ecran, largeur):
    for s in (ajouter(banc, "Alpha"), ajouter(banc, "Bravo")):
        r = banc.client.get("/api/agent/version", headers=bearer(s.jeton, **{
            "X-RR-Agent-Version": VERSIONS[0], "X-RR-Agent-Mode": "prevenir", "X-RR-Agent-Pilotage": "1",
            "X-RR-Agent-Etat": "disponible" if s.nom == "Alpha" else "a-jour"}))
        assert r.status_code == 200
        lire_les_ordres(banc, s.jeton, **{"X-RR-Agent-Pilotage-Serveur": "1" if s.nom == "Alpha" else "0"})
    vu = ecran(largeur)
    page = vu.page
    expect(bloc(page, "cc-srv-jeton", 1)).to_contain_text("Pilotage du serveur : autorisé.")
    expect(bloc(page, "cc-srv-jeton", 2)).to_contain_text("non autorisé")
    premier, second = bloc(page, "cc-srv-version", 1), bloc(page, "cc-srv-version", 2)
    # La boîte redessinée : « dernier appel » quitte la bande du serveur pour le pied, « Désigner » disparaît (choisir ouvre
    # la note) et le mode passe de la liste aux deux boutons joints.
    expect(premier.locator(".srv-grp")).to_have_text("Alpha")
    expect(premier.locator(".av-pied")).to_contain_text("dernière vérification")
    expect(geste(second, "agent-maj-designer")).to_have_count(0)
    geste(second, "agent-maj-choix").select_option(VERSIONS[1])
    geste(second, "agent-maj-conf-ok").click()
    expect(second.locator(".rr-confirm")).to_have_count(0)
    automatique, manuel = (second.locator(f'[data-mode="{m}"]') for m in ("automatique", "prevenir"))
    automatique.click()
    expect(automatique).to_be_enabled()
    expect(automatique).to_have_attribute("aria-pressed", "true")
    expect(manuel).to_have_attribute("aria-pressed", "false")
    expect(geste(premier, "agent-maj-choix")).to_have_value("")
    for bouton in geste(premier, "agent-maj-mode").all():
        expect(bouton).to_be_disabled()                                   # aucune désignée
    assert ecritures(vu) == [f"PUT {CENTRE}/version?serveur=2", f"PUT {CENTRE}/mode?serveur=2"]
    sans_debordement(page)


def test_une_relecture_pendant_la_saisie(banc, ecran):
    ajouter(banc, "Alpha")
    ajouter(banc, "Bravo")
    vu = ecran(1280)
    page = vu.page
    geste(bloc(page, "cc-srv-jeton", 1), "agent-remplacer").click()
    geste(bloc(page, "cc-srv-jeton", 1), "agent-conf-ok").click()
    montre_le_jeton_rendu(vu, bloc(page, "cc-srv-jeton", 1))
    choix = geste(bloc(page, "cc-srv-version", 2), "agent-maj-choix")
    choix.select_option(VERSIONS[1])                                      # choisie, pas encore désignée
    geste(bloc(page, "cc-srv-jeton", 1), "agent-remplacer").click()       # la confirmation reste ouverte
    confirmation = page.locator("#cc-srv-jeton .rr-confirm.danger")
    expect(confirmation).to_contain_text("Alpha")
    geste(page.locator("#cc-srv-jeton"), "agent-ajouter").click()
    champ = page.locator("#cc-agent-nom")
    champ.fill("Delta")
    banc.centre.put(CENTRE + "/serveurs/2", json={"nom": "Renommé ailleurs"})
    relire(page)
    expect(bloc(page, "cc-srv-jeton", 2).locator(".srv-grp")).to_have_text("Renommé ailleurs")
    expect(champ).to_have_value("Delta")
    expect(champ).to_be_focused()
    expect(confirmation).to_contain_text("Alpha")
    expect(choix).to_have_value(VERSIONS[1])
    expect(bloc(page, "cc-srv-jeton", 1).locator("input").first).to_have_value(vu.jetons[-1])
    banc.centre.delete(CENTRE + "/serveurs/2")                            # retiré ailleurs : son bloc part, sans erreur
    relire(page)
    expect(page.locator("#cc-srv-jeton .cc-agent-srv[data-serveur]")).to_have_count(0)
    expect(champ).to_have_value("Delta")
    expect(confirmation).to_be_visible()                                  # « Remplacer » existe aussi à un serveur
    expect(page.locator("#cc-srv-jeton .cc-note.deny")).to_have_count(0)


def test_un_geste_qui_n_existe_plus_se_ferme_a_la_relecture(banc, ecran):
    ajouter(banc, "Alpha")
    vu = ecran(1280)
    page, boite = vu.page, vu.page.locator("#cc-srv-jeton")
    confirmation, champ = boite.locator(".rr-confirm"), page.locator("#cc-agent-nom")
    geste(boite, "agent-revoquer").click()
    expect(confirmation).to_be_visible()
    bravo = ajouter(banc, "Bravo")                                        # ajouté ailleurs : « Révoquer » n'est plus
    relire(page)
    expect(bloc(page, "cc-srv-jeton", bravo.id)).to_be_visible()
    expect(confirmation).to_have_count(0)
    geste(bloc(page, "cc-srv-jeton", 1), "agent-retirer").click()
    geste(bloc(page, "cc-srv-jeton", 1), "agent-renommer").click()
    expect(confirmation).to_be_visible()
    expect(champ).to_have_value("Alpha")
    banc.centre.delete(f"{CENTRE}/serveurs/{bravo.id}")                   # retour à un serveur : les deux se ferment
    relire(page)
    expect(boite.locator(".cc-agent-srv")).to_have_count(0)
    expect(confirmation).to_have_count(0)
    expect(champ).to_have_count(0)
    charlie = ajouter(banc, "Charlie")                                    # de nouveau deux : rien ne se rouvre
    relire(page)
    expect(bloc(page, "cc-srv-jeton", charlie.id)).to_be_visible()
    expect(confirmation).to_have_count(0)
    expect(champ).to_have_count(0)
    assert ecritures(vu) == []


def test_a_zero_serveur_puis_le_focus_survit_aux_redessins(banc, ecran):
    vu = ecran(390)
    page, boite = vu.page, vu.page.locator("#cc-srv-jeton")
    expect(page.locator("#cc-srv-version")).to_contain_text("Version de l'agent")
    geste(boite, "agent-emettre").click()
    montre_le_jeton_rendu(vu, boite)
    assert ecritures(vu) == [f"POST {CENTRE}/jeton"]

    def ordre_pose_ailleurs():
        assert banc.centre.post(CENTRE + "/ordres", json={"type": "rrlog"}).status_code == 201

    for _ in range(6):
        ordre_pose_ailleurs()
    relire(page)
    ordres = page.locator("#cc-srv-ordres")
    geste(ordres, "agent-ordres-tout").click()                            # « Afficher les 6 », au téléphone
    rangee = page.locator("#cc-agent-ordres-suite")
    expect(rangee).to_be_focused()
    ordre_pose_ailleurs()
    relire(page)
    expect(ordres.locator("tbody tr")).to_have_count(7)
    expect(rangee).to_be_focused()
    replier = ordres.locator(".ui-foldic")
    replier.focus()
    ordre_pose_ailleurs()
    relire(page)
    expect(ordres.locator("tbody tr")).to_have_count(8)
    expect(replier).to_be_focused()


def test_le_pilote_de_l_agent_choisit_son_serveur(banc, ecran):
    ajouter(banc, "Alpha")
    ajouter(banc, "Bravo")
    vu = ecran(390, pilote=True)
    page = vu.page
    for boite in ("cc-srv-jeton", "cc-srv-version", "cc-srv-recus"):
        expect(page.locator(f"#{boite}")).to_have_count(0)
    ordres = page.locator("#cc-srv-ordres")
    geste(ordres, "agent-ordre-serveur").select_option("2")
    ordres.locator('[data-act="agent-ordre"][data-type="agent-maj"]').click()
    expect(ordres.locator("td").filter(has_text="Bravo")).to_have_count(1)
    assert ecritures(vu) == [f"POST {CENTRE}/ordres?serveur=2"]
    assert page.evaluate("document.documentElement.scrollWidth - innerWidth") <= 0
