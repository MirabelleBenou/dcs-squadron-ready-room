"""Lot « L'accès de tout le serveur » (rr-v2.0.1+41) : l'option de l'écran Droits qui fait entrer tout membre du serveur
Discord sans rôle.

Sans base ni réseau : les cases de la porte (connexion, `/readyroom`, clic, session en cours), l'appel, le droit de créer
et les évènements privés, la route et ses comptes, le diagnostic ; dans un vrai navigateur (sauté sans Playwright ou sans
Chromium), la case de l'écran Droits et l'éditeur d'évènement. Les noms et les identifiants sont inventés."""
from __future__ import annotations

import asyncio
import json
import mimetypes
import sys
import uuid
from datetime import date, datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import unquote, urlsplit

import pytest
from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy.sql.dml import Delete, Insert, Update
from starlette.requests import Request

sys.path.insert(0, str(Path(__file__).resolve().parent))

from app import (api, appel, auth, capabilities, connexion_secours, depots, discord_droits, discord_rsvp, effectif,
                 events, langue, photos)
from app.command import acces
from app.command import api as command_api
from app.config import settings
from app.main import _INDEX_HTML
from app.models import LoginLink, Profile, SquadronMembership
from app.schemas import EventCreate, EventPatchBody
import test_agenda as flux
import test_depots as depo
import test_discord_droits as droits_discord
import test_escadre_centre_acces as centre
import test_routes_seance as seance
from test_planif_prive import (ROLE_AMI, ROLE_PILOTE, _Base, _capacites_amis, _clic_ami, _evenement, _jour, _params,
                               _Resultat, _routes_evenements)

ADM = "700000000000000900"
SANS = "700000000000000903"          # aucun rôle
R_ESC = "700000000000000503"         # le rôle d'une escadrille, hors de la porte
R_AMIE = "700000000000000504"        # le rôle d'une escadrille amie
SEUL = {"id": SANS, "roles": [], "archive": False}


def _option(monkeypatch, ouvert: bool, porte=(ROLE_PILOTE,)):
    """L'option et la porte par rôle, posées dans leurs caches ; `ADM` seul administrateur."""
    monkeypatch.setattr(auth, "_acces_serveur_cache", ouvert)
    monkeypatch.setattr(auth, "_app_access_cache", set(porte))
    monkeypatch.setattr(settings, "ADMIN_IDS", ADM)
    monkeypatch.setattr(settings, "ADMINS_NOMMES", frozenset())
    monkeypatch.setattr(settings, "MODE_DEMO", False)


class _Lignes:
    """Une base qui rend `lignes` à toute lecture et note ce qu'on lui écrit."""

    def __init__(self, lignes=(), objets=None):
        self.lignes, self.objets, self.ecrits, self.ajouts, self.commits = list(lignes), objets or {}, [], [], 0

    async def execute(self, stmt):
        if isinstance(stmt, Insert):
            self.ecrits.append(stmt.table.name)
        return _Resultat(self.lignes)

    async def get(self, modele, cle, **_kw):
        return self.objets.get(modele)

    def add(self, objet):
        self.ajouts.append(objet)

    async def commit(self):
        self.commits += 1


# --- La porte ------------------------------------------------------------------------------------------------------


def test_l_option_se_lit_une_fois_et_seul_1_l_allume(monkeypatch):
    for valeurs, attendu in ((["1"], True), (["0"], False), (["true"], False), ([], False)):
        monkeypatch.setattr(auth, "_acces_serveur_cache", None)
        assert asyncio.run(auth.acces_serveur_ouvert(_Lignes(valeurs))) is attendu, valeurs
        assert asyncio.run(auth.acces_serveur_ouvert(None)) is attendu   # en cache : aucune lecture de plus
    auth.invalidate_acces_serveur_cache()
    assert auth._acces_serveur_cache is None


@pytest.mark.parametrize("ouvert", [True, False])
def test_porte_et_session_en_cours(monkeypatch, ouvert):
    _option(monkeypatch, ouvert)
    for user, attendu in (({"id": ADM, "roles": []}, True),
                          ({"id": SANS, "roles": [ROLE_PILOTE], "archive": True}, True),
                          (SEUL, ouvert),
                          ({"id": SANS, "roles": [], "archive": True}, False),
                          ({"id": SANS, "roles": []}, False)):          # la clé absente ferme
        assert asyncio.run(auth.has_app_access(None, user)) is attendu, user
    # La session en cours : les rôles et l'archive se lisent sur le profil.
    for archive_le, attendu in ((None, ouvert), (datetime(2026, 12, 1, tzinfo=timezone.utc), False)):
        profil = SimpleNamespace(roles_snapshot=[], squadron="Free Agent", archived_at=archive_le)
        demande = SimpleNamespace(session={"id": SANS})
        if attendu:
            assert asyncio.run(auth.get_current_user(demande, _Lignes(objets={Profile: profil})))["archive"] is False
        else:
            with pytest.raises(HTTPException) as e:
                asyncio.run(auth.get_current_user(demande, _Lignes(objets={Profile: profil})))
            assert e.value.status_code == 401


@pytest.mark.parametrize("ouvert", [True, False])
def test_porte_connexion_discord(monkeypatch, ouvert):
    _option(monkeypatch, ouvert)
    membre = {}

    class _Discord:
        async def authorize_access_token(self, request):
            return {}

        async def get(self, chemin, token=None):
            corps = {"id": membre["id"], "username": "pilote"} if chemin == "users/@me" else membre["corps"]
            statut = 404 if corps is None else 200
            return SimpleNamespace(status_code=statut, json=lambda: corps, raise_for_status=lambda: None)

    async def appliquer(db, pid, roles, peut_entrer):
        return "Free Agent"

    monkeypatch.setattr(auth.oauth, "discord", _Discord(), raising=False)
    monkeypatch.setattr(auth, "appliquer_roles", appliquer)
    monkeypatch.setattr(auth, "_ouvrir_session", lambda *a: None)
    refus = "noaccess_reglement" if ouvert else "noaccess_sans_role"
    for ident, corps, attendu in (
        (SANS, {"roles": []}, None if ouvert else "noaccess_sans_role"),
        (SANS, {"roles": [], "pending": False}, None if ouvert else "noaccess_sans_role"),
        (SANS, {"roles": [], "pending": True}, refus),
        (SANS, {"roles": [ROLE_PILOTE], "pending": True}, None),
        (ADM, {"roles": [], "pending": True}, None),
        (SANS, None, "noaccess_non_membre"),          # hors du serveur : rien ne change
    ):
        membre.update(id=ident, corps=corps)
        demande = Request({"type": "http", "method": "GET", "path": "/auth/callback", "headers": [],
                           "query_string": b"", "session": {}, "scheme": "https", "server": ("t", 443)})
        base = _Lignes(objets={Profile: SimpleNamespace()})
        rendu = asyncio.run(auth.callback(demande, base))
        if attendu is None:
            assert rendu.status_code == 307 and base.ecrits == ["profiles"], corps
        else:
            assert rendu.status_code == 403 and not base.ecrits, corps
            assert langue.textes("en")[attendu] in rendu.body.decode(), corps


