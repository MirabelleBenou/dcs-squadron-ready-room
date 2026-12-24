"""Lot « Le diagnostic de l'agent » -- la boîte « Rapports de diagnostic » et la cause d'un état inconnu, dans un vrai
navigateur, à deux largeurs.

Mêmes fixtures que `test_centre_plusieurs_serveurs` : les fichiers de `app/static` tels quels et les vraies routes de
`/api/command/agent`, sur la base en mémoire de `test_agent_serveurs`. Sauté sans Playwright ou sans Chromium.
"""
from __future__ import annotations

import re
from datetime import timedelta

import test_agent_serveurs as serveurs_dcs
from test_agent_serveurs import CENTRE, T0, ajouter, bearer, lire_les_ordres
from test_centre_plusieurs_serveurs import LARGEURS, ecran, expect, navigateur, relire  # noqa: F401 -- fixtures

banc = serveurs_dcs.banc

ANNONCE = {"X-RR-Agent-Ordres": "rrlog,agent-maj,agent-version,diagnostic"}
# Un texte long (il défile), avec un mot sans espace (il se coupe) et du HTML (il reste du texte).
LONG = "<b>gras</b> <script>alert(1)</script>\n" + "\n".join(f"ligne {n}" for n in range(60)) + "\n" + "x" * 400


def envoyer(banc, jeton: str, texte: str, **en_tetes) -> str:
    banc.horloge["t"] += timedelta(minutes=1)                       # chaque rapport est plus récent que le précédent
    r = banc.client.post("/api/agent/diagnostic", content=texte.encode(), headers=bearer(jeton, **en_tetes))
    assert r.status_code == 200, r.text
    return r.json()["id"]


def sans_debordement(page):
    assert page.evaluate("document.documentElement.scrollWidth - innerWidth") <= 0
    dehors = page.evaluate("""() => [...document.querySelectorAll('#cc-srv-ordres *, #cc-srv-diag *')].filter(e => {
        if(e.closest('pre') && e.tagName !== 'PRE') return false;
        if(e.closest('thead')) return false;                        // en cartes, l'en-tête est masqué
        const r = e.getBoundingClientRect(), b = e.closest('.cc-block').getBoundingClientRect();
        return r.width && r.right > b.right + 1; }).map(e => e.tagName + '.' + e.className)""")
    assert dehors == []


@LARGEURS
def test_bouton_grise_puis_actif_et_cause_sur_la_fiche(banc, ecran, largeur):
    jeton = ajouter(banc, "Alpha").jeton
    r = banc.client.post("/api/agent/etat", headers=bearer(jeton), json={
        "format": 1, "releve_le": T0.isoformat(),
        "instances": [{"cle": "a", "etat": "inconnu", "cause": "fige"}, {"cle": "b", "etat": "inconnu"}]})
    assert r.status_code == 200, r.text
    vu = ecran(largeur)
    page = vu.page
    ordres = page.locator("#cc-srv-ordres")
    diag, aide = ordres.locator('[data-type="diagnostic"]'), page.locator("#cc-agent-diag-requis")
    expect(ordres.locator('[data-act="agent-ordre"]')).to_have_count(4)
    expect(ordres.locator('[data-act="agent-ordre"]').last).to_have_text("Demander un diagnostic")
    expect(diag).to_be_disabled()
    expect(diag).to_have_attribute("aria-describedby", "cc-agent-diag-requis")
    expect(aide).to_have_text("Diagnostic : agent RRA-V1.10.0 ou plus requis.")
    expect(ordres.locator('[data-type="rrlog"]')).to_be_enabled()
    expect(page.locator("#cc-srv-inst .srv-f .m")).to_have_text(["DCS ne répond plus", "—"])
    sans_debordement(page)

    assert lire_les_ordres(banc, jeton, **ANNONCE).status_code == 204
    relire(page)
    expect(diag).to_be_enabled()
    expect(aide).to_have_count(0)
    diag.click()
    expect(ordres).to_contain_text("En attente")
    assert [o["type"] for o in lire_les_ordres(banc, jeton, **ANNONCE).json()["ordres"]] == ["diagnostic"]


