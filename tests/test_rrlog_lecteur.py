"""Lot « Le moteur du Débrief lit le journal du serveur DCS » (`rr-v1.1.0+13`, R1) -- le
lecteur du `.rrlog` (`app/debrief/rrlog.py`).

Sept tests, hors ligne, sur les fixtures réduites de `tests/fixtures/rrlog/` (des journaux
réels anonymisés : joueurs `Joueur N`, ucid hachés, noms de mission neutralisés) :

1. `test_lecteur_v2` -- un `.rrlog` v2 se lit : en-tête, types du moteur, liens tir–impact,
   familles d'armes, obus d'une rafale.
2. `test_lecteur_v3` -- un `.rrlog` v3 se lit.
3. `test_lecteur_v4_sans_f` -- un `.rrlog` v4 sans ligne `F` se lit ; l'horloge de la
   mission vient de `H`.
4. `test_lecteur_refuse_v1` -- une version 1 lève `version` ; un fichier illisible, `lecture`.
5. `test_lecteur_cimetiere` -- la position des `E` de mort ; à défaut, le dernier `P`.
6. `test_lecteur_siege_equipage` -- un joueur au slot `_2` n'est jamais le pilote.
7. `test_lecteur_decor_ecarte` -- addendum 1 (A1) : un kill et un mort sans ligne `O` (le
   décor) ne font ni évènement ni entrée au cimetière ; un static à ligne `O` compte ; un arbre
   du décor (lot `rr-v1.3.0+17`) reste écarté de même.
8. `test_lecteur_batiment_garde` -- lot `rr-v1.3.0+17` (R1424) : un bâtiment du décor touché puis
   tué fait un `hit`, un `kill` et une entrée au cimetière, comme un static.
9. `test_lecteur_balise_de_piste` -- lot `rr-v1.3.0+17` (R1430) : le kill d'une balise de piste
   s'inscrit dans `balises_piste` ; ni évènement ni cimetière.
"""
from __future__ import annotations

import gzip
import math
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.debrief import rrlog

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "rrlog"


def _texte(nom: str) -> str:
    return gzip.decompress((FIXTURES / nom).read_bytes()).decode("utf-8")


def _ecrire(tmp_path: Path, texte: str, nom: str = "essai.rrlog.gz") -> Path:
    chemin = tmp_path / nom
    chemin.write_bytes(gzip.compress(texte.encode("utf-8")))
    return chemin


def _types(lu) -> set[str]:
    return {e.type for e in lu.events}


def test_lecteur_v2() -> None:
    lu = rrlog.lire(FIXTURES / "rrlog_v2.rrlog.gz")
    assert lu.version == 2
    assert lu.fin_de_mission is True
    assert lu.mission == "Mission_Entrainement"
    assert lu.header.mission_file_path == lu.mission
    assert lu.depart_reel is not None and lu.header.mission_file_mark == int(lu.depart_reel.timestamp())
    assert lu.header.mission_time is None
    assert {"shot", "hit", "kill", "takeoff", "land", "dead", "crash", "pilot dead",
            "start shooting", "end shooting", "under control", "relinquished"} <= _types(lu)
    # Un impact est lié au tir de la même arme.
    tirs = {e.event_id for e in lu.events if e.type == "shot"}
    lies = [e for e in lu.events if e.type == "hit" and e.linked_event_id]
    assert lies and all(e.linked_event_id in tirs for e in lies)
    # La famille vient du `O` de l'arme (v2+) : missile air-sol 8, sol-air 34.
    assert {e.raw.get("weapon_type") for e in lu.events if e.type == "shot"} >= {str(8 << 8), str(34 << 8)}
    # Les obus d'une rafale : restants au début moins restants à la fin.
    fins = [e for e in lu.events if e.type == "end shooting"]
    assert fins and all(int(e.raw["ammo_consumption"]) >= 0 for e in fins if "ammo_consumption" in e.raw)
    # Type, camp de l'initiateur par sa ligne `O`.
    decollage = next(e for e in lu.events if e.type == "takeoff")
    assert decollage.initiator_unit_type and decollage.initiator_coalition in ("1", "2")
    assert len(lu.joueurs) == 32