@pytest.mark.parametrize("ouvert", [True, False])
def test_porte_commande_readyroom(monkeypatch, ouvert):
    _option(monkeypatch, ouvert)
    entres = []

    async def appliquer(db, pid, roles, peut_entrer):
        entres.append(pid)

    async def lien(db, pid, source, par):
        return "https://t/auth/lien#x", None

    monkeypatch.setattr(connexion_secours, "appliquer_roles", appliquer)
    monkeypatch.setattr(connexion_secours, "emettre_lien", lien)
    for roles, pending, attendu in (([], False, None if ouvert else "cmd_sans_acces"),
                                    ([], True, "cmd_reglement" if ouvert else "cmd_sans_acces"),
                                    ([ROLE_PILOTE], True, None)):
        entres.clear()
        rendu = asyncio.run(connexion_secours._traiter(_Lignes(), {
            "data": {"name": "readyroom"}, "locale": "fr",
            "member": {"user": {"id": SANS, "username": "pilote"}, "roles": roles, "pending": pending}}))
        if attendu is None:
            assert entres == [int(SANS)], (roles, pending)
        else:
            assert not entres and rendu["data"]["content"] == langue.textes("fr")[attendu], (roles, pending)


@pytest.mark.parametrize("ouvert", [True, False])
def test_porte_clic_de_reponse(monkeypatch, ouvert):
    for prive in (False, True):
        _, ecrites, roles, profils = _clic_ami(monkeypatch, prive=prive)
        monkeypatch.setattr(auth, "_acces_serveur_cache", ouvert)
        evenement = _evenement(prive=prive)
        base = _Base(events_=[evenement], capacites=_capacites_amis())

        def clic(les_roles, pending=False):
            return asyncio.run(discord_rsvp._handle_rsvp_click(base, {
                "data": {"custom_id": f"rsvp:v1:{evenement.id}:{evenement.start_at.date().isoformat()}:present"},
                "member": {"user": {"id": SANS, "username": "pilote"}, "roles": les_roles, "pending": pending}}))

        rendu = clic([])
        if ouvert and not prive:
            assert rendu["type"] == 7 and roles == [(int(SANS), set(), True)] and ecrites == [int(SANS)]
        else:
            phrase = "Cet évènement est réservé à l'escadre." if ouvert else "Accès non autorisé"
            assert rendu["data"]["content"].startswith(phrase) and not (ecrites or roles or profils)
        ecrites.clear()
        assert clic([], pending=True)["data"]["content"].startswith("Accès non autorisé") and not ecrites
        assert clic([ROLE_PILOTE])["type"] == 7 and ecrites == [int(SANS)]   # un rôle de la porte voit le privé


def test_entrant_sans_role(monkeypatch):
    def joue(ident, roles, escadrilles=()):
        return asyncio.run(auth.entrant_sans_role(_Lignes(escadrilles), ident, roles))

    _option(monkeypatch, True)
    assert joue(SANS, []) is True and joue(None, []) is True
    assert joue(SANS, [], escadrilles=[(1,)]) is False     # membre d'une escadrille active
    assert joue(SANS, [ROLE_PILOTE]) is False and joue(ADM, []) is False
    _option(monkeypatch, False)
    assert joue(SANS, []) is False


# --- L'appel -------------------------------------------------------------------------------------------------------

# Le serveur mêlé : (identifiant, rôles, bot, pending). 1 à 6 n'ont pas de fiche ; 7 et 9 sont aux Archives ; 8 est parti.
SERVEUR = [(1, [], False, False), (2, [], False, True), (3, [], True, False), (4, [ROLE_AMI], False, False),
           (5, [R_AMIE], False, False), (6, [R_ESC], False, False), (7, [], False, False), (9, [], False, True),
           (10, [], False, True)]
CONNUS = {7: appel.HORS, 8: appel.FA, 9: appel.HORS, 10: appel.FA}


def _faire_appel(monkeypatch, *, liste_lisible=True):
    """`appel._appel` sur `SERVEUR` : rend `(créés, {profil: peut_entrer})`."""
    crees, appliques = [], {}

    def corps(n, roles, bot, pending):
        return {"user": {"id": str(n), "username": f"p{n}", "bot": bot}, "roles": roles, "pending": pending}

    async def discord(methode, chemin, json_body=None):
        if "?limit=" in chemin:
            statut, rendu = (200, [corps(*m) for m in SERVEUR]) if liste_lisible else (403, {})
        else:
            n = int(chemin.rsplit("/", 1)[1])
            trouve = next((m for m in SERVEUR if m[0] == n), None)
            statut, rendu = (200, corps(*trouve)) if trouve else (404, {"code": 10007})
        return SimpleNamespace(status_code=statut, json=lambda: rendu)

    class _Session:
        async def __aenter__(self):
            return _Lignes([n for n, case in CONNUS.items() if case != appel.HORS])

        async def __aexit__(self, *a):
            return False

    async def cases(db):
        return dict(CONNUS), {n: f"p{n}" for n in CONNUS}

    async def personne(db):
        return set()

    async def amis(db):
        return {ROLE_AMI}

    async def amies(db):
        return {R_AMIE}

    async def escadrille(db, roles):
        return [1] if R_ESC in roles else []

    async def creer(db, membre, roles):
        crees.append(int(membre["user"]["id"]))
        return int(membre["user"]["id"])

    async def appliquer(db, pid, roles, peut_entrer):
        appliques[pid] = peut_entrer

    async def collecter(ids, lire):
        return {pid: await lire(pid) for pid in ids}

    for nom, valeur in (("_bot_request", discord), ("AsyncSessionLocal", _Session), ("_cases", cases),
                        ("_amis_role_ids", amis), ("_roles_amies", amies), ("_resolve_squadron_ids", escadrille),
                        ("_creer_profil", creer), ("appliquer_roles", appliquer), ("collecter", collecter)):
        monkeypatch.setattr(appel, nom, valeur)
    monkeypatch.setattr(effectif, "reserve_seule", personne)
    monkeypatch.setattr(effectif, "sans_role_jamais_venus", personne)   # lot « rr-acces-premiere-connexion »
    monkeypatch.setattr(settings, "DISCORD_BOT_TOKEN", "jeton-fictif")
    assert asyncio.run(appel._appel("test"))["erreur"] is None
    return sorted(crees), appliques


@pytest.mark.parametrize("ouvert", [True, False])
def test_appel_sur_un_serveur_mele(monkeypatch, ouvert):
    _option(monkeypatch, ouvert)
    crees, appliques = _faire_appel(monkeypatch)
    if ouvert:
        # Ni le bot (3) ni le `pending` sans rôle (2) ; l'archivé présent (7) revient, le `pending` archivé (9) non, celui
        # qui est à l'effectif (10) y reste ; le parti (8) sort.
        assert crees == [1, 4, 5, 6]
        assert appliques == {1: True, 4: True, 5: True, 6: True, 7: True, 8: False, 9: False, 10: True}
    else:   # les règles d'aujourd'hui : seul le rôle d'une escadrille crée une fiche, les sans-rôle sortent
        assert crees == [6]
        assert appliques == {6: False, 7: False, 8: False, 9: False, 10: False}


