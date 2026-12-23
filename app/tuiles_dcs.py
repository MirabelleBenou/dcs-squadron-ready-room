"""Lot « Le miroir des tuiles DCS » (`v1.0059`) -- les tuiles de la couche
« Carte DCS » du Route Planner, servies par la Ready Room aux seuls membres
connectés : `GET /outils/tuiles/dcs/{cle}/{z}/{x}/{y}.png` (la route est écrite
dans `app/main.py`, à côté de `/outils/wing-config.json` ; elle ne fait que
vérifier la session puis appeler `servir`).

Pour chaque tuile, dans l'ordre :

0. Lot « rr-tuiles-adresse-publique » : quand `TILES_SHARED` n'est pas vide, le
   service de tuiles partagé d'abord -- la tuile partagée gardée
   (`TILES_CACHE_DIR/partagees/<clé>/<z>/<x>/<y>.png`, `X-Tuile:
   cache-partagee`, revalidée après 30 jours auprès du service, derrière la
   réponse), puis le service lui-même (`X-Tuile: partagee`, la tuile est
   gardée). `404` : retenue
   absente 24 heures ; `429` : recul du service pendant `Retry-After` secondes
   (1 à 600, 60 sans valeur lisible) ; toute autre réponse ou erreur : recul de
   60 secondes. Le service partagé ne fait jamais répondre `502` : son échec
   mène toujours à la suite de l'ordre ;
1. le disque (`TILES_DIR`) : les archives de DCS Olympus extraites, en lecture
   seule ;
2. les tuiles gardées (`TILES_CACHE_DIR`) : celles qu'Olympus nous a déjà
   fournies ;
3. Olympus (`TILES_UPSTREAM`) : la tuile est demandée, servie, puis gardée.
   Une tuile qu'Olympus n'a pas est retenue absente 24 heures, en mémoire.

Lot « Le miroir des tuiles DCS se tient à jour » (`v1.0060`) : une tuile
gardée depuis plus de 30 jours (la date du fichier) est redemandée à Olympus
avec cette date (`If-Modified-Since`) ; `304` : elle reste, sa date est remise
au jour ; `200` : la nouvelle la remplace ; tout le reste : l'ancienne reste
et la question ne se repose pas avant 24 heures. Les archives extraites
(`TILES_DIR`) ne sont jamais revalidées.

Lot « rr-tuiles-olympus-recul » : un serveur de tuiles en panne ne se fait plus
attendre. Après 3 échecs de suite d'Olympus, il n'est plus demandé pendant 300
secondes : une tuile qu'on n'a pas est répondue `502` aussitôt. Passé ce délai,
une seule demande part (l'éclaireuse) : sa réussite rouvre tout, son échec
laisse le recul. Chaque source a son client HTTP ; une demande qui ne trouve
pas de connexion libre en 3 secondes est « occupée » : ni échec ni recul. Une
tuile gardée de plus de 30 jours, partagée ou d'Olympus, est servie tout de
suite et revalidée derrière la réponse : la neuve se voit à la demande
suivante.

Lot « Les tuiles gardées lisibles » (`v1.0065`) : une tuile gardée est écrite
avec les droits 0644, pour que le serveur public des tuiles de la VM (nginx,
`/tuiles/`, R369) puisse la lire.

Aucun texte de l'URL n'entre tel quel dans un chemin ni dans l'URL d'Olympus ni
dans celle du service partagé :
la clé vient d'une liste fermée, `z`, `x` et `y` sont convertis en entiers
après validation. Jamais une erreur serveur sur le disque : une `OSError` se lit
« pas de fichier » ou « pas gardée ». Le module n'écrit aucune ligne de journal
par tuile, au plus un avertissement depuis le démarrage.
"""
from __future__ import annotations

import asyncio
import logging
import os
import re
import shutil
import tempfile
import time
from collections import OrderedDict
from email.utils import formatdate
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from fastapi import Response
from starlette.background import BackgroundTask

