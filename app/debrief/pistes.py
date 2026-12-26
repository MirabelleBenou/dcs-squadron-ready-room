"""Lot « Le moteur des pistes et des positions » (`rr-v1.2.0+3`, R1) -- les pistes des objets
suivis d'un `.rrlog` : par objet, ses relevés `P`, coupés en morceaux.

Module PUR, comme `rrlog.py` : ni base, ni réseau. Il lit un `.rrlog` (gzip ou non, par
l'ouverture de `rrlog.py`) EN FLUX, ligne par ligne, et rend des `Pistes` ; il les fusionne
(plusieurs sources), les écrit dans un fichier JSON compact compressé gzip, en colonnes, et les
relit ; il en tire le résumé que le moteur pose sur la session (`debrief_session.pistes`).

Une ligne `P` : `P t id x z alt cap vitesse` -- `c[1]` le `t`, `c[2]` l'`id_`, `c[3]` x (nord,
m), `c[4]` z DCS (est, m ; le `y` du cimetière et de `carte.dcs_vers_lonlat`), `c[5]`
l'altitude. Un `P` dont `t`, x ou z est illisible est écarté ; une altitude illisible devient
`None`. Arrondis : `t` au dixième de seconde ; x, y et l'altitude au mètre, en entiers -- l'arrondi
de Python (`round`, au pair le plus proche sur un `.5`), sans effet à l'échelle du mètre.

Les objets gardés : ceux qui ont une ligne `O` (la première qui n'est pas `decor`, comme
`rrlog.lire`) d'une autre catégorie que `statique` ou `decor`, et au moins un `P` lisible.
Chacun garde sa catégorie, son type et sa coalition (champs 4, 5 et 7 de sa première `O`).
L'ordre des objets est celui de leur première `O`.

Les morceaux : les points d'un objet, dans l'ordre du fichier, se coupent en un nouveau morceau
quand deux `P` successifs sont à plus de `rrlog.SAUT_SEUIL_S` l'un de l'autre. Aucune
décimation.

Lot `rr-v1.2.0+5` : les parties d'un enregistrement coupé. La tête d'une partie n >= 2 (`rrlog.SuiviDeTete`)
reprend l'état de chaque objet vivant -- une `P` au `t` de la coupe, qui n'est pas un mouvement. `extraire` la
garde comme un point et la signale (`Pistes.tetes`) ; `fusionner`, quand la partie précédente connaît déjà
l'objet, ne la garde pas, puis recoud le dernier morceau de la partie précédente et le premier de la suivante si
l'écart entre le dernier `P` et le premier `P` qui suit la tête est d'au plus `rrlog.SAUT_SEUIL_S` -- les pistes d'une
session à plusieurs parties sont celles du fichier non coupé, morceaux et points.

Lot « La zone de frappe au débrief » (`rr-v1.3.0+46`) : le point d'impact de chaque arme air-sol tombée. `extraire`
lit, dans le même passage, l'`agl` (9ᵉ champ de `P`, v6) des armes retenues (`arme_air_sol`), leurs `S_EVENT_SHOT` et
leurs `S_EVENT_HIT` ; `point_d_impact` en tire un point par arme (touché, mesuré, prolongé ou estimé) ; le fichier
(format 2) les range à la clé `impacts`, et `resume` les compte par tireur.

Lot « Les impacts sur une piste » (`rr-v1.3.0+48`) : la piste de chaque impact. `extraire` lit le théâtre sur la ligne `H` et
`piste_de` dit dans le rectangle de quelle piste (`app/data/pistes_dcs.json`) le point tombe ; l'impact porte la clé `piste`
(`{"aerodrome", "piste"}` ou `None`) et `resume` les compte par tireur (`impacts_piste_par_tireur`). Le fichier reste au
format 2 : un impact du `+46` se relit avec `"piste": None`.

Lot « L'impact reste où l'arme est tombée » (`rr-v2.0.0+1`) : la règle change. L'impact est TOUJOURS au point de l'arme
elle-même (`mesure`, `prolonge`, `estime`) ; un coup au but ne le déplace plus jamais (l'état `touche` disparaît : une balise
cassée par le souffle d'une bombe ne tirait plus l'impact sur elle). La piste de l'impact se calcule sur ce point. Ce que
l'arme a touché va à part, dans la clé `coups` de l'impact : un par objet (son premier coup au but), avec son genre
(`unite`, `balise`, `installation`, `batiment` ou `decor`), sa position, sa distance au point de l'impact et `detruit`
(un `S_EVENT_DEAD` ou `S_EVENT_UNIT_LOST` de la séance nomme l'objet). Pas de distinction entre coup direct et souffle.
Le fichier passe au format 3 ; un format 2 se relit avec `coups` vide.
Addendum 1 : l'impact gagne `but` (vrai sur une piste, ou à 15 m au plus d'une unité, d'une installation ou d'un bâtiment) ;
un fichier sans `but` se relit à `False`.

Lot « Le profil d'atterrissage » (`rr-v2.0.1+20`) : les atterrissages des joueurs. `extraire` suit, dans le même
passage, les `S_EVENT_RUNWAY_TOUCH` (l'instant du toucher), `S_EVENT_LAND` (la fin du roulage) et `S_EVENT_TAKEOFF` des
avions et des hélicoptères, garde les relevés autour du toucher (vitesse comprise) et pose la liste dans
`Pistes.atterrissages` ; le fichier la porte à la clé `atterrissages` et passe au format 4 ; un format 1 à 3 se relit avec une
liste vide. `resume` les compte par objet (`atterrissages_par_objet`). Le profil servi à l'écran est `atterrissages.py`.

Lot « Un rebond au décollage n'est pas un atterrissage » (`rr-v2.0.1+21`) : un toucher n'est gardé que si, depuis le dernier
décollage (sans décollage, depuis le premier relevé), l'appareil a eu avant lui un relevé à `VRAI_VOL_HAUTEUR_M` mètres ou
plus au-dessus du point du toucher, ou à `VRAI_VOL_DISTANCE_M` mètres ou plus de lui, à plat. Le format du fichier reste 4.

Le fichier (`ecrire`, `lire_fichier`) :
  {"format": 4, "sources": [<sha256 des dépôts lus>],
   "objets": [{"id", "categorie", "type", "coalition",
               "morceaux": [{"t": [...], "x": [...], "y": [...], "alt": [...]}]}],
   "impacts": [{"t", "arme_id", "arme", "tireur_id", "x", "y", "etat", "piste",
                "coups": [{"objet", "genre", "type", "coalition", "x", "y", "t", "d", "detruit"}]}],
   "atterrissages": [{"objet", "helico", "t", "dernier", "lieu", "navire", "x", "y", "alt",
                      "releves": {"t": [], "x": [], "y": [], "alt": [], "v": []}}]}
Un fichier de format 1 (sans `impacts`) se relit : `impacts` vaut `[]` ; un format 2, avec `coups` vide.
"""
from __future__ import annotations

