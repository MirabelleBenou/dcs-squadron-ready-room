"""Lot « La version de l'agent, instance par instance » -- la boîte « Version de l'agent » dans un vrai navigateur.

Le banc navigateur de `test_centre_plusieurs_serveurs` (vraies routes, base en mémoire) et les annonces de
`test_agent_versions`. Sauté sans Playwright ou sans Chromium.
"""
from __future__ import annotations

import re
from datetime import timedelta
from pathlib import Path

import test_agent_serveurs as serveurs_dcs
import test_agent_versions as versions
import test_centre_plusieurs_serveurs as multi
from test_agent_serveurs import CENTRE, T0, ajouter
from test_agent_versions import V9, V10, V11, annoncer, designer, envoyer_l_etat, serveur
from test_centre_plusieurs_serveurs import bloc, ecritures, expect, geste, relire, sans_debordement

banc, releases = serveurs_dcs.banc, versions.releases          # la vraie App ; des releases de la plus récente à la plus ancienne
navigateur, ecran = multi.navigateur, multi.ecran


def test_aucun_texte_ne_donne_la_version_d_agent_requise():
    """Lot « Retirer les mentions de la version d'agent requise » : ni texte ni commentaire ne porte un numéro."""
    app = Path(__file__).resolve().parents[1] / "app"
    for chemin in (app / "static" / "app.js", app / "langue.py"):
        assert re.findall(r"RRA-V\d[^\n]*", chemin.read_text(encoding="utf-8")) == [], chemin.name


def envoi(page, geste_, methode="PUT"):
    """Le corps de l'écriture que `geste_` provoque."""
    with page.expect_request(lambda r: r.method == methode and "/api/command/agent/" in r.url) as requete:
        geste_()
    return requete.value.post_data_json if requete.value.post_data else None


def test_l_encadre_la_confirmation_puis_la_requete(banc, releases, ecran):
    serveur(banc)
    designer(banc, V10)
    vu = ecran(390)
    page, boite = vu.page, vu.page.locator("#cc-srv-version")
    encadre, note = boite.locator(".av-neuf"), boite.locator(".rr-confirm")
    expect(boite.locator(".av-l").first).to_contain_text("à jour avec la version désignée")
    expect(encadre).to_contain_text("RRA-V1.11.0 est sortie le")
    expect(encadre).to_contain_text("le serveur l'installe dans les 5 minutes")
    geste(boite, "agent-maj-passer").click()
    expect(note).to_contain_text("Passer à RRA-V1.11.0 ?")
    expect(note).to_contain_text("La mission en cours n'est pas coupée")
    expect(encadre).to_have_count(0)                                       # caché tant que la note est ouverte
    expect(geste(boite, "agent-maj-conf-annuler")).to_be_focused()
    geste(boite, "agent-maj-conf-annuler").click()
    expect(geste(boite, "agent-maj-passer")).to_be_focused()
    assert ecritures(vu) == []
    geste(boite, "agent-maj-passer").click()
    assert envoi(page, geste(boite, "agent-maj-conf-ok").click) == {"version": V11, "maintenant": True}
    expect(boite.locator(".av-l").first).to_contain_text("RRA-V1.11.0 en cours d'installation, dans les 5 minutes")
    expect(encadre).to_have_count(0)
    expect(geste(boite, "agent-maj-choix")).to_be_focused()
    expect(boite.locator(".av-pied")).to_contain_text("Agent à l'écoute")
    sans_debordement(page)