from app.config import settings

_logger = logging.getLogger(__name__)

# Les huit clés d'Olympus (casse exacte).
CLES = (
    "alt-syria",
    "alt-caucasus",
    "alt-nevada",
    "alt-marianaislands-modern",
    "alt-MarianaIslandsWWII",
    "alt-persiangulf",
    "alt-GermanyCW",
    "alt-Normandy",
)
_ZOOM_MAX = 18
_CHIFFRES = re.compile(r"[0-9]{1,6}")  # ASCII seulement : ni signe, ni espace

_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
_PNG_MAX_OCTETS = 2_000_000
_DELAI_CONNEXION_S = 3.0
_DELAI_TOTAL_S = 8.0
# Lot « rr-tuiles-olympus-recul » : l'attente au plus d'une connexion libre.
_DELAI_FILE_S = 3.0
_USER_AGENT = "SquadronReadyRoom/1.0 (miroir de tuiles DCS)"

_LIBRE_MIN_OCTETS = 10 * 1024**3  # rien n'est gardé s'il reste moins de 10 Gio

# Lot « Les tuiles gardées lisibles » : les droits d'une tuile gardée (lisible
# par tous), pour que le serveur public des tuiles de la VM (nginx, `www-data`,
# R369) puisse la servir. Ni réglage, ni variable d'environnement.
_MODE_TUILE = 0o644

_CACHE_SERVIE = "private, max-age=604800"   # 7 jours au navigateur
_CACHE_ABSENTE = "private, max-age=86400"   # 24 heures
_NO_STORE = "no-store"

# Les tuiles qu'Olympus a déclarées absentes : (cle, z, x, y) -> instant
# (`time.monotonic`), 20 000 entrées au plus (la plus ancienne sort), valables
# 24 heures. En mémoire du processus, rien sur disque.
ABSENTES: "OrderedDict[tuple[str, int, int, int], float]" = OrderedDict()
_ABSENTES_MAX = 20_000
_ABSENTES_VALIDITE_S = 24 * 3600

# Lot « Le miroir des tuiles DCS se tient à jour » : l'âge (la date du fichier)
# à partir duquel une tuile gardée est redemandée à Olympus -- 30 jours, ni
# réglage ni variable d'environnement.
_REVALIDATION_S = 30 * 24 * 3600

# Les essais récents de revalidation restés sans réponse utile : (cle, z, x, y)
# -> instant (`time.monotonic`), 20 000 entrées au plus (la plus ancienne
# sort), valables 24 heures. En mémoire du processus, rien sur disque : un
# Olympus muet ne fait pas attendre chaque membre sur chaque tuile ancienne.
ESSAIS: "OrderedDict[tuple[str, int, int, int], float]" = OrderedDict()
_ESSAIS_MAX = 20_000
_ESSAIS_VALIDITE_S = 24 * 3600

# Lot « rr-tuiles-adresse-publique » : le service de tuiles partagé (`TILES_SHARED`).
# Les tuiles qu'il a déclarées absentes et ses essais de revalidation restés sans
# réponse utile : mêmes règles que `ABSENTES` et `ESSAIS`, une table à elles ;
# l'instant vient de `_horloge()`. Le recul est l'instant (`_horloge()`) avant
# lequel le service n'est plus demandé : en mémoire du processus, perdu au
# redémarrage.
ABSENTES_PARTAGEES: "OrderedDict[tuple[str, int, int, int], float]" = OrderedDict()
ESSAIS_PARTAGEES: "OrderedDict[tuple[str, int, int, int], float]" = OrderedDict()
_RECUL_JUSQUA = 0.0
_RECUL_DEFAUT_S = 60
_RECUL_MAX_S = 600
_SOUS_DOSSIER_PARTAGEES = "partagees"

