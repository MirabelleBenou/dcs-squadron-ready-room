"""Lot « La route prévue » (`rr-v2.0.1+17`) -- la route qu'un pilote a préparée dans Mission Plan, face à la
trajectoire volée.

Module PUR, comme `rrlog.py` et `pistes.py` : ni base, ni réseau. Il n'entre pas dans l'empreinte du moteur
(`revision._MODULES`) : rien ne se recalcule.

- `lire_travail` : les routes d'un fichier de travail partagé, et rien d'autre du travail ;
- `lire_paquet` : les routes d'un paquet de vol remis, et rien d'autre du paquet ;
- `remplacer` : pour un même vol, le dépôt le plus récent ;
- `heures` : l'heure prévue et le temps écoulé à chaque point (le calcul de Mission Plan, porté en Python) ;
- `passages` : quand, et à quelle distance, la trace d'un vol est passée à chaque point ;
- `ecarts` : l'avance ou le retard à chaque point ;
- `groupes_du_rrlog` : le groupe DCS de chaque avion ou hélicoptère de joueur ;
- `grouper_copies` et `choisir` : la route d'un vol.
"""
from __future__ import annotations

import json
import logging
import math
import re
import unicodedata
from bisect import bisect_left, bisect_right
from collections import defaultdict
from pathlib import Path
from typing import Union

from app.debrief import carte, rrlog

logger = logging.getLogger(__name__)

# --- Les bornes d'un travail lu -------------------------------------------------------------

POINTS_MIN, POINTS_MAX = 2, 30
ROUTES_MAX = 60
NOM_ROUTE_MAX = 80      # le nom d'un vol ou d'une route
NOM_POINT_MAX = 40
TYPE_MAX = 40
TYPES_MAX = 8
IDENTIFIANT_MAX = 64    # `rid`, `fcId`
VITESSE_DEFAUT = 220


def _nombre(v) -> float | None:
    """Un nombre fini ; un booléen n'en est pas un."""
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    try:
        x = float(v)
    except OverflowError:
        return None
    return x if math.isfinite(x) else None


def _texte(v, maximum: int) -> str:
    """Un nom : les caractères de contrôle (et les demi-codets isolés, que ni JSON ni la base n'écrivent) deviennent
    des espaces, les espaces de bord tombent, puis la coupe. Autre chose qu'une chaîne : vide."""
    if not isinstance(v, str):
        return ""
    propre = "".join(" " if unicodedata.category(c) in ("Cc", "Cs") else c for c in v).strip()
    return propre[:maximum].rstrip()


def _identifiant(v) -> str | None:
    """Un `rid` ou un `fcId` : une chaîne de 1 à 64 caractères, sans caractère de contrôle ; sinon `None`."""
    if not isinstance(v, str) or not 0 < len(v) <= IDENTIFIANT_MAX:
        return None
    if any(unicodedata.category(c) in ("Cc", "Cs") for c in v):
        return None
    return v


def _refuser_constante(nom: str):
    raise ValueError(f"constante hors JSON : {nom}")   # `NaN`, `Infinity` : Mission Plan ne les écrit pas


def _decoder(source):
    """Le JSON de `source`, ou `None` s'il ne se décode pas."""
    try:
        return json.loads(source, parse_constant=_refuser_constante)
    except (ValueError, RecursionError):
        return None


def _liste(objet, cle: str) -> list:
    v = objet.get(cle) if isinstance(objet, dict) else None
    return v if isinstance(v, list) else []


# --- Lire un travail ------------------------------------------------------------------------


def _points_d_une_route(route: dict) -> list[dict] | None:
    """Les points d'une route entière, tels quels ; `None` si elle est à écarter (une route entière ou rien)."""
    points = _liste(route, "points")
    if not POINTS_MIN <= len(points) <= POINTS_MAX:
        return None
    for p in points:
        if not isinstance(p, dict):
            return None
        lat, lon = _nombre(p.get("lat")), _nombre(p.get("lon"))
        if lat is None or lon is None or not -90 <= lat <= 90 or not -180 <= lon <= 180:
            return None
    return points


def _theatre_d_une_route(route: dict, theatre_du_travail) -> str | None:
    """Le théâtre connu d'une route : le sien, sinon celui du travail ; `None` sans projection."""
    nom = route.get("theatre")
    if not isinstance(nom, str) or not nom:
        nom = theatre_du_travail
    return carte.theatre_connu(nom) if isinstance(nom, str) else None


def _types_d_un_vol(vol: dict) -> list[str]:
    types: list[str] = []
    for unite in _liste(vol, "units"):
        t = _texte(unite.get("type"), TYPE_MAX) if isinstance(unite, dict) else ""
        if t and t not in types:
            types.append(t)
            if len(types) == TYPES_MAX:
                break
    return types


