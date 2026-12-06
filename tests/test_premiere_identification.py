"""Lot « La première identification d'un pilote » (`rr-v1.1.0+17`) -- les dix preuves du cadrage.

L'ordre des sources (R1034) : le geste d'un administrateur, puis le `debrief.log`, puis le compte
DCS lié, puis le nom retenu, puis la comparaison des noms. Hors ligne : le banc de
`tests/test_rrlog_ucid.py` (sa fausse base, ses fixtures anonymisées `Joueur N`, ses `ucid`
hachés, ses membres `Deposant`, `Pilote A`, `Pilote B`) s'importe ; sa fausse base apprend ici
deux lectures de plus (la ligne d'une contradiction gardée, le `LIKE` des sessions d'un nom).
Le déposant R est `DEPOSANT`, H est `A`, N est `B`.

1. `test_deposant_avant_compte_lie` -- `ucid` lié à H, `debrief.log` de R : R, `under_control` ;
   la fiche du vol sert `contradiction` à un administrateur, pas la clé à un membre.
2. `test_debrief_retient_compte_libre` -- aucun lien ; dépôt de R : `(ucid, R, debrief)` ; une
   seconde session du même `ucid`, sans `debrief.log` : R, `ucid`.
3. `test_compte_oublie_ne_revient_pas` -- une ligne `oublie` ; dépôt de R : elle reste `oublie`.
4. `test_nom_retenu_avant_nom_exact` -- le rejeu n° 1 de P0, sur la livraison : N, `alias`.
5. `test_compte_avant_nom_retenu` -- `ucid` lié à H, nom retenu du même segment pour N : H, `ucid`.
6. `test_admin_avant_debrief` -- `identify` vers N sur un vol `under_control` de R : N, `manuel`.
7. `test_contradiction_lier` -- `lier` : la ligne passe à R (`identifier`), plus de contradiction,
   l'autre session de l'`ucid` périmée ; 403 au membre ; 404 sans contradiction.
8. `test_contradiction_garder` -- `garder` : une ligne gardée, plus de contradiction, même après
   recalcul ; le lien reste à H ; un `geste` inconnu : 422.
9. `test_noms_dcs` -- les routes des noms DCS d'un membre.
10. `test_comptes_identification` -- `n_pilots`, `n_a_identifier`, `n_anon` servis par
    `get_session` et `list_sessions`.
"""
from __future__ import annotations

import asyncio
import sys
import uuid
from pathlib import Path

from sqlalchemy.dialects import postgresql
from sqlalchemy.sql import operators
from sqlalchemy.sql.dml import Insert

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from app.debrief import api as dapi
from app.models import Profile
from app.debrief_models import (
    DebriefFlight,
    DebriefSession,
    ProfileDcsAlias,
    ProfileDcsUcid,
    UcidContradictionGardee,
)
from test_rrlog_ucid import (  # noqa: F401 -- `banc` et `client` sont des fixtures pytest
    A,
    ADMIN,
    B,
    DEPOSANT,
    _Base,
    _base,
    _deposer,
    _liaisons,
    _qui,
    _Rangee,
    _recalculer,
    _Resultat,
    _rrlog,
    _ucid,
    _v4,
    _vol,
    banc,
    client,
)

MEMBRE_A = {"id": str(A), "name": "Pilote A", "roles": []}
U21 = "Joueur 21"   # le vol du déposant (A3), dans la fixture v4


# --- La fausse base, deux lectures de plus ----------------------------------------------


def _motif_like(motif: str) -> str:
    """`%segment%` échappé (`\\`) -> le segment."""
    corps = motif[1:-1]
    sortie, i = [], 0
    while i < len(corps):
        if corps[i] == "\\" and i + 1 < len(corps):
            i += 1
        sortie.append(corps[i])
        i += 1
    return "".join(sortie)


