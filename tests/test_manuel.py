"""Lot « Le Manuel Pilote, le socle » (`v1.0053`) -- le Manuel Pilote, un document
buildé (`manuel/build_manuel.py`) servi par l'application à `/manuel/`, derrière
la règle d'accès de `/`.

Neuf tests : cinq du socle, sur le patron de `test_suites_servies.py` : le client est le
`TestClient` de FastAPI sur `app.main.app`, la garde se remplace par
`dependency_overrides[get_current_user_optional]` (vidé après chaque test). Ni
base, ni réseau : le lifespan ne tourne pas. Le quatrième fait échouer `pytest`
dès que le manuel commité n'est plus à jour (un libellé renommé, un écran
ajouté) : le manuel ne peut plus vieillir sans bruit. Les quatre derniers (`v1.0123`, `test_version_rr_v` et
`test_credit_couverture` ; puis `test_annexe_b`, lot « annexe B · Aide », et `test_annexe_c`,
lot « annexe C · Partager entre les outils ») construisent sur une copie.
"""
from __future__ import annotations

import importlib.util
import re
import shutil
import subprocess
import sys
import warnings
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

# À son import, `starlette.testclient` émet un DeprecationWarning d'anyio : il
# fausserait la ligne de `pytest` (« 1 warning »). On n'ignore que celui-là.
with warnings.catch_warnings():
    warnings.simplefilter("ignore", DeprecationWarning)
    from starlette.testclient import TestClient

from app.auth import get_current_user_optional
from app.main import app

RACINE = Path(__file__).resolve().parent.parent

# La garde remplacée : un membre connecté, ou personne.
_MEMBRE = lambda: {"id": "1", "name": "Test", "roles": [], "lang": "fr"}  # noqa: E731
_PERSONNE = lambda: None  # noqa: E731


def test_sans_session_retour_accueil():
    app.dependency_overrides[get_current_user_optional] = _PERSONNE
    try:
        client = TestClient(app, follow_redirects=False)
        r = client.get("/manuel/")
        assert r.status_code == 307
        assert r.headers["location"] == "/"
    finally:
        app.dependency_overrides.clear()


def test_manuel_servi():
    app.dependency_overrides[get_current_user_optional] = _MEMBRE
    try:
        client = TestClient(app, follow_redirects=False)
        r = client.get("/manuel/")
        assert r.status_code == 200
        assert r.headers["content-type"] == "text/html; charset=utf-8"
        assert r.content == (RACINE / "app" / "manuel" / "manuel.html").read_bytes()
        etag = r.headers["etag"]
        assert etag.startswith('"') and etag.endswith('"') and len(etag) > 2
    finally:
        app.dependency_overrides.clear()


def test_sans_barre_finale():
    # Sans session : la redirection ne lit pas la session.
    app.dependency_overrides[get_current_user_optional] = _PERSONNE
    try:
        client = TestClient(app, follow_redirects=False)
        r = client.get("/manuel")
        assert r.status_code == 307
        assert r.headers["location"] == "/manuel/"
    finally:
        app.dependency_overrides.clear()


def test_manuel_a_jour():
    r = subprocess.run(
        [sys.executable, "-B", "manuel/build_manuel.py", "--verifier"],
        cwd=RACINE,
        capture_output=True,
        text=True,
    )
    assert r.returncode == 0, r.stdout + r.stderr


def test_tuile_manuel():
    html = (RACINE / "app" / "static" / "index.html").read_text(encoding="utf-8")
    assert (
        '<a class="external-tile" href="/manuel/" target="_blank" rel="noopener noreferrer">'
        in html
    )
    # `I18N` se lit comme le fait le build : sous `node`, à l'évaluation.
    spec = importlib.util.spec_from_file_location("build_manuel", RACINE / "manuel" / "build_manuel.py")
    build = importlib.util.module_from_spec(spec)
    sys.modules["build_manuel"] = build
    avant = sys.dont_write_bytecode
    sys.dont_write_bytecode = True  # aucun .pyc dans manuel/
    try:
        spec.loader.exec_module(build)
    finally:
        sys.dont_write_bytecode = avant
    i18n = build.lire_i18n()
    assert i18n["fr"]["manual_tile"] == "Manuel Pilote"
    assert i18n["en"]["manual_tile"] == "Pilot’s Manual"