def _fini(v: float | None) -> float | None:
    return v if v is not None and math.isfinite(v) else None


def lire_travail(octets: bytes) -> list[dict]:
    """Les routes d'un fichier de travail de Mission Plan, au plus 60, les routes de vol d'abord (dans l'ordre des
    vols), puis les routes sans vol (dans l'ordre des routes). Chacune : `cle` (`v:<fcId>` ou `r:<rid>`, que
    l'appelant préfixe de l'`id` du dépôt), `vol`, `types`, `route`, `theatre`, `points` (`nom`, `lat`, `lon`,
    `alt`, `ref`, `t`, `ecoule` -- non arrondis). Tout ce qui manque ou n'est pas du bon type est écarté sans
    erreur ; au pire la liste est vide."""
    travail = _decoder(octets)
    if travail is None:
        logger.warning("Route prévue : un travail partagé ne se décode pas")
        return []
    cles = travail.get("keys") if isinstance(travail, dict) else None
    if not isinstance(cles, dict):
        return []
    lues = {}
    for nom in ("flight_set_v1", "route_set_v1", "route_state_v1"):
        brut = cles.get(nom)
        objet = _decoder(brut) if isinstance(brut, str) else None
        lues[nom] = objet if isinstance(objet, dict) else {}

    etat = lues["route_state_v1"]
    vitesse = _nombre(etat.get("groundSpeed"))
    if vitesse is None or vitesse < 0:
        vitesse = VITESSE_DEFAUT
    marge = etat.get("speedMargin")

    routes: dict[str, dict] = {}   # `rid` -> la route gardée, la première de ce `rid`
    for route in _liste(lues["route_set_v1"], "routes"):
        if not isinstance(route, dict):
            continue
        rid = _identifiant(route.get("rid"))
        if rid is None or rid in routes:
            continue
        points = _points_d_une_route(route)
        theatre = _theatre_d_une_route(route, travail.get("theatre"))
        if points is None or theatre is None:
            continue
        routes[rid] = {"nom": _texte(route.get("name"), NOM_ROUTE_MAX), "theatre": theatre, "points": points}

    entrees: list[tuple[str, str, list[str], str]] = []   # (clé, nom de vol, types, rid)
    deja: set[str] = set()
    portees: set[str] = set()
    for vol in _liste(lues["flight_set_v1"], "flights"):
        if not isinstance(vol, dict):
            continue
        fc_id = _identifiant(vol.get("fcId"))
        lien = vol.get("routeLink")
        rid = lien.get("rid") if isinstance(lien, dict) else None
        if fc_id is None or not isinstance(rid, str) or rid not in routes:
            continue
        cle = f"v:{fc_id}"
        if cle in deja:
            continue
        deja.add(cle)
        portees.add(rid)   # seuls les vols rendus portent leur route
        entrees.append((cle, _texte(vol.get("name"), NOM_ROUTE_MAX), _types_d_un_vol(vol), rid))
    entrees.extend((f"r:{rid}", r["nom"], [], rid) for rid, r in routes.items() if rid not in portees)

    calculs: dict[str, list[dict]] = {}
    rendues: list[dict] = []
    for cle, nom_vol, types, rid in entrees[:ROUTES_MAX]:
        route = routes[rid]
        if rid not in calculs:
            t, ecoule = heures(route["points"], vitesse, marge)
            calculs[rid] = [
                {
                    "nom": _texte(p.get("name"), NOM_POINT_MAX),
                    "lat": p["lat"],
                    "lon": p["lon"],
                    "alt": p["alt"] if _nombre(p.get("alt")) is not None else None,
                    "ref": p.get("altRef") if p.get("altRef") in ("MSL", "AGL") else None,
                    "t": _fini(t[i]),
                    "ecoule": _fini(ecoule[i]),
                }
                for i, p in enumerate(route["points"])
            ]
        rendues.append({
            "cle": cle, "vol": nom_vol, "types": types, "route": route["nom"], "theatre": route["theatre"],
            "points": [dict(p) for p in calculs[rid]],
        })
    return rendues


# --- Les heures (le calcul de Mission Plan) -------------------------------------------------

_RAYON_KM = 6371.0088
_JOUR_S = 86400
_TOLERANCE_S = 5
_MARGE_DEFAUT = 15
_VITESSE_MIN, _VITESSE_MAX = 20, 3704
_HEURE = re.compile(r"([0-9]{2}):([0-9]{2}):([0-9]{2})")


def _secondes(texte) -> int | None:
    """`HH:MM:SS` (chiffres ASCII, rien après) en secondes depuis minuit ; `None` si ce n'en est pas une."""
    m = _HEURE.fullmatch(texte) if isinstance(texte, str) else None
    if m is None:
        return None
    h, mn, s = int(m.group(1)), int(m.group(2)), int(m.group(3))
    return h * 3600 + mn * 60 + s if h <= 23 and mn <= 59 and s <= 59 else None