def test_lecteur_v3() -> None:
    lu = rrlog.lire(FIXTURES / "rrlog_v3.rrlog.gz")
    assert lu.version == 3
    assert lu.fin_de_mission is True
    assert {"shot", "hit", "kill", "takeoff", "land", "under control"} <= _types(lu)
    # Quatre vies de joueurs, ouvertes par `S_EVENT_BIRTH` / `S_EVENT_PLAYER_ENTER_AIRCRAFT`.
    assert len(lu.under_control_object_ids()) == 4
    assert len(lu.vies) == 4 and all(v.fin >= v.debut for v in lu.vies)
    # Une rafale : `restants(START) − restants(END)`.
    assert [e.raw.get("ammo_consumption") for e in lu.events if e.type == "end shooting"][:3] == ["3", "8", "4"]


def test_lecteur_v4_sans_f(tmp_path) -> None:
    texte = _texte("rrlog_v4.rrlog.gz")
    assert not any(ligne.startswith("F\t") for ligne in texte.splitlines())
    lu = rrlog.lire(FIXTURES / "rrlog_v4.rrlog.gz")
    assert lu.version == 4 and lu.fin_de_mission is False
    assert lu.heure_depart_s == 36000.0
    depart = [e for e in lu.events if e.type == "mission start"]
    assert len(depart) == 1 and depart[0].t == 0.0 and float(depart[0].raw["ta"]) == 36000.0
    assert len(lu.under_control_object_ids()) == 8
    vie = next(e for e in lu.events if e.type == "under control")
    assert vie.initiator_pilot_name.startswith("Joueur ")
    assert vie.target_slot and vie.target_mission_id
    # Les lignes `M` et `A` de la v4 ne font aucun évènement.
    assert not {"M", "A"} & _types(lu)
    # Un fichier non compressé se lit de même.
    plat = tmp_path / "plat.rrlog"
    plat.write_text(texte, encoding="utf-8")
    assert len(rrlog.lire(plat).events) == len(lu.events)


def test_lecteur_refuse_v1(tmp_path) -> None:
    lignes = _texte("rrlog_v2.rrlog.gz").split("\n")
    champs = lignes[0].split("\t")
    champs[2], champs[3] = "1", "0.1"
    v1 = _ecrire(tmp_path, "\n".join(["\t".join(champs)] + lignes[1:]), "v1.rrlog.gz")
    with pytest.raises(rrlog.RrlogErreur) as err:
        rrlog.lire(v1)
    assert err.value.code == "version"
    assert rrlog.version_du_fichier(v1) == 1

    tronque = tmp_path / "tronque.rrlog.gz"
    tronque.write_bytes((FIXTURES / "rrlog_v2.rrlog.gz").read_bytes()[:4000])
    with pytest.raises(rrlog.RrlogErreur) as err:
        rrlog.lire(tronque)
    assert err.value.code == "lecture"
    sans_h = _ecrire(tmp_path, "J\t0\tx\tconnexion\t2\tJoueur 1\tu\t2\t\n", "sans_h.rrlog.gz")
    with pytest.raises(rrlog.RrlogErreur) as err:
        rrlog.lire(sans_h)
    assert err.value.code == "lecture"


