"""Lot « La carte des destructions » : le calcul de la carte d'une session.

Ce module lit la base, il n'y écrit rien, et il est HORS de l'empreinte du moteur
(`revision._MODULES`) : ni statistique, ni fiche de vol, ni récit n'en dépendent.

- `dcs_vers_lonlat` : la projection des coordonnées de DCS (x = nord, y = est, en
  mètres) vers la longitude et la latitude WGS84 -- Mercator transverse inverse,
  série de Krüger à l'ordre 6 (Karney 2011), en Python pur ;
- `theatre_connu` : le théâtre que nomme le journal du serveur DCS, s'il a une projection ici ;
- `theatre_de` : le théâtre d'une session, reconnu par les noms d'aérodrome de ses
  décollages et atterrissages (table `app/data/aerodromes_dcs.json`) ;
- `camp` : le camp lisible d'une coalition de DCS ;
- `construire_carte` : la réponse de `GET /api/debrief/sessions/{id}/carte`, **fonction
  pure** -- elle reçoit des objets déjà lus (la route ne fait que cinq lectures
  (session, vols, cimetière, évènements, noms), quel que soit le nombre d'évènements) et rend un dictionnaire.
"""
from __future__ import annotations

import json
import math
from bisect import bisect_left
from collections import Counter
from functools import lru_cache
from pathlib import Path

from app.debrief import categorize, referentiel

_TABLE_AERODROMES = Path(__file__).resolve().parent.parent / "data" / "aerodromes_dcs.json"

# --- La projection -----------------------------------------------------------------------
# Ellipsoïde WGS84 ; échelle 0,9996 ; latitude d'origine 0.
_A = 6378137.0
_F = 1.0 / 298.257223563
_K0 = 0.9996
_E2 = _F * (2.0 - _F)
_E = math.sqrt(_E2)
_N = _F / (2.0 - _F)

# Par théâtre : (méridien central, faux est, faux nord). `x` DCS = nord, `y` DCS = est :
# nord = x − faux nord, est = y − faux est.
# Source : pydcs 1.0.0, `dcs/terrain/<théâtre>/projection.py`.
_PROJECTION: dict[str, tuple[float, float, float]] = {
    "syria": (39.0, 282801.00000003993, -3879865.9999999935),
    "germanycw": (21.0, 35427.619999985734, -6061633.128000011),
    "caucasus": (33.0, -99516.9999999732, -4998114.999999984),
    "kola": (21.0, -62702.00000000087, -7543624.999999979),
    "afghanistan": (63.0, -300150.0, -3759657.0),
    "sinai": (33.0, 169221.9999999585, -3325312.9999999693),
    "marianaislands": (147.0, 238417.99999989968, -1491840.000000048),
    "persiangulf": (57.0, 75755.99999999645, -2894933.0000000377),
    "nevada": (-117.0, -193996.80999964548, -4410028.063999966),
    "falklands": (-57.0, 147639.99999997593, 5815417.000000032),
    "normandy": (-3.0, -195526.00000000204, -5484812.999999951),
    "thechannel": (3.0, 99376.00000000288, -5636889.00000001),
}

# Lot « La carte d'opérations sur tous les théâtres » : le nom que donne le jeu (ligne `H`) quand
# il diffère de la clé de `_PROJECTION`, en minuscules. Aucun autre alias.
_ALIAS_JEU = {"sinaimap": "sinai"}

# Rayon rectifiant et coefficients β de Karney (2011, éq. 35), jusqu'à n^6.
_RAYON = _A / (1.0 + _N) * (1.0 + _N**2 / 4.0 + _N**4 / 64.0 + _N**6 / 256.0)
_BETA = (
    _N / 2.0 - 2.0 * _N**2 / 3.0 + 37.0 * _N**3 / 96.0 - _N**4 / 360.0
    - 81.0 * _N**5 / 512.0 + 96199.0 * _N**6 / 604800.0,
    _N**2 / 48.0 + _N**3 / 15.0 - 437.0 * _N**4 / 1440.0 + 46.0 * _N**5 / 105.0
    - 1118711.0 * _N**6 / 3870720.0,
    17.0 * _N**3 / 480.0 - 37.0 * _N**4 / 840.0 - 209.0 * _N**5 / 4480.0
    + 5569.0 * _N**6 / 90720.0,
    4397.0 * _N**4 / 161280.0 - 11.0 * _N**5 / 504.0 - 830251.0 * _N**6 / 7257600.0,
    4583.0 * _N**5 / 161280.0 - 108847.0 * _N**6 / 3991680.0,
    20648693.0 * _N**6 / 638668800.0,
)