def test_appel_liste_illisible_personne_n_entre(monkeypatch):
    _option(monkeypatch, True)
    crees, _ = _faire_appel(monkeypatch, liste_lisible=False)
    assert crees == []


# --- Créer un évènement, les privés, le module Escadre -----------------------------------------------------------------


@pytest.mark.parametrize("base_parle", [False, True])
def test_droit_de_creer(monkeypatch, base_parle):
    async def parle(db):
        return base_parle

    async def capacite(db, roles, cap):
        return (cap == "planif.ami" and ROLE_AMI in roles) or (base_parle and cap == "event.create" and "REGLE" in roles)

    async def compte(db, pid, cap):
        return base_parle and pid == 5

    async def amie(db, roles, pid=None, porte=None):
        return 1 if R_AMIE in roles else None

    for nom, valeur in (("_event_create_base_authoritative", parle), ("has_capability", capacite),
                        ("has_account_capability", compte), ("amie_du_membre", amie)):
        monkeypatch.setattr(capabilities, nom, valeur)

    def u(roles=(), ident=SANS, **cles):
        return {"id": ident, "roles": list(roles), "archive": False, **cles}

    for ouvert in (True, False):
        _option(monkeypatch, ouvert)
        for user, attendu in (
            (u(ident=ADM), True),
            (u(), ouvert),
            (u([ROLE_PILOTE]), ouvert),                       # un rôle de la porte sans droit de créer
            (u(["REGLE"]), base_parle or ouvert),
            (u(ident="5"), base_parle or ouvert),             # la personne réglée
            (u([ROLE_AMI]), False),
            (u([ROLE_AMI, "REGLE"]), base_parle),             # réglé : il garde son droit
            (u([R_AMIE]), False),
            (u(invite=True), False),
            (u(archive=True), False),
            ({"id": SANS, "roles": []}, False),               # la clé absente ferme
        ):
            assert asyncio.run(capabilities.can_create_event(None, user)) is attendu, (ouvert, user)


def test_creer_le_sien_jamais_prive_ni_celui_d_un_autre(monkeypatch):
    """Les vraies routes et les vrais droits : l'entrant sans rôle crée, modifie le sien, pas celui d'un autre."""
    reels = events.can_create_event, events.can_edit_event
    _routes_evenements(monkeypatch)
    monkeypatch.setattr(events, "can_create_event", reels[0])
    monkeypatch.setattr(events, "can_edit_event", reels[1])
    _option(monkeypatch, True)
    autre = _evenement()
    base = _Base(events_=[autre])
    corps = dict(type="jeulibre", title="Vol du soir", start_at=f"{_jour(3).isoformat()}T20:00:00+01:00")

    def creer(**plus):
        return asyncio.run(events.create_event(EventCreate(**corps, **plus), user=SEUL, db=base))

    def modifier(ident, patch):
        return asyncio.run(events.patch_event(ident, EventPatchBody(**patch), scope="series", occ_date=None,
                                              version=None, effacer=False, retirer_amis=False, user=SEUL, db=base))

    with pytest.raises(HTTPException) as e:
        creer(prive=True)
    assert (e.value.status_code, e.value.detail) == (403, "Un évènement privé demande un rôle ou une escadrille.")
    assert len(base.events) == 1 and not base.ajouts          # avant toute écriture
    mien = uuid.UUID(creer()["id"])
    assert modifier(mien, {"title": "Renommé"})["title"] == "Renommé"
    with pytest.raises(HTTPException) as e:
        modifier(mien, {"prive": True})
    assert e.value.status_code == 403 and base.events[mien].prive is False
    with pytest.raises(HTTPException) as e:
        modifier(autre.id, {"title": "Pris"})
    assert e.value.status_code == 403
    for ident, attendu in ((mien, True), (autre.id, False)):
        assert asyncio.run(capabilities.can_edit_event(base, SEUL, base.events[ident].created_by)) is attendu


def test_prives_caches_et_module_escadre_ouvert(monkeypatch):
    base = _Base(capacites=_capacites_amis())

    def cache(roles, escadrilles=None):
        return asyncio.run(events.prive_cache_pour(
            base if escadrilles is None else _Lignes(escadrilles), invite=False, admin=False, roles=roles,
            profile_id=int(SANS)))

    def escadre():
        return asyncio.run(capabilities.require_debrief_access(SEUL, base))

    _option(monkeypatch, True)
    assert cache([]) is True and cache([ROLE_PILOTE]) is False and escadre() is SEUL
    _option(monkeypatch, False)
    assert cache([]) is False and cache([ROLE_AMI]) is True     # éteinte : la règle d'aujourd'hui
    with pytest.raises(HTTPException) as e:
        escadre()
    assert e.value.status_code == 403
    # Un membre d'une escadrille active voit les privés, même sans rôle de la porte.
    _option(monkeypatch, True)

    async def pas_ami(db, roles, cap):
        return False

    monkeypatch.setattr(events, "has_capability", pas_ami)
    assert cache([], escadrilles=[(1,)]) is False


def test_me_dit_le_module_et_le_prive(monkeypatch):
    async def non(*a, **k):
        return False

    async def rien(*a, **k):
        return []

    async def aucune(*a, **k):
        return None

    for nom in ("has_capability", "can_create_event", "has_command_access"):
        monkeypatch.setattr(api, nom, non)
    monkeypatch.setattr(api, "get_name_strip_tokens", rien)
    monkeypatch.setattr(api, "_read_wing_dict", aucune)

    def me(ouvert, user=SEUL):
        _option(monkeypatch, ouvert)
        rendu = asyncio.run(api.read_me(user={"name": "Test", "lang": "fr", **user}, db=_Lignes()))
        return "debrief.access" in rendu["capabilities"], rendu["evenement_prive"]

    assert me(True) == (True, False)
    assert me(False) == (False, True)
    assert me(True, {"id": SANS, "roles": [ROLE_PILOTE]}) == (True, True)
    assert me(True, {"id": "0", "roles": [], "invite": True, "invite_jusqua": None})[1] is False


class _Agenda(flux._Base):
    """La base de « Mon agenda », plus les appartenances ouvertes à une escadrille active (`escadrilles`)."""

    escadrilles = ()

    async def execute(self, stmt):
        if stmt.column_descriptions[0]["entity"] is SquadronMembership:
            return _Resultat(self.escadrilles)
        return await super().execute(stmt)


