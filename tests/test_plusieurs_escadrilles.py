"""Ce que prouvent ces tests : les doublures en mémoire prouvent la LOGIQUE Python et le câblage des routes ;
les lectures SQL (`reserve_seule`, `deux_actives`, `_cases`, les droits sur un membre partagé, la descente de la
migration, `get_escadre`) ne se prouvent que sur une vraie base : `test_plusieurs_escadrilles_sur_postgresql`
(`RR_TEST_PG_URL`, sauté sans elle, comme la carte des droits).

Lot « Un membre peut appartenir à plusieurs escadrilles, et les escadrilles de réserve » (v1.3.0+5) :
un membre appartient à CHACUNE des escadrilles dont il porte le rôle Discord (une active au plus et
autant de réserves qu'on veut, signalé quand deux sont actives) ; un vol compte pour celles de ses
escadrilles qui déclarent son appareil, sinon pour son active, et une seule fois pour l'escadre ; une
escadrille de réserve n'envoie aucune relance et n'entre pas dans l'appel quand elle est seule.

Hors ligne -- ni base, ni réseau : des doublures en mémoire qui lisent les requêtes de l'application
(le patron de `test_escadrilles_amies.py`). Données fictives : `ALPHA-11`, `BRAVO-12`, `RESERVE-90`,
« Pilote A ». Aucun identifiant Discord réel : des identifiants fictifs de 18 chiffres.

1. `test_deux_roles_deux_appartenances` -- deux rôles : deux appartenances, une ligne de cache jointe ;
   un rôle perdu ne ferme que la sienne, sans réécrire le rang ni le début de l'autre ;
2. `test_index_une_ouverte_par_escadrille` -- l'index unique est par profil ET par escadrille ; la
   migration 0062 monte, et sa descente REFUSE tant qu'un profil porte plusieurs appartenances ;
3. `test_escadrilles_du_vol` -- la fonction pure : appareil déclaré par une, par deux, par aucune ;
4. `test_deux_actives_signalees` -- `GET /command/members` dit `deux_actives` de qui porte deux actives ;
5. `test_bilan_escadre_un_vol_une_fois` -- un vol compte pour chaque escadrille qui déclare son type,
   l'escadre l'ayant déjà une fois dans son activité propre ;
6. `test_droits_chef_membre_partage` -- le chef de chaque escadrille d'un membre le gère, pas un chef
   d'une autre ; l'administrateur toujours ;
7. `test_reserve_seule_ni_relance_ni_appel` -- ni candidat aux relances ni case à l'appel ;
8. `test_reserve_et_amie_refus_422` -- la marque « réserve » ne se pose pas avec « amie » ;
9. `test_reserve_admin_seul` -- la marque « réserve » est réservée à l'administrateur ;
10. `test_dossier_liste_escadrilles` -- la fiche porte la liste `squadrons` (l'active d'abord) ;
11. `test_chef_de_deux_escadrilles_ecran_droits` -- l'écran Droits d'un chef de deux escadrilles ne
    lève plus `MultipleResultsFound` ;
12. `test_chef_de_deux_escadrilles_depots` -- le dépôt « prévenir » d'un membre de deux escadrilles non plus.
"""
from __future__ import annotations

import asyncio
import importlib.util
import re
import sys
from datetime import date, datetime, timezone
from pathlib import Path
from types import SimpleNamespace as NS

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest
from fastapi import HTTPException
from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import CreateIndex

import app.appel as appel
import app.command.api as command_api
import app.debrief.api as debrief_api
import app.depots as depots
import app.relances as relances
from app import auth, capabilities, effectif, squadron
from app.models import Profile, Squadron, SquadronMembership
from test_escadrilles_amies import R_ALPHA, _centre, _compile, _Mem, _Res
from test_planif_prive import ADMIN, _admins

# Des identifiants fictifs de 18 chiffres.
R_BRAVO = "700000000000000701"
R_RESERVE = "700000000000000702"
PILOTE_A = 700000000000000801   # « Pilote A », membre de deux escadrilles


# --- 1 : la synchro des appartenances ----------------------------------------------------------


class _Sync:
    """Une base qui sait ce que `sync_squadron_membership` lui demande : les escadrilles résolues
    (les ids sont posés par le test), les appartenances, le profil."""

    def __init__(self, escadrilles: dict[int, str]):
        self.escadrilles = {i: NS(id=i, designation=d) for i, d in escadrilles.items()}
        self.memberships: list[SquadronMembership] = []
        self.profil = Profile(id=PILOTE_A, username="Pilote A", squadron="Free Agent", roles_snapshot=[])

    async def execute(self, stmt):
        noms = [d["name"] for d in stmt.column_descriptions]
        if noms == ["SquadronMembership"]:
            return _Res(m for m in self.memberships if m.ended_at is None)
        if noms == ["role"]:   # le rang d'une appartenance close de la même escadrille
            return _Res([])
        raise AssertionError(f"requête inattendue : {noms}")

    async def get(self, modele, cle):
        return self.profil if modele is Profile else self.escadrilles[cle]

    def add(self, objet):
        self.memberships.append(objet)

    async def flush(self):
        return None

    async def commit(self):
        return None