def _marge(x) -> float:
    v = _nombre(x)
    return v if v is not None and math.floor(v) == v and 1 <= v <= 50 else _MARGE_DEFAUT


def _km_orthodromie(a: dict, b: dict) -> float:
    r = math.pi / 180
    p1, p2, dl = a["lat"] * r, b["lat"] * r, (b["lon"] - a["lon"]) * r
    h = (math.sin((p2 - p1) / 2) * math.sin((p2 - p1) / 2)
         + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) * math.sin(dl / 2))
    return 2 * _RAYON_KM * math.asin(min(1.0, math.sqrt(h)))


def heures(points: list[dict], vitesse, marge) -> tuple[list[float | None], list[float | None]]:
    """`(t, ecoule)` pour une route d'au moins deux points : `t`, les secondes de l'heure prévue à chaque point
    (non ramenées à [0 ; 86 400[), `None` si elle ne se sait pas ; `ecoule`, les secondes depuis le premier point,
    `None` de même. Le port de `rtmCompute` pour ces deux sorties : mêmes branches, mêmes seuils."""
    n = len(points)
    mg = _marge(marge)
    gd = _nombre(vitesse)
    gd = gd if gd is not None and gd > 0 else 0
    branches: list[dict | None] = [None]
    sans_vitesse: list[int] = []
    for i in range(1, n):
        km = _km_orthodromie(points[i - 1], points[i])
        p = points[i]
        gs = _nombre(p.get("gs"))
        propre = gs is not None and gs > 0 and p.get("gsAuto") is not True
        v = gs if propre else gd
        if v > 0:
            branches.append({"km": km, "v": v, "sec": km / v * 3600, "verrou": propre and p.get("gsLock") is True})
        else:
            branches.append({"km": km, "v": None, "sec": 0, "verrou": False, "nov": True})
            sans_vitesse.append(i)

    fixes = [_secondes(p.get("t")) for p in points]
    F = [i for i in range(n) if fixes[i] is not None]
    refus: dict[int, str] = {}   # fin d'un tronçon entre deux heures fixes -> pourquoi il ne se recale pas

    def en_erreur(j: int) -> None:
        branches[j] = {"km": branches[j]["km"], "v": None, "sec": 0, "verrou": False, "erreur": True}

    if sans_vitesse:
        dedans: set[int] = set()
        for a, b in zip(F, F[1:]):
            U = [j for j in sans_vitesse if a < j <= b]
            if not U:
                continue
            dedans.update(U)
            connu, km_inconnus = 0, 0
            for j in range(a + 1, b + 1):
                if branches[j].get("nov"):
                    km_inconnus += branches[j]["km"]
                else:
                    connu += branches[j]["sec"]
            besoin = (fixes[b] - fixes[a]) % _JOUR_S
            reste = besoin - connu
            if besoin > _JOUR_S / 2:   # plus de 12 h : une heure antérieure, pas un passage de minuit
                refus[b] = "ordre"
            elif besoin == 0 or reste <= _TOLERANCE_S or not km_inconnus > 0:
                refus[b] = "v0"
            else:
                v = km_inconnus / reste * 3600
                if v < _VITESSE_MIN or v > _VITESSE_MAX:
                    refus[b] = "vx"
                else:
                    for j in U:
                        km = branches[j]["km"]
                        branches[j] = {"km": km, "v": v, "sec": km / v * 3600, "verrou": False, "auto": True}
                    continue
            for j in U:
                en_erreur(j)
        for j in sans_vitesse:
            if j not in dedans:
                en_erreur(j)

    ecoule: list[float | None] = [0]
    cumul = 0
    for i in range(1, n):
        if ecoule[i - 1] is None or branches[i].get("erreur"):
            ecoule.append(None)
        else:
            cumul += branches[i]["sec"]
            ecoule.append(cumul)

    def duree(i: int, j: int) -> float | None:
        """Le temps de `i` à `j` : la différence des temps écoulés, ou la somme des branches quand l'un d'eux est
        inconnu ; `None` s'il y a une branche en erreur."""
        if ecoule[i] is not None and ecoule[j] is not None:
            return ecoule[j] - ecoule[i]
        s = 0
        for m in range(i + 1, j + 1):
            if branches[m].get("erreur"):
                return None
            s += branches[m]["sec"]
        return s

    t: list[float | None] = [None] * n
    if not F:
        return t, ecoule
    premier, dernier = F[0], F[-1]
    for i in range(premier):
        d = duree(i, premier)
        t[i] = None if d is None else fixes[premier] - d
    for i in range(dernier, n):
        d = duree(dernier, i)
        t[i] = None if d is None else fixes[dernier] + d
    for a, b in zip(F, F[1:]):
        if b in refus:
            for i in range(a, b):
                d = duree(a, i)
                t[i] = None if d is None else fixes[a] + d
            continue
        if any(branches[j].get("auto") for j in range(a + 1, b + 1)):
            s = fixes[a]
            for i in range(a, b):
                t[i] = s
                s += branches[i + 1]["sec"]
            continue
        besoin = (fixes[b] - fixes[a]) % _JOUR_S
        actuel = duree(a, b)
        verrouille = 0
        libres = []
        for j in range(a + 1, b + 1):
            if branches[j]["verrou"]:
                verrouille += branches[j]["sec"]
            else:
                libres.append(j)
        # Le facteur de recalage : les branches libres se partagent ce qui reste, dans la marge de vitesse.
        facteur = None
        if not abs(actuel - besoin) <= _TOLERANCE_S and besoin != 0 and libres and not besoin <= verrouille:
            f = (actuel - verrouille) / (besoin - verrouille)
            if not abs(f - 1) * 100 > mg:
                facteur = f
        if facteur is None:
            for i in range(a, b):
                t[i] = fixes[a] + duree(a, i)
        else:
            s = fixes[a]
            for i in range(a, b):
                t[i] = s
                sec = branches[i + 1]["sec"]
                s += sec / facteur if i + 1 in libres else sec
    for i in F:
        t[i] = fixes[i]
    return t, ecoule


