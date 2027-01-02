"""Lot « Piloter les missions : l'écran » -- la fiche choisie, son panneau, les ordres de mission et le grand écran,
dans un vrai navigateur.

Mêmes fixtures que `test_centre_plusieurs_serveurs` : les fichiers de `app/static` tels quels et les vraies routes, sur la
base en mémoire de `test_agent_serveurs` ; l'agent parle par ses vraies routes. Sauté sans Playwright ou sans Chromium.
"""
from __future__ import annotations

import os
import re
import zipfile
from datetime import timedelta
from pathlib import Path
from urllib.parse import urlsplit

import pytest

import test_agent_serveurs as serveurs_dcs
from app import agent_missions
from app.command import api as centre_api
from app.config import settings
from app.models import AgentJeton, AgentOrdre, AgentServeur
from test_agent_versions import V11, annoncer, designer, releases  # noqa: F401 -- `releases` est une fixture
from test_agent_serveurs import ADMIN, CENTRE, T0, ajouter, bearer
from test_centre_plusieurs_serveurs import LARGEURS, ecran, expect, navigateur, relire, sans_debordement  # noqa: F401 -- fixtures

banc = serveurs_dcs.banc

ANCIENS = "rrlog,agent-maj,agent-version,diagnostic"
AGIR = ("mission-charger", "mission-relancer", "mission-pause", "mission-reprendre", "mission-arreter")
TOUS = ",".join((ANCIENS, *AGIR, "mission-annuler"))
CLE = "DCS.server1"
MISSION = "Foothold Caucasus"
DEPUIS = (T0 - timedelta(minutes=134)).isoformat()
PANNEAU = "#view-cc-serveur .srv-p"


def instance(etat="en-cours", cle=CLE, **plus) -> dict:
    return {"cle": cle, "nom": "Campagne Caucase", "etat": etat, "depuis": DEPUIS, "mission": MISSION, "joueurs": 7,
            "pilotable": True} | plus


def canal(banc, jeton, pilotage="1", annonces=TOUS):
    """Un appel du canal : le pilotage et les ordres que l'agent sait faire ; il emporte les ordres posés."""
    entetes = {"X-RR-Agent-Ordres": annonces}
    if pilotage is not None:
        entetes["X-RR-Agent-Pilotage-Serveur"] = pilotage
    r = banc.client.get("/api/agent/ordres?attente=0", headers=bearer(jeton, **entetes))
    assert r.status_code in (200, 204), r.text
    return r.json()["ordres"] if r.status_code == 200 else []


def etat(banc, jeton, *instances):
    r = banc.client.post("/api/agent/etat", headers=bearer(jeton), json={
        "format": 1, "releve_le": banc.horloge["t"].isoformat(), "instances": list(instances)})
    assert r.status_code == 200, r.text


def brancher(banc, nom, *instances, pilotage="1", annonces=TOUS):
    """Un serveur au registre, son état et son canal."""
    s = ajouter(banc, nom)
    etat(banc, s.jeton, *instances)
    canal(banc, s.jeton, pilotage, annonces)
    return s


def lister(banc, jeton, noms, en_cours=None, cle=CLE, tronquee=False):
    banc.horloge["t"] += timedelta(seconds=1)       # chaque liste a son `change_le`
    r = banc.client.post("/api/agent/missions", headers=bearer(jeton), json={
        "format": 1, "instance": cle, "en_cours": en_cours, "tronquee": tronquee,
        "missions": [{"id": f"m-{n}", "nom": nom} for n, nom in enumerate(noms, 1)]})
    assert r.status_code == 200, r.text


def rendre(banc, jeton, ordre, statut, detail=None):
    r = banc.client.post(f"/api/agent/ordres/{ordre}", headers=bearer(jeton), json={"statut": statut, "detail": detail})
    assert r.status_code == 200, r.text


def etape(banc, ordre, valeur):
    """La base en mémoire ne joue pas le `CASE` de l'étape (`test_agent_missions` le prouve) : elle s'écrit ici."""
    next(o for o in banc.db[AgentOrdre] if o.id == ordre).etape = valeur


def poser(banc, serveur, type_, **plus) -> str:
    corps = {"type": type_, "instance": CLE, "attendue": MISSION, "attendue_depuis": DEPUIS, "preavis_s": 0,
             "langue": "fr"} | plus
    banc.horloge["t"] += timedelta(seconds=1)       # la réponse liste le plus récent d'abord
    r = banc.centre.post(f"{CENTRE}/ordres?serveur={serveur}", json=corps)
    assert r.status_code == 201, r.text
    return r.json()["ordres"]["liste"][0]["id"]


def corps_envoyes(page) -> list:
    envois = []
    page.on("request", lambda r: envois.append(r.post_data_json)
            if r.method == "POST" and "/api/command/agent/ordres" in r.url else None)
    return envois


def fiche(page, serveur, cle=CLE):
    return page.locator(f'#cc-srv-inst .srv-f[data-serveur="{serveur}"][data-cle="{cle}"]')


def ouvrir(page, largeur, serveur):
    """Au compact, aucune fiche n'est choisie à l'ouverture."""
    if largeur < 720:
        fiche(page, serveur).click()
    expect(page.locator(PANNEAU)).to_have_count(1)


def gestes(page):
    return page.locator(PANNEAU + ' > .cc-row:not(.srv-charge) [data-act="agent-srv-geste"]')   # sans « Charger »


def actifs(page) -> list[str]:
    return [b.inner_text().capitalize() for b in gestes(page).all() if b.is_enabled()]


def note(page):
    return page.locator(PANNEAU + " .rr-confirm")


def bande(page):
    return page.locator(PANNEAU + ' .cc-note[role="status"]')


def lectures(vu) -> int:
    return sum(a.startswith(f"GET {CENTRE}/missions") for a in vu.appels)


@LARGEURS
def test_choix_de_la_fiche_et_instance_visee(banc, ecran, largeur):
    a = brancher(banc, "Alpha", instance(mission="<b>gras</b>"))
    b = brancher(banc, "Bravo", instance())          # la même `cle` sur l'autre serveur
    vu = ecran(largeur)
    page = vu.page
    envois = corps_envoyes(page)
    if largeur < 720:
        expect(page.locator(PANNEAU)).to_have_count(0)
        expect(fiche(page, b.id)).to_have_attribute("aria-expanded", "false")
        fiche(page, b.id).click()
        expect(fiche(page, b.id)).to_have_attribute("aria-expanded", "true")
        tel = page.locator(f'[id="{fiche(page, b.id).get_attribute("aria-controls")}"]')
        expect(tel.locator(f'.srv-p[data-serveur="{b.id}"]')).to_be_visible()
        fiche(page, a.id).click()                     # une seule ouverte à la fois
        expect(page.locator(PANNEAU)).to_have_attribute("data-serveur", str(a.id))
        fiche(page, a.id).click()
        expect(page.locator(PANNEAU)).to_have_count(0)
    else:
        expect(page.locator(PANNEAU)).to_have_attribute("data-serveur", str(a.id))
        expect(page.locator("#cc-srv-ici .srv-grp")).to_have_text("Alpha · Campagne Caucase", ignore_case=True)
        assert fiche(page, a.id).get_attribute("aria-expanded") is None
    expect(fiche(page, a.id).locator(".m")).to_have_text("<b>gras</b>")
    ouvrir(page, largeur, a.id)
    expect(page.locator(PANNEAU + " .srv-id")).to_contain_text("<b>gras</b>")
    expect(page.locator("#view-cc-serveur .srv-p b")).to_have_count(0)

    fiche(page, b.id).click()
    expect(fiche(page, b.id)).to_have_attribute("aria-pressed", "true")
    expect(fiche(page, a.id)).to_have_attribute("aria-pressed", "false")
    relire(page)
    expect(page.locator(PANNEAU)).to_have_attribute("data-serveur", str(b.id))
    gestes(page).filter(has_text="Pause").click()
    expect(bande(page)).to_contain_text("Pause · En attente")
    assert f"POST {CENTRE}/ordres?serveur={b.id}" in vu.appels and envois[0]["instance"] == CLE
    assert canal(banc, a.jeton) == [] and [o["type"] for o in canal(banc, b.jeton)] == ["mission-pause"]

    etat(banc, b.jeton)                               # l'instance choisie disparaît
    relire(page)
    if largeur < 720:
        expect(page.locator(PANNEAU)).to_have_count(0)
    else:
        expect(page.locator(PANNEAU)).to_have_attribute("data-serveur", str(a.id))
    sans_debordement(page)


@LARGEURS
def test_les_commandes_selon_le_serveur_et_l_instance(banc, ecran, largeur):
    s = brancher(banc, "Alpha", instance(), pilotage="0")
    vu = ecran(largeur)
    page = vu.page
    ouvrir(page, largeur, s.id)
    note_grise = page.locator(PANNEAU + " > .cc-note")

    def montrer(inst=None, **entetes):
        etat(banc, s.jeton, inst or instance())
        canal(banc, s.jeton, **entetes)
        relire(page)

    for entetes, texte in (({"pilotage": "0"}, "Pilotage non autorisé : case décochée dans l'agent."),
                           ({"annonces": ANCIENS}, "Commandes de mission : agent RRA-V1.11.0 ou plus requis."),
                           ({"pilotage": None}, "Commandes de mission : agent RRA-V1.11.0 ou plus requis.")):
        montrer(**entetes)
        expect(note_grise).to_have_text(texte)
        expect(page.locator(PANNEAU + ' [data-act="agent-srv-geste"]')).to_have_count(0)
        expect(page.locator(PANNEAU + " .srv-h")).to_have_count(0)

    lister(banc, s.jeton, ["Une", "Deux"], en_cours="m-1")
    charger, menu = page.locator("#srv-charger"), page.locator("#srv-mission")
    montrer()
    expect(gestes(page)).to_have_text(["Pause", "Relancer", "Arrêter"], ignore_case=True)
    assert actifs(page) == ["Pause", "Relancer", "Arrêter"]
    expect(charger).to_be_disabled()                  # aucune mission choisie
    menu.select_option("m-2")
    expect(charger).to_be_enabled()

    montrer(instance("en-pause"))
    expect(gestes(page)).to_have_text(["Reprendre", "Relancer", "Arrêter"], ignore_case=True)
    assert actifs(page) == ["Reprendre", "Relancer", "Arrêter"]

    montrer(instance("mission-arretee", mission=None, joueurs=0))
    expect(page.locator(PANNEAU + " .srv-id")).to_contain_text("Aucune mission")
    assert actifs(page) == []
    expect(gestes(page).first).to_have_attribute("aria-describedby", "srv-etat")
    expect(menu.locator("option:disabled")).to_have_count(0)   # sans mission, aucune n'est « en cours »
    expect(charger).to_be_enabled()

    for inst, dit in ((instance("dcs-arrete", mission=None, joueurs=None, pilotable=False), "DCS arrêté"),
                      (instance("inconnu", mission=None, joueurs=None, pilotable=False, cause="fige"), "DCS ne répond plus")):
        montrer(inst)
        expect(page.locator(PANNEAU + " .srv-id")).to_contain_text(dit)
        assert actifs(page) == []
        expect(page.locator("#srv-aide")).to_have_count(0)
        expect(charger).to_be_disabled()

    montrer(instance(pilotable=False))
    expect(page.locator("#srv-aide")).to_have_text("Instance pas prête : attend la prochaine mission.")
    assert actifs(page) == []
    expect(gestes(page).first).to_have_attribute("aria-describedby", "srv-aide")

    montrer(annonces=TOUS.replace(",mission-arreter", ""))
    assert actifs(page) == ["Pause", "Relancer"]

    montrer()
    banc.horloge["t"] += timedelta(minutes=11)
    relire(page)
    expect(page.locator("#srv-aide")).to_have_text("Serveur injoignable.")
    expect(page.locator(PANNEAU + " .srv-id")).to_have_class(re.compile(r"\bvieux\b"))
    assert actifs(page) == []

    montrer()                                         # la vue réduite a le même panneau
    reduite = ecran(largeur, pilote=True).page
    ouvrir(reduite, largeur, s.id)
    assert actifs(reduite) == ["Pause", "Relancer", "Arrêter"]
    sans_debordement(reduite)


