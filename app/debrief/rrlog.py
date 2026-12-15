"""Lot « Le moteur du Débrief lit le journal du serveur DCS » (`rr-v1.1.0+13`, R1) -- le
lecteur du `.rrlog`, le journal que l'agent du serveur DCS envoie (format v4,
`FORMAT_RRLOG_v4.md` ; la v5, `FORMAT_RRLOG_v5.md`, depuis le lot `rr-v1.1.0+24` ; la v6, depuis le lot
`rr-v1.2.0+11`).

Module PUR : ni base, ni réseau. Il lit un `.rrlog` (gzip ou non) EN FLUX, ligne par
ligne -- les relevés `P` ne sont pas gardés : seuls le dernier de chaque objet (le
cimetière) et, lot `rr-v1.1.0+25`, le max de son altitude et de sa vitesse le sont --
et rend la forme de `debriefer.parse_debrief_log` (`DebriefLogData` :
en-tête, évènements, cimetière), plus la liste des joueurs des lignes `J` (nom, ucid,
côté, slot) pour le lot suivant, et les vies des joueurs (R5, la durée de la session).

Versions lues : 2, 3, 4, 5 et 6 (2ᵉ champ de `H`). Toute autre version lève `RrlogErreur`
(`version`) ; un fichier illisible (gzip, absent, sans ligne `H`) lève `RrlogErreur`
(`lecture`). Un fichier sans `F` (serveur arrêté sans fermer la mission) se lit.

--- La table de correspondance (R1) -------------------------------------------------
Ce que le moteur (`debriefer.py`, `engine.py`) lit dans un `debrief.log`, et d'où ce
lecteur le tire dans le `.rrlog`. `E⟨n⟩` : le n-ième champ d'une ligne `E` (le type de
ligne compte pour 1) ; `O(id_)` : la ligne `O` de l'objet.

  le moteur lit                          | dans le `.rrlog`
  ---------------------------------------+---------------------------------------------
  en-tête `mission_file_path` (titre)    | `H` champ 5 : le nom de la mission
  en-tête `mission_file_mark` et         | `H` champ 9 : le départ réel UTC (`mark`) ;
    `mission_time` (ancre réelle)        |   `mission_time` vide
  `mission_time` (fin du journal, durée) | vide : R5, la durée se lit sur les vies des
                                         |   joueurs (`RrlogData.vies`)
  `mission start`, champ `ta` (horloge)  | `H` champ 8 (heure de départ en s), à t = 0
  `under control` (chaque vie d'un       | `S_EVENT_BIRTH`, `S_EVENT_PLAYER_ENTER_AIRCRAFT`
    joueur) ; `target` (slot),           |   d'une unité au champ joueur (E16) rempli,
    `targetMissionID`                    |   hors siège d'équipage ; slot = nom de
                                         |   l'unité (champ 7 de `O`), id de mission
                                         |   (champ 4 de `O`) ; le nom = l'indicatif
  `shot`                                 | `S_EVENT_SHOT`
  `hit` et son `linked_event_id`         | `S_EVENT_HIT` ; lié au `S_EVENT_SHOT` de la
                                         |   même arme (E7, l'`id_` de l'arme)
  `kill`                                 | `S_EVENT_KILL`
  `takeoff`, `land`                      | `S_EVENT_TAKEOFF`, `S_EVENT_LAND`
  `dead`, `crash`, `eject`, `pilot dead` | `S_EVENT_DEAD`, `S_EVENT_CRASH`,
                                         |   `S_EVENT_EJECTION`, `S_EVENT_PILOT_DEAD`
  `engine startup`, `engine shutdown`    | `S_EVENT_ENGINE_STARTUP`, `..._SHUTDOWN`
  `start shooting`, `end shooting`       | `S_EVENT_SHOOTING_START`, `..._END`
  `ammo_consumption` (obus d'une rafale) | E18 (obus restants, v2+) : restants au
                                         |   dernier relevé de l'initiateur (son `START`)
                                         |   − restants à la fin (`END`)
  `relinquished` (fin d'une vie : borne  | `S_EVENT_PLAYER_LEAVE_UNIT`
    le vol, `_build_flights`)            |
  `initiator_object_id`,                 | E5, E6 (l'`id_` est l'`object_id`, M1)
    `target_object_id`                   |
  `initiatorPilotName`,                  | E16, E17 (joueur ; vide pour l'IA -- le
    `targetPilotName`                    |   marqueur `PLAYER` n'existe pas ici)
  `*_unit_type`, `*_coalition`,          | `O(id_)` : type (6), coalition (8), id de
    `initiatorMissionID`                 |   mission (4)
  `weapon`                               | E8 (type d'arme)
  `weapon_type` (famille, `_famille_arme`) | `O(arme)` champs 12 à 14, v2+ (cf.
                                         |   `famille_arme`) ; posé `famille << 8`
  `place` (lieu)                         | E9
  `event_id`                             | le rang de la ligne `E` (local au fichier)
  `graveyard` (type, coalition, x, y,    | `E` de mort, de perte, de crash
    alt, cap)                            |   (`S_EVENT_DEAD`, `S_EVENT_UNIT_LOST`,
                                         |   `S_EVENT_CRASH`) : position de l'initiateur
                                         |   (E10 à E12) ; à défaut, le dernier `P` ;
                                         |   type et coalition par `O(id_)` ; y = z DCS
  `S_EVENT_UNIT_LOST`                    | aucun évènement : il double un `DEAD`, un
                                         |   `CRASH`, une `EJECTION` ou un `PILOT_DEAD`
                                         |   au même t (1015 sur 1015, mesuré sur les
                                         |   sept reçus) ; il ne sert qu'au cimetière
  `failure`, `score` (bruit écarté)      | `S_EVENT_SCORE` ignoré
  (addendum 1, A1 : le décor)            | un `KILL`/`HIT` dont la cible, un `DEAD`/
                                         |   `CRASH`/`UNIT_LOST` dont l'objet n'a pas de
                                         |   ligne `O` (le décor de la carte) : écarté --
                                         |   ni évènement, ni cimetière ; statics comptés ;
                                         |   lot `rr-v1.3.0+17` : les bâtiments du décor
                                         |   ont leur `O` (`decor.classer`), ils comptent
Ignorés aussi : marques de carte, `BDA`, `WEAPON_ADD`, `NEW_ZONE`, `SIMULATION_*`,
`MISSION_END`, `RUNWAY_*`, `LANDING_QUALITY_MARK`, `REMOVE_UNIT`, et les lignes `C`, `S`,
`Z`, `D` (la `D` ne sert qu'à la coupe des vies, `Renaissances` ; les `P` ne servent qu'au cimetière,
et, lot `rr-v1.1.0+25`, à deux
maxima par objet : l'altitude et la vitesse sol, sur tous ses `P`, `RrlogData.maxima` ; les
`A`, lot `rr-v1.1.0+32`, donnent le temps de vol, le carburant et l'emport :
`RrlogData.lignes_a`, `bilan_a` ; la `M`, lot `rr-v1.1.0+33`, donne la météo de la mission :
`RrlogData.meteo`, `meteo_m`).

Lot « Un objet qui renaît est un autre vol » (`rr-v1.3.0+4`, R1309) : DCS réutilise un id ; une `S_EVENT_BIRTH`
qui suit une `D` du même id ouvre une autre vie, `<id>#<n>` dans toutes les lignes (`Renaissances`, partagée avec
`pistes.extraire`). Sans `O` neuve, `lire` en pose une synthétique, copie de la précédente au type, à l'unité et au
groupe vides, au slot de la dernière `J` `slot` du joueur né ; sans `P` à lui, le max d'altitude de l'alias vient des
positions de ses `E`. Le moteur, qui manipule des chaînes, n'a rien à changer.

Un siège d'équipage : un joueur dont le slot `J` finit par `_2` (`_3`…) n'est jamais le
pilote -- son nom n'est jamais retenu comme joueur d'une unité, ni pour une vie.

Addendum 1 (A4), règle neuve du lot « Un vol tiré du journal du serveur DCS est complet »
(`rr-v1.1.0+16`, R1030) : un `.rrlog` fait foi seul (R4) s'il n'a pas de ligne `Z` (l'agent
ne s'est pas endormi), **quelle que soit sa version** (2 à 6) -- `fait_foi`, la seule
règle, pour le calcul comme pour la réponse d'un dépôt. `RrlogData.t_sommeil` garde le `t` de
la première ligne `Z` : un journal endormi seul sur sa session tient pour complets les vols
terminés avant (R1031).

Lot « Le lecteur .rrlog lit la version 5 » (`rr-v1.1.0+24`, R1074) : la v5 (agent 1.1.0)
n'ajoute que la catégorie `decor` au champ 4 des lignes `O` -- un objet de la carte (arbre,
bâtiment) qu'un évènement cite, jamais suivi (ni `P`, ni `D`, ni `A`). Une `O` `decor`
n'entre pas dans les objets : l'objet reste une cible sans `O` (A1), comme en v4 -- ni
évènement, ni cimetière. Lot « Les bâtiments détruits comptent » (`rr-v1.3.0+17`, R1424) : les
seuls bâtiments (`decor.classer` : `INSTALLATIONS`, `BATIMENTS`) entrent dans les objets et font
leurs `hit`, `kill`, `dead` comme un static, au cimetière à la position de leur `E` de mort ; un
`S_EVENT_KILL` d'une balise de piste (`BALISE`) ne fait aucun évènement : il s'inscrit dans
`RrlogData.balises_piste` (R1430).

Lot « Le lecteur .rrlog lit la version 6 » (`rr-v1.2.0+11`) : la v6 (agent 1.2.0) ajoute l'`agl` en 9ᵉ
champ de `P`, lu dans `agl_max` (lot `rr-v1.3.0+16`), et des `O` `decor` lues comme en v5 ; elle se lit comme le même journal en v5.

Lot « Les parties d'un enregistrement coupé complètent la session » (`rr-v1.2.0+5`) : un `.rrlog` v5
peut n'être qu'une partie d'un enregistrement (`H` champs 10 et 11 : `enregistrement`, `partie`) ;
`F` dit sa raison (`fin`, `partie`) et sa cause (`vide`, `duree`). `lire` les rend. La tête d'une
partie n >= 2 (`SuiviDeTete`) reprend l'état, elle ne le crée pas : seule une `O` d'avion ou
d'hélicoptère à joueur y ouvre une vie (au `t` de la coupe), sans évènement ; ni `under control`, ni
connexion (`J` `reprise`), ni fin de mission n'en sortent. `fait_foi_des_parties` et
`fait_foi_des_fichiers` jugent le sommeil par enregistrement : les parties font foi ensemble.
"""
from __future__ import annotations

