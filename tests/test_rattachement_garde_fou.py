"""Lot « Le garde-fou du rattachement » (`rr-v1.3.0+22`) -- les douze preuves du cadrage.

« Rattacher » un vol à un membre retient son nom, lie son compte DCS (même à un autre membre) et remet
les autres missions du compte en calcul ; « Détacher » ne défaisait que le vol. Le rattachement note
désormais ce qu'il pose (`pose_par_rattachement`, et le profil et l'origine d'avant sur le compte) ;
« Détacher » un vol rattaché à la main le défait, si le lien n'a pas changé depuis ; deux aperçus en
lecture seule disent, avant le geste, ce qu'il entraîne.

Hors ligne : le banc de `tests/test_rrlog_ucid.py` (sa fausse base, son client d'administrateur, le
recalcul de fond noté et non lancé) et le `LIKE` de `tests/test_premiere_identification.py` ; la fausse
base apprend ici l'`INSERT … ON CONFLICT DO UPDATE` du compte avec sa trace. Le recalcul d'une session
est doublé (il est l'affaire du moteur) : ces preuves portent sur les liens, l'aperçu et le détachement.
Deux profils A et B ; la session S a le vol F (indicatif `[4th] | Alpha`, `ucid` `u1`) ; la session S2
a un vol du même `ucid`, sous un autre indicatif.

 1. `test_apercu_rattacher_nom_et_compte_neufs`
 2. `test_apercu_rattacher_compte_retire_a_un_autre`
 3. `test_apercu_rattacher_nom_pris`
 4. `test_apercu_rattacher_deja`
 5. `test_rattacher_note_ce_qu_il_pose`
 6. `test_detacher_defait_nom_et_compte_poses`
 7. `test_detacher_rend_le_compte_a_son_ancien_membre`
 8. `test_detacher_ne_touche_pas_un_lien_change_depuis`
 9. `test_detacher_ne_touche_pas_un_nom_d_avant`
10. `test_detacher_vol_non_manuel_inchange`
11. `test_apercu_detacher_annonce_ce_qui_sera_defait`
12. `test_apercu_detacher_reste`

Après la relecture (addendum 1) :
13. `test_nom_reaffirme_par_l_escadre_reste` -- l'Escadre réaffirme le nom : le détachement ne le retire plus ;
14. `test_contradiction_lier_sans_trace` -- « Lier » de la contradiction ne laisse aucune trace ;
15. `test_cycle_sur_postgresql` -- le cycle sur une vraie base (`RR_TEST_PG_URL`, sauté sans elle) ;
16. `test_nom_pris_avec_compte_sur_postgresql` -- le 409 du nom pris, sur une vraie base, sans rien écrire.
"""
from __future__ import annotations

import asyncio
import gzip
import hashlib
import os
import subprocess
import sys
import uuid
from pathlib import Path

import pytest
from sqlalchemy.dialects import postgresql
from sqlalchemy.dialects.postgresql.dml import OnConflictDoUpdate
from sqlalchemy.sql.dml import Insert

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from app import agent
from app.auth import get_current_user
from app.capabilities import require_debrief_access
from app.config import settings
from app.debrief import api as dapi
from app.debrief import engine
from app.debrief_models import (
    DebriefFlight,
    DebriefSession,
    ProfileDcsAlias,
    ProfileDcsUcid,
)
from app.main import app
from app.models import AgentJeton, AgentRrlog, Profile
from test_premiere_identification import _BaseLot
from test_rrlog_ucid import (  # noqa: F401 -- `banc` et `client` sont des fixtures
    ADMIN, A, B, _Resultat, _cookie, _ucid, _v4, banc, client,
)

RACINE = Path(__file__).resolve().parent.parent

INDICATIF = "[4th] | Alpha"
SEGMENT, NOM = "alpha", "Alpha"
U1 = "u1"
REV = "rev-essai"
NOM_A, NOM_B = "Pilote A", "Pilote B"


# --- La fausse base : l'`INSERT … ON CONFLICT DO UPDATE` du compte, avec sa trace -------------------