@LARGEURS
def test_lire_fermer_echec_et_relecture(banc, ecran, largeur):
    jeton = ajouter(banc, "Alpha").jeton
    vu = ecran(largeur)
    page = vu.page
    boite = page.locator("#cc-srv-diag")
    expect(boite.locator(".cc-state")).to_have_text("Aucun rapport reçu.")
    expect(boite.locator("table")).to_have_count(0)

    long = envoyer(banc, jeton, LONG, **{"X-RR-Agent-Origine": "ordre", "X-RR-Agent-Version": "RRA-V1.10.0"})
    court = envoyer(banc, jeton, "court")
    relire(page)
    lire, autre = page.locator(f"#cc-diag-lire-{long}"), page.locator(f"#cc-diag-lire-{court}")
    pre = boite.locator("pre")
    expect(lire).to_have_text("Lire")
    for bouton in (lire, page.locator(f"#cc-diag-fichier-{long}")):        # cinq boutons pareils : la date les distingue
        expect(bouton).to_have_attribute("aria-describedby", f"cc-diag-recu-{long}")
        expect(bouton).to_have_accessible_description(re.compile(r"\d{4} · \d{2}:\d{2}"))
    lire.click()
    expect(pre).to_have_js_property("textContent", LONG)
    expect(pre.locator("*")).to_have_count(0)                               # le HTML reste du texte
    expect(lire).to_have_text("Fermer")
    expect(lire).to_have_attribute("aria-expanded", "true")
    expect(page.locator(f"#{lire.get_attribute('aria-controls')} pre")).to_have_count(1)
    assert pre.get_attribute("aria-label").startswith("Rapport reçu le ")
    assert pre.evaluate("e => e.scrollHeight > e.clientHeight && e.scrollWidth <= e.clientWidth + 1")
    sans_debordement(page)

    pre.focus()
    pre.evaluate("e => e.scrollTop = 120")
    relire(page)                                                            # rien de neuf : rien ne se redessine
    troisieme = envoyer(banc, jeton, "troisième")
    relire(page)                                                            # la boîte se redessine
    expect(page.locator(f"#cc-diag-lire-{troisieme}")).to_be_visible()
    expect(pre).to_be_focused()
    expect(pre).to_have_js_property("scrollTop", 120)
    expect(pre).to_have_js_property("textContent", LONG)

    autre.click()                                                           # un seul rapport ouvert à la fois
    expect(pre).to_have_count(1)
    expect(pre).to_have_text("court")
    expect(lire).to_have_attribute("aria-expanded", "false")
    autre.click()
    expect(pre).to_have_count(0)
    lire.click()
    expect(pre).to_have_js_property("textContent", LONG)
    assert vu.appels.count(f"GET {CENTRE}/rapports/{long}") == 1            # lu une seule fois

    vu.refus[f"GET {CENTRE}/rapports/{troisieme}"] = "Refus."
    dernier = page.locator(f"#cc-diag-lire-{troisieme}")
    dernier.click()
    expect(boite.locator(".cc-note.deny")).to_have_text("Lecture du rapport impossible.")
    expect(dernier).to_have_text("Lire")
    expect(dernier).to_have_attribute("aria-expanded", "false")
    expect(pre).to_have_count(0)
    dernier.click()
    expect(pre).to_have_text("troisième")
    expect(boite.locator(".cc-note.deny")).to_have_count(0)

    for n in range(5):                                                      # la purge emporte le rapport ouvert
        envoyer(banc, jeton, f"suivant {n}")
    relire(page)
    expect(dernier).to_have_count(0)
    expect(pre).to_have_count(0)
    expect(boite.locator(".cc-note.deny")).to_have_count(0)
    expect(boite.locator('[data-act="agent-diag-lire"]')).to_have_count(5)


@LARGEURS
def test_vue_reduite_du_droit_piloter_et_deux_serveurs(banc, ecran, largeur):
    alpha, bravo = ajouter(banc, "Alpha"), ajouter(banc, "Bravo")
    envoyer(banc, alpha.jeton, "d'Alpha", **{"X-RR-Agent-Origine": "assistant"})
    rapport = envoyer(banc, bravo.jeton, "de Bravo", **{"X-RR-Agent-Origine": "ordre"})
    vu = ecran(largeur, pilote=True)
    page = vu.page
    boite = page.locator("#cc-srv-diag")
    expect(page.locator("#cc-srv-jeton")).to_have_count(0)
    expect(boite.locator("thead th")).to_contain_text(["Reçu le", "Serveur", "Depuis", "Version", "Taille"])
    for texte in ("Alpha", "Bravo", "Assistant", "Centre"):
        expect(boite.locator("tbody")).to_contain_text(texte)
    fichier = page.locator(f"#cc-diag-fichier-{rapport}")
    expect(fichier).to_have_text("Télécharger")
    expect(fichier).to_have_attribute("href", f"{CENTRE}/rapports/{rapport}")
    expect(fichier).to_have_attribute("download", "")
    page.locator(f"#cc-diag-lire-{rapport}").click()
    expect(boite.locator("pre")).to_have_text("de Bravo")
    sans_debordement(page)