import gzip
import math
import re
import zlib
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Union

from app.debrief import decor, lexique
from app.debrief.debriefer import (
    DebriefEvent,
    DebriefGraveyardEntry,
    DebriefHeader,
    DebriefLogData,
)

# Les versions du format que ce lecteur lit (R1).
# Lot `rr-v1.2.0+11` : la v6 (agent 1.2.0) ajoute l'`agl` en 9ᵉ champ de `P`, lu dans `agl_max`
# (lot `rr-v1.3.0+16`), et des `O` `decor` lues comme en v5 ; elle se lit comme le même journal en v5.
VERSIONS = (2, 3, 4, 5, 6)

# Les deux codes d'un refus (`agent_rrlog.raison`, migration 0048).
VERSION, LECTURE = "version", "lecture"

# `S_EVENT_*` -> le type que le moteur lit dans un `debrief.log`.
TYPES: dict[str, str] = {
    "S_EVENT_SHOT": "shot",
    "S_EVENT_HIT": "hit",
    "S_EVENT_KILL": "kill",
    "S_EVENT_TAKEOFF": "takeoff",
    "S_EVENT_LAND": "land",
    "S_EVENT_DEAD": "dead",
    "S_EVENT_CRASH": "crash",
    "S_EVENT_EJECTION": "eject",
    "S_EVENT_PILOT_DEAD": "pilot dead",
    "S_EVENT_ENGINE_STARTUP": "engine startup",
    "S_EVENT_ENGINE_SHUTDOWN": "engine shutdown",
    "S_EVENT_SHOOTING_START": "start shooting",
    "S_EVENT_SHOOTING_END": "end shooting",
    "S_EVENT_PLAYER_LEAVE_UNIT": "relinquished",
}
# Les débuts d'une vie de joueur (`under control`).
NAISSANCES = frozenset({"S_EVENT_BIRTH", "S_EVENT_PLAYER_ENTER_AIRCRAFT"})
# Les fins d'une vie (la règle de la ligne `A`, moment `fin`, du format).
FINS = frozenset({
    "S_EVENT_PLAYER_LEAVE_UNIT", "S_EVENT_EJECTION", "S_EVENT_PILOT_DEAD",
    "S_EVENT_CRASH", "S_EVENT_DEAD", "S_EVENT_UNIT_LOST",
})
# Le cimetière : mort, perte, crash.
MORTS = frozenset({"S_EVENT_DEAD", "S_EVENT_UNIT_LOST", "S_EVENT_CRASH"})
# Addendum 1 (A1) : les évènements dont la CIBLE doit avoir une ligne `O` (le décor écarté).
A_CIBLE = frozenset({"S_EVENT_KILL", "S_EVENT_HIT"})
# Lot `rr-v1.1.0+35` (R1118) : le seuil du saut de `bilan_a`, la valeur de `engine._SAUT_SEUIL_S`
# (le Journal du vol) ; `rrlog.py` n'importe pas le moteur, un test tient les deux égales.
SAUT_SEUIL_S = 120.0

_SIEGE = re.compile(r"_\d+$")
_CAMPS = {"0": "neutral", "1": "red", "2": "blue"}