import gzip
import json
import math
import os
import tempfile
import zlib
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Union

from app.debrief import carte, decor, rrlog

FORMAT = 4
# Les catégories d'objets jamais suivies : un statique ne bouge pas, le décor n'a pas de `P`.
ECARTEES = frozenset({"statique", "decor"})

# Lot « La zone de frappe au débrief » : les seuils du point d'impact (mètres, mètres par seconde).
IMPACT_AGL_SOL_M = 5.0           # une arme à 5 m ou moins du sol y est arrivée
IMPACT_VITESSE_SOL_MS = 5.0      # une arme qui ne se déplace plus (moins de 5 m/s) y est arrivée
IMPACT_PROLONGEMENT_MAX_M = 1500.0   # au-delà, le prolongement n'est plus un point : l'estimé
ETATS_IMPACT = ("mesure", "prolonge", "estime")

# Lot « L'impact reste où l'arme est tombée » : les genres d'un objet touché.
GENRES_COUP = ("unite", "balise", "installation", "batiment", "decor")
# Lot « Le coup au but ressort » (addendum 1) : un objet à 15 m ou moins du point de l'impact a été touché directement.
IMPACT_DIRECT_M = 15.0
# Les genres qui donnent le coup au but : pas une balise de piste (une loupiote), pas le décor.
GENRES_BUT = ("unite", "installation", "batiment")

# Lot « Le profil d'atterrissage » : les catégories qui atterrissent, et les seuils d'un atterrissage (secondes).
AERONEFS = frozenset({"avion", "helico"})
CHAINE_ECART_S = 30.0            # deux touchers à plus de 30 s l'un de l'autre : deux chaînes
# Lot « Un rebond au décollage n'est pas un atterrissage » : ce qu'il faut avoir fait depuis le dernier décollage pour atterrir,
# l'un OU l'autre. Un vol rasant de plusieurs kilomètres est un vrai vol ; un tour de piste aussi, même suivi d'un redécollage
# immédiat ; un appareil qui retouche le sol en quittant la piste n'a fait ni l'un ni l'autre.
VRAI_VOL_HAUTEUR_M = 30.0        # un relevé à 30 m ou plus au-dessus du point du toucher
VRAI_VOL_DISTANCE_M = 1000.0     # un relevé à 1 000 m ou plus du point du toucher, à plat
CHAINE_CLOTURE_S = 120.0         # un `LAND` ne clôt qu'une chaîne dont le dernier toucher a 120 s au plus
REDIT_S = 30.0                   # un toucher à moins de 30 s du `LAND` précédent : le même atterrissage
RELEVES_AVANT_S, RELEVES_APRES_S = 240.0, 60.0
RELEVES_EXIGES, RELEVES_EXIGES_SUR_S = 5, 120.0

# Lot « Les impacts sur une piste » : la donnée des pistes du jeu, lue une fois.
_TABLE_PISTES = Path(__file__).resolve().parent.parent / "data" / "pistes_dcs.json"


@lru_cache(maxsize=1)
def _pistes_par_theatre() -> dict[str, list[dict]]:
    """Lot « Les impacts sur une piste » : les pistes de `app/data/pistes_dcs.json`, par théâtre, dans l'ordre du fichier."""
    with _TABLE_PISTES.open("r", encoding="utf-8") as fh:
        return json.load(fh)["theatres"]