# --- Lire un paquet de vol ------------------------------------------------------------------
#
# Lot « La route d'un vol remis » (`rr-v2.0.1+38`) : « Remettre mon vol », dans Mission Plan, dépose un paquet de vol ;
# ses points sont dans le repère de DCS.

_FORMATS_PAQUET = ("dcs-flight-package-v1", "dcs-flight-package-v2")
_XY_MAX_M = 5_000_000
_REFERENCES_PAQUET = (("BARO", "MSL"), ("RADIO", "AGL"))
_CHIFFRES = re.compile(r"[0-9]+")


def _points_d_un_vol_remis(route) -> list[tuple[str, dict]] | None:
    """`(clé, point)` d'une route de paquet, dans l'ordre des clés lues comme des nombres ; `None` si elle est à
    écarter (une route entière ou rien)."""
    points = route.get("points") if isinstance(route, dict) else None
    if not isinstance(points, dict) or not POINTS_MIN <= len(points) <= POINTS_MAX:
        return None
    if not all(_CHIFFRES.fullmatch(cle) for cle in points):
        return None
    for p in points.values():
        if not isinstance(p, dict):
            return None
        x, y = _nombre(p.get("x")), _nombre(p.get("y"))
        if x is None or y is None or abs(x) > _XY_MAX_M or abs(y) > _XY_MAX_M:
            return None
    # L'ordre des nombres sans les convertir : la longueur sans les zéros de tête, puis le texte.
    return sorted(points.items(), key=lambda kv: (len(kv[0].lstrip("0")), kv[0].lstrip("0"), kv[0]))


def _points_remis(tries: list[tuple[str, dict]], temps, theatre: str) -> list[dict]:
    """Les points servis d'une route de paquet : positions, altitudes et heures."""
    temps = temps if isinstance(temps, dict) else {}
    lus, a_calculer = [], []
    for cle, p in tries:
        lon, lat = carte.dcs_vers_lonlat(theatre, p["x"], p["y"])
        note = temps.get(cle)
        note = note if isinstance(note, dict) else {}
        vitesse = _nombre(p.get("speed"))
        calcul = {"lat": lat, "lon": lon, "t": note.get("t"), "gsLock": note.get("speed") == "locked",
                  "gsAuto": note.get("speed") == "auto"}
        if vitesse is not None and note.get("speed") != "unset":
            calcul["gs"] = vitesse * 3.6   # `speed` est en m/s, le calcul des heures en km/h
        a_calculer.append(calcul)
        reference = next((ref for alt_type, ref in _REFERENCES_PAQUET if p.get("alt_type") == alt_type), None)
        lus.append({
            "nom": _texte(p.get("name"), NOM_POINT_MAX), "lat": lat, "lon": lon,
            "alt": p["alt"] if _nombre(p.get("alt")) is not None else None, "ref": reference,
        })
    t, ecoule = heures(a_calculer, 0, None)
    return [p | {"t": _fini(t[i]), "ecoule": _fini(ecoule[i])} for i, p in enumerate(lus)]


