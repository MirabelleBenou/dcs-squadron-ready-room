"""Lot « La prochaine mission, à l'accueil », dans un vrai navigateur.

Hors ligne, avec la fixture `ecran` de `test_escadre_centre_acces.py` : des réponses factices, des noms inventés. Les
heures se calculent depuis maintenant. Sauté sans Playwright ou sans Chromium.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from test_escadre_centre_acces import ecran, navigateur  # noqa: F401  (fixtures)

PARIS = ZoneInfo("Europe/Paris")
PETIT, BAS, TABLETTE = (390, 844), (360, 740), (1157, 800)


def _occ(ident, heures, *, type_="mission", etat=None, titre=None, carte="Germany (Cold War)", presents=14):
    debut = datetime.now(timezone.utc) + timedelta(hours=heures)
    return {"event_id": ident, "occ_date": debut.astimezone(PARIS).date().isoformat(), "start_at_utc": debut.isoformat(),
            "type": type_, "game_label": "DCS", "map_name": carte, "title": titre or f"Vol {ident}", "description": "",
            "duration_min": 120, "recurring": False, "is_override": False, "created_by": "700000000000000902",
            "created_at": "2026-01-01T00:00:00+00:00", "prive": False,
            "presence_counts": {"present": presents, "maybe": 0, "absent": 0}, "my_state": etat}


def _chemin_depots(occ):
    return f"/api/events/{occ['event_id']}/occurrences/{occ['occ_date']}/depots"


def _depot(ident, kind):
    return {"id": ident, "kind": kind, "nom": ident, "par": {"profile_id": "7", "nom": "Osprey"},
            "le": "2026-01-01T00:00:00+00:00", "taille": 10, "mien": False, "peut_retirer": False}


def _relire(page):
    page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")


def _moi(**champs):
    return {"id": "700000000000000901", "name": "Kestrel", "avatar_hash": None, "lang": "fr", "squadron": None,
            "capabilities": [], "is_admin": False, "name_prefixes": [], "command_rank": None, "invite": None,
            "wing": {"designation": "Ready Room", "full_name": None, "period": None, "sigle": None, "tag": "Ready Room",
                     "emblem_sha": None},
            "fuseau": "Europe/Paris", "tuiles_partagees": "", "escadrilles_amies": [], **champs}


def test_la_bande_montre_la_mission_la_plus_proche_parmi_les_miennes(ecran):
    commencee = _occ("commencee", -3, etat="present", titre="Retour de Fulda")
    occs = [_occ("absente", 1, etat="absent"), _occ("libre", 2, type_="jeulibre", etat="present"),
            _occ("vieille", -13, etat="present"), _occ("lointaine", 15 * 24, etat="present"),
            _occ("sansreponse", -1), commencee, _occ("apres", 5, type_="entrainement", etat="maybe")]
    v = ecran("", reponses={"/api/events": occs})
    bande = v.page.locator(".pm")
    bande.locator(".pm-t").filter(has_text="Retour de Fulda").wait_for()
    assert bande.locator(".pm-dans").inner_text() == "commencée"
    assert "Vous : présent · 14 présents" in bande.inner_text()
    occs.remove(commencee)
    occs[-1]["presence_counts"]["present"] = 1
    _relire(v.page)
    bande.locator(".pm-t").filter(has_text="Vol apres").wait_for()
    assert "~ Vous : peut-être · 1 présent" in bande.inner_text() and "1 présents" not in bande.inner_text()
    page = v.page

    def lire(*liste):
        occs[:] = liste
        with page.expect_response("**/api/events?*"):
            _relire(page)
        page.wait_for_timeout(150)
        return page.locator(".pm-t").all_inner_texts()

    reste = list(occs)
    assert lire(_occ("tot", -13, etat="present")) == [] and lire(_occ("tard", 15 * 24, etat="present")) == []
    assert lire(_occ("dedans", -11, etat="present")) == ["Vol dedans"]
    assert lire(_occ("bord", 14 * 24 - 1)) == ["Vol bord"]
    maintenant = datetime.now(timezone.utc).replace(microsecond=0)
    page.clock.set_fixed_time(maintenant)
    paire = [_occ("avant", 0, etat="present"), _occ("avenir", 0, etat="present")]
    for occ, heures in zip(paire, (-2, 2)):
        occ["start_at_utc"] = (maintenant + timedelta(hours=heures)).isoformat()
    assert lire(*paire) == ["Vol avenir"]
    lire(*reste)
    v.page.click("#landing-settings-btn")
    v.page.click("#landing-theme-control [data-lang='en']")
    assert "Next mission".upper() in bande.inner_text().upper() and "You: maybe · 1 present" in bande.inner_text()


def test_repondre_et_relire_aux_stations_la_derniere_lecture_l_emporte(ecran):
    proche, suivante = _occ("proche", 30, titre="Proche"), _occ("suivante", 60, titre="Suivante")
    occs = [proche, suivante]
    v = ecran("", reponses={"/api/events": occs, "/api/presences": {}})
    corps = []

    def noter(requete):
        if requete.method == "PUT":
            corps.append(json.loads(requete.post_data))
            proche["my_state"] = corps[-1]["state"]

    v.page.on("request", noter)
    v.page.locator(".pm-rep button").first.wait_for()
    lues = v.demandes.count("/api/events")
    v.page.evaluate("const b = document.querySelector('.pm-rep .a'); b.focus(); b.click(); b.click();")
    v.page.locator(".pm-s b.a").wait_for()
    assert corps == [{"event_id": "proche", "occ_date": proche["occ_date"], "state": "absent"}]
    assert v.demandes.count("/api/events") > lues
    assert v.page.locator(".pm-t").inner_text() == "Proche" and v.page.locator(".pm-act").count() == 0
    assert v.page.evaluate("document.activeElement.classList.contains('pm-lien')")
    _relire(v.page)
    v.page.wait_for_timeout(300)
    assert v.page.locator(".pm-t").inner_text() == "Proche"
    v.page.click("#station-planif-open")
    v.page.click("#back-to-landing")
    v.page.locator(".pm-t").filter(has_text="Suivante").wait_for()

    # Le temps réel relit aux stations seulement, et la dernière lecture demandée l'emporte.
    v = ecran("", reponses={"/api/events": [_occ("flux", 30, titre="Flux")]})
    page = v.page
    page.add_init_script("window.EventSource = class { constructor(){ window.__flux = this; } close(){} };")
    lues = []
    hier = (datetime.now(PARIS).date() - timedelta(days=1)).isoformat()
    page.on("request", lambda r: lues.append(r.url) if f"/api/events?from={hier}&" in r.url else None)
    page.reload()
    page.locator(".pm-rep").wait_for()
    signal = ("window.__flux.onmessage({data: JSON.stringify("
              "{type: 'invalidate', scope: 'presences', event_id: 'flux', occ_date: ''})})")
    avant = len(lues)
    page.evaluate(signal)
    page.wait_for_timeout(700)
    assert len(lues) == avant + 1
    page.click("#station-planif-open")
    page.evaluate(signal)
    page.wait_for_timeout(700)
    assert len(lues) == avant + 1
    page.click("#back-to-landing")
    page.locator(".pm-rep").wait_for()
    page.wait_for_timeout(300)

    retenues = []
    page.route("**/api/events?*", lambda r: retenues.append(r))
    for _ in range(2):
        _relire(page)
        page.wait_for_timeout(150)
    assert len(retenues) == 2
    for rang, titre in ((1, "Seconde"), (0, "Premiere")):
        retenues[rang].fulfill(status=200, content_type="application/json",
                               body=json.dumps([_occ("flux", 30, titre=titre)]))
        page.wait_for_timeout(300)
        assert page.locator(".pm-t").inner_text() == "Seconde"


def test_les_boutons_suivent_les_depots_de_l_occurrence(ecran):
    occ = _occ("depots", 30, etat="present")
    reponse = {"depots": [], "lecteur": True}
    v = ecran("", reponses={"/api/events": [occ], _chemin_depots(occ): reponse})
    page, actions = v.page, v.page.locator(".pm-act:not(.pm-att) .btn")

    def apres(depots):
        reponse["depots"] = depots
        with page.expect_response("**/depots"):
            _relire(page)
        page.wait_for_timeout(150)
        return actions.all_inner_texts()

    assert apres([_depot("t", "travail")]) == [] and page.locator(".pm-act").count() == 0
    assert apres([_depot("b1", "briefing")]) == ["Briefing"]
    lien = actions.first
    assert lien.get_attribute("href") == "/api/depots/b1" and lien.get_attribute("target") == "_blank"
    assert lien.get_attribute("aria-label") == "Ouvrir le briefing de Osprey (PDF, nouvel onglet)"
    assert apres([_depot("b1", "briefing"), _depot("b2", "briefing"), _depot("p", "paquet")]) == ["Briefings · 2", "Carte"]
    assert actions.first.get_attribute("href") == f"#planif/evenement/depots/{occ['occ_date']}"
    assert actions.last.get_attribute("href") == f"/outils/mission-map/?event=depots&occ={occ['occ_date']}"
    assert apres([_depot("c", "calque")]) == ["Carte"]
    page.route("**/depots", lambda r: r.fulfill(status=500, body="{}"))
    assert apres([]) == ["Carte"]
    page.unroute("**/depots")
    lues = v.demandes.count(_chemin_depots(occ))
    occ["my_state"] = None
    _relire(page)
    page.locator(".pm-rep").wait_for()
    assert actions.all_inner_texts() == ["Présent", "Peut-être", "Absent"]
    assert v.demandes.count(_chemin_depots(occ)) == lues


def test_ni_invite_ni_mission_ni_lecture_en_echec_l_accueil_ne_change_pas(ecran):
    def accueil_nu(page):
        page.wait_for_timeout(400)
        assert page.locator(".pm").count() == 0
        assert page.locator(".landing-sub").is_visible()
        assert page.evaluate("document.querySelector('.landing-logo').offsetWidth") == 132

    invite = _moi(invite={"jusqua": "2099-01-01T00:00:00+00:00"})
    v = ecran("", reponses={"/api/me": invite, "/api/events": [_occ("vue", 30)]})
    accueil_nu(v.page)
    urls = []
    v.page.on("request", lambda r: urls.append(r.url))
    v.page.evaluate("localStorage.setItem('rr_prochaine', '1')")
    v.page.reload()
    v.page.wait_for_load_state("networkidle")
    _relire(v.page)
    accueil_nu(v.page)
    hier = (datetime.now(PARIS).date() - timedelta(days=1)).isoformat()
    assert [u for u in urls if f"from={hier}&" in u and "/api/events?" in u] == []
    assert v.page.evaluate("localStorage.getItem('rr_prochaine')") is None

    occs = [_occ("vue", 30)]
    v = ecran("", reponses={"/api/events": occs})
    v.page.locator(".pm-rep").wait_for()
    cle = "localStorage.getItem('rr_prochaine')"
    assert v.page.evaluate(cle) == "1"
    v.page.route("**/api/events?*", lambda r: r.fulfill(status=500, body="{}"))
    with v.page.expect_response("**/api/events?*"):
        _relire(v.page)
    v.page.wait_for_timeout(300)
    assert v.page.locator(".pm-rep button").count() == 3   # à la relecture, la bande reste
    v.page.reload()                                        # au premier chargement, pas de bande
    accueil_nu(v.page)
    assert v.page.evaluate(cle) == "1"
    v.page.unroute("**/api/events?*")
    occs.clear()
    _relire(v.page)
    accueil_nu(v.page)
    assert v.page.evaluate(cle) is None


def test_la_place_est_tenue_et_les_stations_restent_entieres(ecran):
    hauts = "[...document.querySelectorAll('.station-tile:not(.hidden)')].map(e => Math.round(e.getBoundingClientRect().top))"
    for taille in (PETIT, BAS, TABLETTE):
        occ = _occ("place", 30, titre="Fulda")
        v = ecran("", taille=taille, droits=("command.access",),
                  reponses={"/api/events": [occ], _chemin_depots(occ): {"depots": [], "lecteur": True}})
        page = v.page
        page.locator(".pm-rep").wait_for()
        retenues = []
        page.route("**/api/events?*", lambda r: retenues.append(r))
        for etat in (None, "present"):
            occ["my_state"] = etat
            retenues.clear()
            page.reload()
            page.locator(".pm[aria-busy='true']").wait_for()
            assert page.locator(".pm-act .btn").count() == 2   # la place de « Briefing » et de « Carte »
            page.wait_for_timeout(600)
            attente = page.evaluate(hauts)
            for route in retenues:
                route.fulfill(status=200, content_type="application/json", body=json.dumps([occ]))
            page.locator(".pm:not([aria-busy])").wait_for()
            page.wait_for_timeout(300)
            assert page.evaluate(hauts) == attente, (taille, etat)
        page.unroute("**/api/events?*")
        for titre in ("Fulda", "Une très longue soirée au-dessus de la trouée " * 3):
            occ.update(title=titre[:120], my_state=None)
            _relire(page)
            page.locator(f".pm-lien[title='{titre[:120]}']").wait_for()
            assert page.evaluate("document.documentElement.scrollWidth") <= taille[0]
            assert page.evaluate("const p = document.querySelector('.pm'); p.scrollWidth <= p.clientWidth")
            for bouton in page.locator(".pm-rep button").all():
                assert bouton.bounding_box()["height"] >= 44
            if taille != TABLETTE:
                bas = page.evaluate("[...document.querySelectorAll('.station-tile:not(.hidden)')]"
                                    ".map(e => e.getBoundingClientRect().bottom)")
                assert len(bas) == 3 and max(bas) <= taille[1], (taille, titre[:5], bas)


def test_le_titre_ouvre_la_fiche_et_reste_du_texte(ecran):
    occ = _occ("fiche", 30, titre="<b>Fulda</b>", carte="<i>Syria</i>")
    detail = {**occ, "created_by_nom": "Osprey", "roster": {"present": [], "maybe": [], "absent": []}}
    v = ecran("", reponses={"/api/events": [occ], f"/api/events/fiche/occurrences/{occ['occ_date']}": detail})
    lien = v.page.locator(".pm-lien")
    lien.wait_for()
    assert lien.inner_text() == "<b>Fulda</b>" and lien.get_attribute("title") == "<b>Fulda</b>"
    assert v.page.locator(".pm b, .pm i").count() == 0 and "<i>Syria</i>" in v.page.locator(".pm").inner_text()
    lien.click()
    v.page.locator("#modal-overlay:not(.hidden)").wait_for()
    assert v.page.evaluate("location.hash") == f"#planif/evenement/fiche/{occ['occ_date']}"
    v.page.go_back()
    v.page.locator("#screen-landing:not(.hidden) .pm").wait_for()
    assert v.page.locator("#modal-overlay:not(.hidden)").count() == 0