class RrlogErreur(Exception):
    """Un `.rrlog` que ce lecteur refuse : `code` vaut `version` ou `lecture`."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


@dataclass
class RrlogJoueur:
    """Une ligne `J` : un joueur à un instant (connexion, prise de slot, déconnexion)."""

    t: float | None
    action: str | None
    nom: str | None
    ucid: str | None
    cote: str | None
    slot: str | None
    # Le slot finit par `_2` (`_3`…) : un siège d'équipage, jamais le pilote.
    siege_equipage: bool = False


@dataclass
class RrlogEquipier:
    """Lot « Le vol multiplace » (R4) : un joueur à un siège d'équipage d'une vie -- son nom,
    son `ucid`, son siège (le `n` de `<slot>_n`) et sa fenêtre à bord."""

    nom: str
    ucid: str | None
    siege: int
    debut: float
    fin: float


@dataclass
class RrlogVie:
    """Une vie de joueur : l'unité, l'indicatif, du début (naissance ou entrée) à la fin
    (sortie, éjection, mort, crash, perte ; à défaut le dernier t de l'unité).
    Lot « Le vol multiplace » (R4) : `slot`, le slot de l'unité (champ 4 de sa ligne `O`,
    celui des lignes `J`) ; `equipage`, les joueurs à un de ses sièges d'équipage
    (`_equipages`)."""

    object_id: str
    nom: str
    debut: float
    fin: float
    slot: str | None = None
    equipage: list[RrlogEquipier] = field(default_factory=list)


@dataclass
class RrlogData(DebriefLogData):
    """La forme de `DebriefLogData`, plus ce que seul le `.rrlog` porte. Lot « Un vol tiré du
    journal du serveur DCS est complet » : une ligne `Z` au `t` illisible donne `t_sommeil`
    `-math.inf` -- le journal est endormi (`sommeil` vrai) et aucun de ses vols n'est complet."""

    version: int = 0
    agent: str | None = None
    mission: str | None = None
    theatre: str | None = None
    date_mission: str | None = None
    heure_depart_s: float | None = None
    depart_reel: datetime | None = None
    joueurs: list[RrlogJoueur] = field(default_factory=list)
    vies: list[RrlogVie] = field(default_factory=list)
    fin_de_mission: bool = False
    # Addendum 1 (A4) : une ligne `Z` (l'agent s'est endormi) -- le journal est interrompu.
    sommeil: bool = False
    # Lot « Un vol tiré du journal du serveur DCS est complet » (R1031) : le `t` (champ 2) de
    # la première ligne `Z`, `None` sans ligne `Z` ; `sommeil` est vrai si et seulement si
    # `t_sommeil` n'est pas `None`.
    t_sommeil: float | None = None
    # Lot `rr-v1.1.0+25` : par id d'objet qui a au moins un `P`, `(altitude max en m, vitesse
    # max en m/s)` sur tous ses `P` ; un champ illisible n'entre pas dans son max (`None` si
    # tous le sont).
    maxima: dict[str, tuple[float | None, float | None]] = field(default_factory=dict)
    # Lot `rr-v1.3.0+16` : la hauteur max au-dessus du sol (m) par objet, des `P` v6 ; absent = inconnu.
    agl_max: dict[str, float] = field(default_factory=dict)
    # Lot `rr-v1.3.0+17` : un `S_EVENT_KILL` de balise de piste du décor -> `(t, initiateur, arme)`, dans l'ordre du fichier.
    balises_piste: list[tuple[float, str, str | None]] = field(default_factory=list)
    # Lot `rr-v1.1.0+32` : par id d'objet, ses lignes `A` dans l'ordre du fichier, chacune
    # `(t, évènement, carburant, emport brut)` ; le carburant est une fraction du plein interne
    # (`None` s'il est illisible), l'emport le champ 5 tel quel (`""` s'il manque).
    lignes_a: dict[str, list[tuple[float, str, float | None, str]]] = field(default_factory=dict)
    # Lot `rr-v1.1.0+33` : la météo de la première ligne `M` (`meteo_m`), `None` sans `M` ou si
    # tous ses champs sont vides.
    meteo: dict | None = None
    # Lot `rr-v1.2.0+5` : la ligne `H` du format v5 (`enregistrement`, `partie` ; `None` si absents,
    # vides ou -- `partie` -- non entiers) et la ligne `F` (`fin_raison` : `fin` ou `partie` ;
    # `fin_cause` : `vide`, `duree` ; `None` sans `F`, ou sans cause). `fin_de_mission` garde son sens :
    # une ligne `F` a été lue.
    enregistrement: str | None = None
    partie: int | None = None
    fin_raison: str | None = None
    fin_cause: str | None = None


def _champ(c: list[str], i: int) -> str | None:
    """Le champ `i` (0 = le type de ligne), ou `None` s'il manque ou est vide."""
    return (c[i] or None) if i < len(c) else None


def _nombre(v: str | None) -> float | None:
    if v is None:
        return None
    try:
        x = float(v)
    except ValueError:
        return None
    return x if math.isfinite(x) else None


def _date(v: str | None) -> datetime | None:
    if not v:
        return None
    try:
        return datetime.fromisoformat(v.replace("Z", "+00:00"))
    except ValueError:
        return None


def famille_arme(categorie: str | None, missile: str | None) -> int | None:
    """La famille d'arme du moteur (l'octet `(weapon_type >> 8) & 0xFF` du `debrief.log`)
    d'après les champs 12 et 13 du `O` d'une arme (`desc.category`,
    `desc.missileCategory`). Mesuré sur les quatre soirées appariées (un `shot` du
    `debrief.log` et celui du `.rrlog` au même tireur, à 1 s) : missile air-air (1, 1) -> 7,
    sol-air (1, 2) -> 34, tout autre missile (1, 3 à 6 : air-sol, antichar, anti-navire,
    croisière) -> 8 ; roquette (2) -> 33. Une bombe (3) n'a pas de famille : à guidage
    égal, la base n'y distingue pas une arme à sous-munitions (38, CBU-97 guidée) d'une
    bombe unitaire (9, 36) -- `None`, et le moteur garde sa règle des armes de famille
    inconnue. Jamais devinée."""
    if categorie == "1":
        if missile == "1":
            return 7
        if missile == "2":
            return 34
        if missile in ("3", "4", "5", "6"):
            return 8
        return None
    if categorie == "2":
        return 33
    return None


def _ouvrir(chemin: Path):
    if chemin.suffix == ".gz":
        return gzip.open(chemin, "rt", encoding="utf-8", errors="replace", newline="\n")
    return open(chemin, "r", encoding="utf-8", errors="replace", newline="\n")


def _entete(ligne: str) -> list[str]:
    c = ligne.rstrip("\r\n").split("\t")
    if len(c) < 3 or c[0] != "H" or c[1] != "rrlog":
        raise RrlogErreur(LECTURE, "Première ligne : ce n'est pas un rrlog.")
    try:
        version = int(c[2])
    except ValueError:
        raise RrlogErreur(LECTURE, "Première ligne : version illisible.") from None
    if version not in VERSIONS:
        raise RrlogErreur(VERSION, f"Version du journal non prise en charge : {version}.")
    return c


def fait_foi(source: Union[str, Path, "RrlogData"]) -> bool:
    """Addendum 1 (A4) : le `.rrlog` fait foi seul pour sa session -- aucune ligne `Z`,
    quelle que soit sa version (2 à 6 ; une autre est refusée à la lecture). Lot « Un
    vol tiré du journal du serveur DCS est complet » (R1030) : la règle ne demande plus la
    version 4. `source` : un journal déjà lu, ou un chemin (lu en flux jusqu'au premier
    `Z` ; illisible ou d'une autre version -> `False`). La seule règle, pour
    `engine._sources_du_calcul` comme pour `engine._serveur_fait_foi`."""
    if isinstance(source, RrlogData):
        return not source.sommeil
    try:
        with _ouvrir(Path(source)) as f:
            c = f.readline().rstrip("\r\n").split("\t")
            if len(c) < 3 or c[0] != "H" or c[1] != "rrlog" or c[2] not in {str(v) for v in VERSIONS}:
                return False
            return not any(ligne.startswith("Z\t") for ligne in f)
    except (OSError, EOFError, zlib.error):
        return False