class _BaseLot(_Base):
    """La fausse base du banc, plus l'`INSERT … ON CONFLICT DO NOTHING` de
    `ucid_contradiction_gardee` et le `LIKE` sur `lower(pilot_callsign)`."""

    async def execute(self, stmt, *args):
        if isinstance(stmt, Insert) and stmt.table.name == UcidContradictionGardee.__tablename__:
            v = stmt.compile(dialect=postgresql.dialect()).params
            cle = (v["ucid"], v["profile_id_depose"], v["profile_id_lie"])
            if not any((o.ucid, o.profile_id_depose, o.profile_id_lie) == cle
                       for o in self.lignes[UcidContradictionGardee]):
                self.add(UcidContradictionGardee(
                    ucid=cle[0], profile_id_depose=cle[1], profile_id_lie=cle[2]))
            return _Resultat([])
        criteres = getattr(stmt, "_where_criteria", ())
        like = [c for c in criteres if getattr(c, "operator", None) is operators.like_op]
        if like:
            segment = _motif_like(like[0].right.effective_value)
            assert like[0].modifiers.get("escape") == "\\"
            rangs = [f for f in self.lignes[DebriefFlight]
                     if f.pilot_callsign and segment in f.pilot_callsign.lower()]
            return _Resultat([_Rangee([f.session_id], ["session_id"]) for f in rangs])
        return await super().execute(stmt, *args)


def _base_lot() -> _BaseLot:
    """La fausse base du lot, avec les trois membres du banc."""
    db = _BaseLot()
    for lignes in _base().lignes.values():
        for objet in lignes:
            db.add(objet)
    return db


def _contradiction(client, sid, vol):
    r = client.requete("GET", f"/api/debrief/sessions/{sid}/flights/{vol.id}")
    assert r.status_code == 200
    return r.json()


def _session_contradiction(db, stockage):
    """`ucid` de `Joueur 21` lié à H (`identifier`), puis le `debrief.log` de R et le `.rrlog`
    qui fait foi : la session."""
    db.add(ProfileDcsUcid(ucid=_ucid(U21), profile_id=A, origine="identifier"))
    sid = _deposer(db, "debrief_v4.log.gz")
    assert _rrlog(db, stockage, _v4()) == sid
    return sid


# --- Les preuves -------------------------------------------------------------------------


def test_deposant_avant_compte_lie(client, banc) -> None:
    db = client.db = _base_lot()
    sid = _session_contradiction(db, banc)
    vol = _vol(db, sid, U21)
    assert _qui(vol) == (DEPOSANT, "nomme", "under_control")
    assert _liaisons(db) == [(_ucid(U21), A, "identifier")]       # le lien n'est pas déplacé
    attendu = {"depose_id": str(DEPOSANT), "depose_nom": "Deposant", "lie_id": str(A), "lie_nom": "Pilote A"}
    assert _contradiction(client, sid, vol)["contradiction"] == attendu
    client.user = MEMBRE_A
    assert "contradiction" not in _contradiction(client, sid, vol)


def test_debrief_retient_compte_libre(banc) -> None:
    db = _base_lot()
    sid = _deposer(db, "debrief_v4.log.gz")
    assert _rrlog(db, banc, _v4()) == sid
    assert _liaisons(db) == [(_ucid(U21), DEPOSANT, "debrief")]
    # Une seconde session du même `ucid`, sans `debrief.log` : le compte rattache le vol à R.
    s2 = _rrlog(db, banc, _v4().replace(b"Joueur 19", b"Autre Indicatif"))
    assert s2 != sid
    assert _qui(_vol(db, s2, U21)) == (DEPOSANT, "nomme", "ucid")
    assert _liaisons(db) == [(_ucid(U21), DEPOSANT, "debrief")]


def test_compte_oublie_ne_revient_pas(banc) -> None:
    db = _base_lot()
    db.add(ProfileDcsUcid(ucid=_ucid(U21), profile_id=A, origine="oublie"))
    sid = _deposer(db, "debrief_v4.log.gz")
    assert _rrlog(db, banc, _v4()) == sid
    _recalculer(db, sid)
    assert _qui(_vol(db, sid, U21)) == (DEPOSANT, "nomme", "under_control")
    assert _liaisons(db) == [(_ucid(U21), A, "oublie")]