def lire_paquet(octets: bytes) -> list[dict]:
    """Les routes d'un paquet de vol de Mission Plan, au plus 60, dans l'ordre des vols. La sortie de `lire_travail`
    (`cle` vaut `v:` + le nom du vol, `route` est vide), plus `source` à `"paquet"`. Une clé inconnue s'ignore ; ce
    qui manque ou n'est pas du bon type est écarté sans erreur ; au pire la liste est vide."""
    paquet = _decoder(octets)
    if paquet is None:
        logger.warning("Route prévue : un vol remis ne se décode pas")
        return []
    if not isinstance(paquet, dict) or paquet.get("format") not in _FORMATS_PAQUET:
        return []
    nom_theatre = paquet.get("theatre")
    theatre = carte.theatre_connu(nom_theatre) if isinstance(nom_theatre, str) else None
    if theatre is None:
        return []

    rendues: list[dict] = []
    deja: set[str] = set()
    for vol in _liste(paquet, "flights"):
        if len(rendues) == ROUTES_MAX:
            break
        if not isinstance(vol, dict):
            continue
        nom = _texte(vol.get("groupName"), NOM_ROUTE_MAX)
        if not nom or nom in deja:
            continue
        route = vol.get("route")
        tries = _points_d_un_vol_remis(route)
        if tries is None:
            continue
        deja.add(nom)
        type_du_vol = _texte(vol.get("aircraftType"), TYPE_MAX)
        rendues.append({
            "cle": f"v:{nom}", "vol": nom,
            "types": _types_d_un_vol(vol) or ([type_du_vol] if type_du_vol else []),
            "route": "", "theatre": theatre, "points": _points_remis(tries, route.get("times"), theatre),
            "source": "paquet",
        })
    return rendues


# --- Les passages ---------------------------------------------------------------------------

_KM_PAR_DEGRE = 111.195
_MARGE_VISITE_S = 5          # un décollage ou un posé à 5 s près d'une visite est dedans
_CELLULE_DEG = 0.05          # la grille des positions, pour ne pas parcourir toute la trace à chaque point


class Trace:
    """La trace d'un vol, rangée pour la lire vite : `morceaux`, chacun une liste de `(t, lat, lon)`."""

    def __init__(self, morceaux: list[list[tuple[float, float, float]]]):
        self.t: list[float] = []
        self.lat: list[float] = []
        self.lon: list[float] = []
        self.morceau: list[int] = []
        self._grille: dict[tuple[int, int], list[int]] = {}
        for numero, morceau in enumerate(morceaux):
            for t, lat, lon in morceau:
                cellule = (math.floor(lat / _CELLULE_DEG), math.floor(lon / _CELLULE_DEG))
                self._grille.setdefault(cellule, []).append(len(self.t))
                self.t.append(t)
                self.lat.append(lat)
                self.lon.append(lon)
                self.morceau.append(numero)
        self._par_temps = sorted(range(len(self.t)), key=self.t.__getitem__)
        self._temps = [self.t[i] for i in self._par_temps]
        # La boîte des positions : (lat min, lat max, lon min, lon max), `None` sans position.
        self._boite = (min(self.lat), max(self.lat), min(self.lon), max(self.lon)) if self.t else None
        self._visites: dict[tuple[float, float, float], list[tuple[float, float, float, float]]] = {}

    def _voisines(self, lat: float, lon: float, rayon_km: float, kx: float):
        """Les indices des positions des cellules que le rayon touche (plus que le rayon) ; aucun, sans rien
        parcourir, pour un point hors de la boîte des positions élargie du rayon."""
        dlat = rayon_km / _KM_PAR_DEGRE + 1e-9
        dlon = rayon_km / kx + 1e-9 if kx > 1e-6 else math.inf
        if self._boite is None:
            return ()
        lat_min, lat_max, lon_min, lon_max = self._boite
        if not (lat_min - dlat <= lat <= lat_max + dlat and lon_min - dlon <= lon <= lon_max + dlon):
            return ()
        if (2 * dlat / _CELLULE_DEG + 2) * (2 * dlon / _CELLULE_DEG + 2) > len(self._grille):
            return range(len(self.t))
        trouves: list[int] = []
        for i in range(math.floor((lat - dlat) / _CELLULE_DEG), math.floor((lat + dlat) / _CELLULE_DEG) + 1):
            for j in range(math.floor((lon - dlon) / _CELLULE_DEG), math.floor((lon + dlon) / _CELLULE_DEG) + 1):
                trouves.extend(self._grille.get((i, j), ()))
        trouves.sort()
        return trouves

    def visites(self, point: dict, rayon_km: float) -> list[tuple[float, float, float, float]]:
        """Les visites d'un point, dans l'ordre du temps : `(début, fin, instant, km)`. Une visite est une suite
        ininterrompue de positions dans le rayon, à l'intérieur d'un morceau ; son instant est celui de la position
        la plus proche (la première à égalité). Un même point (`lat`, `lon`, rayon) ne se calcule qu'une fois."""
        lat_p, lon_p = point["lat"], point["lon"]
        connues = self._visites.get((lat_p, lon_p, rayon_km))
        if connues is not None:
            return connues
        kx = _KM_PAR_DEGRE * math.cos(math.radians(lat_p))
        visites: list[list] = []
        precedent = None
        for i in self._voisines(lat_p, lon_p, rayon_km, kx):
            d = math.hypot((self.lat[i] - lat_p) * _KM_PAR_DEGRE, (self.lon[i] - lon_p) * kx)
            if d > rayon_km:
                continue
            if precedent is None or i != precedent + 1 or self.morceau[i] != self.morceau[precedent]:
                visites.append([self.t[i], self.t[i], self.t[i], d])
            else:
                v = visites[-1]
                v[1] = self.t[i]
                if d < v[3]:
                    v[2], v[3] = self.t[i], d
            precedent = i
        visites.sort(key=lambda v: v[0])
        rendues = self._visites[(lat_p, lon_p, rayon_km)] = [tuple(v) for v in visites]
        return rendues

    def au_plus_pres(self, point: dict, apres: float | None, avant: float | None) -> float | None:
        """La distance au plus près d'un point, en km, entre deux instants exclus (`None` : borne ouverte) ;
        `None` sans position dans l'intervalle."""
        debut = 0 if apres is None else bisect_right(self._temps, apres)
        fin = len(self._temps) if avant is None else bisect_left(self._temps, avant)
        if debut >= fin:
            return None
        lat_p, lon_p = point["lat"], point["lon"]
        ky, kx = _KM_PAR_DEGRE, _KM_PAR_DEGRE * math.cos(math.radians(lat_p))
        lat, lon = self.lat, self.lon
        return math.sqrt(min(
            ((lat[i] - lat_p) * ky) ** 2 + ((lon[i] - lon_p) * kx) ** 2 for i in self._par_temps[debut:fin]
        ))


