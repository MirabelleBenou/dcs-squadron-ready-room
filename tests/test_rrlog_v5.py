"""Lot « Le lecteur .rrlog lit la version 5 » (`rr-v1.1.0+24`, R1074) -- `app/debrief/rrlog.py`.

La v5 (agent 1.1.0, `FORMAT_RRLOG_v5.md`) n'ajoute que des lignes `O` de catégorie `decor`
(un objet de la carte qu'un évènement cite, jamais suivi) et le `5` de la ligne `H`. Une `O`
`decor` se lit comme une cible sans `O` (A1) : un `.rrlog` v5 donne ce que donne le même
journal en v4.

Trois tests, hors ligne, sur la fixture réelle `tests/fixtures/rrlog/rrlog_v4.rrlog.gz`
(anonymisée), dont le CdP a mesuré les objets du décor : 110 `id_` sans ligne `O`, cibles d'un
coup ou d'une victoire, ou initiateurs d'une mort.

1. `test_v5_se_lit_comme_v4` -- la v5 construite depuis la v4 (une `O` `decor` juste avant le
   premier `E` qui cite l'objet, au même `t`) : évènements, cimetière, vies et joueurs égaux.
2. `test_v5_fait_foi` -- un `.rrlog` v5 sans `Z` fait foi ; sa version se lit.
3. `test_v6_refuse` -- une version 6 lève `version`.
"""
from __future__ import annotations

import dataclasses
import gzip
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.debrief import rrlog

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "rrlog"

# Les évènements qui citent un objet du décor : la cible d'un coup ou d'une victoire,
# l'initiateur d'une mort (FORMAT_RRLOG_v5, « Précisions d'implémentation »).
_CIBLE = {"S_EVENT_HIT", "S_EVENT_KILL"}
_INITIATEUR = {"S_EVENT_DEAD", "S_EVENT_UNIT_LOST", "S_EVENT_CRASH"}


def _v4() -> str:
    return gzip.decompress((FIXTURES / "rrlog_v4.rrlog.gz").read_bytes()).decode("utf-8")


def _en_v5(texte: str) -> tuple[str, int]:
    """Le journal v4 tel que l'agent 1.1.0 l'aurait écrit : `H` à 5 et 1.1.0, une `O` `decor`
    (14 champs, coalition, pays, groupe, joueur et arme vides) avant le premier `E` qui cite
    un objet sans `O`. Rend le texte et le nombre de lignes `decor` posées."""
    lignes = texte.split("\n")
    entete = lignes[0].split("\t")
    entete[2], entete[3] = "5", "1.1.0"
    avec_o = {l.split("\t")[2] for l in lignes if l.startswith("O\t")}
    decrits: set[str] = set()
    sortie = ["\t".join(entete)]
    for ligne in lignes[1:]:
        if ligne.startswith("E\t"):
            c = ligne.split("\t")
            cites = []
            if c[3] in _INITIATEUR and len(c) > 4:
                cites.append(c[4])
            if c[3] in _CIBLE and len(c) > 5:
                cites.append(c[5])
            for oid in cites:
                if oid and oid not in avec_o and oid not in decrits:
                    decrits.add(oid)
                    n = len(decrits)
                    sortie.append("\t".join(["O", c[1], oid, "", "decor", f"DECOR_{n}", f"Objet {n}"] + [""] * 7))
        sortie.append(ligne)
    return "\n".join(sortie), len(decrits)


def _ecrire(tmp_path: Path, texte: str, nom: str) -> Path:
    chemin = tmp_path / nom
    chemin.write_bytes(gzip.compress(texte.encode("utf-8")))
    return chemin


def _forme(lu) -> tuple:
    return tuple([dataclasses.asdict(x) for x in liste] for liste in (lu.events, lu.graveyard, lu.vies, lu.joueurs))


def test_v5_se_lit_comme_v4(tmp_path) -> None:
    texte, n_decor = _en_v5(_v4())
    assert n_decor == 110
    assert sum(1 for l in texte.split("\n") if l.startswith("O\t") and l.split("\t")[4] == "decor") == 110
    lu4 = rrlog.lire(FIXTURES / "rrlog_v4.rrlog.gz")
    lu5 = rrlog.lire(_ecrire(tmp_path, texte, "v5.rrlog.gz"))
    assert (lu5.version, lu5.agent) == (5, "1.1.0")
    assert lu5.events and _forme(lu5) == _forme(lu4)
    # Aucun type `decor` n'atteint le moteur.
    assert not any((e.target_unit_type or "").startswith("DECOR_") for e in lu5.events)
    assert not any((g.unit_type or "").startswith("DECOR_") for g in lu5.graveyard)


def test_v5_fait_foi(tmp_path) -> None:
    texte, _ = _en_v5(_v4())
    assert not any(l.startswith("Z\t") for l in texte.split("\n"))
    v5 = _ecrire(tmp_path, texte, "v5.rrlog.gz")
    assert rrlog.version_du_fichier(v5) == 5
    assert rrlog.fait_foi(v5) is True


def test_v6_refuse(tmp_path) -> None:
    texte, _ = _en_v5(_v4())
    v6 = _ecrire(tmp_path, texte.replace("H\trrlog\t5\t", "H\trrlog\t6\t", 1), "v6.rrlog.gz")
    with pytest.raises(rrlog.RrlogErreur) as err:
        rrlog.lire(v6)
    assert err.value.code == "version"
    assert rrlog.version_du_fichier(v6) == 6
    assert rrlog.fait_foi(v6) is False