def test_nom_retenu_avant_nom_exact(banc) -> None:
    # M (A) porte le nom exact du vol ; un nom retenu du même segment est à N (B).
    db = _base(a="Joueur 19")
    sid = _deposer(db, "debrief_v4.log.gz")
    assert _qui(_vol(db, sid, "Joueur 19")) == (A, "nomme", "replication")
    db.add(ProfileDcsAlias(profile_id=B, alias_segment="joueur 19"))
    # Addendum 2 (§ 4) : un vol `under_control` dont l'indicatif porte un nom retenu pour un autre
    # membre reste au déposant (A3 ne touche jamais un `under_control`).
    db.add(ProfileDcsAlias(profile_id=B, alias_segment="joueur 21"))
    _recalculer(db, sid)
    assert _qui(_vol(db, sid, "Joueur 19")) == (B, "nomme", "alias")
    assert _qui(_vol(db, sid, U21)) == (DEPOSANT, "nomme", "under_control")


def test_compte_avant_nom_retenu(banc) -> None:
    db = _base_lot()
    db.add(ProfileDcsUcid(ucid=_ucid("Joueur 19"), profile_id=A, origine="identifier"))
    db.add(ProfileDcsAlias(profile_id=B, alias_segment="joueur 19"))
    # Addendum 2 (§ 4) : un vol de réplication nommé par le nom exact (103), sans nom retenu, garde
    # son profil -- le préfixe d'un autre profil (104, segment `joueur 1`) ne repasse pas sur lui.
    db.add(Profile(id=103, username="joueur-14", global_name="Joueur 14"))
    db.add(Profile(id=104, username="joueur-1", global_name="Escadre | Joueur 1"))
    sid = _rrlog(db, banc, _v4())
    assert _qui(_vol(db, sid, "Joueur 19")) == (A, "nomme", "ucid")
    assert _qui(_vol(db, sid, "Joueur 14")) == (103, "nomme", "replication")


def test_admin_avant_debrief(client, banc) -> None:
    db = client.db = _base_lot()
    sid = _deposer(db, "debrief_v4.log.gz")
    assert _rrlog(db, banc, _v4()) == sid
    vol = _vol(db, sid, U21)
    assert _qui(vol) == (DEPOSANT, "nomme", "under_control")
    r = client.requete("POST", f"/api/debrief/sessions/{sid}/flights/{vol.id}/identify",
                       json={"pilote_profile_id": B})
    assert r.status_code == 200
    _recalculer(db, sid)
    assert _qui(_vol(db, sid, U21)) == (B, "nomme", "manuel")


def test_contradiction_lier(client, banc) -> None:
    db = client.db = _base_lot()
    sid = _session_contradiction(db, banc)
    s2 = _rrlog(db, banc, _v4().replace(b"Joueur 19", b"Autre Indicatif"))
    assert s2 != sid and _qui(_vol(db, s2, U21)) == (A, "nomme", "ucid")
    vol = _vol(db, sid, U21)
    chemin = f"/api/debrief/sessions/{sid}/flights/{vol.id}/contradiction"
    # Un membre : 403, rien ne change.
    client.user = MEMBRE_A
    assert client.requete("POST", chemin, json={"geste": "lier"}).status_code == 403
    client.user = ADMIN
    assert _liaisons(db) == [(_ucid(U21), A, "identifier")]
    # Un vol sans contradiction : 404.
    autre = _vol(db, sid, "Joueur 19")
    r = client.requete("POST", f"/api/debrief/sessions/{sid}/flights/{autre.id}/contradiction",
                       json={"geste": "lier"})
    assert r.status_code == 404
    # L'administrateur lie le compte au déposant.
    r = client.requete("POST", chemin, json={"geste": "lier"})
    assert r.status_code == 200 and r.json() == {"ok": True}
    assert _liaisons(db) == [(_ucid(U21), DEPOSANT, "identifier")]
    assert _qui(_vol(db, sid, U21)) == (DEPOSANT, "nomme", "under_control")
    assert _contradiction(client, sid, _vol(db, sid, U21))["contradiction"] is None
    sessions = {s.id: s for s in db.lignes[DebriefSession]}
    assert sessions[s2].stats_engine_rev is None                 # l'autre session : périmée
    assert sessions[sid].stats_engine_rev is not None            # la courante : recalculée ici
    assert client.recalculs == 1