# Lot « rr-tuiles-olympus-recul » : le recul d'Olympus. Les échecs de suite, et
# l'instant (`_horloge()`) avant lequel Olympus n'est plus demandé : en mémoire
# du processus, perdus au redémarrage.
_ECHECS_OLYMPUS = 0
_RECUL_OLYMPUS_JUSQUA = 0.0
_ECHECS_MAX_OLYMPUS = 3
_RECUL_OLYMPUS_S = 300

# Un client par source, créé une fois (au premier besoin) : celui d'Olympus et
# celui du service partagé, pour qu'une source qui traîne ne prenne pas les
# connexions de l'autre. Les tests y posent un client à transport simulé.
_CLIENT: httpx.AsyncClient | None = None
_CLIENT_PARTAGE: httpx.AsyncClient | None = None

# L'avertissement unique : posé à la première garde impossible.
_AVERTI = False


def valider(cle: str, z: str, x: str, y: str) -> tuple[str, int, int, int] | None:
    """`(cle, z, x, y)` validés, ou `None`. La clé est l'une des huit de la
    liste ; `z`, `x`, `y` font de 1 à 6 chiffres ASCII ; `z` <= 18 ;
    `x` et `y` < 2^z."""
    if cle not in CLES:
        return None
    if not (_CHIFFRES.fullmatch(z) and _CHIFFRES.fullmatch(x) and _CHIFFRES.fullmatch(y)):
        return None
    zi, xi, yi = int(z), int(x), int(y)
    if zi > _ZOOM_MAX or xi >= 2**zi or yi >= 2**zi:
        return None
    return cle, zi, xi, yi


def _chemin(racine: str, cle: str, z: int, x: int, y: int) -> Path:
    # Seules les valeurs validées entrent ici.
    return Path(racine) / cle / str(z) / str(x) / f"{y}.png"


def _lire(chemin: Path) -> bytes | None:
    """Les octets du fichier, ou `None` : absent, pas un fichier, illisible."""
    try:
        if not chemin.is_file():
            return None
        return chemin.read_bytes()
    except OSError:
        return None


def _nouveau_client() -> httpx.AsyncClient:
    """Les réglages communs aux deux clients."""
    return httpx.AsyncClient(
        timeout=httpx.Timeout(
            _DELAI_TOTAL_S, connect=_DELAI_CONNEXION_S, pool=_DELAI_FILE_S
        ),
        follow_redirects=False,
    )


def _client() -> httpx.AsyncClient:
    """Le client d'Olympus."""
    global _CLIENT
    if _CLIENT is None:
        _CLIENT = _nouveau_client()
    return _CLIENT


def _client_partage() -> httpx.AsyncClient:
    """Le client du service partagé."""
    global _CLIENT_PARTAGE
    if _CLIENT_PARTAGE is None:
        _CLIENT_PARTAGE = _nouveau_client()
    return _CLIENT_PARTAGE


def _horloge() -> float:
    """L'instant monotone des tables du service partagé et des deux reculs ; les
    tests remplacent cette fonction pour avancer le temps."""
    return time.monotonic()