def piste_de(theatre: str | None, x: float, y: float) -> dict | None:
    """Lot « Les impacts sur une piste » : la piste dont le rectangle contient le point `(x, y)` (repère DCS : `x` nord, `y` est,
    mètres), `{"aerodrome", "piste"}`, ou `None`. Le rectangle est exact, sans marge, bords compris : le point, ramené au
    centre de la piste et tourné de son `cap`, est à `|long| <= longueur/2` et `|trav| <= largeur/2`. Parmi les pistes qui
    le contiennent (un croisement), celle dont `int(|trav|)` est le plus petit ; à égalité, la première du fichier.
    `None` sans théâtre, pour un théâtre absent du fichier, ou hors de toute piste. Pure."""
    if not theatre:
        return None
    meilleure = None
    meilleur_trav = None
    for p in _pistes_par_theatre().get(theatre, ()):
        d0, d1 = math.cos(p["cap"]), -math.sin(p["cap"])
        dx, dy = x - p["x"], y - p["y"]
        long = dx * d0 + dy * d1
        trav = -dx * d1 + dy * d0
        if abs(long) <= p["longueur"] / 2 and abs(trav) <= p["largeur"] / 2:
            cle = int(abs(trav))
            if meilleur_trav is None or cle < meilleur_trav:
                meilleure, meilleur_trav = p, cle
    if meilleure is None:
        return None
    return {"aerodrome": meilleure["aerodrome"], "piste": meilleure["piste"]}


@dataclass
class Pistes:
    """Les pistes d'une ou plusieurs sources : `sources`, les sha256 des dépôts lus (posés par
    l'appelant) ; `objets`, un dict par objet, de la forme du fichier."""

    sources: list[str] = field(default_factory=list)
    objets: list[dict] = field(default_factory=list)
    # Lot « La zone de frappe au débrief » : un point par arme air-sol tombée (la forme du fichier, format 2).
    impacts: list[dict] = field(default_factory=list)
    # Lot « Le profil d'atterrissage » : les atterrissages des joueurs, par `t` puis `objet` (la forme du fichier, format 4).
    atterrissages: list[dict] = field(default_factory=list)
    # Lot `rr-v1.2.0+5` : propres à `extraire`, jamais écrits au fichier. `tetes` : les objets dont le
    # premier point est une `P` de tête ; `premiers`, `derniers` : le `t` brut (non arrondi) du premier point
    # qui n'est pas de tête et du dernier point de chaque objet, pour juger le recousage exactement
    # comme `extraire` juge ses propres coupures.
    tetes: set[str] = field(default_factory=set, compare=False)
    premiers: dict[str, float] = field(default_factory=dict, compare=False)
    derniers: dict[str, float] = field(default_factory=dict, compare=False)
    # Lot « L'impact reste où l'arme est tombée » : les ids nommés par un `S_EVENT_DEAD` / `S_EVENT_UNIT_LOST` du fichier ;
    # `fusionner` s'en sert pour qu'un objet mort dans une autre partie soit `detruit`. Jamais écrit au fichier.
    morts: set[str] = field(default_factory=set, compare=False)


def _morceau() -> dict:
    return {"t": [], "x": [], "y": [], "alt": []}


def arme_air_sol(categorie: str | None, missile: str | None) -> bool:
    """Lot « La zone de frappe au débrief » : une arme air-sol ? `categorie` et `missile` sont les champs 12 et 13 de
    la première ligne `O` de l'objet (`rrlog.famille_arme` les lit de même). Vrai pour la famille 8 (missile air-sol,
    antichar, anti-navire, croisière) ou 33 (roquette), et pour toute bombe (catégorie `3`, qui n'a pas de famille) ;
    faux pour un missile air-air (7) ou sol-air (34), une catégorie ou une famille inconnue, un obus. Pure."""
    return rrlog.famille_arme(categorie, missile) in (8, 33) or categorie == "3"


def point_d_impact(morceau: dict | None, agls: list | None) -> dict | None:
    """Lot « La zone de frappe au débrief » : le point d'impact d'une arme air-sol qui a un `shot`. Pure.
    Lot « L'impact reste où l'arme est tombée » : le coup au but ne déplace plus l'impact (le paramètre `hit` a disparu).

    `morceau` : le DERNIER morceau de l'arme (`t`, `x`, `y`, `alt`) ; `agls` : l'`agl` de chacun de ses points, dans le
    même ordre (`None` : inconnu). Rend `{"t", "x", "y", "etat"}` (coordonnées DCS au mètre), ou `None` sans point.
    Sur le dernier point `P1` (et `P0`, celui d'avant, s'il existe) : `mesure` si l'`agl` de `P1` est connue et d'au
    plus 5 m, ou, SEULEMENT si l'`agl` de `P1` est inconnue, si l'arme va à moins de 5 m/s de `P0` à `P1` -- le point
    est `P1` ; `prolonge` si l'`agl` de `P1` est
    connue et supérieure à 5 m et que l'arme descend de `P0` à `P1` -- le dernier segment se prolonge jusqu'à l'`agl` 0
    (`k = agl(P1) / (alt(P0) - alt(P1))`), à moins de 1 500 m de `P1`, sinon `estime` ; `estime` dans tous les autres
    cas (pas d'`agl`, un seul point, une arme qui ne descend pas) -- le point est `P1`, la dernière position connue."""
    if not morceau or not morceau["t"]:
        return None
    n = len(morceau["t"]) - 1
    t1, x1, y1, alt1 = morceau["t"][n], morceau["x"][n], morceau["y"][n], morceau["alt"][n]
    agl1 = agls[n] if agls is not None and n < len(agls) else None
    base = {"t": t1}
    t0 = x0 = y0 = alt0 = None
    if n >= 1:
        t0, x0, y0, alt0 = morceau["t"][n - 1], morceau["x"][n - 1], morceau["y"][n - 1], morceau["alt"][n - 1]
    lent = False
    if t0 is not None and t1 > t0:
        lent = math.hypot(x1 - x0, y1 - y0) / (t1 - t0) < IMPACT_VITESSE_SOL_MS
    if (agl1 is not None and agl1 <= IMPACT_AGL_SOL_M) or (agl1 is None and lent):
        return {**base, "x": int(x1), "y": int(y1), "etat": "mesure"}
    if agl1 is not None and t0 is not None and alt0 is not None and alt1 is not None and alt0 - alt1 > 0:
        k = agl1 / (alt0 - alt1)
        if k * math.hypot(x1 - x0, y1 - y0) <= IMPACT_PROLONGEMENT_MAX_M:
            return {**base, "x": int(round(x1 + k * (x1 - x0))), "y": int(round(y1 + k * (y1 - y0))), "etat": "prolonge"}
    return {**base, "x": int(x1), "y": int(y1), "etat": "estime"}


