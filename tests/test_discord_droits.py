"""Lot « Prévenir la mission » (rr-v1.2.0+13) : les permissions Discord et les choix du bouton
(`app/discord_droits.py`), hors ligne -- ni base, ni réseau. Discord est une doublure de
`discord_rsvp._bot_request`, le seul point que le module lit. Aucun identifiant réel : des identifiants
fictifs de 18 chiffres.

1. `test_administrateur_tout` -- un rôle `ADMINISTRATOR` : toutes les permissions, malgré un overwrite qui refuse ;
2. `test_proprietaire_tout` -- le propriétaire du serveur, sans rôle : toutes ;
3. `test_ordre_des_overwrites` -- `@everyone` refuse `VIEW_CHANNEL`, un rôle l'accorde, le membre refuse
   `SEND_MESSAGES` : voit, n'écrit pas ;
4. `test_roles_cumules` -- un rôle refuse `SEND_MESSAGES`, un autre l'accorde dans le même salon : l'accord gagne ;
5. `test_sans_voir_rien` -- `SEND_MESSAGES` accordé sans `VIEW_CHANNEL` : 0 pour le salon ;
6. `test_choix_salons` -- les types 0 et 5 gardés, 2, 4, 13 et 15 écartés ; le salon où le bot n'écrit pas et celui
   que le déposant ne voit pas écartés ; l'ordre ; un déposant hors serveur : aucun salon ;
7. `test_choix_roles_et_cache` -- `@everyone` et un rôle géré écartés ; un rôle non mentionnable écarté, puis gardé
   quand le bot a `MENTION_EVERYONE` ; le tri par nom ; deux appels en moins de 60 s : une seule lecture du serveur,
   des salons et du membre du bot, deux du membre du déposant.

`FauxDiscord` et `monde_discord` servent aussi `test_depots.py` (les routes « Prévenir la mission »).
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest

from app import discord_droits as dd
from app import discord_rsvp
from app.config import settings
from app.discord_droits import ADMINISTRATOR, MENTION_EVERYONE, SEND_MESSAGES, VIEW_CHANNEL

# Des identifiants fictifs. Le serveur : son identifiant est celui de son rôle `@everyone`.
SERVEUR_ID = "900000000000000001"
BOT_ID = "900000000000000010"
MEMBRE_ID = "900000000000000020"
PROPRIO_ID = "900000000000000030"

R_ADMIN = "910000000000000001"
R_A = "910000000000000002"
R_B = "910000000000000003"
R_BOT = "910000000000000004"
R_GERE = "910000000000000005"
R_FERME = "910000000000000006"
R_ESCADRILLE = "910000000000000007"
R_MENTION = "910000000000000008"

C_PUBLIC = "920000000000000001"
C_PRIVE = "920000000000000002"
C_SANS_TOUS = "920000000000000003"

# Les deux droits d'un salon ordinaire, donnés à `@everyone`.
VOIR_ECRIRE = VIEW_CHANNEL | SEND_MESSAGES


def role(id_, nom, perms=0, *, managed=False, mentionable=False) -> dict:
    """Un rôle de `GET /guilds/{g}` : les permissions sont une chaîne, comme chez Discord."""
    return {"id": id_, "name": nom, "permissions": str(perms), "managed": managed, "mentionable": mentionable}


def overwrite(id_, *, type_=0, allow=0, deny=0) -> dict:
    return {"id": id_, "type": type_, "allow": str(allow), "deny": str(deny)}


def serveur(roles=(), *, proprietaire=PROPRIO_ID, everyone=VOIR_ECRIRE) -> dict:
    return {"id": SERVEUR_ID, "owner_id": proprietaire,
            "roles": [role(SERVEUR_ID, "@everyone", everyone), *roles]}


def membre(id_=MEMBRE_ID, roles=()) -> dict:
    return {"user": {"id": id_}, "roles": list(roles)}


def salon(id_, nom, *, type_=0, position=0, overwrites=()) -> dict:
    return {"id": id_, "name": nom, "type": type_, "position": position, "permission_overwrites": list(overwrites)}


# --- 1 à 5 : l'algorithme -----------------------------------------------------------------------


def test_administrateur_tout():
    s = serveur([role(R_ADMIN, "Admin", ADMINISTRATOR)])
    # Le salon refuse tout à `@everyone`, au rôle et au membre : un administrateur n'en tient pas compte.
    c = salon(C_PUBLIC, "x", overwrites=[
        overwrite(SERVEUR_ID, deny=VOIR_ECRIRE), overwrite(R_ADMIN, deny=VOIR_ECRIRE),
        overwrite(MEMBRE_ID, type_=1, deny=VOIR_ECRIRE)])
    p = dd.permissions(s, membre(roles=[R_ADMIN]), c)
    for droit in (ADMINISTRATOR, VIEW_CHANNEL, SEND_MESSAGES, MENTION_EVERYONE):
        assert p & droit
    assert dd.permissions(s, membre(roles=[R_ADMIN])) & MENTION_EVERYONE


def test_proprietaire_tout():
    s = serveur(everyone=0)
    c = salon(C_PUBLIC, "x", overwrites=[overwrite(SERVEUR_ID, deny=VOIR_ECRIRE)])
    p = dd.permissions(s, membre(PROPRIO_ID), c)
    for droit in (ADMINISTRATOR, VIEW_CHANNEL, SEND_MESSAGES, MENTION_EVERYONE):
        assert p & droit
    # Un autre membre, sans rôle, n'a rien de tout cela.
    assert dd.permissions(s, membre(), c) == 0


def test_ordre_des_overwrites():
    s = serveur([role(R_A, "A")], everyone=VOIR_ECRIRE)
    c = salon(C_PUBLIC, "x", overwrites=[
        overwrite(SERVEUR_ID, deny=VIEW_CHANNEL),              # `@everyone` refuse de voir…
        overwrite(R_A, allow=VIEW_CHANNEL),                    # …un rôle du membre l'accorde…
        overwrite(MEMBRE_ID, type_=1, deny=SEND_MESSAGES)])    # …le membre se refuse l'écriture.
    p = dd.permissions(s, membre(roles=[R_A]), c)
    assert p & VIEW_CHANNEL and not p & SEND_MESSAGES
    # Sans le rôle, `@everyone` l'emporte : le salon est invisible, donc 0.
    assert dd.permissions(s, membre(), c) == 0


def test_roles_cumules():
    s = serveur([role(R_A, "A"), role(R_B, "B")], everyone=VOIR_ECRIRE)
    c = salon(C_PUBLIC, "x", overwrites=[overwrite(R_A, deny=SEND_MESSAGES), overwrite(R_B, allow=SEND_MESSAGES)])
    p = dd.permissions(s, membre(roles=[R_A, R_B]), c)
    assert p & VIEW_CHANNEL and p & SEND_MESSAGES          # l'accord gagne, quel que soit l'ordre
    assert dd.permissions(s, membre(roles=[R_B, R_A]), c) & SEND_MESSAGES
    # Le refus seul retire l'écriture.
    assert not dd.permissions(s, membre(roles=[R_A]), c) & SEND_MESSAGES


def test_sans_voir_rien():
    s = serveur(everyone=0)
    c = salon(C_PUBLIC, "x", overwrites=[overwrite(SERVEUR_ID, allow=SEND_MESSAGES | MENTION_EVERYONE)])
    assert dd.permissions(s, membre(), c) == 0
    # Hors salon, les permissions de base ne portent que ce que les rôles donnent.
    assert dd.permissions(s, membre()) == 0


# --- La doublure de Discord ---------------------------------------------------------------------


class Reponse:
    def __init__(self, statut, corps=None):
        self.status_code, self._corps = statut, corps

    def json(self):
        if isinstance(self._corps, Exception):
            raise self._corps
        return self._corps


class FauxDiscord:
    """Doublure de `discord_rsvp._bot_request` : le serveur, ses salons, ses membres (par identifiant ; un identifiant
    absent est un 404) et ce que rend l'envoi. `appels` note chaque requête ; `messages`, les corps envoyés ;
    `effaces`, les chemins des messages effacés (lot « Supprimer un partage »), que rend `effacement`."""

    def __init__(self, serveur_, salons, membres):
        self.serveur, self.salons, self.membres = serveur_, salons, membres
        self.appels: list = []
        self.messages: list = []
        self.envoi = Reponse(200, {"id": "930000000000000001"})
        self.effaces: list = []
        self.effacement = Reponse(204)
        self.indisponible = False
        self.code_404 = 10007   # le 404 d'un membre : 10007 = membre inconnu

    async def __call__(self, methode, chemin, *, json_body=None):
        self.appels.append((methode, chemin, json_body))
        if self.indisponible:
            return None
        g = f"/guilds/{settings.DISCORD_GUILD_ID}"
        if methode == "GET" and chemin == g:
            return Reponse(200, self.serveur)
        if methode == "GET" and chemin == f"{g}/channels":
            return Reponse(200, self.salons)
        if methode == "GET" and chemin == "/users/@me":
            return Reponse(200, {"id": BOT_ID})
        if methode == "GET" and chemin.startswith(f"{g}/members/"):
            m = self.membres.get(chemin.rsplit("/", 1)[1])
            return Reponse(200, m) if m is not None else Reponse(404, {"code": self.code_404})
        if methode == "POST" and chemin.startswith("/channels/") and chemin.endswith("/messages"):
            self.messages.append((chemin, json_body))
            return self.envoi
        if methode == "DELETE" and chemin.startswith("/channels/") and "/messages/" in chemin:
            self.effaces.append(chemin)
            return self.effacement
        raise AssertionError(f"requête inattendue : {methode} {chemin}")

    def lectures(self, chemin) -> int:
        return sum(1 for m, c, _ in self.appels if m == "GET" and c == chemin)


def monde_discord(monkeypatch, serveur_, salons, membres) -> FauxDiscord:
    """Pose la doublure à la place de `discord_rsvp._bot_request` et vide le cache du module."""
    monkeypatch.setattr(settings, "DISCORD_GUILD_ID", SERVEUR_ID)
    faux = FauxDiscord(serveur_, salons, membres)
    monkeypatch.setattr(discord_rsvp, "_bot_request", faux)
    dd.vider_cache()
    return faux


@pytest.fixture(autouse=True)
def _cache_vide():
    dd.vider_cache()
    yield
    dd.vider_cache()


# --- 6 et 7 : les choix -------------------------------------------------------------------------


def test_choix_salons(monkeypatch):
    s = serveur([role(R_BOT, "Bot", managed=True)])
    salons = [
        salon("920000000000000011", "salon-b", position=1),
        salon("920000000000000012", "salon-a", position=1),
        salon("920000000000000013", "salon-z", position=0),
        salon("920000000000000014", "annonces", type_=5, position=2),
        salon("920000000000000021", "vocal", type_=2),
        salon("920000000000000022", "categorie", type_=4),
        salon("920000000000000023", "scene", type_=13),
        salon("920000000000000024", "forum", type_=15),
        # Le bot n'y écrit pas : son rôle se l'est vu refuser ; le déposant, lui, le voit.
        salon("920000000000000031", "bot-muet", overwrites=[overwrite(R_BOT, deny=SEND_MESSAGES)]),
        # Le déposant ne le voit pas ; le bot, si.
        salon("920000000000000032", "secret", overwrites=[
            overwrite(SERVEUR_ID, deny=VIEW_CHANNEL), overwrite(R_BOT, allow=VIEW_CHANNEL)]),
    ]
    faux = monde_discord(monkeypatch, s, salons, {BOT_ID: membre(BOT_ID, [R_BOT]), MEMBRE_ID: membre()})
    choix = asyncio.run(dd.choix_pour(int(MEMBRE_ID)))
    # Triés par position, puis par nom.
    assert [x["nom"] for x in choix["salons"]] == ["salon-z", "salon-a", "salon-b", "annonces"]
    assert choix["salons"][0] == {"id": "920000000000000013", "nom": "salon-z"}

    # Un déposant qui n'est pas membre du serveur (404, code 10007) : ni salon ni rôle.
    del faux.membres[MEMBRE_ID]
    hors = asyncio.run(dd.choix_pour(int(MEMBRE_ID)))
    assert hors["salons"] == [] and hors["roles"] == []
    # Tout autre 404 (ici « serveur inconnu », 10004) est une lecture qui échoue, jamais « hors serveur ».
    faux.code_404 = 10004
    with pytest.raises(dd.DiscordIndisponible):
        asyncio.run(dd.choix_pour(int(MEMBRE_ID)))
    faux.code_404 = 10007

    # Une lecture qui échoue est une exception, jamais une liste vide.
    faux.indisponible = True
    dd.vider_cache()
    with pytest.raises(dd.DiscordIndisponible):
        asyncio.run(dd.choix_pour(int(MEMBRE_ID)))
    faux.indisponible = False
    faux.serveur = None   # un corps de la mauvaise forme
    with pytest.raises(dd.DiscordIndisponible):
        asyncio.run(dd.choix_pour(int(MEMBRE_ID)))


def test_choix_roles_et_cache(monkeypatch):
    s = serveur([
        role(R_BOT, "Bot", managed=True, mentionable=True),
        role(R_GERE, "Integration", managed=True, mentionable=True),
        role(R_B, "bravo", mentionable=True),
        role(R_A, "Alpha", mentionable=True),
        role(R_FERME, "Officiers"),
        role(R_ESCADRILLE, "charlie", mentionable=True),
    ])
    faux = monde_discord(monkeypatch, s, [salon(C_PUBLIC, "general")],
                         {BOT_ID: membre(BOT_ID, [R_BOT]), MEMBRE_ID: membre()})
    # L'horloge du cache : celle du module, patchée (pas `time.monotonic` du processus, que `asyncio` lit aussi).
    horloge = {"t": 1000.0}
    monkeypatch.setattr(dd, "time", SimpleNamespace(monotonic=lambda: horloge["t"]))
    dd.vider_cache()

    # `@everyone`, le rôle géré et le rôle non mentionnable sont écartés ; le tri ignore la casse.
    choix = asyncio.run(dd.choix_pour(int(MEMBRE_ID)))
    assert [r["nom"] for r in choix["roles"]] == ["Alpha", "bravo", "charlie"]

    # Deux appels en moins de 60 s : le serveur, les salons et le membre du bot se lisent une fois, l'identifiant du
    # bot aussi ; le membre du déposant se relit à chaque appel.
    g = f"/guilds/{SERVEUR_ID}"
    asyncio.run(dd.choix_pour(int(MEMBRE_ID)))
    assert faux.lectures(g) == 1 and faux.lectures(f"{g}/channels") == 1
    assert faux.lectures("/users/@me") == 1 and faux.lectures(f"{g}/members/{BOT_ID}") == 1
    assert faux.lectures(f"{g}/members/{MEMBRE_ID}") == 2

    # Le cache vaut 60 s : à +59 s il tient encore, à +61 s le serveur, les salons et le membre du bot se relisent
    # (l'identifiant du bot, non : il vit autant que le processus).
    horloge["t"] = 1059.0
    asyncio.run(dd.choix_pour(int(MEMBRE_ID)))
    assert faux.lectures(g) == 1 and faux.lectures(f"{g}/channels") == 1
    horloge["t"] = 1061.0
    asyncio.run(dd.choix_pour(int(MEMBRE_ID)))
    assert faux.lectures(g) == 2 and faux.lectures(f"{g}/channels") == 2
    assert faux.lectures(f"{g}/members/{BOT_ID}") == 2 and faux.lectures("/users/@me") == 1
    # Une lecture qui échoue (`None`) ne laisse rien en cache : la suivante relit, puis le cache reprend.
    horloge["t"] = 1200.0
    faux.indisponible = True
    with pytest.raises(dd.DiscordIndisponible):
        asyncio.run(dd.choix_pour(int(MEMBRE_ID)))
    faux.indisponible = False
    avant = faux.lectures(g)
    asyncio.run(dd.choix_pour(int(MEMBRE_ID)))
    assert faux.lectures(g) == avant + 1
    asyncio.run(dd.choix_pour(int(MEMBRE_ID)))
    assert faux.lectures(g) == avant + 1

    # Le bot reçoit `MENTION_EVERYONE` au niveau du serveur : le rôle non mentionnable est gardé (le cache vidé).
    s["roles"].append(role(R_MENTION, "Mention", MENTION_EVERYONE))
    faux.membres[BOT_ID] = membre(BOT_ID, [R_BOT, R_MENTION])
    dd.vider_cache()
    choix = asyncio.run(dd.choix_pour(int(MEMBRE_ID)))
    assert [r["nom"] for r in choix["roles"]] == ["Alpha", "bravo", "charlie", "Mention", "Officiers"]
    ids = [r["id"] for r in choix["roles"]]
    assert R_FERME in ids and R_GERE not in ids and SERVEUR_ID not in ids
