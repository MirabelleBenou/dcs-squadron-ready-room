"""Lot « Poster sur Discord » (rr-v1.2.0+13) : les permissions Discord et les lectures qui disent où le bot peut
écrire, qui peut le voir et quel rôle il peut mentionner. Aucune route ici : `app/depots.py` s'en sert.

- `permissions(serveur, membre, salon=None)` : pure, l'algorithme de Discord (permissions de base du membre, puis
  les overwrites du salon : `@everyone`, les rôles du membre cumulés, le membre). Les permissions de Discord sont
  des chaînes d'entiers ; elles se convertissent ici.
- les lectures : `GET /guilds/{g}` (rôles, propriétaire), `GET /guilds/{g}/channels`, `GET /users/@me` (le bot),
  `GET /guilds/{g}/members/{id}`. Un cache de 60 s tient le serveur, les salons et le membre du bot ; l'identifiant du
  bot vit autant que le processus ; le membre du déposant se relit toujours. Une lecture qui ne répond pas, ou hors
  2xx, lève `DiscordIndisponible` : jamais un `None` silencieux.
- `choix_pour(profile_id, joindre=False, restreint=False)` : les salons et les rôles proposés ;
  `role_mentionnable_dans(role_id, salon_id, deposant=None)` : le contrôle du `POST`, dans le salon choisi.

Lot « L'accès de tout le serveur » : pour un déposant qui n'entre que par l'ouverture à tout le serveur
(`restreint`), le bot ne fait rien que la personne ne puisse faire elle-même sur Discord.

Le module ne lit `discord_rsvp._bot_request` qu'à l'appel (`discord_rsvp` importe `app.depots`, qui importe ce
module) : un seul point que les tests doublent."""
from __future__ import annotations

import time
from datetime import datetime, timezone

from app.config import settings

ADMINISTRATOR = 1 << 3
VIEW_CHANNEL = 1 << 10
SEND_MESSAGES = 1 << 11
ATTACH_FILES = 1 << 15
MENTION_EVERYONE = 1 << 17

# Tous les bits : ce que Discord rend à un propriétaire ou à un administrateur.
TOUTES = (1 << 64) - 1

# Les salons texte : 0 = texte, 5 = annonces.
TYPES_SALON = (0, 5)
# Le type d'un overwrite : 0 = un rôle, 1 = un membre.
_OW_ROLE, _OW_MEMBRE = 0, 1

DUREE_CACHE_S = 60.0


class DiscordIndisponible(Exception):
    """Discord ne répond pas, ou répond hors 2xx (ou d'une forme illisible) à une lecture."""


# --- Les permissions ------------------------------------------------------------------------


def _entier(valeur) -> int:
    """Une permission de Discord (une chaîne d'entier, parfois un entier) en entier ; 0 quand elle manque."""
    try:
        return int(valeur or 0)
    except (TypeError, ValueError):
        return 0


def _appliquer(perms: int, overwrite: dict | None) -> int:
    """Un overwrite : les refus d'abord, puis les accords."""
    if not overwrite:
        return perms
    return (perms & ~_entier(overwrite.get("deny"))) | _entier(overwrite.get("allow"))


def permissions(serveur: dict, membre: dict, salon: dict | None = None) -> int:
    """Les permissions d'un membre dans le serveur, et dans `salon` s'il est donné -- l'algorithme de Discord.

    `serveur` : l'objet de `GET /guilds/{g}` (`id`, `owner_id`, `roles` avec `id` et `permissions`) ; `membre` :
    celui de `GET /guilds/{g}/members/{id}` (`roles`, `user.id`) ; `salon` : un salon de `GET /guilds/{g}/channels`
    (`permission_overwrites`). Le propriétaire et l'administrateur ont tout. Sans `VIEW_CHANNEL` dans le salon,
    rien d'autre : 0."""
    id_serveur = str(serveur.get("id", ""))
    roles = {str(r.get("id")): r for r in serveur.get("roles") or []}
    ids_roles = [str(r) for r in membre.get("roles") or []]
    id_membre = str((membre.get("user") or {}).get("id", ""))

    # Les permissions de base : `@everyone` (son identifiant est celui du serveur), puis chaque rôle du membre.
    base = _entier((roles.get(id_serveur) or {}).get("permissions"))
    for id_role in ids_roles:
        base |= _entier((roles.get(id_role) or {}).get("permissions"))
    est_proprietaire = bool(id_membre) and id_membre == str(serveur.get("owner_id", ""))
    if est_proprietaire or base & ADMINISTRATOR:
        return TOUTES
    if salon is None:
        return base

    overwrites = {
        (_entier(o.get("type")), str(o.get("id"))): o for o in salon.get("permission_overwrites") or []
    }
    perms = _appliquer(base, overwrites.get((_OW_ROLE, id_serveur)))
    # Les rôles du membre se cumulent : tous les refus, puis tous les accords.
    refus = accord = 0
    for id_role in ids_roles:
        o = overwrites.get((_OW_ROLE, id_role))
        if o:
            refus |= _entier(o.get("deny"))
            accord |= _entier(o.get("allow"))
    perms = (perms & ~refus) | accord
    perms = _appliquer(perms, overwrites.get((_OW_MEMBRE, id_membre)))
    if not perms & VIEW_CHANNEL:
        return 0
    return perms