def test_contradiction_garder(client, banc) -> None:
    db = client.db = _base_lot()
    sid = _session_contradiction(db, banc)
    vol = _vol(db, sid, U21)
    chemin = f"/api/debrief/sessions/{sid}/flights/{vol.id}/contradiction"
    assert client.requete("POST", chemin, json={"geste": "autre"}).status_code == 422
    r = client.requete("POST", chemin, json={"geste": "garder"})
    assert r.status_code == 200 and r.json() == {"ok": True}
    gardees = [(o.ucid, o.profile_id_depose, o.profile_id_lie) for o in db.lignes[UcidContradictionGardee]]
    assert gardees == [(_ucid(U21), DEPOSANT, A)]
    assert _contradiction(client, sid, vol)["contradiction"] is None
    assert client.recalculs == 0
    _recalculer(db, sid)
    assert _contradiction(client, sid, _vol(db, sid, U21))["contradiction"] is None
    assert _liaisons(db) == [(_ucid(U21), A, "identifier")]
    assert _qui(_vol(db, sid, U21)) == (DEPOSANT, "nomme", "under_control")
    # Plus de contradiction : un second geste répond 404.
    assert client.requete("POST", chemin, json={"geste": "garder"}).status_code == 404


def test_noms_dcs(client, banc) -> None:
    db = client.db = _base_lot()
    porte, autre = DebriefSession(id=uuid.uuid4(), title="Porte"), DebriefSession(id=uuid.uuid4(), title="Autre")
    for session, indicatif in ((porte, "Escadre 1-2 | Kerberos"), (autre, "Joueur 5")):
        session.stats_engine_rev = "rev"
        db.add(session)
        db.add(DebriefFlight(id=uuid.uuid4(), session_id=session.id, pilot_callsign=indicatif,
                             identity_state="rattachable", stats={}))
    chemin = f"/api/debrief/membres/{A}/noms-dcs"

    r = client.requete("POST", chemin, json={"nom": "Escadre 1-2 | Kerberos"})
    assert r.status_code == 201
    ligne = db.lignes[ProfileDcsAlias][0]
    assert r.json() == {"id": ligne.id, "nom": "Kerberos"}
    assert (ligne.profile_id, ligne.alias_segment, ligne.libelle) == (A, "kerberos", "Kerberos")
    assert porte.stats_engine_rev is None and autre.stats_engine_rev == "rev"
    assert client.recalculs == 1
    # Le même : 200, sans écriture.
    r = client.requete("POST", chemin, json={"nom": "  Kerberos "})
    assert r.status_code == 200 and r.json() == {"id": ligne.id, "nom": "Kerberos"}
    assert len(db.lignes[ProfileDcsAlias]) == 1
    # Le même segment pour un autre membre : 409 et le nom de celui qui le tient.
    r = client.requete("POST", f"/api/debrief/membres/{B}/noms-dcs", json={"nom": "KERBEROS"})
    assert r.status_code == 409 and r.json() == {"detail": {"membre": "Pilote A"}}
    # Vide, trop long : 422.
    assert client.requete("POST", chemin, json={"nom": "   "}).status_code == 422
    assert client.requete("POST", chemin, json={"nom": "x" * 65}).status_code == 422
    # Un non-administrateur : 403, sur les deux routes.
    client.user = MEMBRE_A
    assert client.requete("POST", chemin, json={"nom": "Autre"}).status_code == 403
    assert client.requete("DELETE", f"{chemin}/{ligne.id}").status_code == 403
    # `GET membres` : `noms_dcs` à l'administrateur, absent au membre.
    assert "noms_dcs" not in client.requete("GET", f"/api/debrief/membres/{A}").json()
    client.user = ADMIN
    assert client.requete("GET", f"/api/debrief/membres/{A}").json()["noms_dcs"] == [
        {"id": ligne.id, "nom": "Kerberos"}]
    # DELETE : la ligne d'un autre membre, 404 ; la sienne part.
    db.add(ProfileDcsAlias(profile_id=B, alias_segment="joueur 5", libelle="Joueur 5"))
    ligne_b = next(o for o in db.lignes[ProfileDcsAlias] if o.profile_id == B)
    assert client.requete("DELETE", f"{chemin}/{ligne_b.id}").status_code == 404
    porte.stats_engine_rev = "rev"
    r = client.requete("DELETE", f"{chemin}/{ligne.id}")
    assert r.status_code == 200 and r.json() == {"ok": True}
    assert [o.profile_id for o in db.lignes[ProfileDcsAlias]] == [B]
    assert porte.stats_engine_rev is None