def test_deux_roles_deux_appartenances(monkeypatch):
    base = _Sync({1: "ALPHA-11", 2: "BRAVO-12"})
    ids: list[int] = []

    async def resolues(db, roles):
        return list(ids)

    async def pas_d_amie(*a, **kw):
        return None

    monkeypatch.setattr(squadron, "_resolve_squadron_ids", resolues)
    monkeypatch.setattr(squadron, "_amie_hors_escadre", pas_d_amie)

    # Deux rôles : deux appartenances ouvertes, le cache dit les deux (ordre des ids).
    ids[:] = [1, 2]
    nom = asyncio.run(squadron.sync_squadron_membership(base, PILOTE_A, {"x"}))
    assert nom == "ALPHA-11 · BRAVO-12" == base.profil.squadron
    assert sorted(m.squadron_id for m in base.memberships if m.ended_at is None) == [1, 2]

    # Le chef d'ALPHA-11 est promu ; BRAVO-12 perd son rôle : seule cette appartenance se ferme.
    alpha = next(m for m in base.memberships if m.squadron_id == 1)
    alpha.role = "leader"
    debut = alpha.started_at
    ids[:] = [1]
    nom = asyncio.run(squadron.sync_squadron_membership(base, PILOTE_A, {"x"}))
    assert nom == "ALPHA-11"
    bravo = next(m for m in base.memberships if m.squadron_id == 2)
    assert bravo.ended_at is not None and alpha.ended_at is None
    assert alpha.role == "leader" and alpha.started_at == debut   # ni le rang ni le début réécrits
    assert len(base.memberships) == 2                              # rien de rouvert

    # Plus aucun rôle : Free Agent, toutes closes, l'historique reste.
    ids[:] = []
    nom = asyncio.run(squadron.sync_squadron_membership(base, PILOTE_A, set()))
    assert nom == "Free Agent" and all(m.ended_at is not None for m in base.memberships)
    assert squadron.joindre_escadrilles(["ALPHA-11", "BRAVO-12"]) == "ALPHA-11 · BRAVO-12"
    assert squadron.joindre_escadrilles([]) is None


# --- 2 : l'index et la migration ---------------------------------------------------------------


def _migration():
    chemin = Path(__file__).resolve().parent.parent / "alembic" / "versions" / "0062_plusieurs_escadrilles.py"
    spec = importlib.util.spec_from_file_location("migration_0062", chemin)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class _Op:
    """Un `alembic.op` qui note ce qu'on lui demande ; `doubles` : ce que la lecture des profils à
    plusieurs appartenances rend."""

    def __init__(self, doubles):
        self.appels: list[tuple] = []
        self._doubles = doubles

    def get_bind(self):
        return NS(execute=lambda *_a, **_k: NS(all=lambda: self._doubles))

    def __getattr__(self, nom):
        def noter(*a, **kw):
            self.appels.append((nom, a, kw))
        return noter


def test_index_une_ouverte_par_escadrille():
    table = SquadronMembership.__table__
    index = {i.name: i for i in table.indexes}
    assert "ux_squadron_membership_open_per_profile" not in index
    nouveau = index["ux_squadron_membership_open_per_profile_squadron"]
    assert nouveau.unique and [c.name for c in nouveau.columns] == ["profile_id", "squadron_id"]
    assert "WHERE ended_at IS NULL" in str(CreateIndex(nouveau).compile(dialect=postgresql.dialect()))
    colonne = Squadron.__table__.c.reserve
    assert colonne.nullable is False and "false" in str(colonne.server_default.arg).lower()

    migration = _migration()
    assert (migration.revision, migration.down_revision) == ("0062", "0061")

    # La montée : l'index d'avant part, le nouveau vient, la colonne s'ajoute.
    op = _Op([])
    migration.op = op
    migration.upgrade()
    assert [a[0] for a in op.appels] == ["drop_index", "create_index", "add_column"]
    assert op.appels[0][1][0] == "ux_squadron_membership_open_per_profile"
    assert op.appels[1][1][:3] == ("ux_squadron_membership_open_per_profile_squadron", "squadron_membership", ["profile_id", "squadron_id"])

    # La descente propre remet l'index d'origine ; elle REFUSE (message clair) quand un profil porte
    # deux appartenances ouvertes, sans rien toucher.
    op = _Op([])
    migration.op = op
    migration.downgrade()
    assert [a[0] for a in op.appels] == ["drop_column", "drop_index", "create_index"]
    assert op.appels[2][1][0] == "ux_squadron_membership_open_per_profile"
    op = _Op([(PILOTE_A, 2)])
    migration.op = op
    with pytest.raises(RuntimeError, match="Descente refusée"):
        migration.downgrade()
    assert op.appels == []


# --- 3 : la fonction pure `escadrilles_du_vol` -------------------------------------------------


def test_escadrilles_du_vol():
    f = debrief_api.escadrilles_du_vol
    appareils = {1: ["Mi-24P"], 2: ["Mi-24P", "Mi-8MTV2"], 3: ["Ka-50"], 90: ["Mi-24P"]}
    # Une seule active : elle, quel que soit l'appareil (comme avant).
    assert f([1], "Mi-8MTV2", appareils, set()) == [1]
    assert f([3], "Mi-24P", appareils, set()) == [3]
    # Le type est déclaré par une des deux : celle-là seule.
    assert f([1, 3], "Ka-50", appareils, set()) == [3]
    # Déclaré par les deux : les deux, par id.
    assert f([1, 2], "Mi-24P", appareils, set()) == [1, 2]
    # Déclaré par aucune : la principale, son unique active (la réserve n'est jamais principale).
    assert f([1, 90], "Mi-8MTV2", appareils, {90}) == [1]
    # Une réserve qui déclare le type compte aussi, après l'active.
    assert f([1, 90], "Mi-24P", appareils, {90}) == [1, 90]
    # Pas de principale : réserve seule, deux actives, Free Agent.
    assert f([90], "Mi-8MTV2", appareils, {90}) == []
    assert f([1, 3], "Mi-8MTV2", appareils, set()) == []
    assert f([], "Mi-24P", appareils, set()) == []
    # Le type se compare sans casse, et le Free Agent ne compte pour personne.
    assert f([1, 3], "mi-24p", appareils, set()) == [1]
    assert f([1, 2], None, appareils, set()) == []
    # C2 : le code du Centre n'est pas le type DCS -- `F-16C` (Centre) se joue `F-16C_50` (DCS), par la table de `wing_config`.
    assert f([1, 3], "F-16C_50", {1: ["Mi-24P"], 3: ["F-16C"]}, set()) == [3]
    assert f([1, 3], "F-16C", {1: ["Mi-24P"], 3: ["F-16C"]}, set()) == []   # le code du Centre n'est pas un type DCS