@LARGEURS
def test_les_gestes_et_leur_note(banc, ecran, largeur):
    s = brancher(banc, "Alpha", instance())
    vu = ecran(largeur)
    page = vu.page
    envois = corps_envoyes(page)
    ouvrir(page, largeur, s.id)
    base = {"instance": CLE, "attendue": MISSION, "attendue_depuis": DEPUIS, "langue": "fr"}

    gestes(page).filter(has_text="Pause").click()     # sans confirmation
    expect(bande(page)).to_contain_text("Pause · En attente")
    expect(note(page)).to_have_count(0)
    assert envois == [{"type": "mission-pause", "preavis_s": 0, **base}]
    page.locator("#srv-annuler-ordre").click()
    expect(bande(page)).to_have_count(0)
    assert envois[1] == {"type": "mission-annuler", "annule": envois[1]["annule"]}

    relancer = page.locator("#srv-g-relancer")
    relancer.click()
    expect(note(page).locator(".rr-confirm-titre")).to_have_text(f"Relancer « {MISSION} » ?", ignore_case=True)
    expect(note(page).locator(".rr-confirm-texte")).to_have_text("La mission repart de zéro. 7 joueurs connectés.")
    expect(note(page)).to_have_class(re.compile(r"\bdanger\b"))
    expect(page.locator("#srv-preavis")).to_have_value("60")
    expect(page.locator("#srv-preavis option")).to_have_text(["Aucun", "1 min", "5 min"])
    sans_debordement(page)
    page.locator("#srv-preavis").press("Escape")
    expect(note(page)).to_have_count(0)
    expect(relancer).to_be_focused()
    relancer.click()
    note(page).locator('[data-act="agent-srv-confirmer"]').click()
    expect(bande(page)).to_contain_text("Relancer · En attente")
    assert envois[2] == {"type": "mission-relancer", "preavis_s": 60, **base}
    page.locator("#srv-annuler-ordre").click()
    expect(bande(page)).to_have_count(0)

    etat(banc, s.jeton, instance(joueurs=0))          # personne : aucun préavis
    relire(page)
    arreter = page.locator("#srv-g-arreter")
    arreter.click()
    expect(note(page).locator(".rr-confirm-texte")).to_have_text("DCS reste ouvert, sans mission. Aucun joueur connecté.")
    expect(page.locator("#srv-preavis")).to_have_count(0)
    note(page).locator('[data-act="agent-srv-annuler"]').click()
    expect(note(page)).to_have_count(0)
    expect(arreter).to_be_focused()
    arreter.click()
    note(page).locator('[data-act="agent-srv-confirmer"]').click()
    expect(bande(page)).to_contain_text("Arrêter · En attente")
    assert envois[-1] == {"type": "mission-arreter", "preavis_s": 0, **base}


@LARGEURS
def test_le_menu_des_missions(banc, ecran, largeur):
    s = brancher(banc, "Alpha", instance())
    vu = ecran(largeur)
    page = vu.page
    envois = corps_envoyes(page)
    ouvrir(page, largeur, s.id)
    zone, menu, charger = page.locator(PANNEAU), page.locator("#srv-mission"), page.locator("#srv-charger")
    options = menu.locator("option")
    expect(zone.locator(".cc-state")).to_have_text("Liste des missions non reçue.")
    expect(zone.locator(".srv-h")).to_have_text("Missions du serveur", ignore_case=True)
    assert lectures(vu) == 0

    lister(banc, s.jeton, [])
    relire(page)
    expect(zone.locator(".cc-state")).to_have_text("Aucune mission dans la liste du serveur.")
    expect(zone.locator(".srv-h")).to_have_text("Missions du serveur", ignore_case=True)

    lister(banc, s.jeton, ["x" * 100])                # un nom long et sans espace : la note le coupe
    relire(page)
    menu.select_option("m-1")
    charger.click()
    expect(note(page).locator(".rr-confirm-titre")).to_contain_text("x" * 100, ignore_case=True)
    sans_debordement(page)
    lister(banc, s.jeton, [])                         # la mission quitte la liste : la note se ferme
    relire(page)
    expect(note(page)).to_have_count(0)

    noms = [f"Mission {n}" for n in range(1, 13)]     # toutes au menu, dans l'ordre reçu
    lister(banc, s.jeton, noms, en_cours="m-2")
    relire(page)
    expect(zone.locator(".srv-h")).to_have_text("Missions du serveur · 12", ignore_case=True)
    expect(options).to_have_text(
        ["Choisir une mission…", "Mission 1", "Mission 2 · En cours", *noms[2:]])
    expect(options.nth(2)).to_be_disabled()
    expect(charger).to_have_text("Charger", ignore_case=True)
    expect(charger).to_be_disabled()
    expect(menu).to_have_value("")
    boite, bouton = menu.bounding_box(), charger.bounding_box()
    assert boite["height"] >= 44
    if largeur < 720:                                 # au compact, le bouton passe dessous
        assert bouton["y"] >= boite["y"] + boite["height"]
        assert boite["width"] >= page.locator(PANNEAU + " .srv-charge").bounding_box()["width"] - 1
        assert menu.evaluate("e => parseFloat(getComputedStyle(e).fontSize)") >= 16
    else:
        assert bouton["x"] >= boite["x"] + boite["width"] and bouton["y"] < boite["y"] + boite["height"]

    menu.select_option("m-12")
    expect(charger).to_be_enabled()
    expect(charger).to_have_attribute("aria-label", "Charger « Mission 12 »")
    lues = lectures(vu)
    menu.focus()
    menu.evaluate("e => e.dataset.marque = 'gardee'")   # rien n'a changé : le même nœud, un menu ouvert le resterait
    relire(page)
    expect(menu).to_have_attribute("data-marque", "gardee")
    expect(menu).to_have_value("m-12")
    expect(menu).to_be_focused()
    assert lectures(vu) == lues

    charger.click()
    expect(note(page).locator(".rr-confirm-titre")).to_have_text("Charger « Mission 12 » ?", ignore_case=True)
    expect(note(page).locator(".rr-confirm-texte")).to_have_text("La mission en cours s'arrête. 7 joueurs connectés.")
    assert note(page).bounding_box()["y"] > menu.bounding_box()["y"]
    menu.select_option("m-3")                         # changer de choix ferme la note
    expect(note(page)).to_have_count(0)
    menu.select_option("m-12")
    charger.click()
    note(page).locator("select").select_option("300")
    sans_debordement(page)
    note(page).locator('[data-act="agent-srv-confirmer"]').click()
    expect(bande(page)).to_contain_text("Charger « Mission 12 » · En attente")
    assert envois == [{"type": "mission-charger", "mission": "m-12", "preavis_s": 300, "instance": CLE, "attendue": MISSION,
                       "attendue_depuis": DEPUIS, "langue": "fr"}]
    expect(menu).to_have_value("")                    # l'ordre est parti : le choix se vide
    menu.select_option("m-1")
    expect(charger).to_be_disabled()                  # un ordre est actif
    page.locator("#srv-annuler-ordre").click()
    expect(charger).to_be_enabled()

    charger.click()
    expect(note(page)).to_have_count(1)
    lister(banc, s.jeton, ["Une autre"], tronquee=True)   # `change_le` change : la liste se relit
    relire(page)
    expect(options).to_have_text(["Choisir une mission…", "Une autre"])
    expect(menu).to_have_value("")                    # la mission choisie a quitté la liste
    expect(note(page)).to_have_count(0)
    expect(zone).to_contain_text("Les 100 premières missions seulement.")

    vu.refus[f"GET {CENTRE}/missions"] = "Panne."
    lister(banc, s.jeton, ["Encore une"])
    relire(page)
    expect(zone.locator(".cc-note.deny")).to_have_text("Lecture des missions impossible.")
    expect(options.nth(1)).to_have_text("Une autre")      # la liste déjà lue reste
    relire(page)
    expect(options.nth(1)).to_have_text("Encore une")
    expect(zone.locator(".cc-note.deny")).to_have_count(0)

    menu.select_option("m-1")
    lister(banc, s.jeton, ["Encore une"], en_cours="m-1")     # elle devient celle en cours
    relire(page)
    expect(options.nth(1)).to_have_text("Encore une · En cours")
    expect(menu).to_have_value("")

    etat(banc, s.jeton, instance("mission-arretee", mission=None, joueurs=0))
    relire(page)
    menu.select_option("m-1")
    charger.click()
    expect(note(page).locator(".rr-confirm-texte")).to_have_text("Le serveur repart sur cette mission.")
    expect(note(page)).not_to_have_class(re.compile(r"\bdanger\b"))
    expect(page.locator("#srv-preavis")).to_have_count(0)
    note(page).locator('[data-act="agent-srv-confirmer"]').click()
    expect(bande(page)).to_be_visible()
    assert envois[-1]["attendue"] is None and envois[-1]["preavis_s"] == 0


def envoi_retenu_et_mission_sans_nom(banc, page, s):
    """Une mission sans nom ; le `POST` puis la relecture retenus ; un refus qui revient après un changement de fiche."""
    etat(banc, s.jeton, instance(mission=None), instance(cle="DCS.server2", nom="Entrainement"))
    relire(page)
    envois = corps_envoyes(page)
    relancer, confirmer = page.locator("#srv-g-relancer"), note(page).locator('[data-act="agent-srv-confirmer"]')

    relancer.evaluate("e => e.blur()")
    relancer.dispatch_event("click")                  # un clic qui ne donne pas le focus (Safari)
    expect(relancer).to_be_focused()
    expect(note(page).locator(".rr-confirm-titre")).to_have_text("Relancer « Campagne Caucase » ?", ignore_case=True)
    expect(note(page).locator(".rr-confirm-texte")).to_contain_text("7 joueurs connectés.")

    retenues = {}
    page.route(lambda u: urlsplit(u).path in (CENTRE, CENTRE + "/ordres"),
               lambda route: retenues.__setitem__(route.request.method, route))

    def attendre(methode):
        for _ in range(100):
            if methode in retenues:
                return retenues.pop(methode)
            page.wait_for_timeout(50)
        raise AssertionError(methode)

    def rien_ne_part():
        for bouton in gestes(page).all():
            expect(bouton).to_be_disabled()
            bouton.dispatch_event("click")
        assert len(envois) == 1

    confirmer.click()
    envoi = attendre("POST")
    expect(confirmer).to_be_disabled()
    confirmer.dispatch_event("click")
    rien_ne_part()
    envoi.fallback()                                  # la réponse arrive, la relecture est retenue
    relecture = attendre("GET")
    expect(note(page)).to_have_count(0)
    rien_ne_part()
    relecture.fallback()
    expect(bande(page)).to_contain_text("Relancer · En attente")
    page.locator("#srv-annuler-ordre").click()
    attendre("POST").fallback()
    attendre("GET").fallback()
    expect(bande(page)).to_have_count(0)

    relancer.click()
    confirmer.click()
    envoi = attendre("POST")
    fiche(page, s.id, "DCS.server2").click()          # la fiche change avant que le refus revienne
    envoi.fulfill(status=409, content_type="application/json", body='{"detail": "La mission a changé."}')
    attendre("GET").fallback()
    expect(page.locator("#toast.erreur")).to_contain_text("La mission a changé.")
    expect(page.locator(PANNEAU + " .cc-note.deny")).to_have_count(0)