def test_lecteur_cimetiere(tmp_path) -> None:
    texte = _texte("rrlog_v4.rrlog.gz")
    lignes = [ligne.split("\t") for ligne in texte.split("\n")]
    objets = {c[2]: c for c in lignes if c[0] == "O"}
    dernier_p = {c[2]: c for c in lignes if c[0] == "P"}
    morts = [c for c in lignes if c[0] == "E" and c[3] in ("S_EVENT_DEAD", "S_EVENT_UNIT_LOST", "S_EVENT_CRASH")]
    # La position du `E` de mort.
    lu = rrlog.lire(FIXTURES / "rrlog_v4.rrlog.gz")
    positions = {(g.unit_type, g.x, g.y) for g in lu.graveyard}
    premier = next(c for c in morts if c[4] in objets and objets[c[4]][4] != "arme" and c[9])
    assert (objets[premier[4]][5], float(premier[9]), float(premier[10])) in positions
    assert all(g.x is not None and g.y is not None for g in lu.graveyard)
    # Une arme n'entre pas au cimetière.
    types_armes = {c[5] for c in objets.values() if c[4] == "arme"}
    assert any(c[4] in objets and objets[c[4]][4] == "arme" for c in morts)
    assert not any(g.unit_type in types_armes for g in lu.graveyard)

    # À défaut de position sur ses `E` de mort, le dernier `P` de l'objet.
    oid = next(c[4] for c in morts
               if c[4] in objets and objets[c[4]][4] != "arme" and c[4] in dernier_p)
    for c in lignes:
        if c[0] == "E" and c[4] == oid and c[3] in ("S_EVENT_DEAD", "S_EVENT_UNIT_LOST", "S_EVENT_CRASH"):
            c[9] = c[10] = c[11] = ""
    lu2 = rrlog.lire(_ecrire(tmp_path, "\n".join("\t".join(c) for c in lignes)))
    p = dernier_p[oid]
    entree = next(g for g in lu2.graveyard if (g.x, g.y) == (float(p[3]), float(p[4])))
    assert entree.unit_type == objets[oid][5]
    assert entree.alt == float(p[5])
    assert math.isclose(entree.heading, math.radians(float(p[6])))
    assert len(lu2.graveyard) == len(lu.graveyard)


def test_lecteur_siege_equipage(tmp_path) -> None:
    texte = _texte("rrlog_v4.rrlog.gz")
    lignes = texte.rstrip("\n").split("\n")
    naissance = next(ligne.split("\t") for ligne in lignes
                     if "\tS_EVENT_BIRTH\t" in ligne and ligne.split("\t")[15])
    oid, pilote, t = naissance[4], naissance[15], float(naissance[1])
    o = next(ligne.split("\t") for ligne in lignes if ligne.startswith("O\t") and ligne.split("\t")[2] == oid)
    equipier = "Joueur 900"
    # Le second siège de l'appareil : son slot est celui du pilote, suivi de `_2` ; il entre
    # dans l'appareil, et une ligne `E` le nomme comme joueur de l'unité.
    ajout = [
        f"J\t{t - 5:.3f}\t2026-11-23T20:00:00Z\tconnexion\t90\t{equipier}\t{'0' * 32}\t0\t",
        f"J\t{t - 1:.3f}\t2026-11-23T20:00:04Z\tslot\t90\t{equipier}\t{'0' * 32}\t2\t{o[3]}_2",
        "\t".join(["E", f"{t + 2:.3f}", "20", "S_EVENT_PLAYER_ENTER_AIRCRAFT", oid] + [""] * 10 + [equipier]
                  + [""] * 4),
        "\t".join(["E", f"{t + 3:.3f}", "18", "S_EVENT_ENGINE_STARTUP", oid] + [""] * 10 + [equipier]
                  + [""] * 4),
    ]
    lu = rrlog.lire(_ecrire(tmp_path, "\n".join(lignes[:1] + ajout + lignes[1:]) + "\n"))
    siege = [j for j in lu.joueurs if j.nom == equipier and j.action == "slot"]
    assert siege and siege[0].siege_equipage is True and siege[0].slot.endswith("_2")
    assert not any(j.siege_equipage for j in lu.joueurs if j.nom != equipier)
    # Jamais le pilote : aucune vie, aucun `under control`, aucun nom de joueur à son nom.
    assert all(v.nom != equipier for v in lu.vies)
    assert all(e.initiator_pilot_name != equipier and e.target_pilot_name != equipier for e in lu.events)
    vies = [e for e in lu.events if e.type == "under control" and e.initiator_object_id == oid]
    assert [e.initiator_pilot_name for e in vies] == [pilote]
    demarrage = [e for e in lu.events if e.type == "engine startup" and e.t == pytest.approx(t + 3)]
    assert demarrage and demarrage[0].initiator_pilot_name is None