# --- 3 bis : les relances et l'appel (doublures) -----------------------------------------------


def test_relances_texte_et_passe(monkeypatch):
    """Prouve : `texte_mp` compte « … et N autres » par pilote distinct, `passe` envoie UN MP et note UNE ligne par pilote,
    même sous deux escadrilles. (Les lectures SQL de `_candidats` sont dans le volet PostgreSQL.)"""
    from app.relances import Retard

    def r(i, nom, esc):
        return Retard(id=i, nom=nom, escadrille=esc, derniere=None)

    retards = [r(1, "Pilote A", "ALPHA-11"), r(2, "Pilote X", "ALPHA-11"), r(1, "Pilote A", "BRAVO-12"), r(3, "Pilote Y", "BRAVO-12")]
    noms = {"Pilote A": 1, "Pilote X": 2, "Pilote Y": 3}
    complet = relances.texte_mp(retards, set())
    vus_n = set()
    for limite in range(len(complet), 250, -1):
        monkeypatch.setattr(relances, "MP_MAX", limite)
        texte = relances.texte_mp(retards, set())
        montres = {i for nom, i in noms.items() if f"- {nom} —" in texte}
        m = re.search(r"et (\d+) autres", texte)
        attendu = len({1, 2, 3} - montres)
        assert (int(m.group(1)) if m else 0) == attendu, (limite, texte)
        vus_n.add(attendu)
    assert 1 in vus_n   # le cas où un pilote déjà nommé reparaît sous la seconde escadrille sans compter

    # `passe` : un destinataire, un pilote de deux escadrilles en retard -> un MP, une ligne d'envoi.
    class _Db:
        def __init__(self):
            self.ajouts = []
            self.commits = 0

        def add(self, objet):
            self.ajouts.append(objet)

        async def commit(self):
            self.commits += 1

    class _Session:
        def __init__(self, db):
            self.db = db

        async def __aenter__(self):
            return self.db

        async def __aexit__(self, *a):
            return False

    db, mps = _Db(), []

    async def les_retards(_db):
        return [r(1, "Pilote A", "ALPHA-11"), r(1, "Pilote A", "BRAVO-12")]

    async def aucun_envoi(_db):
        return []

    async def un_destinataire(_db):
        return [(900, "Chef")]

    async def envoyer(dest, texte):
        mps.append((dest, texte))
        return "envoye"

    monkeypatch.setattr(relances.settings, "DISCORD_BOT_TOKEN", "jeton-fictif")
    monkeypatch.setattr(relances, "AsyncSessionLocal", lambda: _Session(db))
    monkeypatch.setattr(relances, "retards_du_jour", les_retards)
    monkeypatch.setattr(relances, "_envois", aucun_envoi)
    monkeypatch.setattr(relances, "destinataires", un_destinataire)
    monkeypatch.setattr(relances, "envoyer_mp", envoyer)
    bilan = asyncio.run(relances.passe())
    assert bilan["envoye"] == 1 and len(mps) == 1
    assert [(e.destinataire_id, e.pilote_id, e.statut) for e in db.ajouts] == [(900, 1, "envoye")]


def test_appel_reserve_seule_lue_et_appliquee(monkeypatch):
    """Prouve : un membre réserve seule est LU et reçoit ses rôles (`appliquer_roles`), n'est pas un entrant, et n'entre
    pas dans `cr["lus"]` ni dans les mouvements. (La lecture SQL de `reserve_seule` est dans le volet PostgreSQL.)"""
    class _Session:
        async def __aenter__(self):
            return object()

        async def __aexit__(self, *a):
            return False

    avant = {1: "ALPHA-11"}
    lus_demandes, appliques, entrants_vus = [], [], []

    async def cases(db):
        return dict(avant), {1: "Pilote A", 2: "Pilote R"}

    async def reserve(db):
        return {2}

    async def collecter(pids, lire):
        lus_demandes.extend(pids)
        return {1: {"R1"}, 2: {"R2"}}

    async def vide(db=None):
        return set()

    async def entrants(db, connus, lus, porte, ouvert):
        entrants_vus.append((dict(connus), dict(lus)))
        return [], None

    async def appliquer(db, pid, roles, peut):
        appliques.append(pid)
        return "x"

    monkeypatch.setattr(appel.settings, "DISCORD_BOT_TOKEN", "jeton-fictif")
    monkeypatch.setattr(appel, "AsyncSessionLocal", lambda: _Session())
    monkeypatch.setattr(appel, "_cases", cases)
    monkeypatch.setattr(effectif, "reserve_seule", reserve)
    monkeypatch.setattr(appel, "collecter", collecter)
    monkeypatch.setattr(appel, "_app_access_role_ids", vide)
    monkeypatch.setattr(appel, "_amis_role_ids", vide)
    monkeypatch.setattr(appel, "_roles_amies", vide)
    monkeypatch.setattr(effectif, "sans_role_jamais_venus", vide)   # lot « rr-acces-premiere-connexion »

    async def eteinte(db):
        return False

    monkeypatch.setattr(appel, "acces_serveur_ouvert", eteinte)
    monkeypatch.setattr(appel, "_entrants", entrants)
    monkeypatch.setattr(appel, "appliquer_roles", appliquer)
    cr = asyncio.run(appel._appel("test"))
    assert lus_demandes == [1, 2]              # lu
    assert sorted(appliques) == [1, 2]         # ses rôles appliqués
    assert 2 in entrants_vus[0][0] and 2 not in avant   # connu, donc jamais entrant
    assert cr["lus"] == 1                      # aucun compte de l'appel
    assert not (cr["sortent"] or cr["bougent"] or cr["reviennent"] or cr["arrivent"])