@LARGEURS
def test_refus_note_qui_se_ferme_et_relecture_qui_ne_coupe_rien(banc, ecran, largeur):
    s = brancher(banc, "Alpha", instance())
    vu = ecran(largeur)
    page = vu.page
    ouvrir(page, largeur, s.id)
    preavis, relancer = page.locator("#srv-preavis"), page.locator("#srv-g-relancer")

    def montrer(**plus):
        etat(banc, s.jeton, instance(**plus))
        relire(page)

    relancer.click()
    preavis.select_option("300")
    preavis.focus()
    preavis.evaluate("e => e.dataset.marque = 'gardee'")                       # le même nœud après la relecture
    banc.horloge["t"] += timedelta(minutes=2)
    montrer(joueurs=3, depuis=(T0 - timedelta(minutes=134, seconds=1)).isoformat())   # 1 s d'écart : la même mission
    expect(note(page).locator(".rr-confirm-texte")).to_contain_text("3 joueurs connectés.")
    expect(page.locator(PANNEAU + " .srv-id")).to_contain_text("3 joueurs")
    expect(preavis).to_have_value("300")
    expect(preavis).to_be_focused()
    expect(preavis).to_have_attribute("data-marque", "gardee")
    montrer(depuis=(T0 - timedelta(minutes=1)).isoformat())                            # la mission a été relancée
    expect(note(page)).to_have_count(0)

    relancer.click()
    vu.refus[f"POST {CENTRE}/ordres"] = "La mission a changé."
    note(page).locator('[data-act="agent-srv-confirmer"]').click()
    erreur = note(page).locator(".rr-confirm-err")
    expect(erreur).to_have_text("La mission a changé.")
    montrer(mission="Autre")                                                           # la note qui porte un échec reste
    expect(erreur).to_be_visible()
    expect(note(page).locator('[data-act="agent-srv-confirmer"]')).to_be_disabled()
    note(page).locator('[data-act="agent-srv-annuler"]').click()
    expect(note(page)).to_have_count(0)

    relancer.click()                                                                   # une seule note dans l'écran
    page.locator('#cc-srv-jeton [data-act="agent-remplacer"]').click()
    expect(page.locator("#view-cc-serveur .rr-confirm")).to_have_count(1)
    expect(note(page)).to_have_count(0)
    relancer.click()
    expect(page.locator("#view-cc-serveur .rr-confirm")).to_have_count(1)
    expect(note(page)).to_have_count(1)

    vu.refus[f"POST {CENTRE}/ordres"] = "Serveur injoignable."                         # sans note, sous les commandes
    page.locator("#srv-g-pause").click()
    expect(page.locator(PANNEAU + " > .cc-note.deny")).to_have_text("Serveur injoignable.")
    expect(note(page)).to_have_count(0)
    vu.refus[f"POST {CENTRE}/ordres"] = "Un motif que l'écran ne connaît pas."
    page.locator("#srv-g-pause").click()
    expect(page.locator(PANNEAU + " > .cc-note.deny")).to_have_text("Un motif que l'écran ne connaît pas.")

    relancer.click()
    montrer(pilotable=False)
    expect(note(page)).to_have_count(0)
    envoi_retenu_et_mission_sans_nom(banc, page, s)


@LARGEURS
def test_la_bande_de_l_ordre_actif(banc, ecran, largeur):
    s = brancher(banc, "Alpha", instance())
    ordre = poser(banc, s.id, "mission-relancer", preavis_s=60)
    vu = ecran(largeur)
    page = vu.page
    envois = corps_envoyes(page)
    ouvrir(page, largeur, s.id)
    annuler = page.locator("#srv-annuler-ordre")
    expect(bande(page)).to_contain_text("Relancer · En attente")
    expect(annuler).to_have_text("Annuler l'ordre", ignore_case=True)
    expect(gestes(page)).to_have_count(0)
    expect(page.locator(PANNEAU + " .srv-dernier")).to_have_count(0)

    assert [o["id"] for o in canal(banc, s.jeton)] == [ordre]
    relire(page)
    expect(bande(page)).to_contain_text("Relancer · En cours")
    expect(annuler).to_be_enabled()
    canal(banc, s.jeton, annonces=TOUS.replace(",mission-annuler", ""))
    relire(page)
    expect(annuler).to_be_disabled()                  # remis à un agent qui ne sait pas annuler
    canal(banc, s.jeton)
    etape(banc, ordre, "preavis")
    relire(page)
    expect(bande(page)).to_contain_text("Relancer · Préavis 1 min")
    sans_debordement(page)
    resume = page.locator("#cc-srv-ordres")
    tete = resume.locator("[data-fold]")
    tete.click()                                                     # replié, le résumé dit le même état qu'au tableau
    expect(resume).to_contain_text("dernier ordre : préavis")
    tete.click()
    annuler.click()
    expect(bande(page)).to_contain_text("Annulation demandée")
    expect(annuler).to_have_count(0)
    assert envois == [{"type": "mission-annuler", "annule": ordre}]

    etape(banc, ordre, "chargement")
    relire(page)
    expect(bande(page)).to_contain_text("Relancer · Chargement")
    expect(annuler).to_have_count(0)
    rendre(banc, s.jeton, ordre, "fait", "mission relancée")
    relire(page)
    expect(bande(page)).to_have_count(0)
    dernier = page.locator(PANNEAU + " .srv-dernier")
    expect(dernier).to_contain_text(re.compile(r"Dernier ordre : Relancer, \d\d:\d\d"))
    expect(dernier).to_contain_text("Mission relancée")

    pause = poser(banc, s.id, "mission-pause")        # remise, sans préavis : plus rien à annuler
    canal(banc, s.jeton)
    relire(page)
    expect(bande(page)).to_contain_text("Pause · En cours")
    expect(annuler).to_have_count(0)
    rendre(banc, s.jeton, pause, "echec", "DCS n'a pas répondu.")
    relire(page)
    expect(dernier).to_contain_text(re.compile(r"Dernier ordre : Pause, \d\d:\d\d · Échec · DCS n'a pas répondu"))
    rouge = page.locator("#cc-srv-ordres td.sqn-role .absent").first.evaluate("e => getComputedStyle(e).color")
    expect(dernier.locator(".absent")).to_have_css("color", rouge)

    pause = poser(banc, s.id, "mission-pause")                       # annulé avant la remise : ni refus, ni « refusé »
    relire(page)
    annuler.click()
    expect(bande(page)).to_have_count(0)
    tete.click()
    expect(resume).to_contain_text("dernier ordre : annulé")
    expect(dernier).to_contain_text(re.compile(r"Dernier ordre : Pause, \d\d:\d\d · Annulé$"))


@LARGEURS
def test_le_tableau_des_ordres_en_anglais(banc, ecran, largeur):
    s = brancher(banc, "Alpha", instance())
    lister(banc, s.jeton, ["Une", "Deux"], en_cours="m-1")

    def jouer(type_, statut=None, detail=None, apres=0, remis=True, **plus):
        banc.horloge["t"] += timedelta(seconds=1)     # lot « La pause automatique » : l'état est reçu après le résultat d'avant
        etat(banc, s.jeton, instance())
        ordre = poser(banc, s.id, type_, **plus)
        if remis:
            canal(banc, s.jeton)
        if statut:
            rendre(banc, s.jeton, ordre, statut, detail)
        banc.horloge["t"] += timedelta(minutes=apres)

    jouer("mission-charger", "fait", "mission chargée", mission="m-2")
    jouer("mission-pause", "refuse", "annulé")
    jouer("mission-pause", "echec", "boom: inconnu")
    jouer("mission-relancer", apres=16, preavis_s=300)     # sans réponse : 10 min plus le préavis
    jouer("mission-arreter", remis=False, apres=3)         # expiré : 2 min
    etat(banc, s.jeton, instance())                        # reçu après tous les résultats
    canal(banc, s.jeton)
    vu = ecran(largeur)
    page = vu.page
    page.locator('.lang-toggle button[data-lang="en"]').first.dispatch_event("click")
    ouvrir(page, largeur, s.id)
    ordres = page.locator("#cc-srv-ordres")
    rangees = ordres.locator("tbody tr")
    expect(rangees).to_have_count(5)
    for rang, (nom, etat_dit, resultat) in enumerate((
            ("Stop", "Expired", "Not fetched within 2 min."),
            ("Restart", "No reply", "Fetched, no result within 15 min."),
            ("Pause", "Failed", "boom: inconnu"),
            ("Pause", "Cancelled", "—"),
            ("Load “Deux”", "Done", "Mission loaded"))):
        cellules = rangees.nth(rang).locator("td")
        expect(cellules.filter(has_text=f"{nom} · Campagne Caucase")).to_have_count(1)
        expect(rangees.nth(rang)).to_contain_text(etat_dit, ignore_case=True)
        expect(rangees.nth(rang)).to_contain_text(resultat)
    expect(page.locator(PANNEAU + " .srv-dernier")).to_contain_text(re.compile(r"Last order: Stop, \d\d:\d\d"))
    expect(page.locator(PANNEAU + " .srv-h")).to_have_text("Server missions · 2", ignore_case=True)
    sans_debordement(page)


def test_grand_ecran_trois_feuilles(banc, ecran):
    a = brancher(banc, "Alpha", instance())
    lister(banc, a.jeton, ["Une", "Deux"], en_cours="m-1")
    vu = ecran(1920)
    page = vu.page
    feuille = page.locator("#cc-srv-feuille-inst")
    expect(feuille).to_be_visible()
    expect(feuille.locator("h2")).to_have_text("Campagne Caucase", ignore_case=True)
    expect(feuille.locator(".c-sub")).to_have_text("Instance", ignore_case=True)
    expect(feuille.locator(PANNEAU.split(" ")[1])).to_have_count(1)
    expect(page.locator("#view-cc-serveur .stage > .sheet:visible")).to_have_count(3)

    def boites():
        return [x.bounding_box() for x in page.locator("#view-cc-serveur .stage > .sheet:visible").all()]

    serveur, choisie, agent = boites()
    assert serveur["x"] < choisie["x"] < agent["x"] and serveur["y"] == choisie["y"] == agent["y"]
    assert serveur["width"] > choisie["width"] and agent["x"] + agent["width"] > 1850    # toute la largeur
    sans_debordement(page)

    brancher(banc, "Bravo", instance())
    relire(page)
    expect(feuille.locator(".c-sub")).to_have_text("Instance · Alpha", ignore_case=True)

    page.set_viewport_size({"width": 1280, "height": 900})   # le panneau repasse sous les fiches
    expect(page.locator("#cc-srv-ici .srv-p")).to_have_count(1)
    expect(feuille).to_be_hidden()
    expect(page.locator(PANNEAU)).to_have_count(1)
    page.set_viewport_size({"width": 1920, "height": 900})
    expect(feuille.locator(".srv-p")).to_have_count(1)

    reduite = ecran(1920, pilote=True).page
    expect(reduite.locator("#view-cc-serveur .stage > .sheet:visible")).to_have_count(2)
    expect(reduite.locator("#cc-srv-feuille-inst .srv-p")).to_have_count(1)
    sans_debordement(reduite)


# --- lot « La pause automatique » --------------------------------------------------------------

AVEC_PAUSE = TOUS + ",pause-auto"
PHRASES = {
    "dcs": "L'agent n'intervient pas : le réglage du serveur DCS s'applique.",
    "jamais": "La mission tourne dès son chargement, même sans joueur.",
    "sans-joueur": "En pause tant que personne n'est connecté ; reprend au premier joueur.",
    "chargement": "En pause à chaque chargement ; « Reprendre » la lance.",
}