class _BaseGF(_BaseLot):
    """La fausse base du banc et de `test_premiere_identification`, plus le compte posé avec sa
    trace (`pose_par_rattachement`, `profile_id_avant`, `origine_avant`) : `DO UPDATE` remplace les
    cinq champs de la ligne proposée (`excluded`). Une colonne booléenne à `server_default` `false`
    que personne ne pose vaut `False`, comme en base."""

    _CHAMPS = ("profile_id", "origine", "pose_par_rattachement", "profile_id_avant", "origine_avant")

    def add(self, objet):
        super().add(objet)
        if isinstance(objet, (ProfileDcsAlias, ProfileDcsUcid)) and objet.pose_par_rattachement is None:
            objet.pose_par_rattachement = False

    async def execute(self, stmt, *args):
        if isinstance(stmt, Insert) and stmt.table.name == ProfileDcsUcid.__tablename__:
            v = stmt.compile(dialect=postgresql.dialect()).params
            deja = next((o for o in self.lignes[ProfileDcsUcid] if o.ucid == v["ucid"]), None)
            if deja is None:
                self.add(ProfileDcsUcid(ucid=v["ucid"], **{k: v.get(k) for k in self._CHAMPS}))
            elif isinstance(stmt._post_values_clause, OnConflictDoUpdate):
                for k in self._CHAMPS:
                    setattr(deja, k, v.get(k))
            return _Resultat([])
        return await super().execute(stmt, *args)


class _Banc:
    """Le décor d'une preuve : la base, les deux profils, S et son vol F, S2 et son vol G."""

    def __init__(self, client):
        self.client = client
        self.db = client.db = _BaseGF()
        self.db.add(Profile(id=A, username="pilote-a", global_name=NOM_A))
        self.db.add(Profile(id=B, username="pilote-b", global_name=NOM_B))
        self.s = self._session()
        self.s2 = self._session()
        self.f = self._vol(self.s, INDICATIF, U1)
        self.g = self._vol(self.s2, "Autre Indicatif", U1)

    def _session(self) -> uuid.UUID:
        session = DebriefSession(id=uuid.uuid4(), title="Essai", stats_engine_rev=REV)
        self.db.add(session)
        return session.id

    def _vol(self, session_id, indicatif, ucid) -> DebriefFlight:
        vol = DebriefFlight(
            id=uuid.uuid4(), session_id=session_id, aircraft_type="Mi-24P", pilot_callsign=indicatif,
            ucid=ucid, identity_state="rattachable", identity_source=None, pilote_profile_id=None, stats={},
        )
        self.db.add(vol)
        return vol

    # -- les lectures --
    def rev(self, session_id):
        return next(s for s in self.db.lignes[DebriefSession] if s.id == session_id).stats_engine_rev

    def alias(self) -> list[tuple]:
        return sorted(
            (o.alias_segment, o.profile_id, o.libelle, o.pose_par_rattachement)
            for o in self.db.lignes[ProfileDcsAlias]
        )

    def comptes(self) -> list[tuple]:
        return sorted(
            (o.ucid, o.profile_id, o.origine, o.pose_par_rattachement, o.profile_id_avant, o.origine_avant)
            for o in self.db.lignes[ProfileDcsUcid]
        )

    def photo(self) -> tuple:
        """Tout ce qu'un aperçu ne doit pas toucher : les liens, le vol, les sessions."""
        return (
            self.alias(), self.comptes(),
            (self.f.pilote_profile_id, self.f.identity_state, self.f.identity_source),
            self.rev(self.s), self.rev(self.s2),
        )

    # -- les requêtes --
    def chemin(self, suite: str = "identify", vol=None) -> str:
        return f"/api/debrief/sessions/{self.s}/flights/{(vol or self.f).id}/{suite}"

    def apercu(self, membre: int) -> dict:
        r = self.client.requete("GET", self.chemin("identify/apercu") + f"?pilote_profile_id={membre}")
        assert r.status_code == 200, r.text
        return r.json()

    def apercu_detacher(self) -> dict:
        r = self.client.requete("GET", self.chemin("identify/apercu-detacher"))
        assert r.status_code == 200, r.text
        return r.json()

    def rattacher(self, membre: int) -> None:
        r = self.client.requete("POST", self.chemin(), json={"pilote_profile_id": membre})
        assert r.status_code == 200, r.text

    def detacher(self) -> None:
        r = self.client.requete("DELETE", self.chemin())
        assert r.status_code == 200, r.text