def version_du_fichier(source: Union[str, Path]) -> int | None:
    """La version que dit la ligne `H`, ou `None` si le fichier est illisible ou n'est pas
    un `.rrlog`. Ne lit que la première ligne."""
    try:
        with _ouvrir(Path(source)) as f:
            c = f.readline().rstrip("\r\n").split("\t")
    except (OSError, EOFError, zlib.error):
        return None
    if len(c) < 3 or c[0] != "H" or c[1] != "rrlog":
        return None
    try:
        return int(c[2])
    except ValueError:
        return None


_ENTIER = re.compile(r"[0-9]{1,9}")


def partie_de_la_ligne_h(h: list[str]) -> tuple[str | None, int | None]:
    """Lot `rr-v1.2.0+5` : `(enregistrement, partie)` d'une ligne `H` coupée aux tabulations (champs
    10 et 11 du format v5) ; `None` pour un champ absent ou vide, et pour une `partie` qui n'est
    pas un entier. Jamais de refus."""
    enregistrement = _champ(h, 9)
    brut = _champ(h, 10)
    return enregistrement, (int(brut) if brut is not None and _ENTIER.fullmatch(brut) else None)


class SuiviDeTete:
    """Lot `rr-v1.2.0+5` : la tête d'une partie n >= 2 -- les lignes au `t` de la coupe qui reprennent
    l'état (`C`, `M`, `J` `reprise`, `O`, `P`, `D`), avant la première ligne qui n'en est pas une. Le
    `t` de la coupe est celui de la première ligne datée de la tête ; une ligne `J` d'une autre action
    que `reprise`, un autre type de ligne (`E`, `S`, `A`, `Z`, `F`), ou une ligne `O`, `P`, `D` à un
    autre `t` la termine. Une partie 1 (ou sans partie) n'a pas de tête. Partagée par `lire` et
    `pistes.extraire` : une seule définition."""

    def __init__(self, partie: int | None):
        self.actif = partie is not None and partie >= 2
        self.t: float | None = None

    def ligne(self, c: list[str]) -> bool:
        """Vrai si la ligne `c` est de tête ; la première qui ne l'est pas ferme la tête."""
        if not self.actif:
            return False
        genre = c[0]
        if genre in ("C", "M"):
            return True
        if genre in ("J", "O", "P", "D") and (genre != "J" or _champ(c, 3) == "reprise"):
            t = _nombre(_champ(c, 1))
            if t is not None and (self.t is None or t == self.t):
                self.t = t
                return True
        self.actif = False
        return False


@dataclass
class Naissance:
    """Une renaissance lue par `Renaissances` : l'alias `<brut>#<n>`, le `t` de la naissance (nombre et texte
    tel qu'écrit), son joueur (champ 15 de la `E`) et la génération d'avant (`precedent`)."""

    alias: str
    brut: str
    n: int
    t: float | None
    t_texte: str
    joueur: str | None

    @property
    def precedent(self) -> str:
        """L'id de la génération d'avant : l'id brut pour `#2`, `<brut>#<n-1>` ensuite."""
        return self.brut if self.n == 2 else f"{self.brut}#{self.n - 1}"


class Renaissances:
    """Lot « Un objet qui renaît est un autre vol » (`rr-v1.3.0+4`, R1309) : DCS réutilise un identifiant
    d'objet (R1307) -- un autre joueur naît sous l'id d'un objet déjà détruit (`D`), sans ligne `O` ni `P`
    neuves, et tout ce qu'il fait tombe sur le vol du premier. Cette classe pure coupe l'objet en vies : une
    `E` `S_EVENT_BIRTH` (elle seule ; `PLAYER_ENTER_AIRCRAFT` ne coupe jamais) dont l'initiateur a une `D` lue
    depuis sa dernière naissance ouvre la génération suivante, et l'id devient `<id brut>#<n>` (n = 2, 3…) dans
    toutes les lignes qui suivent (`E` : initiateur et cible ; `P`, `A`, `O` : l'id) ; `D`, `J`, `H` et les autres
    restent telles quelles. Chaque ligne passe par `ligne`, juste après le `split`, dans `rrlog.lire` comme dans
    `pistes.extraire` : une seule définition. Ne mute jamais la liste reçue : une ligne réécrite est une copie."""

    def __init__(self) -> None:
        self._morts: set[str] = set()          # ids bruts dont une `D` a été lue depuis leur dernière naissance
        self._generation: dict[str, int] = {}  # id brut -> génération courante (absent : la première)
        self.naissances: list[Naissance] = []  # dans l'ordre du fichier

    def courant(self, brut: str) -> str:
        """L'id sous lequel l'id brut s'écrit maintenant."""
        n = self._generation.get(brut)
        return brut if n is None else f"{brut}#{n}"

    def ligne(self, c: list[str]) -> list[str]:
        """La ligne `c` (coupée aux tabulations), réécrite si elle porte un id qui a renu ; sinon `c` elle-même."""
        genre = c[0]
        if genre == "D":
            # L'id `0` n'est jamais celui d'une vie réelle (`engine._is_real_oid`) : sa `D` ne compte pas.
            if len(c) > 2 and c[2] and c[2] != "0":
                self._morts.add(c[2])
            return c
        if genre == "E":
            if len(c) <= 4:
                return c
            brut = c[4]
            # La naissance exige un initiateur ; la cible d'une `E` sans initiateur est renommée quand même.
            if c[3] == "S_EVENT_BIRTH" and brut and brut in self._morts:
                n = self._generation.get(brut, 1) + 1
                self._generation[brut] = n
                self._morts.discard(brut)
                self.naissances.append(Naissance(
                    alias=f"{brut}#{n}", brut=brut, n=n, t=_nombre(_champ(c, 1)),
                    t_texte=c[1], joueur=_champ(c, 15),
                ))
            init = self.courant(brut)
            cible = self.courant(c[5]) if len(c) > 5 and c[5] else None
            if init == brut and (cible is None or cible == c[5]):
                return c
            c = list(c)
            c[4] = init
            if cible is not None:
                c[5] = cible
            return c
        if genre in ("P", "A", "O") and len(c) > 2:
            courant = self.courant(c[2])
            if courant != c[2]:
                c = list(c)
                c[2] = courant
        return c


def objets_des_renaissances(ren: "Renaissances", objets: dict[str, list[str]], joueurs: list["RrlogJoueur"]) -> None:
    """Lot « Un objet qui renaît est un autre vol » : pour chaque alias de `ren` sans `O` lue sous lui, pose dans
    `objets` une `O` synthétique, copie de celle de la génération d'avant (l'id brut pour `#2`, `<id>#<n-1>`
    ensuite) : `t` de la naissance ; slot (champ 3) = celui de la dernière `J` `slot` du joueur né à `t` <= la
    naissance (vide sans elle) ; type (5), unité (6) et groupe (9) vides ; joueur (10) = celui de la naissance ;
    catégorie, coalition et pays copiés. Une génération d'avant sans `O` (un décor) : pas d'`O` synthétique.
    Une `O` neuve lue sous l'alias fait foi."""
    for nai in ren.naissances:
        if nai.alias in objets:
            continue
        avant = objets.get(nai.precedent)
        if avant is None:
            continue
        slot = ""
        if nai.joueur and nai.t is not None:
            derniere = None
            for j in joueurs:
                if (j.action == "slot" and j.nom == nai.joueur and j.t is not None and j.t <= nai.t
                        and (derniere is None or j.t >= derniere.t)):
                    derniere = j
            slot = (derniere.slot if derniere is not None else None) or ""
        o = list(avant) + [""] * (11 - len(avant))
        o[1], o[2], o[3] = nai.t_texte, nai.alias, slot
        o[5], o[6], o[9], o[10] = "", "", "", nai.joueur or ""
        objets[nai.alias] = o