async def _telecharger(
    client: httpx.AsyncClient, url: str, depuis: float | None = None
) -> tuple[str, bytes | None, str | None]:
    """Demande l'URL d'une tuile avec `client`, pour Olympus comme pour le service
    partagé. `("ok", octets, None)`, `("absente", None, None)` pour un `404`,
    `("limite", None, <Retry-After>)` pour un `429`, `("occupee", None, None)`
    quand aucune connexion du client ne s'est libérée (`httpx.PoolTimeout` : rien
    n'est parti), `("erreur", None, None)` pour tout le reste (délai, réseau,
    redirection, autre statut, corps trop gros ou qui n'est pas un PNG). Ni
    cookie ni en-tête du membre : seule l'URL part.
    Avec `depuis` (la date du fichier gardé), la demande est conditionnelle
    (`If-Modified-Since`) et un `304` se lit `("inchangee", None, None)`. Sans
    `depuis`, un `304` reste une erreur."""
    entetes = {"User-Agent": _USER_AGENT}
    if depuis is not None:
        entetes["If-Modified-Since"] = formatdate(depuis, usegmt=True)

    async def _aller() -> tuple[str, bytes | None, str | None]:
        async with client.stream("GET", url, headers=entetes) as reponse:
            if depuis is not None and reponse.status_code == 304:
                return "inchangee", None, None
            if reponse.status_code == 404:
                return "absente", None, None
            if reponse.status_code == 429:
                return "limite", None, reponse.headers.get("Retry-After")
            if reponse.status_code != 200:
                return "erreur", None, None
            corps = bytearray()
            async for morceau in reponse.aiter_bytes():
                corps += morceau
                if len(corps) > _PNG_MAX_OCTETS:
                    return "erreur", None, None
        if not corps.startswith(_PNG_SIGNATURE):
            return "erreur", None, None
        return "ok", bytes(corps), None

    try:
        return await asyncio.wait_for(_aller(), timeout=_DELAI_TOTAL_S)
    except httpx.PoolTimeout:
        return "occupee", None, None
    except Exception:  # noqa: BLE001 -- tout autre incident se lit « erreur »
        return "erreur", None, None


def _olympus_en_recul() -> bool:
    return _horloge() < _RECUL_OLYMPUS_JUSQUA


async def _demander(
    cle: str, z: int, x: int, y: int, depuis: float | None = None
) -> tuple[str, bytes | None]:
    """Demande la tuile à Olympus. `("ok", octets)`, `("absente", None)` pour
    un `404`, `("erreur", None)` pour tout le reste (délai, réseau, redirection,
    autre statut, `429` compris, corps trop gros ou qui n'est pas un PNG),
    `("occupee", None)` quand aucune connexion n'était libre. Ni cookie ni
    en-tête du membre : seule l'URL part.

    Lot « Le miroir des tuiles DCS se tient à jour » : avec `depuis` (la date
    du fichier gardé), la demande est conditionnelle (`If-Modified-Since`) et un
    `304` se lit `("inchangee", None)`. Sans `depuis`, un `304` reste une erreur.

    Lot « rr-tuiles-olympus-recul » : toute demande à Olympus passe par ici. En
    recul, rien ne part : `("recul", None)`. Après 3 échecs de suite, chaque
    échec repousse le recul de 300 secondes ; une réponse (`ok`, `absente`,
    `inchangee`) le lève. Le recul passé, la première demande part seule : elle
    le repousse avant de partir."""
    global _ECHECS_OLYMPUS, _RECUL_OLYMPUS_JUSQUA
    # La demande est permise ou non avant tout `await`.
    if _olympus_en_recul():
        return "recul", None
    if _ECHECS_OLYMPUS >= _ECHECS_MAX_OLYMPUS:
        _RECUL_OLYMPUS_JUSQUA = _horloge() + _RECUL_OLYMPUS_S  # l'éclaireuse
    url = f"{settings.TILES_UPSTREAM.rstrip('/')}/{cle}/{z}/{x}/{y}.png"
    etat, octets, _ = await _telecharger(_client(), url, depuis)
    if etat == "limite":
        etat = "erreur"  # le `429` d'Olympus reste un `502` (rien ne change envers lui)
    if etat == "erreur":
        _ECHECS_OLYMPUS += 1
        if _ECHECS_OLYMPUS >= _ECHECS_MAX_OLYMPUS:
            _RECUL_OLYMPUS_JUSQUA = _horloge() + _RECUL_OLYMPUS_S
    elif etat != "occupee":
        _ECHECS_OLYMPUS = 0
        _RECUL_OLYMPUS_JUSQUA = 0.0
    return etat, octets


def _est_retenue(cle: str, z: int, x: int, y: int) -> bool:
    clef = (cle, z, x, y)
    instant = ABSENTES.get(clef)
    if instant is None:
        return False
    if time.monotonic() - instant >= _ABSENTES_VALIDITE_S:
        ABSENTES.pop(clef, None)
        return False
    return True