def test_mon_agenda_cache_le_prive_a_l_entrant_sans_role(monkeypatch):
    flux._reglages(monkeypatch)                                  # l'option éteinte
    monkeypatch.setattr(auth, "_app_access_cache", {ROLE_PILOTE})
    ev = flux._evenement("Privé", prive=True)
    profil = flux._profil(roles=())
    base = _Agenda(evenements=[ev], presences=[flux._rep(ev, date(2026, 12, 22), "present")])
    assert [o.titre for o in flux._choisir(base, profil)] == ["Privé"]   # éteinte : la règle d'aujourd'hui
    monkeypatch.setattr(auth, "_acces_serveur_cache", True)
    assert flux._choisir(base, profil) == []
    base.escadrilles = [(1,)]
    assert [o.titre for o in flux._choisir(base, profil)] == ["Privé"]


def test_depot_de_vols_et_images_ouverts_centre_ferme(monkeypatch):
    _option(monkeypatch, True)
    depot = next(r for r in api.router.routes if getattr(r, "path", "") == "/api/debrief/upload")
    assert capabilities.require_debrief_access in [d.call for d in depot.dependant.dependencies]   # il suit le module
    assert asyncio.run(capabilities.require_debrief_access(SEUL, _Base())) is SEUL
    photos._exiger_membre(SEUL)                                  # les images : tout membre
    with pytest.raises(HTTPException) as e:
        asyncio.run(capabilities.require_command_access(SEUL, _Lignes()))
    assert e.value.status_code == 403


# --- Le cache, le lien de secours, le clic d'un membre d'escadrille ------------------------------------------------


def test_une_lecture_partie_avant_l_invalidation_ne_se_garde_pas(monkeypatch):
    monkeypatch.setattr(auth, "_acces_serveur_cache", None)

    class _Lente(_Lignes):
        async def execute(self, stmt):
            auth.invalidate_acces_serveur_cache()      # la fermeture est commitée pendant la lecture
            return await super().execute(stmt)

    assert asyncio.run(auth.acces_serveur_ouvert(_Lente(["1"]))) is True
    assert auth._acces_serveur_cache is None
    assert asyncio.run(auth.acces_serveur_ouvert(_Lignes(["0"]))) is False and auth._acces_serveur_cache is False


@pytest.mark.parametrize("ouvert", [True, False])
def test_lien_de_secours_d_un_entrant_sans_role_emis_puis_suivi(monkeypatch, ouvert):
    _option(monkeypatch, ouvert)
    profil = SimpleNamespace(id=int(SANS), roles_snapshot=[], squadron="Free Agent", archived_at=None, avatar_hash=None,
                             global_name="Pilote", username="pilote", last_login_at=None, locale="fr")

    class _Liens(_Lignes):
        async def execute(self, stmt):
            if isinstance(stmt, Update):               # la consommation du lien
                valeurs = list(_params(stmt).values())
                return _Resultat([(x.profile_id, x.source) for x in self.ajouts
                                  if isinstance(x, LoginLink) and x.token_hash in valeurs])
            return _Resultat([])

    base = _Liens(objets={Profile: profil})

    def emettre():
        return asyncio.run(command_api.post_member_lien_secours(int(SANS), {"id": ADM, "roles": []}, base))

    if not ouvert:
        with pytest.raises(HTTPException) as e:
            emettre()
        assert e.value.status_code == 409 and not base.ajouts
        return
    jeton = emettre()["url"].split("#")[1]

    async def recevoir():
        return {"type": "http.request", "body": json.dumps({"token": jeton}).encode(), "more_body": False}

    demande = Request({"type": "http", "method": "POST", "path": "/auth/lien", "query_string": b"", "session": {},
                       "headers": [(b"content-type", b"application/json")]}, recevoir)
    assert asyncio.run(connexion_secours.entrer_par_lien(demande, base)).status_code == 204
    assert demande.session["id"] == SANS
    assert asyncio.run(auth.get_current_user(SimpleNamespace(session=demande.session), base))["id"] == SANS


def test_clic_d_un_membre_d_escadrille_sans_role_de_la_porte_sur_un_prive(monkeypatch):
    _, ecrites, roles, _profils = _clic_ami(monkeypatch, prive=True)
    _option(monkeypatch, True)

    async def escadrilles(db, les_roles):
        return [1] if R_ESC in les_roles else []

    monkeypatch.setattr(discord_rsvp.squadron_module, "_resolve_squadron_ids", escadrilles)
    evenement = _evenement(prive=True)
    base = _Base(events_=[evenement], capacites=_capacites_amis())
    rendu = asyncio.run(discord_rsvp._handle_rsvp_click(base, {
        "data": {"custom_id": f"rsvp:v1:{evenement.id}:{evenement.start_at.date().isoformat()}:present"},
        "member": {"user": {"id": SANS, "username": "pilote"}, "roles": [R_ESC]}}))
    assert rendu["type"] == 7 and ecrites == [int(SANS)] and roles == [(int(SANS), {R_ESC}, True)]


# --- Les évènements privés par les routes ------------------------------------------------------------------------------


@pytest.mark.parametrize("escadrilles, voit", [((), False), (((1,),), True)])
def test_les_prives_par_les_routes(monkeypatch, escadrilles, voit):
    """Sans rôle de la porte, option allumée : la liste, la fiche, l'occurrence et le tableau hebdo."""
    _routes_evenements(monkeypatch)
    _option(monkeypatch, True)
    prive, public = _evenement(prive=True, titre="Privée"), _evenement(titre="Publique")

    class _Membres(_Base):
        async def execute(self, stmt):
            if not isinstance(stmt, (Delete, Insert)) and stmt.column_descriptions[0]["entity"] is SquadronMembership \
                    and stmt.column_descriptions[0]["name"] == "squadron_id":
                return _Resultat(escadrilles)
            return await super().execute(stmt)

    base = _Membres(events_=[prive, public], capacites=_capacites_amis())

    async def charge(db, de, a):
        return list(base.events.values()), {}

    monkeypatch.setattr(events, "_load_events_and_overrides", charge)
    d = prive.start_at.date()
    attendus = {"Publique", "Privée"} if voit else {"Publique"}
    assert {o["title"] for o in asyncio.run(events.list_events(d, d, SEUL, base))} == attendus
    hebdo = asyncio.run(events.hebdo(d, SEUL, base))
    assert {o["title"] for o in hebdo["current_week"]["occurrences"] + hebdo["next_week"]["occurrences"]} == attendus
    for lecture in (lambda: events.get_event(prive.id, SEUL, base),
                    lambda: events.get_occurrence_detail(prive.id, d, SEUL, base)):
        if voit:
            assert asyncio.run(lecture())["prive"] is True
        else:
            with pytest.raises(HTTPException) as e:
                asyncio.run(lecture())
            assert (e.value.status_code, e.value.detail) == (404, "Évènement introuvable")


class _BasePartages(depo._Base):
    """La base des dépôts, plus les appartenances ouvertes à une escadrille active (`escadrilles`)."""

    escadrilles: tuple = ()

    async def execute(self, stmt):
        if not isinstance(stmt, (Delete, Insert)) and stmt.column_descriptions[0]["entity"] is SquadronMembership \
                and stmt.column_descriptions[0]["name"] == "squadron_id":
            return depo._Resultat(self.escadrilles)
        return await super().execute(stmt)


