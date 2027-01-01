"""Lot « Rejoindre une escadrille depuis Discord », premier lot : « Libre » (`app/rejoindre.py`).

Hors ligne -- ni base, ni réseau, ni navigateur : la base est la doublure en mémoire de `test_escadrilles_amies`,
augmentée des lectures du lot ; Discord est une doublure de `discord_rsvp._bot_request`. Identifiants fictifs.

La garde (chaque motif, chaque permission) ; chaque clic relit la base et un serveur frais ; deux gestes
concurrents d'une même personne ; Discord qui refuse ou se tait ; l'appel qui ne défait pas un geste ; le chef qui
quitte et revient ; le règlement non accepté ; les `custom_id` forgés ; `/readyroom` ; le message et les routes.
"""
from __future__ import annotations

import asyncio
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import httpx
import pytest
from fastapi import HTTPException
from sqlalchemy.dialects import postgresql
from sqlalchemy.sql.dml import Delete, Insert

import app.auth as auth_mod
import app.command.api as command_api
from app import appel, discord_droits, discord_rsvp, effectif, rejoindre, squadron, taches
from app.config import settings
from app.models import Reglage, RoleCapability, Squadron, SquadronMembership
from test_escadrilles_amies import _Mem, _Res
from test_planif_prive import ADMIN, _admins

GUILDE = "900000000000000001"
BOT = "900000000000000002"
R_BOT = "900000000000000010"
R_ALPHA = "900000000000000011"
R_BRAVO = "900000000000000012"
R_PORTE = "900000000000000013"
PILOTE = 900000000000000101
AUTRE = 900000000000000102
BASE = "https://rr.example.test"
GESTION = str(rejoindre.MANAGE_ROLES | rejoindre.VIEW_CHANNEL | rejoindre.SEND_MESSAGES | rejoindre.EMBED_LINKS)


def _sql(stmt):
    comp = stmt.compile(dialect=postgresql.dialect())
    return str(comp), comp.params


class _Base(_Mem):
    """`_Mem` et les lectures du lot."""

    def __init__(self):
        super().__init__()
        self.reglages: dict[str, str] = {}

    def escadrille(self, id_, designation, role=None, entree="libre", **kw):
        super().escadrille(id_, designation, role, **kw)
        self.squadrons[id_].entree_discord = entree

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_a):
        return False

    async def execute(self, stmt):
        if isinstance(stmt, (Insert, Delete)) and stmt.table.name == "reglage":
            _s, p = _sql(stmt)
            if isinstance(stmt, Delete):
                self.reglages.pop(next(iter(p.values())), None)
            else:
                self.reglages[p["cle"]] = p["valeur"]
            return None
        if isinstance(stmt, (Insert, Delete)):
            return await super().execute(stmt)
        sql, p = _sql(stmt)
        noms = [d["name"] for d in stmt.column_descriptions]
        entite = stmt.column_descriptions[0]["entity"]
        if entite is Reglage:
            cle = next(iter(p.values()))
            return _Res([self.reglages[cle]] if cle in self.reglages else [])
        if entite is RoleCapability:
            if noms == ["role_id", "capability"]:
                return _Res(sorted(self.capacites))
            return _Res(r for r, c in self.capacites if c == p["capability_1"])
        if entite is Squadron and noms == ["discord_role_id"]:
            return _Res(s.discord_role_id for s in self.squadrons.values() if s.amie and s.discord_role_id)
        if entite is Squadron and noms == ["id"] and "entree_discord" in sql:
            return _Res((s.id,) for s in self.squadrons.values() if s.entree_discord == "libre")
        if entite is SquadronMembership:
            ouvertes = [m for m in self.memberships if m.ended_at is None]
            if noms == ["profile_id"] and "role = " in sql:   # le poste reporté est-il tenu ?
                return _Res(
                    m.profile_id for m in ouvertes
                    if m.squadron_id == p["squadron_id_1"] and m.role == p["role_1"]
                )
            if noms == ["role"]:   # le rang de l'appartenance close la plus récente
                closes = [m for m in self.memberships if m.ended_at is not None
                          and m.profile_id == p["profile_id_1"] and m.squadron_id == p["squadron_id_1"]]
                closes.sort(key=lambda m: m.ended_at, reverse=True)
                return _Res(m.role for m in closes[:1])
            if noms == ["SquadronMembership"] and "squadron_id = " in sql:
                return _Res(
                    m for m in ouvertes
                    if m.profile_id == p["profile_id_1"] and m.squadron_id == p["squadron_id_1"]
                )
        return await super().execute(stmt)

    def ouvertes_de(self, pid):
        return sorted((m.squadron_id, m.role) for m in self.memberships if m.profile_id == pid and m.ended_at is None)


def _role(id_, position, permissions=0, **kw):
    return {"id": id_, "position": position, "permissions": str(permissions), "managed": False, **kw}