def _tau_depuis_tau_prime(tau_p: float) -> float:
    """τ = tan φ à partir de τ' = tan χ (latitude conforme) : itération de Newton
    (Karney 2011, éq. 19-21). Converge en deux ou trois tours."""
    tau = tau_p
    for _ in range(8):
        sigma = math.sinh(_E * math.atanh(_E * tau / math.sqrt(1.0 + tau * tau)))
        tau_p_i = tau * math.sqrt(1.0 + sigma * sigma) - sigma * math.sqrt(1.0 + tau * tau)
        delta = (
            (tau_p - tau_p_i) / math.sqrt(1.0 + tau_p_i * tau_p_i)
            * (1.0 + (1.0 - _E2) * tau * tau) / ((1.0 - _E2) * math.sqrt(1.0 + tau * tau))
        )
        tau += delta
        if abs(delta) < 1e-14:
            break
    return tau


def dcs_vers_lonlat(theatre: str, x: float, y: float) -> tuple[float, float]:
    """`(lon, lat)` en degrés, pour un point `(x, y)` des coordonnées de DCS."""
    meridien, faux_est, faux_nord = _PROJECTION[theatre]
    xi = (x - faux_nord) / (_K0 * _RAYON)      # DCS x = nord
    eta = (y - faux_est) / (_K0 * _RAYON)      # DCS y = est
    xi_p, eta_p = xi, eta
    for j, beta in enumerate(_BETA, start=1):
        xi_p -= beta * math.sin(2 * j * xi) * math.cosh(2 * j * eta)
        eta_p -= beta * math.cos(2 * j * xi) * math.sinh(2 * j * eta)
    tau_p = math.sin(xi_p) / math.sqrt(math.sinh(eta_p) ** 2 + math.cos(xi_p) ** 2)
    lat = math.degrees(math.atan(_tau_depuis_tau_prime(tau_p)))
    lon = meridien + math.degrees(math.atan2(math.sinh(eta_p), math.cos(xi_p)))
    return lon, lat


# --- Le théâtre ----------------------------------------------------------------------------
@lru_cache(maxsize=1)
def aerodromes_par_theatre() -> dict[str, dict[str, tuple[float, float]]]:
    """La table des aérodromes : théâtre → nom → `(x, y)` en coordonnées de DCS."""
    with _TABLE_AERODROMES.open("r", encoding="utf-8") as fh:
        brut = json.load(fh)
    return {t: {nom: (xy[0], xy[1]) for nom, xy in noms.items()} for t, noms in brut.items()}


def theatre_connu(nom: str | None) -> str | None:
    """Lot `rr-v1.1.0+33` : le théâtre que nomme le journal du serveur DCS (ligne `H`), s'il a
    une projection ici -- `nom` en minuscules si c'est une clé de `_PROJECTION`, sinon `None`
    (`None` ou vide compris). Le seul alias est `SinaiMap` → `sinai` (`_ALIAS_JEU`). Pure."""
    if not nom:
        return None
    cle = nom.lower()
    cle = _ALIAS_JEU.get(cle, cle)
    return cle if cle in _PROJECTION else None


def theatre_de(lieux) -> str | None:
    """Le théâtre d'une session : celui dont la table nomme le plus des `lieux` (un par
    évènement, compte d'évènements). Aucun lieu reconnu, ou une égalité au premier rang :
    `None`. Aucune autre source. Les douze théâtres de la table comptent ; des noms sont communs
    à Syria et au Sinaï, à la Normandie et à la Manche, et un nom commun ne désigne aucun théâtre."""
    table = aerodromes_par_theatre()
    compte: Counter = Counter()
    for lieu in lieux:
        if not lieu:
            continue
        porteurs = [theatre for theatre, noms in table.items() if lieu in noms]
        if len(porteurs) == 1:
            compte[porteurs[0]] += 1
    if not compte:
        return None
    classes = compte.most_common()
    if len(classes) > 1 and classes[0][1] == classes[1][1]:
        return None
    return classes[0][0]


# --- Le camp ---------------------------------------------------------------------------------
def camp(valeur) -> str:
    """`"blue"`, `"red"` ou `"neutral"` : `"2"`/`"blue"` → bleu, `"1"`/`"red"` → rouge, toute
    autre valeur (`None` compris) → neutre. Valeur détourée et passée en minuscules."""
    v = str(valeur if valeur is not None else "").strip().lower()
    if v in ("2", "blue"):
        return "blue"
    if v in ("1", "red"):
        return "red"
    return "neutral"


def camp_ami(vols) -> str | None:
    """Le camp ami d'une session : le camp le plus nombreux de ses vols nommés ; `None` à égalité ou sans vol
    nommé. Pure."""
    pour_camp = Counter(
        camp(f.coalition) for f in vols
        if f.identity_state == "nomme" and camp(f.coalition) in ("blue", "red")
    )
    ordre = pour_camp.most_common()
    if ordre and not (len(ordre) > 1 and ordre[0][1] == ordre[1][1]):
        return ordre[0][0]
    return None