def maxima_des_renaissances(
    ren: "Renaissances", maxima: dict[str, tuple[float | None, float | None]], lignes_e: list[list[str]],
) -> None:
    """Lot « Un objet qui renaît est un autre vol » : pour chaque alias de `ren` qui n'a AUCUNE ligne `P` sous
    lui (absent de `maxima`), `maxima[alias]` = (le max des altitudes lisibles de ses `E` -- le champ 11 quand il
    en est l'initiateur, le champ 14 quand il en est la cible --, `None`) ; aucune altitude lisible : pas
    d'entrée. Un alias qui a des `P` garde son max de `P`."""
    for nai in ren.naissances:
        if nai.alias in maxima:
            continue
        altitudes: list[float] = []
        for c in lignes_e:
            if _champ(c, 4) == nai.alias:
                a = _nombre(_champ(c, 11))
                if a is not None:
                    altitudes.append(a)
            if _champ(c, 5) == nai.alias:
                a = _nombre(_champ(c, 14))
                if a is not None:
                    altitudes.append(a)
        if altitudes:
            maxima[nai.alias] = (max(altitudes), None)


def _apercu(source: Union[str, Path]) -> tuple[bool, str | None, bool]:
    """Lot `rr-v1.2.0+5` : `(lisible, enregistrement, endormi)` d'un fichier -- lu en flux jusqu'au
    premier `Z`. `lisible` faux : illisible ou d'une version non prise en charge (comme `fait_foi`)."""
    try:
        with _ouvrir(Path(source)) as f:
            c = f.readline().rstrip("\r\n").split("\t")
            if len(c) < 3 or c[0] != "H" or c[1] != "rrlog" or c[2] not in {str(v) for v in VERSIONS}:
                return False, None, False
            enregistrement = partie_de_la_ligne_h(c)[0]
            return True, enregistrement, any(ligne.startswith("Z\t") for ligne in f)
    except (OSError, EOFError, zlib.error):
        return False, None, False


def fait_foi_des_parties(lus: list["RrlogData"]) -> list[bool]:
    """Lot `rr-v1.2.0+5` : pour chaque journal de `lus`, vrai s'il fait foi **avec** ses parties : ni lui
    ni aucun journal du même `enregistrement` n'a de ligne `Z` -- les parties d'un enregistrement
    font foi ensemble, aucune n'est écartée seule. Un journal sans `enregistrement` se juge seul
    (`fait_foi`). Pure."""
    endormis = {lu.enregistrement for lu in lus if lu.enregistrement is not None and lu.sommeil}
    return [
        not lu.sommeil and (lu.enregistrement is None or lu.enregistrement not in endormis)
        for lu in lus
    ]


def fait_foi_des_fichiers(chemins: list[Union[str, Path]]) -> bool:
    """Lot `rr-v1.2.0+5` : au moins un des fichiers fait foi (`fait_foi_des_parties`, sur les chemins :
    l'en-tête et la présence d'un `Z`). Un fichier illisible ne fait pas foi et n'endort pas les autres.
    Remplace le `any(fait_foi(chemin))` d'avant pour `engine._serveur_fait_foi`."""
    apercus = [_apercu(chemin) for chemin in chemins]
    endormis = {enr for ok, enr, endormi in apercus if ok and enr is not None and endormi}
    return any(
        ok and not endormi and (enr is None or enr not in endormis) for ok, enr, endormi in apercus
    )


def lire(source: Union[str, Path]) -> RrlogData:
    """Lit un `.rrlog` (`.gz` : décompressé au fil de la lecture). Lève `RrlogErreur`."""
    try:
        with _ouvrir(Path(source)) as f:
            premiere = f.readline()
            if not premiere:
                raise RrlogErreur(LECTURE, "Fichier vide : ligne H absente.")
            h = _entete(premiere)
            enregistrement, partie = partie_de_la_ligne_h(h)
            tete = SuiviDeTete(partie)
            ren = Renaissances()
            tete_vies: list[list[str]] = []       # les `O` de tête qui ouvrent une vie
            objets: dict[str, list[str]] = {}
            dernier_p: dict[str, list[str]] = {}
            maxima: dict[str, tuple[float | None, float | None]] = {}
            agl_max: dict[str, float] = {}
            balises_piste: list[tuple[float, str, str | None]] = []
            balises: set[str] = set()             # lot `rr-v1.3.0+17` : les ids des balises de piste du décor
            lignes_a: dict[str, list[tuple[float, str, float | None, str]]] = {}
            evenements: list[list[str]] = []
            joueurs: list[RrlogJoueur] = []
            fin_de_mission = False
            sommeil = False
            t_sommeil: float | None = None
            meteo: dict | None = None
            meteo_lue = False
            fin_raison: str | None = None
            fin_cause: str | None = None
            for ligne in f:
                # Lot « Un objet qui renaît est un autre vol » : chaque ligne passe d'abord par `Renaissances`.
                c = ren.ligne(ligne.rstrip("\r\n").split("\t"))
                genre = c[0]
                # Lot `rr-v1.2.0+5` : la tête d'une partie n >= 2 -- une `O` d'avion ou d'hélicoptère
                # dont le champ joueur (10) est rempli ouvre une vie, sans évènement (`_construire`).
                if tete.ligne(c) and genre == "O" and _champ(c, 4) in ("avion", "helico") and _champ(c, 10):
                    tete_vies.append(c)
                if genre == "E":
                    evenements.append(c)
                elif genre == "P":
                    if len(c) > 2:
                        dernier_p[c[2]] = c
                        # Lot `rr-v1.1.0+25` : le max de l'altitude (champ 5) et de la vitesse
                        # (champ 7), en flux ; un champ illisible n'y entre pas.
                        alt, vit = _nombre(_champ(c, 5)), _nombre(_champ(c, 7))
                        a0, v0 = maxima.get(c[2], (None, None))
                        maxima[c[2]] = (
                            alt if a0 is None or (alt is not None and alt > a0) else a0,
                            vit if v0 is None or (vit is not None and vit > v0) else v0,
                        )
                        # Lot `rr-v1.3.0+16` : le max de l'`agl` (champ 8, v6) ; vide ou absent (v2 à v5), rien.
                        agl = _nombre(_champ(c, 8))
                        if agl is not None:
                            agl_max[c[2]] = max(agl_max.get(c[2], agl), agl)
                elif genre == "A":
                    # Lot `rr-v1.1.0+32` : une ligne `A` (`A t id évènement carburant emport`) ;
                    # moins de 4 champs ou un `t` illisible, elle n'entre pas.
                    if len(c) >= 4:
                        t_a = _nombre(_champ(c, 1))
                        if t_a is not None:
                            lignes_a.setdefault(c[2], []).append(
                                (t_a, c[3], _nombre(_champ(c, 4)), c[5] if len(c) > 5 else "")
                            )
                elif genre == "O":
                    # Lot `rr-v1.1.0+24` (R1074) : une `O` `decor` (v5) n'entre pas -- l'objet
                    # reste une cible sans `O` (A1), comme en v4. Lot `rr-v1.3.0+17` (R1424) : sauf
                    # un bâtiment (installations, bâtiments) ; une balise de piste va à `balises`.
                    if len(c) > 2 and c[2] not in objets:
                        if _champ(c, 4) != "decor":
                            objets[c[2]] = c
                        else:
                            classe = decor.classer(_champ(c, 5))
                            if classe in (decor.INSTALLATIONS, decor.BATIMENTS):
                                objets[c[2]] = c
                            elif classe == decor.BALISE:
                                balises.add(c[2])
                elif genre == "J":
                    slot = _champ(c, 8)
                    joueurs.append(RrlogJoueur(
                        t=_nombre(_champ(c, 1)), action=_champ(c, 3), nom=_champ(c, 5),
                        ucid=_champ(c, 6), cote=_champ(c, 7), slot=slot,
                        siege_equipage=bool(slot and _SIEGE.search(slot)),
                    ))
                elif genre == "M":
                    # Lot `rr-v1.1.0+33` : la première ligne `M` seule donne la météo ; les
                    # suivantes sont ignorées.
                    if not meteo_lue:
                        meteo = meteo_m(c)
                        meteo_lue = True
                elif genre == "F":
                    fin_de_mission = True
                    # Lot `rr-v1.2.0+5` : la raison (champ 4) et la cause (champ 6, v5 seulement).
                    fin_raison, fin_cause = _champ(c, 3), _champ(c, 5)
                elif genre == "Z":
                    # Lot « Un vol tiré du journal du serveur DCS est complet » : le `t` de la
                    # première ligne `Z` ; illisible -> `-math.inf` (aucun vol complet).
                    if not sommeil:
                        t = _nombre(_champ(c, 2))
                        t_sommeil = t if t is not None else -math.inf
                    sommeil = True
    except RrlogErreur:
        raise
    except (OSError, EOFError, zlib.error) as exc:
        raise RrlogErreur(LECTURE, f"Fichier illisible : {exc}") from None

    # Lot « Un objet qui renaît est un autre vol » : la `O` et le max d'altitude des vies suivantes.
    objets_des_renaissances(ren, objets, joueurs)
    maxima_des_renaissances(ren, maxima, evenements)
    version = int(h[2])
    donnees = RrlogData(
        header=DebriefHeader(
            mission_file_path=_champ(h, 4),
            callsign_header_unreliable=None,
            mission_file_mark=None,
            mission_time=None,
        ),
        events=[],
        graveyard=[],
        version=version,
        agent=_champ(h, 3),
        mission=_champ(h, 4),
        theatre=_champ(h, 5),
        date_mission=_champ(h, 6),
        heure_depart_s=_nombre(_champ(h, 7)),
        depart_reel=_date(_champ(h, 8)),
        joueurs=joueurs,
        fin_de_mission=fin_de_mission,
        sommeil=sommeil,
        t_sommeil=t_sommeil,
        maxima=maxima,
        agl_max=agl_max,
        balises_piste=balises_piste,
        lignes_a=lignes_a,
        meteo=meteo,
        enregistrement=enregistrement,
        partie=partie,
        fin_raison=fin_raison,
        fin_cause=fin_cause,
    )
    if donnees.depart_reel is not None:
        donnees.header.mission_file_mark = int(donnees.depart_reel.timestamp())
    _construire(donnees, evenements, objets, dernier_p, joueurs, tete_vies, balises)
    return donnees