class _Discord:
    """Le serveur, ses membres et ses messages ; `panne` : (méthode, fragment du chemin) -> statut ou `None`."""

    def __init__(self):
        self.roles = [
            _role(GUILDE, 0, rejoindre.VIEW_CHANNEL), _role(R_BOT, 50, GESTION),
            _role(R_ALPHA, 10), _role(R_BRAVO, 11), _role(R_PORTE, 5),
        ]
        self.membres: dict[int, dict] = {}
        self.membre(PILOTE, [])
        self.salons = [{"id": "11", "name": "annonces", "type": 0, "position": 1},
                       {"id": "22", "name": "general", "type": 0, "position": 2},
                       {"id": "33", "name": "vocal", "type": 2, "position": 3}]
        self.appels: list[tuple] = []
        self.pannes: dict[tuple[str, str], int | None] = {}
        self.messages = 0

    def membre(self, uid, roles, **kw):
        self.membres[uid] = {"roles": list(roles), "nick": None, "user": {"id": str(uid), "username": f"u{uid}"}, **kw}

    def role(self, id_):
        return next(r for r in self.roles if r["id"] == id_)

    def ecritures(self):
        return [(m, c) for m, c, _j, _motif in self.appels if m != "GET"]

    async def __call__(self, method, path, *, json_body=None, fichier=None, delai=10.0, motif=None):
        self.appels.append((method, path, json_body, motif))
        await asyncio.sleep(0)
        for (methode, fragment), statut in self.pannes.items():
            if methode == method and fragment in path:
                return None if statut is None else httpx.Response(statut, json={})
        parties = path.strip("/").split("/")
        if method == "GET":
            if path == "/users/@me":
                return httpx.Response(200, json={"id": BOT})
            if path == f"/guilds/{GUILDE}":
                return httpx.Response(200, json={"id": GUILDE, "owner_id": "1", "roles": [dict(r) for r in self.roles]})
            if path == f"/guilds/{GUILDE}/channels":
                return httpx.Response(200, json=self.salons)
            if parties[-1] == BOT:
                return httpx.Response(200, json={"roles": [R_BOT], "user": {"id": BOT}})
            return httpx.Response(200, json=json.loads(json.dumps(self.membres[int(parties[-1])])))
        if parties[0] == "guilds":
            membre = self.membres[int(parties[3])]
            autres = [r for r in membre["roles"] if r != parties[5]]
            membre["roles"] = autres + ([parties[5]] if method == "PUT" else [])
            return httpx.Response(204)
        if method == "POST":
            self.messages += 1
            return httpx.Response(200, json={"id": f"m{self.messages}"})
        return httpx.Response(204 if method == "DELETE" else 200, json=None if method == "DELETE" else {})


@pytest.fixture
def monde(monkeypatch):
    _admins(monkeypatch)
    for nom, valeur in (("DISCORD_GUILD_ID", GUILDE), ("DISCORD_BOT_TOKEN", "faux-jeton"),
                        ("DISCORD_PUBLIC_KEY", "cle"), ("DISCORD_CLIENT_ID", "42"), ("BASE_URL", BASE)):
        monkeypatch.setattr(settings, nom, valeur)
    monkeypatch.setattr(auth_mod, "_app_access_cache", {R_PORTE})
    monkeypatch.setattr(auth_mod, "_acces_serveur_cache", False)
    discord = _Discord()
    monkeypatch.setattr(discord_rsvp, "_bot_request", discord)
    discord_droits.vider_cache()
    base = _Base()
    base.escadrille(1, "ALPHA-11", R_ALPHA)
    base.escadrille(2, "BRAVO_22", R_BRAVO)
    base.instantane()
    demandes, taches_lancees = [], []
    monkeypatch.setattr(appel, "demander_appel", demandes.append)
    monkeypatch.setattr(taches, "lancer", taches_lancees.append)
    monkeypatch.setattr(rejoindre, "AsyncSessionLocal", lambda: base)
    squadron._ecritures_de_role.clear()
    yield base, discord, demandes, taches_lancees
    for coroutine in taches_lancees:
        coroutine.close()
    discord_droits.vider_cache()


def _membre(uid=PILOTE, roles=(), **kw):
    return {"roles": list(roles), "user": {"id": str(uid), "username": f"u{uid}"}, **kw}


def _clic(base, action, sid, uid=PILOTE, roles=(), message=None):
    return asyncio.run(rejoindre._repondre(base, action, sid, _membre(uid, roles), message, "fr"))


def _boutons(donnees):
    return [c for r in donnees["components"] for c in r["components"]]


def _menus(donnees):
    return {c["custom_id"].rsplit(":", 1)[1]: [o["value"] for o in c["options"]]
            for c in _boutons(donnees) if c["type"] == 3}


# --- La garde --------------------------------------------------------------------


def _garde(**kw):
    serveur = {"id": GUILDE, "roles": [_role(GUILDE, 0), _role(R_ALPHA, 10)]}
    for cle in ("permissions", "position", "managed"):
        if cle in kw:
            serveur["roles"][1][cle] = kw.pop(cle)
    if "de_tous" in kw:
        serveur["roles"][0]["permissions"] = str(kw.pop("de_tous"))
    arguments = {"statut": "actif", "role_id": R_ALPHA, "amie": False, "capacites": set(),
                 "serveur": serveur, "rang_du_bot": 50, **kw}
    return rejoindre.refus(**arguments)


