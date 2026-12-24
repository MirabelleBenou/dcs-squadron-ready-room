"""Lot « Piloter les missions : l'écran » -- la fiche choisie, son panneau, les ordres de mission et le grand écran,
dans un vrai navigateur.

Mêmes fixtures que `test_centre_plusieurs_serveurs` : les fichiers de `app/static` tels quels et les vraies routes, sur la
base en mémoire de `test_agent_serveurs` ; l'agent parle par ses vraies routes. Sauté sans Playwright ou sans Chromium.
"""
from __future__ import annotations

import re
from datetime import timedelta
from urllib.parse import urlsplit

import pytest

import test_agent_serveurs as serveurs_dcs
from app.models import AgentOrdre
from test_agent_serveurs import CENTRE, T0, ajouter, bearer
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
    return page.locator(PANNEAU + ' > .cc-row [data-act="agent-srv-geste"]')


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
    charger = page.locator(PANNEAU + ' [data-type="mission-charger"]')
    montrer()
    expect(gestes(page)).to_have_text(["Pause", "Relancer", "Arrêter"], ignore_case=True)
    assert actifs(page) == ["Pause", "Relancer", "Arrêter"]
    expect(charger).to_be_enabled()

    montrer(instance("en-pause"))
    expect(gestes(page)).to_have_text(["Reprendre", "Relancer", "Arrêter"], ignore_case=True)
    assert actifs(page) == ["Reprendre", "Relancer", "Arrêter"]

    montrer(instance("mission-arretee", mission=None, joueurs=0))
    expect(page.locator(PANNEAU + " .srv-id")).to_contain_text("Aucune mission")
    assert actifs(page) == []
    expect(gestes(page).first).to_have_attribute("aria-describedby", "srv-etat")
    expect(charger).to_have_count(2)                  # sans mission, aucune n'est « en cours »
    expect(charger.first).to_be_enabled()

    for inst, dit in ((instance("dcs-arrete", mission=None, joueurs=None, pilotable=False), "DCS arrêté"),
                      (instance("inconnu", mission=None, joueurs=None, pilotable=False, cause="fige"), "DCS ne répond plus")):
        montrer(inst)
        expect(page.locator(PANNEAU + " .srv-id")).to_contain_text(dit)
        assert actifs(page) == []
        expect(page.locator("#srv-aide")).to_have_count(0)
        expect(charger.first).to_be_disabled()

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
def test_la_liste_des_missions(banc, ecran, largeur):
    s = brancher(banc, "Alpha", instance())
    vu = ecran(largeur)
    page = vu.page
    envois = corps_envoyes(page)
    ouvrir(page, largeur, s.id)
    zone, lignes = page.locator(PANNEAU), page.locator(PANNEAU + " .srv-m")
    expect(zone.locator(".cc-state")).to_have_text("Liste des missions non reçue.")
    assert lectures(vu) == 0

    lister(banc, s.jeton, [])
    relire(page)
    expect(zone.locator(".cc-state")).to_have_text("Aucune mission dans la liste du serveur.")

    noms = [f"Mission {n}" for n in range(1, 13)]
    lister(banc, s.jeton, noms, en_cours="m-2")
    relire(page)
    expect(lignes).to_have_count(10)
    expect(page.locator("#srv-tout")).to_have_text("Afficher les 12", ignore_case=True)
    expect(lignes.nth(1)).to_have_class(re.compile(r"\bla\b"))
    expect(lignes.nth(1).locator(".sqn-status")).to_have_text("En cours", ignore_case=True)
    expect(lignes.nth(1).locator("button")).to_have_count(0)
    expect(page.locator("#srv-charger-m-3")).to_have_text("Charger", ignore_case=True)
    expect(page.locator("#srv-charger-m-3")).to_have_attribute("aria-label", "Charger « Mission 3 »")
    page.locator("#srv-tout").click()
    expect(lignes).to_have_count(12)
    expect(page.locator("#srv-suite")).to_be_focused()
    lues = lectures(vu)
    relire(page)
    expect(lignes).to_have_count(12)                  # la liste dépliée le reste, et ne se relit pas
    assert lectures(vu) == lues

    page.locator("#srv-charger-m-12").click()
    dessous = lignes.nth(11).locator(".rr-confirm")
    expect(dessous.locator(".rr-confirm-titre")).to_have_text("Charger « Mission 12 » ?", ignore_case=True)
    expect(dessous.locator(".rr-confirm-texte")).to_have_text("La mission en cours s'arrête. 7 joueurs connectés.")
    dessous.locator("select").select_option("300")
    sans_debordement(page)
    dessous.locator('[data-act="agent-srv-confirmer"]').click()
    expect(bande(page)).to_contain_text("Charger « Mission 12 » · En attente")
    assert envois == [{"type": "mission-charger", "mission": "m-12", "preavis_s": 300, "instance": CLE, "attendue": MISSION,
                       "attendue_depuis": DEPUIS, "langue": "fr"}]
    expect(page.locator("#srv-charger-m-1")).to_be_disabled()
    page.locator("#srv-annuler-ordre").click()
    expect(page.locator("#srv-charger-m-1")).to_be_enabled()

    page.locator("#srv-charger-m-3").click()
    expect(note(page)).to_have_count(1)
    lister(banc, s.jeton, ["Une autre"], tronquee=True)   # `change_le` change : la liste se relit
    relire(page)
    expect(lignes).to_have_count(1)
    expect(lignes.first).to_contain_text("Une autre")
    expect(note(page)).to_have_count(0)                   # sa mission n'est plus dans la liste
    expect(zone).to_contain_text("Les 100 premières missions seulement.")

    vu.refus[f"GET {CENTRE}/missions"] = "Panne."
    lister(banc, s.jeton, ["Encore une"])
    relire(page)
    expect(zone.locator(".cc-note.deny")).to_have_text("Lecture des missions impossible.")
    expect(lignes.first).to_contain_text("Une autre")     # la liste déjà lue reste
    relire(page)
    expect(lignes.first).to_contain_text("Encore une")
    expect(zone.locator(".cc-note.deny")).to_have_count(0)

    etat(banc, s.jeton, instance("mission-arretee", mission=None, joueurs=0))
    relire(page)
    page.locator("#srv-charger-m-1").click()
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
    etat(banc, s.jeton, instance())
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
    expect(page.locator(PANNEAU + " .srv-h")).to_have_text("Server missions", ignore_case=True)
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