def genre_de(o: list[str] | None) -> str:
    """Lot « L'impact reste où l'arme est tombée » : le genre d'un objet touché, d'après sa première ligne `O` (`None` : pas de
    ligne `O`). `unite` : une `O` qui n'est pas `decor` ; `balise`, `installation`, `batiment` : un décor que
    `decor.classer` range ainsi ; `decor` : tout autre décor, ou une cible sans `O`. Pure."""
    if o is None:
        return "decor"
    if rrlog._champ(o, 4) != "decor":
        return "unite"
    classe = decor.classer(rrlog._champ(o, 5))
    if classe == decor.BALISE:
        return "balise"
    if classe == decor.INSTALLATIONS:
        return "installation"
    if classe == decor.BATIMENTS:
        return "batiment"
    return "decor"


def a_but(impact: dict) -> bool:
    """Lot « Le coup au but ressort » : l'impact a porté -- il est sur une piste, ou un de ses coups est une unité, une installation
    ou un bâtiment à `IMPACT_DIRECT_M` mètres au plus (une balise ou un objet du décor ne le donne pas). Le point ne change pas. Pure."""
    return bool(impact.get("piste")) or any(
        c["genre"] in GENRES_BUT and c["d"] <= IMPACT_DIRECT_M for c in impact.get("coups") or ())


def _suivre_atterrissage(etat: dict, poses: list[tuple], c: list[str]) -> None:
    """Lot « Le profil d'atterrissage » : une `E` de toucher, de `LAND` ou de décollage. `etat` : par objet, sa chaîne de
    touchers, son dernier décollage et son dernier `LAND` ; `poses` reçoit `(objet, premier toucher de la chaîne, t du
    dernier, lieu du LAND, t du dernier décollage)` pour chaque `LAND` qui clôt une chaîne. Un toucher ou un `LAND` sans
    nom de joueur (champ 15) ne compte pas."""
    nom, oid, t = rrlog._champ(c, 3), rrlog._champ(c, 4), rrlog._nombre(rrlog._champ(c, 1))
    if not oid or t is None or (nom != "S_EVENT_TAKEOFF" and not rrlog._champ(c, 15)):
        return
    e = etat.setdefault(oid, {"chaine": [], "decollage": None, "pose": None})
    if nom == "S_EVENT_TAKEOFF":
        e["chaine"], e["decollage"], e["pose"] = [], t, None
    elif nom == "S_EVENT_RUNWAY_TOUCH":
        if e["chaine"] and t - e["chaine"][-1]["t"] > CHAINE_ECART_S:
            e["chaine"] = []
        e["chaine"].append({"t": t, "lieu": rrlog._champ(c, 8), "x": rrlog._nombre(rrlog._champ(c, 9)),
                            "y": rrlog._nombre(rrlog._champ(c, 10)), "alt": rrlog._nombre(rrlog._champ(c, 11))})
    else:
        chaine = e["chaine"]
        if chaine and t - chaine[-1]["t"] <= CHAINE_CLOTURE_S:
            premier = chaine[0]
            if e["pose"] is None or premier["t"] - e["pose"] >= REDIT_S:
                poses.append((oid, premier, chaine[-1]["t"], rrlog._champ(c, 8), e["decollage"]))
        e["chaine"], e["pose"] = [], t


def _a_vole(releves: list[tuple], toucher: dict, decollage: float | None) -> bool:
    """Lot « Un rebond au décollage n'est pas un atterrissage » : entre le dernier décollage (`None` : le premier relevé) et le
    toucher, au moins un relevé est à `VRAI_VOL_HAUTEUR_M` ou plus au-dessus du point du toucher, ou à
    `VRAI_VOL_DISTANCE_M` ou plus de lui, à plat. `releves` : tous ceux de l'objet, `(t, x, y, altitude, vitesse)`. Pure."""
    return any(
        (decollage is None or r[0] >= decollage) and r[0] < toucher["t"]
        and (r[3] - toucher["alt"] >= VRAI_VOL_HAUTEUR_M
             or math.hypot(r[1] - toucher["x"], r[2] - toucher["y"]) >= VRAI_VOL_DISTANCE_M)
        for r in releves)