def _plus_longue_suite(visites: list[list[tuple[float, float]]]) -> list[tuple[float, float] | None]:
    """`visites` : pour chaque point de la route, ses visites `(instant, km)` triées. Rend, par point, la visite
    retenue ou `None` : la plus longue suite de points passés dans l'ordre de la route et du temps (instants
    strictement croissants, une visite par point). À égalité : le point du plus petit rang, à sa visite la plus
    tôt, et ainsi de suite."""
    longueurs: list[list[int]] = [[] for _ in visites]   # la plus longue suite qui COMMENCE à cette visite
    meilleurs: list[float] = []   # `meilleurs[k-1]` : moins le plus tardif instant qui commence une suite de k
    for rang in range(len(visites) - 1, -1, -1):
        longueurs[rang] = [bisect_left(meilleurs, -instant) + 1 for instant, _ in visites[rang]]
        for (instant, _), n in zip(visites[rang], longueurs[rang]):
            if n > len(meilleurs):
                meilleurs.append(-instant)
            elif -instant < meilleurs[n - 1]:
                meilleurs[n - 1] = -instant
    reste = len(meilleurs)
    retenues: list[tuple[float, float] | None] = [None] * len(visites)
    dernier = -math.inf
    for rang, candidates in enumerate(visites):
        if not reste:
            break
        for (instant, km), n in zip(candidates, longueurs[rang]):
            if n == reste and instant > dernier:
                retenues[rang] = (instant, km)
                dernier = instant
                reste -= 1
                break
    return retenues


def points_passes(trace: Trace, points: list[dict], rayon_km: float, decollages, poses
                  ) -> list[tuple[float, float] | None]:
    """Les passages seuls, sans la distance des points manqués : par point, `(instant, km)` ou `None`."""
    visites = [trace.visites(p, rayon_km) for p in points]
    choix = [[(instant, km) for _debut, _fin, instant, km in v] for v in visites]
    # Le premier point : la première visite qui contient un décollage devient sa seule visite, à l'instant du
    # dernier décollage qu'elle contient. Le dernier point : la dernière qui contient un posé, au premier posé.
    for debut, fin, _instant, _km in visites[0]:
        dedans = [t for t in decollages if debut - _MARGE_VISITE_S <= t <= fin + _MARGE_VISITE_S]
        if dedans:
            choix[0] = [(max(dedans), 0.0)]
            break
    for debut, fin, _instant, _km in reversed(visites[-1]):
        dedans = [t for t in poses if debut - _MARGE_VISITE_S <= t <= fin + _MARGE_VISITE_S]
        if dedans:
            choix[-1] = [(min(dedans), 0.0)]
            break
    for c in choix:
        c.sort()
    return _plus_longue_suite(choix)