@LARGEURS
def test_la_pause_automatique(banc, ecran, largeur):
    s = brancher(banc, "Alpha", instance(pause_auto="sans-joueur"), annonces=TOUS)
    vu = ecran(largeur)
    page = vu.page
    envois = corps_envoyes(page)
    ouvrir(page, largeur, s.id)
    menu, phrase = page.locator("#srv-pause-auto"), page.locator("#srv-pa-texte")
    pastille, echec = page.locator(PANNEAU + " .srv-pa .sqn-status"), page.locator("#srv-pa-texte + .srv-dernier")

    def montrer(inst=None, annonces=AVEC_PAUSE):
        etat(banc, s.jeton, inst or instance(pause_auto="sans-joueur"))
        canal(banc, s.jeton, annonces=annonces)
        relire(page)

    # Un agent qui ne l'annonce pas : grisé, « Réglage de DCS ».
    expect(menu).to_be_disabled()
    expect(menu).to_have_value("dcs")
    expect(phrase).to_have_text("Demande une version plus récente de l'agent.")
    expect(pastille).to_have_count(0)

    montrer()
    expect(page.locator(PANNEAU + ' label[for="srv-pause-auto"]')).to_have_text("Pause automatique", ignore_case=True)
    expect(menu.locator("option")).to_have_text(["Réglage de DCS", "Jamais", "Sans joueur", "Au chargement"])
    expect(menu).to_be_enabled()
    expect(menu).to_have_value("sans-joueur")
    expect(phrase).to_have_text(PHRASES["sans-joueur"])
    expect(pastille).to_have_text("Appliqué", ignore_case=True)
    expect(pastille).to_have_class(re.compile(r"\bactif\b"))
    boite = menu.bounding_box()
    assert boite["height"] >= 44
    if largeur < 720:
        assert boite["width"] >= page.locator(PANNEAU + " .srv-pa").bounding_box()["width"] - 1
        assert menu.evaluate("e => parseFloat(getComputedStyle(e).fontSize)") >= 16

    def choisir(regle):
        banc.horloge["t"] += timedelta(seconds=1)      # chaque choix a sa date : le plus récent est listé d'abord
        menu.select_option(regle)

    menu.focus()
    choisir("jamais")                                  # part aussitôt, sans confirmation
    expect(pastille).to_have_text("Envoyé à l'agent", ignore_case=True)
    expect(pastille).to_have_class(re.compile(r"\bpause\b"))
    expect(menu).to_have_value("jamais")
    expect(phrase).to_have_text(PHRASES["jamais"])
    expect(menu).to_be_focused()
    expect(note(page)).to_have_count(0)
    assert envois == [{"type": "pause-auto", "instance": CLE, "regle": "jamais"}]
    expect(page.locator("#cc-srv-ordres tbody")).to_contain_text("Pause automatique · Jamais · Campagne Caucase")

    [ordre] = canal(banc, s.jeton, annonces=AVEC_PAUSE)
    rendre(banc, s.jeton, ordre["id"], "fait", "réglage pris")
    relire(page)
    expect(pastille).to_have_text("Appliqué", ignore_case=True)
    expect(menu).to_have_value("jamais")
    expect(page.locator("#cc-srv-ordres tbody")).to_contain_text("Réglage pris")

    choisir("chargement")
    expect(menu).to_have_value("chargement")
    expect(pastille).to_have_text("Envoyé à l'agent", ignore_case=True)
    [ordre] = canal(banc, s.jeton, annonces=AVEC_PAUSE)
    rendre(banc, s.jeton, ordre["id"], "echec", "réglage non écrit")
    relire(page)
    expect(menu).to_have_value("jamais")
    expect(echec).to_contain_text(re.compile(r"Dernier ordre : Pause automatique · Au chargement, \d\d:\d\d · Échec · "))
    expect(echec).to_contain_text("Réglage non écrit")

    # Un choix remplacé n'est pas un échec ; un refus de la pose se dit sous les commandes.
    choisir("dcs")
    expect(menu).to_have_value("dcs")
    expect(echec).to_have_count(0)
    expect(pastille).to_have_text("Envoyé à l'agent", ignore_case=True)
    choisir("sans-joueur")
    expect(menu).to_have_value("sans-joueur")
    expect(echec).to_have_count(0)
    vu.refus[f"POST {CENTRE}/ordres"] = "Serveur injoignable."
    menu.select_option("jamais")
    expect(page.locator(PANNEAU + " > .cc-note.deny")).to_have_text("Serveur injoignable.")
    expect(menu).to_have_value("sans-joueur")
    banc.horloge["t"] += timedelta(minutes=2)          # le choix en attente expire
    montrer(instance(pause_auto="dcs"))
    expect(menu).to_have_value("dcs")
    expect(pastille).to_have_count(0)                  # rien à dire pour « Réglage de DCS »
    expect(echec).to_contain_text("Expiré")

    montrer(instance("dcs-arrete", mission=None, joueurs=None, pilotable=False, pause_auto="jamais"))
    expect(menu).to_be_enabled()
    montrer(instance(pause_auto=None))
    expect(menu).to_be_disabled()
    expect(phrase).to_have_text("Instance pas prête : attend la prochaine mission.")
    montrer()
    expect(menu).to_be_enabled()
    banc.horloge["t"] += timedelta(minutes=11)
    relire(page)
    expect(menu).to_be_disabled()
    etat(banc, s.jeton, instance(pause_auto="jamais"))
    canal(banc, s.jeton, pilotage="0")                 # la barre remplace les commandes : le réglage s'en va
    relire(page)
    expect(menu).to_have_count(0)
    sans_debordement(page)


def test_releve_attendu_et_noms_longs_sans_debordement(banc, ecran):
    s = brancher(banc, "Alpha", instance(pause_auto="chargement"), annonces=AVEC_PAUSE)
    lister(banc, s.jeton, ["N" * 100, "Mot " * 25, "Autre"], en_cours="m-3")
    vu = ecran(1280)
    page = vu.page
    ligne, menu = page.locator(PANNEAU + " .srv-id"), page.locator("#srv-mission")
    expect(ligne).to_contain_text("2 h 14")
    expect(menu.locator("option:disabled")).to_have_count(1)

    ordre = poser(banc, s.id, "mission-pause")
    canal(banc, s.jeton, annonces=AVEC_PAUSE)
    rendre(banc, s.jeton, ordre, "fait")
    relire(page)
    expect(ligne.locator(".sqn-status")).to_have_text("En pause", ignore_case=True)
    expect(ligne.locator(".d")).to_have_text("Relevé attendu")
    expect(ligne.locator(".d.vif")).to_have_count(0)
    expect(menu.locator("option:disabled")).to_have_text("Autre · En pause")   # une pause ne change pas la mission
    expect(fiche(page, s.id)).not_to_contain_text("Relevé attendu")
    expect(page.locator("#view-cc-serveur .srv-bande")).not_to_contain_text("Relevé attendu")
    assert [b.inner_text().capitalize() for b in gestes(page).all() if b.is_enabled()][0] == "Reprendre"

    for largeur in (390, 723, 1157, 1920, 3427):
        page.set_viewport_size({"width": largeur, "height": 900})
        ouvrir(page, largeur, s.id)
        menu.select_option("m-1")
        expect(page.locator("#srv-charger")).to_be_enabled()
        sans_debordement(page)

    etat(banc, s.jeton, instance("en-pause", pause_auto="chargement"))   # le relevé arrive : la durée revient
    relire(page)
    expect(ligne.locator(".d.vif")).to_have_text(re.compile(r"\d"))
    expect(ligne).not_to_contain_text("Relevé attendu")


def test_apres_charger_le_menu_marque_la_neuve(banc, ecran):
    s = brancher(banc, "Alpha", instance())
    lister(banc, s.jeton, [MISSION, "Kobuleti CAS"], en_cours="m-1")
    vu = ecran(1280)
    page = vu.page
    options = page.locator("#srv-mission option")
    expect(options.nth(1)).to_be_disabled()
    ordre = poser(banc, s.id, "mission-charger", mission="m-2")
    canal(banc, s.jeton)
    rendre(banc, s.jeton, ordre, "fait", "mission chargée")
    relire(page)
    expect(options).to_have_text(["Choisir une mission…", MISSION, "Kobuleti CAS · En cours"])
    expect(options.nth(1)).to_be_enabled()
    expect(options.nth(2)).to_be_disabled()


@LARGEURS
def test_le_reglage_au_clavier(banc, ecran, largeur):
    """Les flèches sur le menu fermé ne font rien partir : un seul ordre, à Entrée ou au départ du focus."""
    s = brancher(banc, "Alpha", instance(pause_auto="dcs"), annonces=AVEC_PAUSE)
    vu = ecran(largeur)
    page = vu.page
    envois = corps_envoyes(page)
    ouvrir(page, largeur, s.id)
    menu = page.locator("#srv-pause-auto")

    menu.focus()
    for _ in range(3):
        menu.press("ArrowDown")
    expect(menu).to_have_value("chargement")
    etat(banc, s.jeton, instance("en-pause", pause_auto="dcs"))     # le panneau se réécrit : le choix reste, rien ne part
    relire(page)
    expect(menu).to_have_value("chargement")
    expect(menu).to_be_focused()
    assert envois == []
    menu.press("Escape")
    expect(menu).to_have_value("dcs")
    menu.press("Tab")
    assert envois == []

    menu.focus()
    for _ in range(3):
        menu.press("ArrowDown")
    menu.press("Enter")
    expect(page.locator(PANNEAU + " .srv-pa .sqn-status")).to_have_text("Envoyé à l'agent", ignore_case=True)
    expect(menu).to_be_enabled()
    assert envois == [{"type": "pause-auto", "instance": CLE, "regle": "chargement"}]

    menu.focus()
    menu.press("ArrowUp")
    menu.press("ArrowDown")                            # revenu au départ : rien à envoyer
    menu.press("Tab")
    assert len(envois) == 1
    banc.horloge["t"] += timedelta(seconds=1)
    menu.focus()
    menu.press("ArrowUp")
    page.locator(PANNEAU + " .srv-id").click()          # le focus s'en va : le choix part
    expect(menu).to_have_value("sans-joueur")
    page.wait_for_function("() => !document.getElementById('srv-pause-auto').disabled")
    assert envois[1:] == [{"type": "pause-auto", "instance": CLE, "regle": "sans-joueur"}]


def test_le_focus_qui_part_par_un_clic_ne_l_avale_pas(banc, ecran):
    a = brancher(banc, "Alpha", instance(pause_auto="dcs"), annonces=AVEC_PAUSE)
    b = brancher(banc, "Bravo", instance(pause_auto="dcs"), annonces=AVEC_PAUSE)
    vu = ecran(390)
    page = vu.page
    envois = corps_envoyes(page)
    ouvrir(page, 390, a.id)
    menu = page.locator("#srv-pause-auto")
    menu.focus()
    menu.press("ArrowDown")
    fiche(page, b.id).click()                          # la fiche touchée s'ouvre, le choix part pour celle qu'on quitte
    expect(page.locator(PANNEAU)).to_have_attribute("data-serveur", str(b.id))
    page.wait_for_function("() => !document.getElementById('srv-pause-auto').disabled")
    expect(page.locator(PANNEAU)).to_have_attribute("data-serveur", str(b.id))
    assert envois == [{"type": "pause-auto", "instance": CLE, "regle": "jamais"}]
    assert [o["type"] for o in canal(banc, a.jeton, annonces=AVEC_PAUSE)] == ["pause-auto"]


def test_une_relecture_en_echec_garde_le_reglage_envoye(banc, ecran):
    s = brancher(banc, "Alpha", instance(pause_auto="dcs"), annonces=AVEC_PAUSE)
    vu = ecran(1280)
    page = vu.page
    menu, pastille = page.locator("#srv-pause-auto"), page.locator(PANNEAU + " .srv-pa .sqn-status")
    vu.refus[f"GET {CENTRE}"] = "Panne."                # la relecture qui suit l'envoi échoue
    menu.select_option("jamais")
    expect(menu).to_be_enabled()
    expect(menu).to_have_value("jamais")
    expect(pastille).to_have_text("Envoyé à l'agent", ignore_case=True)
    [ordre] = canal(banc, s.jeton, annonces=AVEC_PAUSE)
    rendre(banc, s.jeton, ordre["id"], "fait", "réglage pris")
    relire(page)                                       # la première relecture qui rapporte l'état
    expect(pastille).to_have_text("Appliqué", ignore_case=True)
    expect(menu).to_have_value("jamais")

    vu.refus[f"POST {CENTRE}/ordres"] = "Serveur injoignable."    # après un refus, la valeur revient tout de suite
    vu.refus[f"GET {CENTRE}"] = "Panne."
    menu.select_option("chargement")
    expect(page.locator(PANNEAU + " > .cc-note.deny")).to_have_text("Serveur injoignable.")
    expect(menu).to_be_enabled()
    expect(menu).to_have_value("jamais")
    expect(pastille).to_have_text("Appliqué", ignore_case=True)


# --- Lot « rr-v2.0.1+47 » : déposer un `.miz` sur le serveur, en supprimer un -------------

