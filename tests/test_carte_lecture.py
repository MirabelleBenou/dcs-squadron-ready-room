"""Lot « La carte d'opérations : les rafales de canon, et une lecture qui glisse » -- l'écran de la carte dans un vrai
navigateur, à 1280 px.

Hors ligne : le navigateur reçoit les fichiers de `app/static` tels quels et des lectures factices ; la réponse de la
carte est celle de `carte.construire_carte`. Le module de MapLibre est servi derrière un relais qui garde la carte sous
la main du test : les tests lisent les données de ses sources. Sauté sans Playwright ou sans Chromium ;
`PLAYWRIGHT_BROWSERS_PATH/chromium` sert de repli."""
from __future__ import annotations

import json
import mimetypes
import os
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import unquote, urlsplit

import pytest

from app.debrief import carte
from app.main import _INDEX_HTML
from test_carte_rafales import _rafale
from test_debrief_carte import ENTETE, XY, _e, _vol

playwright = pytest.importorskip("playwright.sync_api")

STATIQUE = Path(__file__).resolve().parent.parent / "app" / "static"
ORIGINE = "http://rr.test"
HORS_LIGNE = ["--no-proxy-server", "--host-resolver-rules=MAP * ~NOTFOUND"]
NOM = "<b>Joueur</b>"
# Le module de MapLibre, derrière un relais : la carte que l'écran construit reste lisible par le test.
RELAIS = ('export * from "./maplibre-gl.mjs?reel";\nimport * as reel from "./maplibre-gl.mjs?reel";\n'
          'export class Map extends reel.Map { constructor(o){ super(o); window.__carte = this; } }\n')


def _xy(nord: float, est: float) -> tuple[float, float]:
    x, y = XY["a"]
    return x + nord, y + est


def _lonlat(point, decimales=6):
    lon, lat = carte.dcs_vers_lonlat("germanycw", *point)
    return [round(lon, decimales), round(lat, decimales)]


def _morceau(temps, points):
    lonlat = [_lonlat(p, 5) for p in points]
    return {"t": temps, "lon": [p[0] for p in lonlat], "lat": [p[1] for p in lonlat], "alt": [100] * len(temps)}


# Le vol : deux morceaux, un trou de 100 s entre eux. La pièce (IA) entre les deux, à l'écart des traces.
M1 = _morceau([40, 60, 80, 100], [_xy(500, 0), _xy(500, 800), _xy(500, 1600), _xy(500, 2400)])
M2 = _morceau([200, 220], [_xy(3000, 2400), _xy(3000, 3600)])
PIECE, CIBLE, PASSE = _xy(1800, 600), _xy(500, 2400), _xy(3000, 3000)


def _poser(evenements, ici, la=None):
    for e in evenements:
        e.initiator_x, e.initiator_y = ici
        if e.type != "end shooting":
            e.target_x, e.target_y = la if la else (None, None)
    return evenements