def en_exclusion(membre: dict) -> bool:
    """Le membre est-il exclu temporairement (`communication_disabled_until` à venir) ? Discord ne lui laisse alors
    que voir et lire, hors propriétaire et administrateur. Une date illisible vaut exclu."""
    fin = membre.get("communication_disabled_until")
    if not fin:
        return False
    try:
        return datetime.fromisoformat(fin) > datetime.now(timezone.utc)
    except (TypeError, ValueError):
        return True


# --- Les lectures ---------------------------------------------------------------------------

# chemin -> (instant de la lecture, valeur) ; l'App tourne en un seul processus (`entrypoint.sh`).
_cache: dict[str, tuple[float, object]] = {}
_id_bot: str | None = None


def vider_cache() -> None:
    """Oublie le cache et l'identifiant du bot (les tests, entre deux cas)."""
    global _id_bot
    _cache.clear()
    _id_bot = None


async def _lire(chemin: str):
    """`GET chemin` par `discord_rsvp._bot_request`, lu à l'appel : la réponse, ou `DiscordIndisponible`."""
    from app import discord_rsvp

    reponse = await discord_rsvp._bot_request("GET", chemin)
    if reponse is None:
        raise DiscordIndisponible("Discord ne répond pas")
    return reponse


def _corps(reponse, forme: type):
    """Le JSON d'une réponse 2xx, de la forme attendue ; sinon `DiscordIndisponible`."""
    if not 200 <= reponse.status_code < 300:
        raise DiscordIndisponible(f"Discord a répondu {reponse.status_code}")
    try:
        corps = reponse.json()
    except ValueError:
        raise DiscordIndisponible("Réponse de Discord illisible")
    if not isinstance(corps, forme):
        raise DiscordIndisponible("Réponse de Discord inattendue")
    return corps


async def _en_cache(chemin: str, forme: type):
    maintenant = time.monotonic()
    pris = _cache.get(chemin)
    if pris is not None and maintenant - pris[0] < DUREE_CACHE_S:
        return pris[1]
    valeur = _corps(await _lire(chemin), forme)
    _cache[chemin] = (maintenant, valeur)
    return valeur


async def _serveur() -> dict:
    return await _en_cache(f"/guilds/{settings.DISCORD_GUILD_ID}", dict)


async def _salons() -> list:
    return await _en_cache(f"/guilds/{settings.DISCORD_GUILD_ID}/channels", list)


async def _identifiant_du_bot() -> str:
    """Pour la vie du processus : le bot ne change pas de compte."""
    global _id_bot
    if _id_bot is None:
        corps = _corps(await _lire("/users/@me"), dict)
        if not corps.get("id"):
            raise DiscordIndisponible("Réponse de Discord inattendue")
        _id_bot = str(corps["id"])
    return _id_bot


async def _membre_du_bot() -> dict:
    return await _en_cache(f"/guilds/{settings.DISCORD_GUILD_ID}/members/{await _identifiant_du_bot()}", dict)


# Le code de Discord d'un membre inconnu du serveur : seul ce 404 vaut « hors serveur ».
_MEMBRE_INCONNU = 10007


def _code_404(reponse) -> int | None:
    try:
        corps = reponse.json()
    except ValueError:
        return None
    return corps.get("code") if isinstance(corps, dict) else None


async def _membre_du_deposant(profile_id: int) -> dict | None:
    """Le membre du déposant, toujours relu ; `None` quand il n'est pas membre du serveur (404, code 10007)."""
    reponse = await _lire(f"/guilds/{settings.DISCORD_GUILD_ID}/members/{profile_id}")
    if reponse.status_code == 404 and _code_404(reponse) == _MEMBRE_INCONNU:
        return None   # tout autre 404 (serveur inconnu, 10004…) est une lecture qui échoue, via `_corps`
    membre = dict(_corps(reponse, dict))
    membre.setdefault("user", {"id": str(profile_id)})
    return membre