# --- 4 : deux actives signalées ----------------------------------------------------------------


class _Multi(_Mem):
    """`_Mem` + les deux lectures groupées du lot (`deux_actives`, `reserve_seule`), calculées sur les
    appartenances de la base en mémoire."""

    async def execute(self, stmt):
        noms = [d["name"] for d in stmt.column_descriptions]
        sql, _params = _compile(stmt)
        if noms == ["profile_id"] and "GROUP BY" in sql:
            par: dict[int, list[Squadron]] = {}
            for m in self.memberships:
                if m.ended_at is None:
                    par.setdefault(m.profile_id, []).append(self.squadrons[m.squadron_id])
            if "bool_and" in sql:
                return _Res(
                    pid for pid, sqs in par.items() if all(s.status == "actif" and getattr(s, "reserve", False) for s in sqs)
                )
            return _Res(
                pid for pid, sqs in par.items()
                if len([s for s in sqs if s.status == "actif" and not getattr(s, "reserve", False)]) >= 2
            )
        return await super().execute(stmt)


def _base_multi():
    base = _Multi()
    base.escadrille(1, "ALPHA-11", R_ALPHA)
    base.escadrille(2, "BRAVO-12", R_BRAVO)
    base.escadrille(3, "RESERVE-90", R_RESERVE)
    base.squadrons[3].reserve = True
    base.profil(PILOTE_A, "Pilote A", escadrille="ALPHA-11 · BRAVO-12", roles=[R_ALPHA, R_BRAVO])
    base.membre(PILOTE_A, 1)
    base.membre(PILOTE_A, 2)
    base.profil(802, "Pilote B", escadrille="ALPHA-11", roles=[R_ALPHA])
    base.membre(802, 1)
    base.profil(803, "Pilote C", escadrille="ALPHA-11 · RESERVE-90", roles=[R_ALPHA, R_RESERVE])
    base.membre(803, 1)
    base.membre(803, 3)
    base.profil(804, "Pilote D", escadrille="RESERVE-90", roles=[R_RESERVE])
    base.membre(804, 3)
    base.instantane()
    return base


def test_deux_actives_signalees(monkeypatch):
    _admins(monkeypatch)

    async def personne(db):
        return set()

    monkeypatch.setattr(effectif, "hors_effectif", personne)
    base = _base_multi()
    assert asyncio.run(effectif.deux_actives(base)) == {PILOTE_A}   # une réserve n'est pas une deuxième active
    assert asyncio.run(effectif.reserve_seule(base)) == {804}
    membres = asyncio.run(command_api.list_command_members(base))["members"]
    drapeaux = {m["id"]: m["deux_actives"] for m in membres}
    assert drapeaux[str(PILOTE_A)] is True
    assert [i for i, v in drapeaux.items() if v] == [str(PILOTE_A)]


# --- 5 : le bilan de l'escadre -----------------------------------------------------------------


def _m(pid, sq, debut, fin=None):
    return NS(profile_id=pid, squadron_id=sq, started_at=datetime(*debut, tzinfo=timezone.utc),
              ended_at=datetime(*fin, tzinfo=timezone.utc) if fin else None)


def _v(pid, session, t, ac="Mi-24P"):
    return NS(pilote_profile_id=pid, session_id=session, t_start=0, t_end=t, coalition="2", object_id=None,
              aircraft_type=ac, stats={"kills": []})


def test_bilan_escadre_un_vol_une_fois():
    appartenances = {PILOTE_A: [_m(PILOTE_A, 1, (2026, 7, 6)), _m(PILOTE_A, 2, (2026, 7, 6)), _m(PILOTE_A, 3, (2026, 7, 6))]}
    appareils = {1: ["Mi-24P"], 2: ["Mi-24P"], 3: ["Mi-8MTV2"]}
    vol = _v(PILOTE_A, "s1", 3600)
    jour = date(2026, 7, 20)
    unites = debrief_api._unites_au_jour_du_vol([(vol, jour)], appartenances, {}, appareils, {3})
    # Le vol compte pour chacune des deux escadrilles qui déclarent le Mi-24P, pas pour la réserve.
    assert set(unites) == {1, 2}
    assert unites[1]["activite"]["sorties"] == unites[2]["activite"]["sorties"] == 1
    assert unites[1]["activite"]["heures"] == unites[2]["activite"]["heures"] == 1.0
    # L'escadre, elle, le compte une seule fois : ses heures viennent des vols, pas de la somme des unités.
    secondes, _nuit = debrief_api._heures_de_mission([vol])
    assert secondes / 3600 == 1.0
    # Un appareil qu'aucune ne déclare : l'unique active, la réserve ne reçoit rien.
    sans = debrief_api._unites_au_jour_du_vol([(_v(PILOTE_A, "s2", 1800, "Ka-50"), jour)],
                                                {PILOTE_A: appartenances[PILOTE_A][:1] + appartenances[PILOTE_A][2:]},
                                                {}, appareils, {3})
    assert set(sans) == {1}
    # Un changement d'escadrille (la première close quand la seconde commence) ne se double pas.
    succession = {PILOTE_A: [_m(PILOTE_A, 1, (2026, 1, 1), (2026, 7, 1)), _m(PILOTE_A, 2, (2026, 7, 1))]}
    assert debrief_api._escadrilles_au_jour(succession, PILOTE_A, date(2026, 7, 1)) == [2]
    assert debrief_api._escadrilles_au_jour(succession, PILOTE_A, date(2026, 6, 30)) == [1]