def test_les_depots_d_un_prive(monkeypatch, tmp_path):
    monkeypatch.setattr(depo, "_Base", _BasePartages)
    base, ev, _, _ = depo._monde(monkeypatch, tmp_path, prive=True)
    monkeypatch.setattr(auth, "_app_access_cache", {ROLE_PILOTE})
    monkeypatch.setattr(auth, "_acces_serveur_cache", True)
    base.escadrilles = ((1,),)                                  # membre d'une escadrille, sans rôle de la porte
    _, rendu = depo._deposer(base, ev, depo.P1, depo._travail())
    depot_id = uuid.UUID(rendu["id"])
    assert [x["id"] for x in depo._lister(base, ev, depo.P1)] == [str(depot_id)]
    base.escadrilles = ()                                       # entrant sans rôle : le privé n'existe pas pour lui
    for geste in (lambda: depo._lister(base, ev, depo.P1), lambda: depo._lire(base, depot_id, depo.P1)):
        with pytest.raises(HTTPException) as e:
            geste()
        assert (e.value.status_code, e.value.detail) == (404, "Évènement introuvable")


class _BaseSeances(seance._Base):
    escadrilles: tuple = ()

    async def execute(self, stmt, *args):
        if not isinstance(stmt, (Delete, Insert, Update)) and stmt.column_descriptions[0]["entity"] is SquadronMembership:
            return _Resultat(self.escadrilles)
        return await super().execute(stmt, *args)


def test_route_prevue_d_un_prive_cachee_a_l_entrant_sans_role(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "DEPOT_STORAGE_DIR", str(tmp_path / "depots"))
    monkeypatch.setattr(settings, "DEBRIEF_STORAGE_DIR", str(tmp_path / "debrief"))
    seance.routes_seance._memoire_routes.clear()
    monkeypatch.setattr(seance, "_Base", _BaseSeances)
    db, ev, session, _depot, _vol = seance._scene(prive=True)
    seance._inscrire(db, ev, seance.AUTRE)                     # inscrit autrefois

    def vues(roles=()):
        return len(seance._lire(db, session, {**seance._moi(seance.AUTRE), "roles": list(roles)})["routes"])

    _option(monkeypatch, True)
    assert vues() == 0
    assert vues([ROLE_PILOTE]) == 1                             # un rôle de la porte : la règle des inscrits
    db.escadrilles = ((1,),)
    assert vues() == 1                                          # un membre d'escadrille, sans rôle de la porte
    db.escadrilles = ()
    _option(monkeypatch, False)
    assert vues() == 1                                          # éteinte : la règle d'aujourd'hui


# --- « Poster sur Discord » --------------------------------------------------------------------------------------------

R_ANNONCE = "910000000000000060"   # un rôle du membre qui lui donne `MENTION_EVERYONE`, hors de la porte


def _poster(monkeypatch, tmp_path, *, ouvert=True, roles=()):
    """Le monde de `test_depots` pour « Poster sur Discord », P1 sans rôle de la porte sauf `roles` : il n'écrit pas
    dans le salon privé. Rend `(base, Discord, identifiant de son dépôt)`."""
    monkeypatch.setattr(depo, "_Base", _BasePartages)
    base, ev, faux, deposes = depo._monde_prevenir(monkeypatch, tmp_path)
    monkeypatch.setattr(auth, "_app_access_cache", {ROLE_PILOTE})
    monkeypatch.setattr(auth, "_acces_serveur_cache", ouvert)
    depots._prevenus.clear()
    discord_droits.vider_cache()
    faux.salons[1]["permission_overwrites"] = [
        droits_discord.overwrite(depo.P1["id"], type_=1, deny=discord_droits.SEND_MESSAGES)]
    faux.membres[depo.P1["id"]] = droits_discord.membre(depo.P1["id"], roles)
    return base, faux, deposes[depo.P1["id"]]


def test_poster_sans_role_reste_dans_ses_droits_discord(monkeypatch, tmp_path):
    base, faux, depot_id = _poster(monkeypatch, tmp_path)
    choix = depo._choix(base, depo.P1, depot_id)
    assert [x["nom"] for x in choix["salons"]] == ["general", "sans-mention"]
    assert [x["nom"] for x in choix["roles"]] == ["Alpha", "Escadrille test"]      # les seuls `mentionable`
    assert set(choix) == {"salons", "roles", "salon", "role"}
    for salon, role, detail in ((depo.C_PRIVE, None, "Salon non disponible"),
                                (depo.C_PUBLIC, depo.R_FERME, "Rôle non disponible")):
        with pytest.raises(HTTPException) as e:
            depo._prevenir(base, depo.P1, depot_id, salon, role)
        assert (e.value.status_code, e.value.detail) == (422, detail)
    assert faux.messages == []
    assert depo._prevenir(base, depo.P1, depot_id, depo.C_PUBLIC, depo.R_A)["message_id"]
    # Aucun appel de plus à Discord : le membre se lit une fois par requête, comme avant.
    membre = f"/guilds/{settings.DISCORD_GUILD_ID}/members/{depo.P1['id']}"
    assert faux.lectures(membre) == 4
    # Exclu temporairement, il ne peut rien écrire sur Discord : ni salon ni rôle, rien ne part.
    faux.membres[depo.P1["id"]]["communication_disabled_until"] = "2099-01-01T00:00:00.000000+00:00"
    depots._prevenus.clear()
    muet = depo._choix(base, depo.P1, depot_id)
    assert muet["salons"] == [] and muet["roles"] == []
    with pytest.raises(HTTPException) as e:
        depo._prevenir(base, depo.P1, depot_id, depo.C_PUBLIC)
    assert e.value.detail == "Salon non disponible" and len(faux.messages) == 1
    faux.membres[depo.P1["id"]]["communication_disabled_until"] = "2020-01-01T00:00:00+00:00"
    assert [x["nom"] for x in depo._choix(base, depo.P1, depot_id)["salons"]] == ["general", "sans-mention"]


@pytest.mark.parametrize("ouvert, roles", [(True, (ROLE_PILOTE,)), (False, ())])
def test_poster_avec_un_role_ou_l_option_eteinte_ne_change_pas(monkeypatch, tmp_path, ouvert, roles):
    base, faux, depot_id = _poster(monkeypatch, tmp_path, ouvert=ouvert, roles=roles)
    moi = {**depo.P1, "roles": list(roles)}                   # la porte se lit sur la session
    choix = depo._choix(base, moi, depot_id)
    assert [x["nom"] for x in choix["salons"]] == ["general", "prive", "sans-mention"]
    assert [x["nom"] for x in choix["roles"]] == ["Alpha", "Escadrille test", "Officiers"]
    assert depo._prevenir(base, moi, depot_id, depo.C_PRIVE, depo.R_FERME)["message_id"] and len(faux.messages) == 1