def completer(trace: Trace, points: list[dict], passes: list[tuple[float, float] | None]) -> list[dict]:
    """`{"t", "km"}` par point : un point manqué a `t` à `None` et, pour `km`, la distance au plus près entre les
    passages voisins."""
    suivants: list[float | None] = [None] * len(passes)
    suivant = None
    for i in range(len(passes) - 1, -1, -1):
        suivants[i] = suivant
        if passes[i] is not None:
            suivant = passes[i][0]
    rendus: list[dict] = []
    precedent = None
    for i, passe in enumerate(passes):
        if passe is None:
            rendus.append({"t": None, "km": trace.au_plus_pres(points[i], precedent, suivants[i])})
        else:
            rendus.append({"t": passe[0], "km": passe[1]})
            precedent = passe[0]
    return rendus


def passages(trace, points: list[dict], rayon_km: float, decollages, poses) -> list[dict]:
    """Les passages d'un vol aux points d'une route. `trace` : les morceaux du vol, chacun une liste de
    `(t, lat, lon)` (ou une `Trace` déjà rangée)."""
    if not isinstance(trace, Trace):
        trace = Trace(trace)
    return completer(trace, points, points_passes(trace, points, rayon_km, decollages, poses))


# --- Les écarts -----------------------------------------------------------------------------

_ECART_MAX_HEURE_S = 2 * 3600


def _au_plus_court(secondes: float) -> float:
    """Un écart d'heures, au plus court modulo 24 h : dans ]−43 200 ; 43 200]."""
    r = secondes % _JOUR_S
    return r - _JOUR_S if r > _JOUR_S / 2 else r


def ecarts(points: list[dict], passages: list[dict], horloge_s: float | None) -> dict:
    """`{"mode", "depuis", "ecarts"}` : l'avance (négatif) ou le retard (positif) à chaque point, en secondes.
    Mode `heure` quand l'horloge de la mission est connue et que le premier point passé qui a une heure prévue est
    à 2 h au plus ; sinon mode `ecoule`, compté depuis le rang `depuis` du premier point passé dont le temps prévu
    est connu ; sinon `None`."""
    n = len(points)
    passes = [i for i in range(n) if passages[i]["t"] is not None]
    horloge = _nombre(horloge_s)
    if horloge is not None:
        a_l_heure = [i for i in passes if points[i]["t"] is not None]
        if a_l_heure:
            valeurs: list[float | None] = [None] * n
            for i in a_l_heure:
                valeurs[i] = _au_plus_court(horloge + passages[i]["t"] - points[i]["t"])
            if abs(valeurs[a_l_heure[0]]) <= _ECART_MAX_HEURE_S:
                return {"mode": "heure", "depuis": None, "ecarts": valeurs}
    connus = [i for i in passes if points[i]["ecoule"] is not None]
    if not connus:
        return {"mode": None, "depuis": None, "ecarts": [None] * n}
    d = connus[0]
    valeurs = [None] * n
    for i in connus:
        valeurs[i] = (passages[i]["t"] - passages[d]["t"]) - (points[i]["ecoule"] - points[d]["ecoule"])
    return {"mode": "ecoule", "depuis": d, "ecarts": valeurs}


# --- Le groupe DCS --------------------------------------------------------------------------


def groupes_du_rrlog(chemin: Union[str, Path]) -> dict[str, str]:
    """L'`id` de chaque avion ou hélicoptère de joueur et son groupe (champ 9 de sa première ligne `O`). Les lignes
    `D`, `E` et `O` passent par `rrlog.Renaissances` (une vie suivante `<id>#<n>` sans `O` neuve n'a pas de groupe) ;
    les autres, les `P` surtout, se sautent sans les découper. Lève comme l'ouverture du fichier."""
    groupes: dict[str, str] = {}
    vus: set[str] = set()
    ren = rrlog.Renaissances()
    with rrlog._ouvrir(Path(chemin)) as f:
        for ligne in f:
            if not ligne.startswith(("D\t", "E\t", "O\t")):
                continue
            c = ren.ligne(ligne.rstrip("\r\n").split("\t"))
            if c[0] != "O" or len(c) <= 2 or c[2] in vus or rrlog._champ(c, 4) == "decor":
                continue
            vus.add(c[2])
            groupe = rrlog._champ(c, 9)
            if rrlog._champ(c, 4) in ("avion", "helico") and rrlog._champ(c, 10) and groupe:
                groupes[c[2]] = groupe
    return groupes


# --- La route d'un vol ----------------------------------------------------------------------

PART_MIN_NUMERATEUR, PART_MIN_DENOMINATEUR = 3, 5   # 60 % des points passés
PASSES_MIN = 3


def _nom_compare(nom: str) -> str:
    """Un nom de vol ou de groupe, casse et espaces à part."""
    return "".join(nom.split()).casefold()


def _de_vol(cle: str) -> bool:
    """La clé (préfixée ou non de l'`id` du dépôt) est-elle celle d'une route de vol ?"""
    return cle.startswith("v:") or cle.partition("/")[2].startswith("v:")