def test_choisir_dans_la_liste_annuler_et_le_focus(banc, releases, ecran):
    serveur(banc)
    designer(banc, V10)
    vu = ecran(1280)
    page, boite = vu.page, vu.page.locator("#cc-srv-version")
    choix, note = geste(boite, "agent-maj-choix"), boite.locator(".rr-confirm")
    expect(boite.locator(".av-pied")).to_contain_text("vérifié sur la release officielle")
    expect(geste(boite, "agent-maj-designer")).to_have_count(0)
    choix.select_option(V9)
    expect(note).to_contain_text("Plus ancienne que celle du serveur : rien ne s'installe.")
    geste(boite, "agent-maj-conf-annuler").click()
    expect(note).to_have_count(0)
    expect(choix).to_have_value(V10)
    expect(choix).to_be_focused()
    choix.select_option(V9)
    choix.press("Escape")
    expect(note).to_have_count(0)
    expect(choix).to_be_focused()
    assert ecritures(vu) == []
    choix.select_option(V9)
    assert envoi(page, geste(boite, "agent-maj-conf-ok").click) == {"version": V9}
    expect(choix).to_have_value(V9)
    choix.select_option("")
    assert envoi(page, geste(boite, "agent-maj-conf-ok").click) == {"version": None}
    expect(boite.locator(".av-raison")).to_have_text("Le mode attend une version désignée.")
    for bouton in geste(boite, "agent-maj-mode").all():
        expect(bouton).to_be_disabled()


def test_les_deux_modes_au_clavier(banc, releases, ecran):
    serveur(banc)
    designer(banc, V10)
    vu = ecran(390)
    page, boite = vu.page, vu.page.locator("#cc-srv-version")
    expect(boite.get_by_role("group", name="Mise à jour")).to_be_visible()
    manuel, automatique = (boite.locator(f'[data-mode="{m}"]') for m in ("prevenir", "automatique"))
    for bouton, touche, mode in ((automatique, "Enter", "automatique"), (manuel, "Space", "prevenir")):
        bouton.focus()
        assert envoi(page, lambda: page.keyboard.press(touche)) == {"mode": mode}
        expect(bouton).to_have_attribute("aria-pressed", "true")
        expect(bouton).to_be_focused()
    expect(automatique).to_have_attribute("aria-pressed", "false")
    assert ecritures(vu) == [f"PUT {CENTRE}/mode?serveur=1"] * 2


def test_mettre_a_jour_maintenant_seulement_quand_il_sert(banc, releases, ecran):
    s = serveur(banc)
    designer(banc)
    vu = ecran(1280)
    page, boite = vu.page, vu.page.locator("#cc-srv-version")
    situation, maintenant = boite.locator(".av-l").first, geste(boite, "agent-maj-maintenant")
    expect(situation).to_contain_text("RRA-V1.11.0 disponible, à lancer ci-dessous")
    assert envoi(page, maintenant.click, "POST") is None
    expect(situation).to_contain_text("en cours d'installation")
    expect(maintenant).to_have_count(0)
    assert ecritures(vu) == [f"POST {CENTRE}/maintenant?serveur=1"]
    annoncer(banc, s, pilotage="0")
    relire(page)
    expect(situation).to_contain_text("RRA-V1.11.0 à installer dans l'assistant, sur le serveur")
    expect(maintenant).to_have_count(0)
    expect(boite.locator(".av-raison")).to_contain_text("n'est pas cochée dans l'assistant")
    for bouton in geste(boite, "agent-maj-mode").all():
        expect(bouton).to_be_disabled()
    ajouter(banc, "Bravo")                                                 # jamais annoncé
    assert banc.centre.put(CENTRE + "/version?serveur=1", json={"version": V10}).status_code == 200
    relire(page)
    premier, second = bloc(page, "cc-srv-version", 1), bloc(page, "cc-srv-version", 2)
    expect(second.locator(".av-raison")).to_have_text("Le mode attend la première annonce du serveur.")
    # Rien ne s'installera d'ici (serveur muet, ou non piloté) : l'encadré désigne, il ne « passe » pas.
    for une in (premier, second):
        expect(geste(une, "agent-maj-passer")).to_have_text("Désigner")