def _emport_ligne(emport: str) -> tuple[dict[str, int], int, list[str]]:
    """Lot `rr-v1.1.0+32` : l'emport brut d'une ligne `A` (`clé=nombre;…`) en `(armes, canon,
    ordre)` -- les nombres par nom d'arme canonique, le total du canon, les noms dans l'ordre
    de leur première apparition. Un élément sans `=` ou au nombre non entier est ignoré ; une
    clé `weapons.shells.` ou `supply.shells.` est le canon ; sinon on garde ce qui suit le
    deuxième point d'une clé `weapons.…`, puis `lexique.canon_arme`."""
    armes: dict[str, int] = {}
    ordre: list[str] = []
    canon = 0
    for element in (emport or "").split(";"):
        if not element or "=" not in element:
            continue
        cle, _, nombre = element.rpartition("=")
        try:
            n = int(nombre)
        except ValueError:
            continue
        if cle.startswith(("weapons.shells.", "supply.shells.")):
            canon += n
            continue
        if cle.startswith("weapons.") and cle.count(".") >= 2:
            cle = cle.split(".", 2)[2]
        nom = lexique.canon_arme(cle)
        if nom not in armes:
            ordre.append(nom)
        armes[nom] = armes.get(nom, 0) + n
    return armes, canon, ordre


def bilan_a(lignes: list[tuple[float, str, float | None, str]]) -> dict | None:
    """Lot `rr-v1.1.0+32` : le bilan d'un objet d'après ses lignes `A` (`RrlogData.lignes_a`).
    Un `decollage` ouvre une sortie (un second avant toute fin remplace l'ouverture) ; le
    premier `atterrissage` ou `fin` qui suit la ferme ; une sortie sans fin n'est pas comptée.
    Lot `rr-v1.1.0+35` (R1118) : un `atterrissage` suivi d'un `decollage` à moins de
    `SAUT_SEUIL_S` au sol est un saut, comme au Journal du vol -- la sortie continue, et le
    temps au sol ne compte pas en l'air.
    Aucune sortie fermée -> `None`. Sinon `{"temps_vol_s", "sorties", "carburant", "emport",
    "canon"}` : le temps en l'air, le nombre de sorties, le carburant consommé, en part du
    carburant au décollage des sorties lues (de 0 à 1 ; lot `rr-v1.3.0+6`, R1362 : avant, en fraction du
    plein interne, qui passait 1 avec des bidons), puis par arme `emportees` (le décollage de la première
    sortie, plus le réarmement entre deux sorties), `tirees` (décollage moins fin, par sortie)
    et `ramenees` (la fin de la dernière sortie) ; `canon` de même, `None` sans obus."""
    fermees: list[tuple[tuple, tuple]] = []
    ouverte = None
    for ligne in lignes:
        evenement = ligne[1]
        if evenement == "decollage":
            ouverte = ligne
        elif evenement in ("atterrissage", "fin") and ouverte is not None:
            fermees.append((ouverte, ligne))
            ouverte = None
    if not fermees:
        return None
    sorties: list[tuple[tuple, tuple]] = [fermees[0]]
    au_sol = 0.0
    for dec, fin in fermees[1:]:
        precedente_dec, precedente_fin = sorties[-1]
        sol = dec[0] - precedente_fin[0]
        if precedente_fin[1] == "atterrissage" and sol < SAUT_SEUIL_S:
            sorties[-1] = (precedente_dec, fin)
            au_sol += sol
        else:
            sorties.append((dec, fin))
    temps = round(sum(fin[0] - dec[0] for dec, fin in sorties) - au_sol, 1)
    # Lot `rr-v1.3.0+6` : le consommé se rapporte au carburant au décollage des sorties lues
    # (la somme des `max(0, décollage - fin)` sur celle des décollages), arrondi après la division.
    lisibles = [(dec[2], fin[2]) for dec, fin in sorties if dec[2] is not None and fin[2] is not None]
    au_decollage = sum(d for d, _ in lisibles)
    carburant = round(sum(max(0.0, d - f) for d, f in lisibles) / au_decollage, 3) if au_decollage > 0 else 0.0
    ordre: list[str] = []
    emportees: dict[str, int] = {}
    tirees: dict[str, int] = {}
    precedente: tuple[dict[str, int], int] | None = None
    canon_emportes = canon_tires = 0
    for dec, fin in sorties:
        armes_d, canon_d, ordre_d = _emport_ligne(dec[3])
        armes_f, canon_f, ordre_f = _emport_ligne(fin[3])
        for nom in ordre_d + ordre_f:
            if nom not in ordre:
                ordre.append(nom)
        for nom in set(armes_d) | set(armes_f):
            tirees[nom] = tirees.get(nom, 0) + max(0, armes_d.get(nom, 0) - armes_f.get(nom, 0))
            emportees[nom] = emportees.get(nom, 0) + (
                armes_d.get(nom, 0) if precedente is None
                else max(0, armes_d.get(nom, 0) - precedente[0].get(nom, 0))
            )
        canon_tires += max(0, canon_d - canon_f)
        canon_emportes += canon_d if precedente is None else max(0, canon_d - precedente[1])
        precedente = (armes_f, canon_f)
    ramenees = precedente[0]
    return {
        "temps_vol_s": temps,
        "sorties": len(sorties),
        "carburant": carburant,
        "emport": [
            {"arme": nom, "emportees": emportees.get(nom, 0), "tirees": tirees.get(nom, 0),
             "ramenees": ramenees.get(nom, 0)}
            for nom in ordre
        ],
        "canon": (
            {"emportes": canon_emportes, "tires": canon_tires, "ramenes": precedente[1]}
            if canon_emportes or precedente[1] else None
        ),
    }


