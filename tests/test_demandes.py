"""Lot « Rejoindre une escadrille depuis Discord », second lot : « Sur validation du chef ou adjoint » (`app/demandes.py`).

Hors ligne -- ni base, ni réseau, ni navigateur : la base est la doublure de `test_rejoindre`, augmentée des demandes
(les conditions et l'ordre des requêtes de SQLAlchemy sont évalués sur les objets) ; Discord est sa doublure, augmentée
des messages privés. Identifiants fictifs.

Un clic ne donne jamais le rôle ; demander, annuler, redemander ; qui est prévenu ; qui peut répondre ; les courses ;
Discord qui refuse ou se tait ; les quatre chemins qui closent ; le message public ; les routes.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from sqlalchemy.sql import operators
from sqlalchemy.sql.dml import Delete, Update
from sqlalchemy.sql.elements import BooleanClauseList, Grouping, Null, UnaryExpression

import app.command.api as command_api
from app import demandes, discord_rsvp, effectif, rejoindre
from app.models import DemandeEscadrille, Profile, Squadron, SquadronMembership
from test_escadrilles_amies import _Res
from test_planif_prive import ADMIN
from test_rejoindre import (
    AUTRE, GUILDE, PILOTE, R_ALPHA, R_BOT, R_BRAVO, R_PORTE, _Base, _Discord, _membre, _refus_http, _role, _sql, monde,
)

CHEF = 900000000000000201
ADJOINT = 900000000000000202
PORTEUR = 900000000000000203
INCONNU = 900000000000000204
R_OFF = "900000000000000014"
BRAVO = 2   # l'escadrille sur validation


# --- Les doublures ------------------------------------------------------------------


def _vrai(condition, objet) -> bool:
    if condition is None:
        return True
    if isinstance(condition, Grouping):
        return _vrai(condition.element, objet)
    if isinstance(condition, BooleanClauseList):
        combiner = all if condition.operator is operators.and_ else any
        return combiner(_vrai(c, objet) for c in condition.clauses)
    valeur, droite = getattr(objet, condition.left.key), condition.right
    droite = None if isinstance(droite, Null) else droite.value
    op = condition.operator
    if op is operators.eq:
        return valeur == droite
    if op is operators.ne:
        return valeur != droite
    if op is operators.lt:
        return valeur is not None and valeur < droite
    if op is operators.is_:
        return valeur is None
    if op is operators.in_op:
        return valeur in droite
    assert getattr(op, "opstring", None) == "@>", op
    return set(droite) <= set(valeur or [])


def _trier(lignes, clauses):
    for clause in reversed(list(clauses)):
        descendant = vides_apres = False
        while isinstance(clause, UnaryExpression):
            descendant |= clause.modifier is operators.desc_op
            vides_apres |= clause.modifier is operators.nulls_last_op
            clause = clause.element
        vides = [x for x in lignes if getattr(x, clause.key) is None]
        pleins = sorted((x for x in lignes if getattr(x, clause.key) is not None),
                        key=lambda x: getattr(x, clause.key), reverse=descendant)
        lignes = pleins + vides if vides_apres else vides + pleins
    return lignes


class _BaseD(_Base):
    """`_Base` et les demandes."""

    def __init__(self):
        super().__init__()
        self.demandes: dict[int, DemandeEscadrille] = {}
        self.numero = 0

    async def get(self, modele, cle, **kw):
        if modele is DemandeEscadrille:
            return self.demandes.get(cle)
        return await super().get(modele, cle, **kw)

    async def commit(self):
        for objet in [o for o in self.ajouts if isinstance(o, DemandeEscadrille)]:
            assert not any(
                d.statut == "attente" and (d.profile_id, d.squadron_id) == (objet.profile_id, objet.squadron_id)
                for d in self.demandes.values()
            ), "l'index unique partiel refuserait cette seconde demande en attente"
            self.numero += 1
            objet.id = self.numero
            self.demandes[objet.id] = objet
            self.ajouts.remove(objet)
        await super().commit()

    async def execute(self, stmt):
        if isinstance(stmt, (Update, Delete)) and stmt.table.name == "demande_escadrille":
            touchees = [d for d in list(self.demandes.values()) if _vrai(stmt.whereclause, d)]
            if isinstance(stmt, Delete):
                for d in touchees:
                    del self.demandes[d.id]
                return None
            for d in touchees:
                for colonne, valeur in stmt._values.items():
                    if getattr(valeur, "operator", None) is operators.concat_op:
                        d.messages = list(d.messages) + list(valeur.right.value)
                    else:
                        setattr(d, colonne.key, valeur.value)
            return _Res(getattr(d, stmt._returning[0].key) for d in touchees)
        if not isinstance(stmt, (Update, Delete)) and hasattr(stmt, "column_descriptions"):
            noms = [d["name"] for d in stmt.column_descriptions]
            entite = stmt.column_descriptions[0]["entity"]
            sql = _sql(stmt)[0]
            objets = None
            if entite is DemandeEscadrille:
                objets = self.demandes.values()
            elif entite is SquadronMembership and (
                noms in (["profile_id", "role"], ["profile_id", "squadron_id"], ["squadron_id"])
                or (noms == ["role"] and "ORDER BY" not in sql)
            ):
                objets = self.memberships
            elif entite is Profile and (
                noms in (["id", "locale"], ["id", "global_name", "username"]) or (noms == ["id"] and "@>" in sql)
            ):
                objets = self.profiles.values()
            elif entite is Squadron and noms == ["id"] and "entree_discord" in sql:
                objets = self.squadrons.values()
            if objets is not None:
                lignes = [o for o in objets if _vrai(stmt.whereclause, o)]
                lignes = _trier(lignes, stmt._order_by_clauses)
                if noms == [entite.__name__]:
                    return _Res(lignes)
                if len(noms) == 1 and entite is not Squadron:
                    return _Res(getattr(o, noms[0]) for o in lignes)
                return _Res(tuple(getattr(o, n) for n in noms) for o in lignes)
        return await super().execute(stmt)


class _DiscordMP(_Discord):
    """`_Discord`, les messages privés (un salon par destinataire) et le membre absent (404, code 10007)."""

    def __init__(self):
        super().__init__()
        self.roles.append(_role(R_OFF, 8))
        for role in self.roles:
            role["name"] = {GUILDE: "@everyone", R_BOT: "Bot", R_ALPHA: "ALPHA", R_BRAVO: "BRAVO",
                            R_PORTE: "Porte", R_OFF: "Officier"}[role["id"]]
        self.role(R_BOT)["managed"] = True   # le rôle automatique du bot
        self.mp: list[tuple[int, dict]] = []
        self.fermes: set[int] = set()

    async def __call__(self, method, path, *, json_body=None, fichier=None, delai=10.0, motif=None):
        if path == "/users/@me/channels":
            self.appels.append((method, path, json_body, motif))
            return httpx.Response(200, json={"id": "9" + json_body["recipient_id"]})
        if path.startswith("/channels/9") and method == "POST":
            self.appels.append((method, path, json_body, motif))
            await asyncio.sleep(0)
            uid = int(path.split("/")[2][1:])
            if uid in self.fermes:
                return httpx.Response(403, json={"code": 50007})
            self.mp.append((uid, json_body))
            return httpx.Response(200, json={"id": f"mp{len(self.mp)}"})
        parties = path.strip("/").split("/")
        if method == "GET" and len(parties) == 4 and parties[2] == "members" and parties[3].isdigit():
            if int(parties[3]) not in self.membres and parties[3] != "900000000000000002":
                self.appels.append((method, path, json_body, motif))
                return httpx.Response(404, json={"code": 10007})
        return await super().__call__(method, path, json_body=json_body, fichier=fichier, delai=delai, motif=motif)

    def roles_ecrits(self):
        return [(m, c) for m, c in self.ecritures() if "/roles/" in c]

    def modifies(self):
        return [(c, j) for m, c, j, _x in self.appels if m == "PATCH" and c.startswith("/channels/9")]

    def recus(self, uid):
        return [corps for a, corps in self.mp if a == uid]


class _Monde:
    def __init__(self, base, discord, lancees, appels):
        self.base, self.discord, self.lancees, self.appels = base, discord, lancees, appels

    def profil(self, uid, nom, roles=(), locale="fr", vu=None):
        self.base.profil(uid, nom, roles=roles, locale=locale)
        self.base.profiles[uid].last_login_at = vu

    def poste(self, uid, nom, role, locale="fr"):
        self.profil(uid, nom, locale=locale)
        self.base.membre(uid, BRAVO, role=role)
        self.discord.membre(uid, [R_BRAVO])

    def porteur(self, uid=PORTEUR, nom="Officier", vu=None):
        self.profil(uid, nom, roles=[R_OFF], vu=vu)
        self.discord.membre(uid, [R_OFF])

    def delegue(self, role=R_OFF):
        self.base.reglages["_rejoindre_delegue"] = role

    def finir(self, suites=()):
        """Joue les suites d'une réponse, puis toutes les tâches de fond qu'elles lancent."""

        async def tout():
            for suite in suites:
                await suite()
            while self.lancees:
                await self.lancees.pop(0)

        asyncio.run(tout())

    def clic(self, action="j", sid=BRAVO, uid=PILOTE, roles=()):
        suites: list = []
        donnees = asyncio.run(rejoindre._repondre(self.base, action, sid, _membre(uid, roles), None, "fr", suites))
        return donnees, suites

    def demande(self, uid=PILOTE, sid=BRAVO) -> DemandeEscadrille:
        _donnees, suites = self.clic("j", sid, uid)
        self.finir(suites)
        return self.base.demandes[self.base.numero]

    def mp(self, demande, action, uid):
        """Un clic « Accepter » / « Refuser » en message privé ; rend la modification du message cliqué."""
        corps = {"type": 3, "token": "jeton", "locale": "fr", "user": {"id": str(uid), "username": f"u{uid}"},
                 "data": {"custom_id": f"rj:v1:{action}:{demande.id}"}}
        assert asyncio.run(rejoindre.clic(self.base, corps)) == {"type": 6}
        self.finir()
        return [j for m, c, j, _x in self.discord.appels if m == "PATCH" and c.endswith("@original")][-1]


@pytest.fixture
def m(monde, monkeypatch):
    _base, _discord, appels, lancees = monde
    discord = _DiscordMP()
    monkeypatch.setattr(discord_rsvp, "_bot_request", discord)
    base = _BaseD()
    base.escadrille(1, "ALPHA-11", R_ALPHA)
    base.escadrille(BRAVO, "BRAVO-22", R_BRAVO, entree="validation")
    base.instantane()
    monkeypatch.setattr(rejoindre, "AsyncSessionLocal", lambda: base)
    monde_ = _Monde(base, discord, lancees, appels)
    monde_.poste(CHEF, "Viper", "leader")
    monde_.poste(ADJOINT, "Raven", "deputy", locale="en")
    discord.membre(PILOTE, [R_ALPHA], nick="Nomad", joined_at="2026-11-12T10:00:00+00:00")
    return monde_


def _boutons(donnees):
    return [c for r in donnees["components"] for c in r["components"]]


def _role_donne(m):
    return ("PUT", f"/guilds/{GUILDE}/members/{PILOTE}/roles/{R_BRAVO}")


def _il_y_a(**kw):
    return datetime.now(timezone.utc) - timedelta(**kw)


# --- Demander ------------------------------------------------------------------------


def test_un_clic_fait_une_demande_jamais_le_role(m):
    donnees, suites = m.clic()
    assert donnees["content"] == "Ta demande pour **BRAVO-22** est partie. Tu recevras la réponse en message privé."
    assert [(b["label"], b["custom_id"]) for b in _boutons(donnees)] == [("Annuler ma demande", "rj:v1:an:2")]
    assert m.discord.ecritures() == [] and PILOTE not in m.base.profiles and m.discord.mp == []   # après la réponse
    d = m.base.demandes[1]
    assert (d.profile_id, d.nom, d.langue, d.squadron_id, d.statut, d.messages) == (
        PILOTE, "Nomad", "fr", BRAVO, "attente", [])
    assert len(suites) == 1 and m.base.journal == []
    for action in ("j", "rejoindre"):
        encore, _s = m.clic(action)
        assert "Ta demande pour **BRAVO-22** attend une réponse." in encore["content"]
    assert m.clic("j")[0]["components"] == [] and len(m.base.demandes) == 1 and m.discord.roles_ecrits() == []


def test_passee_en_validation_pendant_les_lectures_de_discord(m, monkeypatch):
    async def pendant(method, path, **kw):
        reponse = await m.discord(method, path, **kw)
        if path.endswith(f"/members/{PILOTE}"):
            m.base.squadrons[1].entree_discord = "validation"
        return reponse

    monkeypatch.setattr(discord_rsvp, "_bot_request", pendant)
    donnees, _s = m.clic("j", 1, roles=())
    assert donnees["content"].startswith("Tu es déjà dans")   # elle en porte le rôle
    m.discord.membre(PILOTE, [])
    m.base.squadrons[1].entree_discord = "libre"
    donnees, _s = m.clic("j", 1)
    assert "est partie" in donnees["content"] and m.discord.ecritures() == []
    assert [(d.squadron_id, d.statut) for d in m.base.demandes.values()] == [(1, "attente")]


def test_le_panneau_dit_les_demandes(m):
    m.base.escadrille(3, "CHARLIE-33", "900000000000000015", entree="validation")
    m.discord.roles.append(_role("900000000000000015", 12, name="CHARLIE"))
    m.demande()
    donnees, _s = m.clic("mes", None, roles=[R_ALPHA])
    assert donnees["content"] == "Tu es dans **ALPHA-11**.\nDemande en attente : **BRAVO-22**."
    menus = {c["custom_id"].rsplit(":", 1)[1]: c["options"] for c in _boutons(donnees) if c["type"] == 3}
    assert [(o["value"], o["description"]) for o in menus["rejoindre"]] == [("3", "sur validation du chef ou adjoint")]
    assert [(o["value"], o["label"]) for o in menus["quitter"]] == [
        ("1", "ALPHA-11"), ("a2", "Annuler ma demande : BRAVO-22")]
    # Refusée depuis moins de 24 h : dite, et de nouveau proposée ; plus ancienne : tue.
    d = m.base.demandes[1]
    d.statut, d.repondue_le = "refusee", _il_y_a(hours=1)
    donnees, _s = m.clic("mes", None, roles=[R_ALPHA])
    assert donnees["content"].endswith("\nDemande refusée : **BRAVO-22**.")
    d.repondue_le = _il_y_a(hours=25)
    assert m.clic("mes", None, roles=[R_ALPHA])[0]["content"] == "Tu es dans **ALPHA-11**."


@pytest.mark.parametrize("statut,age,permis", [
    ("refusee", timedelta(hours=23), False), ("refusee", timedelta(hours=25), True),
    ("annulee", timedelta(minutes=9), False), ("annulee", timedelta(minutes=11), True),
])
def test_redemander(m, statut, age, permis):
    vieille = m.demande()
    vieille.statut, vieille.repondue_le = statut, datetime.now(timezone.utc) - age
    autre = DemandeEscadrille(id=50, profile_id=AUTRE, nom="x", langue="fr", squadron_id=1, statut="close",
                              repondue_le=_il_y_a(days=31), messages=[])
    m.base.demandes[50] = autre
    donnees, _s = m.clic()
    if permis:
        assert "est partie" in donnees["content"] and m.base.demandes[2].statut == "attente"
        assert 50 not in m.base.demandes and vieille.id in m.base.demandes   # closes depuis plus de trente jours
    else:
        delai = timedelta(hours=24) if statut == "refusee" else timedelta(minutes=10)
        quand = int((vieille.repondue_le + delai).timestamp())
        assert donnees["content"] == f"Tu pourras refaire une demande pour **BRAVO-22** <t:{quand}:R>."
        assert list(m.base.demandes) == [1, 50] and donnees["components"] == []


def test_annuler_la_seule_demande_de_la_personne(m):
    m.discord.membre(AUTRE, [])
    mienne, sienne = m.demande(), m.demande(AUTRE)
    donnees, suites = m.clic("an")
    assert donnees == {"content": "Ta demande pour **BRAVO-22** est annulée.", "components": []}
    assert (mienne.statut, sienne.statut) == ("annulee", "attente") and mienne.repondue_par is None
    m.finir(suites)
    assert len(m.discord.modifies()) == 2   # ses deux messages, au chef et à l'adjoint
    assert [j["embeds"][0]["description"] for _c, j in m.discord.modifies()] == [
        "Demande annulée.", "Request cancelled."]
    assert m.discord.recus(PILOTE) == []
    assert m.clic("an")[0]["content"] == "Tu n'as pas de demande en attente pour **BRAVO-22**."
    # Depuis le menu « Quitter » du panneau : la phrase en tête, le panneau redessiné.
    lancees = asyncio.run(rejoindre.clic(m.base, {
        "type": 3, "token": "jeton", "locale": "fr", "member": _membre(AUTRE),
        "data": {"custom_id": "rj:v1:quitter", "values": ["a2"]}}))
    assert lancees == {"type": 6}
    m.finir()
    assert sienne.statut == "annulee"
    edition = [j for _m, c, j, _x in m.discord.appels if c.endswith("@original")][-1]
    assert edition["content"].startswith("Ta demande pour **BRAVO-22** est annulée.\n\n")


# --- Prévenir ------------------------------------------------------------------------


def test_le_chef_et_l_adjoint_sont_prevenus(m):
    m.delegue()
    m.porteur()
    d = m.demande()
    assert [a for a, _c in m.discord.mp] == [CHEF, ADJOINT] and m.discord.ecritures()[0][0] == "POST"
    fr, en = m.discord.recus(CHEF)[0], m.discord.recus(ADJOINT)[0]
    quand = int(datetime(2026, 11, 12, 10, tzinfo=timezone.utc).timestamp())
    assert fr["embeds"][0]["title"] == "Nomad demande à rejoindre BRAVO-22"
    assert fr["embeds"][0]["description"] == f"Déjà dans : ALPHA-11\nSur le serveur depuis le <t:{quand}:D>"
    assert fr["embeds"][0]["footer"]["text"].startswith("La demande se voit aussi au Centre de Commandement")
    assert [(b["label"], b["style"], b["custom_id"]) for b in _boutons(fr)] == [
        ("Accepter", 3, "rj:v1:acc:1"), ("Refuser", 4, "rj:v1:ref:1")]
    assert [b["label"] for b in _boutons(en)] == ["Accept", "Decline"] and fr["allowed_mentions"] == {"parse": []}
    assert d.messages == [{"a": str(CHEF), "salon": f"9{CHEF}", "message": "mp1"},
                          {"a": str(ADJOINT), "salon": f"9{ADJOINT}", "message": "mp2"}]
    sans = demandes.message_demande(d, "B*", [], None, "fr", False)["embeds"][0]
    assert sans["description"] == "Dans aucune escadrille" and "footer" not in sans and sans["title"].endswith("B\\*")


def test_sans_chef_ni_adjoint_dix_porteurs_les_plus_recents(m):
    m.base.memberships.clear()
    m.delegue()
    uids = [PORTEUR + 10 + i for i in range(11)]
    for i, uid in enumerate(uids):
        m.porteur(uid, f"o{i}", vu=_il_y_a(days=i))
    m.porteur(INCONNU, "jamais venu")
    m.porteur(CHEF, "archivé", vu=_il_y_a(seconds=1))
    m.base.profiles[CHEF].archived_at = _il_y_a(days=1)
    m.discord.membre(PILOTE, [R_OFF])
    m.profil(PILOTE, "Nomad", roles=[R_OFF], vu=_il_y_a(seconds=1))   # jamais la personne qui demande
    m.demande()
    assert [a for a, _c in m.discord.mp] == uids[:10]
    assert "footer" not in m.discord.mp[0][1]["embeds"][0]


def test_un_message_prive_ferme_on_passe_au_suivant(m, caplog):
    m.discord.fermes.add(CHEF)
    d = m.demande()
    assert [a for a, _c in m.discord.mp] == [ADJOINT] and [x["a"] for x in d.messages] == [str(ADJOINT)]
    assert f"message privé non parti au compte {CHEF} (status=403)" in caplog.text


def test_une_reponse_pendant_les_envois_referme_ce_qui_est_parti(m, monkeypatch):
    async def repond_vite(method, path, **kw):
        reponse = await m.discord(method, path, **kw)
        if method == "POST" and path == f"/channels/9{CHEF}/messages":
            d = m.base.demandes[1]   # la réponse arrive avant que ce message soit noté
            d.statut, d.repondue_le, d.repondue_par = "refusee", datetime.now(timezone.utc), CHEF
        return reponse

    monkeypatch.setattr(discord_rsvp, "_bot_request", repond_vite)
    m.demande()
    assert [a for a, _c in m.discord.mp] == [CHEF]   # on s'arrête
    assert [(c, j["components"], j["embeds"][0]["description"]) for c, j in m.discord.modifies()] == [
        (f"/channels/9{CHEF}/messages/mp1", [], "Refusée par Viper.")]


# --- Qui répond -------------------------------------------------------------------------


@pytest.mark.parametrize("cas,qui,admis", [
    ("chef", CHEF, True), ("adjoint", ADJOINT, True), ("chef_demis", CHEF, False),
    ("porteur", PORTEUR, True), ("porteur_sans_le_role", PORTEUR, False), ("porteur_sans_envoi", INCONNU, False),
    ("delegue_devenu_escadrille", PORTEUR, False), ("sa_propre_demande", PILOTE, False),
    ("inconnu", INCONNU, False), ("administrateur_sur_la_sienne", int(ADMIN["id"]), True),
])
def test_qui_peut_repondre_se_relit_au_clic(m, cas, qui, admis):
    demandeur = qui if cas.startswith("administrateur") else PILOTE
    if cas.startswith(("porteur", "delegue", "inconnu")):
        m.base.memberships.clear()
        m.delegue()
        m.porteur()
    if demandeur != PILOTE:
        m.discord.membre(demandeur, [])
        m.profil(demandeur, "Admin")
    d = m.demande(demandeur)
    if cas == "chef_demis":
        m.base.memberships[0].role = "member"
    elif cas == "porteur_sans_le_role":
        m.discord.membre(PORTEUR, [])
    elif cas == "porteur_sans_envoi":
        m.porteur(INCONNU, "Tard venu")
    elif cas == "delegue_devenu_escadrille":
        m.base.squadrons[1].discord_role_id = R_OFF
    elif cas == "sa_propre_demande":
        m.base.membre(PILOTE, BRAVO, role="leader")
    rendu = m.mp(d, "acc", qui)
    if admis:
        assert d.statut == "acceptee" and d.repondue_par == qui
        assert rendu["components"] == [] and rendu["embeds"][0]["description"].startswith(("Accept",))
        assert m.discord.roles_ecrits() == [("PUT", f"/guilds/{GUILDE}/members/{demandeur}/roles/{R_BRAVO}")]
    else:
        assert d.statut == "attente" and m.discord.roles_ecrits() == []
        assert rendu == {"content": "Tu ne peux pas répondre à cette demande.", "components": [],
                         "allowed_mentions": {"parse": []}}


def test_porteur_et_discord_muet_les_boutons_restent(m):
    m.base.memberships.clear()
    m.delegue()
    m.porteur()
    d = m.demande()
    m.discord.pannes[("GET", f"/members/{PORTEUR}")] = None
    rendu = m.mp(d, "ref", PORTEUR)
    assert d.statut == "attente" and "components" not in rendu
    assert rendu["content"] == "Discord ne répond pas. Réessaie dans un instant."


def test_custom_id_forge_en_prive_et_sur_le_serveur(m):
    d = m.demande()
    invalide = {"type": 4, "data": {"flags": 64, "content": "Requête invalide."}}
    prive = {"type": 3, "token": "jeton", "locale": "fr", "user": {"id": str(CHEF)}}
    for custom_id, plus in [
        ("rj:v1:j:2", {}), ("rj:v1:mes", {}), ("rj:v1:an:2", {}), ("rj:v1:acc:abc", {}), ("rj:v1:acc:0", {}),
        ("rj:v1:acc:" + "9" * 19, {}), ("rj:v1:acc:1", {"guild_id": GUILDE}), ("rj:v1:acc:1", {"user": None}),
        ("rj:v1:acc:1", {"user": {"id": "x"}}), ("rj:v1:acc:1", {"member": _membre(CHEF)}),
        ("rj:v1:ref:1", {"member": _membre(CHEF), "guild_id": GUILDE}),
    ]:
        corps = {**prive, "data": {"custom_id": custom_id}, **plus}
        assert asyncio.run(rejoindre.clic(m.base, corps)) == invalide, (custom_id, plus)
    assert m.lancees == [] and d.statut == "attente"
    inconnue = m.mp(DemandeEscadrille(id=404), "acc", CHEF)
    assert inconnue["content"] == "Tu ne peux pas répondre à cette demande."
    assert m.discord.roles_ecrits() == []


# --- Les courses ---------------------------------------------------------------------


def test_deux_reponses_au_meme_instant_une_seule_vaut(m):
    d = m.demande()

    async def les_deux():
        return await asyncio.gather(
            demandes.trancher(m.base, d.id, "acceptee", CHEF, mp=True),
            demandes.trancher(m.base, d.id, "refusee", ADJOINT, mp=True),
        )

    premier, second = asyncio.run(les_deux())
    assert (premier.code, second.code, d.statut, d.repondue_par) == ("fait", "traitee", "acceptee", CHEF)
    assert len(m.discord.roles_ecrits()) == 1
    assert [(j.action, j.objet, j.par_id) for j in m.base.journal] == [("squadron.demande", "BRAVO-22", CHEF)]
    assert [(x["champ"], x["apres"]) for x in m.base.journal[0].lignes] == [
        ("demandeur", "Nomad"), ("reponse", "acceptee")]
    # Le second clic voit la réponse déjà donnée.
    assert m.mp(d, "ref", ADJOINT)["embeds"][0]["description"] == "Accepted by Viper."


def test_annuler_contre_accepter(m):
    d = m.demande()

    async def accepter_puis_annuler():
        return await asyncio.gather(
            demandes.trancher(m.base, d.id, "acceptee", CHEF, mp=True),
            demandes.annuler(m.base, PILOTE, BRAVO, "fr"),
        )

    verdict, phrase = asyncio.run(accepter_puis_annuler())
    assert verdict.code == "fait" and d.statut == "acceptee" and phrase.startswith("Tu n'as pas de demande")
    m.discord.membre(PILOTE, [R_ALPHA])
    autre = m.demande()

    async def annuler_puis_accepter():
        return await asyncio.gather(
            demandes.annuler(m.base, PILOTE, BRAVO, "fr"),
            demandes.trancher(m.base, autre.id, "acceptee", CHEF, mp=True),
        )

    _phrase, verdict = asyncio.run(annuler_puis_accepter())
    assert verdict.code == "traitee" and autre.statut == "annulee" and len(m.discord.roles_ecrits()) == 1


@pytest.mark.parametrize("moment", ["lectures", "ecriture"])
def test_fermer_pendant_une_acceptation(m, monkeypatch, moment):
    d = m.demande()

    async def pendant(method, path, **kw):
        reponse = await m.discord(method, path, **kw)
        lecture = method == "GET" and path.endswith(f"/members/{PILOTE}")
        if (moment == "lectures" and lecture) or (moment == "ecriture" and method == "PUT"):
            await rejoindre.put_entree(BRAVO, rejoindre.EntreePayload(entree="fermee"), user=ADMIN, db=m.base)
        return reponse

    monkeypatch.setattr(discord_rsvp, "_bot_request", pendant)
    rendu = m.mp(d, "acc", CHEF)
    if moment == "lectures":
        assert d.statut == "close" and m.discord.roles_ecrits() == []
        assert rendu["embeds"][0]["description"] == "Demande close : l'escadrille a changé d'entrée."
    else:   # le rôle est parti : la réponse le dit
        assert d.statut == "acceptee" and m.discord.roles_ecrits() == [_role_donne(m)]
        assert rendu["embeds"][0]["description"] == "Acceptée par Viper."


@pytest.mark.parametrize("panne,attendu", [
    ("403", "rj_echec"), ("503", "rj_indispo"), ("muet", "rj_indispo"), ("muet_deux_fois", "rj_indispo"),
    ("muet_mais_ecrit", None),
])
def test_discord_refuse_ou_se_tait_a_l_ecriture(m, monkeypatch, panne, attendu):
    d = m.demande()

    async def en_panne(method, path, **kw):
        if method != "PUT":
            return await m.discord(method, path, **kw)
        if panne == "muet_mais_ecrit":
            await m.discord(method, path, **kw)
            return None
        if panne == "muet_deux_fois":
            m.discord.pannes[("GET", f"/members/{PILOTE}")] = None
        return None if panne.startswith("muet") else httpx.Response(int(panne), json={})

    monkeypatch.setattr(discord_rsvp, "_bot_request", en_panne)
    rendu = m.mp(d, "acc", CHEF)
    if attendu is None:
        assert d.statut == "acceptee" and m.base.ouvertes_de(PILOTE) == [(1, "member"), (BRAVO, "member")]
        return
    assert d.statut == "attente" and "components" not in rendu and m.base.journal == []
    assert rendu["content"] == {"rj_echec": "Discord a refusé. Préviens un administrateur.",
                                "rj_indispo": "Discord ne répond pas. Réessaie dans un instant."}[attendu]
    assert m.discord.recus(PILOTE) == [] and m.discord.modifies() == []
    assert m.appels == (["escadrilles"] if panne == "muet_deux_fois" else [])


@pytest.mark.parametrize("cas", ["absent", "reglement"])
def test_le_membre_parti_la_demande_se_clot(m, cas):
    d = m.demande()
    if cas == "absent":
        del m.discord.membres[PILOTE]
    else:
        m.discord.membre(PILOTE, [], pending=True)
    rendu = m.mp(d, "acc", CHEF)
    assert (d.statut, d.repondue_par) == ("close", CHEF) and m.discord.roles_ecrits() == []
    phrase = "Demande close : Nomad n'est plus membre du serveur, ou n'en a pas accepté le règlement."
    assert rendu["embeds"][0]["description"] == phrase and m.base.journal == []
    assert len(m.discord.modifies()) == 2 and m.discord.recus(PILOTE) == []


def test_deja_porteur_accepte_sans_ecriture_puis_la_personne_l_apprend(m):
    d = m.demande()
    m.discord.membre(PILOTE, [R_ALPHA, R_BRAVO, R_PORTE])
    m.mp(d, "acc", CHEF)
    assert d.statut == "acceptee" and m.discord.roles_ecrits() == []
    (reponse,) = m.discord.recus(PILOTE)
    assert reponse["content"] == "Ta demande pour **BRAVO-22** est acceptée. Ton rôle Discord est donné."
    assert [b["style"] for b in _boutons(reponse)] == [5]
    m.discord.membre(PILOTE, [R_ALPHA])
    # Acceptée pour de vrai : le rôle s'écrit, avec son motif d'audit ; refusée : aucun rôle, sans bouton.
    seconde = m.demande()
    m.mp(seconde, "acc", ADJOINT)
    assert [motif for method, _c, _j, motif in m.discord.appels if method == "PUT"] == [
        "Ready Room : BRAVO-22, demande acceptée"]
    m.discord.membre(PILOTE, [R_ALPHA])
    troisieme = m.demande()
    m.mp(troisieme, "ref", CHEF)
    dernier = m.discord.recus(PILOTE)[-1]
    assert dernier["content"] == "Ta demande pour **BRAVO-22** est refusée." and "components" not in dernier
    assert len(m.discord.roles_ecrits()) == 1


# --- Les quatre chemins qui closent ---------------------------------------------------


@pytest.mark.parametrize("chemin", ["fermee", "libre", "sommeil", "amie"])
def test_quitter_validation_clot_les_demandes(m, chemin):
    d = m.demande()
    if chemin in ("fermee", "libre"):
        asyncio.run(rejoindre.put_entree(BRAVO, rejoindre.EntreePayload(entree=chemin), user=ADMIN, db=m.base))
    elif chemin == "sommeil":
        asyncio.run(command_api.sleep_squadron(BRAVO, ADMIN, m.base))
    else:
        m.base.memberships.clear()
        asyncio.run(command_api.update_squadron(
            BRAVO, command_api.SquadronUpdatePayload(amie=True), retirer_amis=False, confirmer_membres=False,
            user=ADMIN, db=m.base))
    assert (d.statut, d.repondue_par) == ("close", None)
    m.finir()
    assert [j["embeds"][0]["description"] for _c, j in m.discord.modifies()] == [
        "Demande close : l'escadrille a changé d'entrée.",
        "Request closed: the squadron changed how members join."]
    assert [c["content"] for c in m.discord.recus(PILOTE)] == [
        "Ta demande pour **BRAVO-22** est close : l'escadrille a changé d'entrée. Lance /readyroom sur le serveur "
        "pour voir où tu en es."]
    assert [j.action for j in m.base.journal] in (["squadron.entree"], ["squadron.sleep"], ["squadron.edit"])


# --- Le message public ------------------------------------------------------------------


def test_message_public_tout_libre_a_l_octet_et_au_plafond():
    def sq(i, designation, appareils, entree="libre"):
        return Squadron(id=i, designation=designation, status="actif", discord_role_id=str(i), aircraft=appareils,
                        entree_discord=entree)

    toutes = [sq(1, "ALPHA-11", ["Mi-24P", "Mi-8"]), sq(2, "BRAVO_22", None), sq(3, "E*3", ["F-4E"])]
    # Les empreintes du message du premier lot : un message publié ne passe pas à « À mettre à jour ».
    assert {lang: rejoindre.empreinte(rejoindre.payload_message(toutes, lang)) for lang in ("fr", "en")} == {
        "fr": "02178fa2f8e02584ac93e4a0e93244c9c948bb4b78dadc31b7baa357be5e6a0b",
        "en": "b8f2335fc0c5314c172745db42a16f86d1710695ccfbe35b8638184d432a9c6d",
    }
    pleines = [sq(i, "_" * 78 + f"{i:02d}", ["_" * 40] * 8, "validation") for i in range(rejoindre.PLAFOND)]
    for lang, mention in (("fr", " (sur validation)"), ("en", " (on approval)")):
        message = rejoindre.payload_message(pleines, lang)
        assert len(message["embeds"][0]["description"]) <= 4096
        libelles = [b["label"] for r in message["components"] for b in r["components"]][:-1]
        assert len(libelles) == 24 and all(len(x) == 80 and x.endswith(mention) for x in libelles)
    mixte = rejoindre.payload_message([sq(4, "DELTA-44", ["AH-64D"], "validation")], "fr")
    assert mixte["embeds"][0]["description"].endswith("**DELTA-44** · AH-64D\n-# Sur validation du chef ou adjoint")


# --- Les routes ------------------------------------------------------------------------


def test_routes_entree_et_role_delegue(m):
    entree = lambda sid, valeur: rejoindre.put_entree(
        sid, rejoindre.EntreePayload(entree=valeur), user=ADMIN, db=m.base)
    poser = lambda role, user=ADMIN: rejoindre.put_delegue(
        rejoindre.DeleguePayload(role=role), user=user, db=m.base)
    assert _refus_http(poser(R_OFF, {"id": str(CHEF)}))[0] == 403
    for role in (R_ALPHA, R_BRAVO, GUILDE, "900000000000000099"):   # ouvertes, @everyone, inconnu
        assert _refus_http(poser(role)) == (409, {"code": "delegue"}), role
    assert asyncio.run(poser(R_OFF)) == {"role": R_OFF}
    asyncio.run(entree(1, "fermee"))
    assert asyncio.run(poser(R_ALPHA)) == {"role": R_ALPHA}
    assert _refus_http(entree(1, "validation")) == (409, {"code": "role_delegue"})
    assert rejoindre.refus(statut="actif", role_id=R_OFF, amie=False, capacites={"command.access"},
                           delegue=R_OFF) == "role_delegue"
    m.discord.pannes[("GET", "/")] = None
    assert _refus_http(poser(R_OFF)) == (503, {"code": "discord_injoignable"})
    assert asyncio.run(poser(None)) == {"role": None} and "_rejoindre_delegue" not in m.base.reglages
    assert [(j.action, j.lignes[0]["champ"], j.lignes[0]["apres"]) for j in m.base.journal
            if j.action == "rejoindre.delegue"] == [
        ("rejoindre.delegue", "discord_role_id", R_OFF), ("rejoindre.delegue", "discord_role_id", R_ALPHA),
        ("rejoindre.delegue", "discord_role_id", None)]
    m.discord.pannes.clear()
    asyncio.run(entree(1, "validation"))   # mêmes contrôles que `libre`
    m.discord.role(R_ALPHA)["position"] = 60
    asyncio.run(entree(1, "fermee"))
    assert _refus_http(entree(1, "validation")) == (409, {"code": "trop_haut"})

    class _Capture:
        async def execute(self, stmt):
            self.params = _sql(stmt)[1]
            return _Res([])

    db = _Capture()
    asyncio.run(effectif.deux_actives(db))
    assert {"libre", "validation"} <= set(db.params.values())   # plus rien à signaler dès qu'une est ouverte


def test_routes_de_lecture(m):
    m.delegue()
    m.porteur()
    m.discord.membre(AUTRE, [])
    m.demande()
    seconde = m.demande(AUTRE)
    seconde.demandee_le = _il_y_a(days=1)
    m.base.profil(PILOTE, "Nomad")
    m.base.membre(PILOTE, 1)
    m.discord.appels.clear()
    lire = lambda uid: asyncio.run(rejoindre.get_demandes(user={"id": str(uid)}, db=m.base))
    lu = lire(ADMIN["id"])
    assert lu["concerne"] and [(x["id"], x["designation"], x["deja"]) for x in lu["demandes"]] == [
        (seconde.id, "BRAVO-22", []), (1, "BRAVO-22", ["ALPHA-11"])]
    assert lire(CHEF) == lu and lire(ADJOINT) == lu
    assert lire(PORTEUR) == {"concerne": False, "demandes": []}
    assert m.discord.appels == []   # aucun appel à Discord
    assert _refus_http(rejoindre.get_demandes(user={"id": "1", "invite": True}, db=m.base))[0] == 403

    reglage = asyncio.run(rejoindre.get_rejoindre(user=ADMIN, db=m.base))
    assert reglage["bot"]["roles"] == ["Bot"] and reglage["delegue"] == {
        "role": R_OFF, "nom": "Officier", "valable": True,
        "choix": [{"id": R_OFF, "nom": "Officier"}, {"id": R_PORTE, "nom": "Porte"}]}
    assert [e["demandes"] for e in reglage["escadrilles"]] == [
        None, {"chef": "Viper", "adjoint": "Raven", "porteurs": 1}]
    m.delegue(R_BRAVO)   # devenu celui d'une escadrille ouverte : aucun droit, personne à prévenir
    m.discord.pannes[("GET", "/")] = None
    rejoindre.discord_droits.vider_cache()
    muet = asyncio.run(rejoindre.get_rejoindre(user=ADMIN, db=m.base))
    assert muet["bot"]["nom"] is None and muet["bot"]["roles"] is None
    assert muet["delegue"] == {"role": R_BRAVO, "nom": None, "valable": False, "choix": []}
    assert muet["escadrilles"][1]["demandes"]["porteurs"] == 0


def test_route_repondre_au_centre(m):
    m.delegue()
    m.porteur()
    d = m.demande()
    repondre = lambda uid, reponse="acceptee", demande=d.id: rejoindre.put_demande(
        demande, rejoindre.ReponsePayload(reponse=reponse), user={"id": str(uid), "name": "x"}, db=m.base)
    for uid, demande in ((PORTEUR, d.id), (PILOTE, d.id), (CHEF, 404), (CHEF, 2 ** 64)):
        assert _refus_http(repondre(uid, demande=demande))[0] == 404, (uid, demande)
    m.discord.pannes[("PUT", "/roles/")] = 403
    assert _refus_http(repondre(CHEF)) == (409, {"code": "role"})
    m.discord.pannes = {("GET", f"/members/{PILOTE}"): None}
    assert _refus_http(repondre(CHEF)) == (503, {"code": "discord_injoignable"})
    m.discord.pannes = {}
    m.discord.role(R_BRAVO)["position"] = 60
    assert _refus_http(repondre(CHEF)) == (409, {"code": "trop_haut"})
    m.discord.role(R_BRAVO)["position"] = 11
    assert d.statut == "attente" and asyncio.run(repondre(CHEF)) == {"id": d.id, "statut": "acceptee"}
    m.finir()
    assert d.statut == "acceptee" and len(m.discord.recus(PILOTE)) == 1
    assert _refus_http(repondre(ADJOINT, "refusee")) == (409, {"code": "traitee"})
    m.discord.membre(PILOTE, [])
    partie = m.demande()
    del m.discord.membres[PILOTE]
    assert _refus_http(repondre(CHEF, demande=partie.id)) == (409, {"code": "partie"})
    assert partie.statut == "close"


def test_un_role_gere_par_une_integration_se_dit(monkeypatch):
    async def roles(method, path, **kw):
        return httpx.Response(200, json=[
            {"id": "1", "name": "Pilote", "managed": False}, {"id": "2", "name": "Bot", "managed": True},
        ])

    monkeypatch.setattr(command_api, "_bot_request", roles)
    monkeypatch.setattr(command_api, "_DISCORD_ROLES_CACHE", {"roles": None, "fetched_at": 0.0})
    assert asyncio.run(command_api.get_discord_roles())["roles"] == [
        {"id": "2", "name": "Bot", "gere": True}, {"id": "1", "name": "Pilote", "gere": False}]


# --- Après relecture : un rôle déjà donné, le droit relu, la clôture, le nom --------------------


MUET = "Discord ne répond pas. Réessaie dans un instant."


def _edite(donnees) -> tuple:
    """Ce qui change au message cliqué : le texte, et les boutons (`None` : ils restent)."""
    return donnees["content"], donnees.get("components")


def _ref(m, uid, demande, reponse="refusee"):
    return rejoindre.put_demande(
        demande.id, rejoindre.ReponsePayload(reponse=reponse), user={"id": str(uid), "name": "x"}, db=m.base)


def test_refuser_un_role_deja_porte_la_demande_finit_acceptee(m):
    d = m.demande()
    m.discord.membre(PILOTE, [R_ALPHA, R_BRAVO])
    rendu = m.mp(d, "ref", CHEF)
    assert (d.statut, d.repondue_par) == ("acceptee", CHEF) and m.discord.roles_ecrits() == []
    assert rendu["embeds"][0]["description"] == "Acceptée par Viper." and rendu["components"] == []
    assert {x["champ"]: x["apres"] for x in m.base.journal[-1].lignes}["reponse"] == "acceptee"
    assert m.base.ouvertes_de(PILOTE) == [(1, "member"), (BRAVO, "member")] and len(m.discord.modifies()) == 2
    (reponse,) = m.discord.recus(PILOTE)
    assert reponse["content"].startswith("Ta demande pour **BRAVO-22** est acceptée.")
    # Au Centre : la demande a déjà sa réponse.
    m.discord.membre(PILOTE, [R_ALPHA])
    seconde = m.demande()
    m.discord.membre(PILOTE, [R_ALPHA, R_BRAVO])
    assert _refus_http(_ref(m, CHEF, seconde)) == (409, {"code": "traitee"})
    m.finir()
    assert seconde.statut == "acceptee" and m.discord.roles_ecrits() == []


def test_annuler_un_role_deja_porte_la_demande_finit_acceptee(m):
    d = m.demande()
    m.discord.membre(PILOTE, [R_ALPHA, R_BRAVO])
    donnees, suites = m.clic("an")
    m.finir(suites)
    assert donnees == {"content": "Tu es déjà dans **BRAVO-22**.", "components": []}
    assert (d.statut, d.repondue_par) == ("acceptee", PILOTE) and m.discord.roles_ecrits() == []
    assert [j["embeds"][0]["description"] for _c, j in m.discord.modifies()] == [
        "Acceptée par Nomad.", "Accepted by Nomad."]
    assert m.discord.recus(PILOTE) == [] and m.base.journal == []
    assert m.base.ouvertes_de(PILOTE) == [(1, "member"), (BRAVO, "member")]


def test_refuser_et_annuler_discord_muet_rien_ne_change(m):
    d = m.demande()
    m.discord.pannes = {("GET", f"/members/{PILOTE}"): None}
    assert _edite(m.mp(d, "ref", CHEF)) == (MUET, None)
    assert _refus_http(_ref(m, CHEF, d)) == (503, {"code": "discord_injoignable"})
    assert m.clic("an")[0] == {"content": MUET}   # le bouton reste
    assert d.statut == "attente" and m.base.journal == [] and m.discord.modifies() == []


def test_une_erreur_apres_le_role_ecrit_ne_le_dit_pas_refuse(m, monkeypatch, caplog):
    d = m.demande()

    async def en_echec(*a, **kw):
        raise RuntimeError("base coupée")

    with monkeypatch.context() as panne:
        panne.setattr(demandes, "_conclure", en_echec)
        rendu = m.mp(d, "acc", CHEF)
    assert _edite(rendu) == (MUET, None)
    assert d.statut == "attente" and m.discord.roles_ecrits() == [_role_donne(m)]
    assert "le rôle a pu l'être" in caplog.text
    with monkeypatch.context() as panne:   # la réponse de secours du message privé
        panne.setattr(demandes, "_repondre_mp", en_echec)
        assert _edite(m.mp(d, "acc", CHEF)) == (MUET, None)
    m.mp(d, "ref", ADJOINT)
    assert d.statut == "acceptee" and len(m.discord.roles_ecrits()) == 1


@pytest.mark.parametrize("qui", [PORTEUR, CHEF])
def test_qui_perd_son_role_pendant_les_lectures_ne_repond_plus(m, monkeypatch, qui):
    if qui == PORTEUR:
        m.base.memberships.clear()
        m.delegue()
        m.porteur()
    d = m.demande()

    async def pendant(method, path, **kw):
        reponse = await m.discord(method, path, **kw)
        if method == "GET" and path.endswith(f"/members/{PILOTE}"):
            m.discord.membre(qui, [])
        return reponse

    monkeypatch.setattr(discord_rsvp, "_bot_request", pendant)
    for action in ("acc", "ref"):
        m.discord.membre(qui, [R_OFF if qui == PORTEUR else R_BRAVO])
        rendu = m.mp(d, action, qui)
        assert _edite(rendu) == ("Tu ne peux pas répondre à cette demande.", []), action
    assert d.statut == "attente" and m.discord.roles_ecrits() == [] and m.base.journal == []


def test_une_cloture_pendant_l_ecriture_ne_s_annonce_pas(m, monkeypatch):
    d = m.demande()
    annonces = []

    async def pendant(method, path, **kw):
        reponse = await m.discord(method, path, **kw)
        if method == "PUT":
            await rejoindre.put_entree(BRAVO, rejoindre.EntreePayload(entree="fermee"), user=ADMIN, db=m.base)
            annonces.append(asyncio.ensure_future(m.lancees.pop(0)))   # l'annonce de clôture part aussitôt
            for _ in range(20):
                await asyncio.sleep(0)
        return reponse

    monkeypatch.setattr(discord_rsvp, "_bot_request", pendant)
    m.mp(d, "acc", CHEF)
    assert d.statut == "acceptee" and len(annonces) == 1
    assert [j["content"] for j in m.discord.recus(PILOTE)] == [
        "Ta demande pour **BRAVO-22** est acceptée. Ton rôle Discord est donné."]
    assert [j["embeds"][0]["description"] for _c, j in m.discord.modifies()] == [
        "Acceptée par Viper.", "Accepted by Viper."]


def test_une_lecture_en_echec_avant_la_demande_n_en_ecrit_aucune(m, monkeypatch):
    async def en_echec(db):
        raise RuntimeError("base coupée")

    monkeypatch.setattr(rejoindre, "_escadrilles", en_echec)
    with pytest.raises(RuntimeError):
        m.clic()
    assert m.base.demandes == {} and m.discord.mp == []


def test_un_nom_ne_fait_pas_de_lien(m):
    d = m.demande()
    d.nom, lien = "[ici](https://exemple.test)", "\\[ici\\](https://exemple.test)"
    demande = demandes.message_demande(d, "BRAVO-22", ["[A]"], None, "fr", True)["embeds"][0]
    assert demande["title"].startswith(lien) and demande["description"] == "Déjà dans : \\[A\\]"
    d.statut, d.repondue_par = "acceptee", CHEF
    assert demandes.message_clos(d, "BRAVO-22", d.nom, "fr")["embeds"][0]["description"] == f"Acceptée par {lien}."
    d.statut = "close"
    assert demandes.message_clos(d, "BRAVO-22", None, "fr")["embeds"][0]["description"].startswith(
        f"Demande close : {lien} n'est plus")


def test_refuser_un_membre_parti_la_demande_se_clot(m):
    d = m.demande()
    del m.discord.membres[PILOTE]
    rendu = m.mp(d, "ref", CHEF)
    assert (d.statut, d.repondue_par) == ("close", CHEF) and m.base.journal == []
    assert rendu["embeds"][0]["description"].startswith("Demande close : Nomad n'est plus membre")
    assert m.discord.recus(PILOTE) == []
