"""Lot « rr-sessions-sans-vol » (`RR-V1.2.0+4`) -- une session où personne n'a volé n'est ni listée ni comptée.

La règle : une session est montrée si elle porte au moins un vol significatif (`clause_session_avec_vol`, une
clause SQL `EXISTS` corrélée sur `debrief_session.id`) -- le verdict de `_est_significatif` /
`_vols_significatifs`, celui du « N vols » de l'écran. Rien n'est écrit : la session reste en base et revient d'elle-même
dès qu'elle gagne un vol significatif.

Deux fonctions :
- `test_clause_compilee` (sans base) : la clause, compilée pour PostgreSQL, porte les six types mécaniques en
  paramètres liés et corrèle sur `debrief_session.id` ;
- `test_sessions_sans_vol_sur_postgresql` : sur une vraie base PostgreSQL (`RR_TEST_PG_URL`, sautée sans elle -- même
  mécanisme que `tests/test_droits_routes.py`), un monde de six sessions, l'équivalence de la clause et de
  `_vols_significatifs`, puis chacune des sept routes du lot appelée sur ce monde.

Le monde (campagne A : ①②⑥ ; campagne B : ③④⑤) :
① un vol significatif, en initiateur ; ② un vol significatif, en cible seulement ; ③ des vols dont tous les évènements
sont mécaniques (le spectateur) ; ④ aucun vol (un évènement significatif seul, sans vol) ; ⑤ un vol à `object_id` vide
face à un évènement à initiateur vide ; ⑥ un évènement d'un type inconnu (il rend le vol significatif).
"""
from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import uuid
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.dialects import postgresql

RACINE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RACINE))

from app.debrief.api import _MECHANICAL_EVENT_TYPES, clause_session_avec_vol
from app.debrief_models import Campaign, DebriefEvent, DebriefFlight, DebriefSession


def test_clause_compilee():
    """Sans base : les six types en paramètres liés, la corrélation sur `debrief_session.id`."""
    requete = select(DebriefSession.id).where(clause_session_avec_vol())
    compile_ = requete.compile(dialect=postgresql.dialect())
    sql = str(compile_)
    assert "EXISTS" in sql
    assert "= debrief_session.id" in sql  # le vol de la sous-requête se corrèle sur la session de la requête
    assert "debrief_flight" in sql and "debrief_event" in sql
    liees = []
    for valeur in compile_.params.values():
        liees.extend(valeur if isinstance(valeur, (list, tuple)) else [valeur])
    assert set(_MECHANICAL_EVENT_TYPES) <= set(liees) and len(_MECHANICAL_EVENT_TYPES) == 6
    # Les types ne sont écrits qu'à un endroit : aucun n'est écrit en dur dans le SQL.
    assert not any(t in sql for t in _MECHANICAL_EVENT_TYPES)


# --- Le volet PostgreSQL ------------------------------------------------------------------------


def _dsn_asyncpg(url: str) -> str:
    return url.replace("postgresql+asyncpg://", "postgresql://", 1)


async def _tables(url: str) -> int:
    import asyncpg

    c = await asyncpg.connect(_dsn_asyncpg(url))
    try:
        return await c.fetchval("SELECT count(*) FROM pg_tables WHERE schemaname='public'")
    finally:
        await c.close()


def _ev(session_id, type_, initiateur=None, cible=None, t=1.0):
    return DebriefEvent(session_id=session_id, type=type_, t=t, initiator_object_id=initiateur, target_object_id=cible)


def _vol(session_id, object_id):
    return DebriefFlight(session_id=session_id, object_id=object_id, aircraft_type="Mi-24P", stats={"kills": []})