# --- 6 : les droits d'un chef sur un membre partagé --------------------------------------------


class _Appartenances:
    """Une base qui répond à `can_admin_squadron` : le rang ouvert de (profil, escadrille)."""

    def __init__(self, lignes):
        self.lignes = lignes   # {(profile_id, squadron_id): role}

    async def execute(self, stmt):
        _sql, params = _compile(stmt)
        profil = next(v for k, v in params.items() if k.startswith("profile_id"))
        escadrille = next(v for k, v in params.items() if k.startswith("squadron_id"))
        role = self.lignes.get((profil, escadrille))
        return _Res([role] if role else [])


def test_droits_chef_membre_partage(monkeypatch):
    _admins(monkeypatch)
    # Pilote A est membre d'ALPHA-11 (1) et de BRAVO-12 (2) ; le chef C ne dirige que l'escadrille 3.
    base = _Appartenances({
        (PILOTE_A, 1): "member", (PILOTE_A, 2): "member",
        (901, 1): "leader", (902, 2): "deputy", (903, 3): "leader",
    })

    def peut(user, escadrille):
        return asyncio.run(capabilities.can_admin_squadron(base, user, escadrille))

    chef_a, adjoint_b, chef_c = {"id": "901", "roles": []}, {"id": "902", "roles": []}, {"id": "903", "roles": []}
    # Le membre est géré depuis CHACUNE de ses escadrilles : le chef d'ALPHA-11 et l'adjoint de BRAVO-12.
    assert peut(chef_a, 1) is True and peut(adjoint_b, 2) is True
    # Un chef d'une escadrille qui n'est pas la sienne n'a aucun droit sur les siens.
    assert peut(chef_c, 1) is False and peut(chef_c, 2) is False
    assert peut(chef_a, 2) is False and peut(adjoint_b, 1) is False
    # L'administrateur : toujours.
    assert peut(ADMIN, 1) is True and peut(ADMIN, 2) is True and peut(ADMIN, 3) is True


# --- 7 : la réserve seule, ni relance ni appel -------------------------------------------------


class _Lignes:
    def __init__(self, lignes):
        self._l = list(lignes)

    def all(self):
        return self._l

    def scalars(self):
        return _Res(self._l)


def test_reserve_seule_ni_relance_ni_appel(monkeypatch):
    base = _base_multi()
    profils = list(base.profiles.values())
    reserve = {804}

    async def personne(db):
        return set()

    async def reserve_seule(db):
        return set(reserve)

    monkeypatch.setattr(effectif, "hors_effectif", personne)
    monkeypatch.setattr(effectif, "reserve_seule", reserve_seule)

    # Les relances : Pilote A est candidat sous ses DEUX escadrilles, Pilote C sous les siennes (la réserve
    # comprise), Pilote D -- réserve seule -- n'est jamais candidat.
    depart = datetime(2026, 1, 1, tzinfo=timezone.utc)
    lignes = [
        (base.profiles[PILOTE_A], "ALPHA-11", depart), (base.profiles[PILOTE_A], "BRAVO-12", depart),
        (base.profiles[802], "ALPHA-11", depart),
        (base.profiles[803], "ALPHA-11", depart), (base.profiles[803], "RESERVE-90", depart),
        (base.profiles[804], "RESERVE-90", depart),
    ]

    class _Db:
        def __init__(self):
            self.n = 0

        async def execute(self, stmt):
            self.n += 1
            return _Lignes(lignes if self.n == 1 else [])

    async def regex(db):
        return re.compile(r"(?!x)x")

    monkeypatch.setattr(relances, "_build_name_strip_regex", regex)
    candidats = asyncio.run(relances._candidats(_Db(), date(2026, 6, 1)))
    assert 804 not in {c.id for c in candidats}
    assert sorted((c.id, c.escadrille) for c in candidats if c.id == PILOTE_A) == [(PILOTE_A, "ALPHA-11"), (PILOTE_A, "BRAVO-12")]
    assert len(candidats) == 5

    # L'appel : la case d'un membre de deux escadrilles non réserve les joint (ordre des ids), celle d'une
    # réserve n'y compte pas, et la réserve seule n'a pas de case.
    class _DbAppel:
        async def execute(self, stmt):
            sql, _p = _compile(stmt)
            if "FROM squadron_membership" in sql:
                return _Lignes([(PILOTE_A, "ALPHA-11"), (PILOTE_A, "BRAVO-12"), (802, "ALPHA-11"), (803, "ALPHA-11")])
            if "FROM profiles" in sql:
                return _Lignes(profils)
            return _Lignes([])

    cases, noms = asyncio.run(appel._cases(_DbAppel()))
    assert cases[PILOTE_A] == "ALPHA-11 · BRAVO-12"
    assert cases[803] == "ALPHA-11"
    assert 804 not in cases and 804 not in noms


# --- 8, 9 : la marque « réserve » --------------------------------------------------------------


def _modifier(base, id_, user, **corps):
    return asyncio.run(command_api.update_squadron(
        id_, command_api.SquadronUpdatePayload(**corps), retirer_amis=False, confirmer_membres=False,
        user=user, db=base))


def test_reserve_et_amie_refus_422(monkeypatch):
    _centre(monkeypatch)
    base = _base_multi()
    with pytest.raises(HTTPException) as e:
        asyncio.run(command_api.create_squadron(
            command_api.SquadronCreatePayload(designation="NOUVELLE-1", reserve=True, amie=True), user=ADMIN, db=base))
    assert e.value.status_code == 422
    # Sur une escadrille existante : la même règle, et la base n'a rien reçu.
    with pytest.raises(HTTPException) as e:
        _modifier(base, 1, ADMIN, reserve=True, amie=True)
    assert e.value.status_code == 422
    assert not getattr(base.squadrons[1], "reserve", False)