CHANGER = TOUS + ",mission-supprimer,mission-deposer"
LISTE = ["Foothold Caucasus", "Convoi de nuit", "Kobuleti CAS"]
NEUVE = "CAP_Batumi_v2"


def pret_a_changer(banc, monkeypatch, tmp_path, *noms, **plus):
    """Un serveur dont l'agent sait déposer et supprimer, sa liste reçue (la première est en cours), un stockage neuf."""
    monkeypatch.setattr(settings, "DEPOT_STORAGE_DIR", str(tmp_path / "depots"))
    profil = banc.db.profils[int(ADMIN["id"])]        # relu après la réception d'un dépôt
    profil.roles_snapshot, profil.archived_at = [], None
    s = brancher(banc, "Alpha", instance(), annonces=CHANGER, **plus)
    lister(banc, s.jeton, list(noms or LISTE), en_cours="m-1")
    return s


def fichier_miz(tmp_path, nom=f"{NEUVE}.miz", octets=None) -> str:
    chemin = tmp_path / nom
    with zipfile.ZipFile(chemin, "w") as archive:
        archive.writestr("mission", "mission = {}")
    if octets:
        os.truncate(chemin, octets)
    return str(chemin)


def choisir_un_fichier(page, chemin):
    with page.expect_file_chooser() as choix:
        page.locator("#srv-deposer").click()
    choix.value.set_files(chemin)


def retenir_l_envoi(page) -> list:
    """Les `POST` d'un dépôt sont retenus : la réponse se rend à la main."""
    retenus = []
    page.route(lambda u: urlsplit(u).path == CENTRE + "/missions",
               lambda route: retenus.append(route) if route.request.method == "POST" else route.fallback())
    return retenus


def repondre_au_depot(banc, page, retenus, chemin) -> str:
    """La vraie route reçoit le fichier ; rend l'identifiant de l'ordre posé."""
    for _ in range(100):
        if retenus:
            break
        page.wait_for_timeout(50)
    route = retenus.pop(0)
    url = urlsplit(route.request.url)
    banc.horloge["t"] += timedelta(seconds=1)
    r = banc.centre.post(f"{url.path}?{url.query}", content=Path(chemin).read_bytes())
    route.fulfill(status=r.status_code, content_type="application/json", body=r.content)
    assert r.status_code == 201, r.text
    return r.json()["ordres"]["liste"][0]["id"]


def au_doigt(page):
    """Un écran tactile (`pointer: coarse`) : c'est là que la charte demande 44 px."""
    page.context.new_cdp_session(page).send("Emulation.setTouchEmulationEnabled", {"enabled": True, "maxTouchPoints": 1})
    assert page.evaluate("matchMedia('(pointer: coarse)').matches")


def hauteurs_de_44(page, *selecteurs):
    for selecteur in selecteurs:
        assert page.locator(selecteur).bounding_box()["height"] >= 43.9, selecteur


@LARGEURS
def test_supprimer_sa_note_et_la_liste_du_bot(banc, ecran, largeur, monkeypatch, tmp_path):
    s = pret_a_changer(banc, monkeypatch, tmp_path)
    vu = ecran(largeur)
    page = vu.page
    envois = corps_envoyes(page)
    ouvrir(page, largeur, s.id)
    menu, charger, supprimer = page.locator("#srv-mission"), page.locator("#srv-charger"), page.locator("#srv-supprimer")
    expect(supprimer).to_have_text("Supprimer", ignore_case=True)
    expect(supprimer).to_be_disabled()                # sans choix
    expect(page.locator("#srv-dep-aide")).to_have_text("100 Mo au plus. La mission s'ajoute à la liste, sans se charger.")
    menu.select_option("m-2")
    expect(supprimer).to_be_enabled()
    gauche, droite = charger.bounding_box(), supprimer.bounding_box()
    assert droite["x"] > gauche["x"] and abs(droite["y"] - gauche["y"]) < 1 and abs(droite["height"] - gauche["height"]) < 1
    if largeur < 720:
        assert abs(droite["width"] - gauche["width"]) < 1 and gauche["y"] > menu.bounding_box()["y"]

    charger.click()
    supprimer.click()                                 # une seule note à la fois
    expect(note(page)).to_have_count(1)
    expect(note(page).locator(".rr-confirm-titre")).to_have_text("Supprimer « Convoi de nuit » du serveur ?", ignore_case=True)
    expect(note(page).locator(".rr-confirm-texte")).to_have_text(
        "Elle quitte la liste. Le fichier va dans la corbeille du serveur, gardé 30 jours.")
    expect(note(page)).to_have_class(re.compile(r"\bdanger\b"))
    assert note(page).bounding_box()["y"] > menu.bounding_box()["y"]
    supprimer.press("Escape")
    expect(note(page)).to_have_count(0)
    expect(supprimer).to_be_focused()
    supprimer.click()
    lister(banc, s.jeton, [LISTE[0], LISTE[2]], en_cours="m-1")      # la mission quitte la liste : la note se ferme
    relire(page)
    expect(note(page)).to_have_count(0)
    expect(supprimer).to_be_disabled()

    lister(banc, s.jeton, LISTE, en_cours="m-1")
    relire(page)
    expect(menu.locator("option")).to_have_count(4)  # la liste neuve est relue
    menu.select_option("m-2")
    supprimer.click()
    note(page).locator('[data-act="agent-srv-confirmer"]').click()
    expect(bande(page)).to_contain_text("Supprimer « Convoi de nuit » · En attente")
    expect(page.locator("#srv-annuler-ordre")).to_have_count(0)      # une suppression ne s'annule pas
    assert envois == [{"type": "mission-supprimer", "instance": CLE, "mission": "m-2"}]
    expect(page.locator("#srv-deposer")).to_be_enabled()             # un dépôt n'occupe pas l'instance
    [ordre] = canal(banc, s.jeton, annonces=CHANGER)
    rendre(banc, s.jeton, ordre["id"], "fait", "mission supprimée")
    relire(page)
    dernier = page.locator(PANNEAU + " .srv-dernier")
    expect(dernier).to_contain_text("Supprimer « Convoi de nuit »")
    expect(dernier).to_contain_text("Mission supprimée")

    banc.horloge["t"] += timedelta(seconds=1)                        # DCSServerBot tient la liste
    r = banc.client.post("/api/agent/missions", headers=bearer(s.jeton), json={
        "format": 1, "instance": CLE, "en_cours": "m-1", "tronquee": False, "gestionnaire": "dcsserverbot",
        "missions": [{"id": f"m-{n}", "nom": nom} for n, nom in enumerate(LISTE, 1)]})
    assert r.status_code == 200, r.text
    relire(page)
    menu.select_option("m-3")
    expect(supprimer).to_be_disabled()
    expect(supprimer).to_have_attribute("aria-describedby", "srv-bot")
    expect(page.locator("#srv-bot")).to_have_text("Liste gérée par DCSServerBot : supprimez la mission depuis le bot.")
    expect(charger).to_be_enabled()
    sans_debordement(page)


def test_deposer_les_refus_avant_l_envoi_et_remplacer(banc, ecran, monkeypatch, tmp_path):
    s = pret_a_changer(banc, monkeypatch, tmp_path)
    vu = ecran(1280)
    page = vu.page
    ouvrir(page, 1280, s.id)
    retenus = retenir_l_envoi(page)
    aide, deposer = page.locator("#srv-dep-aide"), page.locator("#srv-deposer")
    assert aide.bounding_box()["x"] > deposer.bounding_box()["x"] + deposer.bounding_box()["width"]   # l'aide à droite
    for chemin, dit in (
            (fichier_miz(tmp_path, "CON.miz"), "Nom de fichier refusé : 100 caractères au plus, finissant par .miz, "
                                               'sans < > : " / \\ | ? *.'),
            (fichier_miz(tmp_path, "mission.zip"), "Nom de fichier refusé"),
            (fichier_miz(tmp_path, "gros.miz", 100 * 1024 * 1024 + 1), "Fichier de plus de 100 Mo."),
            (fichier_miz(tmp_path, "FOOTHOLD caucasus.miz"),
             "« FOOTHOLD caucasus.miz » est la mission en cours : elle ne se remplace pas.")):
        choisir_un_fichier(page, chemin)
        expect(aide).to_contain_text(dit)
        expect(deposer).to_be_enabled()
    assert retenus == [] and not [a for a in vu.appels if a.startswith(f"POST {CENTRE}/missions")]

    chemin = fichier_miz(tmp_path, "Convoi de nuit.miz")
    choisir_un_fichier(page, chemin)
    expect(note(page).locator(".rr-confirm-titre")).to_have_text(
        "« Convoi de nuit.miz » existe déjà sur le serveur.", ignore_case=True)
    expect(note(page).locator(".rr-confirm-texte")).to_have_text(
        "L'ancienne version ira dans la corbeille du serveur, gardée 30 jours.")
    expect(note(page)).not_to_have_class(re.compile(r"\bdanger\b"))
    expect(deposer).to_have_count(0)
    page.keyboard.press("Escape")
    expect(note(page)).to_have_count(0)
    expect(deposer).to_be_focused()

    choisir_un_fichier(page, chemin)
    note(page).locator('[data-act="agent-srv-confirmer"]').click()
    expect(page.locator(PANNEAU + ' [role="progressbar"]')).to_be_visible()
    ordre = repondre_au_depot(banc, page, retenus, chemin)
    expect(page.locator(PANNEAU + " .srv-dep-etape")).to_have_text("En attente du serveur")
    [o] = canal(banc, s.jeton, annonces=CHANGER)
    assert o["id"] == ordre and o["remplacer"] == "m-2" and o["nom"] == "Convoi de nuit.miz"

    rendre(banc, s.jeton, ordre, "refuse", "place insuffisante")    # le détail de l'agent, à la place de l'aide
    relire(page)
    expect(aide).to_contain_text("Déposer « Convoi de nuit »")
    expect(aide).to_contain_text("Place insuffisante sur le serveur")
    expect(deposer).to_be_enabled()
    expect(page.locator(PANNEAU + " .srv-dernier")).to_have_count(1)  # « Dernier ordre » ne montre pas les dépôts
    banc.horloge["t"] += timedelta(minutes=11)
    etat(banc, s.jeton, instance())
    relire(page)
    expect(aide).to_contain_text("100 Mo au plus.")

    page.unroute_all()
    page.route("**/api/command/agent/missions?*", lambda route: route.abort() if route.request.method == "POST"
               else route.fulfill(status=404, body=""))
    choisir_un_fichier(page, fichier_miz(tmp_path))
    expect(aide).to_have_text("Dépôt interrompu.")
    expect(deposer).to_be_enabled()