# --- L'IA adverse que personne n'a visée ------------------------------------------------------
# Lot « La carte ne montre que l'IA adverse visée » : une unité au sol ou un navire du camp adverse ne sort des pistes
# que si quelqu'un l'a visé.
_CATEGORIES_JAMAIS_MASQUEES = frozenset({"avion", "helico", "arme"})
_RAYON_VISEE_M = 200.0      # une arme tombée à cette distance ou moins a visé l'unité


def _position(morceaux, t: float) -> tuple[float, float] | None:
    """`(x, y)` d'un objet des pistes à l'heure `t` : interpolé entre les deux points voisins du morceau qui couvre
    `t` ; hors de tout morceau, le premier ou dernier point d'un morceau le plus proche de `t` ; sans point, `None`."""
    extremes = []
    for m in morceaux:
        ts, xs, ys = m["t"], m["x"], m["y"]
        if not ts:
            continue
        if ts[0] <= t <= ts[-1]:
            i = bisect_left(ts, t)
            if ts[i] == t:
                return xs[i], ys[i]
            part = (t - ts[i - 1]) / (ts[i] - ts[i - 1])
            return xs[i - 1] + part * (xs[i] - xs[i - 1]), ys[i - 1] + part * (ys[i] - ys[i - 1])
        extremes += [(abs(t - ts[0]), xs[0], ys[0]), (abs(t - ts[-1]), xs[-1], ys[-1])]
    if not extremes:
        return None
    _, x, y = min(extremes, key=lambda e: e[0])
    return x, y


def _impact_proche(morceaux, impacts) -> bool:
    """Vrai si l'un des `impacts` est tombé à `_RAYON_VISEE_M` ou moins de l'objet, à l'heure de l'impact."""
    xs = [x for m in morceaux for x in m["x"]]
    ys = [y for m in morceaux for y in m["y"]]
    if not xs:
        return False
    # Le rectangle des points de l'objet, élargi du rayon : un impact dehors ne peut pas être proche.
    x_min, x_max = min(xs) - _RAYON_VISEE_M, max(xs) + _RAYON_VISEE_M
    y_min, y_max = min(ys) - _RAYON_VISEE_M, max(ys) + _RAYON_VISEE_M
    for i in impacts:
        if x_min <= i["x"] <= x_max and y_min <= i["y"] <= y_max:
            if math.dist(_position(morceaux, i["t"]), (i["x"], i["y"])) <= _RAYON_VISEE_M:
                return True
    return False


def unites_masquees(objets, impacts, cibles, ami: str | None, humains) -> set[str]:
    """Les `id` des objets des pistes à ne pas montrer. `objets` et `impacts` : ceux du fichier des pistes ; `cibles` :
    les ids visés par un évènement ; `ami` : le camp ami, ou `None` (les deux camps sont alors concernés) ;
    `humains` : les ids qui ont un vol. Masqué : ni aéronef ni arme, ni humain, d'un camp rouge ou bleu qui n'est
    pas l'ami, et que personne n'a visé -- ni évènement, ni coup d'un impact, ni arme d'un autre camp tombée à
    200 m ou moins (un tireur absent des objets est d'un autre camp). Pure."""
    camps = {o["id"]: camp(o["coalition"]) for o in objets}
    touchees = {k["objet"] for i in impacts for k in i.get("coups") or ()}
    masquees: set[str] = set()
    for o in objets:
        oid, son_camp = o["id"], camps[o["id"]]
        if (o["categorie"] in _CATEGORIES_JAMAIS_MASQUEES or oid in humains
                or son_camp not in ("blue", "red") or son_camp == ami):
            continue
        if oid in cibles or oid in touchees:
            continue
        if _impact_proche(o["morceaux"], (i for i in impacts if camps.get(i["tireur_id"]) != son_camp)):
            continue
        masquees.add(oid)
    return masquees


# --- La carte --------------------------------------------------------------------------------
# Lot « La carte d'opérations reçoit ses données » : `shot` (les lancers) en dernier.
TYPES_EVENEMENTS_CARTE = ("kill", "hit", "takeoff", "land", "eject", "pilot dead", "shot")
# Lot « Les épaves suivent le curseur de temps » : `dead` et `crash` sont chargés pour dater les épaves, jamais montrés.
TYPES_EVENEMENTS_EPAVES = ("dead", "crash")
# Lot « Les éjections datent aussi les épaves » : types qui datent une épave au rapprochement (la requête de la route
# ne change pas : `eject` et `pilot dead` sont déjà dans `TYPES_EVENEMENTS_CARTE`).
TYPES_EVENEMENTS_DATENT_EPAVE = TYPES_EVENEMENTS_EPAVES + ("eject", "pilot dead")
# Lot « La carte d'opérations : les rafales de canon » : les deux évènements d'une rafale, que la route charge avec les
# autres ; ils ne changent aucune clé de la réponse hors `rafales` et les vols cités.
TYPES_EVENEMENTS_RAFALES = ("start shooting", "end shooting")
# Les seuils de `engine._pressions_canon` (`_CANON_FENETRE_S`, `_CANON_DOUBLE_S`), recopiés : ce module n'importe pas le
# moteur ; `tests/test_carte_rafales.py` tient l'accord des deux fonctions.
_RAFALE_FENETRE_S = 4.0
_RAFALE_DOUBLE_S = 0.1
# Deux sièges d'un même équipage : une chute à 10 s au plus d'une chute déjà gardée.
_FENETRE_SIEGES_S = 10.0


