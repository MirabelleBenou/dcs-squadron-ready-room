"""Lot « rr-admin-hors-effectif », « rr-appel-apres-config », « rr-wing-id-prerempli » (R1 à R3), hors
ligne -- ni base, ni réseau : la base est un faux qui répond aux requêtes par leur table.

1. `test_est_hors_effectif` -- la table de vérité : administrateur ou non x escadrille ou non x rôle de
   la porte ou non (8 cas) ; un seul rend vrai.
2. `test_hors_effectif_lit_la_base` -- les profils non archivés que la règle retient, sur un faux ;
   sans administrateur, aucune requête.
3. `test_cases_de_l_appel` -- `appel._cases` range l'administrateur hors effectif en `HORS`, sans
   l'archiver ; un rôle de la porte le fait revenir en Free Agent.
4. `test_prochaine_attente` -- `REESSAI_S` après un échec, `INTERVALLE_S` après un appel réussi.
5. `test_demander_appel_*` -- trois demandes pendant un appel : deux appels en tout ; un appel déjà en
   cours (boucle, bouton) : un seul de plus après lui.
6. `test_figer_wing_id_*` -- l'identifiant écrit une fois, au démarrage (sans journal) ou à
   l'enregistrement de l'escadre (par `ecrire`), puis figé.
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import app.appel as appel
import app.auth as auth
import app.reglages as reglages
import app.wing_config as wing_config
from app import effectif, taches
from app.config import settings
from app.effectif import est_hors_effectif

PORTE = {"900"}
ADMINS = {"7"}


# --- 1. La fonction pure -------------------------------------------------------------


@pytest.mark.parametrize("admin", [True, False])
@pytest.mark.parametrize("escadrille", [True, False])
@pytest.mark.parametrize("role_porte", [True, False])
def test_est_hors_effectif(admin, escadrille, role_porte):
    pid = 7 if admin else 8
    roles = ["111", "900"] if role_porte else ["111"]
    attendu = admin and not escadrille and not role_porte
    assert est_hors_effectif(pid, roles, escadrille, PORTE, ADMINS) is attendu


def test_est_hors_effectif_photo_absente():
    # Une photo de rôles vide ou nulle ne porte aucun rôle d'accès ; les rôles se comparent en texte.
    assert est_hors_effectif(7, None, False, PORTE, ADMINS)
    assert est_hors_effectif(7, [], False, PORTE, ADMINS)
    assert not est_hors_effectif(7, [900], False, PORTE, ADMINS)


# --- Un faux de session --------------------------------------------------------------


class _Res:
    def __init__(self, lignes):
        self._l = list(lignes)

    def all(self):
        return self._l

    def scalars(self):
        return self

    def scalar_one_or_none(self):
        return self._l[0] if self._l else None


class FauxDb:
    """Répond à une requête selon la table qu'elle nomme ; garde ce qu'il reçoit."""

    def __init__(self, profils=(), ouvertes=(), designation=None, escadrilles=(), insertion_vide=False):
        self.insertion_vide = insertion_vide
        self.profils = list(profils)  # (id, roles_snapshot)
        self.ouvertes = list(ouvertes)  # profile_id des appartenances ouvertes à une escadrille active
        self.designation = designation
        self.escadrilles = list(escadrilles)  # (profile_id, designation) pour `_cases`
        self.requetes: list = []
        self.commits = 0

    async def execute(self, stmt):
        texte = str(stmt)
        self.requetes.append(stmt)
        if texte.startswith("INSERT"):
            return _Res([] if self.insertion_vide else ["WING_ID"])  # `RETURNING reglage.cle`
        if "squadron_membership.role" in texte and "FROM profiles" in texte:
            return _Res([(p, None, None) for p in self._profils_complets()])
        if "FROM wing" in texte:
            return _Res([] if self.designation is None else [self.designation])
        if "FROM squadron_membership" in texte and "squadron.designation" in texte:
            return _Res(self.escadrilles)
        if "FROM squadron_membership" in texte:
            return _Res(self.ouvertes)
        if "FROM profiles" in texte and "profiles.roles_snapshot" in texte and "profiles.username" not in texte:
            return _Res(self.profils)
        if "FROM profiles" in texte:
            return _Res(self._profils_complets())
        if "squadron.amie" in texte:   # lot « rr-v1.1.0+34 » : les escadrilles amies de `_cases`
            return _Res([])
        raise AssertionError(f"requête inattendue : {texte}")

    def _profils_complets(self):
        from app.models import Profile

        return [Profile(id=i, username=f"p{i}", global_name=None, roles_snapshot=r, archived_at=None, avatar_hash=None,
                        last_login_at=None)
                for i, r in self.profils]

    async def get(self, *_a):
        return None

    async def commit(self):
        self.commits += 1


@pytest.fixture
def decor(monkeypatch):
    monkeypatch.setattr(settings, "ADMIN_IDS", "7")
    monkeypatch.setattr(settings, "ADMINS_NOMMES", frozenset())
    monkeypatch.setattr(auth, "_app_access_cache", set(PORTE))


# --- 2. La lecture de la base ---------------------------------------------------------


def test_hors_effectif_lit_la_base(decor):
    db = FauxDb(profils=[(7, []), (8, []), (9, ["900"])], ouvertes=[])
    assert asyncio.run(effectif.hors_effectif(db)) == {7}
    # Un rôle de la porte, ou une escadrille active, le fait entrer.
    assert asyncio.run(effectif.hors_effectif(FauxDb(profils=[(7, ["900"])]))) == set()
    assert asyncio.run(effectif.hors_effectif(FauxDb(profils=[(7, [])], ouvertes=[7]))) == set()


def test_hors_effectif_sans_administrateur(monkeypatch):
    monkeypatch.setattr(settings, "ADMIN_IDS", "")
    monkeypatch.setattr(settings, "ADMINS_NOMMES", frozenset())
    db = FauxDb(profils=[(7, [])])
    assert asyncio.run(effectif.hors_effectif(db)) == set()
    assert db.requetes == []


def test_hors_effectif_administrateur_nomme(decor, monkeypatch):
    monkeypatch.setattr(settings, "ADMIN_IDS", "")
    monkeypatch.setattr(settings, "ADMINS_NOMMES", frozenset({"8"}))
    assert asyncio.run(effectif.hors_effectif(FauxDb(profils=[(7, []), (8, [])]))) == {8}


# --- 3. L'appel -------------------------------------------------------------------------


def test_cases_de_l_appel(decor):
    db = FauxDb(profils=[(7, []), (8, [])], escadrilles=[(8, "ALPHA-11")])
    cases, _noms = asyncio.run(appel._cases(db))
    assert cases == {7: appel.HORS, 8: "ALPHA-11"}
    db = FauxDb(profils=[(7, ["900"])])
    cases, _noms = asyncio.run(appel._cases(db))
    assert cases == {7: appel.FA}


# --- 4 et 5. Le rythme de l'appel -------------------------------------------------------


def test_prochaine_attente():
    assert appel.REESSAI_S == 15 * 60
    assert appel.prochaine_attente({"erreur": "pas de jeton bot"}) == (appel.REESSAI_S, "reessai")
    assert appel.prochaine_attente(None) == (appel.REESSAI_S, "reessai")
    assert appel.prochaine_attente({"erreur": None, "lus": 3}) == (appel.INTERVALLE_S, "quotidien")


@pytest.fixture
def appel_faux(monkeypatch):
    """Un `_appel` qui compte ses passages et attend `portail` au premier ; un verrou neuf (une
    boucle d'évènements par test)."""
    monkeypatch.setattr(appel, "_verrou", asyncio.Lock())
    monkeypatch.setattr(appel, "_dernier", None)
    monkeypatch.setattr(appel, "_en_cours", False)
    monkeypatch.setattr(appel, "_suivant", None)
    journal: list = []

    async def faux(source):
        journal.append(source)
        if len(journal) == 1 and portail_a_ouvrir:
            await portail_a_ouvrir[0].wait()
        return {"source": source, "erreur": "faux"}  # `erreur` : la passe des relances ne tourne pas

    portail_a_ouvrir: list = []
    monkeypatch.setattr(appel, "_appel", faux)
    return journal, portail_a_ouvrir


def test_demander_appel_trois_demandes_deux_appels(appel_faux):
    journal, portails = appel_faux

    async def scenario():
        portails.append(asyncio.Event())
        appel.demander_appel("reglage")
        await asyncio.sleep(0)  # l'appel part et attend le portail
        assert journal == ["reglage"]
        appel.demander_appel("droits")
        appel.demander_appel("escadrilles")
        appel.demander_appel("droits")
        assert journal == ["reglage"]  # rien ne part pendant qu'il tourne
        portails[0].set()
        await asyncio.gather(*list(taches._TACHES))

    asyncio.run(scenario())
    assert journal == ["reglage", "droits"]  # un seul de plus, de la dernière source
    assert appel._en_cours is False and appel._suivant is None


def test_demander_appel_sans_appel_en_cours(appel_faux):
    journal, _portails = appel_faux

    async def scenario():
        appel.demander_appel("reglage")
        assert journal == []  # synchrone, sans attente : la tâche part après
        await asyncio.gather(*list(taches._TACHES))
        appel.demander_appel("escadrilles")
        await asyncio.gather(*list(taches._TACHES))

    asyncio.run(scenario())
    assert journal == ["reglage", "escadrilles"]


def test_demander_appel_apres_un_appel_de_la_boucle(appel_faux):
    journal, portails = appel_faux

    async def scenario():
        portails.append(asyncio.Event())
        boucle = asyncio.ensure_future(appel.faire_appel("quotidien"))
        await asyncio.sleep(0)
        assert journal == ["quotidien"]
        appel.demander_appel("reglage")
        appel.demander_appel("droits")
        await asyncio.sleep(0)
        assert journal == ["quotidien"]
        portails[0].set()
        await boucle
        await asyncio.gather(*list(taches._TACHES))

    asyncio.run(scenario())
    assert journal == ["quotidien", "droits"]


# --- 6. L'identifiant de l'escadre ------------------------------------------------------


@pytest.fixture
def wing_vide(monkeypatch):
    monkeypatch.setattr(settings, "WING_ID", "")
    ecrits: list = []

    async def faux_ecrire(db, definition, valeur, user):
        ecrits.append((definition.cle, valeur, user["id"]))
        settings.WING_ID = valeur

    monkeypatch.setattr(reglages, "ecrire", faux_ecrire)
    return ecrits


def test_figer_wing_id_a_l_enregistrement(wing_vide):
    db = FauxDb(designation="Leading Edge")
    assert asyncio.run(reglages.figer_wing_id(db, {"id": 7})) is True
    assert wing_vide == [("WING_ID", "Leading-Edge", 7)]
    assert db.requetes and not any(str(r).startswith("INSERT") for r in db.requetes)


def test_figer_wing_id_au_demarrage(wing_vide):
    db = FauxDb(designation="Leading Edge")
    assert asyncio.run(reglages.figer_wing_id(db, None)) is True
    assert wing_vide == []  # pas par `ecrire` : aucun journal
    insertion = [r for r in db.requetes if str(r).startswith("INSERT")]
    assert len(insertion) == 1
    params = insertion[0].compile().params
    assert params["cle"] == "WING_ID" and params["valeur"] == "Leading-Edge" and params["maj_par"] is None
    assert db.commits == 1 and settings.WING_ID == "Leading-Edge"


def test_figer_wing_id_rien_a_ecrire(wing_vide, monkeypatch):
    # Sans désignation : rien.
    db = FauxDb(designation=None)
    assert asyncio.run(reglages.figer_wing_id(db, None)) is False
    assert asyncio.run(reglages.figer_wing_id(FauxDb(designation="   "), {"id": 7})) is False
    # Déjà renseigné : rien, même avec une désignation.
    monkeypatch.setattr(settings, "WING_ID", "Mon-Escadre")
    db = FauxDb(designation="Leading Edge")
    assert asyncio.run(reglages.figer_wing_id(db, {"id": 7})) is False
    assert db.requetes == [] and wing_vide == []


def test_figer_wing_id_hors_motif(wing_vide, caplog):
    # Une désignation dont la clé ne passe pas le motif (premier caractère, caractères admis).
    for designation in ("!Leading Edge", "Escadre é"):
        with caplog.at_level("WARNING"):
            assert asyncio.run(reglages.figer_wing_id(FauxDb(designation=designation), None)) is False
    assert wing_vide == [] and settings.WING_ID == ""
    assert "WING_ID" in caplog.text and "Edge" not in caplog.text


def test_wing_id_fige_ne_suit_plus_la_designation(wing_vide):
    assert wing_config.cle_escadre(settings.WING_ID, "Leading Edge") == "Leading-Edge"
    asyncio.run(reglages.figer_wing_id(FauxDb(designation="Leading Edge"), {"id": 7}))
    assert settings.WING_ID == "Leading-Edge"
    assert wing_config.cle_escadre(settings.WING_ID, "Autre Nom") == "Leading-Edge"


# --- Lot « rr-admin-hors-effectif » : la charge des membres et l'annuaire de l'écran Droits -----


def test_charge_des_membres_porte_hors_effectif(decor):
    from app.command.api import list_command_members

    charge = asyncio.run(list_command_members(FauxDb(profils=[(7, []), (8, []), (9, ["900"])])))
    assert [m["id"] for m in charge["members"]] == ["8", "9"]
    assert [m["id"] for m in charge["hors_effectif"]] == ["7"]
    # De la même forme que les entrées de `members`.
    assert set(charge["hors_effectif"][0]) == set(charge["members"][0])
    assert charge["hors_effectif"][0]["is_admin"] is True


# --- B1 et B3 : la désignation de semis, l'insertion refusée, une tâche qui échoue ---------------


def test_designation_de_semis_est_celle_de_main():
    import app.main as main

    assert reglages.DESIGNATION_DE_SEMIS == main._WING_FALLBACK_DESIGNATION


def test_figer_wing_id_designation_de_semis(wing_vide):
    # La désignation de semis ne fige rien, au démarrage comme à l'enregistrement...
    assert asyncio.run(reglages.figer_wing_id(FauxDb(designation="Ready Room"), None)) is False
    assert asyncio.run(reglages.figer_wing_id(FauxDb(designation="  Ready Room "), {"id": 7})) is False
    assert wing_vide == [] and settings.WING_ID == ""
    # ... puis le PATCH qui nomme l'escadre fige, par `ecrire`, au nom de l'administrateur.
    assert asyncio.run(reglages.figer_wing_id(FauxDb(designation="Leading Edge"), {"id": 7})) is True
    assert wing_vide == [("WING_ID", "Leading-Edge", 7)]


def test_figer_wing_id_insertion_refusee(wing_vide):
    # Une ligne déjà posée entre-temps : rien d'écrit, `settings` et la réponse le disent.
    assert asyncio.run(reglages.figer_wing_id(FauxDb(designation="Leading Edge", insertion_vide=True), None)) is False
    assert settings.WING_ID == ""


def test_demander_appel_une_erreur_ne_bloque_pas(appel_faux, monkeypatch):
    journal, _portails = appel_faux
    echecs = []

    async def faire(source):
        echecs.append(source)
        if len(echecs) == 1:
            raise RuntimeError("faux")
        journal.append(source)
        return {"erreur": "faux"}

    monkeypatch.setattr(appel, "faire_appel", faire)

    async def scenario():
        appel.demander_appel("reglage")
        await asyncio.gather(*list(taches._TACHES))
        assert appel._en_cours is False
        appel.demander_appel("droits")
        await asyncio.gather(*list(taches._TACHES))

    asyncio.run(scenario())
    assert echecs == ["reglage", "droits"] and journal == ["droits"] and appel._en_cours is False


def test_demander_appel_tache_annulee_libere(appel_faux):
    _journal, portails = appel_faux

    async def scenario():
        portails.append(asyncio.Event())
        appel.demander_appel("reglage")
        await asyncio.sleep(0)
        for t in list(taches._TACHES):
            t.cancel()
        await asyncio.gather(*list(taches._TACHES), return_exceptions=True)
        assert appel._en_cours is False

    asyncio.run(scenario())
