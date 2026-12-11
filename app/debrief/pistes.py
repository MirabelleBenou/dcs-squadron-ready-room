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

Le fichier (`ecrire`, `lire_fichier`) :
  {"format": 1, "sources": [<sha256 des dépôts lus>],
   "objets": [{"id", "categorie", "type", "coalition",
               "morceaux": [{"t": [...], "x": [...], "y": [...], "alt": [...]}]}]}
"""
from __future__ import annotations

import gzip
import json
import os
import tempfile
import zlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Union

from app.debrief import rrlog

FORMAT = 1
# Les catégories d'objets jamais suivies : un statique ne bouge pas, le décor n'a pas de `P`.
ECARTEES = frozenset({"statique", "decor"})


@dataclass
class Pistes:
    """Les pistes d'une ou plusieurs sources : `sources`, les sha256 des dépôts lus (posés par
    l'appelant) ; `objets`, un dict par objet, de la forme du fichier."""

    sources: list[str] = field(default_factory=list)
    objets: list[dict] = field(default_factory=list)
    # Lot `rr-v1.2.0+5` : propres à `extraire`, jamais écrits au fichier. `tetes` : les objets dont le
    # premier point est une `P` de tête ; `premiers`, `derniers` : le `t` brut (non arrondi) du premier point
    # qui n'est pas de tête et du dernier point de chaque objet, pour juger le recousage exactement
    # comme `extraire` juge ses propres coupures.
    tetes: set[str] = field(default_factory=set, compare=False)
    premiers: dict[str, float] = field(default_factory=dict, compare=False)
    derniers: dict[str, float] = field(default_factory=dict, compare=False)


def _morceau() -> dict:
    return {"t": [], "x": [], "y": [], "alt": []}


def extraire(chemin: Union[str, Path]) -> Pistes:
    """Les pistes d'un `.rrlog`, lu en flux. Lève `rrlog.RrlogErreur` comme `rrlog.lire`."""
    objets: dict[str, list[str]] = {}
    # Par id : ses morceaux, et le `t` de son dernier point gardé.
    morceaux: dict[str, list[dict]] = {}
    dernier_t: dict[str, float] = {}
    tetes: set[str] = set()
    premiers: dict[str, float] = {}
    try:
        with rrlog._ouvrir(Path(chemin)) as f:
            premiere = f.readline()
            if not premiere:
                raise rrlog.RrlogErreur(rrlog.LECTURE, "Fichier vide : ligne H absente.")
            tete = rrlog.SuiviDeTete(rrlog.partie_de_la_ligne_h(rrlog._entete(premiere))[1])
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
                    elif abs(t - dernier_t[oid]) > rrlog.SAUT_SEUIL_S:
                        liste.append(_morceau())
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
                elif genre == "O":
                    # Comme `rrlog.lire` : la première `O` d'un `id_` qui n'est pas `decor`.
                    if len(c) > 2 and c[2] not in objets and rrlog._champ(c, 4) != "decor":
                        objets[c[2]] = c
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
        sources=[], objets=gardes, tetes=tetes & {o["id"] for o in gardes},
        premiers=premiers, derniers=dict(dernier_t),
    )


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
    for pistes in liste:
        sources.extend(pistes.sources)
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
    return Pistes(sources=sources, objets=list(par_id.values()))


def ecrire(pistes: Pistes, chemin: Union[str, Path]) -> int:
    """Écrit le fichier (JSON compact, gzip niveau 6), d'abord dans un fichier temporaire du même dossier
    puis `os.replace`. Rend sa taille en octets."""
    chemin = Path(chemin)
    contenu = json.dumps(
        {"format": FORMAT, "sources": pistes.sources, "objets": pistes.objets},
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
    return Pistes(sources=list(donnees.get("sources") or []), objets=list(donnees.get("objets") or []))


def resume(pistes: Pistes, octets: int) -> dict:
    """Le résumé posé sur la session : comptes, points par catégorie, étendue en `t`, x et y
    (`None` sans aucun point), et la taille du fichier."""
    morceaux = points = 0
    par_categorie: dict[str, int] = {}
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
    }