@LARGEURS
def test_le_depot_en_cours_puis_la_mission_choisie(banc, ecran, largeur, monkeypatch, tmp_path):
    s = pret_a_changer(banc, monkeypatch, tmp_path)
    etat(banc, s.jeton, instance(), instance(cle="DCS.server2"))
    vu = ecran(largeur)
    page = vu.page
    page.evaluate("""() => { const envoyer = XMLHttpRequest.prototype.send;      // pour mener la barre à la main
        XMLHttpRequest.prototype.send = function(c){ window.envoiRetenu = this; return envoyer.call(this, c); }; }""")
    ouvrir(page, largeur, s.id)
    retenus = retenir_l_envoi(page)
    chemin = fichier_miz(tmp_path)
    barre, etape_dite = page.locator(PANNEAU + ' [role="progressbar"]'), page.locator(PANNEAU + " .srv-dep-etape")
    menu = page.locator("#srv-mission")

    choisir_un_fichier(page, chemin)
    expect(page.locator(PANNEAU + " .srv-dep-cours")).to_contain_text(f"{NEUVE}.miz · ")
    expect(barre).to_have_attribute("aria-valuenow", re.compile(r"^\d+$"))
    expect(page.locator("#srv-deposer")).to_have_count(0)
    expect(page.locator("#srv-etat")).to_be_focused()  # le bouton parti, le focus reste dans le panneau
    expect(etape_dite).to_have_attribute("aria-live", "polite")
    page.evaluate("""() => envoiRetenu.upload.dispatchEvent(
        new ProgressEvent('progress', {lengthComputable: true, loaded: 42, total: 100}))""")

    def a_42():
        expect(barre).to_have_attribute("aria-valuenow", "42")
        expect(page.locator(PANNEAU + " .srv-dep-pct")).to_have_text("Envoi, 42 %")

    a_42()
    relire(page)                                      # ni la relecture, ni une autre instance, ni un autre écran
    a_42()
    autre_instance = fiche(page, s.id, "DCS.server2")
    autre_instance.click()
    expect(barre).to_have_count(0)
    fiche(page, s.id).click()
    a_42()
    page.evaluate("location.hash = '#centre/escadre'")
    expect(page.locator("#view-cc-serveur")).to_be_hidden()
    page.evaluate("location.hash = '#centre/serveur'")
    a_42()
    assert len(retenus) == 1
    sans_debordement(page)

    ordre = repondre_au_depot(banc, page, retenus, chemin)
    expect(etape_dite).to_have_text("En attente du serveur")
    expect(barre).to_have_attribute("aria-valuenow", "100")
    canal(banc, s.jeton, annonces=CHANGER)
    etape(banc, ordre, "telechargement")
    relire(page)
    expect(etape_dite).to_have_text("Téléchargement par le serveur")
    rendre(banc, s.jeton, ordre, "fait", "mission ajoutée")
    relire(page)
    expect(page.locator("#srv-dep-aide")).to_have_text(re.compile(rf"^{NEUVE} déposée à \d\d:\d\d, prête à charger\.$"))
    expect(menu).to_have_value("")                    # la liste n'est pas encore arrivée
    lister(banc, s.jeton, [*LISTE, NEUVE], en_cours="m-1")
    relire(page)
    expect(menu).to_have_value("m-4")
    expect(page.locator("#srv-charger")).to_be_enabled()

    chemin = fichier_miz(tmp_path, "Autre.miz")      # choisir autre chose entre-temps : la déposée ne s'impose pas
    choisir_un_fichier(page, chemin)
    ordre = repondre_au_depot(banc, page, retenus, chemin)
    menu.select_option("m-3")
    canal(banc, s.jeton, annonces=CHANGER)
    rendre(banc, s.jeton, ordre, "fait", "mission ajoutée")
    lister(banc, s.jeton, [*LISTE, NEUVE, "Autre"], en_cours="m-1")
    relire(page)
    expect(page.locator("#srv-dep-aide")).to_contain_text("Autre déposée à ")
    expect(menu.locator("option")).to_have_count(6)
    expect(menu).to_have_value("m-3")

    autre = ecran(largeur).page                       # pour tous, mais le menu ne bouge que là où l'on a déposé
    ouvrir(autre, largeur, s.id)
    expect(autre.locator("#srv-dep-aide")).to_contain_text("Autre déposée à ")
    expect(autre.locator("#srv-mission")).to_have_value("")


def test_qui_voit_quoi(banc, ecran, monkeypatch, tmp_path):
    s = pret_a_changer(banc, monkeypatch, tmp_path)
    ecran_du_pilote = ecran(390, pilote=True).page    # pilote sans les missions : l'écran d'avant
    ouvrir(ecran_du_pilote, 390, s.id)
    assert actifs(ecran_du_pilote) == ["Pause", "Relancer", "Arrêter"]
    expect(ecran_du_pilote.locator("#srv-charger")).to_have_count(1)
    expect(ecran_du_pilote.locator("#srv-supprimer, #srv-deposer, .srv-depot, #srv-bot")).to_have_count(0)

    async def non(db, user):
        return False

    async def oui(db, user):
        return True

    page = ecran(390, pilote=True).page
    monkeypatch.setattr(centre_api, "peut_piloter_agent", non)       # un chef d'escadrille : les missions seules
    monkeypatch.setattr(centre_api, "peut_gerer_missions", oui)
    page.reload()
    ouvrir(page, 390, s.id)
    expect(page.locator("#srv-supprimer, #srv-deposer")).to_have_count(2)
    expect(page.locator("#srv-charger, #srv-pause-auto, #cc-srv-ordres, #cc-srv-diag")).to_have_count(0)
    expect(page.locator(PANNEAU + ' [data-act="agent-srv-geste"]')).to_have_count(1)
    poser_une_pause = {"type": "mission-pause", "instance": CLE, "attendue": MISSION, "attendue_depuis": DEPUIS,
                       "preavis_s": 0, "langue": "fr"}
    monkeypatch.setattr(centre_api, "peut_piloter_agent", oui)
    assert banc.centre.post(f"{CENTRE}/ordres?serveur={s.id}", json=poser_une_pause).status_code == 201
    monkeypatch.setattr(centre_api, "peut_piloter_agent", non)
    relire(page)                                      # l'ordre d'un autre se voit, sans « Annuler l'ordre »
    expect(bande(page)).to_contain_text("En attente")
    expect(page.locator("#srv-annuler-ordre")).to_have_count(0)

    moi = {"id": "333", "name": "Chef", "avatar_hash": None, "lang": "fr", "squadron": None,
           "capabilities": ["agent.missions", "command.access"], "is_admin": False, "name_prefixes": [],
           "wing": {"designation": "Ready Room", "tag": "Ready Room"}, "command_rank": None, "invite": None,
           "fuseau": "Europe/Paris", "tuiles_partagees": "", "escadrilles_amies": []}
    page.route("**/api/me", lambda route: route.fulfill(json=moi))
    page.reload()
    expect(page.locator('#view-cc-serveur .srv-inst')).to_be_visible()
    expect(page.locator('button[data-cc-nav="serveur"]')).not_to_have_attribute("hidden", "")

    for pilotage, annonces, attendu in (("1", TOUS, "Déposer et supprimer : agent RRA-V1.13.0 ou plus requis."),
                                        ("0", CHANGER, None)):
        canal(banc, s.jeton, pilotage, annonces)
        page.reload()
        ouvrir(page, 390, s.id)
        if attendu:
            expect(page.locator(PANNEAU + " .srv-depot")).to_have_text(attendu)
        else:
            expect(page.locator(PANNEAU + " > .cc-note")).to_contain_text("case décochée")
            expect(page.locator(PANNEAU + " .srv-depot")).to_have_count(0)
        expect(page.locator("#srv-supprimer, #srv-deposer")).to_have_count(0)


def test_a_360_px_dans_les_deux_langues_sans_debordement(banc, ecran, monkeypatch, tmp_path):
    long = "x" * 96
    s = pret_a_changer(banc, monkeypatch, tmp_path, "Foothold Caucasus", long)
    vu = ecran(360)
    page = vu.page
    retenus = retenir_l_envoi(page)
    au_doigt(page)
    ouvrir(page, 360, s.id)
    chemin = fichier_miz(tmp_path, long + ".miz")

    def large():
        sans_debordement(page)
        trop = page.evaluate("""() => Array.from(document.querySelectorAll('#view-cc-serveur .srv-p *'))
            .filter(e => e.getClientRects().length && !e.closest('select') && e.getBoundingClientRect().right > 360.5)
            .map(e => e.className)""")
        assert trop == []

    for langue in ("fr", "en"):
        page.locator(f'.lang-toggle button[data-lang="{langue}"]').first.dispatch_event("click")
        page.locator("#srv-mission").select_option("m-2")
        large()
        page.locator("#srv-supprimer").click()
        large()
        hauteurs_de_44(page, "#srv-charger", "#srv-supprimer", "#srv-deposer", '.srv-p [data-act="agent-srv-confirmer"]',
                       '.srv-p [data-act="agent-srv-annuler"]')
        page.locator('.srv-p [data-act="agent-srv-annuler"]').click()
        choisir_un_fichier(page, chemin)              # « existe déjà »
        large()
        hauteurs_de_44(page, '.srv-p [data-act="agent-srv-confirmer"]')
        page.locator('.srv-p [data-act="agent-srv-annuler"]').click()
    deposer, aide = page.locator("#srv-deposer").bounding_box(), page.locator("#srv-dep-aide").bounding_box()
    assert aide["y"] >= deposer["y"] + deposer["height"]              # dessous au téléphone
    choisir_un_fichier(page, chemin)
    page.locator('.srv-p [data-act="agent-srv-confirmer"]').click()
    expect(page.locator(PANNEAU + ' [role="progressbar"]')).to_be_visible()
    large()


def test_le_refus_d_un_envoi_ne_se_perd_pas(banc, ecran, monkeypatch, tmp_path):
    """Lu sous le bouton ; sinon (un autre dépôt y est montré, autre instance, autre écran) le message bref le dit."""
    s = pret_a_changer(banc, monkeypatch, tmp_path)
    etat(banc, s.jeton, instance(), instance(cle="DCS.server2"))
    page = ecran(1280).page
    ouvrir(page, 1280, s.id)
    retenus = retenir_l_envoi(page)
    chemin = fichier_miz(tmp_path)
    toast, aide = page.locator("#toast"), page.locator("#srv-dep-aide")
    occupe, existe = "Un dépôt est déjà en cours sur cette instance", "Cette mission existe déjà sur le serveur"

    def envoyer():
        choisir_un_fichier(page, chemin)
        expect(page.locator(PANNEAU + ' [role="progressbar"]')).to_be_visible()
        for _ in range(100):
            if retenus:
                return
            page.wait_for_timeout(50)

    def un_autre_depose() -> str:
        banc.horloge["t"] += timedelta(seconds=1)
        autre = Path(fichier_miz(tmp_path, "Le sien.miz")).read_bytes()
        r = banc.centre.post(f"{CENTRE}/missions?instance={CLE}&nom=Le+sien.miz", content=autre)
        assert r.status_code == 201, r.text
        return r.json()["ordres"]["liste"][0]["id"]

    def refuser():
        route = retenus.pop(0)
        url = urlsplit(route.request.url)
        r = banc.centre.post(f"{url.path}?{url.query}", content=Path(chemin).read_bytes())
        assert r.status_code == 409, r.text
        route.fulfill(status=409, content_type="application/json", body=r.content)

    def finir(ordre):
        canal(banc, s.jeton, annonces=CHANGER)
        rendre(banc, s.jeton, ordre, "fait", "mission ajoutée")
        relire(page)
        toast.click()
        expect(toast).not_to_have_class(re.compile(r"\bshow\b"))

    envoyer()                                   # l'écran sait déjà le dépôt de l'autre quand le refus arrive
    ordre = un_autre_depose()
    relire(page)
    refuser()
    expect(toast).to_have_text(occupe)
    expect(toast).to_have_class(re.compile(r"\berreur\b"))
    expect(page.locator(PANNEAU + " .srv-dep-cours")).to_contain_text("Le sien.miz")
    finir(ordre)

    envoyer()                                   # il ne le sait pas encore : lu sous le bouton, puis redit
    ordre = un_autre_depose()
    refuser()
    expect(aide).to_have_text(occupe)
    expect(toast).not_to_have_class(re.compile(r"\bshow\b"))
    relire(page)
    expect(page.locator(PANNEAU + " .srv-dep-cours")).to_contain_text("Le sien.miz")
    expect(toast).to_have_text(occupe)
    finir(ordre)

    for partir, revenir in (
            (lambda: fiche(page, s.id, "DCS.server2").click(), lambda: fiche(page, s.id).click()),
            (lambda: page.evaluate("location.hash = '#centre/escadre'"),
             lambda: page.evaluate("location.hash = '#centre/serveur'"))):
        lister(banc, s.jeton, LISTE, en_cours="m-1")
        relire(page)
        envoyer()
        partir()
        lister(banc, s.jeton, [*LISTE, NEUVE], en_cours="m-1")      # la mission est arrivée par un autre chemin
        refuser()
        expect(toast).to_have_text(existe)
        revenir()
        expect(aide).to_have_text(existe)
        toast.click()