def _atterrissages(objets: dict[str, list[str]], releves: dict[str, list[tuple]], poses: list[tuple]) -> list[dict]:
    """Lot « Le profil d'atterrissage » : les atterrissages retenus, triés par `t` puis `objet`. Les relevés gardés vont de
    240 s avant le toucher (jamais avant le dernier décollage) à 60 s après ; moins de 5 dans les 120 s d'avant le
    toucher, ou une position de toucher illisible : pas d'atterrissage.
    Lot « Un rebond au décollage n'est pas un atterrissage » : pas d'atterrissage non plus sans vrai vol avant le toucher
    (`_a_vole`, sur tous les relevés de l'objet et pas sur les seuls gardés)."""
    navires = {rrlog._champ(o, 6) for o in objets.values() if rrlog._champ(o, 4) == "mer"} - {None}
    retenus: list[dict] = []
    for oid, toucher, dernier, lieu_land, decollage in poses:
        o = objets.get(oid)
        if o is None or rrlog._champ(o, 4) not in AERONEFS:
            continue
        if toucher["x"] is None or toucher["y"] is None or toucher["alt"] is None:
            continue
        t = toucher["t"]
        debut = t - RELEVES_AVANT_S if decollage is None else max(t - RELEVES_AVANT_S, decollage)
        gardes = [r for r in releves.get(oid, ()) if debut <= r[0] <= t + RELEVES_APRES_S]
        if sum(1 for r in gardes if t - RELEVES_EXIGES_SUR_S <= r[0] < t) < RELEVES_EXIGES:
            continue
        if not _a_vole(releves.get(oid, ()), toucher, decollage):
            continue
        lieu = toucher["lieu"] or lieu_land
        retenus.append({
            "objet": oid, "helico": rrlog._champ(o, 4) == "helico", "t": round(t, 2), "dernier": round(dernier, 2),
            "lieu": lieu, "navire": lieu in navires,
            "x": int(round(toucher["x"])), "y": int(round(toucher["y"])), "alt": int(round(toucher["alt"])),
            "releves": {
                "t": [round(r[0], 2) for r in gardes], "x": [int(round(r[1])) for r in gardes],
                "y": [int(round(r[2])) for r in gardes], "alt": [int(round(r[3])) for r in gardes],
                "v": [round(r[4], 1) for r in gardes],
            },
        })
    retenus.sort(key=lambda a: (a["t"], a["objet"]))
    return retenus