def _monde(aujourdhui: date):
    """Les six sessions, leurs vols, leurs évènements et deux campagnes. Retourne (campagnes, sessions, lignes)."""
    hier = aujourdhui - timedelta(days=1)
    camp_a = Campaign(id=uuid.uuid4(), name="Campagne A", status="en_cours")
    camp_b = Campaign(id=uuid.uuid4(), name="Campagne B", status="en_cours")

    def session(titre, camp, jour, sim="dcs"):
        return DebriefSession(
            id=uuid.uuid4(), title=titre, mission_date=jour, sim=sim, campaign_id=camp.id, acmi_present=False
        )

    s1 = session("Sans vol 1", camp_a, hier)
    s2 = session("Sans vol 2", camp_a, hier)
    s3 = session("Sans vol 3", camp_b, hier, sim="bms")  # le spectateur : simulateur propre, caché avec elle
    # ④ : datée de l'an prochain -- l'année par défaut de la liste ne doit pas être la sienne.
    s4 = session("Sans vol 4", camp_b, date(aujourdhui.year + 1, 1, 1))
    s5 = session("Sans vol 5", camp_b, None)
    s6 = session("Sans vol 6", camp_a, hier)
    sessions = [s1, s2, s3, s4, s5, s6]
    lignes = [
        # ① initiateur
        _vol(s1.id, "101"), _ev(s1.id, "kill", initiateur="101", cible="900"),
        # ② cible seulement
        _vol(s2.id, "201"), _ev(s2.id, "kill", initiateur="901", cible="201"),
        # ③ rien que de la mécanique, en initiateur comme en cible
        _vol(s3.id, "301"), _vol(s3.id, "302"),
        _ev(s3.id, "under control", initiateur="301"), _ev(s3.id, "relinquished", initiateur="301"),
        _ev(s3.id, "engine startup", initiateur="302"), _ev(s3.id, "engine shutdown", initiateur="302"),
        _ev(s3.id, "takeoff", initiateur="302"), _ev(s3.id, "ai abort mission", cible="302"),
        # ④ aucun vol : un évènement significatif seul ne fait pas un vol
        _ev(s4.id, "kill", initiateur="401", cible="402"),
        # ⑤ un vol sans object_id (vide, puis nul) face à un évènement à initiateur vide
        _vol(s5.id, ""), _vol(s5.id, None), _ev(s5.id, "kill", initiateur="", cible=None),
        # ⑥ un type inconnu rend le vol significatif (liste négative)
        _vol(s6.id, "601"), _ev(s6.id, "type jamais vu", initiateur="601"),
    ]
    return [camp_a, camp_b], sessions, lignes