@pytest.fixture
def banc_gf(client, banc, monkeypatch):
    """Le décor, et le recalcul d'une session doublé : il note la session et ne touche à rien."""
    calcules = []

    async def _recalcul(db, session_id):
        calcules.append(session_id)
        return {"ok": True}

    monkeypatch.setattr(engine, "recompute_session", _recalcul)
    decor = _Banc(client)
    decor.calcules = calcules
    return decor


# --- Les preuves ---------------------------------------------------------------------------------


def test_apercu_rattacher_nom_et_compte_neufs(banc_gf) -> None:
    avant = banc_gf.photo()
    assert banc_gf.apercu(A) == {
        "membre": NOM_A, "nom": NOM, "nom_statut": "neuf", "nom_pris_par": None,
        "compte": "neuf", "compte_retire_a": None, "autres_missions": 1,
    }
    # Un aperçu n'écrit rien : aucune ligne, le vol et les sessions inchangés.
    assert banc_gf.photo() == avant
    assert banc_gf.alias() == [] and banc_gf.comptes() == []
    assert banc_gf.client.recalculs == 0


def test_apercu_rattacher_compte_retire_a_un_autre(banc_gf) -> None:
    banc_gf.db.add(ProfileDcsUcid(ucid=U1, profile_id=B, origine="debrief"))
    r = banc_gf.apercu(A)
    assert r["compte"] == "retire" and r["compte_retire_a"] == NOM_B
    assert r["nom_statut"] == "neuf" and r["autres_missions"] == 1
    # Une ligne oubliée n'est retirée à personne : le compte est neuf.
    banc_gf.db.lignes[ProfileDcsUcid][0].origine = "oublie"
    r = banc_gf.apercu(A)
    assert r["compte"] == "neuf" and r["compte_retire_a"] is None
    assert banc_gf.comptes() == [(U1, B, "oublie", False, None, None)]


def test_apercu_rattacher_nom_pris(banc_gf) -> None:
    banc_gf.db.add(ProfileDcsAlias(profile_id=B, alias_segment=SEGMENT, libelle=NOM))
    r = banc_gf.apercu(A)
    assert r["nom_statut"] == "pris" and r["nom_pris_par"] == NOM_B
    assert r["compte"] == "neuf" and r["compte_retire_a"] is None
    assert banc_gf.alias() == [(SEGMENT, B, NOM, False)]        # l'aperçu n'y touche pas


def test_apercu_rattacher_deja(banc_gf) -> None:
    banc_gf.db.add(ProfileDcsAlias(profile_id=A, alias_segment=SEGMENT, libelle=NOM))
    banc_gf.db.add(ProfileDcsUcid(ucid=U1, profile_id=A, origine="identifier"))
    r = banc_gf.apercu(A)
    assert r["nom_statut"] == "deja" and r["nom_pris_par"] is None
    assert r["compte"] == "deja" and r["compte_retire_a"] is None
    # Sans segment ni `ucid` : rien à dire sur le nom ni sur le compte.
    nu = banc_gf._vol(banc_gf.s, None, None)
    r = banc_gf.client.requete("GET", banc_gf.chemin("identify/apercu", nu) + f"?pilote_profile_id={A}").json()
    assert r["nom"] is None and r["nom_statut"] is None
    assert r["compte"] == "aucun" and r["autres_missions"] == 0


def test_rattacher_note_ce_qu_il_pose(banc_gf) -> None:
    banc_gf.db.add(ProfileDcsUcid(ucid=U1, profile_id=B, origine="debrief"))
    banc_gf.rattacher(A)
    assert banc_gf.alias() == [(SEGMENT, A, NOM, True)]
    assert banc_gf.comptes() == [(U1, A, "identifier", True, B, "debrief")]
    assert (banc_gf.f.pilote_profile_id, banc_gf.f.identity_source) == (A, "manuel")
    # Un second rattachement au même membre n'y change rien : la ligne garde sa trace.
    banc_gf.rattacher(A)
    assert banc_gf.alias() == [(SEGMENT, A, NOM, True)]
    assert banc_gf.comptes() == [(U1, A, "identifier", True, B, "debrief")]