def extraire(chemin: Union[str, Path]) -> Pistes:
    """Les pistes d'un `.rrlog`, lu en flux. Lève `rrlog.RrlogErreur` comme `rrlog.lire`."""
    objets: dict[str, list[str]] = {}
    # Par id : ses morceaux, et le `t` de son dernier point gardé.
    morceaux: dict[str, list[dict]] = {}
    dernier_t: dict[str, float] = {}
    tetes: set[str] = set()
    premiers: dict[str, float] = {}
    # Lot « La zone de frappe au débrief » : dans le même passage, l'`agl` de chaque point des armes air-sol (aligné sur
    # `morceaux`, jamais écrit dans un morceau), les `shot` et les `hit` du journal.
    agls: dict[str, list[list]] = {}        # seulement pour une arme dont la `O` précède son premier `P`
    retenues: set[str] = set()
    tireurs: dict[str, tuple[str, str | None]] = {}      # id de l'arme -> (tireur, type d'arme du `shot`), le premier `shot`
    coups: dict[str, list[dict]] = {}                   # id de l'arme -> ses `hit`, dans l'ordre du fichier
    # Lot « L'impact reste où l'arme est tombée » : la première `O` de chaque id, décor compris (le genre d'un objet touché),
    # et les ids nommés par un `S_EVENT_DEAD` / `S_EVENT_UNIT_LOST` (c[4]).
    premieres: dict[str, list[str]] = {}
    morts: set[str] = set()
    # Lot « Le profil d'atterrissage » : les relevés (`t`, x, y, altitude, vitesse) des avions et des hélicoptères, l'état
    # de leurs chaînes de touchers et les atterrissages que leurs `LAND` closent.
    releves: dict[str, list[tuple]] = {}
    etats: dict[str, dict] = {}
    poses: list[tuple] = []
    try:
        with rrlog._ouvrir(Path(chemin)) as f:
            premiere = f.readline()
            if not premiere:
                raise rrlog.RrlogErreur(rrlog.LECTURE, "Fichier vide : ligne H absente.")
            ligne_h = rrlog._entete(premiere)
            tete = rrlog.SuiviDeTete(rrlog.partie_de_la_ligne_h(ligne_h)[1])
            # Lot « Les impacts sur une piste » : le théâtre de la ligne `H` (5ᵉ champ, comme `rrlog.lire`).
            theatre = carte.theatre_connu(rrlog._champ(ligne_h, 5))
            ren = rrlog.Renaissances()
            for ligne in f:
                # Lot « Un objet qui renaît est un autre vol » (`rr-v1.3.0+4`) : comme `rrlog.lire`, chaque ligne
                # passe d'abord par `Renaissances` ; une vie suivante est un autre objet, `<id>#<n>`.
                c = ren.ligne(ligne.rstrip("\r\n").split("\t"))
                genre = c[0]
                en_tete = tete.ligne(c)
                if genre == "P":
                    if len(c) < 5:
                        continue
                    t = rrlog._nombre(c[1])
                    x = rrlog._nombre(c[3])
                    y = rrlog._nombre(c[4])
                    if t is None or x is None or y is None:
                        continue
                    alt = rrlog._nombre(rrlog._champ(c, 5))
                    oid = c[2]
                    liste = morceaux.get(oid)
                    if liste is None:
                        liste = morceaux[oid] = [_morceau()]
                        if oid in retenues:
                            agls[oid] = [[]]
                    elif abs(t - dernier_t[oid]) > rrlog.SAUT_SEUIL_S:
                        liste.append(_morceau())
                        if oid in agls:
                            agls[oid].append([])
                    dernier_t[oid] = t
                    if en_tete and oid not in premiers:
                        tetes.add(oid)
                    elif oid not in premiers:
                        premiers[oid] = t
                    m = liste[-1]
                    m["t"].append(round(t, 1))
                    m["x"].append(int(round(x)))
                    m["y"].append(int(round(y)))
                    m["alt"].append(int(round(alt)) if alt is not None else None)
                    if oid in agls:
                        agls[oid][-1].append(rrlog._nombre(rrlog._champ(c, 8)))
                    if oid in releves:
                        v = rrlog._nombre(rrlog._champ(c, 7))
                        if alt is not None and v is not None:
                            releves[oid].append((t, x, y, alt, v))
                elif genre == "O":
                    # Comme `rrlog.lire` : la première `O` d'un `id_` qui n'est pas `decor`.
                    if len(c) > 2 and c[2] not in objets and rrlog._champ(c, 4) != "decor":
                        objets[c[2]] = c
                        if rrlog._champ(c, 4) == "arme" and arme_air_sol(rrlog._champ(c, 11), rrlog._champ(c, 12)):
                            retenues.add(c[2])
                        if rrlog._champ(c, 4) in AERONEFS:
                            releves[c[2]] = []
                    # Lot « L'impact reste où l'arme est tombée » : la première `O` de tout id, décor compris (genre d'un objet touché).
                    if len(c) > 2 and c[2] not in premieres:
                        premieres[c[2]] = c
                elif genre == "E":
                    # `S_EVENT_SHOT` et `S_EVENT_HIT`, les indices de `rrlog._construire` : le tireur c[4], la cible c[5],
                    # l'arme c[6], son type c[7], la position de la cible c[12], c[13]. `Renaissances` a déjà réécrit c[4] et c[5].
                    nom = rrlog._champ(c, 3)
                    if nom == "S_EVENT_SHOT":
                        arme_id, tireur = rrlog._champ(c, 6), rrlog._champ(c, 4)
                        if arme_id and tireur and arme_id not in tireurs:
                            tireurs[arme_id] = (tireur, rrlog._champ(c, 7))
                    elif nom == "S_EVENT_HIT":
                        arme_id, t_hit = rrlog._champ(c, 6), rrlog._nombre(rrlog._champ(c, 1))
                        if arme_id and t_hit is not None:
                            coups.setdefault(arme_id, []).append({
                                "t": t_hit, "cible_id": rrlog._champ(c, 5),
                                "x": rrlog._nombre(rrlog._champ(c, 12)), "y": rrlog._nombre(rrlog._champ(c, 13)),
                            })
                    elif nom in ("S_EVENT_DEAD", "S_EVENT_UNIT_LOST"):
                        # Lot « L'impact reste où l'arme est tombée » : l'objet nommé en c[4] est mort, à n'importe quelle heure.
                        mort = rrlog._champ(c, 4)
                        if mort:
                            morts.add(mort)
                    elif nom in ("S_EVENT_TAKEOFF", "S_EVENT_RUNWAY_TOUCH", "S_EVENT_LAND"):
                        _suivre_atterrissage(etats, poses, c)
    except rrlog.RrlogErreur:
        raise
    except (OSError, EOFError, zlib.error) as exc:
        raise rrlog.RrlogErreur(rrlog.LECTURE, f"Fichier illisible : {exc}") from None

    gardes: list[dict] = []
    for oid, o in objets.items():
        categorie = rrlog._champ(o, 4)
        if categorie in ECARTEES or oid not in morceaux:
            continue
        gardes.append({
            "id": oid,
            "categorie": categorie,
            "type": rrlog._champ(o, 5),
            "coalition": rrlog._champ(o, 7),
            "morceaux": morceaux[oid],
        })
    return Pistes(
        sources=[], objets=gardes, impacts=_impacts(objets, morceaux, agls, tireurs, coups, premieres, morts, theatre),
        tetes=tetes & {o["id"] for o in gardes}, premiers=premiers, derniers=dict(dernier_t), morts=morts,
        atterrissages=_atterrissages(objets, releves, poses),
    )


def _impacts(objets: dict[str, list[str]], morceaux: dict[str, list[dict]], agls: dict[str, list[list]],
             tireurs: dict[str, tuple[str, str | None]], coups: dict[str, list[dict]],
             premieres: dict[str, list[str]], morts: set[str], theatre: str | None = None) -> list[dict]:
    """Lot « La zone de frappe au débrief » : un impact par arme air-sol qui a un `shot` (un tir sans tireur n'en a pas),
    triés par `t` puis `arme_id`.
    Lot « Les impacts sur une piste » : chaque impact porte `piste`, `piste_de(theatre, x, y)`.
    Lot « L'impact reste où l'arme est tombée » : le point est celui de l'arme (`point_d_impact`), jamais celui d'un coup au
    but ; `coups` : un par objet touché (son premier coup, de position lisible), triés par `t` puis distance."""
    impacts: list[dict] = []
    for arme_id, (tireur, type_tir) in tireurs.items():
        o = objets.get(arme_id)
        if o is None or rrlog._champ(o, 4) != "arme" or not arme_air_sol(rrlog._champ(o, 11), rrlog._champ(o, 12)):
            continue
        liste = morceaux.get(arme_id)
        suite = agls.get(arme_id)
        p = point_d_impact(liste[-1] if liste else None, suite[-1] if suite else None)
        if p is None:
            continue
        touches: dict[str, dict] = {}
        for k in sorted(coups.get(arme_id, ()), key=lambda k: k["t"]):
            cible_id = k["cible_id"]
            if not cible_id or cible_id in touches or k["x"] is None or k["y"] is None:
                continue
            premiere = premieres.get(cible_id)
            touches[cible_id] = {
                "objet": cible_id, "genre": genre_de(premiere),
                "type": rrlog._champ(premiere, 5) if premiere is not None else None,
                "coalition": rrlog._champ(premiere, 7) if premiere is not None else None,
                "x": int(round(k["x"])), "y": int(round(k["y"])), "t": round(k["t"], 1),
                "d": int(round(math.hypot(k["x"] - p["x"], k["y"] - p["y"]))),
                "detruit": cible_id in morts,
            }
        impacts.append({
            "t": round(p["t"], 1), "arme_id": arme_id, "arme": rrlog._champ(o, 5) or type_tir, "tireur_id": tireur,
            "x": p["x"], "y": p["y"], "etat": p["etat"],
            "piste": piste_de(theatre, p["x"], p["y"]),
            "coups": sorted(touches.values(), key=lambda c: (c["t"], c["d"])),
        })
        impacts[-1]["but"] = a_but(impacts[-1])
    impacts.sort(key=lambda i: (i["t"], i["arme_id"]))
    return impacts


