"""Lot « Les espacements » : ce que les sources doivent porter, hors ligne -- ni base, ni réseau, ni navigateur.

`test_espacements_au_pas` lit `styles.css`, `manuel.css`, `app.js` et `index.html` :

1. la première ligne de `styles.css` déclare les sept jetons d'espacement `--sp-4` à `--sp-32`
   (0.25rem à 2rem, au pas de 4 px) ; le `:root` du Manuel déclare les mêmes, aux mêmes valeurs ;
2. aucune déclaration d'espacement (margin, padding, gap, row-gap, column-gap, scroll-margin, scroll-padding)
   des deux feuilles, hors commentaires, ni d'un attribut `style="…"` d'`app.js` ou d'`index.html`, ne porte de
   valeur en px ou en rem entre 2,4 et 32 px : elle s'écrit `var(--sp-N)`. Restent permis : 0, auto, em, %, sous
   2,4 px, au-dessus de 32 px, une déclaration calculée (calc, var, env, min, max, clamp) ou négative, les deux
   dessins en bordures du Centre (`.ui-fold-head::before`, `.ui-sum`) et les sept couplages de `COUPLAGES`.
"""
from __future__ import annotations

import re
from pathlib import Path

RACINE = Path(__file__).resolve().parent.parent
STATIC = RACINE / "app" / "static"
PAS = {"--sp-4": "0.25rem", "--sp-8": "0.5rem", "--sp-12": "0.75rem", "--sp-16": "1rem",
       "--sp-20": "1.25rem", "--sp-24": "1.5rem", "--sp-32": "2rem"}
PROPS = r"(?:margin|padding|scroll-margin|scroll-padding)(?:-top|-right|-bottom|-left)?|gap|row-gap|column-gap"
DECL = re.compile(r"(?<![-\w])(" + PROPS + r")\s*:\s*([^;}\"]+)")
# Les dessins en bordures du Centre : le triangle d'une boîte repliable et le résumé qui s'aligne sur lui.
EXCEPTIONS = (".ui-fold-head::before", ".ui-sum")
# Les couplages : (fin du sélecteur, propriété) dont une autre valeur, négative ou calculée, compense l'espacement.
COUPLAGES = {
    (".og-pil", "gap"),                    # .og-role margin-left:calc(22px + .45rem)
    (" .esq-col", "padding"),              # .esq-mem margin-right:-.7rem
    (".esq-mem .esq-col", "padding-right"),
    ('[data-module="debrief"] .li', "gap"),  # .cmp-li .a padding-left:calc(44px + .35rem)
    (".modal-head", "padding"),            # #modal-close margin:-.5rem -.6rem 0 0
    ("#view-planche .toolbar", "row-gap"),   # #mr-compteur margin-top:-.45rem
    ("table.cc-table tbody", "gap"),       # .sqn-liv-suite margin-top:-.6rem
}


def _hors_pas(valeur: str) -> list[str]:
    """Les valeurs px ou rem de la déclaration qui auraient dû passer à un jeton."""
    if re.search(r"calc|var\(|env\(|min\(|max\(|clamp", valeur) or re.search(r"(^|\s)-\d|-\.", valeur):
        return []
    fautes = []
    for part in valeur.split():
        m = re.fullmatch(r"(\d*\.?\d+)(rem|px)", part.replace("!important", ""))
        if m:
            px = float(m.group(1)) * (16 if m.group(2) == "rem" else 1)
            if 2.4 <= px <= 32:
                fautes.append(part)
    return fautes


def _feuille(css: str) -> list[str]:
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    fautes = []
    for selecteur, corps in re.findall(r"([^{}]+)\{([^{}]*)\}", css):
        if any(e in selecteur for e in EXCEPTIONS):
            continue
        for prop, valeur in DECL.findall(corps):
            if any(selecteur.strip().endswith(fin) and prop == p for fin, p in COUPLAGES):
                continue
            fautes += [f"{selecteur.strip()[-60:]} {{{prop}: {v}}}" for v in _hors_pas(valeur.strip())]
    return fautes


def _attributs(texte: str) -> list[str]:
    fautes = []
    for style in re.findall(r'style="([^"]*)"', texte):
        for prop, valeur in DECL.findall(style):
            fautes += [f'style="{prop}: {v}"' for v in _hors_pas(valeur.strip())]
    return fautes


def test_espacements_au_pas():
    app_css = (STATIC / "styles.css").read_text(encoding="utf-8")
    man_css = (RACINE / "manuel" / "manuel.css").read_text(encoding="utf-8")
    jetons = lambda css: dict(re.findall(r"(--sp-\d+)\s*:\s*([^;}]+)", css))  # noqa: E731

    # 1. les sept jetons, sur la première ligne de l'app, et les mêmes au Manuel
    assert jetons(app_css.split("\n", 1)[0]) == PAS
    assert jetons(man_css) == PAS

    # 2. aucune valeur entre 2,4 et 32 px hors des jetons
    fautes = _feuille(app_css) + _feuille(man_css)
    fautes += _attributs((STATIC / "app.js").read_text(encoding="utf-8"))
    fautes += _attributs((STATIC / "index.html").read_text(encoding="utf-8"))
    assert not fautes, f"{len(fautes)} espacements hors des jetons : {fautes[:10]}"