def _retenir(cle: str, z: int, x: int, y: int) -> None:
    clef = (cle, z, x, y)
    ABSENTES.pop(clef, None)
    while len(ABSENTES) >= _ABSENTES_MAX:
        ABSENTES.popitem(last=False)
    ABSENTES[clef] = time.monotonic()


def _essai_recent(cle: str, z: int, x: int, y: int) -> bool:
    clef = (cle, z, x, y)
    instant = ESSAIS.get(clef)
    if instant is None:
        return False
    if time.monotonic() - instant >= _ESSAIS_VALIDITE_S:
        ESSAIS.pop(clef, None)
        return False
    return True


def _noter_essai(cle: str, z: int, x: int, y: int) -> None:
    clef = (cle, z, x, y)
    ESSAIS.pop(clef, None)
    while len(ESSAIS) >= _ESSAIS_MAX:
        ESSAIS.popitem(last=False)
    ESSAIS[clef] = time.monotonic()


def _effacer_essai(cle: str, z: int, x: int, y: int) -> None:
    ESSAIS.pop((cle, z, x, y), None)


def _date_fichier(chemin: Path) -> float | None:
    """La date du fichier (`st_mtime`), ou `None` si elle ne se lit pas."""
    try:
        return chemin.stat().st_mtime
    except OSError:
        return None


def _rajeunir(chemin: Path) -> bool:
    """Remet la date du fichier à l'heure courante. `False` si le système de
    fichiers refuse."""
    try:
        os.utime(chemin, None)
        return True
    except OSError:
        return False


def _octets_libres(dossier: str) -> int:
    return shutil.disk_usage(dossier).free


def _avertir(motif: str) -> None:
    """Un seul avertissement depuis le démarrage, à la première garde impossible."""
    global _AVERTI
    if _AVERTI:
        return
    _AVERTI = True
    _logger.warning(
        "Tuiles DCS : une tuile d'Olympus n'a pas pu être gardée (%s) ; "
        "elle est servie sans être gardée.",
        motif,
    )


def _garder(cle: str, z: int, x: int, y: int, octets: bytes, sous: str | None = None) -> bool:
    """Écrit la tuile sous `TILES_CACHE_DIR/<cle>/<z>/<x>/<y>.png`, par un
    fichier temporaire du même dossier puis `os.replace` : aucun fichier partiel
    n'est jamais servi, aucun temporaire ne reste. Le dossier racine doit exister
    et il doit rester au moins 10 Gio libres. `True` si la tuile est gardée.
    Lot « rr-tuiles-adresse-publique » : avec `sous`, la tuile est écrite sous
    `TILES_CACHE_DIR/<sous>/<cle>/…` (le sous-dossier se crée au besoin, la
    racine doit exister) -- les tuiles du service partagé."""
    racine = settings.TILES_CACHE_DIR
    temporaire = None
    try:
        if not os.path.isdir(racine):
            _avertir("dossier des tuiles gardées absent ou illisible")
            return False
        if _octets_libres(racine) < _LIBRE_MIN_OCTETS:
            _avertir("moins de 10 Gio libres")
            return False
        chemin = _chemin(os.path.join(racine, sous) if sous else racine, cle, z, x, y)
        chemin.parent.mkdir(parents=True, exist_ok=True)
        descripteur, temporaire = tempfile.mkstemp(
            dir=chemin.parent, prefix=".tuile-", suffix=".tmp"
        )
        # `mkstemp` crée en 0600 : les droits se posent ici, avant l'écriture,
        # sans dépendre du masque du processus.
        os.fchmod(descripteur, _MODE_TUILE)
        with os.fdopen(descripteur, "wb") as fichier:
            fichier.write(octets)
        os.replace(temporaire, chemin)
        temporaire = None
        return True
    except OSError as erreur:
        _avertir(f"{type(erreur).__name__}: {erreur}")
        return False
    finally:
        if temporaire is not None:
            try:
                os.unlink(temporaire)
            except OSError:
                pass