def test_detacher_defait_nom_et_compte_poses(banc_gf) -> None:
    banc_gf.rattacher(A)
    assert banc_gf.alias() and banc_gf.comptes()
    # La session de l'autre vol, réglée depuis le rattachement, passe périmée au détachement.
    banc_gf.db.lignes[DebriefSession][1].stats_engine_rev = REV
    banc_gf.client.recalculs = 0
    banc_gf.detacher()
    assert banc_gf.alias() == [] and banc_gf.comptes() == []
    assert banc_gf.rev(banc_gf.s2) is None
    assert banc_gf.rev(banc_gf.s) == REV            # la session du vol se règle dans la requête
    assert banc_gf.calcules == [banc_gf.s]
    assert banc_gf.client.recalculs == 1            # le recalcul de fond est lancé
    assert (banc_gf.f.pilote_profile_id, banc_gf.f.identity_state, banc_gf.f.identity_source) == (
        None, "anonyme", "detache")


def test_detacher_rend_le_compte_a_son_ancien_membre(banc_gf) -> None:
    banc_gf.db.add(ProfileDcsUcid(ucid=U1, profile_id=B, origine="debrief"))
    banc_gf.rattacher(A)
    banc_gf.detacher()
    assert banc_gf.comptes() == [(U1, B, "debrief", False, None, None)]
    assert banc_gf.alias() == []
    assert banc_gf.f.identity_source == "detache"


def test_detacher_ne_touche_pas_un_lien_change_depuis(banc_gf) -> None:
    banc_gf.rattacher(A)
    lien = banc_gf.db.lignes[ProfileDcsUcid][0].id
    r = banc_gf.client.requete("DELETE", f"/api/debrief/membres/{A}/comptes-dcs/{lien}")
    assert r.status_code == 200
    assert banc_gf.comptes()[0][:3] == (U1, A, "oublie")
    # Le compte a changé depuis : rien ne se défait de lui ; le nom que le rattachement a posé, si.
    ap = banc_gf.apercu_detacher()
    assert ap["compte"] == "aucun" and ap["nom_defait"] == NOM
    assert ap["nom_reste"] is None
    assert ap["compte_reste"] is False              # un compte oublié ne « reste » lié à personne
    # Un compte qui a changé depuis sans être oublié (ici, repris par le moteur) reste lié, et le dit.
    banc_gf.db.lignes[ProfileDcsUcid][0].origine = "alias"
    ap = banc_gf.apercu_detacher()
    assert ap["compte"] == "aucun" and ap["compte_reste"] is True
    banc_gf.detacher()
    assert banc_gf.comptes()[0][:3] == (U1, A, "alias")
    assert banc_gf.alias() == []


def test_detacher_ne_touche_pas_un_nom_d_avant(banc_gf) -> None:
    r = banc_gf.client.requete("POST", f"/api/debrief/membres/{A}/noms-dcs", json={"nom": NOM})
    assert r.status_code == 201
    assert banc_gf.alias() == [(SEGMENT, A, NOM, False)]
    banc_gf.rattacher(A)
    assert banc_gf.alias() == [(SEGMENT, A, NOM, False)]      # le rattachement ne l'a pas posé
    banc_gf.detacher()
    assert banc_gf.alias() == [(SEGMENT, A, NOM, False)]      # le détachement le laisse
    assert banc_gf.comptes() == []                             # le compte qu'il avait posé est défait
    assert banc_gf.f.identity_source == "detache"