def _nom_affichage(unit_type: str | None) -> str:
    """Le nom d'affichage de `categorize` ; la séquence `\\"` du référentiel y devient `"`."""
    return categorize.categorize(unit_type)[0].replace('\\"', '"')


def _seconde(t: float | None) -> int:
    return int(round(t or 0.0))


def _lonlat(theatre: str, x, y) -> tuple[float | None, float | None]:
    """Lot « La carte d'opérations reçoit ses données » : une position posée en base (x nord,
    y = z DCS), projetée comme une épave -- `lon` et `lat` à 6 décimales ; x ou y nul : `(None,
    None)`, jamais une estimation."""
    if x is None or y is None:
        return None, None
    lon, lat = dcs_vers_lonlat(theatre, x, y)
    return round(lon, 6), round(lat, 6)


def construire_impacts(theatre: str, impacts, tireurs: dict, vol_par_oid: dict) -> list[dict]:
    """Lot « La zone de frappe au débrief » (`rr-v1.3.0+46`) : les impacts du fichier des pistes (`pistes.Pistes.impacts`,
    x et y DCS) mis à la forme de la carte, dans le même ordre. `tireurs` : l'`id` d'un objet du fichier -> `{"type",
    "coalition"}` (celui de l'arme tirée par lui) ; `vol_par_oid` : l'`object_id` d'un vol -> son `DebriefFlight`.
    `vol` : le vol dont l'`object_id` est le tireur, sinon `None` (une IA) ; `tireur_type` (nom d'affichage) et
    `tireur_cle` (type brut) comme `tirs`.
    Lot « L'impact reste où l'arme est tombée » (`rr-v2.0.0+1`) : l'impact est toujours au point de l'arme ; `cible` et
    `cible_camp` disparaissent, et `coups` les remplace -- un par objet touché : `objet`, `genre`, `cle` (type brut),
    `nom` (nom d'affichage), `camp` (le décor : `neutral`), `lon`, `lat`, `t`, `d` (m), `detruit`. Pure."""
    rep = []
    for i in impacts:
        tireur = tireurs.get(i["tireur_id"]) or {}
        lon, lat = _lonlat(theatre, i["x"], i["y"])
        if lon is None:
            continue
        vol = vol_par_oid.get(str(i["tireur_id"]))
        objets = []
        for k in i.get("coups") or ():
            k_lon, k_lat = _lonlat(theatre, k["x"], k["y"])
            if k_lon is None:
                continue
            fixe = k["genre"] in ("decor", "balise", "installation", "batiment")
            objets.append({
                "objet": k["objet"], "genre": k["genre"], "cle": k.get("type"),
                "nom": _nom_affichage(k["type"]) if k.get("type") else None,
                "camp": "neutral" if fixe else camp(k.get("coalition")),
                "lon": k_lon, "lat": k_lat, "t": _seconde(k["t"]), "d": int(k["d"]), "detruit": bool(k["detruit"]),
            })
        rep.append({
            "t": _seconde(i["t"]),
            "vol": str(vol.id) if vol is not None else None,
            "tireur_type": _nom_affichage(tireur.get("type")),
            "tireur_cle": tireur.get("type"),
            "tireur_camp": camp(tireur.get("coalition")),
            "arme": i["arme"],
            "lon": lon,
            "lat": lat,
            "etat": i["etat"],
            "coups": objets,
            # Lot « Le coup au but ressort » : l'arme a porté (sur une piste, ou à 15 m d'une unité, installation, bâtiment).
            "but": bool(i.get("but")),
            # Lot « Les impacts sur une piste » (`rr-v1.3.0+48`) : la piste où l'arme est tombée, `{"aerodrome", "piste"}` ou `None`.
            "piste": i.get("piste"),
        })
    return rep


# Lot « La carte d'opérations : les rafales de canon ».
def _coup_lie(h) -> bool:
    """Un `hit` chaîné à un tir dans son journal (`linked_event_id`), comme le lit le moteur."""
    return any(v not in (None, "0", "") for v in (h.linked_event_id_by_upload or {}).values())