# --- Les choix ------------------------------------------------------------------------------


async def choix_pour(profile_id: int, *, joindre: bool = False, restreint: bool = False) -> dict:
    """`{"salons": [{id, nom}], "roles": [{id, nom}]}`.

    Salons : texte (0) ou annonces (5), où le bot a `VIEW_CHANNEL` et `SEND_MESSAGES` et que le déposant voit ;
    triés par `position` puis nom ; vides quand le déposant n'est pas membre du serveur. Avec `joindre` (lot « Le
    briefing PDF d'un évènement »), le bot doit aussi avoir `ATTACH_FILES` dans le salon. Rôles : hors `@everyone`
    et hors rôles gérés (bots, intégrations), `mentionable` ou le bot a `MENTION_EVERYONE` au niveau du serveur ;
    triés par nom, sans tenir compte de la casse. Un déposant hors du serveur : ni salon ni rôle.

    Avec `restreint`, en plus : le déposant a lui-même, dans le salon, les permissions demandées au bot ; un rôle
    non `mentionable` demande qu'il ait lui aussi `MENTION_EVERYONE` au niveau du serveur ; exclu temporairement,
    il n'a ni salon ni rôle ; et le résultat porte `deposant`, son membre déjà lu, pour `role_mentionnable_dans`."""
    serveur = await _serveur()
    salons = await _salons()
    bot = await _membre_du_bot()
    deposant = await _membre_du_deposant(profile_id)

    ecrire = VIEW_CHANNEL | SEND_MESSAGES | (ATTACH_FILES if joindre else 0)
    # Restreint et exclu temporairement : la personne ne peut rien écrire, le bot non plus pour elle.
    muet = (restreint and deposant is not None and en_exclusion(deposant)
            and not permissions(serveur, deposant) & ADMINISTRATOR)
    proposes = []
    if deposant is not None and not muet:
        for salon in salons:
            if _entier(salon.get("type")) not in TYPES_SALON:
                continue
            if permissions(serveur, bot, salon) & ecrire != ecrire:
                continue
            exige = ecrire if restreint else VIEW_CHANNEL
            if permissions(serveur, deposant, salon) & exige != exige:
                continue
            proposes.append(salon)
    proposes.sort(key=lambda s: (_entier(s.get("position")), str(s.get("name", "")).casefold()))

    id_serveur = str(serveur.get("id", ""))
    mentionne_tout = bool(permissions(serveur, bot) & MENTION_EVERYONE)
    if restreint and deposant is not None:
        mentionne_tout = mentionne_tout and bool(permissions(serveur, deposant) & MENTION_EVERYONE)
    roles = [] if deposant is None or muet else [   # un déposant hors du serveur ne reçoit rien
        r for r in serveur.get("roles") or []
        if str(r.get("id")) != id_serveur and not r.get("managed")
        and (r.get("mentionable") or mentionne_tout)
    ]
    roles.sort(key=lambda r: str(r.get("name", "")).casefold())
    choix = {
        "salons": [{"id": str(s["id"]), "nom": str(s.get("name", ""))} for s in proposes],
        "roles": [{"id": str(r["id"]), "nom": str(r.get("name", ""))} for r in roles],
    }
    if restreint:
        choix["deposant"] = deposant
    return choix


async def role_mentionnable_dans(role_id: str, salon_id: str, *, deposant: dict | None = None) -> bool:
    """Le bot peut-il mentionner ce rôle dans ce salon ? Oui si le rôle est `mentionable`, ou si le bot a
    `MENTION_EVERYONE` DANS ce salon (les overwrites du salon comptent). `deposant`, pour un envoi restreint :
    il faut alors qu'il ait lui aussi `MENTION_EVERYONE` dans ce salon."""
    serveur = await _serveur()
    role = next((r for r in serveur.get("roles") or [] if str(r.get("id")) == role_id), None)
    if role is None:
        return False
    if role.get("mentionable"):
        return True
    salon = next((s for s in await _salons() if str(s.get("id")) == salon_id), None)
    if salon is None:
        return False
    if not permissions(serveur, await _membre_du_bot(), salon) & MENTION_EVERYONE:
        return False
    return deposant is None or bool(permissions(serveur, deposant, salon) & MENTION_EVERYONE)
