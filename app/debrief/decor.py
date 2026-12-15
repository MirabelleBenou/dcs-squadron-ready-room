"""Lot « Les bâtiments détruits comptent, en deux catégories, et le balisage de piste fait une
touche de piste » (`rr-v1.3.0+17`, R1424, R1426, R1430) -- le classement des objets du décor
(les `O` de catégorie `decor` du `.rrlog` v5 et v6).

Un module pur : un type DCS en entrée, une classe en sortie, aucune lecture de fichier.

- `INSTALLATIONS` : les éléments d'un aéroport (hangars, tour, entrepôts, antennes) ;
- `BATIMENTS` : les autres bâtiments (immeubles, maisons, entrepôts, bunkers, réservoirs...) ;
- `BALISE` : le balisage de piste -- il ne se trace pas balise par balise, le lecteur en fait une
  touche de piste par passe (`rrlog.RrlogData.balises_piste`) ;
- `None` : tout le reste (arbres, murs, clôtures, petits objets, éclairages), qui ne compte pas.

Le module fait partie de l'empreinte du moteur (`revision._MODULES`) : changer une règle de
classement change ce qui compte comme victoire, donc les statistiques stockées.
"""
from __future__ import annotations

import re

INSTALLATIONS = "Installations aéroportuaires"
BATIMENTS = "Bâtiments"
BALISE = "balise"

_BALISE = re.compile(r"^RUNWAY_")
_ECLAIRAGE = re.compile(r"LIGHT|LAMP")
_INSTALLATION = re.compile(r"^(AIRBASE_|AIRFIELDS?_|HANGAR_)")
_BATIMENT = re.compile(
    r"BUILDING|HOUSE|HANGAR|INDUSTRIAL|COMM?ERCIAL|FACTORY|BARRACK|BUNKER|CHURCH|MOSQUE|SCHOOL"
    r"|HOSPITAL|HOTEL|OFFICE|GARAGE|_TANK_"
)


def classer(type_dcs: str | None) -> str | None:
    """La classe d'un type d'objet du décor : `BALISE`, `INSTALLATIONS`, `BATIMENTS` ou `None`.
    Les règles passent dans cet ordre, sur le type en majuscules ; la première qui s'applique gagne."""
    if not type_dcs:
        return None
    t = type_dcs.upper()
    if _BALISE.search(t):
        return BALISE
    if _ECLAIRAGE.search(t):
        return None
    if _INSTALLATION.search(t):
        return INSTALLATIONS
    if _BATIMENT.search(t):
        return BATIMENTS
    return None