def pressions_canon(evenements) -> list[dict]:
    """Les rafales de canon d'UN tireur, à partir de ses évènements (`start shooting`, `end shooting`, `shot`, `hit`),
    dans l'ordre de leurs débuts : `{"arme", "debut", "fin", "depart", "vise", "impacts"}`. `depart` : le `start
    shooting` qui l'ouvre ; `vise` : celui qui nomme une cible (une IA), sinon `None` (un pilote) ; `impacts` : ses
    coups au but, par heure.

    L'appariement est celui de `engine._pressions_canon` : les fins vont aux débuts dans l'ordre, un début sans fin finit
    à son début, des débuts de la même arme à moins de `_RAFALE_DOUBLE_S` font une seule rafale (un canon double), qui
    finit à la dernière fin. Un `hit` est un coup au but d'une rafale s'il tombe dans [début, fin + `_RAFALE_FENETRE_S`]
    et : sans cible, s'il n'a pas d'arme et n'est pas lié (la règle du moteur) ; avec cible, s'il touche cette cible et
    que son arme n'est celle d'aucun `shot` du tireur (un missile n'est pas un obus). Dans plusieurs fenêtres, il va à
    la rafale commencée le plus tard. Pure."""
    evenements = sorted(evenements, key=lambda e: (e.t, e.type != "start shooting"))
    rafales: list[dict] = []
    ouvertes: list[dict] = []
    for e in evenements:
        if e.type == "start shooting":
            rafale = {"arme": e.weapon, "debut": e.t, "fin": e.t, "depart": e,
                      "vise": e if e.target_object_id is not None else None}
            rafales.append(rafale)
            ouvertes.append(rafale)
        elif e.type == "end shooting" and ouvertes:
            rafale = ouvertes.pop(0)
            rafale["arme"] = rafale["arme"] or e.weapon
            rafale["fin"] = e.t

    pressions: list[dict] = []
    for r in rafales:  # dans l'ordre des débuts
        meme = next(
            (p for p in reversed(pressions)
             if p["arme"] == r["arme"] and r["debut"] - p["dernier_debut"] < _RAFALE_DOUBLE_S),
            None,
        )
        if meme is None:
            pressions.append({**r, "dernier_debut": r["debut"], "impacts": []})
        else:
            meme["fin"] = max(meme["fin"], r["fin"])
            meme["vise"] = meme["vise"] or r["vise"]
            meme["dernier_debut"] = r["debut"]

    lancees = {e.weapon for e in evenements if e.type == "shot" and e.weapon}
    for h in evenements:
        if h.type != "hit":
            continue
        dans = [
            r for r in pressions
            if r["debut"] <= h.t <= r["fin"] + _RAFALE_FENETRE_S
            and ((not h.weapon and not _coup_lie(h)) if r["vise"] is None
                 else (h.target_object_id == r["vise"].target_object_id and h.weapon not in lancees))
        ]
        if dans:
            max(dans, key=lambda r: r["debut"])["impacts"].append(h)
    return pressions


def construire_rafales(theatre: str, evenements, vol_par_oid: dict, cites: set) -> list[dict]:
    """La clé `rafales` de la carte : une entrée par tireur (`initiator_object_id`), dans l'ordre de sa première rafale,
    ses `tirs` par heure. La cible d'une rafale est celle de son `start shooting`, à défaut celle de son premier coup au
    but qui a une position, à défaut aucune. `cites` reçoit le vol de chaque tireur et de chaque cible. Pure."""
    par_tireur: dict[str, list] = {}
    for e in evenements:
        if e.initiator_object_id is not None and e.type in TYPES_EVENEMENTS_RAFALES + ("shot", "hit"):
            par_tireur.setdefault(str(e.initiator_object_id), []).append(e)

    def vol_de_objet(oid) -> str | None:
        f = vol_par_oid.get(str(oid)) if oid is not None else None
        if f is None:
            return None
        cites.add(str(f.id))
        return str(f.id)

    tireurs = [(oid, pressions_canon(siens)) for oid, siens in par_tireur.items()]
    rep = []
    for oid, pressions in sorted((x for x in tireurs if x[1]), key=lambda x: (x[1][0]["debut"], x[0])):
        tirs = []
        for r in pressions:
            placee = [h for h in r["impacts"] if h.target_x is not None and h.target_y is not None]
            cible = r["vise"] or (placee[0] if placee else None)
            lieu = cible if cible is not None and cible.target_x is not None else (placee[0] if placee else None)
            lon, lat = _lonlat(theatre, r["depart"].initiator_x, r["depart"].initiator_y)
            c_lon, c_lat = _lonlat(theatre, lieu.target_x, lieu.target_y) if lieu is not None else (None, None)
            tirs.append({
                "t": _seconde(r["debut"]),
                "fin": _seconde(r["fin"]),
                "lon": lon,
                "lat": lat,
                "cible": cible.target_unit_type if cible is not None else None,
                "cible_vol": vol_de_objet(cible.target_object_id) if cible is not None else None,
                "cible_lon": c_lon,
                "cible_lat": c_lat,
                "touche": bool(r["impacts"]),
            })
        depart = pressions[0]["depart"]
        rep.append({
            "vol": vol_de_objet(oid),
            "tireur_type": _nom_affichage(depart.initiator_unit_type),
            "tireur_cle": depart.initiator_unit_type,
            "tireur_camp": camp(depart.initiator_coalition),
            "tirs": tirs,
        })
    return rep