def test_garde_chaque_motif_dans_l_ordre():
    assert _garde() is None
    assert _garde(statut="sommeil", role_id=None, amie=True) == "sommeil"
    assert _garde(role_id=None, amie=True) == "sans_role"
    assert _garde(amie=True, capacites={"command.access"}) == "amie"
    assert _garde(role_id=R_BRAVO) == "role_absent"
    assert _garde(managed=True, permissions="8") == "role_gere"
    assert _garde(permissions="8", capacites={"command.access"}) == "droits_discord"
    assert _garde(capacites={"command.access"}, position=60) == "droits_centre"
    assert _garde(capacites={"app.access", "debrief.access", "event.create"}) is None
    assert _garde(capacites={"agent.pilot"}) == "droits_centre"
    assert _garde(position=50) == "trop_haut"
    assert _garde(position=49) is None
    # Discord muet : les seuls motifs lus en base.
    assert _garde(serveur=None, capacites={"command.access"}) == "droits_centre"
    assert _garde(serveur=None, position=60) is None


def test_garde_permissions_ordinaires_et_sensibles():
    bits = [n for n in range(64) if rejoindre.ORDINAIRES >> n & 1]
    assert bits == [0, 6, 9, 10, 11, 14, 15, 16, 18, 20, 21, 25, 26, 31, 32, 35, 36, 37, 38, 39, 42, 45, 46, 49, 50]
    assert _garde(permissions=str(rejoindre.ORDINAIRES)) is None
    for bit in (1, 2, 3, 4, 5, 8, 17, 28, 29, 40, 48, 52, 62):   # PRIORITY_SPEAKER, MENTION_EVERYONE, inconnu…
        assert _garde(permissions=str(1 << bit)) == "droits_discord", bit
    # Ce que @everyone a déjà ne compte pas.
    assert _garde(permissions=str(1 << 17), de_tous=1 << 17) is None


# --- Les gestes --------------------------------------------------------------------


def test_rejoindre_donne_le_role_et_applique(monde):
    base, discord, demandes, _t = monde
    discord.membre(PILOTE, [R_PORTE], nick="Pilote")
    donnees = _clic(base, "j", 1)
    chemin = f"/guilds/{GUILDE}/members/{PILOTE}/roles/{R_ALPHA}"
    assert discord.ecritures() == [("PUT", chemin)]
    assert [m for _x, c, _j, m in discord.appels if c == chemin] == ["Ready Room : ALPHA-11"]
    assert base.ouvertes_de(PILOTE) == [(1, "member")]
    fiche = base.profiles[PILOTE]
    assert fiche.global_name == "Pilote" and set(fiche.roles_snapshot) == {R_PORTE, R_ALPHA}
    assert donnees["content"].startswith("Te voilà dans **ALPHA-11**.") and demandes == []
    # Le bouton public : le résultat seul, et le lien pour qui passe la porte.
    assert [(c["style"], c["url"]) for c in _boutons(donnees)] == [(5, BASE)]


def test_sans_la_porte_pas_de_lien_et_la_fiche_reste_a_l_effectif(monde):
    base, _discord, _d, _t = monde
    donnees = _clic(base, "j", 1)
    assert donnees["components"] == [] and base.profiles[PILOTE].archived_at is None


@pytest.mark.parametrize("change", ["fermee", "sommeil", "droits"])
def test_chaque_clic_relit_la_base_et_un_serveur_frais(monde, change):
    base, discord, _d, _t = monde
    asyncio.run(discord_droits._serveur())   # le cache de 60 s est chaud, et dit le rôle sans danger
    if change == "fermee":
        base.squadrons[1].entree_discord = "fermee"
    elif change == "sommeil":
        base.squadrons[1].status = "sommeil"
    else:
        discord.role(R_ALPHA)["permissions"] = str(discord_droits.MENTION_EVERYONE)
    donnees = _clic(base, "j", 1)
    assert donnees["content"] == "Cette escadrille n'est pas ouverte."
    assert discord.ecritures() == [] and base.ouvertes_de(PILOTE) == []


def test_deja_dedans_ou_pas_dedans_n_ecrit_rien(monde):
    base, discord, _d, _t = monde
    discord.membre(PILOTE, [R_ALPHA])
    assert _clic(base, "rejoindre", 1)["content"].startswith("Tu es déjà dans **ALPHA-11**.")
    assert _clic(base, "quitter", 2)["content"].startswith("Tu n'es pas dans **BRAVO\\_22**.")
    assert discord.ecritures() == []


def test_deux_gestes_concurrents_ne_s_effacent_pas(monde):
    base, discord, _d, _t = monde

    async def les_deux():
        await asyncio.gather(*(
            rejoindre._repondre(base, "j", sid, _membre(), None, "fr") for sid in (1, 2)
        ))

    asyncio.run(les_deux())
    assert base.ouvertes_de(PILOTE) == [(1, "member"), (2, "member")]
    assert set(discord.membres[PILOTE]["roles"]) == {R_ALPHA, R_BRAVO}


@pytest.mark.parametrize("statut,phrase", [
    (403, "Discord a refusé. Préviens un administrateur."),
    (404, "Discord a refusé. Préviens un administrateur."),
    (None, "Discord ne répond pas. Réessaie dans un instant."),
])
def test_discord_refuse_ou_se_tait_a_l_ecriture(monde, statut, phrase):
    base, discord, demandes, _t = monde
    discord.pannes[("PUT", "/roles/")] = statut
    donnees = _clic(base, "j", 1)
    assert donnees["content"] == phrase
    assert base.ouvertes_de(PILOTE) == [] and PILOTE not in base.profiles and demandes == []


def test_discord_muet_avant_l_ecriture_n_ouvre_rien(monde):
    base, discord, _d, _t = monde
    discord.pannes[("GET", f"/guilds/{GUILDE}")] = None
    assert _clic(base, "j", 1)["content"].startswith("Discord ne répond pas.")
    assert discord.ecritures() == []