def fusionner(liste: list[Pistes]) -> Pistes:
    """Plusieurs sources en une : un objet présent dans plusieurs reçoit leurs morceaux dans
    l'ordre des sources ; sa catégorie, son type et sa coalition sont ceux de la première ;
    l'ordre des objets est celui de leur première apparition.
    Lot `rr-v1.2.0+5` : pour un objet que les sources précédentes connaissent déjà, la `P` de tête d'une
    partie n >= 2 (`Pistes.tetes`) n'est pas gardée -- elle reprend l'état, elle ne le déplace pas ; puis le
    premier morceau de la source se recoud au dernier morceau de l'objet si l'écart entre leurs deux points
    voisins est d'au plus `rrlog.SAUT_SEUIL_S` (le `t` brut quand `extraire` le connaît). Les morceaux des
    sources ne sont jamais modifiés : le résultat les copie."""
    par_id: dict[str, dict] = {}
    dernier_brut: dict[str, float | None] = {}
    sources: list[str] = []
    impacts: list[dict] = []
    morts: set[str] = set()
    for pistes in liste:
        sources.extend(pistes.sources)
        morts |= pistes.morts
        impacts.extend(dict(i) for i in pistes.impacts)
        for o in pistes.objets:
            oid = o["id"]
            morceaux = [{k: list(v) for k, v in m.items()} for m in o["morceaux"]]
            deja = par_id.get(oid)
            if deja is None:
                par_id[oid] = {**o, "morceaux": morceaux}
                dernier_brut[oid] = pistes.derniers.get(oid)
                continue
            premier_brut = pistes.premiers.get(oid)
            if oid in pistes.tetes and morceaux:
                for colonne in morceaux[0].values():
                    del colonne[0]
                if not morceaux[0]["t"]:
                    morceaux.pop(0)
            if morceaux and deja["morceaux"] and deja["morceaux"][-1]["t"]:
                dernier = deja["morceaux"][-1]
                avant = dernier_brut.get(oid)
                avant = dernier["t"][-1] if avant is None else avant
                apres = premier_brut if premier_brut is not None else morceaux[0]["t"][0]
                if abs(apres - avant) <= rrlog.SAUT_SEUIL_S:
                    for cle, colonne in dernier.items():
                        colonne.extend(morceaux[0][cle])
                    morceaux.pop(0)
            deja["morceaux"].extend(morceaux)
            if pistes.derniers.get(oid) is not None:
                dernier_brut[oid] = pistes.derniers[oid]
    # Lot « La zone de frappe au débrief » : les impacts des sources, mis bout à bout dans l'ordre du temps.
    impacts.sort(key=lambda i: (i["t"], i["arme_id"]))
    # Lot « L'impact reste où l'arme est tombée » : un objet mort dans une autre partie de la séance est `detruit`.
    for i in impacts:
        if any(not c["detruit"] and c["objet"] in morts for c in i.get("coups") or ()):
            i["coups"] = [{**c, "detruit": c["detruit"] or c["objet"] in morts} for c in i["coups"]]
    # Lot « Le profil d'atterrissage » : les atterrissages des sources, bout à bout puis retriés ; un atterrissage à cheval
    # sur la coupure d'un enregistrement n'est pas reconstitué.
    atterrissages = sorted((a for pistes in liste for a in pistes.atterrissages), key=lambda a: (a["t"], a["objet"]))
    return Pistes(sources=sources, objets=list(par_id.values()), impacts=impacts, morts=morts, atterrissages=atterrissages)


