"""Lot « rr-carte-relief » et « rr-carte-intensite-fond » -- le relief de DCS et l'intensité du fond de la carte d'opérations, dans un
vrai navigateur, à 1280 px.

Les doubles de `test_carte_lecture.py`, plus un fond factice, un `tuiles.json`, un `relief.json` et des tuiles d'un pixel. Le relief n'est
servi que sous l'identifiant du jeu (`relief/GermanyCW/`), comme au service : la même adresse en minuscules rend 404."""
from __future__ import annotations

import json
import mimetypes
import re
import struct
import zlib
from urllib.parse import unquote, urlsplit

import pytest

from app.debrief import carte
from app.main import _INDEX_HTML
from test_carte_lecture import ORIGINE, RELAIS, STATIQUE, _reponses, navigateur  # noqa: F401 -- `navigateur` : la fixture

RELIEF = {"format": "dcs-relief-tiles-v1", "theatre": "GermanyCW", "edition": "essai-1", "minZoom": 6, "maxNativeZoom": 11,
          "tileSize": 256, "bounds": [[43.7, 1.1], [57.3, 18.0]], "layers": {"hillshade": {"path": "hillshade/{z}/{x}/{y}.webp"}}}
SAT = {"theatre": "germanycw", "ext": "webp", "passages": [
    {"nom": "large", "minNativeZoom": 8, "maxNativeZoom": 13, "bounds": [[43.7, 1.1], [57.3, 18.0]]}]}
_VIDE = {"type": "FeatureCollection", "features": []}
# Un fond réduit, dans l'ordre du style servi : papier, son estompage `relief`, les routes, la grille.
FOND = {"version": 8, "sources": {"f": {"type": "geojson", "data": _VIDE}}, "layers": [
    {"id": "papier", "type": "background", "paint": {"background-color": "#eee"}},
    {"id": "relief", "type": "fill", "source": "f"},
    {"id": "routes", "type": "line", "source": "f"},
    {"id": "frontieres", "type": "line", "source": "f"},
    {"id": "grille", "type": "line", "source": "f"},
    {"id": "grille-bis", "type": "line", "source": "f"}]}


def _png() -> bytes:
    bloc = lambda nom, corps: struct.pack(">I", len(corps)) + nom + corps + struct.pack(">I", zlib.crc32(nom + corps))
    return (b"\x89PNG\r\n\x1a\n" + bloc(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 6, 0, 0, 0))
            + bloc(b"IDAT", zlib.compress(b"\x00\x80\x80\x80\x40")) + bloc(b"IEND", b""))


# Le relais, qui note en plus la visibilité de chaque couche du style à la création de la carte, avant son `load`.
RELAIS_NAISSANCE = RELAIS.replace("super(o);", "super(o); window.__naissance = Object.fromEntries("
                                  "o.style.layers.map(l => [l.id, (l.layout || {}).visibility || 'visible']));")


@pytest.fixture
def ouvrir(navigateur):  # noqa: F811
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
    contextes, erreurs, image = [], [], _png()

    def _ouvrir(relief=RELIEF, theme="light"):
        demandes = []

        def repondre(route):
            url = urlsplit(route.request.url)
            chemin = url.path
            json_ = lambda corps: route.fulfill(status=200, content_type="application/json", body=json.dumps(corps))
            if chemin.startswith("/tuiles/"):
                demandes.append(chemin + ("?" + url.query if url.query else ""))
                if chemin in ("/tuiles/fonds/germanycw/style-clair.json", "/tuiles/fonds/germanycw/style-sombre.json"):
                    return json_(FOND)
                if chemin == "/tuiles/sat-germanycw/tuiles.json":
                    return json_(SAT)
                if chemin == "/tuiles/relief/GermanyCW/relief.json" and relief is not None:
                    return json_(relief)
                if chemin.endswith(".webp"):
                    return route.fulfill(status=200, content_type="image/png", body=image)
                return route.fulfill(status=404, body="")
            if chemin == "/":
                return route.fulfill(status=200, content_type="text/html; charset=utf-8", body=_INDEX_HTML)
            if chemin.endswith("/maplibre-gl.mjs") and url.query != "reel":
                return route.fulfill(status=200, content_type="text/javascript", body=RELAIS_NAISSANCE)
            if chemin.startswith("/static/"):
                fichier = STATIQUE / unquote(chemin[len("/static/"):])
                if not fichier.is_file():
                    return route.fulfill(status=404, body="")
                genre = "text/javascript" if fichier.suffix in (".js", ".mjs") else mimetypes.guess_type(fichier.name)[0]
                return route.fulfill(status=200, body=fichier.read_bytes(), content_type=genre or "application/octet-stream")
            if chemin in fixes:
                return json_(fixes[chemin])
            return route.fulfill(status=404, content_type="application/json", body='{"detail": "Introuvable."}')

        contexte = navigateur.new_context(viewport={"width": 1280, "height": 900}, locale="fr-FR", color_scheme=theme)
        contextes.append(contexte)
        page = contexte.new_page()
        page.set_default_timeout(15000)
        page.on("pageerror", lambda e: erreurs.append(str(e)))
        # Le navigateur note lui-même chaque 404 : seules les erreurs de l'App comptent.
        page.on("console", lambda m: erreurs.append(m.text) if m.type == "error" and not m.text.startswith("Failed to load resource") else None)
        page.route("**/*", repondre)
        page.goto(ORIGINE + "/#debrief/carte/S1")
        _prete(page)
        page.demandes = demandes
        return page

    yield _ouvrir
    for contexte in contextes:
        contexte.close()
    assert erreurs == []