NOMS_A_COMPARER = [
    "mission.miz", "Mission.MIZ", "FOOTHOLD Caucasus.Miz", "Été à Kobuleti.miz", "E\u0301te\u0301 a\u0300 Kobuleti.miz",
    "ÉTÉ.miz", "ΟΔΟΣ.miz", "İstanbul.miz", "STRAẞE.miz",
    ".miz", "a.miz", "a.mi", "a" * 96 + ".miz", "a" * 97 + ".miz", "e\u0301" * 48 + ".miz", "e\u0301" * 48 + "a.miz",
    "\U0001d538" * 96 + ".miz", "\U0001d538" * 97 + ".miz",
    "CON.miz", "con.autre.miz", "Prn.miz", "AUX.MIZ", "nul.miz", "NUL  .miz", "CONIN$.miz", "conout$.miz", "COM0.miz",
    "com¹.miz", "LPT9.miz", "lpt³ .miz", "CONSOLE.miz", "COM10.miz", "nul_1.miz",
    *(f"a{c}b.miz" for c in '<>:"/\\|?*'), "a\tb.miz", "a\x00b.miz", "a\x7fb.miz", "a\x9fb.miz", "a\nb.miz",
    "mission.zip", "mission.miz ", "mission.miz.", " espace.miz", "Été 'à' (1) & #2.MiZ",
]


def test_les_noms_ont_le_meme_verdict_a_l_ecran_et_a_l_app(navigateur):
    """`commandSrvNomAdmis` et `commandSrvNomCompare`, prises telles quelles dans `app.js`."""
    js = (Path(__file__).resolve().parent.parent / "app" / "static" / "app.js").read_text(encoding="utf-8")
    admis = re.search(r"(?ms)^function commandSrvNomAdmis\(nom\)\{.*?^\}", js).group(0)
    compare = re.search(r"(?m)^function commandSrvNomCompare\(nom\)\{.*\}$", js).group(0)
    page = navigateur.new_page()
    try:
        a_l_ecran = page.evaluate(
            f"noms => {{ {admis}\n{compare}\nreturn noms.map(n => [commandSrvNomAdmis(n), commandSrvNomCompare(n)]); }}",
            NOMS_A_COMPARER)
    finally:
        page.close()
    ici = [[agent_missions.nom_de_fichier_admis(n), agent_missions.nom_compare(n)] for n in NOMS_A_COMPARER]
    assert dict(zip(NOMS_A_COMPARER, a_l_ecran)) == dict(zip(NOMS_A_COMPARER, ici))
    assert {v for v, _ in ici} == {True, False}


# --- Lot « rr-v2.0.1+48 » : arrêter la machine du serveur DCS ------------------------------------------------------------------
# Les six états de la maquette : avec des joueurs, sans joueur, pendant le préavis, après lui, éteinte, refusée.

MACHINE = TOUS + ",machine-arreter,machine-annuler"
NOTE_ARRET = "#cc-srv-inst .srv-mach > .rr-confirm"


def mach(page, serveur):
    return page.locator(f"#srv-mach-{serveur}")


def arreter_par_l_api(banc, serveur, preavis=300, vus=7) -> str:
    banc.horloge["t"] += timedelta(seconds=1)
    r = banc.centre.post(f"{CENTRE}/ordres?serveur={serveur}",
                         json={"type": "machine-arreter", "preavis_s": preavis, "joueurs_vus": vus, "langue": "fr"})
    assert r.status_code == 201, r.text
    return r.json()["ordres"]["liste"][0]["id"]


def test_arret_la_note_le_preavis_et_la_relecture(banc, ecran):
    """Avec des joueurs puis sans ; un joueur arrive note ouverte ; le choix, la note et le focus survivent à la relecture."""
    s = brancher(banc, "Alpha", instance(joueurs=0), instance(cle="DCS.server2", joueurs=None), annonces=MACHINE)
    vu = ecran(1280)
    page = vu.page
    envois = corps_envoyes(page)
    bouton, n = page.locator(f"#srv-am-{s.id}"), page.locator(NOTE_ARRET)
    expect(page.locator(".srv-tete #" + f"srv-am-{s.id}")).to_have_text("Arrêter la machine")
    bouton.click()
    expect(n.locator(".rr-confirm-titre")).to_have_text("Arrêter la machine « Alpha » ?")
    expect(n.locator(".rr-confirm-texte")).to_contain_text("ferment sans enregistrer. Rallumage impossible")
    expect(n.locator(".rr-confirm-texte")).to_contain_text("Aucun joueur connecté.")
    expect(n.locator("#srv-preavis")).to_have_count(0)
    expect(bouton).to_be_focused()
    etat(banc, s.jeton, instance(joueurs=3), instance(cle="DCS.server2", joueurs=None))      # un joueur arrive
    relire(page)
    expect(n.locator(".rr-confirm-texte")).to_contain_text("3 joueurs connectés.")
    menu = n.locator("#srv-preavis")
    expect(menu).to_have_value("300")
    assert menu.locator("option").all_inner_texts() == ["Aucun", "1 min", "5 min"]
    menu.select_option("60")
    menu.focus()
    page.evaluate("window.menuArret = document.getElementById('srv-preavis')")
    etat(banc, s.jeton, instance(joueurs=4, mission="Autre"), instance(cle="DCS.server2", joueurs=None))
    relire(page)                                                          # le panneau change autour de la note
    expect(page.locator("#cc-srv-inst .srv-f .m").first).to_have_text("Autre")
    expect(n.locator(".rr-confirm-texte")).to_contain_text("4 joueurs connectés.")
    expect(menu).to_have_value("60")
    expect(menu).to_be_focused()
    assert page.evaluate("window.menuArret === document.getElementById('srv-preavis')")      # le menu n'est pas réécrit
    menu.press("Escape")
    expect(n).to_have_count(0)
    expect(bouton).to_be_focused()
    bouton.click()
    expect(menu).to_have_value("300")
    vu.refus[f"POST {CENTRE}/ordres"] = "Un ordre est déjà en cours sur ce serveur."
    n.locator('[data-act="agent-srv-am-confirmer"]').click()
    expect(n.locator(".rr-confirm-err")).to_have_text("Un ordre est déjà en cours sur ce serveur.")
    relire(page)
    expect(n).to_have_count(1)
    n.locator('[data-act="agent-srv-am-confirmer"]').click()
    expect(n).to_have_count(0)
    assert envois[-1] == {"type": "machine-arreter", "preavis_s": 300, "joueurs_vus": 4, "langue": "fr"}
    expect(mach(page, s.id)).to_contain_text("Arrêter la machine · En attente")
    expect(bouton).to_have_count(0)


def test_arret_la_bande_l_annulation_et_les_commandes_grisees(banc, ecran):
    s = brancher(banc, "Alpha", instance(pause_auto="dcs"), annonces=MACHINE)
    lister(banc, s.jeton, ["Une", "Deux"], en_cours="m-1")
    ident = arreter_par_l_api(banc, s.id)
    canal(banc, s.jeton, annonces=MACHINE)
    etape(banc, ident, "preavis")
    vu = ecran(390)
    page = vu.page
    envois = corps_envoyes(page)
    b = mach(page, s.id).locator(".cc-note")
    expect(b.locator("span").first).to_have_text("Arrêter la machine · Préavis 5 min")
    ouvrir(page, 390, s.id)
    expect(page.locator("#srv-aide")).to_have_text("Arrêt de la machine en cours.")
    for selecteur in ("#srv-g-pause", "#srv-g-relancer", "#srv-g-arreter", "#srv-charger", "#srv-mission", "#srv-pause-auto"):
        expect(page.locator(selecteur)).to_be_disabled()
    ordres = page.locator('#cc-srv-ordres [data-act="agent-ordre"]')
    assert ordres.count() and all(not o.is_enabled() for o in ordres.all())
    annuler = b.locator(f"#srv-am-annuler-{s.id}")
    expect(annuler).to_have_text("Annuler l'ordre")
    annuler.click()
    expect(b).to_contain_text("Annulation demandée")
    expect(annuler).to_have_count(0)
    assert envois == [{"type": "machine-annuler", "annule": ident}]
    for valeur, dit in (("fermeture", "Fermeture de DCS"), ("envoi", "Envoi des .rrlog")):
        etape(banc, ident, valeur)
        relire(page)
        expect(b).to_contain_text("Arrêter la machine · " + dit)
        expect(mach(page, s.id).locator("button")).to_have_count(0)
    expect(page.locator("#cc-srv-ordres")).to_contain_text("Arrêter la machine")
    expect(page.locator("#cc-srv-ordres")).to_contain_text("Annuler l'arrêt de la machine")


def test_arret_la_machine_eteinte_et_le_dernier_resultat(banc, ecran):
    s = brancher(banc, "Alpha", instance(), annonces=MACHINE)
    vu = ecran(1280)
    page = vu.page
    bouton, dit = page.locator(f"#srv-am-{s.id}"), mach(page, s.id).locator(".cc-note")

    def finir(statut, detail):
        ident = arreter_par_l_api(banc, s.id)
        canal(banc, s.jeton, annonces=MACHINE)
        rendre(banc, s.jeton, ident, statut, detail)
        relire(page)

    for statut, detail, attendu, rouge in (
        ("refuse", "droit d'éteindre absent", "Refusé : le compte de l'agent n'a pas le droit d'éteindre Windows.", True),
        ("echec", "arrêt refusé par Windows", "Échec : Windows a refusé de s'éteindre. DCS est fermé.", True),
        ("refuse", "des joueurs sont connectés", "Des joueurs sont connectés.", True),
        ("refuse", "annulé", "Annulé", False),
    ):
        finir(statut, detail)
        expect(dit).to_contain_text(attendu)
        assert ("deny" in dit.get_attribute("class")) is rouge, detail
        expect(bouton).to_be_enabled()
    banc.horloge["t"] += timedelta(minutes=10)
    etat(banc, s.jeton, instance())
    relire(page)
    expect(mach(page, s.id).locator(".cc-note")).to_have_count(0)
    # `fait` : la machine se dit éteinte, les tirets, les fiches grises.
    for jeton in banc.db[AgentJeton]:
        jeton.emis_le = T0 - timedelta(days=1)
    ident = arreter_par_l_api(banc, s.id)
    canal(banc, s.jeton, annonces=MACHINE)
    for jeton in banc.db[AgentJeton]:
        jeton.annonce_le = jeton.dernier_envoi_le = None
    rendre(banc, s.jeton, ident, "fait", "arrêt de Windows demandé")
    relire(page)
    expect(dit).to_contain_text("Machine éteinte le ")
    expect(dit).to_contain_text(" par Kestrel.")
    expect(page.locator(".srv-bande .et")).to_contain_text("Éteint", ignore_case=True)
    expect(page.locator(".srv-bande .l:not(.tete) .z")).to_have_count(4)
    expect(page.locator(".srv-tete .age")).to_contain_text("dernier état reçu")
    expect(page.locator("#cc-srv-inst .srv-f")).to_have_class(re.compile("vieux"))
    expect(bouton).to_have_count(0)
    expect(page.locator(PANNEAU + " > .cc-note")).to_have_text("Machine éteinte.")
    expect(page.locator(PANNEAU + ' [data-act="agent-srv-geste"], #srv-pause-auto, #srv-mission')).to_have_count(0)
    etat(banc, s.jeton, instance())                   # l'agent revient
    banc.horloge["t"] += timedelta(minutes=3)
    etat(banc, s.jeton, instance())
    relire(page)
    expect(mach(page, s.id).locator(".cc-note")).to_have_count(0)
    expect(bouton).to_be_enabled()