def test_relecture_impossible_role_donne_et_appel_demande(monde, monkeypatch):
    base, discord, demandes, _t = monde

    async def muet_apres_l_ecriture(method, path, **kw):
        reponse = await discord(method, path, **kw)
        if method == "PUT":
            discord.pannes[("GET", f"/members/{PILOTE}")] = None
        return reponse

    monkeypatch.setattr(discord_rsvp, "_bot_request", muet_apres_l_ecriture)
    donnees = _clic(base, "j", 1)
    assert "dans quelques minutes" in donnees["content"]
    assert discord.membres[PILOTE]["roles"] == [R_ALPHA] and demandes == ["escadrilles"]
    assert base.ouvertes_de(PILOTE) == []


def test_l_appel_ne_defait_pas_un_geste_fait_pendant_sa_lecture(monde, monkeypatch):
    base, discord, _d, _t = monde
    discord.membre(AUTRE, [R_BRAVO])
    appliques = []

    async def lire(pid, attente=None):
        avant = set(discord.membres[pid]["roles"])
        if pid == PILOTE:   # le geste arrive après que l'appel a lu ce pilote
            await rejoindre._repondre(base, "j", 1, _membre(), None, "fr")
        return avant

    async def rien(*_a, **_k):
        return set()

    async def cases(_db):
        return {PILOTE: "Free Agent", AUTRE: "Free Agent"}, {PILOTE: "a", AUTRE: "b"}

    async def entrants(*_a):
        return [], None

    async def appliquer(_db, pid, roles, entre):
        appliques.append(pid)

    for nom, double in (("_lire_membre", lire), ("_cases", cases), ("_entrants", entrants),
                        ("appliquer_roles", appliquer), ("_app_access_role_ids", rien), ("_amis_role_ids", rien),
                        ("_roles_amies", rien)):
        monkeypatch.setattr(appel, nom, double)
    monkeypatch.setattr(appel, "acces_serveur_ouvert", lambda _db: rien())
    monkeypatch.setattr(effectif, "sans_role_jamais_venus", rien)
    monkeypatch.setattr(effectif, "reserve_seule", rien)
    monkeypatch.setattr(appel, "AsyncSessionLocal", lambda: base)
    asyncio.run(appel._appel("bouton"))
    assert appliques == [AUTRE]
    assert base.ouvertes_de(PILOTE) == [(1, "member")]


def test_le_chef_est_prevenu_puis_rend_son_rang(monde):
    base, discord, _d, _t = monde
    discord.membre(PILOTE, [R_ALPHA])
    base.profil(PILOTE, "Chef", escadrille="ALPHA-11", roles=[R_ALPHA])
    base.membre(PILOTE, 1, role="leader")
    avertissement = _clic(base, "quitter", 1)
    assert avertissement["content"] == "Tu es chef de **ALPHA-11**. En la quittant, tu perds ce rang."
    assert [c["custom_id"] for c in _boutons(avertissement)] == ["rj:v1:ok:1", "rj:v1:non"]
    assert discord.ecritures() == [] and base.ouvertes_de(PILOTE) == [(1, "leader")]

    donnees = _clic(base, "ok", 1)
    assert donnees["content"].startswith("Tu as quitté **ALPHA-11**.")
    close = base.memberships[0]
    assert close.ended_at is not None and close.role == "member"
    assert [(j.action, j.objet, j.lignes) for j in base.journal] == [
        ("squadron.leader", "ALPHA-11", [{"champ": "profile_id", "avant": PILOTE, "apres": None}])]
    # Revenu : membre.
    _clic(base, "rejoindre", 1)
    assert base.ouvertes_de(PILOTE) == [(1, "member")]


@pytest.mark.parametrize("tenu,attendu", [(False, "leader"), (True, "member")])
def test_un_rang_reporte_ne_prend_pas_un_poste_tenu(monde, tenu, attendu):
    base, _discord, _d, _t = monde
    base.profil(PILOTE, "Ancien chef", roles=[])
    base.membre(PILOTE, 1, role="leader")
    base.memberships[0].ended_at = datetime(2026, 6, 1, tzinfo=timezone.utc)
    if tenu:
        base.membre(AUTRE, 1, role="leader")
    asyncio.run(squadron.appliquer_roles(base, PILOTE, {R_ALPHA}, True))
    assert base.ouvertes_de(PILOTE) == [(1, attendu)]


# --- Les clics de Discord ------------------------------------------------------------


def _interaction(custom_id, **kw):
    return {"type": 3, "token": "jeton", "locale": "fr", "member": _membre(), "data": {"custom_id": custom_id}, **kw}


def test_reponse_immediate_puis_tache(monde):
    base, discord, _d, lancees = monde
    types = [asyncio.run(rejoindre.clic(base, _interaction(c)))["type"] for c in ("rj:v1:j:1", "rj:v1:mes", "rj:v1:non")]
    assert types == [5, 5, 6] and len(lancees) == 3
    asyncio.run(lancees.pop(0))
    methode, chemin, corps, _m = discord.appels[-1]
    assert (methode, chemin) == ("PATCH", "/webhooks/42/jeton/messages/@original")
    assert corps["content"].startswith("Te voilà dans") and corps["allowed_mentions"] == {"parse": []}