def _servie(octets: bytes, origine: str, tache: BackgroundTask | None = None) -> Response:
    return Response(
        content=octets,
        media_type="image/png",
        headers={"Cache-Control": _CACHE_SERVIE, "X-Tuile": origine},
        background=tache,
    )


def _absente() -> Response:
    return Response(
        status_code=404,
        headers={"Cache-Control": _CACHE_ABSENTE, "X-Tuile": "absente"},
    )


async def _servir_gardee(
    cle: str, z: int, x: int, y: int, chemin: Path, octets: bytes
) -> Response:
    """Une tuile gardée, lue : servie tout de suite, telle quelle. Plus vieille
    que 30 jours, sans essai dans les 24 dernières heures et Olympus hors recul,
    elle est revalidée derrière la réponse (`_revalider`) ; l'essai est noté
    avant de répondre, pour qu'une seule demande parte. Jamais une erreur
    serveur."""
    date = await asyncio.to_thread(_date_fichier, chemin)
    if (
        date is None
        or time.time() - date < _REVALIDATION_S
        or _essai_recent(cle, z, x, y)
        or _olympus_en_recul()
    ):
        return _servie(octets, "cache")
    _noter_essai(cle, z, x, y)
    return _servie(octets, "cache", BackgroundTask(_revalider, cle, z, x, y, chemin, date))


async def _revalider(cle: str, z: int, x: int, y: int, chemin: Path, date: float) -> None:
    """La demande conditionnelle à Olympus, après la réponse : `304` (date remise
    au jour), `200` PNG (la nouvelle remplace l'ancienne, servie à la demande
    suivante). L'essai s'efface alors, et aussi quand rien n'a été demandé
    (`recul`, `occupee`) ; il reste sinon (erreur, absente, date non remise,
    tuile non gardée). Ne lève jamais."""
    try:
        etat, neuf = await _demander(cle, z, x, y, depuis=date)
        if etat in ("recul", "occupee"):
            _effacer_essai(cle, z, x, y)
        elif etat == "inchangee":
            if await asyncio.to_thread(_rajeunir, chemin):
                _effacer_essai(cle, z, x, y)
        elif etat == "ok" and neuf is not None:
            if await asyncio.to_thread(_garder, cle, z, x, y, neuf):
                _effacer_essai(cle, z, x, y)
    except Exception:  # noqa: BLE001 -- la réponse est partie ; l'essai noté reste
        pass


# --- Lot « rr-tuiles-adresse-publique » : le service de tuiles partagé ----------


def origine_partagee(url: str | None) -> str | None:
    """L'origine (`https://hôte[:port]`) du service partagé, pour la politique de
    contenu du shell : ni chemin, ni barre finale, ni identifiants. `None` quand
    l'adresse est vide ou illisible -- pas `https`, hôte hors `[A-Za-z0-9.-]`,
    port qui n'est pas un entier de 1 à 65535 : rien n'est alors ajouté. L'origine
    est recomposée à partir des morceaux lus, jamais recopiée de l'adresse : aucun
    caractère de la valeur du réglage n'atteint l'en-tête tel quel. Fonction pure."""
    if not isinstance(url, str):
        return None
    brut = url.strip()
    # Ni blanc, ni barre inverse (que le navigateur lit comme `/`), ni `@`, ni non-ASCII.
    if not brut or not brut.isascii() or re.search(r"[\s\\@]", brut):
        return None
    try:
        morceaux = urlsplit(brut)
        hote = morceaux.hostname
        port = morceaux.port
    except ValueError:
        return None
    if morceaux.scheme != "https" or not hote:
        return None
    if not re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?", hote):
        return None
    origine = f"https://{hote}"
    if port is not None:
        if not 1 <= port <= 65535:
            return None
        origine += f":{port}"
    return origine