def meteo_m(champs: list[str]) -> dict | None:
    """Lot `rr-v1.1.0+33` : la météo de la mission d'après une ligne `M` coupée aux tabulations
    (`champs[0] == "M"`), complétée de `""` jusqu'à 20 éléments. Les valeurs restent celles de
    DCS (vent en m/s, QNH en mmHg, distances en m) ; seule la direction du vent est retournée :
    DCS donne celle vers laquelle il souffle, on rend celle d'où il vient. Les vents en altitude
    (champs 3 à 6) et l'épaisseur des nuages (10) ne sont pas lus. Tous les champs 1 à 19 vides :
    `None`. Un champ illisible donne `None` ; la direction et la vitesse du vent tombent ensemble.
    Lot `rr-v1.1.0+35` : un champ d'espaces seuls est vide ; une ligne dont rien ne se lit donne
    `None`, comme une ligne vide."""
    c = [x.strip() for x in champs] + [""] * (20 - len(champs))
    if all(x == "" for x in c[1:20]):
        return None
    direction, vitesse = _nombre(c[1]), _nombre(c[2])
    densite = _nombre(c[11])
    vent = direction is not None and vitesse is not None
    meteo = {
        "vent_dir": int(round(direction + 180)) % 360 if vent else None,
        "vent_ms": vitesse if vent else None,
        "temp_c": _nombre(c[7]),
        "qnh_mmhg": _nombre(c[8]),
        "nuages_preset": c[12] or None,
        "nuages_base_m": _nombre(c[9]),
        "nuages_densite": int(densite) if densite is not None else None,
        "visibilite_m": _nombre(c[13]),
        "brouillard": (
            {"visibilite_m": _nombre(c[15]), "epaisseur_m": _nombre(c[16])} if c[14] == "1" else None
        ),
        "poussiere": {"densite": _nombre(c[18])} if c[17] == "1" else None,
        "turbulence_ms": _nombre(c[19]),
    }
    return None if all(v is None for v in meteo.values()) else meteo


def _sieges(joueurs: list[RrlogJoueur]) -> dict[str, list[tuple[float, bool]]]:
    """Par nom de joueur : `(t, siège d'équipage ?)` de chacune de ses lignes `J`, par t."""
    par_nom: dict[str, list[tuple[float, bool]]] = {}
    for j in sorted(joueurs, key=lambda j: j.t if j.t is not None else 0.0):
        if j.nom:
            par_nom.setdefault(j.nom, []).append((j.t or 0.0, j.siege_equipage))
    return par_nom


def _construire(donnees: RrlogData, lignes_e, objets, dernier_p, joueurs, tete_vies=(), balises=frozenset()) -> None:
    sieges = _sieges(joueurs)

    def pilote(nom: str | None, t: float) -> str | None:
        # Un joueur dont la dernière ligne `J` (à t) le met dans un siège d'équipage n'est
        # jamais le pilote : son nom n'est pas retenu.
        if not nom:
            return None
        dernier = None
        for tj, siege in sieges.get(nom, ()):
            if tj > t:
                break
            dernier = siege
        return None if dernier else nom

    def objet(oid: str | None) -> list[str]:
        return objets.get(oid or "", [])

    evenements: list[DebriefEvent] = []
    index = 0

    def ajouter(t, type_, init, cible, *, pilote_i=None, pilote_c=None, arme=None,
                event_id=None, lie=None, slot=None, raw=None, ligne=None) -> None:
        nonlocal index
        index += 1
        oi, oc = objet(init), objet(cible)
        # Lot « Le moteur des pistes et des positions » (R4) : les positions de la ligne `E`
        # (`c[9]` à `c[14]`) ; sans ligne `E` (le `mission start`), aucune.
        pos = [_nombre(_champ(ligne, i)) for i in range(9, 15)] if ligne is not None else [None] * 6
        evenements.append(DebriefEvent(
            index=index, t=t, type=type_,
            initiator_object_id=init, initiator_pilot_name=pilote_i,
            initiator_unit_type=_champ(oi, 5), initiator_mission_id=_champ(oi, 3),
            initiator_coalition=_champ(oi, 7),
            target_object_id=cible, target_pilot_name=pilote_c,
            target_unit_type=_champ(oc, 5), weapon=arme,
            event_id=event_id, linked_event_id=lie,
            target_slot=slot, target_mission_id=_champ(oi, 3) if slot is not None else None,
            target_coalition=_champ(oc, 7),
            raw=raw or {},
            initiator_x=pos[0], initiator_y=pos[1], initiator_alt=pos[2],
            target_x=pos[3], target_y=pos[4], target_alt=pos[5],
        ))

    # L'horloge de la mission : un `mission start` à t = 0, `ta` = l'heure de départ.
    if donnees.heure_depart_s is not None:
        ajouter(0.0, "mission start", None, None,
                raw={"ta": repr(donnees.heure_depart_s), "t": "0"})

    tir_par_arme: dict[str, str] = {}      # id_ de l'arme -> event_id du `shot`
    restants: dict[str, int] = {}          # initiateur -> obus au dernier relevé
    vie_ouverte: dict[str, RrlogVie] = {}  # unité -> sa vie en cours
    vies: list[RrlogVie] = []
    dernier_t: dict[str, float] = {}       # unité -> son dernier t vu (E)
    morts: dict[str, list[list[str]]] = {}

    # Lot `rr-v1.2.0+5` : la tête d'une partie n >= 2 -- une `O` d'avion ou d'hélicoptère à joueur
    # ouvre une vie au `t` de la coupe (même `object_id`), sans évènement : le joueur y était déjà.
    # Elle se ferme par les règles d'aujourd'hui (un `E` de fin, ou le dernier `t` de l'unité).
    for o in tete_vies:
        t_coupe, oid = _nombre(_champ(o, 1)), o[2] if len(o) > 2 else None
        joueur = pilote(_champ(o, 10), t_coupe) if t_coupe is not None else None
        if oid and joueur and oid not in vie_ouverte:
            vie = RrlogVie(object_id=oid, nom=joueur, debut=t_coupe, fin=t_coupe, slot=_champ(o, 3))
            vie_ouverte[oid] = vie
            vies.append(vie)

    for rang, c in enumerate(lignes_e, start=1):
        t = _nombre(_champ(c, 1))
        if t is None:
            continue
        nom = _champ(c, 3) or ""
        init, cible, arme_id = _champ(c, 4), _champ(c, 5), _champ(c, 6)
        for oid in (init, cible):
            if oid:
                dernier_t[oid] = max(dernier_t.get(oid, t), t)
        # Lot `rr-v1.3.0+17` (R1430) : un kill d'une balise de piste, avec initiateur, est une
        # touche de piste (`balises_piste`) ; ni évènement ni cimetière.
        if nom == "S_EVENT_KILL" and cible in balises and init:
            donnees.balises_piste.append((t, init, _champ(c, 7)))
            continue
        # Addendum 1 (A1) : le décor (aucune ligne `O`) ne fait ni évènement ni cimetière.
        if nom in MORTS and init not in objets:
            continue
        if nom in A_CIBLE and cible not in objets:
            continue
        if nom in MORTS and init:
            morts.setdefault(init, []).append(c)

        if nom in NAISSANCES:
            joueur = pilote(_champ(c, 15), t)
            if init and joueur:
                o = objet(init)
                ajouter(t, "under control", init, None, pilote_i=joueur,
                        event_id=str(rang), slot=_champ(o, 6) or "",
                        raw={"t": c[1]}, ligne=c)
                if init not in vie_ouverte:
                    vie = RrlogVie(object_id=init, nom=joueur, debut=t, fin=t, slot=_champ(o, 3))
                    vie_ouverte[init] = vie
                    vies.append(vie)
            continue
        if nom in FINS and init in vie_ouverte:
            vie_ouverte.pop(init).fin = t
        type_ = TYPES.get(nom)
        if type_ is None:
            continue

        raw: dict[str, str] = {"t": c[1]}
        lieu = _champ(c, 8)
        if lieu:
            raw["place"] = lieu
        o_arme = objet(arme_id)
        if _champ(o_arme, 4) == "arme":
            famille = famille_arme(_champ(o_arme, 11), _champ(o_arme, 12))
            if famille is not None:
                raw["weapon_type"] = str(famille << 8)
        lie = None
        if type_ == "shot" and arme_id:
            tir_par_arme.setdefault(arme_id, str(rang))
        elif type_ == "hit" and arme_id:
            lie = tir_par_arme.get(arme_id)
        elif type_ in ("start shooting", "end shooting") and init:
            reste = _nombre(_champ(c, 17))
            if type_ == "end shooting" and reste is not None and init in restants:
                raw["ammo_consumption"] = str(max(0, restants[init] - int(reste)))
            if reste is not None:
                restants[init] = int(reste)
        ajouter(t, type_, init, cible,
                pilote_i=pilote(_champ(c, 15), t), pilote_c=pilote(_champ(c, 16), t),
                arme=_champ(c, 7), event_id=str(rang), lie=lie, raw=raw, ligne=c)

    # Une vie jamais fermée finit au dernier t de son unité.
    for oid, vie in vie_ouverte.items():
        vie.fin = max(vie.debut, dernier_t.get(oid, vie.debut))
    _equipages(vies, joueurs)
    donnees.vies = vies
    donnees.events = evenements
    donnees.graveyard = _cimetiere(morts, objets, dernier_p)


