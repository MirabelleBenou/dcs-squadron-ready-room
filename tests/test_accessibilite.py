"""Lot « L'accessibilité et les patrons communs » : ce que les sources doivent porter, hors ligne -- ni base,
ni réseau, ni navigateur.

`test_accessibilite_patrons` lit `index.html`, `app.js` et `styles.css` :

1. chacune des vues `id="view-…"` d'`index.html` contient exactement un `<h1` (un titre principal par écran) ;
2. tout élément d'`index.html` qui porte `aria-label` porte aussi `data-i18n-aria` (le nom suit la langue),
   sauf `#back-to-landing` et `#inv-id`, traduits à l'exécution ;
3. aucun SVG de `PIP_RAW` ni de `TYPE_ICON` ne porte `aria-label` (l'icône est un décor, son nom est posé
   par l'élément qui la porte) ;
4. `styles.css` déclare un bloc `prefers-reduced-motion` et ne contient ni `--hang` ni `.veiled` ;
   `index.html` ne contient aucun `<symbol` ;
5. les clés `settings`, `skip_to_content` et `load_error_detail` existent en français et en anglais.
"""
from __future__ import annotations

import re
from pathlib import Path

STATIC = Path(__file__).resolve().parent.parent / "app" / "static"
APP_JS = (STATIC / "app.js").read_text(encoding="utf-8")
INDEX = (STATIC / "index.html").read_text(encoding="utf-8")
STYLES = (STATIC / "styles.css").read_text(encoding="utf-8")

# Les éléments dont le nom accessible est posé à l'exécution (`#back-to-landing`, `#inv-id`).
SANS_I18N_ARIA = {"back-to-landing", "inv-id"}


def _vues() -> list[tuple[str, str]]:
    """Chaque vue `id="view-…"` et son texte, jusqu'à la vue suivante (la dernière, jusqu'au pied de page)."""
    debuts = [(m.group(1), m.start()) for m in re.finditer(r'<div id="(view-[a-z-]+)"', INDEX)]
    fin_dernier = INDEX.index("<footer", debuts[-1][1])
    vues = []
    for i, (ident, debut) in enumerate(debuts):
        fin = debuts[i + 1][1] if i + 1 < len(debuts) else fin_dernier
        vues.append((ident, INDEX[debut:fin]))
    return vues


def _cles(langue: str) -> str:
    """Le dictionnaire d'une langue dans `app.js` (de `const I18N = {` à sa fin, découpé en `fr` et `en`)."""
    i = APP_JS.index("const I18N")
    corps = APP_JS[i:]
    debut_en = corps.index("\n  en:")
    return corps[:debut_en] if langue == "fr" else corps[debut_en:]


def test_accessibilite_patrons():
    # ① un seul `<h1` par vue.
    vues = _vues()
    assert len(vues) == 22, [v[0] for v in vues]   # lot « Les ordres à l'agent » : `view-cc-serveur`
    for ident, texte in vues:
        assert texte.count("<h1") == 1, "%s : %d <h1" % (ident, texte.count("<h1"))

    # ② `aria-label` va avec `data-i18n-aria`.
    balises = re.findall(r"<[a-zA-Z][^>]*\saria-label=[^>]*>", INDEX)
    assert balises
    for balise in balises:
        ident = re.search(r'\sid="([^"]+)"', balise)
        if ident and ident.group(1) in SANS_I18N_ARIA:
            continue
        assert "data-i18n-aria=" in balise, balise[:160]

    # ③ les pastilles de réponse et les icônes de type ne portent aucun nom.
    svg = re.findall(r"const SVG_(?:PIP|TYPE)_[A-Z]+ = `(.*?)`;", APP_JS, re.S)
    assert len(svg) == 8
    for pictogramme in svg:
        assert "aria-label" not in pictogramme, pictogramme[:120]

    # ④ le mouvement réduit, et les éléments morts.
    assert "prefers-reduced-motion" in STYLES
    assert "--hang" not in STYLES
    assert ".veiled" not in STYLES
    assert "<symbol" not in INDEX

    # ⑤ les trois clés neuves, dans les deux langues.
    for cle in ("settings", "skip_to_content", "load_error_detail"):
        for langue in ("fr", "en"):
            assert re.search(r"\n\s+%s:\"" % cle, _cles(langue)), "%s (%s)" % (cle, langue)