def ecrire(pistes: Pistes, chemin: Union[str, Path]) -> int:
    """Écrit le fichier (JSON compact, gzip niveau 6), d'abord dans un fichier temporaire du même dossier
    puis `os.replace`. Rend sa taille en octets."""
    chemin = Path(chemin)
    contenu = json.dumps(
        {"format": FORMAT, "sources": pistes.sources, "objets": pistes.objets, "impacts": pistes.impacts,
         "atterrissages": pistes.atterrissages},
        separators=(",", ":"), ensure_ascii=False,
    ).encode("utf-8")
    # Addendum 2 (A1) : gzip au niveau 6 -- deux fois plus vite que 9, taille à peine plus grande.
    octets = gzip.compress(contenu, compresslevel=6, mtime=0)
    fd, temporaire = tempfile.mkstemp(dir=chemin.parent, prefix=".pistes-", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(octets)
        # Addendum 3 (A5) : `mkstemp` crée en 0600 ; le fichier se lit comme les autres dépôts.
        os.chmod(temporaire, 0o644)
        os.replace(temporaire, chemin)
    except BaseException:
        try:
            os.unlink(temporaire)
        except OSError:
            pass
        raise
    return len(octets)


def lire_fichier(chemin: Union[str, Path]) -> Pistes:
    """Relit un fichier écrit par `ecrire`."""
    with gzip.open(Path(chemin), "rb") as f:
        donnees = json.loads(f.read().decode("utf-8"))
    # Lot « La zone de frappe au débrief » : un fichier de format 1 n'a pas d'impacts.
    # Lot « L'impact reste où l'arme est tombée » : un impact du format 2 se relit avec `coups` vide.
    impacts = [{"piste": None, "coups": [], "but": False, **i} for i in (donnees.get("impacts") or [])] if donnees.get("format", 1) >= 2 else []
    # Lot « Le profil d'atterrissage » : un fichier de format 1 à 3 n'a pas d'atterrissages.
    atterrissages = list(donnees.get("atterrissages") or []) if donnees.get("format", 1) >= 4 else []
    return Pistes(sources=list(donnees.get("sources") or []), objets=list(donnees.get("objets") or []), impacts=impacts,
                  atterrissages=atterrissages)


def resume(pistes: Pistes, octets: int) -> dict:
    """Le résumé posé sur la session : comptes, points par catégorie, étendue en `t`, x et y
    (`None` sans aucun point), la taille du fichier et, lot « La zone de frappe au débrief », le nombre d'impacts
    de chaque tireur (`impacts_par_tireur`)."""
    morceaux = points = 0
    par_categorie: dict[str, int] = {}
    par_tireur: dict[str, int] = {}
    par_piste: dict[str, dict[tuple[str, str], dict]] = {}
    ts: list[float] = []
    xs: list[int] = []
    ys: list[int] = []
    for o in pistes.objets:
        for m in o["morceaux"]:
            morceaux += 1
            n = len(m["t"])
            points += n
            par_categorie[o["categorie"]] = par_categorie.get(o["categorie"], 0) + n
            if n:
                ts.extend((min(m["t"]), max(m["t"])))
                xs.extend((min(m["x"]), max(m["x"])))
                ys.extend((min(m["y"]), max(m["y"])))
    # Lot « Le profil d'atterrissage » : le nombre d'atterrissages de chaque objet (l'écran Vol le lit du résumé).
    par_objet: dict[str, int] = {}
    for a in pistes.atterrissages:
        par_objet[a["objet"]] = par_objet.get(a["objet"], 0) + 1
    for i in pistes.impacts:
        par_tireur[i["tireur_id"]] = par_tireur.get(i["tireur_id"], 0) + 1
        piste = i.get("piste")
        if piste:
            entree = par_piste.setdefault(i["tireur_id"], {}).setdefault(
                (piste["aerodrome"], piste["piste"]),
                {"aerodrome": piste["aerodrome"], "piste": piste["piste"], "n": 0, "t": i["t"]})
            entree["n"] += 1
            entree["t"] = min(entree["t"], i["t"])
    return {
        "format": FORMAT,
        "objets": len(pistes.objets),
        "morceaux": morceaux,
        "points": points,
        "par_categorie": par_categorie,
        "t_min": min(ts) if ts else None,
        "t_max": max(ts) if ts else None,
        "x_min": min(xs) if xs else None,
        "x_max": max(xs) if xs else None,
        "y_min": min(ys) if ys else None,
        "y_max": max(ys) if ys else None,
        "octets": octets,
        # Lot « La zone de frappe au débrief » : le nombre d'impacts de chaque tireur (l'`id` de son objet).
        "impacts_par_tireur": par_tireur,
        # Lot « Les impacts sur une piste » : par tireur, ses impacts tombés dans une piste, une entrée par piste
        # (`n` leur nombre, `t` le plus petit) ; seulement les tireurs qui en ont.
        "impacts_piste_par_tireur": {
            tireur: sorted(entrees.values(), key=lambda e: (e["t"], e["aerodrome"], e["piste"]))
            for tireur, entrees in par_piste.items()
        },
        "atterrissages_par_objet": par_objet,
    }


def pistes_des_tireurs(resume_pistes: dict | None, tireurs) -> list[dict]:
    """Lot « Les impacts sur une piste » : depuis le résumé de séance (`resume`, ou `None`) et un ensemble d'`object_id`, les
    entrées de ces tireurs regroupées par `(aerodrome, piste)` -- `n` additionnés, `t` le plus petit --, triées par `t`,
    puis `aerodrome`, puis `piste`. `[]` sans résumé ou sans la clé. Pure."""
    if not resume_pistes:
        return []
    par_tireur = resume_pistes.get("impacts_piste_par_tireur") or {}
    regroupe: dict[tuple[str, str], dict] = {}
    for tireur in tireurs:
        for e in par_tireur.get(str(tireur), ()):
            cle = (e["aerodrome"], e["piste"])
            if cle in regroupe:
                regroupe[cle]["n"] += e["n"]
                regroupe[cle]["t"] = min(regroupe[cle]["t"], e["t"])
            else:
                regroupe[cle] = {"aerodrome": e["aerodrome"], "piste": e["piste"], "n": e["n"], "t": e["t"]}
    return sorted(regroupe.values(), key=lambda e: (e["t"], e["aerodrome"], e["piste"]))
