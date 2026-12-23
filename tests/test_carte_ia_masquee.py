"""Lot « La carte ne montre que l'IA adverse visée » : `carte.unites_masquees`, `carte.camp_ami` et la route
`/pistes`. Hors ligne ; toutes les entrées sont fabriquées, noms inventés.

1. `test_qui_est_masque` -- l'unité rouge non visée seule ; bleue, neutre, avion, hélicoptère, arme et humain gardés.
2. `test_visee_par_evenement_ou_coup` -- par `cibles`, par un `coup` ; le tireur non visé reste masqué.
3. `test_distance` -- 200 m gardée, 201 m masquée ; l'arme de son propre camp ne montre pas.
4. `test_position_a_l_heure` -- interpolation ; impact avant, après et entre deux morceaux.
5. `test_sans_camp_ami` -- rouges et bleues masquées, la neutre gardée.
6. `test_camp_ami` -- majorité, égalité, aucun vol nommé.
7. `test_route_pistes_masque` -- l'unité non visée est absente de la réponse, son `id` nulle part.
"""
from __future__ import annotations

import asyncio
import gzip
import json
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from app.debrief import api, carte, engine, pistes
from app.debrief_models import DebriefEvent, DebriefFlight, DebriefSession
from test_rrlog_ingestion import _base, banc  # noqa: F401 -- `banc` est une fixture pytest


def _morceau(*points) -> dict:
    """Un morceau à partir de points `(t, x, y)`."""
    return {"t": [p[0] for p in points], "x": [p[1] for p in points], "y": [p[2] for p in points],
            "alt": [0 for _ in points]}


def _objet(oid: str, coalition: str = "1", categorie: str = "sol", morceaux=None) -> dict:
    return {"id": oid, "categorie": categorie, "type": "UAZ-469", "coalition": coalition,
            "morceaux": [_morceau((0.0, 0, 0), (100.0, 0, 0))] if morceaux is None else morceaux}


def _impact(tireur_id: str, x: int = 50000, y: int = 50000, t: float = 50.0, coups=()) -> dict:
    return {"t": t, "tireur_id": tireur_id, "x": x, "y": y, "coups": [{"objet": o} for o in coups]}


def _masquees(objets, impacts=(), cibles=(), ami="blue", humains=()) -> set[str]:
    return carte.unites_masquees(objets, list(impacts), set(cibles), ami, set(humains))


def test_qui_est_masque() -> None:
    objets = [
        _objet("rouge"), _objet("navire", categorie="navire"), _objet("bleue", "2"), _objet("neutre", "0"),
        _objet("avion", categorie="avion"), _objet("helico", categorie="helico"), _objet("arme", categorie="arme"),
        _objet("humain"),
    ]
    assert _masquees(objets, humains={"humain"}) == {"rouge", "navire"}
    assert _masquees(objets, ami="red", humains={"humain"}) == {"bleue"}


def test_visee_par_evenement_ou_coup() -> None:
    objets = [_objet("cible"), _objet("touchee"), _objet("tireur")]
    impacts = [_impact("tireur", coups=("touchee",))]
    assert _masquees(objets, impacts, cibles={"cible"}) == {"tireur"}


def test_distance() -> None:
    objets = [_objet("rouge"), _objet("bleu-en-l-air", "2", "avion")]
    assert _masquees(objets, [_impact("bleu-en-l-air", 200, 0)]) == set()
    assert _masquees(objets, [_impact("bleu-en-l-air", 201, 0)]) == {"rouge"}
    # Un tireur absent des objets compte comme d'un autre camp.
    assert _masquees(objets, [_impact("inconnu", 0, -200)]) == set()
    autre = _objet("rouge-en-l-air", "1", "avion")
    assert _masquees(objets + [autre], [_impact("rouge-en-l-air", 10, 0)]) == {"rouge"}


def test_position_a_l_heure() -> None:
    en_route = _objet("convoi", morceaux=[_morceau((0.0, 0, 0), (100.0, 10000, 0))])

    def vu(objet, x, t) -> bool:
        return _masquees([objet], [_impact("inconnu", x, 0, t)]) == set()

    assert vu(en_route, 5000, 50.0)
    assert not vu(en_route, 5000, 90.0)
    deux = _objet("convoi", morceaux=[_morceau((100.0, 0, 0), (200.0, 1000, 0)),
                                      _morceau((500.0, 8000, 0), (600.0, 9000, 0))])
    assert vu(deux, 0, 10.0) and not vu(deux, 1000, 10.0)          # avant : le premier point
    assert vu(deux, 9000, 900.0) and not vu(deux, 8000, 900.0)     # après : le dernier point
    assert vu(deux, 1000, 300.0) and not vu(deux, 8000, 300.0)     # entre deux, près de la fin du premier
    assert vu(deux, 8000, 450.0) and not vu(deux, 1000, 450.0)     # entre deux, près du début du second
    assert not vu(_objet("sans-point", morceaux=[]), 0, 0.0)


def test_sans_camp_ami() -> None:
    objets = [_objet("rouge"), _objet("bleue", "2"), _objet("neutre", "0")]
    assert _masquees(objets, ami=None) == {"rouge", "bleue"}


def _vol(coalition: str, identite: str = "nomme"):
    return SimpleNamespace(coalition=coalition, identity_state=identite)


def test_camp_ami() -> None:
    assert carte.camp_ami([_vol("2"), _vol("2"), _vol("1")]) == "blue"
    assert carte.camp_ami([_vol("1"), _vol("2", "anonyme"), _vol("2", "anonyme")]) == "red"
    assert carte.camp_ami([_vol("1"), _vol("2")]) is None
    assert carte.camp_ami([_vol("2", "anonyme")]) is None
    assert carte.camp_ami([]) is None


def test_route_pistes_masque(banc) -> None:
    db = _base()
    session = DebriefSession(pistes={"format": pistes.FORMAT}, jeu={"theatre": "syria"})
    db.add(session)
    db.add(DebriefFlight(session_id=session.id, object_id="100", coalition="2", identity_state="nomme"))
    for type_evenement, cible in (("shot", "202"), ("shot", None), ("takeoff", "201")):
        db.add(DebriefEvent(session_id=session.id, type=type_evenement, t=1.0,
                            initiator_object_id="100", target_object_id=cible))
    chemin = engine._chemin_pistes(session.id)
    chemin.parent.mkdir(parents=True)
    pistes.ecrire(pistes.Pistes(sources=[], impacts=[], objets=[
        _objet("100", "2", "helico"), _objet("201"), _objet("202"), _objet("203", "0"),
    ]), chemin)
    reponse = asyncio.run(api.get_session_pistes(session_id=session.id, user={}, db=db))
    texte = gzip.decompress(reponse.body).decode("utf-8")
    assert [o["id"] for o in json.loads(texte)["objets"]] == ["100", "202", "203"]
    assert '"201"' not in texte