def _o_decor(oid: str, type_dcs: str, t: str = "2999.000") -> list[str]:
    """Lot `rr-v1.3.0+17` : une ligne `O` `decor` de la v6 (14 champs ; coalition, pays, groupe, joueur, arme vides)."""
    return ["O", t, oid, "", "decor", type_dcs, f"Objet {oid}"] + [""] * 7


def _e(t: str, rang: str, nom: str, init: str, cible: str = "", arme: str = "", pos_i=("", "", ""), pos_c=("", "", "")) -> list[str]:
    """Lot `rr-v1.3.0+17` : une ligne `E` de 20 champs ; `pos_i` aux champs 9 à 11, `pos_c` aux champs 12 à 14."""
    return ["E", t, rang, nom, init, cible, "", arme, "", *pos_i, *pos_c] + [""] * 5


def test_lecteur_decor_ecarte(tmp_path) -> None:
    texte = _texte("rrlog_v4.rrlog.gz")
    lignes = [ligne.split("\t") for ligne in texte.rstrip("\n").split("\n")]
    objets = {c[2]: c for c in lignes if c[0] == "O"}
    # Dans la fixture, plus aucun `KILL` ni `HIT` ne vise un objet sans ligne `O`.
    lu = rrlog.lire(FIXTURES / "rrlog_v4.rrlog.gz")
    assert all(e.target_object_id in objets for e in lu.events if e.type in ("kill", "hit"))
    assert all(e.initiator_object_id in objets for e in lu.events if e.type in ("dead", "crash"))
    # Un static (ligne `O`, catégorie `statique`) compte : ses impacts restent.
    static = next(k for k, c in objets.items() if c[4] == "statique")
    assert any(e.type == "hit" and e.target_object_id == static for e in lu.events)

    tireur = next(e for e in lu.events if e.type == "kill")
    decor = "1700000001"
    vides = [""] * 5
    ajout = [
        # Lot `rr-v1.3.0+17` : un arbre du décor a sa ligne `O`, et reste écarté.
        _o_decor(decor, "JUNIPERUS", "2999.000"),
        ["E", "3000.000", "28", "S_EVENT_KILL", tireur.initiator_object_id, decor, "", "Ataka_9M120", "",
         "1", "2", "3", "91000", "-2000", "10"] + vides,
        ["E", "3000.000", "8", "S_EVENT_DEAD", decor, "", "", "", "", "91000", "-2000", "10", "", "", ""] + vides,
        ["E", "3001.000", "30", "S_EVENT_UNIT_LOST", decor, "", "", "", "", "91000", "-2000", "10", "", "", ""] + vides,
        ["E", "3002.000", "8", "S_EVENT_DEAD", static, "", "", "", "", "92000", "-3000", "20", "", "", ""] + vides,
    ]
    lu2 = rrlog.lire(_ecrire(tmp_path, "\n".join("\t".join(c) for c in lignes + ajout) + "\n"))
    assert not any(decor in (e.initiator_object_id, e.target_object_id) for e in lu2.events)
    assert not any((g.x, g.y) == (91000.0, -2000.0) for g in lu2.graveyard)
    assert any(e.type == "dead" and e.initiator_object_id == static for e in lu2.events)
    entree = next(g for g in lu2.graveyard if (g.x, g.y) == (92000.0, -3000.0))
    assert entree.unit_type == objets[static][5]
    assert len(lu2.graveyard) == len(lu.graveyard) + 1