def test_reglement_non_accepte(monde):
    base, discord, _d, lancees = monde
    reponse = asyncio.run(rejoindre.clic(base, _interaction("rj:v1:j:1", member=_membre(pending=True))))
    assert reponse == {"type": 4, "data": {"flags": 64,
                                           "content": "Accepte d'abord le règlement du serveur Discord, puis réessaie."}}
    assert lancees == [] and discord.appels == []


def test_custom_id_forge(monde):
    base, discord, _d, lancees = monde
    base.escadrille(3, "AMIE", "900000000000000077", amie=True)
    base.escadrille(4, "DORT", None, status="sommeil")
    invalide = {"type": 4, "data": {"flags": 64, "content": "Requête invalide."}}
    for custom_id in ("rj:v1:j:abc", "rj:v1:j:0", "rj:v1:j:1;drop", "rj:v1:prendre:1", "rj:v1:rejoindre",
                      "rj:v1:j:99999999999"):
        assert asyncio.run(rejoindre.clic(base, _interaction(custom_id))) == invalide, custom_id
    texte = _interaction("rj:v1:rejoindre", data={"custom_id": "rj:v1:rejoindre", "values": [R_ALPHA]})
    assert asyncio.run(rejoindre.clic(base, texte)) == invalide
    sans_membre = _interaction("rj:v1:j:1", member=None)
    assert asyncio.run(rejoindre.clic(base, sans_membre)) == invalide and lancees == []
    for sid in (3, 4, 404):   # amie, en sommeil, inconnue
        assert _clic(base, "j", sid)["content"] == "Cette escadrille n'est pas ouverte.", sid
    assert discord.ecritures() == []


def test_le_panneau_se_redessine_avec_le_resultat_en_tete(monde):
    base, discord, _d, _t = monde
    donnees = _clic(base, "rejoindre", 1)
    assert donnees["content"].split("\n\n") == [
        "Te voilà dans **ALPHA-11**. Ton rôle Discord est donné et la Ready Room est à jour.",
        "Tu es dans **ALPHA-11**."]
    assert _menus(donnees) == {"rejoindre": ["2"], "quitter": ["1"]}
    donnees = _clic(base, "rejoindre", 2, roles=[R_ALPHA])
    assert donnees["content"].endswith("Tu es dans **ALPHA-11** et **BRAVO\\_22**.")
    assert _menus(donnees) == {"quitter": ["1", "2"]}   # un menu sans choix ne s'affiche pas


# --- /readyroom ----------------------------------------------------------------------


def _commande(**kw):
    return {"type": 2, "token": "jeton", "locale": "fr", "data": {"name": "readyroom"}, "member": _membre(), **kw}


REPONSE = {"type": 4, "data": {"flags": 68, "content": "Ton lien.", "components": [{"type": 1, "components": [
    {"type": 2, "style": 5, "label": "Entrer", "url": BASE + "/auth/lien#x"}]}]}}


def test_readyroom_sans_escadrille_ouverte_n_appelle_pas_discord(monde):
    base, discord, _d, lancees = monde
    for sq in base.squadrons.values():
        sq.entree_discord = "fermee"
    avant = json.dumps(REPONSE)
    rejoindre.apres_readyroom(_commande(), REPONSE)
    asyncio.run(lancees.pop())
    assert discord.appels == [] and json.dumps(REPONSE) == avant
    rejoindre.apres_readyroom(_commande(member=_membre(pending=True)), REPONSE)
    rejoindre.apres_readyroom(_commande(data={"name": "autre"}), REPONSE)
    assert lancees == []


def test_readyroom_ajoute_le_panneau_au_meme_message(monde, monkeypatch):
    base, discord, _d, lancees = monde
    discord.pannes[("PATCH", "@original")] = 404   # pas encore posée : un second essai
    attentes = []

    async def dormir(secondes):
        attentes.append(secondes)

    rejoindre.apres_readyroom(_commande(), REPONSE)
    monkeypatch.setattr(rejoindre.asyncio, "sleep", lambda s: dormir(s) if s else _rien())
    asyncio.run(lancees.pop())
    patchs = [j for m, _c, j, _x in discord.appels if m == "PATCH"]
    assert len(patchs) == 2 and attentes == [1]
    assert patchs[0]["content"] == "Ton lien.\n\nTu n'es dans aucune escadrille."
    assert patchs[0]["components"][0] == REPONSE["data"]["components"][0]
    assert _menus(patchs[0]) == {"rejoindre": ["1", "2"]}
    # Le composant d'un message qui porte le lien d'entrée le garde.
    redessine = _clic(base, "rejoindre", 1, message=patchs[0])
    assert redessine["components"][0] == REPONSE["data"]["components"][0]
    assert redessine["content"].startswith("Ton lien d'entrée dans la Ready Room")
    # Le chef averti depuis ce message garde le lien d'entrée au-dessus de « Quitter » et « Rester ».
    base.membre(PILOTE, 2, role="leader")
    discord.membre(PILOTE, [R_ALPHA, R_BRAVO])
    averti = _clic(base, "quitter", 2, message=patchs[0])
    assert averti["components"][0] == REPONSE["data"]["components"][0] and len(averti["components"]) == 2
    assert averti["content"].startswith("Ton lien d'entrée") and "perds ce rang" in averti["content"]


async def _rien():
    return None


# --- Le message et les routes ---------------------------------------------------------


