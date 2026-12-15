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
"""
from __future__ import annotations

import sys
import uuid
from pathlib import Path

import pytest
from sqlalchemy.dialects import postgresql
from sqlalchemy.dialects.postgresql.dml import OnConflictDoUpdate
from sqlalchemy.sql.dml import Insert

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from app.debrief import engine
from app.debrief_models import DebriefFlight, DebriefSession, ProfileDcsAlias, ProfileDcsUcid
from app.models import Profile
from test_premiere_identification import _BaseLot
from test_rrlog_ucid import A, B, _Resultat, banc, client  # noqa: F401 -- `banc` et `client` sont des fixtures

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
    assert ap["compte"] == "aucun" and ap["nom_defait"] == NOM and ap["reste"] is False
    banc_gf.detacher()
    assert banc_gf.comptes()[0][:3] == (U1, A, "oublie")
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
                  "reste": False, "autres_missions": 0}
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
        "reste": False, "autres_missions": 1,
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
        "reste": True, "autres_missions": 0,
    }
    banc_gf.detacher()
    assert banc_gf.alias() == avant[0] and banc_gf.comptes() == avant[1]   # rien ne se défait
    assert banc_gf.rev(banc_gf.s2) == REV