_SIEGE_N = re.compile(r"^(.*)_(\d+)$")


def _equipages(vies: list[RrlogVie], joueurs: list[RrlogJoueur]) -> None:
    """Lot « Le vol multiplace » (R4) : pose l'équipage de chaque vie. Une ligne `J` qui met
    un joueur au slot `S_<n>` (un siège d'équipage, `_SIEGE`) le met au siège `n` de la vie de
    slot `S` ouverte à son `t` -- à défaut, la première qui s'ouvre après, avant la ligne `J`
    suivante du joueur ; sa fenêtre court de cette ligne à la ligne `J` suivante du joueur
    (un autre slot, une déconnexion), au plus la vie. Plusieurs lignes du même joueur sur la
    même vie se réunissent. Pure (n'écrit que `RrlogVie.equipage`).
    Addendum 1 (A3) : une ligne d'action `reprise` (en tête d'une partie d'un enregistrement
    coupé) vaut présence au siège qu'elle nomme à partir de son `t` ; elle ne ferme aucune
    fenêtre -- la fenêtre court jusqu'à la ligne suivante du joueur qui n'est pas une
    `reprise` -- et une `reprise` au slot du pilote ne change rien à l'équipage."""
    par_slot: dict[str, list[RrlogVie]] = {}
    for vie in vies:
        if vie.slot:
            par_slot.setdefault(vie.slot, []).append(vie)
    par_nom: dict[str, list[RrlogJoueur]] = {}
    for j in joueurs:
        if j.nom and j.t is not None:
            par_nom.setdefault(j.nom, []).append(j)
    for nom, lignes in par_nom.items():
        lignes.sort(key=lambda j: j.t)
        for i, j in enumerate(lignes):
            m = _SIEGE_N.match(j.slot or "") if j.siege_equipage else None
            if m is None:
                continue
            base, siege = m.group(1), int(m.group(2))
            jusqu_a = next((x.t for x in lignes[i + 1:] if x.action != "reprise"), math.inf)
            candidates = par_slot.get(base, [])
            vie = next((v for v in candidates if v.debut <= j.t <= v.fin), None)
            if vie is None:
                vie = next(
                    (v for v in sorted(candidates, key=lambda v: v.debut) if j.t <= v.debut < jusqu_a),
                    None,
                )
            if vie is None:
                continue
            debut, fin = max(j.t, vie.debut), min(jusqu_a, vie.fin)
            if fin < debut:
                continue
            deja = next((e for e in vie.equipage if e.nom == nom), None)
            if deja is not None:
                deja.debut, deja.fin = min(deja.debut, debut), max(deja.fin, fin)
                continue
            vie.equipage.append(RrlogEquipier(nom=nom, ucid=j.ucid, siege=siege, debut=debut, fin=fin))
    for vie in vies:
        vie.equipage.sort(key=lambda e: (e.siege, e.debut, e.nom))


def _cimetiere(morts, objets, dernier_p) -> list[DebriefGraveyardEntry]:
    """Une entrée par objet mort, perdu ou écrasé (hors armes) : la position du premier de
    ses `E` de mort qui en porte une ; à défaut, son dernier `P` (cap en radians, comme le
    `debrief.log`). Sans position : pas d'entrée."""
    entrees: list[DebriefGraveyardEntry] = []
    for oid, lignes in morts.items():
        o = objets.get(oid, [])
        if _champ(o, 4) == "arme":
            continue
        x = y = alt = cap = None
        for c in lignes:
            x, y = _nombre(_champ(c, 9)), _nombre(_champ(c, 10))
            if x is not None and y is not None:
                alt = _nombre(_champ(c, 11))
                break
        else:
            p = dernier_p.get(oid)
            if p is None:
                continue
            x, y, alt = _nombre(_champ(p, 3)), _nombre(_champ(p, 4)), _nombre(_champ(p, 5))
            degres = _nombre(_champ(p, 6))
            cap = math.radians(degres) if degres is not None else None
            if x is None or y is None:
                continue
        entrees.append(DebriefGraveyardEntry(
            index=len(entrees) + 1, unit_type=_champ(o, 5),
            coalition=_CAMPS.get(_champ(o, 7) or ""), x=x, y=y, alt=alt, heading=cap,
        ))
    return entrees