def test_detacher_vol_non_manuel_inchange(banc_gf) -> None:
    # F est rattaché par un nom retenu (posé par l'Escadre) et un compte lié par le moteur.
    r = banc_gf.client.requete("POST", f"/api/debrief/membres/{A}/noms-dcs", json={"nom": NOM})
    assert r.status_code == 201
    banc_gf.db.add(ProfileDcsUcid(ucid=U1, profile_id=A, origine="alias"))
    banc_gf.f.pilote_profile_id, banc_gf.f.identity_state, banc_gf.f.identity_source = A, "nomme", "alias"
    avant = (banc_gf.alias(), banc_gf.comptes())
    banc_gf.client.recalculs = 0                                # l'ajout du nom a lancé le sien
    ap = banc_gf.apercu_detacher()
    assert ap == {"membre": NOM_A, "nom_defait": None, "compte": "aucun", "compte_rendu_a": None,
                  "nom_reste": None, "compte_reste": False, "autres_missions": 0}
    banc_gf.detacher()
    assert (banc_gf.alias(), banc_gf.comptes()) == avant        # les deux liens restent
    assert (banc_gf.f.pilote_profile_id, banc_gf.f.identity_state, banc_gf.f.identity_source) == (
        None, "anonyme", "detache")
    assert banc_gf.rev(banc_gf.s2) == REV                       # aucune autre mission remise en calcul
    assert banc_gf.client.recalculs == 0


def test_apercu_detacher_annonce_ce_qui_sera_defait(banc_gf) -> None:
    banc_gf.db.add(ProfileDcsUcid(ucid=U1, profile_id=B, origine="debrief"))
    banc_gf.rattacher(A)
    avant = banc_gf.photo()
    assert banc_gf.apercu_detacher() == {
        "membre": NOM_A, "nom_defait": NOM, "compte": "rendu", "compte_rendu_a": NOM_B,
        "nom_reste": None, "compte_reste": False, "autres_missions": 1,
    }
    assert banc_gf.photo() == avant                             # lecture seule
    assert banc_gf.calcules == []
    # Sans profil d'avant, le compte est « supprimé » (délié).
    banc_gf.db.lignes[ProfileDcsUcid][0].profile_id_avant = None
    banc_gf.db.lignes[ProfileDcsUcid][0].origine_avant = None
    ap = banc_gf.apercu_detacher()
    assert ap["compte"] == "supprime" and ap["compte_rendu_a"] is None


def test_apercu_detacher_reste(banc_gf) -> None:
    banc_gf.db.add(ProfileDcsAlias(profile_id=A, alias_segment=SEGMENT, libelle=NOM, pose_par_rattachement=False))
    banc_gf.db.add(ProfileDcsUcid(ucid=U1, profile_id=A, origine="identifier", pose_par_rattachement=False))
    banc_gf.f.pilote_profile_id, banc_gf.f.identity_state, banc_gf.f.identity_source = A, "nomme", "manuel"
    avant = banc_gf.photo()
    assert banc_gf.apercu_detacher() == {
        "membre": NOM_A, "nom_defait": None, "compte": "aucun", "compte_rendu_a": None,
        "nom_reste": NOM, "compte_reste": True, "autres_missions": 0,
    }
    banc_gf.detacher()
    assert banc_gf.alias() == avant[0] and banc_gf.comptes() == avant[1]   # rien ne se défait
    assert banc_gf.rev(banc_gf.s2) == REV


def test_nom_reaffirme_par_l_escadre_reste(banc_gf) -> None:
    # Le rattachement pose le nom ; l'administrateur le réaffirme par l'Escadre (200, sans nouvelle ligne) :
    # il n'est plus « posé par le rattachement », le détachement le laisse.
    banc_gf.rattacher(A)
    assert banc_gf.alias() == [(SEGMENT, A, NOM, True)]
    r = banc_gf.client.requete("POST", f"/api/debrief/membres/{A}/noms-dcs", json={"nom": NOM})
    assert r.status_code == 200
    assert banc_gf.alias() == [(SEGMENT, A, NOM, False)]
    ap = banc_gf.apercu_detacher()
    assert ap["nom_defait"] is None and ap["nom_reste"] == NOM
    banc_gf.detacher()
    assert banc_gf.alias() == [(SEGMENT, A, NOM, False)]
    assert banc_gf.comptes() == []                     # le compte posé par le rattachement, lui, est défait
    # Un nom que l'Escadre n'avait pas réaffirmé et qu'un autre membre porte : sa réponse ne change pas.
    assert banc_gf.client.requete("POST", f"/api/debrief/membres/{B}/noms-dcs", json={"nom": NOM}).status_code == 409
    assert banc_gf.alias() == [(SEGMENT, A, NOM, False)]