def test_arret_deux_serveurs_une_seule_note_et_qui_voit_quoi(banc, ecran, monkeypatch):
    a = brancher(banc, "Alpha", instance(), annonces=MACHINE)
    b = brancher(banc, "Bravo", instance(), annonces=MACHINE)
    sans = brancher(banc, "Charlie", instance())                      # son agent n'annonce pas l'arrêt
    page = ecran(1280).page
    expect(page.locator(".srv-grp #" + f"srv-am-{a.id}")).to_have_count(1)
    expect(page.locator(f"#srv-am-{sans.id}")).to_have_count(0)
    expect(page.locator(f"#srv-mach-{sans.id}")).to_be_empty()
    n = page.locator(NOTE_ARRET)
    page.locator(f"#srv-am-{a.id}").click()
    page.locator(f"#srv-am-{b.id}").click()
    expect(n).to_have_count(1)
    expect(n.locator(".rr-confirm-titre")).to_have_text("Arrêter la machine « Bravo » ?")
    fiche(page, a.id).click()                                         # choisir une fiche ne la ferme pas
    expect(n).to_have_count(1)
    gestes(page).filter(has_text="Relancer").click()                  # une note de mission la ferme
    expect(n).to_have_count(0)
    expect(note(page)).to_have_count(1)
    page.locator(f"#srv-am-{a.id}").click()                           # et réciproquement
    expect(page.locator("#view-cc-serveur .rr-confirm")).to_have_count(1)
    expect(n).to_have_count(1)
    poser(banc, a.id, "mission-pause")                                # le geste n'est plus possible : la note se ferme
    relire(page)
    expect(n).to_have_count(0)
    expect(page.locator(f"#srv-am-{a.id}")).to_be_disabled()
    pris = page.locator(f"#srv-am-pris-{a.id}")
    expect(pris).to_have_text("Un ordre est déjà en cours sur ce serveur.")
    expect(page.locator(f"#srv-am-{a.id}")).to_have_attribute("aria-describedby", f"srv-am-pris-{a.id}")
    arreter_par_l_api(banc, b.id)

    async def non(db, user):
        return False

    pilote = ecran(1280, pilote=True).page                            # pilote sans les missions
    monkeypatch.setattr(centre_api, "peut_gerer_missions", non)
    pilote.reload()
    expect(mach(pilote, b.id)).to_contain_text("Arrêter la machine · En attente")      # la bande, pour tous
    expect(pilote.locator('[data-act^="agent-srv-am-"]')).to_have_count(0)
    expect(pilote.locator(f"#srv-mach-{a.id}")).to_have_count(0)


def test_arret_a_360_px_dans_les_deux_langues(banc, ecran):
    s = brancher(banc, "Alpha", instance(), annonces=MACHINE)
    brancher(banc, "Bravo", instance(), annonces=MACHINE)
    # 60 caractères sans espace : plus que les 40 qu'accepte la route, pour la marge.
    next(x for x in banc.db[AgentServeur] if x.id == s.id).nom = "x" * 60
    page = ecran(360).page
    au_doigt(page)

    def large():
        sans_debordement(page)
        trop = page.evaluate("""() => Array.from(document.querySelectorAll('#view-cc-serveur .cartouche *, #cc-srv-inst *'))
            .filter(e => e.getClientRects().length && !e.closest('select') && getComputedStyle(e).position !== 'absolute'
                && e.getBoundingClientRect().right > 360.5).map(e => e.tagName + '.' + e.className)""")
        assert trop == []

    for langue in ("fr", "en"):
        page.locator(f'.lang-toggle button[data-lang="{langue}"]').first.dispatch_event("click")
        bouton = page.locator(f"#srv-am-{s.id}")
        hauteurs_de_44(page, f"#srv-am-{s.id}")
        groupe = page.locator("#cc-srv-inst .srv-grp").first.bounding_box()
        assert bouton.bounding_box()["y"] > groupe["y"] + 20                       # sous la ligne au téléphone
        large()
        bouton.click()
        large()
        hauteurs_de_44(page, NOTE_ARRET + " #srv-preavis", NOTE_ARRET + ' [data-act="agent-srv-am-annuler"]',
                       NOTE_ARRET + ' [data-act="agent-srv-am-confirmer"]')
        page.locator(NOTE_ARRET + ' [data-act="agent-srv-am-annuler"]').click()
    arreter_par_l_api(banc, s.id)
    relire(page)
    hauteurs_de_44(page, f"#srv-am-annuler-{s.id}")
    large()


def test_arret_grise_mettre_a_jour_maintenant_du_serveur_qui_s_arrete(banc, releases, ecran):
    a = brancher(banc, "Alpha", instance(), annonces=MACHINE)
    b = brancher(banc, "Bravo", instance(), annonces=MACHINE)
    for s in (a, b):
        annoncer(banc, s, canal=False)
        assert banc.centre.put(f"{CENTRE}/version?serveur={s.id}", json={"version": V11}).status_code == 200
    page = ecran(1280).page
    boite = lambda s: page.locator(f'#cc-srv-version .cc-agent-srv[data-serveur="{s.id}"]')
    maintenant = lambda s: boite(s).locator('[data-act="agent-maj-maintenant"]')
    expect(maintenant(a)).to_be_enabled()
    ident = arreter_par_l_api(banc, a.id)
    relire(page)
    expect(maintenant(a)).to_be_disabled()
    expect(maintenant(a)).to_have_attribute("aria-describedby", f"av-arret-{a.id}")
    expect(boite(a).locator(".av-raison")).to_have_text("Arrêt de la machine en cours.")
    expect(boite(a).locator(f"#av-arret-{a.id}")).to_have_count(1)
    expect(boite(a).locator('[data-act="agent-maj-choix"]')).to_be_enabled()          # désigner sans demander reste permis
    expect(maintenant(b)).to_be_enabled()
    assert banc.centre.post(f"{CENTRE}/ordres?serveur={a.id}", json={"type": "machine-annuler", "annule": ident}).status_code == 201
    relire(page)
    expect(maintenant(a)).to_be_enabled()
    expect(boite(a).locator(".av-raison")).to_have_count(0)


def test_arret_les_deux_refus_des_boites_se_traduisent(banc, releases, ecran):
    s = brancher(banc, "Alpha", instance(), annonces=MACHINE)
    annoncer(banc, s, canal=False)
    assert designer(banc).status_code == 200
    vu = ecran(1280)
    page = vu.page
    page.locator('.lang-toggle button[data-lang="en"]').first.dispatch_event("click")
    ordres, version = page.locator("#cc-srv-ordres .cc-note.deny"), page.locator("#cc-srv-version .cc-note.deny")
    rrlog = page.locator('#cc-srv-ordres [data-act="agent-ordre"][data-type="rrlog"]')
    for motif, dit in (("Un arrêt de la machine est en cours.", "The machine is being shut down."),
                       ("Un motif inconnu.", "Un motif inconnu.")):
        vu.refus[f"POST {CENTRE}/ordres"] = motif
        rrlog.click()
        expect(ordres).to_have_text(dit)
        vu.refus[f"POST {CENTRE}/maintenant"] = motif
        page.locator('#cc-srv-version [data-act="agent-maj-maintenant"]').click()
        expect(version).to_have_text(dit)


def test_arret_la_note_reste_en_place_quand_l_autre_serveur_change(banc, ecran):
    a = brancher(banc, "Alpha", instance(), annonces=MACHINE)
    b = brancher(banc, "Bravo", instance(), annonces=MACHINE)
    page = ecran(1280).page
    page.locator(f"#srv-am-{a.id}").click()
    menu = page.locator(NOTE_ARRET + " #srv-preavis")
    menu.select_option("60")
    menu.focus()
    page.evaluate(f"""() => {{ window.note = document.querySelector('{NOTE_ARRET}');
                             window.menu = document.getElementById('srv-preavis'); }}""")

    def intacte():
        expect(menu).to_have_value("60")
        expect(menu).to_be_focused()
        assert page.evaluate(f"window.note === document.querySelector('{NOTE_ARRET}') "
                             "&& window.menu === document.getElementById('srv-preavis')")

    # L'agent de Bravo n'annonce plus l'arrêt : son bouton et son emplacement offert s'en vont.
    canal(banc, b.jeton, annonces=TOUS)
    relire(page)
    expect(page.locator(f"#srv-am-{b.id}")).to_have_count(0)
    intacte()
    canal(banc, b.jeton, annonces=MACHINE)
    relire(page)
    expect(page.locator(f"#srv-am-{b.id}")).to_have_count(1)
    intacte()
    ident = arreter_par_l_api(banc, b.id)                                    # la bande de Bravo
    relire(page)
    expect(mach(page, b.id).locator(".cc-note")).to_contain_text("En attente")
    intacte()
    assert banc.centre.post(f"{CENTRE}/ordres?serveur={b.id}", json={"type": "machine-annuler", "annule": ident}).status_code == 201
    etat(banc, b.jeton)                                                      # plus aucune instance
    relire(page)
    expect(page.locator("#cc-srv-inst .cc-state")).to_have_count(1)
    intacte()


def test_arret_un_refus_cede_la_place_a_la_bande_ou_a_l_extinction(banc, ecran):
    s = brancher(banc, "Alpha", instance(), annonces=MACHINE)
    vu = ecran(1280)
    page = vu.page
    bouton, n, toast = page.locator(f"#srv-am-{s.id}"), page.locator(NOTE_ARRET), page.locator("#toast")
    confirmer = n.locator('[data-act="agent-srv-am-confirmer"]')
    # Un autre a posé l'arrêt : le refus de la route se dit par le message bref, la bande prend la place de la note.
    bouton.click()
    ident = arreter_par_l_api(banc, s.id)
    confirmer.click()
    expect(n).to_have_count(0)
    expect(mach(page, s.id).locator(".cc-note")).to_contain_text("Arrêter la machine · En attente")
    expect(toast).to_have_text("Un arrêt de la machine est en cours.")
    assert banc.centre.post(f"{CENTRE}/ordres", json={"type": "machine-annuler", "annule": ident}).status_code == 201
    relire(page)
    # Une note qui porte un autre refus, puis l'arrêt court : même sort, à la relecture.
    for motif, ensuite in (("La mission a changé.", "arret"), ("Serveur injoignable.", "eteinte")):
        bouton.click()
        vu.refus[f"POST {CENTRE}/ordres"] = motif
        confirmer.click()
        expect(n.locator(".rr-confirm-err")).to_have_text(motif)
        relire(page)
        expect(n).to_have_count(1)                                     # sans arrêt ni extinction, elle reste
        if ensuite == "arret":
            ident = arreter_par_l_api(banc, s.id)
        else:
            for jeton in banc.db[AgentJeton]:
                jeton.emis_le = T0 - timedelta(days=1)
            ident = arreter_par_l_api(banc, s.id)
            canal(banc, s.jeton, annonces=MACHINE)
            for jeton in banc.db[AgentJeton]:
                jeton.annonce_le = jeton.dernier_envoi_le = None
            rendre(banc, s.jeton, ident, "fait", "arrêt de Windows demandé")
        relire(page)
        expect(n).to_have_count(0)
        expect(toast).to_have_text(motif)
        if ensuite == "arret":
            expect(mach(page, s.id).locator(".cc-note")).to_contain_text("En attente")
            assert banc.centre.post(f"{CENTRE}/ordres", json={"type": "machine-annuler", "annule": ident}).status_code == 201
            relire(page)
        else:
            expect(mach(page, s.id).locator(".cc-note")).to_contain_text("Machine éteinte le ")


def test_arret_sans_joueur_le_preavis_part_a_zero(banc, ecran):
    s = brancher(banc, "Alpha", instance(), annonces=MACHINE)
    page = ecran(1280).page
    envois = corps_envoyes(page)
    n = page.locator(NOTE_ARRET)
    page.locator(f"#srv-am-{s.id}").click()
    expect(n.locator("#srv-preavis")).to_have_value("300")
    etat(banc, s.jeton, instance(joueurs=0))                              # les joueurs sont partis, note ouverte
    relire(page)
    expect(n.locator("#srv-preavis")).to_have_count(0)
    n.locator('[data-act="agent-srv-am-confirmer"]').click()
    expect(n).to_have_count(0)
    assert envois == [{"type": "machine-arreter", "preavis_s": 0, "joueurs_vus": 0, "langue": "fr"}]


def test_arret_la_note_ferme_une_note_de_jeton(banc, ecran):
    s = brancher(banc, "Alpha", instance(), annonces=MACHINE)
    page = ecran(1280).page
    jeton = page.locator("#cc-srv-jeton .rr-confirm")
    page.locator('#cc-srv-jeton [data-act="agent-remplacer"]').click()
    expect(jeton).to_have_count(1)
    page.locator(f"#srv-am-{s.id}").click()
    expect(page.locator(NOTE_ARRET)).to_have_count(1)
    expect(jeton).to_have_count(0)
    expect(page.locator("#view-cc-serveur .rr-confirm")).to_have_count(1)
