"""Lot « Le profil d'atterrissage » (`rr-v2.0.1+20`) -- d'un atterrissage gardé par `pistes.py`, ce que montre la
fenêtre de la fiche du vol : la hauteur, la vitesse et l'écart à l'axe de la piste jusqu'au toucher, et quelques faits.
Des faits, jamais de note.

Module PUR, comme `routes_prevues.py` : ni base, ni réseau. Il n'entre pas dans l'empreinte du moteur
(`revision._MODULES`) : rien ne se recalcule quand il change.

Tout est en mètres, en secondes et en km/h (l'écran convertit). La distance `d` d'un point est le chemin parcouru au sol,
cumulé depuis le toucher, négative avant lui ; la hauteur `h` se compte au-dessus du point de toucher ; l'écart à l'axe `e`
est positif à droite dans le sens du vol.
"""
from __future__ import annotations

import math
import re

from app.debrief import carte, pistes

# La fenêtre montrée, en mètres avant et après le toucher.
PORTEE_HELICO_M, PORTEE_AVION_M = 1000, 3000
APRES_HELICO_M, APRES_HELICO_PISTE_M, APRES_AVION_M = 60, 200, 900
# Le rectangle d'une piste, élargi pour le toucher : à chaque bout, de chaque côté.
MARGE_BOUT_M, MARGE_COTE_M = 300.0, 20.0
# Le sens du vol se lit depuis le dernier relevé à 30 m au moins du toucher.
SENS_MIN_M = 30.0
# Les distances des repères.
REPERES_HELICO_M, REPERES_AVION_M = (500,), (2000, 1000)
# La descente moyenne : les 20 dernières secondes d'un avion, les 10 derniers mètres d'un hélicoptère.
DESCENTE_AVION_S, DESCENTE_HELICO_M = 20.0, 10.0
LENT_KMH = 20.0
# Un relevé à 0,05 s ou moins du toucher est le toucher.
MEME_INSTANT_S = 0.05

_BOUT = re.compile(r"^(\d+)[LRC]?$")


def _entre(a: dict, b: dict, r: float) -> dict:
    """Le point à la fraction `r` du segment `a` - `b`."""
    return {k: a[k] + (b[k] - a[k]) * r for k in a}


def _a_la_distance(serie: list[dict], d: float) -> dict | None:
    """Le point de `serie` à la distance `d` (interpolé, le premier passage), ou `None` si elle n'y va pas."""
    for a, b in zip(serie, serie[1:]):
        if a["d"] <= d <= b["d"]:
            return _entre(a, b, (d - a["d"]) / (b["d"] - a["d"]) if b["d"] > a["d"] else 0.0)
    return None


def _dernier_passage(avant: list[dict], cle: str, seuil: float) -> float | None:
    """Le `t` du dernier passage de `cle` d'au moins `seuil` à moins de `seuil` (interpolé) sur `avant`, qui finit au
    toucher ; `None` sans passage."""
    for i in range(len(avant) - 1, 0, -1):
        a, b = avant[i - 1], avant[i]
        if a[cle] >= seuil > b[cle]:
            return a["t"] + (b["t"] - a["t"]) * (a[cle] - seuil) / (a[cle] - b[cle])
    return None


def _serie(atterrissage: dict) -> tuple[list[dict], int]:
    """Les relevés d'avant, le toucher, les relevés d'après (`t`, x, y, `v` en km/h, `h`, `d`), et le rang du toucher."""
    r = atterrissage["releves"]
    releves = [{"t": t, "x": x, "y": y, "alt": alt, "v": v * 3.6}
               for t, x, y, alt, v in zip(r["t"], r["x"], r["y"], r["alt"], r["v"])]
    t, alt = atterrissage["t"], atterrissage["alt"]
    avant = [p for p in releves if p["t"] < t - MEME_INSTANT_S]
    apres = [p for p in releves if p["t"] > t + MEME_INSTANT_S]
    # La vitesse au toucher s'interpole dans le temps entre les deux relevés voisins.
    if avant and apres:
        a, b = avant[-1], apres[0]
        v = a["v"] + (b["v"] - a["v"]) * (t - a["t"]) / (b["t"] - a["t"])
    else:
        v = (avant[-1] if avant else apres[0] if apres else {"v": 0.0})["v"]
    serie = [*avant, {"t": t, "x": atterrissage["x"], "y": atterrissage["y"], "alt": alt, "v": v}, *apres]
    rang = len(avant)
    dernier = atterrissage.get("dernier", t)
    for p in serie:
        # Après le dernier toucher, l'appareil roule : une piste monte, sa hauteur reste 0.
        p["h"] = 0.0 if p["t"] > dernier + MEME_INSTANT_S else max(0.0, p["alt"] - alt)
    serie[rang]["d"] = 0.0
    for i in range(rang + 1, len(serie)):
        serie[i]["d"] = serie[i - 1]["d"] + math.hypot(serie[i]["x"] - serie[i - 1]["x"], serie[i]["y"] - serie[i - 1]["y"])
    for i in range(rang - 1, -1, -1):
        serie[i]["d"] = serie[i + 1]["d"] - math.hypot(serie[i + 1]["x"] - serie[i]["x"], serie[i + 1]["y"] - serie[i]["y"])
    return [{k: p[k] for k in ("t", "x", "y", "v", "h", "d")} for p in serie], rang


def _nom_du_bout(nom: str, cap: float) -> str:
    """De `21R-03L`, le bout dont le numéro × 10 est le plus proche du `cap` (degrés)."""
    def ecart(bout: str) -> float:
        lu = _BOUT.match(bout)
        return 360.0 if lu is None else abs((int(lu.group(1)) * 10 - cap + 180) % 360 - 180)
    return min(nom.split("-"), key=ecart)