def test_contradiction_lier_sans_trace(banc_gf) -> None:
    # Un vol `under_control` du déposant A dont le compte est lié à B : « Lier » déplace le compte vers A,
    # comme avant le lot -- sans trace (`pose_par_rattachement` faux, aucun profil d'avant).
    banc_gf.f.pilote_profile_id, banc_gf.f.identity_state, banc_gf.f.identity_source = A, "nomme", "under_control"
    banc_gf.db.add(ProfileDcsUcid(ucid=U1, profile_id=B, origine="identifier", pose_par_rattachement=True,
                                  profile_id_avant=A, origine_avant="alias"))
    r = banc_gf.client.requete("POST", banc_gf.chemin("contradiction"), json={"geste": "lier"})
    assert r.status_code == 200, r.text
    assert banc_gf.comptes() == [(U1, A, "identifier", False, None, None)]
    # Un autre vol rattaché à la main à A, de ce compte : son détachement ne défait pas ce geste.
    banc_gf.f.identity_source = "manuel"
    ap = banc_gf.apercu_detacher()
    assert ap["compte"] == "aucun" and ap["compte_reste"] is True


# --- Sur une vraie base PostgreSQL (`RR_TEST_PG_URL`, sautée sans elle) ----------------------------


class _Pg:
    """Une base PostgreSQL réelle, migrée à la tête : `run(fn)` joue `fn(db)` sur une session neuve."""

    def __init__(self, url: str):
        self.url = url

    def run(self, fn):
        from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
        from sqlalchemy.pool import NullPool

        async def _go():
            moteur = create_async_engine(self.url, poolclass=NullPool)
            try:
                async with AsyncSession(moteur, expire_on_commit=False) as db:
                    return await fn(db)
            finally:
                await moteur.dispose()

        return asyncio.run(_go())


def _sql(pg, texte: str, **params):
    from sqlalchemy import text

    async def _fn(db):
        res = await db.execute(text(texte), params)
        lignes = res.all() if res.returns_rows else None
        await db.commit()
        return lignes

    return pg.run(_fn)


@pytest.fixture
def pg(banc, monkeypatch):
    """La base de `RR_TEST_PG_URL`, migrée à la tête (si elle est vide ; sinon elle doit l'être déjà), vidée de
    ses données avant la preuve ; l'application dessus, l'administrateur du banc, le recalcul de fond noté."""
    url = os.environ.get("RR_TEST_PG_URL")
    if not url:
        pytest.skip("RR_TEST_PG_URL absent : le volet PostgreSQL du lot se joue au rapport")
    from sqlalchemy.ext.asyncio import create_async_engine
    from sqlalchemy.pool import NullPool

    import app.db as appdb

    base = _Pg(url)
    deja = _sql(base, "SELECT count(*) FROM pg_tables WHERE schemaname='public'")[0][0]
    if not deja:
        env = {**os.environ, "DATABASE_URL": url, "PYTHONDONTWRITEBYTECODE": "1"}
        mig = subprocess.run([sys.executable, "-B", "-m", "alembic", "upgrade", "head"], cwd=RACINE, env=env,
                             capture_output=True, text=True, timeout=240)
        assert mig.returncode == 0, "alembic upgrade head : " + mig.stderr[-1500:]
    else:
        assert _sql(base, "SELECT version_num FROM alembic_version")[0][0] == "0066", "base non migrée à 0066"
    _sql(base, "TRUNCATE profiles, agent_jeton, agent_rrlog, debrief_session RESTART IDENTITY CASCADE")

    monkeypatch.setattr(settings, "ADMIN_IDS", ADMIN["id"])
    monkeypatch.setattr(engine, "_verrou_depot", asyncio.Lock())
    base.recalculs = 0

    def _note():
        base.recalculs += 1

    monkeypatch.setattr(dapi, "_lancer_le_recalcul", _note)
    moteur = create_async_engine(url, poolclass=NullPool)
    ancien = appdb.AsyncSessionLocal.kw["bind"]
    monkeypatch.setattr(appdb, "engine", moteur)
    appdb.AsyncSessionLocal.configure(bind=moteur)

    async def _lecteur():
        return ADMIN

    app.dependency_overrides[get_current_user] = _lecteur
    app.dependency_overrides[require_debrief_access] = _lecteur
    base.stockage = banc
    try:
        yield base
    finally:
        app.dependency_overrides.clear()
        appdb.AsyncSessionLocal.configure(bind=ancien)
        if not deja:
            _sql(base, "DROP SCHEMA public CASCADE")
            _sql(base, "CREATE SCHEMA public")