def test_payload_du_message(monde):
    base, _discord, _d, _t = monde
    for n in range(3, 31):
        base.escadrille(n, f"E*{n}", f"9{n:017d}")
    base.squadrons[1].aircraft = ["Mi-24P", "Mi-8"]
    toutes = sorted(base.squadrons.values(), key=lambda s: s.id)
    message = rejoindre.payload_message(toutes[:24], "fr")
    assert [len(r["components"]) for r in message["components"]] == [5, 5, 5, 5, 5]
    assert message["components"][-1]["components"][-1]["custom_id"] == "rj:v1:mes"
    description = message["embeds"][0]["description"]
    assert "**ALPHA-11** · Mi-24P, Mi-8\n-# Entrée libre" in description and "**E\\*3**" in description
    assert len(rejoindre.payload_message(toutes, "en")["components"]) == 5   # jamais plus de 25 boutons
    assert rejoindre.empreinte(message) != rejoindre.empreinte(rejoindre.payload_message(toutes[:23], "fr"))


def _refus_http(coroutine):
    with pytest.raises(HTTPException) as e:
        asyncio.run(coroutine)
    return e.value.status_code, e.value.detail


def _entree(base, sid, entree, user=ADMIN):
    return rejoindre.put_entree(sid, rejoindre.EntreePayload(entree=entree), user=user, db=base)


def test_ouvrir_et_fermer(monde):
    base, discord, _d, _t = monde
    base.squadrons[1].entree_discord = "fermee"
    base.instantane()
    asyncio.run(_entree(base, 1, "libre"))
    asyncio.run(_entree(base, 1, "libre"))   # même valeur : rien
    assert base.squadrons[1].entree_discord == "libre"
    assert [(j.action, j.objet, j.lignes) for j in base.journal] == [
        ("squadron.entree", "ALPHA-11", [{"champ": "entree", "avant": "fermee", "apres": "libre"}])]
    # Fermer passe toujours, même Discord muet.
    discord.pannes[("GET", "/")] = None
    asyncio.run(_entree(base, 1, "fermee"))
    assert base.squadrons[1].entree_discord == "fermee"
    assert _refus_http(_entree(base, 1, "libre")) == (503, {"code": "discord_injoignable"})


def test_ouvrir_refuse(monde, monkeypatch):
    base, discord, _d, _t = monde
    base.squadrons[1].entree_discord = "fermee"
    discord.role(R_ALPHA)["position"] = 60
    assert _refus_http(_entree(base, 1, "libre")) == (409, {"code": "trop_haut"})
    discord.role(R_ALPHA)["position"] = 10
    discord.role(R_BOT)["permissions"] = "0"
    assert _refus_http(_entree(base, 1, "libre")) == (409, {"code": "droit"})
    discord.role(R_BOT)["permissions"] = GESTION
    for n in range(3, 26):   # avec BRAVO : 24 ouvertes
        base.escadrille(n, f"E{n}", f"9{n:017d}")
    assert _refus_http(_entree(base, 1, "libre")) == (409, {"code": "plafond"})
    monkeypatch.setattr(settings, "DISCORD_PUBLIC_KEY", "")
    assert _refus_http(_entree(base, 1, "libre")) == (409, {"code": "pas_pret"})
    assert base.squadrons[1].entree_discord == "fermee" and base.journal == []


def _publier(base, salon):
    return rejoindre.put_message(rejoindre.MessagePayload(salon=salon), user=ADMIN, db=base)


def test_publier_mettre_a_jour_reposer_changer_de_salon(monde):
    base, discord, _d, _t = monde
    asyncio.run(_publier(base, "11"))
    asyncio.run(_publier(base, "11"))
    discord.pannes[("PATCH", "/channels/")] = 404   # supprimé à la main
    asyncio.run(_publier(base, "11"))
    del discord.pannes[("PATCH", "/channels/")]
    asyncio.run(_publier(base, "22"))
    assert [(m, c) for m, c in discord.ecritures()] == [
        ("POST", "/channels/11/messages"),
        ("PATCH", "/channels/11/messages/m1"),
        ("PATCH", "/channels/11/messages/m1"), ("POST", "/channels/11/messages"),
        ("POST", "/channels/22/messages"), ("DELETE", "/channels/11/messages/m2"),
    ]
    ligne = json.loads(base.reglages["_rejoindre_discord"])
    assert (ligne["salon"], ligne["message"]) == ("22", "m3")
    assert base.journal[-1].action == "rejoindre.message"
    assert base.journal[-1].lignes == [{"champ": "salon", "avant": "#annonces", "apres": "#general"}]


def test_publier_refuse(monde):
    base, discord, _d, _t = monde
    assert _refus_http(_publier(base, "33")) == (409, {"code": "salon"})
    discord.pannes[("POST", "/channels/")] = 403
    assert _refus_http(_publier(base, "11")) == (409, {"code": "envoi"})
    discord.pannes[("POST", "/channels/")] = 200   # 2xx sans `id`
    assert _refus_http(_publier(base, "11")) == (409, {"code": "envoi"})
    for sq in base.squadrons.values():
        sq.entree_discord = "fermee"
    assert _refus_http(_publier(base, "11")) == (409, {"code": "aucune"})
    assert base.reglages == {} and base.journal == []