# Lot « Manuel avant le gel » (`v1.0123`) : deux tests, hors ligne, sur une copie (jamais le `VERSION` ni le
# `revisions.json` du dépôt).
def _construire_sur_copie(tmp_path, version, avant=None):
    """Copie le strict nécessaire au build, retire `revisions.json`, pose `version` dans `VERSION`, applique `avant(copie)` s'il est donné, lance le build ; rend (code, sortie, erreur, html)."""
    copie = tmp_path / "copie"
    shutil.copytree(RACINE / "manuel", copie / "manuel", ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    (copie / "app" / "static").mkdir(parents=True)
    for nom in ("app.js", "index.html"):
        shutil.copy2(RACINE / "app" / "static" / nom, copie / "app" / "static" / nom)
    # Sans `revisions.json` : un premier build, où la révision est la version (le fichier du dépôt, à jour, la garderait).
    (copie / "manuel" / "revisions.json").unlink(missing_ok=True)
    (copie / "VERSION").write_text(version + "\n", encoding="utf-8")
    if avant is not None:
        avant(copie)
    r = subprocess.run([sys.executable, "-B", "manuel/build_manuel.py"], cwd=copie, capture_output=True, text=True)
    sortie = copie / "app" / "manuel" / "manuel.html"
    html = sortie.read_text(encoding="utf-8") if sortie.is_file() else ""
    return r.returncode, r.stdout, r.stderr, html


def test_version_rr_v(tmp_path):
    for version in ("RR-V1.0.0", "RR-V1.0.0+3"):
        code, out, err, html = _construire_sur_copie(tmp_path / version.replace("+", "p"), version)
        assert code == 0, out + err
        assert f"Révision {version}" in html and f"Revision {version}" in html
    for version in ("RR-V1.0", "v1.0121", "1.012"):
        code, out, err, html = _construire_sur_copie(tmp_path / ("x" + version.replace(".", "_")), version)
        assert code == 1 and f"VERSION : « {version} » illisible" in err, out + err
        assert html == ""


def test_credit_couverture(tmp_path):
    phrase = "Based on Squadron Ready Room by MirabelleBenou and the 4th VEAW virtual wing"
    code, out, err, html = _construire_sur_copie(tmp_path / "ok", "1.0123")
    assert code == 0, out + err
    assert html.count(phrase) == 1
    couverture = html[html.index('id="couverture"'):html.index("</section>", html.index('id="couverture"'))]
    assert re.search(r'<div class="cv-credit">[^\n]*' + re.escape(phrase) + r"[^\n]*</div>", couverture)
    lignes = couverture.split("\n")
    i = next(n for n, l in enumerate(lignes) if l.startswith('<div class="cv-notice">'))
    assert lignes[i + 1].startswith('<div class="cv-credit">') and lignes[i + 1].endswith("</div>")
    assert lignes[i + 2].startswith('<div class="mark bot">')

    # Le bloc est obligatoire : sans sa ligne dans la pièce, le build refuse.
    def sans_credit(copie):
        piece = copie / "manuel" / "contenu" / "00_couverture.html"
        texte = piece.read_text(encoding="utf-8")
        piece.write_text(re.sub(r'[^\n]*<div class="cv-credit">.*?</div>[^\n]*\n?', "", texte, flags=re.S), encoding="utf-8")

    code, out, err, html = _construire_sur_copie(tmp_path / "sans", "1.0123", sans_credit)
    assert code == 1 and ".cv-credit absent" in err, out + err


# Lot « annexe B · Aide » : la sixième section du Manuel, ses 29 termes de glossaire et ses 11 cas de dépannage.
def test_annexe_b(tmp_path):
    code, out, err, html = _construire_sur_copie(tmp_path / "ok", "1.0123")
    assert code == 0, out + err
    ids = re.findall(r'<section class="m-section[^"]*" id="(s-[^"]+)"', html)
    assert ids[-3:] == ["s-A", "s-B", "s-C"], ids
    debut = html.index('id="s-B"')
    section_b = html[debut:html.index("</section>", debut)]
    assert [f"p-B-1-{n:02d}" for n in range(1, 30)] == re.findall(r'id="(p-B-1-\d\d)"', section_b)
    assert [f"p-B-2-{c}" for c in "abcdefghijk"] == re.findall(r'id="(p-B-2-[a-z])"', section_b)

    # L'ordre des sections est contrôlé : une pièce B qui porte `s-C` fait refuser le build.
    def piece_c(copie):
        piece = copie / "manuel" / "contenu" / "60_annexe_B.html"
        texte = piece.read_text(encoding="utf-8")
        assert texte.count('id="s-B"') == 1
        piece.write_text(texte.replace('id="s-B"', 'id="s-C"'), encoding="utf-8")

    code, out, err, html = _construire_sur_copie(tmp_path / "c", "1.0123", piece_c)
    assert code == 1 and "s-A, s-B, s-C, dans cet ordre" in err, out + err


# Lot « annexe C · Partager entre les outils » : la septième section du Manuel, ses sept pages et sa planche.
def test_annexe_c(tmp_path):
    code, out, err, html = _construire_sur_copie(tmp_path / "ok", "1.0123")
    assert code == 0, out + err
    ids = re.findall(r'<section class="m-section[^"]*" id="(s-[^"]+)"', html)
    assert ids[-1] == "s-C", ids
    debut = html.index('id="s-C"')
    section_c = html[debut:html.index("</section>", debut)]
    assert [f"C-{n}" for n in range(1, 8)] == re.findall(r'<h3 id="(C-\d)"', section_c)
    assert section_c.count('id="fig-C-1"') == 1 and "<svg" in section_c
    assert 'href="#s-C"' in html[html.index('id="couverture"'):debut]

    # L'ordre des sections est contrôlé : une pièce C qui porte `s-D` fait refuser le build.
    def piece_d(copie):
        piece = copie / "manuel" / "contenu" / "70_annexe_C.html"
        texte = piece.read_text(encoding="utf-8")
        assert texte.count('id="s-C"') == 1
        piece.write_text(texte.replace('id="s-C"', 'id="s-D"'), encoding="utf-8")

    code, out, err, html = _construire_sur_copie(tmp_path / "d", "1.0123", piece_d)
    assert code == 1 and "s-B, s-C, dans cet ordre" in err, out + err


# Lot « Le Manuel Pilote aligné sur l'app » : le Manuel reprend les paliers, l'échelle de texte et les couleurs de l'app.
# Le test lit les fichiers sources (aucun navigateur) ; il garde la parité si l'un des deux côtés bouge.
def _regles(css: str) -> list[tuple[str, str]]:
    """Les règles d'une feuille (commentaires ôtés), sélecteur normalisé aux espaces, dans l'ordre du fichier."""
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    return [(" ".join(s.split()), c) for s, c in re.findall(r"([^{}]+)\{([^{}]*)\}", css)]


def _valeur(css: str, selecteur: str, jeton: str) -> str:
    """La valeur du jeton dans la première règle de ce sélecteur qui le déclare."""
    for sel, corps in _regles(css):
        if sel == selecteur:
            m = re.search(r"(?<![-\w])" + re.escape(jeton) + r"\s*:\s*([^;}]+)", corps)
            if m:
                return m.group(1).strip().upper()
    raise AssertionError(f"{jeton} introuvable dans « {selecteur} »")


def _seuils(js: str) -> list[tuple[str, str]]:
    """Les seuils numériques de resolveLayout(), dans l'ordre : (opérateur, largeur)."""
    debut = js.index("function resolveLayout()")
    corps = js[debut:js.index("function applyLayout()", debut)]
    return re.findall(r"\bw\s*(<=|>=|<|>)\s*(\d+)", corps)


def test_manuel_aligne_sur_app():
    app_css = (RACINE / "app" / "static" / "styles.css").read_text(encoding="utf-8")
    man_css = (RACINE / "manuel" / "manuel.css").read_text(encoding="utf-8")

    # 1. l'échelle de texte : les sept jetons --fs-* du Manuel sont ceux de l'app
    fs = lambda css: dict(re.findall(r"(--fs-[a-z]+)\s*:\s*([^;}]+)", css))  # noqa: E731
    attendu = fs(app_css.split("\n", 1)[0])
    assert len(attendu) == 7, attendu
    assert fs(man_css) == attendu

    # 2. les couleurs : (feuille du Manuel : sélecteur, jeton) = (feuille de l'app : sélecteur, jeton)
    clair = 'html[data-theme="light"]'
    escadre = '#screen-app:is([data-module="debrief"],[data-module="command"],[data-module="planif"]), #modal-deposer, #modal-report, #modal-atterrissage'
    lignes = [
        ((clair, "--t-mis"), (clair, "--type-mission")),
        ((clair, "--accent"), (clair, "--accent")),
        ((clair, "--mb-accent"), (clair, "--accent")),
        ((":root", "--mb-mute"), (":root", "--text-mute")),
        ((clair, "--mb-mute"), (clair, "--text-mute")),
        (('html[data-theme="dark"]', "--stamp"), (escadre, "--ink-stamp")),
        ((clair, "--chrome"), (clair, "--surface")),
    ]
    for (sel_m, jeton_m), (sel_a, jeton_a) in lignes:
        assert _valeur(man_css, sel_m, jeton_m) == _valeur(app_css, sel_a, jeton_a), (sel_m, jeton_m)

    # 3. les quatre seuils de resolveLayout() : 720, 1600, 1024, 1080, dans le même ordre qu'à l'app
    seuils_app = _seuils((RACINE / "app" / "static" / "app.js").read_text(encoding="utf-8"))
    seuils_man = _seuils((RACINE / "manuel" / "manuel.js").read_text(encoding="utf-8"))
    assert sorted(n for _, n in seuils_app) == ["1024", "1080", "1600", "720"], seuils_app
    assert seuils_man == seuils_app

    # 4. aucune requête de largeur dans la feuille du Manuel : une règle s'accroche au palier
    assert not re.findall(r"@media[^{]*(?:width|height)", man_css)
