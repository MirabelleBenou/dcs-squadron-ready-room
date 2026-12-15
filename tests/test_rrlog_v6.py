"""Lot « Le lecteur .rrlog lit la version 6 » (`rr-v1.2.0+11`) -- `app/debrief/rrlog.py`.

La v6 (agent 1.2.0) ajoute l'`agl` en 9ᵉ champ de `P` et le `6` de la ligne `H` ; ses `O` `decor`
sont celles de la v5. Le lecteur lit l'`agl` dans `agl_max` (lot `rr-v1.3.0+16`) mais pas le
décor : un `.rrlog` v6 donne ce que donne le même journal en v5, `agl_max` mis à part.

Quatre tests, hors ligne, sur la fixture `tests/fixtures/rrlog/rrlog_v4.rrlog.gz` (anonymisée),
passée en v5 par la construction de `tests/test_rrlog_v5.py`, puis en v6 en mémoire.

1. `test_v6_se_lit_comme_v5` -- `lire` et `pistes.extraire` du v6 égalent ceux du v5.
2. `test_v6_fait_foi` -- un `.rrlog` v6 sans `Z` fait foi ; sa version se lit ; avec un `Z`, non.
3. `test_v7_refuse` -- une version 7 lève `version`.
4. `test_v6_lit_l_agl` -- `agl_max` : le max de l'`agl` des seuls avions et hélicoptères ; vide en v5.
"""
from __future__ import annotations

import dataclasses
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from app.debrief import pistes, rrlog
from test_rrlog_v5 import _ecrire, _en_v5, _v4


def _en_v6(texte: str) -> str:
    """Le journal v5 tel que l'agent 1.2.0 l'aurait écrit : `H` à 6 et 1.2.0 ; sur chaque `P`, un
    9ᵉ champ `agl` -- `int(alt) - 100` pour un objet d'une `O` `avion` ou `helico`, vide sinon."""
    lignes = texte.split("\n")
    aeriens = {l.split("\t")[2] for l in lignes if l.startswith("O\t") and l.split("\t")[4] in ("avion", "helico")}
    sortie = []
    for i, ligne in enumerate(lignes):
        c = ligne.split("\t")
        if i == 0:
            c[2], c[3] = "6", "1.2.0"
        elif c[0] == "P":
            c.append(str(int(float(c[5])) - 100) if c[2] in aeriens else "")
        sortie.append("\t".join(c))
    return "\n".join(sortie)


def _forme(lu) -> dict:
    return {
        "events": [dataclasses.asdict(x) for x in lu.events],
        "graveyard": [dataclasses.asdict(x) for x in lu.graveyard],
        "vies": [dataclasses.asdict(x) for x in lu.vies],
        "joueurs": [dataclasses.asdict(x) for x in lu.joueurs],
        "maxima": lu.maxima,
        "lignes_a": lu.lignes_a,
        "enregistrement": lu.enregistrement,
        "partie": lu.partie,
        "fin_raison": lu.fin_raison,
        "fin_cause": lu.fin_cause,
    }


def test_v6_se_lit_comme_v5(tmp_path) -> None:
    texte5, _ = _en_v5(_v4())
    texte6 = _en_v6(texte5)
    # Le v6 porte bien un 9ᵉ champ, renseigné pour un avion ou un hélicoptère, vide sinon.
    p6 = [l.split("\t") for l in texte6.split("\n") if l.startswith("P\t")]
    assert p6 and all(len(c) == 9 for c in p6)
    assert any(c[8] != "" for c in p6) and any(c[8] == "" for c in p6)
    v5 = _ecrire(tmp_path, texte5, "v5.rrlog.gz")
    v6 = _ecrire(tmp_path, texte6, "v6.rrlog.gz")
    lu5, lu6 = rrlog.lire(v5), rrlog.lire(v6)
    assert (lu5.version, lu6.version, lu6.agent) == (5, 6, "1.2.0")
    assert lu6.events and _forme(lu6) == _forme(lu5)
    p5, p6 = pistes.extraire(v5), pistes.extraire(v6)
    assert p6.objets and p6.objets == p5.objets
    assert dataclasses.asdict(p6) == dataclasses.asdict(p5)


def test_v6_fait_foi(tmp_path) -> None:
    texte6 = _en_v6(_en_v5(_v4())[0])
    lignes = texte6.split("\n")
    assert not any(l.startswith("Z\t") for l in lignes)
    v6 = _ecrire(tmp_path, texte6, "v6.rrlog.gz")
    assert rrlog.version_du_fichier(v6) == 6
    assert rrlog.fait_foi(v6) is True
    # Une ligne `Z` avant le `F` (la fixture n'en a pas : à la fin du journal, alors).
    z = "Z\t2026-11-23T21:20:00Z\t3300.000\tcollecteur:pont muet"
    f = [k for k, l in enumerate(lignes) if l.startswith("F\t")]
    i = f[-1] if f else len(lignes)
    while i > 0 and not lignes[i - 1].strip():
        i -= 1
    endormi = _ecrire(tmp_path, "\n".join(lignes[:i] + [z] + lignes[i:]), "v6z.rrlog.gz")
    assert rrlog.fait_foi(endormi) is False


def test_v7_refuse(tmp_path) -> None:
    texte6 = _en_v6(_en_v5(_v4())[0])
    v7 = _ecrire(tmp_path, texte6.replace("H\trrlog\t6\t", "H\trrlog\t7\t", 1), "v7.rrlog.gz")
    with pytest.raises(rrlog.RrlogErreur) as err:
        rrlog.lire(v7)
    assert err.value.code == "version"
    assert rrlog.version_du_fichier(v7) == 7
    assert rrlog.fait_foi(v7) is False


def test_v6_lit_l_agl(tmp_path) -> None:
    # Lot `rr-v1.3.0+16` : `agl_max` rend le max de l'`agl` (9ᵉ champ de `P`) de chaque avion ou
    # hélicoptère qui a des `P` ; `_en_v6` pose `int(alt) - 100`, donc le max est celui de l'altitude.
    texte5, _ = _en_v5(_v4())
    texte6 = _en_v6(texte5)
    lignes = [l.split("\t") for l in texte6.split("\n")]
    aeriens = {c[2] for c in lignes if c[0] == "O" and c[4] in ("avion", "helico")}
    avec_p = {c[2] for c in lignes if c[0] == "P"}
    lu5 = rrlog.lire(_ecrire(tmp_path, texte5, "v5.rrlog.gz"))
    lu6 = rrlog.lire(_ecrire(tmp_path, texte6, "v6.rrlog.gz"))
    attendus = aeriens & avec_p
    assert attendus and set(lu6.agl_max) == attendus
    for oid in attendus:
        assert lu6.agl_max[oid] == int(lu5.maxima[oid][0]) - 100, oid
    # Aucun autre objet (un objet au sol a un champ vide) ; la v5 n'a pas de 9ᵉ champ.
    assert avec_p - attendus and not (set(lu6.agl_max) & (avec_p - attendus))
    assert lu5.agl_max == {}