def test_retirer_le_message(monde):
    base, discord, _d, _t = monde
    retirer = lambda: rejoindre.delete_message(user=ADMIN, db=base)
    asyncio.run(_publier(base, "11"))
    discord.pannes[("DELETE", "/channels/")] = None
    assert _refus_http(retirer()) == (503, {"code": "discord_injoignable"})
    assert "_rejoindre_discord" in base.reglages
    discord.pannes[("DELETE", "/channels/")] = 404
    assert asyncio.run(retirer()) == {"message": {"etat": "aucun", "salon": None}}
    assert base.reglages == {}


def test_lire_le_reglage(monde):
    base, discord, _d, _t = monde
    lire = lambda: asyncio.run(rejoindre.get_rejoindre(user=ADMIN, db=base))
    base.capacites |= {(R_ALPHA, "app.access"), (R_ALPHA, "event.create"), (R_BRAVO, "command.access")}
    base.squadrons[1].reserve = True
    lu = lire()
    assert lu["bot"] == {"pret": True, "discord": "ok", "gerer_roles": True, "nom": None, "roles": [R_BOT]}
    assert lu["salons"] == [{"id": "11", "nom": "annonces"}, {"id": "22", "nom": "general"}]
    assert lu["message"] == {"etat": "aucun", "salon": None}
    assert [(e["refus"], e["savoir"]) for e in lu["escadrilles"]] == [
        (None, ["app", "creer", "reserve"]), ("droits_centre", ["sans_acces"])]
    asyncio.run(_publier(base, "11"))
    assert lire()["message"] == {"etat": "publie", "salon": "11"}
    base.squadrons[1].aircraft = ["F-4E"]
    assert lire()["message"]["etat"] == "perime"
    discord_droits.vider_cache()
    discord.pannes[("GET", "/")] = None
    lu = lire()   # jamais un 5xx
    assert lu["bot"] == {"pret": True, "discord": "injoignable", "gerer_roles": None, "nom": None, "roles": None}
    assert lu["salons"] == []
    assert [e["refus"] for e in lu["escadrilles"]] == [None, "droits_centre"]


def test_routes_a_l_administrateur_seul(monde):
    base, _discord, _d, _t = monde
    autre = {"id": str(AUTRE)}
    for coroutine in (rejoindre.get_rejoindre(user=autre, db=base), _entree(base, 1, "fermee", user=autre),
                      rejoindre.put_message(rejoindre.MessagePayload(salon="11"), user=autre, db=base),
                      rejoindre.delete_message(user=autre, db=base)):
        assert _refus_http(coroutine)[0] == 403
    assert base.squadrons[1].entree_discord == "libre"


def test_en_sommeil_ou_amie_l_entree_se_ferme(monde):
    base, _discord, _d, _t = monde
    asyncio.run(command_api.sleep_squadron(1, ADMIN, base))
    asyncio.run(command_api.update_squadron(
        2, command_api.SquadronUpdatePayload(amie=True), retirer_amis=False, confirmer_membres=False,
        user=ADMIN, db=base))
    assert [s.entree_discord for s in base.squadrons.values()] == ["fermee", "fermee"]


def test_deux_actives_se_tait_quand_une_escadrille_est_libre():
    class _Capture:
        async def execute(self, stmt):
            self.sql, self.params = _sql(stmt)
            return _Res([])

    db = _Capture()
    asyncio.run(effectif.deux_actives(db))
    assert "NOT (EXISTS" in db.sql and "entree_discord" in db.sql and "libre" in db.params.values()


# --- Addendum 1 -------------------------------------------------------------------------


def test_deux_gestes_concurrents_dont_l_ecriture_attend(monde, monkeypatch):
    base, discord, _d, _t = monde

    async def lente(method, path, **kw):
        if method == "PUT":
            await asyncio.sleep(0.02)
        return await discord(method, path, **kw)

    monkeypatch.setattr(discord_rsvp, "_bot_request", lente)

    async def deux_fois():
        return await asyncio.gather(*(
            rejoindre._repondre(base, "j", 1, _membre(), None, "fr") for _ in range(2)
        ))

    premier, second = asyncio.run(deux_fois())
    assert len(discord.ecritures()) == 1 and base.ouvertes_de(PILOTE) == [(1, "member")]
    assert premier["content"].startswith("Te voilà dans") and second["content"].startswith("Tu es déjà dans")


@pytest.mark.parametrize("change", ["fermee", "sommeil"])
def test_escadrille_fermee_pendant_les_lectures_de_discord(monde, monkeypatch, change):
    base, discord, _d, _t = monde

    async def pendant(method, path, **kw):
        reponse = await discord(method, path, **kw)
        if path.endswith(f"/members/{PILOTE}"):
            if change == "fermee":
                base.squadrons[1].entree_discord = "fermee"
            else:
                base.squadrons[1].status = "sommeil"
        return reponse

    monkeypatch.setattr(discord_rsvp, "_bot_request", pendant)
    assert _clic(base, "j", 1)["content"] == "Cette escadrille n'est pas ouverte."
    assert discord.ecritures() == [] and base.ouvertes_de(PILOTE) == []