def test_lecteur_batiment_garde(tmp_path) -> None:
    # Lot `rr-v1.3.0+17` (R1424) : un hangar du décor, touché puis tué par un avion, se lit comme un static :
    # un `hit`, un `kill` et une entrée au cimetière à la position de son `E` de mort, coalition `None`.
    lignes = [ligne.split("\t") for ligne in _texte("rrlog_v4.rrlog.gz").rstrip("\n").split("\n")]
    avion, hangar = "16777732", "1700000010"
    ajout = [
        _o_decor(hangar, "HANGAR_BOX_02"),
        _e("3000.000", "9001", "S_EVENT_HIT", avion, hangar, "Mk-84"),
        _e("3000.500", "9002", "S_EVENT_KILL", avion, hangar, "Mk-84"),
        _e("3000.500", "9003", "S_EVENT_DEAD", hangar, pos_i=("91000", "-2000", "10")),
    ]
    lu = rrlog.lire(_ecrire(tmp_path, "\n".join("\t".join(c) for c in lignes + ajout) + "\n"))
    sur_hangar = [e for e in lu.events if hangar in (e.initiator_object_id, e.target_object_id)]
    assert [e.type for e in sur_hangar] == ["hit", "kill", "dead"]
    kill = next(e for e in sur_hangar if e.type == "kill")
    assert (kill.initiator_object_id, kill.target_object_id) == (avion, hangar)
    assert kill.target_unit_type == "HANGAR_BOX_02" and kill.weapon == "Mk-84"
    assert kill.target_coalition is None
    entrees = [g for g in lu.graveyard if (g.x, g.y) == (91000.0, -2000.0)]
    assert len(entrees) == 1
    assert (entrees[0].unit_type, entrees[0].coalition, entrees[0].alt) == ("HANGAR_BOX_02", None, 10.0)
    assert lu.balises_piste == []


def test_lecteur_balise_de_piste(tmp_path) -> None:
    # Lot `rr-v1.3.0+17` (R1430) : le kill d'une balise de piste, avec un initiateur, s'inscrit dans
    # `balises_piste` ; ni évènement ni cimetière, ni pour ce kill ni pour le reste des `E` de la balise.
    lignes = [ligne.split("\t") for ligne in _texte("rrlog_v4.rrlog.gz").rstrip("\n").split("\n")]
    avion, b1, b2 = "16777732", "1700000020", "1700000021"
    ajout = [
        _o_decor(b1, "RUNWAY_OMNI_WHITE"), _o_decor(b2, "RUNWAY_OMNI_WHITE_YELLOW"),
        _e("3000.000", "9101", "S_EVENT_HIT", avion, b1, "Mk-84"),
        _e("3000.100", "9102", "S_EVENT_KILL", avion, b1, "Mk-84"),
        _e("3000.100", "9103", "S_EVENT_DEAD", b1, pos_i=("91000", "-2000", "10")),
        _e("3000.200", "9104", "S_EVENT_KILL", avion, b2, "Mk-82"),
        # Sans initiateur : rien.
        _e("3001.000", "9105", "S_EVENT_KILL", "", b2, "Mk-82"),
    ]
    lu = rrlog.lire(_ecrire(tmp_path, "\n".join("\t".join(c) for c in lignes + ajout) + "\n"))
    assert lu.balises_piste == [(3000.1, avion, "Mk-84"), (3000.2, avion, "Mk-82")]
    assert not any(e.type in ("hit", "kill", "dead") and (b1 in (e.initiator_object_id, e.target_object_id)
                   or b2 in (e.initiator_object_id, e.target_object_id)) for e in lu.events)
    assert not any((g.x, g.y) == (91000.0, -2000.0) for g in lu.graveyard)
    # Sans `O` `decor` de balise, le même kill ne s'inscrit nulle part.
    sans_o = [c for c in lignes + ajout if not (c[0] == "O" and c[2] in (b1, b2))]
    assert rrlog.lire(_ecrire(tmp_path, "\n".join("\t".join(c) for c in sans_o) + "\n", "sans_o.rrlog.gz")).balises_piste == []