def _partage_actif() -> bool:
    """Le service partagé n'est actif que si son adresse est lisible comme la politique
    de contenu la lit (`origine_partagee`) : le miroir et la CSP disent la même chose."""
    return origine_partagee(settings.TILES_SHARED) is not None


def _en_recul() -> bool:
    return _horloge() < _RECUL_JUSQUA


def _reculer(secondes: float) -> None:
    """Le service partagé n'est plus demandé avant `secondes` secondes. Le recul ne
    raccourcit jamais : l'instant est le plus tard du recul en cours et du neuf."""
    global _RECUL_JUSQUA
    _RECUL_JUSQUA = max(_RECUL_JUSQUA, _horloge() + secondes)


def _duree_recul(retry_after: str | None) -> int:
    """La durée du recul d'un `429` : `Retry-After` en secondes entières, ramené
    entre 1 et 600 ; absent ou illisible (une date, du texte), 60."""
    if retry_after is None:
        return _RECUL_DEFAUT_S
    texte = retry_after.strip()
    if not re.fullmatch(r"[0-9]{1,18}", texte):
        return _RECUL_DEFAUT_S
    return max(1, min(_RECUL_MAX_S, int(texte)))


def _table_presente(table: "OrderedDict[tuple[str, int, int, int], float]", clef) -> bool:
    instant = table.get(clef)
    if instant is None:
        return False
    if _horloge() - instant >= _ABSENTES_VALIDITE_S:
        table.pop(clef, None)
        return False
    return True


def _table_noter(table: "OrderedDict[tuple[str, int, int, int], float]", clef) -> None:
    table.pop(clef, None)
    while len(table) >= _ABSENTES_MAX:
        table.popitem(last=False)
    table[clef] = _horloge()


async def _demander_partagee(
    cle: str, z: int, x: int, y: int, depuis: float | None = None
) -> tuple[str, bytes | None, str | None]:
    """Demande la tuile au service partagé : mêmes états que `_telecharger`, le
    `429` compris (`("limite", None, <Retry-After>)`)."""
    url = f"{settings.TILES_SHARED.strip().rstrip('/')}/{cle}/{z}/{x}/{y}.png"
    return await _telecharger(_client_partage(), url, depuis)


def _garder_partagee(cle: str, z: int, x: int, y: int, octets: bytes) -> bool:
    return _garder(cle, z, x, y, octets, sous=_SOUS_DOSSIER_PARTAGEES)


async def _servir_partagee_gardee(
    cle: str, z: int, x: int, y: int, chemin: Path, octets: bytes
) -> Response:
    """Une tuile partagée gardée, lue : servie tout de suite, telle quelle. Plus
    vieille que 30 jours, sans essai dans les 24 dernières heures et service hors
    recul, elle est revalidée derrière la réponse (`_revalider_partagee`) ;
    l'essai est noté avant de répondre, pour qu'une seule demande parte."""
    clef = (cle, z, x, y)
    date = await asyncio.to_thread(_date_fichier, chemin)
    if (
        date is None
        or time.time() - date < _REVALIDATION_S
        or _en_recul()
        or _table_presente(ESSAIS_PARTAGEES, clef)
    ):
        return _servie(octets, "cache-partagee")
    _table_noter(ESSAIS_PARTAGEES, clef)
    tache = BackgroundTask(_revalider_partagee, cle, z, x, y, chemin, date)
    return _servie(octets, "cache-partagee", tache)