def _requete(methode: str, chemin: str, **kw):
    from starlette.testclient import TestClient

    tc = TestClient(app, base_url="https://t", raise_server_exceptions=False, follow_redirects=False,
                    headers={"cookie": _cookie(ADMIN)})
    return tc.request(methode, chemin, **kw)


def _semer_pg(pg) -> tuple:
    """Les profils A et B, une session S (le `.rrlog` v4 : le vol de « Joueur 19 », avec son `ucid`) et une
    session S2 (le même joueur sous un autre indicatif). Rend (S, F, S2, ucid de F)."""
    stockage = pg.stockage

    async def _fn(db):
        db.add(Profile(id=A, username="pilote-a", global_name=NOM_A))
        db.add(Profile(id=B, username="pilote-b", global_name=NOM_B))
        jeton = AgentJeton(empreinte="j" * 64, emis_par="essai")
        db.add(jeton)
        await db.flush()
        sessions = []
        for octets in (_v4(), _v4().replace(b"Joueur 19", b"Autre Indicatif")):
            sha = hashlib.sha256(octets).hexdigest()
            dossier = stockage / "_agent"
            dossier.mkdir(exist_ok=True)
            gz = gzip.compress(octets)
            (dossier / f"{sha}.rrlog.gz").write_bytes(gz)
            h = agent.champs_de_la_ligne_h(octets.split(b"\n", 1)[0]) or {}
            recu = AgentRrlog(sha256=sha, fichier="rr_essai.rrlog", chemin=f"_agent/{sha}.rrlog.gz",
                              taille_gz=len(gz), taille=len(octets), jeton_id=jeton.id, etat="en_attente", **h)
            db.add(recu)
            await db.flush()
            assert await engine.ingest_rrlog(db, recu.id) == "ingere"
            sessions.append(recu.session_id)
        from sqlalchemy import select
        vol = (await db.execute(select(DebriefFlight).where(
            DebriefFlight.session_id == sessions[0], DebriefFlight.pilot_callsign == "Joueur 19"))).scalars().one()
        return sessions[0], vol.id, sessions[1], vol.ucid

    s, f, s2, ucid = pg.run(_fn)
    assert ucid == _ucid("Joueur 19")
    return s, f, s2, ucid


def _etat_pg(pg) -> dict:
    return {
        "alias": _sql(pg, "SELECT alias_segment, profile_id, pose_par_rattachement FROM profile_dcs_alias ORDER BY 1"),
        "comptes": _sql(pg, "SELECT ucid, profile_id, origine, pose_par_rattachement, profile_id_avant, origine_avant"
                            " FROM profile_dcs_ucid ORDER BY 1"),
    }