# --- La preuve 10 : une lecture des routes, sans moteur -----------------------------------


class _Lecture:
    """Une base de lecture pour `get_session` et `list_sessions` : elle répond selon la table que
    nomme la requête (le patron de `tests/test_debrief_carte.py`)."""

    def __init__(self, session, vols, profils):
        self.session, self.vols, self.profils = session, vols, profils

    async def get(self, modele, cle):
        return self.session if cle == self.session.id else None

    async def execute(self, requete):
        # Lot « rr-sessions-sans-vol » : la clause des sessions montrées porte une sous-requête sur
        # `debrief_flight` ; l'aiguillage ne lit que ce qui précède, la requête principale.
        sql = str(requete).split("EXISTS", 1)[0]
        if "FROM debrief_upload" in sql or "FROM debrief_graveyard" in sql or "FROM campaign" in sql:
            return _Resultat([])
        if "FROM debrief_flight" in sql:
            return _Resultat([(v,) for v in self.vols])
        if "FROM debrief_event" in sql:
            if "debrief_event.seen_in" in sql:
                return _Resultat([])
            return _Resultat([(self.session.id, v.object_id, None) for v in self.vols])
        if "FROM squadron_membership" in sql:
            return _Resultat([])
        if "FROM profiles" in sql:
            if "profiles.squadron" in sql:
                return _Resultat([(pid, None, nom, nom) for pid, nom in self.profils])
            return _Resultat([(pid, nom, nom) for pid, nom in self.profils])
        if "FROM debrief_session" in sql:
            if "debrief_session.title" in sql:
                return _Resultat([(self.session,)])
            return _Resultat([(self.session.id, None)])
        raise AssertionError(f"requête inattendue : {sql}")


def _vol_lu(session_id, n, indicatif, etat, profil=None) -> DebriefFlight:
    return DebriefFlight(
        id=uuid.uuid4(), session_id=session_id, object_id=str(n), pilot_callsign=indicatif,
        identity_state=etat, pilote_profile_id=profil, stats={"kills": []},
    )


def test_comptes_identification(monkeypatch) -> None:
    async def _non(db, user):
        return False
    monkeypatch.setattr(dapi, "can_edit_session", _non)
    session = DebriefSession(id=uuid.uuid4(), title="Mission", sim="dcs", acmi_present=False, nature="mission")
    sid = session.id
    vols = [
        _vol_lu(sid, 1, "Pilote A", "nomme", A),  # deux vols d'un même profil
        _vol_lu(sid, 2, "Pilote A", "nomme", A),
        _vol_lu(sid, 3, "Escadre 1-1 | Joueur 40", "rattachable"),  # deux vies d'un même indicatif
        _vol_lu(sid, 4, "ESCADRE 1-1 | joueur 40", "rattachable"),
        _vol_lu(sid, 5, "Joueur 41", "rattachable"),  # un autre indicatif
        _vol_lu(sid, 6, None, "anonyme"),  # un anonyme
    ]
    assert dapi._comptes_identification(vols) == (1, 2)
    db = _Lecture(session, vols, [(A, "Pilote A")])
    detail = asyncio.run(dapi.get_session(session_id=sid, user={"id": "1"}, db=db))
    assert (detail["n_pilots"], detail["n_a_identifier"], detail["n_anon"]) == (1, 2, 1)
    liste = asyncio.run(dapi.list_sessions(user={"id": "1"}, db=db, annee="tout", du=None, au=None))
    carte = liste["sessions"][0]
    assert (carte["n_pilots"], carte["n_a_identifier"], carte["n_anon"]) == (1, 2, 1)