async def _revalider_partagee(
    cle: str, z: int, x: int, y: int, chemin: Path, date: float
) -> None:
    """La demande conditionnelle au service partagé, après la réponse : `304`
    (date remise au jour), `200` PNG (la nouvelle remplace l'ancienne, servie à
    la demande suivante). L'essai s'efface alors, et aussi quand rien n'a été
    demandé (service entré en recul entre-temps, `occupee`) ; il reste sinon. Ne
    lève jamais."""
    clef = (cle, z, x, y)
    try:
        if _en_recul():
            ESSAIS_PARTAGEES.pop(clef, None)
            return
        etat, neuf, _ = await _demander_partagee(cle, z, x, y, depuis=date)
        if etat == "occupee":
            ESSAIS_PARTAGEES.pop(clef, None)
        elif etat == "inchangee":
            if await asyncio.to_thread(_rajeunir, chemin):
                ESSAIS_PARTAGEES.pop(clef, None)
        elif etat == "ok" and neuf is not None:
            if await asyncio.to_thread(_garder_partagee, cle, z, x, y, neuf):
                ESSAIS_PARTAGEES.pop(clef, None)
    except Exception:  # noqa: BLE001 -- la réponse est partie ; l'essai noté reste
        pass


async def _servir_partagee(cle: str, z: int, x: int, y: int) -> Response | None:
    """La tuile du service partagé : gardée d'abord, puis demandée. `None` quand
    la suite de l'ordre doit répondre (absente, recul, échec, client occupé) : le
    service partagé ne fait jamais répondre `502`. Un client occupé
    (`occupee`) n'est pas un échec du service : aucun recul."""
    clef = (cle, z, x, y)
    gardee = _chemin(os.path.join(settings.TILES_CACHE_DIR, _SOUS_DOSSIER_PARTAGEES), cle, z, x, y)
    octets = await asyncio.to_thread(_lire, gardee)
    if octets is not None:
        return await _servir_partagee_gardee(cle, z, x, y, gardee, octets)

    if _table_presente(ABSENTES_PARTAGEES, clef) or _en_recul():
        return None

    etat, octets, attente = await _demander_partagee(cle, z, x, y)
    if etat == "ok" and octets is not None:
        await asyncio.to_thread(_garder_partagee, cle, z, x, y, octets)
        return _servie(octets, "partagee")
    if etat == "absente":
        _table_noter(ABSENTES_PARTAGEES, clef)
    elif etat == "limite":
        _reculer(_duree_recul(attente))
    elif etat != "occupee":
        _reculer(_RECUL_DEFAUT_S)
    return None


async def servir(cle: str, z: str, x: str, y: str) -> Response:
    """La tuile demandée, une fois la session vérifiée par la route. Dans
    l'ordre : validation, le service partagé (s'il est réglé : tuile gardée, puis
    service), disque, tuiles gardées, retenue absente, Olympus. Olympus en recul
    ou client occupé : `502` sans attendre, rien n'est retenu."""
    valide = valider(cle, z, x, y)
    if valide is None:
        return Response(status_code=404, headers={"Cache-Control": _NO_STORE})
    cle, zi, xi, yi = valide

    # Lot « rr-tuiles-adresse-publique » : le service partagé d'abord ; vide, il n'existe pas.
    if _partage_actif():
        reponse = await _servir_partagee(cle, zi, xi, yi)
        if reponse is not None:
            return reponse

    octets = await asyncio.to_thread(_lire, _chemin(settings.TILES_DIR, cle, zi, xi, yi))
    if octets is not None:
        return _servie(octets, "disque")

    gardee = _chemin(settings.TILES_CACHE_DIR, cle, zi, xi, yi)
    octets = await asyncio.to_thread(_lire, gardee)
    if octets is not None:
        return await _servir_gardee(cle, zi, xi, yi, gardee, octets)

    if _est_retenue(cle, zi, xi, yi):
        return _absente()

    etat, octets = await _demander(cle, zi, xi, yi)
    if etat == "absente":
        _retenir(cle, zi, xi, yi)
        return _absente()
    if etat != "ok" or octets is None:
        return Response(status_code=502, headers={"Cache-Control": _NO_STORE})
    await asyncio.to_thread(_garder, cle, zi, xi, yi, octets)
    return _servie(octets, "olympus")