def _reponses():
    cible = {"toid": "100", "ttype": "Mi-24P"}
    premiere = _poser(_rafale(100.0, 101.0, "900", **cible), PIECE, CIBLE)
    seconde = _poser(_rafale(200.0, 201.0, "900", **cible), PIECE, CIBLE)
    coup = _poser([_e(201.0, "hit", "900", toid="100", ttype="Mi-24P")], PIECE, CIBLE)[0]
    coup.linked_event_id_by_upload = {}
    pilote = _poser(_rafale(215.0, 216.0, "100", itype="Mi-24P", icoal="2"), PASSE)
    depart = _e(1.0, "takeoff", "1", itype="Mi-24P", place="Frankfurt")
    vols = [_vol(1, "100", nom=NOM)]
    reponse = carte.construire_carte({**ENTETE, "duration_s": 300}, vols, [depart, *premiere, *seconde, coup, *pilote], [], {})
    pistes = {"id": "S1", "theatre": "germanycw", "objets": [
        {"id": "100", "categorie": "helico", "type": "Mi-24P", "coalition": "2", "vol": "F1", "morceaux": [M1, M2]}]}
    return reponse, pistes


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
def page(navigateur):
    reponse, pistes = _reponses()
    moi = {"id": "111", "name": "Kestrel", "avatar_hash": None, "lang": "fr", "squadron": None,
           "capabilities": ["debrief.access"], "is_admin": False, "name_prefixes": [], "command_rank": None, "invite": None,
           "wing": {"designation": "Ready Room", "full_name": None, "period": None, "sigle": None, "tag": "Ready Room",
                    "emblem_sha": None},
           "fuseau": "Europe/Paris", "tuiles_partagees": "", "escadrilles_amies": []}
    semaine = {"start": "2026-10-05", "end": "2026-10-11", "occurrences": []}
    fixes = {"/api/me": moi, "/api/version": {"version": "essai"}, "/api/seen": {"previous": None},
             "/api/referentiels/libelles": {"types": {}, "armes": {}}, "/api/events": [],
             "/api/hebdo": {"current_week": semaine, "next_week": semaine, "members": []},
             "/api/debrief/sessions/S1/carte": reponse, "/api/debrief/sessions/S1/pistes": pistes}

    def repondre(route):
        url = urlsplit(route.request.url)
        chemin = url.path
        if chemin == "/":
            return route.fulfill(status=200, content_type="text/html; charset=utf-8", body=_INDEX_HTML)
        if chemin.endswith("/maplibre-gl.mjs") and url.query != "reel":
            return route.fulfill(status=200, content_type="text/javascript", body=RELAIS)
        if chemin.startswith("/static/"):
            fichier = STATIQUE / unquote(chemin[len("/static/"):])
            if not fichier.is_file():
                return route.fulfill(status=404, body="")
            genre = "text/javascript" if fichier.suffix in (".js", ".mjs") else mimetypes.guess_type(fichier.name)[0]
            return route.fulfill(status=200, body=fichier.read_bytes(), content_type=genre or "application/octet-stream")
        if chemin in fixes:
            return route.fulfill(status=200, content_type="application/json", body=json.dumps(fixes[chemin]))
        return route.fulfill(status=404, content_type="application/json", body='{"detail": "Introuvable."}')

    contexte = navigateur.new_context(viewport={"width": 1280, "height": 900}, locale="fr-FR")
    ouverte = contexte.new_page()
    ouverte.set_default_timeout(15000)
    erreurs = []
    ouverte.on("pageerror", lambda e: erreurs.append(str(e)))
    ouverte.route("**/*", repondre)
    ouverte.goto(ORIGINE + "/#debrief/carte/S1")
    ouverte.wait_for_function("() => window.__carte && window.__carte.getLayer('ops-rafales') && window.__carte.loaded()")
    yield ouverte
    contexte.close()
    assert erreurs == []


def _source(page, nom):
    return page.evaluate("async nom => (await window.__carte.getSource(nom).getData()).features", nom)


def _curseur(page, t):
    """Le curseur pris à la main, puis l'image suivante (le redessin y est regroupé)."""
    page.evaluate("""t => new Promise(fin => {
        const c = document.querySelector('#carte-t');
        c.step = 1; c.value = t; c.dispatchEvent(new Event('input', {bubbles: true}));
        requestAnimationFrame(() => requestAnimationFrame(fin));
    })""", t)


def _marques(page):
    return [f for f in _source(page, "marques") if f["properties"]["q"] == "rafale"]


def _cliquer(page, marque):
    """Un clic sur la marque dessinée : celle d'une IA est décalée en haut à gauche de sa pièce."""
    p = page.evaluate("""c => { const q = window.__carte.project(c), r = window.__carte.getContainer().getBoundingClientRect();
        return {x: r.left + q.x, y: r.top + q.y}; }""", marque["geometry"]["coordinates"])
    decalage = 18.4 if marque["properties"]["ia"] else 0
    page.wait_for_function("() => window.__carte.areTilesLoaded()")
    page.mouse.click(p["x"] - decalage, p["y"] - decalage)
    fiche = page.locator(".maplibregl-popup-content")
    fiche.wait_for()
    return SimpleNamespace(boite=fiche, texte=fiche.inner_text(), html=fiche.inner_html())


def _milieu(morceau, i):
    return [(morceau[c][i] + morceau[c][i + 1]) / 2 for c in ("lon", "lat")]


def test_la_tete_entre_deux_points(page) -> None:
    _curseur(page, 50)
    tete = _source(page, "tetes")[0]["geometry"]["coordinates"]
    assert tete == pytest.approx(_milieu(M1, 0), abs=1e-7)
    trace = _source(page, "pistes")[0]["geometry"]["coordinates"]
    assert len(trace) == 2 and trace[-1] == pytest.approx(tete, abs=1e-9)


def test_rien_d_un_morceau_a_l_autre(page) -> None:
    _curseur(page, 150)                                               # dans le trou : la tête reste au dernier point
    assert [len(f["geometry"]["coordinates"]) for f in _source(page, "pistes")] == [4]
    assert _source(page, "tetes")[0]["geometry"]["coordinates"] == pytest.approx([M1["lon"][-1], M1["lat"][-1]], abs=1e-7)
    _curseur(page, 210)                                               # dans le second morceau, entre ses deux points
    traces = [f["geometry"]["coordinates"] for f in _source(page, "pistes")]
    assert [len(c) for c in traces] == [4, 2]
    assert traces[1][0] == pytest.approx([M2["lon"][0], M2["lat"][0]], abs=1e-7)
    assert traces[1][1] == pytest.approx(_milieu(M2, 0), abs=1e-7)