def test_les_instances_six_codes_et_un_etat_perime(banc, releases, ecran):
    s = serveur(banc)
    designer(banc)
    envoyer_l_etat(banc, s, {"cle": "a", "nom": "Caucase", "etat": "inconnu"})
    vu = ecran(390)
    page, boite = vu.page, vu.page.locator("#cc-srv-version")
    expect(boite).to_contain_text("Versions par instance : aucune reçue.")
    long = "N" * 100

    def instance(cle, nom, service, pose, attend=None):
        return {"cle": cle, "nom": nom, "etat": "inconnu", "agent_service": service, "agent_pose": pose, "agent_attend": attend}

    envoyer_l_etat(banc, s, instance("a", "A", "1.11.0", "1.11.0"), instance("b", "B", "1.10.0", "1.10.0"),
                   instance("c", "C", "1.9.0", "1.10.0", "mission"), instance("d", "D", None, "1.10.0", "demarrage"),
                   instance("e", "E", "1.9.0", "1.10.0", "echec"), instance("f", long, None, "1.10.0"))
    relire(page)
    lignes = boite.locator(".av-i")
    expect(lignes).to_have_count(6)
    for rang, texte in enumerate(("à jour", "RRA-V1.11.0 à venir", "à la prochaine mission", "au démarrage de DCS",
                                  "non chargée : demander un diagnostic", "état inconnu")):
        expect(lignes.nth(rang).locator(".av-pt")).to_contain_text(texte.replace("RRA-V1.11.0", "1.11.0"))
    expect(lignes.nth(3).locator(".av-v")).to_have_text("—")
    expect(boite.locator(".av-i.vieux")).to_have_count(0)
    expect(boite.locator(".av-t .av-d")).to_have_count(0)
    for largeur in (320, 390):
        page.set_viewport_size({"width": largeur, "height": 900})
        sans_debordement(page)
    banc.horloge["t"] = T0 + timedelta(minutes=10)
    relire(page)
    expect(boite.locator(".av-i.vieux")).to_have_count(6)
    expect(boite.locator(".av-t .av-d")).to_contain_text("à")


def test_deux_serveurs_chacun_sa_boite(banc, releases, ecran, monkeypatch):
    for s in (ajouter(banc, "Alpha"), ajouter(banc, "Bravo")):
        annoncer(banc, s)
    vu = ecran(1280)
    page = vu.page
    premier, second = bloc(page, "cc-srv-version", 1), bloc(page, "cc-srv-version", 2)
    expect(page.locator("#cc-srv-version .av-neuf")).to_have_count(2)
    geste(second, "agent-maj-passer").click()
    expect(second.locator(".rr-confirm")).to_be_visible()
    expect(premier.locator(".av-neuf")).to_be_visible()
    geste(premier, "agent-maj-choix").select_option(V10)                    # une seule note à la fois
    expect(second.locator(".rr-confirm")).to_have_count(0)
    expect(geste(second, "agent-maj-choix")).to_have_value("")
    geste(premier, "agent-maj-choix").press("Escape")
    geste(second, "agent-maj-passer").click()
    geste(second, "agent-maj-conf-ok").click()
    expect(second.locator(".av-l").first).to_contain_text("en cours d'installation")
    expect(premier.locator(".av-l").first).to_contain_text("aucune version désignée")
    expect(geste(premier, "agent-maj-choix")).to_have_value("")
    assert ecritures(vu) == [f"PUT {CENTRE}/version?serveur=2"]
    sans_debordement(page)

    async def injoignable():
        return {"disponible": False, "releases": []}

    monkeypatch.setattr(serveurs_dcs.agent, "lister_releases", injoignable)
    page.reload()
    expect(page.locator("#cc-srv-ordres")).to_be_visible()
    multi.deplier(page)
    expect(page.locator("#cc-srv-version .cc-note.deny")).to_have_count(1)
    expect(page.locator("#cc-srv-version .cc-note.deny")).to_contain_text("GitHub")
    expect(page.locator("#cc-srv-version .av-neuf")).to_have_count(0)