def test_sessions_sans_vol_sur_postgresql(monkeypatch):
    url = os.environ.get("RR_TEST_PG_URL")
    if not url:
        pytest.skip("RR_TEST_PG_URL absent : le volet PostgreSQL du lot se joue au rapport")

    from sqlalchemy import delete
    from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
    from sqlalchemy.pool import NullPool

    from app.command.api import _campaign_mission_count, list_command_campaigns
    from app.debrief.api import (
        _significant_object_ids_par_session,
        _vols_significatifs,
        get_accueil,
        get_campagne,
        get_campagnes,
        get_escadre,
        list_periodes,
        list_sessions,
        soiree_du_jour,
    )

    boucle = asyncio.new_event_loop()
    moteur = create_async_engine(url, poolclass=NullPool)
    campagnes, sessions, lignes = _monde(datetime.now(timezone.utc).date())
    s1, s2, s3, s4, s5, s6 = sessions
    camp_a, camp_b = campagnes
    montrees = {s1.id, s2.id, s6.id}
    cachees = {s3.id, s4.id, s5.id}
    hier = s1.mission_date

    async def jouer():
        # Une base vide est migrée ; une base déjà migrée (le volet des droits est passé avant) sert telle quelle.
        if not await _tables(url):
            env = {**os.environ, "DATABASE_URL": url, "PYTHONDONTWRITEBYTECODE": "1"}
            migration = subprocess.run([sys.executable, "-B", "-m", "alembic", "upgrade", "head"], cwd=RACINE,
                                       env=env, capture_output=True, text=True, timeout=110)
            assert migration.returncode == 0, "alembic upgrade head : " + migration.stderr[-1500:]
        async with AsyncSession(moteur, expire_on_commit=False) as db:
            db.add_all(campagnes)
            await db.flush()
            db.add_all(sessions)
            await db.flush()
            db.add_all(lignes)
            await db.commit()
        try:
            async with AsyncSession(moteur, expire_on_commit=False) as db:
                await verifier(db)
        finally:
            async with AsyncSession(moteur) as db:
                ids = [s.id for s in sessions]
                await db.execute(delete(DebriefEvent).where(DebriefEvent.session_id.in_(ids)))
                await db.execute(delete(DebriefFlight).where(DebriefFlight.session_id.in_(ids)))
                await db.execute(delete(DebriefSession).where(DebriefSession.id.in_(ids)))
                await db.execute(delete(Campaign).where(Campaign.id.in_([c.id for c in campagnes])))
                await db.commit()

    async def verifier(db):
        # L'équivalence : la clause retient les sessions où `_vols_significatifs` rend au moins un vol.
        retenues = set((await db.execute(select(DebriefSession.id).where(clause_session_avec_vol()))).scalars().all())
        ids = [s.id for s in sessions]
        significatifs = await _significant_object_ids_par_session(db, ids)
        vols = (await db.execute(select(DebriefFlight).where(DebriefFlight.session_id.in_(ids)))).scalars().all()
        par_vol = {sid for sid in ids
                   if _vols_significatifs([v for v in vols if v.session_id == sid], significatifs.get(sid, set()))}
        assert retenues & set(ids) == par_vol == montrees  # ①, ②, ⑥ ; ni ③, ④ ni ⑤

        # GET /sessions : ni ③, ④ ni ⑤, y compris sur `tout` ; l'année par défaut est celle d'une session montrée.
        def liste_ids(rep):
            return {s["id"] for s in rep["sessions"]}

        defaut = await list_sessions(user={}, db=db, annee=None, du=None, au=None)
        assert defaut["annee"] == f"{hier.year:04d}"
        assert {str(i) for i in montrees} <= liste_ids(defaut)
        tout = await list_sessions(user={}, db=db, annee="tout", du=None, au=None)
        assert {str(i) for i in montrees} <= liste_ids(tout)
        assert not {str(i) for i in cachees} & (liste_ids(tout) | liste_ids(defaut))

        # GET /sessions/periodes : le compte par année, sans date, simulateurs.
        periodes = await list_periodes(user={}, db=db)
        annees = {a["annee"]: a["n"] for a in periodes["annees"]}
        assert f"{s4.mission_date.year:04d}" not in annees  # ④, seule de son année, est cachée
        assert annees.get(f"{hier.year:04d}", 0) >= 3
        assert "bms" not in periodes["sims"]

        # GET /soiree : les candidates du jour.
        soiree = await soiree_du_jour(jour=hier, user={}, db=db)
        assert {s["id"] for s in soiree["sessions"]} >= {str(i) for i in montrees}
        assert not {str(i) for i in cachees} & {s["id"] for s in soiree["sessions"]}

        # GET /accueil : les sessions qu'elle lit.
        accueil = await get_accueil(user={}, db=db)
        titres = {m["session_id"] for m in accueil["missions"]}
        assert not {str(i) for i in cachees} & titres
        par_camp = {c["id"]: c["missions"] for c in accueil["campagnes"]}
        assert par_camp[str(camp_a.id)] == 3 and par_camp[str(camp_b.id)] == 0

        # GET /campagnes et /campagnes/{id}.
        registre = {c["id"]: c["missions"] for c in (await get_campagnes(user={}, db=db))["campagnes"]}
        assert registre[str(camp_a.id)] == 3 and registre[str(camp_b.id)] == 0
        fiche_a = await get_campagne(campaign_id=camp_a.id, user={}, db=db)
        assert fiche_a["activite"]["missions"] == 3
        assert {m["session_id"] for m in fiche_a["missions"]} == {str(i) for i in montrees}
        fiche_b = await get_campagne(campaign_id=camp_b.id, user={}, db=db)
        assert fiche_b["activite"]["missions"] == 0 and fiche_b["missions"] == []

        # GET /api/command/campaigns : la campagne sans session montrée reste listée, à 0.
        centre = {c["id"]: c["mission_count"] for c in (await list_command_campaigns(user={}, db=db))["campaigns"]}
        assert centre[str(camp_a.id)] == 3 and centre[str(camp_b.id)] == 0

        # GET /escadre : `activity.missions` ne compte que les sessions montrées (la base peut en porter d'autres :
        # on mesure l'écart avant/après le monde dans le `finally`, ici le compte direct).
        n_montrees = len((await db.execute(select(DebriefSession.id).where(clause_session_avec_vol()))).scalars().all())
        escadre = await get_escadre(user={}, db=db)
        total = len((await db.execute(select(DebriefSession.id))).scalars().all())
        assert escadre["activity"]["missions"] == n_montrees < total
        assert "bms" not in escadre["sims"]

        # Ce qui ne change pas : `_campaign_mission_count` compte les six sessions.
        assert await _campaign_mission_count(db, camp_a.id) + await _campaign_mission_count(db, camp_b.id) == 6

        # Une session masquée revient d'elle-même dès qu'elle gagne un évènement non mécanique : ③.
        db.add(_ev(s3.id, "kill", initiateur="301", cible="950"))
        await db.commit()
        apres = await list_sessions(user={}, db=db, annee="tout", du=None, au=None)
        assert str(s3.id) in liste_ids(apres)
        assert str(s4.id) not in liste_ids(apres) and str(s5.id) not in liste_ids(apres)

    try:
        boucle.run_until_complete(jouer())
    finally:
        boucle.run_until_complete(moteur.dispose())
        boucle.close()