def _piste(theatre: str | None, serie: list[dict], rang: int) -> dict | None:
    """La piste du toucher et le repère du vol sur elle : `{"aerodrome", "nom", "longueur", "largeur", "seuil", "centre",
    "axe"}`, ou `None`. Le rectangle est celui de `pistes.piste_de`, élargi ; parmi plusieurs, le plus petit écart de côté ;
    sans sens connu (aucun relevé à 30 m du toucher), pas de piste."""
    toucher = serie[rang]
    sens = next(((toucher["x"] - p["x"], toucher["y"] - p["y"]) for p in reversed(serie[:rang])
                 if math.hypot(toucher["x"] - p["x"], toucher["y"] - p["y"]) >= SENS_MIN_M), None)
    cle = carte.theatre_connu(theatre)
    if sens is None or cle is None:
        return None
    meilleure = None
    for p in pistes._pistes_par_theatre().get(cle, ()):
        d0, d1 = math.cos(p["cap"]), -math.sin(p["cap"])
        dx, dy = toucher["x"] - p["x"], toucher["y"] - p["y"]
        long = dx * d0 + dy * d1
        trav = -dx * d1 + dy * d0
        if abs(long) <= p["longueur"] / 2 + MARGE_BOUT_M and abs(trav) <= p["largeur"] / 2 + MARGE_COTE_M:
            if meilleure is None or abs(trav) < meilleure[0]:
                meilleure = (abs(trav), p, d0, d1, long)
    if meilleure is None:
        return None
    _, p, d0, d1, long = meilleure
    signe = 1.0 if sens[0] * d0 + sens[1] * d1 >= 0 else -1.0
    axe = (signe * d0, signe * d1)
    return {
        "aerodrome": p["aerodrome"],
        "nom": _nom_du_bout(p["piste"], math.degrees(math.atan2(axe[1], axe[0])) % 360),
        "longueur": p["longueur"], "largeur": p["largeur"],
        # La distance du seuil d'entrée au toucher, le long de la piste (négative avant le seuil).
        "seuil": signe * long + p["longueur"] / 2,
        "centre": (p["x"], p["y"]), "axe": axe,
    }


def _ecart(piste: dict, point: dict) -> float:
    """L'écart à l'axe d'un point, positif à droite dans le sens du vol."""
    (cx, cy), (u0, u1) = piste["centre"], piste["axe"]
    return -(point["x"] - cx) * u1 + (point["y"] - cy) * u0


def _arrondi(v: float | None, decimales: int = 1) -> float | None:
    return None if v is None else round(v, decimales) + 0.0      # `+ 0.0` : jamais « -0.0 »


def profil(atterrissage: dict, theatre: str | None) -> dict:
    """Une entrée de `GET …/atterrissages`, d'une entrée d'atterrissage de `pistes.py`. Pure."""
    helico, navire = atterrissage["helico"], atterrissage["navire"]
    serie, rang = _serie(atterrissage)
    toucher = serie[rang]
    # Un pont bouge : jamais de piste pour un navire.
    piste = None if navire else _piste(theatre, serie, rang)
    portee = PORTEE_HELICO_M if helico else PORTEE_AVION_M
    if helico:
        apres = APRES_HELICO_PISTE_M if piste else APRES_HELICO_M
    else:
        apres = APRES_AVION_M
    # La fenêtre : un point interpolé à chaque borne franchie ; un vol plus court commence où il commence.
    montres = [p for p in serie if -portee <= p["d"] <= apres]
    if serie[0]["d"] < -portee and montres[0]["d"] > -portee:
        montres.insert(0, _a_la_distance(serie, -portee))
    if serie[-1]["d"] > apres and montres[-1]["d"] < apres:
        montres.append(_a_la_distance(serie, apres))

    descente = None
    if helico:
        t10 = _dernier_passage(serie[:rang + 1], "h", DESCENTE_HELICO_M)
        if t10 is not None:
            descente = DESCENTE_HELICO_M / (toucher["t"] - t10)
    else:
        t20 = toucher["t"] - DESCENTE_AVION_S
        for a, b in zip(serie[:rang], serie[1:rang + 1]):
            if a["t"] <= t20 <= b["t"]:
                descente = _entre(a, b, (t20 - a["t"]) / (b["t"] - a["t"]))["h"] / DESCENTE_AVION_S
                break
    reperes = []
    for d in REPERES_HELICO_M if helico else REPERES_AVION_M:
        p = _a_la_distance(serie, -d)
        if p is not None:
            reperes.append({"d": d, "h": _arrondi(p["h"]), "v": _arrondi(p["v"])})
    lent = None
    if helico:
        if toucher["v"] >= LENT_KMH:
            lent = 0.0
        else:
            t_lent = _dernier_passage(serie[:rang + 1], "v", LENT_KMH)
            lent = None if t_lent is None else toucher["t"] - t_lent

    return {
        "t": atterrissage["t"], "lieu": atterrissage["lieu"], "helico": helico, "navire": navire,
        "piste": None if piste is None else {
            "aerodrome": piste["aerodrome"], "nom": piste["nom"], "longueur": round(piste["longueur"]),
            "largeur": round(piste["largeur"]), "seuil": round(piste["seuil"]),
        },
        "portee": portee, "apres": apres,
        "points": [[_arrondi(p["d"]), _arrondi(p["h"]), _arrondi(p["v"]),
                    None if piste is None else _arrondi(_ecart(piste, p))] for p in montres],
        "faits": {
            "vitesse": _arrondi(toucher["v"]), "descente": _arrondi(descente, 2), "reperes": reperes,
            "ecart": None if piste is None else _arrondi(_ecart(piste, toucher)), "lent": _arrondi(lent),
        },
    }