@pytest.mark.parametrize("sens", ["rejoindre", "quitter"])
def test_ecriture_appliquee_mais_sans_reponse(monde, monkeypatch, sens):
    base, discord, demandes, _t = monde
    if sens == "quitter":
        discord.membre(PILOTE, [R_ALPHA])
        base.profil(PILOTE, "Chef", escadrille="ALPHA-11", roles=[R_ALPHA])
        base.membre(PILOTE, 1, role="leader")

    async def muette(method, path, **kw):
        reponse = await discord(method, path, **kw)
        return None if method != "GET" else reponse

    monkeypatch.setattr(discord_rsvp, "_bot_request", muette)
    donnees = _clic(base, "j" if sens == "rejoindre" else "ok", 1)
    assert demandes == []
    if sens == "rejoindre":
        assert donnees["content"].startswith("Te voilà dans") and base.ouvertes_de(PILOTE) == [(1, "member")]
    else:
        assert donnees["content"].startswith("Tu as quitté")
        assert base.memberships[0].ended_at is not None and base.memberships[0].role == "member"
        assert [j.action for j in base.journal] == ["squadron.leader"]


@pytest.mark.parametrize("statut", [403, 404])
def test_quitter_refuse_par_discord(monde, statut):
    base, discord, demandes, _t = monde
    discord.membre(PILOTE, [R_ALPHA])
    base.profil(PILOTE, "Chef", escadrille="ALPHA-11", roles=[R_ALPHA])
    base.membre(PILOTE, 1, role="leader")
    discord.pannes[("DELETE", "/roles/")] = statut
    donnees = _clic(base, "ok", 1)
    assert donnees["content"].startswith("Discord a refusé.")
    assert base.ouvertes_de(PILOTE) == [(1, "leader")] and base.journal == [] and demandes == []


def test_ecriture_sans_reponse_et_relecture_en_404(monde, monkeypatch):
    base, discord, demandes, _t = monde

    async def perdu(method, path, **kw):
        if method == "PUT":
            discord.pannes[("GET", f"/members/{PILOTE}")] = 404
            return httpx.Response(502)
        return await discord(method, path, **kw)

    monkeypatch.setattr(discord_rsvp, "_bot_request", perdu)
    assert _clic(base, "j", 1)["content"].startswith("Discord ne répond pas.")
    assert demandes == ["escadrilles"] and base.ouvertes_de(PILOTE) == []


def test_garde_droits_accordes_par_un_salon(monde):
    base, discord, _d, _t = monde

    def salon(type_, cible, allow):
        return [{"permission_overwrites": [{"type": type_, "id": cible, "allow": str(allow), "deny": "0"}]}]

    gerer_messages = 1 << 13
    assert _garde(salons=salon(0, R_ALPHA, gerer_messages)) == "droits_salon"
    assert _garde(salons=salon(0, R_ALPHA, rejoindre.ORDINAIRES)) is None
    assert _garde(salons=salon(0, R_BRAVO, gerer_messages)) is None       # un autre rôle
    assert _garde(salons=salon(1, R_ALPHA, gerer_messages)) is None       # un membre
    assert _garde(salons=salon(0, R_ALPHA, gerer_messages), de_tous=gerer_messages) is None
    assert _garde(salons=salon(0, R_ALPHA, gerer_messages), permissions="8") == "droits_discord"
    # Un clic lit les salons frais, le cache de 60 s chaud.
    asyncio.run(discord_droits._salons())
    discord.salons[0]["permission_overwrites"] = salon(0, R_ALPHA, gerer_messages)[0]["permission_overwrites"]
    assert _clic(base, "j", 1)["content"] == "Cette escadrille n'est pas ouverte."
    assert discord.ecritures() == []


def test_edition_en_404_reessayee_puis_notee(monde, monkeypatch, caplog):
    base, discord, _d, lancees = monde
    discord.pannes[("PATCH", "@original")] = 404
    attentes, dormir = [], asyncio.sleep

    async def sans_attendre(secondes):
        if secondes:
            attentes.append(secondes)
        await dormir(0)

    asyncio.run(rejoindre.clic(base, _interaction("rj:v1:mes", token="jeton-secret")))
    monkeypatch.setattr(rejoindre.asyncio, "sleep", sans_attendre)
    asyncio.run(lancees.pop())
    assert [m for m, _c in discord.ecritures()] == ["PATCH", "PATCH"] and attentes == [1]
    assert "non éditée (status=404)" in caplog.text and "jeton-secret" not in caplog.text


def test_la_description_tient_dans_l_embed_au_plafond(monde):
    base, _discord, _d, _t = monde
    for n in range(3, 27):
        base.escadrille(n, f"{'_' * 22}{n:02d}", f"9{n:017d}")
        base.squadrons[n].aircraft = ["_" * 40] * 8
    toutes = sorted(base.squadrons.values(), key=lambda s: s.id)[2:]
    assert len(toutes) == rejoindre.PLAFOND
    assert len(rejoindre.payload_message(toutes, "fr")["embeds"][0]["description"]) <= 4096
    toutes[0].aircraft = ["Mi-24P"] * 12
    assert len(rejoindre._appareils(toutes[0])) == 60 and rejoindre._appareils(toutes[0]).endswith("…")


def test_le_flux_temps_reel_ferme_sa_session_avant_le_premier_octet():
    from app import realtime

    suite = []

    class Session:
        async def close(self):
            suite.append("fermee")

    class Requete:
        async def is_disconnected(self):
            return bool(suite[1:])

    async def lire():
        reponse = await realtime.stream(Requete(), user={"id": 1}, db=Session())
        realtime.broker.publish({"type": "essai"})
        async for _octets in reponse.body_iterator:
            suite.append("octet")

    asyncio.run(lire())
    assert suite == ["fermee", "octet"] and realtime.broker.subscriber_count == 0