def remplacer(routes: list[dict]) -> list[dict]:
    """Lot « La route d'un vol remis » (`rr-v2.0.1+38`) : pour un même vol (évènement, pilote, nom de vol), seules
    restent les routes du dépôt le plus récent (`depose_le`, puis le plus petit `depot_id`). La première de ce dépôt
    porte `anciennes`, les clés des routes retirées. Une route sans vol ou sans nom ne se remplace pas. L'entrée
    n'est pas modifiée."""
    def vol_de(r) -> tuple | None:
        nom = _nom_compare(r["vol"])
        return (r["event_id"], r["profile_id"], nom) if nom and _de_vol(r["cle"]) else None

    def rang(r) -> tuple:
        return (-r["depose_le"].timestamp(), str(r["depot_id"]))

    gardes: dict[tuple, dict] = {}   # le vol -> la première route du dépôt gardé
    for r in routes:
        vol = vol_de(r)
        if vol is not None and (vol not in gardes or rang(r) < rang(gardes[vol])):
            gardes[vol] = r
    retirees: dict[tuple, list[str]] = defaultdict(list)
    restent: list[dict] = []
    for r in routes:
        vol = vol_de(r)
        if vol is not None and r["depot_id"] != gardes[vol]["depot_id"]:
            retirees[vol].append(r["cle"])
        else:
            restent.append(r)
    return [r | {"anciennes": retirees[v]} if (v := vol_de(r)) in retirees and r is gardes[v] else r
            for r in restent]


def grouper_copies(routes: list[dict]) -> list[list[dict]]:
    """Les copies d'une route forment un groupe : même nom de vol (casse et espaces à part) et mêmes points (`lat`,
    `lon` à 5 décimales). Dans un groupe, l'ordre est le même pour tous : une route de vol avant une route sans vol,
    puis la plus récente (`depose_le`), puis la clé. Le premier membre est celui par qui le groupe se lit."""
    def marque(r):
        return (_nom_compare(r["vol"]), tuple((round(p["lat"], 5), round(p["lon"], 5)) for p in r["points"]))

    groupes: dict[tuple, list[dict]] = {}
    for r in sorted(routes, key=lambda r: (not _de_vol(r["cle"]), -r["depose_le"].timestamp(), r["cle"])):
        groupes.setdefault(marque(r), []).append(r)
    return list(groupes.values())


def _la_meilleure(routes: list[dict], passes_de, condition=None) -> str | None:
    """La clé de la meilleure route d'une étape : la plus grande part de points passés, la plus petite distance
    moyenne aux points passés, la plus récente, la clé."""
    classees = []
    for r in routes:
        passes = [p for p in passes_de(r) if p is not None]
        if condition is not None and not condition(len(passes), len(r["points"])):
            continue
        moyenne = sum(km for _t, km in passes) / len(passes) if passes else math.inf
        classees.append((-len(passes) / len(r["points"]), moyenne, -r["depose_le"].timestamp(), r["cle"]))
    return min(classees)[-1] if classees else None


def choisir(copies: list[list[dict]], choix: dict | None, groupe: str | None, type_vol: str | None,
            passes_de) -> tuple[str | None, str | None]:
    """La route d'un vol : `(clé, origine)`, la clé étant celle du premier membre du groupe de copies retenu.
    `copies` : les routes du théâtre, groupées (`grouper_copies`) ; chaque groupe se lit par son premier membre.
    `choix` : le choix à la main (`{"cle": …}`, `cle` à `None` : aucune route) ou `None` ; il peut nommer n'importe
    quel membre, ou la clé d'une route que l'un d'eux a remplacée (`anciennes`, voir `remplacer`). `passes_de(route)` :
    les passages du vol à ses points (`points_passes`)."""
    if choix is not None:
        cle = choix["cle"]
        if cle is None:
            return None, "main"
        for membres in copies:
            if any(r["cle"] == cle or cle in r.get("anciennes", ()) for r in membres):
                return membres[0]["cle"], "main"
        # Une clé qui n'existe plus : comme s'il n'y avait pas de choix.
    # Une route sans vol ne se choisit qu'à la main.
    de_vol = [membres[0] for membres in copies if _de_vol(membres[0]["cle"])]
    nom = _nom_compare(groupe or "")
    if nom:
        cle = _la_meilleure([r for r in de_vol if _nom_compare(r["vol"]) == nom], passes_de)
        if cle is not None:
            return cle, "groupe"
    type_compare = (type_vol or "").casefold()
    cle = _la_meilleure(
        [r for r in de_vol if type_compare in (t.casefold() for t in r["types"])], passes_de,
        lambda n, total: n >= PASSES_MIN and n * PART_MIN_DENOMINATEUR >= total * PART_MIN_NUMERATEUR,
    )
    return (cle, "trace") if cle is not None else (None, None)