def test_poster_sans_role_qui_peut_mentionner_lui_meme(monkeypatch, tmp_path):
    base, faux, depot_id = _poster(monkeypatch, tmp_path, roles=(R_ANNONCE,))
    faux.serveur["roles"].append(droits_discord.role(R_ANNONCE, "Annonceurs", discord_droits.MENTION_EVERYONE))
    faux.salons[0]["permission_overwrites"] = [
        droits_discord.overwrite(depo.P1["id"], type_=1, deny=discord_droits.MENTION_EVERYONE)]
    assert "Officiers" in [x["nom"] for x in depo._choix(base, depo.P1, depot_id)["roles"]]   # au serveur, pour la liste
    with pytest.raises(HTTPException) as e:                                                   # dans le salon, à l'envoi
        depo._prevenir(base, depo.P1, depot_id, depo.C_PUBLIC, depo.R_FERME)
    assert e.value.detail == "Rôle non disponible" and faux.messages == []
    faux.salons[0]["permission_overwrites"] = []
    discord_droits.vider_cache()
    assert depo._prevenir(base, depo.P1, depot_id, depo.C_PUBLIC, depo.R_FERME)["message_id"]


@pytest.mark.parametrize("restreint", [True, False])
def test_poster_un_briefing_demande_de_joindre(monkeypatch, restreint):
    perso = droits_discord.BOT_ID, droits_discord.MEMBRE_ID
    serveur = droits_discord.serveur(
        [droits_discord.role(droits_discord.R_BOT, "Bot", discord_droits.ATTACH_FILES, managed=True)])
    droits_discord.monde_discord(monkeypatch, serveur, [droits_discord.salon(droits_discord.C_PUBLIC, "general")],
                                 {perso[0]: droits_discord.membre(perso[0], [droits_discord.R_BOT]),
                                  perso[1]: droits_discord.membre(perso[1])})
    choix = asyncio.run(discord_droits.choix_pour(int(perso[1]), joindre=True, restreint=restreint))
    assert [x["nom"] for x in choix["salons"]] == ([] if restreint else ["general"])


# --- La route, les comptes de l'écran Droits, le diagnostic ------------------------------------------------------------


def test_route_administrateur_et_booleen_strict(monkeypatch):
    _option(monkeypatch, False)
    for valeur in ("true", 1, "1", None):
        with pytest.raises(ValidationError):
            command_api.ServerAccessPayload(actif=valeur)
    base = _Lignes()
    with pytest.raises(HTTPException) as e:
        asyncio.run(command_api.put_server_access(command_api.ServerAccessPayload(actif=True), SEUL, base))
    assert e.value.status_code == 403 and not base.ecrits


def test_route_ecrit_journalise_vide_le_cache_et_demande_l_appel(monkeypatch):
    _option(monkeypatch, False)
    appels = []
    monkeypatch.setattr(command_api.appel, "demander_appel", appels.append)

    async def entres(db):
        return 4

    monkeypatch.setattr(command_api, "_entres_sans_role", entres)

    def put(actif, base):
        return asyncio.run(command_api.put_server_access(
            command_api.ServerAccessPayload(actif=actif), {"id": ADM, "roles": []}, base))["server_access"]

    base = _Lignes()
    assert put(False, base) == {"actif": False, "entres": 0}      # la même valeur : rien
    assert not (base.ecrits or base.ajouts or base.commits or appels)
    assert put(True, base) == {"actif": True, "entres": 4}
    assert base.ecrits == ["reglage"] and base.commits == 1 and appels == ["droits"]
    assert [(j.action, j.lignes) for j in base.ajouts] == [
        ("rights.server_access", [{"champ": "actif", "avant": False, "apres": True}])]
    assert auth._acces_serveur_cache is None                       # vidé après le commit


def test_comptes_et_impact_de_l_ecran_droits(monkeypatch):
    non_archives = {1: [], 2: [ROLE_PILOTE], 3: [], 4: [ROLE_AMI], 5: []}

    class _Droits(_Base):
        async def execute(self, stmt):
            noms = [d["name"] for d in stmt.column_descriptions]
            if stmt.column_descriptions[0]["entity"] is Profile and noms == ["id", "roles_snapshot"]:
                return _Resultat([*non_archives.items(), (6, [ROLE_PILOTE])])   # 6 est aux Archives
            if stmt.column_descriptions[0]["entity"] is Profile and noms == ["id"]:
                return _Resultat(non_archives)
            if noms == ["id", "roles_snapshot", "escadrille_amie_id"]:
                return _Resultat([(n, r, 9 if n == 5 else None) for n, r in non_archives.items()])
            if stmt.column_descriptions[0]["entity"] is SquadronMembership and noms == ["profile_id"]:
                return _Resultat([3])
            return await super().execute(stmt)

    admin = {"id": ADM, "roles": []}
    for ouvert, impact, entres in ((True, 1, 1), (False, 2, 0)):
        _option(monkeypatch, ouvert)
        droits = asyncio.run(command_api.get_rights(admin, _Droits(capacites=_capacites_amis())))
        assert droits["app_access"]["impact"] == {ROLE_PILOTE: impact}
        assert droits["server_access"] == {"actif": ouvert, "entres": entres}


def test_diagnostic_dit_l_ouverture_quand_rien_d_autre_n_ouvre(monkeypatch):
    etat = {"admins": {ADM}, "app_roles": {ROLE_PILOTE}, "roles_par_droit": {}, "comptes_par_droit": {},
            "adjoint_de": None, "serveur": True, "amis": {ROLE_AMI}, "amies": {R_AMIE}, "escadrilles": {R_ESC}}

    def ouverts(roles, archive=False, **plus):
        return {d["cle"] for d in acces.diagnostic(int(SANS), roles, archive, {**etat, **plus})
                if d["source"] == {"type": "serveur"}}

    assert ouverts([]) == {"app.access", "debrief.access", "event.create"}
    assert ouverts([ROLE_PILOTE]) == {"debrief.access", "event.create"}
    assert ouverts([ROLE_AMI]) == ouverts([R_AMIE]) == {"app.access", "debrief.access"}
    assert ouverts([R_AMIE, R_ESC]) == {"app.access", "debrief.access", "event.create"}
    assert ouverts([], archive=True) == ouverts([], serveur=False) == set()
    assert "event.create" not in ouverts([], comptes_par_droit={"event.create": {int(SANS)}})


def test_diagnostic_free_agent_garde_par_l_ouverture(monkeypatch):
    garde = lambda roles, ouvert: acces.gardes(int(SANS), roles, {ADM}, {ROLE_PILOTE}, {ROLE_AMI}, set(), ouvert)
    assert garde([], True) == [{"type": "serveur"}] and garde([], False) == []
    assert garde([ROLE_AMI], True) == [{"type": "ami", "role_id": ROLE_AMI}]


# --- Au navigateur ---------------------------------------------------------------------------------------------------

STATIQUE = Path(__file__).resolve().parent.parent / "app" / "static"
ORIGINE = "http://rr.test"
navigateur = centre.navigateur   # la même fixture de navigateur