def _prete(page):
    page.wait_for_function("() => window.__carte && window.__carte.getLayer('ops-rafales') && window.__carte.loaded()")


def _ordre(page):
    return page.evaluate("() => window.__carte.getStyle().layers.map(l => l.id)")


def _visibles(page, *ids):
    return page.evaluate("""ids => ids.map(i => !!window.__carte.getLayer(i)
        && window.__carte.getLayoutProperty(i, 'visibility') !== 'none')""", list(ids))


def _opacite(page, vue):
    return page.evaluate("v => window.__carte.getPaintProperty('ops-voile-' + v, 'background-opacity')", vue)


def _intensite(page):
    return page.locator("#carte-intensite").input_value(), page.locator("#carte-intensite-v").inner_text()


def _case(page, cle):
    return page.locator(f'#carte-mount input[data-k="couche:{cle}"]')


NOS_COUCHES = ("ops-relief-carte", "ops-voile-carte", "ops-relief-sat", "ops-voile-sat")


def test_la_table_des_theatres_a_les_cles_de_la_projection() -> None:
    table = re.search(r"const CARTE_THEATRE_JEU = \{(.*?)\};", (STATIQUE / "app.js").read_text(encoding="utf-8"), re.S).group(1)
    assert sorted(re.findall(r'(\w+):"', table)) == sorted(carte._PROJECTION)


def test_l_ordre_des_couches_en_carte_et_en_sat(ouvrir) -> None:
    page = ouvrir()
    ordre = _ordre(page)
    rang = ordre.index
    assert ordre[rang("ops-relief-carte") - 1:rang("ops-relief-carte") + 3] == ["frontieres", "ops-relief-carte", "ops-voile-carte", "grille"]
    assert ordre[rang("ops-sat-large"):rang("ops-sat-large") + 3] == ["ops-sat-large", "ops-relief-sat", "ops-voile-sat"]
    assert rang("grille-bis") < rang("ops-sat-large") and rang("ops-voile-sat") < rang("ops-armes") < rang("ops-humains")
    assert _visibles(page, *NOS_COUCHES) == [True, False, False, False]                  # à 100 %, le voile est masqué
    source = page.evaluate("() => window.__carte.getStyle().sources.ops_relief")
    assert source["tiles"] == ["/tuiles/relief/GermanyCW/hillshade/{z}/{x}/{y}.webp?e=essai-1"]
    assert (source["tileSize"], source["minzoom"], source["maxzoom"], source["bounds"]) == (256, 6, 11, [1.1, 43.7, 18.0, 57.3])
    assert source["attribution"] == "Relief : DCS World, Eagle Dynamics SA (usage non commercial)"
    assert "/tuiles/relief/germanycw/relief.json" not in page.demandes
    page.locator('[data-carte-vue="sat"]').click()
    assert _visibles(page, *NOS_COUCHES) == [False, False, True, False]
    assert _visibles(page, "relief") == [False]                                          # sur la photo, pas d'ombrage du style