def test_reserve_admin_seul(monkeypatch):
    _centre(monkeypatch)
    base = _base_multi()
    chef = {"id": "901", "roles": []}

    async def toujours(db, user, squadron_id):
        return True   # un chef de l'escadrille : il peut la modifier, pas la marquer

    monkeypatch.setattr(command_api, "can_admin_squadron", toujours)
    with pytest.raises(HTTPException) as e:
        _modifier(base, 1, chef, reserve=True)
    assert e.value.status_code == 403
    assert not getattr(base.squadrons[1], "reserve", False)
    with pytest.raises(HTTPException) as e:
        asyncio.run(command_api.create_squadron(
            command_api.SquadronCreatePayload(designation="NOUVELLE-1", reserve=True), user=chef, db=base))
    assert e.value.status_code == 403
    # L'administrateur la pose, et la retire.
    _modifier(base, 1, ADMIN, reserve=True)
    assert base.squadrons[1].reserve is True
    _modifier(base, 1, ADMIN, reserve=False)
    assert base.squadrons[1].reserve is False


# --- 10 : la fiche du Dossier ------------------------------------------------------------------


def test_dossier_liste_escadrilles():
    alpha = NS(id=1, designation="ALPHA-11", callsign=None, crest_sha="aa", status="actif", reserve=False)
    bravo = NS(id=2, designation="BRAVO-12", callsign=None, crest_sha=None, status="actif", reserve=False)
    reserve = NS(id=3, designation="RESERVE-90", callsign=None, crest_sha="rr", status="actif", reserve=True)
    profil = NS(id=PILOTE_A, global_name="Pilote A", username="a", avatar_hash=None, cartes_dcs=None,
                created_at=datetime(2026, 1, 1, tzinfo=timezone.utc), archived_at=None, squadron="ALPHA-11 · BRAVO-12",
                last_login_at=None, locale="fr", cartes_dcs_le=None)

    class _Db:
        async def get(self, modele, cle):
            return profil

        async def execute(self, stmt):
            sql, _p = _compile(stmt)
            if "FROM squadron " in sql:
                return _Res([alpha, bravo, reserve])
            return _Res([])

    resultat = asyncio.run(debrief_api._fiche_publique(_Db(), PILOTE_A))
    fiche = resultat[0]
    assert "squadron" not in fiche
    assert [(s["id"], s["designation"]) for s in fiche["squadrons"]] == [(1, "ALPHA-11"), (2, "BRAVO-12"), (3, "RESERVE-90")]
    assert fiche["squadrons"][0]["crest_sha"] == "aa"


# --- 11 : un chef de deux escadrilles ----------------------------------------------------------


def test_chef_de_deux_escadrilles_ecran_droits(monkeypatch):
    # L'écran Droits d'un chef de deux escadrilles : la lecture ne lève plus `MultipleResultsFound`.
    _admins(monkeypatch)

    class _Db:
        async def execute(self, stmt):
            sql, _p = _compile(stmt)
            if "ORDER BY squadron_membership.squadron_id" in sql:   # les escadrilles qu'il dirige
                return _Res([1, 2])
            if "FROM squadron_membership JOIN squadron" in sql and "squadron_membership.role" in sql and "squadron.status" in sql:
                return _Res([("leader", None, "actif", 1), ("leader", None, "actif", 2)])
            return _Res([])

    async def aucun(db):
        return set()

    monkeypatch.setattr(command_api, "_app_access_role_ids", lambda db: aucun(db))
    droits = asyncio.run(command_api.get_rights({"id": "901", "roles": []}, _Db()))
    assert droits["you"]["leads_squadron_ids"] == [1, 2]
    assert droits["you"]["deputy_squadron_id"] is None



def test_chef_de_deux_escadrilles_depots(monkeypatch):
    # Le dépôt « prévenir » d'un membre de deux escadrilles : le rôle est le premier que Discord offre,
    # l'active d'abord (aucune lecture à résultat unique).
    _admins(monkeypatch)
    monkeypatch.setattr(auth, "_acces_serveur_cache", False)   # l'ouverture à tout le serveur éteinte

    class _DbDepot:
        async def execute(self, stmt):
            return _Res([R_BRAVO, R_ALPHA])   # réserve en dernier, l'ordre est celui de la requête

    depot = NS(id="d", event_id="e", occ_date=date(2026, 7, 20), profile_id=PILOTE_A, kind="travail")

    async def deposant(db, user, depot_id):
        return depot, NS(), None

    async def choix(profile_id, kind, restreint):
        assert restreint is False
        return {"salons": [{"id": "s1"}], "roles": [{"id": R_ALPHA}, {"id": R_RESERVE}]}

    monkeypatch.setattr(depots, "_exiger_deposant", deposant)
    monkeypatch.setattr(depots, "_exiger_postable", lambda d: None)
    monkeypatch.setattr(depots, "_bot_prevu", lambda: None)
    monkeypatch.setattr(depots, "_choix_ou_502", choix)
    import app.discord_rsvp as discord_rsvp
    monkeypatch.setattr(discord_rsvp, "salon_voulu", lambda event: None)
    proposition = asyncio.run(depots.choix_prevenir(depot_id="d", user={"id": str(PILOTE_A)}, db=_DbDepot()))
    assert proposition["role"] == R_ALPHA   # le premier rôle du déposant que Discord offre


# --- 13 : le volet PostgreSQL ------------------------------------------------------------------

_ADM = 100000000000000001
_PILOTE_ROLE = "111111111111111111"
_CHEF_ROLE = "810000000000000005"
_P, _Q, _S, _F, _G = 600000000000000101, 600000000000000102, 600000000000000103, 600000000000000104, 600000000000000105
_CHEF_A, _CHEF_B, _CHEF_C = 600000000000000111, 600000000000000112, 600000000000000113