@pytest.fixture
def ecran(navigateur):
    """`ecran(adresse, largeur, repondre_api)` : l'App aux fichiers du dépôt, l'API par `repondre_api(methode, chemin,
    corps) -> (statut, corps)` ; un chemin qu'elle ne sait pas répond 404. `None` retient la requête, dans
    `ecran.retenues`."""
    contextes, erreurs = [], []

    def ouvrir(adresse, largeur, repondre_api):
        def repondre(route):
            chemin = urlsplit(route.request.url).path
            if chemin == "/":
                return route.fulfill(status=200, content_type="text/html; charset=utf-8", body=_INDEX_HTML)
            if chemin.startswith("/static/"):
                fichier = STATIQUE / unquote(chemin[len("/static/"):])
                if not fichier.is_file():
                    return route.fulfill(status=404, body="")
                genre = "text/javascript" if fichier.suffix in (".js", ".mjs") else mimetypes.guess_type(fichier.name)[0]
                return route.fulfill(status=200, body=fichier.read_bytes(),
                                     content_type=genre or "application/octet-stream")
            rendu = repondre_api(route.request.method, chemin, route.request.post_data)
            if rendu is None:
                return ouvrir.retenues.append(route)
            statut, corps = rendu
            return route.fulfill(status=statut, content_type="application/json", body=json.dumps(corps))

        contexte = navigateur.new_context(viewport={"width": largeur, "height": 900}, locale="fr-FR",
                                          timezone_id="Europe/Paris")
        contextes.append(contexte)
        contexte.add_init_script("window.EventSource = class { close(){} };")
        contexte.route("**/*", repondre)
        page = contexte.new_page()
        page.set_default_timeout(8000)
        page.on("pageerror", lambda e: erreurs.append(str(e)))
        page.goto(f"{ORIGINE}/{adresse}")
        page.evaluate("document.fonts.ready")
        return page

    ouvrir.retenues = []
    yield ouvrir
    for contexte in contextes:
        contexte.close()
    assert erreurs == []


def _moi(**plus):
    return {"id": ADM, "name": "Kestrel", "avatar_hash": None, "lang": "fr", "squadron": None,
            "capabilities": ["command.access", "event.create"], "is_admin": True, "name_prefixes": [],
            "command_rank": None, "invite": None, "fuseau": "Europe/Paris", "tuiles_partagees": "",
            "escadrilles_amies": [{"id": 9, "designation": "AMIE-1"}], "evenement_prive": True,
            "wing": {"designation": "Ready Room", "full_name": None, "period": None, "sigle": None,
                     "tag": "Ready Room", "emblem_sha": None}, **plus}


@pytest.mark.parametrize("largeur", [1280, 390])
def test_ecran_droits_allumer_annuler_fermer_erreur_et_focus(ecran, largeur):
    etat = {"actif": False, "refus": True}
    ecrits = []

    def repondre(methode, chemin, corps):
        if chemin == "/api/me":
            return 200, _moi()
        if chemin == "/api/command/rights":
            return 200, {"you": {"is_admin": True, "leads_squadron_ids": [], "deputy_squadron_id": None},
                         "chef_role_id": None, "squadrons": [], "role_reference": [],
                         "event_editors": {"role_ids": [], "profile_ids": []},
                         "app_access": {"role_ids": ["1", "2"], "impact": {}},
                         "content_rights": {c: {"role_ids": []} for c in
                                            ("session_edit", "event_edit_any", "campaign_manage", "campaign_delete")},
                         "server_access": {"actif": etat["actif"], "entres": 9 if etat["actif"] else 0}}
        if chemin == "/api/command/rights/server-access":
            ecrits.append(json.loads(corps))
            if etat.pop("refus", False):
                return 500, {"detail": "Refus d'essai."}
            etat["actif"] = ecrits[-1]["actif"]
            return 200, {"server_access": {"actif": etat["actif"], "entres": 0}}
        if chemin == "/api/version":
            return 200, {"version": "essai"}
        return 404, {"detail": "Introuvable."}

    page = ecran("#centre/droits", largeur, repondre)
    page.click('button[data-fold="blk-conn"]')
    case, note, pastille = page.locator("#conn-srv-case"), page.locator("#conn-srv-note"), page.locator("#conn-srv-pill")
    actif = "() => document.activeElement.id || document.activeElement.className"
    assert not case.is_checked() and not pastille.is_visible()
    assert page.locator("label.cc-srv-case").bounding_box()["height"] >= 44 and case.bounding_box()["width"] == 20
    # Cocher n'écrit rien : la note s'ouvre et prend le focus, la case garde l'état enregistré.
    case.click()
    assert "Ouvrir à tout le serveur Discord ?" in note.inner_text() and not case.is_checked() and ecrits == []
    assert "rr-confirm" in page.evaluate(actif)
    note.locator('[data-act="srv-cancel"]').click()
    assert note.inner_text() == "" and page.evaluate(actif) == "conn-srv-case"
    # Une seule note armée dans la boîte.
    case.click()
    page.locator('#row-conn [data-act="rm-conn"]').first.click()
    assert note.inner_text() == "" and page.locator("#conn-notes .rr-confirm").count() == 1
    case.click()
    assert page.locator("#conn-notes .rr-confirm").count() == 0
    # Le refus du serveur se lit dans la note ; puis l'ouverture.
    note.locator('[data-act="srv-confirm"]').click()
    note.get_by_role("alert").get_by_text("Refus d'essai.").wait_for()
    assert not case.is_checked()
    note.locator('[data-act="srv-confirm"]').click()
    page.wait_for_function("() => document.activeElement.id === 'conn-srv-case'")
    assert case.is_checked() and pastille.is_visible()
    assert ecrits == [{"actif": True}, {"actif": True}]
    assert "9 personnes sans rôle à l'effectif." in page.locator("#blk-conn").inner_text()
    assert page.locator("#conn-hint").inner_text().startswith("Tout le serveur Discord entre en ce moment.")
    assert page.evaluate("() => document.documentElement.scrollWidth - innerWidth") <= 0
    page.click('button[data-fold="blk-conn"]')     # repliée, la boîte le dit dans son résumé
    assert "Ouvert à tous" in page.locator("#blk-conn").inner_text()
    page.click('button[data-fold="blk-conn"]')
    # Décocher : la note de fermeture compte et finit par l'effet immédiat.
    case.click()
    note.get_by_text("Fermer à ceux qui n'ont pas de rôle ?").wait_for()
    texte = note.inner_text()
    assert "9 personnes sans rôle ne pourraient plus entrer" in texte and "L'effet est immédiat." in texte
    assert case.is_checked()
    note.locator('[data-act="srv-confirm"]').click()
    page.wait_for_function("() => !document.querySelector('#conn-srv-case').checked && document.activeElement.id === 'conn-srv-case'")
    assert ecrits[-1] == {"actif": False} and not pastille.is_visible()