def construire_carte(entete: dict, vols, evenements, cimetiere, noms: dict, *,
                     escadrilles: dict | None = None, impacts=(), tireurs: dict | None = None) -> dict:
    """La réponse de `GET /sessions/{id}/carte`, à partir d'objets déjà lus :

    - `entete` : `id`, `display_title`, `mission_date`, `duration_s` (tels que
      `GET /sessions/{id}` les rend) et `theatre_jeu`, le théâtre de la ligne `H` du `.rrlog`
      (`session.jeu`), qui prime sur celui que devinent les noms d'aérodromes ;
    - `vols` : TOUS les vols de la session (`DebriefFlight`), sans le filtre des vols vides ;
    - `evenements` : les évènements de la session des types `kill`, `hit`, `takeoff`, `land`,
      `eject`, `pilot dead`, `start shooting`, `end shooting`, et ceux qui portent un `place` ;
    - `cimetiere` : les lignes de `debrief_graveyard` ;
    - `noms` : `profile_id` → nom du membre (`_noms_membres_bulk`) ;
    - `escadrilles` (nommé, défaut vide) : `profile_id` → liste de `{"id", "designation",
      "callsign"}`, les appartenances actives du Centre de Commandement.

    Lot « La carte d'opérations reçoit ses données » -- les ajouts, sans rien changer d'existant :
    `tirs` et `touches` gagnent `tireur_lon`/`tireur_lat`/`cible_lon`/`cible_lat` (`null` sans
    position) ; `lancers` (un par évènement `shot`) ; `chutes` gagnent `pose` (`"evenement"`,
    `"epave"` ou `null`) et prennent la position de l'évènement quand il en porte une ;
    `vols_session` (TOUS les vols, avec camp, heures et escadrilles) et `escadrilles` (celles qui
    y apparaissent). Sans théâtre, les trois clés neuves sont vides.
    Lot « La zone de frappe au débrief » (rr-v1.3.0+46) : `impacts` (nommé, défaut vide) et `tireurs`, lus du fichier des
    pistes par la route (`construire_impacts`) ; la réponse gagne la clé `impacts`, vide sans théâtre.
    Lot « La carte nomme par les libellés » (rr-v1.3.0+19) : `tirs`, `touches` et `lancers` gagnent
    `tireur_cle`, `dec`/`att` des aérodromes et `chutes` gagnent `cle` : la clé DCS brute du type,
    à côté du nom d'affichage (qui reste le repli du client).
    Lot « La carte d'opérations : les rafales de canon » : la réponse gagne la clé `rafales` (`construire_rafales`),
    vide sans théâtre.
    Pure : aucune lecture, aucune écriture."""
    evenements = list(evenements)
    theatre = theatre_connu(entete.get("theatre_jeu")) or theatre_de([e.place for e in evenements if e.place])
    rep = {
        "id": entete["id"],
        "display_title": entete["display_title"],
        "mission_date": entete["mission_date"],
        "duration_s": entete["duration_s"],
        "theatre": theatre,
        "camp_ami": None,
        "vols": {},
        "epaves": [],
        "tirs": [],
        "touches": [],
        "aerodromes": [],
        "sans_lieu": 0,
        "chutes": [],
        "lancers": [],
        "vols_session": [],
        "escadrilles": [],
        "impacts": [],
        "rafales": [],
    }
    if theatre is None:
        return rep

    vols = list(vols)
    # --- L'acteur d'un évènement : le vol dont `object_id` est son `initiator_object_id`.
    vol_par_oid: dict[str, object] = {}
    for f in vols:
        if f.object_id is not None:
            vol_par_oid.setdefault(str(f.object_id), f)
    cites: set[str] = set()

    def vol_de(e) -> str | None:
        f = vol_par_oid.get(str(e.initiator_object_id)) if e.initiator_object_id is not None else None
        if f is None:
            return None
        cites.add(str(f.id))
        return str(f.id)

    # --- Le camp ami : le camp le plus nombreux des vols nommés de la session.
    rep["camp_ami"] = camp_ami(vols)

    # --- Les épaves : une par ligne du cimetière.
    # Lot « Les épaves suivent le curseur de temps » : l'heure d'une épave est celle du plus ancien évènement `dead` ou
    # `crash` de même type, de même camp et de même position arrondie ; l'éjection ou la mort du pilote datent aussi
    # l'épave d'un avion, dont le cimetière garde la position de l'éjection ; la cible d'un `kill` date aussi l'épave,
    # son éjection pouvant être notée à un mètre du cimetière. L'arrondi est celui de `_merge_graveyard`
    # (engine.py : `round(x)`, `round(y)`), recopié ici : il fait l'identité d'une épave du cimetière.
    morts: dict[tuple, float] = {}
    for e in evenements:
        if e.type not in TYPES_EVENEMENTS_DATENT_EPAVE or e.initiator_x is None or e.initiator_y is None:
            continue
        cle_mort = (e.initiator_unit_type or "Inconnu", camp(e.initiator_coalition), round(e.initiator_x), round(e.initiator_y))
        if cle_mort not in morts or e.t < morts[cle_mort]:
            morts[cle_mort] = e.t
    # Lot « Le kill date aussi l'épave de sa cible » : même clé, même plus petit `t`, sans tolérance de distance.
    for e in evenements:
        if e.type != "kill" or e.target_x is None or e.target_y is None:
            continue
        cle_mort = (e.target_unit_type or "Inconnu", camp(e.target_coalition), round(e.target_x), round(e.target_y))
        if cle_mort not in morts or e.t < morts[cle_mort]:
            morts[cle_mort] = e.t
    epaves = []
    for g in cimetiere:
        lon, lat = dcs_vers_lonlat(theatre, g.x, g.y)
        t_mort = None
        if g.x is not None and g.y is not None:
            t_mort = morts.get((g.unit_type or "Inconnu", camp(g.coalition), round(g.x), round(g.y)))
        epaves.append({
            "t": None if t_mort is None else _seconde(t_mort),
            "type": g.unit_type,
            "nom": _nom_affichage(g.unit_type),
            "categorie": referentiel.categorie_cible(g.unit_type),
            "camp": camp(g.coalition),
            "lon": round(lon, 6),
            "lat": round(lat, 6),
            "alt": None if g.alt is None else int(round(g.alt)),
        })
    groupes = Counter((e["type"], e["camp"]) for e in epaves)
    for e in epaves:
        e["homonymes"] = groupes[(e["type"], e["camp"])]
    epaves.sort(key=lambda e: (e["camp"], e["type"], e["lon"], e["lat"]))
    rep["epaves"] = epaves

    # --- Les évènements, par type, dans l'ordre du temps.
    ordonnes = sorted(
        (e for e in evenements if e.type in TYPES_EVENEMENTS_CARTE),
        key=lambda e: (e.t, e.type, str(e.initiator_object_id), str(e.target_object_id)),
    )

    # Lot « La carte nomme par les libellés » : la clé brute voyage à côté du nom : le client y cherche le libellé, rr-v1.3.0+19.
    for e in ordonnes:
        if e.type == "kill":
            t_lon, t_lat = _lonlat(theatre, e.initiator_x, e.initiator_y)
            c_lon, c_lat = _lonlat(theatre, e.target_x, e.target_y)
            rep["tirs"].append({
                "t": _seconde(e.t),
                "vol": vol_de(e),
                "tireur_type": _nom_affichage(e.initiator_unit_type),
                "tireur_cle": e.initiator_unit_type,
                "tireur_camp": camp(e.initiator_coalition),
                "cible": e.target_unit_type,
                "cible_camp": camp(e.target_coalition),
                "arme": e.weapon,
                "tireur_lon": t_lon,
                "tireur_lat": t_lat,
                "cible_lon": c_lon,
                "cible_lat": c_lat,
            })
        elif e.type == "hit" and e.target_unit_type:
            t_lon, t_lat = _lonlat(theatre, e.initiator_x, e.initiator_y)
            c_lon, c_lat = _lonlat(theatre, e.target_x, e.target_y)
            rep["touches"].append({
                "t": _seconde(e.t),
                "vol": vol_de(e),
                "tireur_type": _nom_affichage(e.initiator_unit_type),
                "tireur_cle": e.initiator_unit_type,
                "cible": e.target_unit_type,
                "cible_camp": camp(e.target_coalition),
                "tireur_lon": t_lon,
                "tireur_lat": t_lat,
                "cible_lon": c_lon,
                "cible_lat": c_lat,
            })
        elif e.type == "shot":
            lon, lat = _lonlat(theatre, e.initiator_x, e.initiator_y)
            c_lon, c_lat = _lonlat(theatre, e.target_x, e.target_y)
            rep["lancers"].append({
                "t": _seconde(e.t),
                "vol": vol_de(e),
                "tireur_type": _nom_affichage(e.initiator_unit_type),
                "tireur_cle": e.initiator_unit_type,
                "tireur_camp": camp(e.initiator_coalition),
                "arme": e.weapon,
                "lon": lon,
                "lat": lat,
                "cible_lon": c_lon,
                "cible_lat": c_lat,
            })

    # --- Les rafales de canon, par tireur.
    rep["rafales"] = construire_rafales(theatre, evenements, vol_par_oid, cites)

    # --- Les impacts des armes air-sol, déjà lus du fichier des pistes.
    rep["impacts"] = construire_impacts(theatre, impacts, tireurs or {}, vol_par_oid)

    # --- Les aérodromes : décollages (`dec`) et atterrissages (`att`) dont le lieu est connu.
    table = aerodromes_par_theatre()[theatre]
    par_nom: dict[str, dict] = {}
    for e in ordonnes:
        if e.type not in ("takeoff", "land"):
            continue
        if not e.place or e.place not in table:
            rep["sans_lieu"] += 1
            continue
        a = par_nom.get(e.place)
        if a is None:
            lon, lat = dcs_vers_lonlat(theatre, *table[e.place])
            a = par_nom[e.place] = {"nom": e.place, "lon": lon, "lat": lat, "dec": [], "att": []}
        a["dec" if e.type == "takeoff" else "att"].append({
            "t": _seconde(e.t),
            "vol": vol_de(e),
            "type": _nom_affichage(e.initiator_unit_type),
            "cle": e.initiator_unit_type,
        })
    rep["aerodromes"] = [par_nom[n] for n in sorted(par_nom)]

    # --- Les éjections et les pilotes tués.
    gardees: list[tuple[float, object]] = []   # (t, clé d'équipage) des chutes gardées
    for e in ordonnes:
        if e.type not in ("eject", "pilot dead"):
            continue
        f = vol_par_oid.get(str(e.initiator_object_id)) if e.initiator_object_id is not None else None
        vol = str(f.id) if f is not None else None
        c = camp(e.initiator_coalition)
        cle = ("vol", vol) if vol is not None else ("ia", e.initiator_unit_type, c)
        if any(cle == k and abs(e.t - t) <= _FENETRE_SIEGES_S for t, k in gardees):
            continue
        gardees.append((e.t, cle))
        if vol is not None:
            cites.add(vol)
        unique = [
            p for p in epaves
            if p["type"] == e.initiator_unit_type and p["camp"] == c and p["homonymes"] == 1
        ]
        place = unique[0] if unique else None
        lon, lat = _lonlat(theatre, e.initiator_x, e.initiator_y)
        if lon is not None and lat is not None:
            pose = "evenement"
        elif place is not None:
            lon, lat, pose = place["lon"], place["lat"], "epave"
        else:
            lon, lat, pose = None, None, None
        rep["chutes"].append({
            "quoi": "ejection" if e.type == "eject" else "tue",
            "t": _seconde(e.t),
            "vol": vol,
            "type": _nom_affichage(e.initiator_unit_type),
            "cle": e.initiator_unit_type,
            "camp": c,
            "lon": lon,
            "lat": lat,
            "pose": pose,
        })

    # --- Les vols cités, et eux seuls.
    for f in vols:
        if str(f.id) in cites:
            rep["vols"][str(f.id)] = {
                "pilot_callsign": f.pilot_callsign,
                "pilote_nom": noms.get(f.pilote_profile_id),
                "identity_state": f.identity_state,
                "aircraft_type": f.aircraft_type,
            }
    # --- Tous les vols de la session, avec leur camp, leurs heures et leurs escadrilles.
    escadrilles = escadrilles or {}
    apparues: dict = {}
    for f in sorted(
        vols,
        key=lambda f: (f.t_start is None, f.t_start if f.t_start is not None else 0.0, str(f.id)),
    ):
        du_profil = (escadrilles.get(f.pilote_profile_id) or []) if f.pilote_profile_id is not None else []
        for q in du_profil:
            apparues.setdefault(q["id"], {"id": q["id"], "designation": q["designation"], "callsign": q["callsign"]})
        rep["vols_session"].append({
            "id": str(f.id),
            "pilot_callsign": f.pilot_callsign,
            "pilote_nom": noms.get(f.pilote_profile_id),
            "identity_state": f.identity_state,
            "aircraft_type": f.aircraft_type,
            "camp": camp(f.coalition),
            "t_start": None if f.t_start is None else _seconde(f.t_start),
            "t_end": None if f.t_end is None else _seconde(f.t_end),
            "escadrilles": sorted({q["id"] for q in du_profil}),
        })
    rep["escadrilles"] = [apparues[i] for i in sorted(apparues)]
    return rep