@pytest.mark.parametrize("theme", ["light", "dark"], ids=["clair", "sombre"])
def test_le_relief_du_style_se_cache_sous_le_notre(ouvrir, theme) -> None:
    page = ouvrir(theme=theme)
    sombre = theme == "dark"
    assert _case(page, "relief").is_checked() and page.locator('.carte-leg:has(input[data-k="couche:relief"])').is_visible()
    assert page.evaluate("() => window.__naissance.relief") == ("visible" if sombre else "none")
    assert _visibles(page, "ops-relief-carte", "relief") == [True, sombre]
    peinture = page.evaluate("""() => ['raster-brightness-min', 'raster-brightness-max', 'raster-hue-rotate', 'raster-opacity']
        .map(p => window.__carte.getPaintProperty('ops-relief-carte', p) ?? null)""")
    assert peinture == ([1, 0, 180, 0.4] if sombre else [None, None, None, 1])
    _case(page, "relief").uncheck()
    assert _visibles(page, "ops-relief-carte", "relief") == [False, True]
    _case(page, "relief").check()
    assert _visibles(page, "ops-relief-carte", "relief") == [True, sombre]


@pytest.mark.parametrize("relief", [None, {**RELIEF, "layers": {"hillshade": {"path": "../{z}/{x}/{y}.webp"}}}], ids=["absent", "invalide"])
def test_sans_relief_ni_ligne_ni_erreur(ouvrir, relief) -> None:
    page = ouvrir(relief)
    assert page.locator('.carte-leg:has(input[data-k="couche:relief"])').is_hidden()
    assert page.locator(".carte-intensite").is_visible()                                 # il reste un fond à adoucir
    assert "ops-relief-carte" not in _ordre(page) and "ops-relief-sat" not in _ordre(page)
    assert _visibles(page, "relief") == [True]


def test_le_voile_suit_le_curseur_et_chaque_vue_garde_sa_valeur(ouvrir) -> None:
    page = ouvrir()
    page.evaluate("() => { window.__avant = window.__carte; }")
    page.locator("[data-carte-jouer]").click()
    page.locator("#carte-intensite").fill("60")
    assert _opacite(page, "carte") == pytest.approx(0.4) and _visibles(page, "ops-voile-carte") == [True]
    assert _intensite(page) == ("60", "60\u00a0%")
    assert page.locator("#carte-intensite").get_attribute("aria-valuetext") == "60\u00a0%"
    assert page.locator("[data-carte-jouer]").get_attribute("aria-pressed") == "true"    # la lecture continue
    assert page.evaluate("() => window.__avant === window.__carte")                      # la carte n'est pas refaite
    page.locator('[data-carte-vue="sat"]').click()
    assert _intensite(page) == ("100", "100\u00a0%")
    assert _visibles(page, "ops-voile-carte", "ops-voile-sat") == [False, False]
    page.locator('[data-carte-vue="carte"]').click()
    assert _intensite(page) == ("60", "60\u00a0%") and _visibles(page, "ops-voile-carte") == [True]


def test_les_reglages_reviennent_et_une_valeur_abimee_reprend_l_office(ouvrir) -> None:
    page = ouvrir()
    page.locator("#carte-intensite").fill("35")
    _case(page, "relief").uncheck()
    page.reload()
    _prete(page)
    assert not _case(page, "relief").is_checked() and _intensite(page)[0] == "35"
    assert _visibles(page, "ops-relief-carte", "ops-voile-carte", "relief") == [False, True, True]
    assert _opacite(page, "carte") == pytest.approx(0.65)
    page.evaluate("""() => localStorage.setItem('rr_carte_fond_v1', '{"relief": "non", "carte": 37, "sat": 45}')""")
    page.reload()
    _prete(page)
    assert _case(page, "relief").is_checked() and _intensite(page)[0] == "100"
    page.locator('[data-carte-vue="sat"]').click()
    assert _intensite(page)[0] == "45"


def test_sans_fond_de_carte_relief_et_voile_masques_et_reglages_desactives(ouvrir) -> None:
    page = ouvrir()
    page.locator("#carte-intensite").fill("50")
    _case(page, "fond").uncheck()
    assert _visibles(page, *NOS_COUCHES, "relief") == [False] * 5
    assert _case(page, "relief").is_disabled() and page.locator("#carte-intensite").is_disabled()
    assert _case(page, "relief").is_visible() and page.locator(".carte-intensite").is_visible()
    _case(page, "fond").check()
    assert _visibles(page, "ops-relief-carte", "ops-voile-carte") == [True, True]
    assert _case(page, "relief").is_enabled() and page.locator("#carte-intensite").is_enabled()