def _droits(actif, entres, admin=True):
    return {"you": {"is_admin": admin, "leads_squadron_ids": [], "deputy_squadron_id": None},
            "chef_role_id": None, "squadrons": [], "role_reference": [],
            "event_editors": {"role_ids": [], "profile_ids": []},
            "app_access": {"role_ids": ["1", "2"], "impact": {}},
            "content_rights": {c: {"role_ids": []} for c in
                               ("session_edit", "event_edit_any", "campaign_manage", "campaign_delete")},
            "server_access": {"actif": actif, "entres": entres}}


def test_la_note_de_fermeture_relit_le_compte(ecran):
    lecture = {"suite": (200, _droits(True, 2))}

    def repondre(methode, chemin, corps):
        if chemin == "/api/me":
            return 200, _moi()
        if chemin == "/api/command/rights":
            return lecture["suite"]
        if chemin == "/api/version":
            return 200, {"version": "essai"}
        return 404, {"detail": "Introuvable."}

    page = ecran("#centre/droits", 1280, repondre)
    page.click('button[data-fold="blk-conn"]')
    case, note = page.locator("#conn-srv-case"), page.locator("#conn-srv-note")
    titre = note.get_by_text("Fermer à ceux qui n'ont pas de rôle ?")
    # La lecture retenue : rien encore, et un second clic ne fait rien.
    lecture["suite"] = None
    with page.expect_request("**/api/command/rights"):
        case.click()
    case.click()
    page.wait_for_timeout(200)
    assert note.inner_text() == "" and case.is_checked() and len(ecran.retenues) == 1
    ecran.retenues.pop().fulfill(status=200, content_type="application/json", body=json.dumps(_droits(True, 12)))
    titre.wait_for()
    assert "12 personnes sans rôle ne pourraient plus entrer" in note.inner_text()
    note.locator('[data-act="srv-cancel"]').click()
    # La lecture qui échoue : la note sans compte, avec l'erreur.
    lecture["suite"] = (500, {"detail": "Lecture d'essai."})
    case.click()
    titre.wait_for()
    assert note.get_by_role("alert").inner_text().strip().endswith("Lecture d'essai.")
    assert "ne pourraient plus entrer" not in note.inner_text() and case.is_checked()
    note.locator('[data-act="srv-cancel"]').click()
    # Fermée ailleurs entre-temps : rien à confirmer.
    lecture["suite"] = (200, _droits(False, 0))
    case.click()
    page.wait_for_function("() => !document.querySelector('#conn-srv-case').checked")
    assert note.inner_text() == ""


@pytest.mark.parametrize("admin", [True, False])
@pytest.mark.parametrize("actif", [True, False])
def test_les_textes_voisins_suivent_l_option(ecran, actif, admin):
    def repondre(methode, chemin, corps):
        if chemin == "/api/me":
            return 200, _moi(is_admin=admin)
        if chemin == "/api/command/rights":
            return 200, _droits(actif, 0, admin)
        if chemin == "/api/version":
            return 200, {"version": "essai"}
        return 404, {"detail": "Introuvable."}

    page = ecran("#centre/droits", 1280, repondre)
    page.wait_for_function("() => !document.querySelector('#cc-droits-content').classList.contains('hidden')")

    def dit(ident):
        return page.locator(ident).text_content()

    assert ("Tout le serveur entre en ce moment" in dit("#ref-hint")) is actif     # le chef la lit aussi
    if admin:
        assert ("Retirer un rôle ne ferme pas la porte en ce moment" in dit("#conn-effect")) is actif
        assert ("leurs porteurs entrent au portail comme tout le serveur" in dit("#amis-hint")) is actif
        assert ("donnent en plus les évènements privés" in dit("#conn-hint")) is actif


@pytest.mark.parametrize("portee", ["series", "occurrence"])
def test_editeur_en_modification_sans_evenement_prive(ecran, portee):
    ident, jour = "6f1c2a10-0000-4000-8000-000000000001", "2027-01-08"
    commun = {"id": ident, "type": "jeulibre", "game_label": None, "map_name": None, "title": "Vol du soir",
              "description": "", "duration_min": 90, "prive": False, "created_by": ADM, "created_by_nom": "Kestrel"}
    occurrence = {**commun, "event_id": ident, "occ_date": jour, "start_at_utc": "2027-01-08T19:00:00+00:00",
                  "recurring": portee == "occurrence", "event_updated_at": "2026-12-20T10:00:00+00:00",
                  "roster": {"present": [], "maybe": [], "absent": []}}
    serie = {**commun, "start_at": "2027-01-08T19:00:00+00:00", "recurrence": None, "amies": [],
             "updated_at": "2026-12-20T10:00:00+00:00"}
    envoyes = []

    def repondre(methode, chemin, corps):
        if chemin == "/api/me":
            return 200, _moi(evenement_prive=False, is_admin=False)
        if chemin == f"/api/events/{ident}" and methode == "PATCH":
            envoyes.append(json.loads(corps))
            return 200, serie
        if chemin == f"/api/events/{ident}":
            return 200, serie
        if chemin == f"/api/events/{ident}/occurrences/{jour}":
            return 200, occurrence
        if chemin == "/api/events":
            return 200, []
        if chemin == "/api/version":
            return 200, {"version": "essai"}
        return 404, {"detail": "Introuvable."}

    page = ecran(f"#planif/evenement/{ident}/{jour}", 1280, repondre)
    page.wait_for_selector("#modal-edit-btn:not(.hidden)")
    if portee == "occurrence":
        page.select_option("#scope-select", "occurrence")
    page.click("#modal-edit-btn")
    page.fill("#f-title", "Vol renommé")
    assert page.locator("#f-prive").count() == 0 and page.locator("#f-amies").count() == 0
    with page.expect_request(lambda r: r.method == "PATCH"):
        page.click("#modal-save-btn")
    assert envoyes[0]["title"] == "Vol renommé" and not {"prive", "amies"} & set(envoyes[0])


def test_editeur_sans_evenement_prive(ecran):
    for permis in (False, True):
        envoyes = []

        def repondre(methode, chemin, corps):
            if chemin == "/api/me":
                return 200, _moi(evenement_prive=permis, is_admin=False)
            if chemin == "/api/events" and methode == "POST":
                envoyes.append(json.loads(corps))
                return 201, {"id": "E1"}
            if chemin == "/api/events":
                return 200, []
            if chemin == "/api/version":
                return 200, {"version": "essai"}
            return 404, {"detail": "Introuvable."}

        page = ecran("#planif", 1280, repondre)
        page.click("#add-event-btn")
        page.fill("#f-title", "Vol du soir")
        assert page.locator("#f-prive").count() == (1 if permis else 0)
        assert page.locator("#f-amies").count() == (1 if permis else 0)
        with page.expect_request(lambda r: r.method == "POST" and r.url.endswith("/api/events")):
            page.click("#modal-save-btn")
        assert envoyes[0]["prive"] is False and envoyes[0]["amies"] == []