def test_cycle_sur_postgresql(pg) -> None:
    s, f, s2, u = _semer_pg(pg)
    chemin = f"/api/debrief/sessions/{s}/flights/{f}/identify"
    seg = "joueur 19"

    def rattacher():
        r = _requete("POST", chemin, json={"pilote_profile_id": A})
        assert r.status_code == 200, r.text

    # Cycle 1 : le compte est lié à B (`debrief`) ; rattacher F à A (le vrai `INSERT … ON CONFLICT`), puis détacher.
    _sql(pg, "INSERT INTO profile_dcs_ucid (ucid, profile_id, origine) VALUES (:u, :b, 'debrief')", u=u, b=B)
    ap = _requete("GET", chemin + f"/apercu?pilote_profile_id={A}").json()
    assert ap["nom_statut"] == "neuf" and ap["compte"] == "retire" and ap["compte_retire_a"] == NOM_B
    assert ap["autres_missions"] == 1
    assert _etat_pg(pg)["alias"] == []                           # l'aperçu n'écrit rien
    rattacher()
    etat = _etat_pg(pg)
    assert etat["alias"] == [(seg, A, True)]
    assert etat["comptes"] == [(u, A, "identifier", True, B, "debrief")]
    rattacher()                                                   # un second rattachement n'y change rien
    assert _etat_pg(pg) == etat

    ap = _requete("GET", chemin + "/apercu-detacher").json()
    assert ap["compte"] == "rendu" and ap["compte_rendu_a"] == NOM_B and ap["nom_defait"] == "Joueur 19"
    r = _requete("DELETE", chemin)                                # avec le vrai `engine.recompute_session`
    assert r.status_code == 200, r.text
    etat = _etat_pg(pg)
    assert etat["alias"] == []
    assert etat["comptes"] == [(u, B, "debrief", False, None, None)]

    async def _recalculer(db):
        n = await engine.recompute_stale_sessions(db)
        await engine.recompute_session(db, s)
        return n

    pg.run(_recalculer)                                           # le recalcul ne repose aucun lien
    assert _etat_pg(pg) == etat
    assert _sql(pg, "SELECT identity_source FROM debrief_flight WHERE session_id=:s AND pilot_callsign='Joueur 19'",
                s=s) == [("detache",)]

    # Cycle 2 : le profil d'avant disparaît (`ON DELETE SET NULL`) ; le détachement supprime alors la ligne.
    f2 = _sql(pg, "SELECT id FROM debrief_flight WHERE session_id=:s AND pilot_callsign='Joueur 19'", s=s)[0][0]
    chemin = f"/api/debrief/sessions/{s}/flights/{f2}/identify"
    rattacher()
    assert _etat_pg(pg)["comptes"] == [(u, A, "identifier", True, B, "debrief")]
    # (B ne porte plus aucun vol : le moteur lui avait rendu ceux de ce compte, qu'une clé étrangère retient.)
    _sql(pg, "UPDATE debrief_flight SET pilote_profile_id=NULL, identity_state='anonyme' WHERE pilote_profile_id=:b", b=B)
    _sql(pg, "DELETE FROM profiles WHERE id=:b", b=B)
    assert _etat_pg(pg)["comptes"] == [(u, A, "identifier", True, None, "debrief")]
    ap = _requete("GET", chemin + "/apercu-detacher").json()
    assert ap["compte"] == "supprime" and ap["compte_rendu_a"] is None
    assert _requete("DELETE", chemin).status_code == 200
    assert _etat_pg(pg) == {"alias": [], "comptes": []}


def test_nom_pris_avec_compte_sur_postgresql(pg) -> None:
    s, f, s2, u = _semer_pg(pg)
    chemin = f"/api/debrief/sessions/{s}/flights/{f}/identify"
    _sql(pg, "INSERT INTO profile_dcs_alias (profile_id, alias_segment, libelle) VALUES (:b, 'joueur 19', 'Joueur 19')",
         b=B)
    _sql(pg, "INSERT INTO profile_dcs_ucid (ucid, profile_id, origine) VALUES (:u, :b, 'debrief')", u=u, b=B)
    avant = _etat_pg(pg)
    ap = _requete("GET", chemin + f"/apercu?pilote_profile_id={A}").json()
    assert ap["nom_statut"] == "pris" and ap["nom_pris_par"] == NOM_B
    # Le vol a un `ucid` : le flush de la lecture du compte lève l'`IntegrityError` du nom -- un 409, pas un 500.
    r = _requete("POST", chemin, json={"pilote_profile_id": A})
    assert r.status_code == 409, r.text
    assert r.json()["detail"] == "Ce nom est déjà retenu par un autre membre."
    assert _etat_pg(pg) == avant                                  # aucune ligne écrite ni changée
    assert _sql(pg, "SELECT pilote_profile_id, identity_source FROM debrief_flight WHERE id=:f", f=f) != [(A, "manuel")]