def _cookie_pg(pid: int, secret: str) -> str:
    import base64
    import json
    from datetime import timedelta

    from itsdangerous import TimestampSigner

    exp = (datetime.now(timezone.utc) + timedelta(days=5)).isoformat()
    session = {"id": str(pid), "name": "t", "roles": [], "lang": "fr", "avatar": None, "squadron": None, "exp": exp}
    return TimestampSigner(secret).sign(base64.b64encode(json.dumps(session).encode())).decode()


def test_plusieurs_escadrilles_sur_postgresql(monkeypatch, tmp_path):
    """Sur une vraie base migrée à 0062, avec de vraies lignes : le SQL de `reserve_seule` et `deux_actives`, `appel._cases`,
    l'index (une ouverte par profil ET par escadrille), un geste réel du Centre sur un membre partagé (le chef de chaque
    escadrille passe, un chef d'une autre est refusé, l'administrateur passe), `get_escadre` (un vol compté pour chaque
    escadrille déclarante, une fois pour l'escadre), puis la descente de 0062 refusée, acceptée, et la remontée.
    Sauté sans `RR_TEST_PG_URL` : il se joue au banc, comme la carte des droits."""
    import json
    import os
    import subprocess

    url = os.environ.get("RR_TEST_PG_URL")
    if not url:
        pytest.skip("RR_TEST_PG_URL absent : le volet PostgreSQL du lot se joue au rapport")

    import asyncpg
    from sqlalchemy.ext.asyncio import create_async_engine
    from sqlalchemy.pool import NullPool
    from starlette.testclient import TestClient

    import app.auth as auth
    import app.db as appdb
    from app.config import settings
    from app.main import app as application
    from test_droits_routes import RACINE, _dsn_asyncpg, _exiger_base_vide

    boucle = asyncio.new_event_loop()
    moteur = None
    ancien_lien = appdb.AsyncSessionLocal.kw["bind"]
    env = {**os.environ, "DATABASE_URL": url, "PYTHONDONTWRITEBYTECODE": "1"}

    def alembic(*args):
        return subprocess.run([sys.executable, "-B", "-m", "alembic", *args], cwd=RACINE, env=env,
                              capture_output=True, text=True, timeout=110)

    async def sql(requete, *args, un=False):
        c = await asyncpg.connect(_dsn_asyncpg(url))
        try:
            return await (c.fetchval if un else c.fetch)(requete, *args)
        finally:
            await c.close()

    def run(coro):
        return boucle.run_until_complete(coro)

    try:
        run(_exiger_base_vide(url))
        assert alembic("upgrade", "head").returncode == 0
        # --- le semis : quatre escadrilles (A, B actives ; C ; R de réserve), des profils, des appartenances ---
        wing = run(sql("SELECT id FROM wing ORDER BY id LIMIT 1", un=True))
        ids = {}
        for cle, desig, aero, reserve in (("A", "ALPHA-11", ["Mi-24P"], False), ("B", "BRAVO-12", ["Mi-24P"], False),
                                          ("C", "CHARLIE-33", ["Ka-50"], False), ("R", "RESERVE-90", ["Mi-8MTV2"], True)):
            ids[cle] = run(sql("INSERT INTO squadron(designation, status, wing_id, aircraft, reserve) "
                               "VALUES($1, 'actif', $2, $3::jsonb, $4) RETURNING id", desig, wing, json.dumps(aero), reserve, un=True))
        profils = [(_ADM, "adm", [_PILOTE_ROLE]), (_P, "Pilote A", [_PILOTE_ROLE]), (_Q, "Pilote Q", [_PILOTE_ROLE]),
                   (_S, "Pilote S", [_PILOTE_ROLE]), (_F, "Pilote F", []), (_G, "Pilote G", [_PILOTE_ROLE]),
                   (_CHEF_A, "Chef A", [_PILOTE_ROLE, _CHEF_ROLE]), (_CHEF_B, "Chef B", [_PILOTE_ROLE, _CHEF_ROLE]),
                   (_CHEF_C, "Chef C", [_PILOTE_ROLE, _CHEF_ROLE])]
        for pid, nom, roles in profils:
            run(sql("INSERT INTO profiles(id, username, global_name, locale, tz, roles_snapshot) "
                    "VALUES($1, $2, $2, 'fr', 'Europe/Paris', $3::jsonb)", pid, nom, json.dumps(roles)))
        for role, cap in ((_PILOTE_ROLE, "app.access"), (_CHEF_ROLE, "command.access")):
            run(sql("INSERT INTO role_capabilities(role_id, capability) VALUES($1, $2)", role, cap))

        async def membre(pid, cle, role="member", close=False):
            await sql("INSERT INTO squadron_membership(id, profile_id, squadron_id, started_at, ended_at, role) "
                      "VALUES(gen_random_uuid(), $1, $2, '2026-01-01', $3, $4)", pid, ids[cle],
                      datetime(2026, 6, 1, tzinfo=timezone.utc) if close else None, role)

        for pid, cle, role, close in ((_P, "A", "member", False), (_P, "B", "member", False),   # deux actives
                                      (_Q, "R", "member", False),                               # réserve seule
                                      (_S, "A", "member", False), (_S, "R", "member", False),   # active + réserve
                                      (_G, "A", "member", True),                                # appartenance close
                                      (_CHEF_A, "A", "leader", False), (_CHEF_B, "B", "leader", False),
                                      (_CHEF_C, "C", "leader", False)):
            run(membre(pid, cle, role, close))                                                  # (_F : Free Agent)

        # --- l'index : une ouverte par profil ET par escadrille ---
        with pytest.raises(asyncpg.UniqueViolationError):
            run(membre(_P, "A"))                                      # la MÊME escadrille : refusé
        run(membre(_P, "C"))                                          # une AUTRE escadrille : accepté
        run(sql("DELETE FROM squadron_membership WHERE profile_id=$1 AND squadron_id=$2", _P, ids["C"]))

        # --- l'application sur cette base ---
        moteur = create_async_engine(url, poolclass=NullPool)
        monkeypatch.setattr(appdb, "engine", moteur)
        appdb.AsyncSessionLocal.configure(bind=moteur)
        monkeypatch.setattr(settings, "ADMIN_IDS", str(_ADM))
        for nom in ("DEBRIEF_STORAGE_DIR", "CREST_STORAGE_DIR", "DEPOT_STORAGE_DIR", "BACKUP_DIR", "SUITES_DIR",
                    "TILES_DIR", "TILES_CACHE_DIR"):
            monkeypatch.setattr(settings, nom, str(tmp_path / nom))
        monkeypatch.setattr(settings, "DISCORD_BOT_TOKEN", None)
        auth.invalidate_app_access_cache()

        async def lire():
            async with appdb.AsyncSessionLocal() as db:
                return (await effectif.reserve_seule(db), await effectif.deux_actives(db), await appel._cases(db))

        reserve, deux, (cases, _noms) = run(lire())
        assert reserve == {_Q}                                         # active + réserve n'est pas « réserve seule »
        assert deux == {_P}                                            # une active, ou active + réserve : non
        assert cases[_P] == "ALPHA-11 · BRAVO-12"                      # la case jointe de deux actives
        assert cases[_S] == "ALPHA-11"                                 # la réserve ne compte pas dans la case
        assert _Q not in cases                                         # réserve seule : pas de case
        assert cases[_G] != "ALPHA-11"                                 # une appartenance close ne place personne

        # --- un geste réel sur un membre partagé : désigner P adjoint (P est dans A et B) ---
        client = TestClient(application, base_url="https://t", raise_server_exceptions=False, follow_redirects=False)
        secret = str(settings.SESSION_SECRET)

        def adjoint(acteur, cle):
            client.cookies.clear()
            return client.put(f"/api/command/squadrons/{ids[cle]}/deputy", json={"profile_id": str(_P)},
                              headers={"Cookie": f"session={_cookie_pg(acteur, secret)}"}).status_code

        assert adjoint(_CHEF_A, "A") == 200                            # le chef de A
        assert adjoint(_CHEF_B, "B") == 200                            # le chef de B (le membre y est aussi)
        assert adjoint(_CHEF_C, "A") == 403 and adjoint(_CHEF_C, "B") == 403     # le chef de C : aucun droit
        assert adjoint(_CHEF_A, "B") == 403                            # ni le chef de A sur B
        assert adjoint(_ADM, "A") == 200                               # l'administrateur

        # --- get_escadre : un vol du membre partagé, compté pour A et B (qui déclarent le Mi-24P), une fois pour l'escadre ---
        sess = run(sql("INSERT INTO debrief_session(id, title, acmi_present, mission_date) "
                       "VALUES(gen_random_uuid(), 'Session', false, '2026-12-05') RETURNING id", un=True))
        run(sql("INSERT INTO debrief_flight(id, session_id, object_id, aircraft_type, coalition, pilote_profile_id, "
                "identity_state, t_start, t_end, stats) VALUES(gen_random_uuid(), $1, '1', 'Mi-24P', '2', $2, 'nomme', 0, 3600, '{}'::jsonb)",
                sess, _P))
        run(sql("INSERT INTO debrief_event(id, session_id, type, t, initiator_object_id, seen_in, "
                "event_id_by_upload, linked_event_id_by_upload) "
                "VALUES(gen_random_uuid(), $1, 'shot', 10, '1', '[]'::jsonb, '{}'::jsonb, '{}'::jsonb)", sess))
        client.cookies.clear()
        rep = client.get("/api/debrief/escadre", headers={"Cookie": f"session={_cookie_pg(_ADM, secret)}"})
        assert rep.status_code == 200, rep.text
        corps = rep.json()
        par = {s["designation"]: s for s in corps["squadrons"]}
        assert par["ALPHA-11"]["activite"]["sorties"] == 1 and par["BRAVO-12"]["activite"]["sorties"] == 1
        assert par["CHARLIE-33"]["activite"]["sorties"] == 0 and par["RESERVE-90"]["activite"]["sorties"] == 0
        assert par["RESERVE-90"]["reserve"] is True
        assert corps["activity"]["missions"] == 1 and corps["activity"]["hours"] == 1.0   # l'escadre : une fois

        # --- la descente de 0062 : refusée avec deux ouvertes (rien ne bouge), acceptée une fois l'une close ---
        avant = run(sql("SELECT count(*) FROM squadron_membership", un=True))
        refus = alembic("downgrade", "0061")
        assert refus.returncode != 0 and "Descente refusée" in refus.stderr
        assert "0062" in alembic("current").stdout
        assert run(sql("SELECT count(*) FROM squadron_membership", un=True)) == avant
        run(sql("UPDATE squadron_membership SET ended_at=now() WHERE ended_at IS NULL AND profile_id = ANY($1::bigint[]) "
                "AND squadron_id <> (SELECT min(m2.squadron_id) FROM squadron_membership m2 "
                "WHERE m2.profile_id = squadron_membership.profile_id AND m2.ended_at IS NULL)", [_P, _S]))
        assert alembic("downgrade", "0061").returncode == 0
        assert alembic("upgrade", "head").returncode == 0
        assert "0062" in alembic("current").stdout
    finally:
        if moteur is not None:
            run(moteur.dispose())
            appdb.AsyncSessionLocal.configure(bind=ancien_lien)
        auth.invalidate_app_access_cache()
        boucle.close()