def test_le_trait_a_0_10_et_21_secondes(page) -> None:
    _curseur(page, 100)
    traits = _source(page, "rafales")
    assert [(f["properties"]["op"], f["properties"]["but"]) for f in traits] == [(1, 0)]
    assert traits[0]["geometry"]["coordinates"] == [_lonlat(PIECE), _lonlat(CIBLE)]
    _curseur(page, 110)
    assert [f["properties"]["op"] for f in _source(page, "rafales")] == [0.625]
    _curseur(page, 121)
    assert _source(page, "rafales") == []
    assert len(_marques(page)) == 1                                   # la marque reste


def test_le_clic_montre_tous_les_traits_puis_les_retire(page) -> None:
    assert _source(page, "rafales") == []                             # en fin de séance, les traits sont éteints
    piece = next(m for m in _marques(page) if m["properties"]["ia"])
    assert piece["properties"]["lib"] == "×2"
    fiche = _cliquer(page, piece)
    assert fiche.texte.split("\n")[0].startswith("Rafales de canon ×2, dont 1 au but")
    assert "ZSU-23-4" in fiche.texte and "Sur " in fiche.texte and "×2" in fiche.texte
    traits = _source(page, "rafales")
    assert [(f["properties"]["op"], f["properties"]["but"]) for f in traits] == [(0.9, 0), (0.9, 1)]
    page.locator(".maplibregl-popup-close-button").click()
    fiche.boite.wait_for(state="detached")
    page.wait_for_function("async () => (await window.__carte.getSource('rafales').getData()).features.length === 0")
    # Quitter l'écran, une fiche ouverte et la lecture en cours : aucune erreur.
    _cliquer(page, piece)
    page.locator("[data-carte-jouer]").click()
    page.locator('[data-module-nav="debrief"] button[data-nav="missions"]').click()
    page.wait_for_timeout(300)


def test_la_ligne_de_la_legende_masque_marques_et_traits(page) -> None:
    _curseur(page, 105)
    assert len(_marques(page)) == 1 and len(_source(page, "rafales")) == 1
    ligne = page.locator('#carte-mount input[data-k="evt:rafales"]')
    assert page.locator('.carte-leg:has(input[data-k="evt:rafales"])').inner_text().split() == ["Rafales", "de", "canon", "3"]
    ligne.uncheck()
    assert _marques(page) == [] and _source(page, "rafales") == []
    ligne.check()
    assert len(_marques(page)) == 1 and len(_source(page, "rafales")) == 1


def test_un_nom_de_pilote_s_echappe(page) -> None:
    marques = {m["properties"]["ia"]: m for m in _marques(page)}
    assert set(marques) == {0, 1}
    pilote = _cliquer(page, marques[0])
    assert pilote.texte.split("\n")[0].startswith("Rafale de canon")
    assert NOM in pilote.texte and "<b>Joueur" not in pilote.html
    page.locator(".maplibregl-popup-close-button").click()
    pilote.boite.wait_for(state="detached")
    piece = _cliquer(page, marques[1])
    assert "Sur " + NOM in piece.texte and "<b>Joueur" not in piece.html


def _xn(page):
    return page.locator(".carte-aero-lab", has_text="×").all_text_contents()


def test_le_xn_suit_la_lecture(page) -> None:
    page.wait_for_function("() => [...document.querySelectorAll('.carte-aero-lab')].some(e => e.textContent === '×2')")
    _curseur(page, 195)                                               # avant la seconde rafale de la pièce : pas de « ×N »
    page.wait_for_function("() => ![...document.querySelectorAll('.carte-aero-lab')].some(e => e.textContent[0] === '×')")
    page.locator('#carte-mount [data-carte-vitesse="10"]').click()
    page.locator("[data-carte-jouer]").click()
    page.wait_for_function("() => +document.querySelector('#carte-t').value >= 205")
    assert [m["properties"]["lib"] for m in _marques(page) if m["properties"]["ia"]] == ["×2"]
    assert _xn(page) == ["×2"]
    page.locator("[data-carte-jouer]").click()
    _curseur(page, 300)
    page.wait_for_function("() => [...document.querySelectorAll('.carte-aero-lab')].some(e => e.textContent === '×2')")
    # Reprise depuis le début : le « ×N » de la fin part dans la tâche du clic, avec sa marque.
    restes = page.evaluate("""() => { document.querySelector('[data-carte-jouer]').click();
        return [...document.querySelectorAll('.carte-aero-lab')].map(e => e.textContent).filter(x => x[0] === '×'); }""")
    assert restes == []
    assert float(page.locator("#carte-t").input_value()) < 100
