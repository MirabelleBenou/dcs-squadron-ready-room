"""Lot « rr-v2.0.1+47 » -- déposer un `.miz` sur le serveur DCS, et en supprimer un : le droit
(`capabilities.peut_gerer_missions`), les ordres `mission-deposer` et `mission-supprimer`, le fichier que la Ready Room
garde jusqu'à ce que l'agent le prenne, et le `gestionnaire` de la liste des missions.

Hors ligne : la base est celle de `test_agent_missions` ; l'heure est celle de `agent_ordres._maintenant`, à la main. La
base réelle (migration, verrou) se joue au rapport.
"""
from __future__ import annotations

import asyncio
import hashlib
import io
import logging
import sys
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from starlette.requests import ClientDisconnect, Request

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import agent, agent_missions, agent_ordres, api, auth, defense, depots, discord_rsvp
from app.capabilities import require_command_access
from app.command import api as centre
from app.config import settings
from app.main import app
from app.models import RoleCapability, SquadronMembership
from test_agent_etat import corps as corps_etat, envoyer as envoyer_etat, instance
from test_agent_missions import appeler, banc, corps, envoyer, mission  # noqa: F401 -- `banc` est la fixture
from test_agent_ordres import (
    ADMIN, CENTRE, T0, _Resultat, donner_un_jeton, poser, rendre, serveur_dcs,
)

MISSIONS = CENTRE + "/missions"
FICHIERS = "/api/agent/missions/fichiers/"
CLE = "DCS.server1"
MIN = timedelta(minutes=1)
SEC = timedelta(seconds=1)
PORTE = "800000000000000046"       # le rôle qui ouvre l'application et le Centre
LISTE = [mission("m-1", "Foothold Caucasus"), mission("m-2", "Convoi de nuit"), mission("m-3", "Été à Kobuleti")]


@pytest.fixture(autouse=True)
def _dossiers(monkeypatch, tmp_path):
    """Un stockage neuf, et les caches d'accès vidés."""
    monkeypatch.setattr(settings, "DEPOT_STORAGE_DIR", str(tmp_path))
    auth.invalidate_app_access_cache()
    auth.invalidate_acces_serveur_cache()
    yield
    auth.invalidate_app_access_cache()
    auth.invalidate_acces_serveur_cache()


def miz(texte: str = "mission = {}", entree: str = "mission") -> bytes:
    tampon = io.BytesIO()
    with zipfile.ZipFile(tampon, "w", zipfile.ZIP_STORED) as archive:
        archive.writestr(entree, texte)
    return tampon.getvalue()


def fichiers() -> list[str]:
    """Ce que le stockage des dépôts tient, temporaires compris."""
    racine = Path(settings.DEPOT_STORAGE_DIR)
    return sorted(str(f.relative_to(racine)) for f in racine.rglob("*") if f.is_file())


def pret(banc, etat="en-cours", en_cours="m-1", gestionnaire=None, annonces=None, **plus) -> str:
    """Un serveur qui se pilote, son état et sa liste reçus ; le profil de l'administrateur à relire."""
    jeton = donner_un_jeton(banc.db)
    assert appeler(banc, jeton, **({"annonces": annonces} if annonces is not None else {})).status_code == 204
    instances = [instance(CLE, etat, **{"pilotable": True, **plus}), instance("DCS.server2", pilotable=True)]
    assert envoyer_etat(banc, jeton, corps_etat(instances, releve_le=banc.horloge["t"])).status_code == 200
    contenu = corps(LISTE, en_cours=en_cours)
    if gestionnaire is not None:
        contenu["gestionnaire"] = gestionnaire
    assert envoyer(banc, jeton, contenu).status_code == 200
    profil(banc, int(ADMIN["id"]), [])
    return jeton


def profil(banc, ident: int, roles: list, archive=None) -> None:
    banc.db.capacites |= {(PORTE, "app.access"), (PORTE, "command.access")}
    banc.db.profils[ident] = SimpleNamespace(global_name="Kestrel", username="kestrel", roles_snapshot=[PORTE, *roles],
                                             archived_at=archive)


def deposer(banc, contenu: bytes | None = None, nom="Raid_de_nuit.miz", cle=CLE, **plus):
    requete = {"instance": cle, "nom": nom, **plus}
    return banc.centre.post(MISSIONS, params=requete, content=miz() if contenu is None else contenu)


def supprimer(banc, ident="m-2", **plus):
    return banc.centre.post(CENTRE + "/ordres", json={"type": "mission-supprimer", "instance": CLE, "mission": ident, **plus})


def charger(banc):
    return banc.centre.post(CENTRE + "/ordres", json={
        "type": "mission-charger", "instance": CLE, "mission": "m-2", "attendue": "Foothold Caucasus",
        "attendue_depuis": (T0 - 134 * MIN).isoformat()})


def refus(r) -> tuple:
    return r.status_code, r.json()["detail"]


def lire_le_fichier(banc, jeton: str, ordre_id: str):
    return banc.client.get(FICHIERS + ordre_id, headers={"Authorization": f"Bearer {jeton}"})


# Les huit personnes du tableau : `(identifiant, rôles, appartenances)`. Une appartenance : `(rang, close, statut)`.
PILOTE_DE_L_AGENT = "800000000000000047"
PERSONNES = {
    "admin": (int(ADMIN["id"]), [], []),
    "chef": (301, [], [("leader", False, "actif")]),
    "adjoint": (302, [], [("deputy", False, "actif")]),
    "chef-en-sommeil": (303, [], [("leader", False, "sommeil")]),
    "ancien-chef": (304, [], [("leader", True, "actif")]),
    "pilote": (305, [PILOTE_DE_L_AGENT], []),
    "membre": (306, [], [("member", False, "actif")]),
    "invite": (None, [], []),
}
GERENT = ("admin", "chef", "adjoint")
PILOTENT = ("admin", "pilote")


def personne(banc, qui: str) -> None:
    """Le membre qui agit, et ses appartenances au registre."""
    ident, roles, appartenances = PERSONNES[qui]
    banc.db.capacites.add((PILOTE_DE_L_AGENT, "agent.pilot"))
    if ident is not None:
        profil(banc, ident, roles)
    banc.db.appartenances = [(ident, *a) for a in appartenances]
    if qui == "invite":
        banc.acteur["user"] = {"id": "0", "name": "Invité", "roles": [], "invite": True,
                               "invite_jusqua": "2999-01-01T00:00:00+00:00"}
    else:
        banc.acteur["user"] = {"id": str(ident), "name": qui, "roles": roles}


class _Vide(_Resultat):
    def scalar_one_or_none(self):
        return None


# --- 1 · qui ------------------------------------------------------------------------------------------------------------


def test_qui_gere_les_missions(banc, monkeypatch):
    """`/api/me` dit `agent.missions` aux trois seuls, jamais à qui pilote l'agent sans être chef."""
    execute = banc.db.execute

    async def _ferme(db):      # le réglage « tout le serveur » : fermé
        return False


    async def _les_droits_seuls(instruction, parametres=None):      # `/api/me` lit aussi l'escadre : rien ici
        lue = getattr(instruction, "column_descriptions", None)
        if lue and lue[0]["entity"] not in (RoleCapability, SquadronMembership):
            return _Vide([])
        return await execute(instruction, parametres)

    monkeypatch.setattr(banc.db, "execute", _les_droits_seuls)
    monkeypatch.setattr(api, "acces_serveur_ouvert", _ferme)
    for qui in PERSONNES:
        personne(banc, qui)
        recu = banc.client.get("/api/me").json()["capabilities"]
        assert ("agent.missions" in recu) == (qui in GERENT), qui
        assert ("agent.pilot" in recu) == (qui in PILOTENT), qui


def test_la_vue_du_serveur_selon_le_droit(banc):
    """`GET /api/command/agent` s'ouvre aux deux droits ; qui ne pilote pas ne lit ni les autres ordres ni les rapports."""
    donner_un_jeton(banc.db)
    poser(banc.db, "o-rrlog", type="rrlog")
    poser(banc.db, "o-depot", type="mission-deposer", mission_nom="Convoi")
    poser(banc.db, "o-suppr", type="mission-supprimer", mission_nom="Raid")
    for qui in PERSONNES:
        personne(banc, qui)
        r = banc.client.get(CENTRE)
        liste = banc.client.get(CENTRE + "/missions?instance=DCS.server1")
        if qui not in GERENT and qui not in PILOTENT:
            assert (r.status_code, liste.status_code) == (403, 403), qui
            continue
        corps = r.json()
        assert r.status_code == 200 and liste.status_code == 404, qui      # aucune liste reçue : le droit a passé
        assert (corps["peut_piloter"], corps["peut_gerer_missions"]) == (qui in PILOTENT, qui in GERENT), qui
        ordres = {o["id"] for o in corps["ordres"]["liste"]}
        if qui in PILOTENT:
            assert ordres == {"o-rrlog", "o-depot", "o-suppr"} and "rapports" in corps, qui
        else:
            assert ordres == {"o-depot", "o-suppr"} and "rapports" not in corps, qui
            assert set(corps) == {"peut_piloter", "peut_gerer_missions", "ordres", "etat", "serveurs"}, qui


def test_les_huit_personnes_contre_les_gestes(banc):
    """Déposer et supprimer : administrateur, chef, adjoint. Charger, mettre en pause, reprendre, relancer, arrêter,
    annuler et régler : qui pilote. Chaque route le vérifie elle-même."""
    pret(banc)
    gestes = {
        "deposer": lambda: deposer(banc),
        "supprimer": lambda: supprimer(banc),
        **{t: (lambda t=t: banc.centre.post(CENTRE + "/ordres", json={"type": t, "instance": CLE}))
           for t in ("mission-charger", "mission-pause", "mission-reprendre", "mission-relancer", "mission-arreter",
                     "mission-annuler", "pause-auto")},
    }
    for qui in PERSONNES:
        personne(banc, qui)
        for nom, geste in gestes.items():
            permis = qui in (GERENT if nom in ("deposer", "supprimer") else PILOTENT)
            assert (geste().status_code != 403) == permis, (qui, nom)
    # Qui change les missions sans piloter ne lit, en réponse, que les ordres de dépôt et de suppression.
    banc.db.ordres.clear()
    poser(banc.db, "o-rrlog")
    personne(banc, "chef")
    r = supprimer(banc)
    assert r.status_code == 201 and {o["type"] for o in r.json()["ordres"]["liste"]} == {"mission-supprimer"}
    banc.db.ordres.clear()
    r = deposer(banc)
    assert r.status_code == 201 and {o["type"] for o in r.json()["ordres"]["liste"]} == {"mission-deposer"}


def test_un_chef_sans_acces_au_centre_est_refuse(banc):
    """Le droit de changer les missions n'ouvre pas le Centre : la porte du routeur reste devant les quatre routes."""
    donner_un_jeton(banc.db)
    personne(banc, "chef")
    app.dependency_overrides.pop(require_command_access)      # le banc la contourne : ici, la vraie
    demandes = (lambda: banc.centre.get(CENTRE), lambda: banc.centre.get(MISSIONS + "?instance=" + CLE),
                lambda: deposer(banc), lambda: supprimer(banc))
    for demande in demandes:
        assert refus(demande()) == (403, "Centre de Commandement — accès réservé.")
    assert banc.db.ordres == [] and fichiers() == []
    banc.acteur["user"] = {**banc.acteur["user"], "roles": [PORTE]}      # le même, avec l'accès au Centre
    assert all(demande().status_code != 403 for demande in demandes)


# --- 2 · les ordres ---------------------------------------------------------------------------------------------------------


def test_les_deux_ordres_remis_a_l_agent_cle_pour_cle(banc):
    jeton = pret(banc)
    contenu = miz("x" * 5000)
    assert deposer(banc, contenu, nom="Raid de nuit.MIZ").status_code == 201
    assert supprimer(banc).status_code == 201
    depot, suppression = banc.db.ordres
    r = appeler(banc, jeton)
    assert r.status_code == 200
    remis = {o["type"]: o for o in r.json()["ordres"]}
    assert len(r.json()["ordres"]) == 2 and remis["mission-deposer"] == {
        "id": depot.id, "type": "mission-deposer", "emis": T0.isoformat(), "instance": CLE,
        "nom": "Raid de nuit.MIZ", "octets": len(contenu), "sha256": hashlib.sha256(contenu).hexdigest(),
        "remplacer": None}
    assert remis["mission-supprimer"] == {
        "id": suppression.id, "type": "mission-supprimer", "emis": T0.isoformat(), "instance": CLE, "mission": "m-2"}
    assert (suppression.mission_nom, suppression.attendue, suppression.preavis_s) == ("Convoi de nuit", None, None)
    # Un remplacement dit la mission remplacée.
    assert rendre(banc, jeton, depot.id, {"statut": "fait", "detail": "mission ajoutée"}).status_code == 200
    assert deposer(banc, nom="été à KOBULETI.miz", remplacer="m-3").status_code == 201
    [remis] = appeler(banc, jeton).json()["ordres"]
    assert (remis["nom"], remis["remplacer"]) == ("été à KOBULETI.miz", "m-3")


def test_les_delais_et_l_etape_du_telechargement(banc):
    jeton = pret(banc)
    deposer(banc)
    supprimer(banc)
    depot, suppression = banc.db.ordres
    for o in (depot, suppression):
        assert agent_ordres.etat_affiche(o, T0 + 2 * MIN - SEC) == "pose"
        assert agent_ordres.etat_affiche(o, T0 + 2 * MIN) == "expire"
    assert len(appeler(banc, jeton).json()["ordres"]) == 2
    assert agent_ordres.etat_affiche(suppression, T0 + 10 * MIN) == "sans_reponse"
    assert agent_ordres.etat_affiche(depot, T0 + 20 * MIN - SEC) == "remis"
    assert agent_ordres.etat_affiche(depot, T0 + 20 * MIN) == "sans_reponse"
    # « téléchargement » ne se note que sur un dépôt.
    for o, attendu in ((depot, "telechargement"), (suppression, None)):
        assert rendre(banc, jeton, o.id, {"statut": "en-cours", "detail": "Téléchargement"}).status_code == 200
        assert o.etape == attendu and o.etat == "remis"


def test_ce_que_l_etat_dit_des_deux_ordres(banc):
    pret(banc)
    contenu = miz()
    deposer(banc, contenu)
    supprimer(banc)
    depot, suppression = banc.db.ordres
    i = banc.centre.get(CENTRE).json()["etat"]["serveurs"][0]["instances"][0]
    assert i["depot_ordre"] == {
        "id": depot.id, "nom": "Raid_de_nuit.miz", "octets": len(contenu), "remplace": False, "etape": None,
        "emis_le": T0.isoformat(), "remis_le": None}
    assert (i["ordre"]["type"], i["ordre"]["mission"], i["ordre"]["annulation"]) == (
        "mission-supprimer", "Convoi de nuit", False)
    # Une suppression ne s'annule pas.
    r = banc.centre.post(CENTRE + "/ordres", json={"type": "mission-annuler", "annule": suppression.id})
    assert refus(r) == (404, "Ordre inconnu.")


def test_la_suppression_occupe_l_instance_le_depot_non(banc):
    pret(banc)
    assert deposer(banc).status_code == 201
    # Pendant un dépôt : charger, supprimer restent possibles ; un second dépôt non.
    assert charger(banc).status_code == 201
    assert refus(supprimer(banc, "m-3")) == (409, "Un ordre est déjà en cours sur cette instance.")
    assert refus(deposer(banc, nom="Autre.miz")) == (409, "Un dépôt est déjà en cours sur cette instance.")
    banc.db.ordres.pop()
    assert supprimer(banc).status_code == 201
    assert refus(charger(banc)) == (409, "Un ordre est déjà en cours sur cette instance.")
    assert len(fichiers()) == 1


@pytest.mark.parametrize("geste,detail", [("remplace", "jeton remplacé"), ("revoque", "jeton révoqué")])
def test_un_jeton_qui_part_refuse_les_deux_ordres_et_efface_le_fichier(banc, geste, detail):
    pret(banc)
    deposer(banc)
    supprimer(banc)
    assert len(fichiers()) == 1
    if geste == "remplace":
        assert banc.centre.post(CENTRE + "/jeton?serveur=1").status_code == 201
    else:
        assert banc.centre.delete(CENTRE + "/jeton?serveur=1").status_code == 204
    assert [(o.etat, o.detail) for o in banc.db.ordres] == [("refuse", detail)] * 2 and fichiers() == []


# --- 3 · les refus --------------------------------------------------------------------------------------------------------


def _les_deux(banc):
    return (refus(deposer(banc)), refus(supprimer(banc)))


def test_les_refus_communs(banc):
    """Jeton, pilotage, type non annoncé, injoignable, instance inconnue, pas prête, état : les textes de `preparer`."""
    assert _les_deux(banc) == ((409, "Aucun jeton actif."),) * 2
    jeton = pret(banc)
    banc.db.jetons[-1].pilotage_serveur = False
    assert _les_deux(banc) == ((409, "Pilotage non autorisé par ce serveur."),) * 2
    banc.db.jetons[-1].pilotage_serveur = True
    annonces = banc.db.jetons[-1].ordres_annonces
    banc.db.jetons[-1].ordres_annonces = "mission-charger"
    assert _les_deux(banc) == ((409, "L'agent de ce serveur ne sait pas faire cet ordre."),) * 2
    banc.db.jetons[-1].ordres_annonces = annonces
    banc.horloge["t"] = T0 + 11 * MIN
    assert _les_deux(banc) == ((409, "Serveur injoignable."),) * 2
    banc.horloge["t"] = T0
    assert refus(deposer(banc, cle="DCS.server9")) == (404, "Instance inconnue.")
    assert refus(supprimer(banc, instance="DCS.server9")) == (404, "Instance inconnue.")
    for plus, texte in (({"pilotable": False}, "Instance pas prête : attend la prochaine mission."),
                        ({"etat": "dcs-arrete"}, "Impossible dans l'état actuel de l'instance.")):
        banc.db.etats[0].instances[0] |= plus
        assert _les_deux(banc) == ((409, texte),) * 2, plus
        banc.db.etats[0].instances[0] |= {"pilotable": True, "etat": "en-cours"}
    assert banc.db.ordres == [] and fichiers() == [] and jeton


def test_les_refus_de_la_suppression(banc):
    pret(banc)
    assert refus(supprimer(banc, "absente")) == (409, "Mission introuvable.")
    assert refus(supprimer(banc, None)) == (409, "Mission introuvable.")
    assert refus(supprimer(banc, "m-1")) == (409, "Mission en cours.")
    banc.db.missions[0].gestionnaire = "dcsserverbot"
    assert refus(supprimer(banc)) == (409, "Liste gérée par DCSServerBot.")
    assert banc.db.ordres == []
    # Le bot n'empêche ni de déposer ni de remplacer.
    assert deposer(banc, nom="Convoi de nuit.miz", remplacer="m-2").status_code == 201


def test_apres_un_charger_fait_la_mission_chargee_est_en_cours(banc):
    """Tant que l'état relu ne la dit pas : ni suppression ni remplacement, pas plus que de celle que la liste dit."""
    jeton = pret(banc)
    assert charger(banc).status_code == 201
    appeler(banc, jeton)
    banc.horloge["t"] += SEC
    assert rendre(banc, jeton, banc.db.ordres[0].id, {"statut": "fait", "detail": "mission chargée"}).status_code == 200
    for ident, nom in (("m-2", "Convoi de nuit"), ("m-1", "Foothold Caucasus")):
        assert refus(supprimer(banc, ident)) == (409, "Mission en cours."), ident
        assert refus(deposer(banc, nom=nom + ".miz", remplacer=ident)) == (409, "Mission en cours."), ident
    assert len(banc.db.ordres) == 1 and fichiers() == []
    assert supprimer(banc, "m-3").status_code == 201


def test_les_refus_du_depot(banc):
    pret(banc)
    assert refus(deposer(banc, nom="convoi de NUIT.miz")) == (409, "Cette mission existe déjà sur le serveur.")
    assert refus(deposer(banc, nom="Foothold Caucasus.miz")) == (409, "Cette mission existe déjà sur le serveur.")
    assert refus(deposer(banc, nom="Foothold Caucasus.miz", remplacer="m-1")) == (409, "Mission en cours.")
    assert refus(deposer(banc, nom="Convoi de nuit.miz", remplacer="m-9")) == (409, "Mission introuvable.")
    assert refus(deposer(banc, nom="Autre.miz", remplacer="m-2")) == (409, "Mission introuvable.")
    r = banc.centre.post(CENTRE + "/ordres", json={"type": "mission-deposer", "instance": CLE})
    assert refus(r) == (422, "Ordre inconnu.")        # un dépôt ne se pose qu'avec son fichier
    assert banc.db.ordres == [] and fichiers() == []


def test_les_noms_admis_et_refuses(banc):
    pret(banc)
    refuses = [
        "a.mi", ".miz", "mission.zip", "mission.miz ", "mission.miz.", "a" * 97 + ".miz", "a\tb.miz", "a\x00b.miz",
        *(f"a{c}b.miz" for c in '<>:"/\\|?*'),
        "CON.miz", "prn.miz", "Aux.miz", "nul.miz", "CONIN$.miz", "conout$.miz", "COM0.miz", "com¹.miz", "LPT9.miz",
        "lpt³ .miz", "NUL  .miz", "CON.autre.miz",
    ]
    for nom in refuses:
        assert not agent_missions.nom_de_fichier_admis(nom), nom
        assert refus(deposer(banc, nom=nom)) == (422, "Nom de fichier refusé."), nom
    assert refus(banc.centre.post(MISSIONS, params={"instance": CLE}, content=miz())) == (422, "Nom de fichier refusé.")
    for nom in ("a.miz", "a" * 96 + ".miz", "CONSOLE.miz", "COM10.miz", "nul_1.miz", "Été 'à' (1) & #2.MiZ",
                " espace.miz"):
        assert agent_missions.nom_de_fichier_admis(nom), nom
    assert len("a" * 96 + ".miz") == 100 and len("a" * 97 + ".miz") == 101


def test_deux_noms_se_comparent_en_nfc_sans_la_casse(banc):
    pret(banc)
    for nom in ("été à kobuleti.miz", "E\u0301te\u0301 a\u0300 Kobuleti.MIZ", "ÉTÉ À KOBULETI.miz"):
        assert refus(deposer(banc, nom=nom)) == (409, "Cette mission existe déjà sur le serveur."), nom
    assert deposer(banc, nom="E\u0301te\u0301 a\u0300 Kobuleti.miz", remplacer="m-3").status_code == 201
    [o] = banc.db.ordres
    assert o.mission_nom == "E\u0301te\u0301 a\u0300 Kobuleti.miz"      # le nom du fichier, jamais réécrit


# --- 4 · les pannes, le fichier -----------------------------------------------------------------------------------------------


def _requete_jouee(morceaux: list[bytes], pendant=None, coupe=False) -> Request:
    """Une requête dont le corps arrive par `morceaux` ; `pendant(n)` avant le n-ième ; `coupe` : le client part avant
    la fin."""
    rang = 0

    async def recevoir():
        nonlocal rang
        if rang >= len(morceaux):
            return {"type": "http.disconnect"}
        if pendant:
            pendant(rang)
        octets, rang = morceaux[rang], rang + 1
        return {"type": "http.request", "body": octets, "more_body": coupe or rang < len(morceaux)}

    return Request({"type": "http", "method": "POST", "path": MISSIONS, "query_string": b"", "headers": []}, recevoir)


async def _poster(banc, requete, nom="Raid_de_nuit.miz"):
    return await centre.post_agent_mission(requete, None, CLE, nom, None, banc.acteur["user"], banc.db)


def test_un_fichier_coupe_trop_gros_ou_qui_n_est_pas_une_mission(banc, monkeypatch):
    # 100 Mio au seul `POST` du dépôt, sur son chemin exact ; aucun autre plafond ne bouge.
    assert defense.plafond_du_corps(MISSIONS, "POST") == 100 * 1024 * 1024
    for chemin, methode in ((MISSIONS, "PUT"), (MISSIONS + "/x", "POST"), (CENTRE + "/ordres", "POST")):
        assert defense.plafond_du_corps(chemin, methode) == defense.PLAFOND_DEFAUT, (chemin, methode)
    assert defense.plafond_du_corps("/api/agent/missions", "POST") == defense.PLAFOND_MISSIONS
    pret(banc)
    with pytest.raises(ClientDisconnect):
        asyncio.run(_poster(banc, _requete_jouee([miz()[:40]], coupe=True)))
    for contenu in (b"pas une archive", miz(entree="autre"), b""):
        assert refus(deposer(banc, contenu)) == (422, "Le fichier n'est pas une mission DCS (.miz)")
    monkeypatch.setattr(defense, "PLAFOND_DEPOT_MISSION", 1000)
    gros = miz("x" * 2000)
    assert refus(deposer(banc, gros)) == (413, "Fichier de plus de 100 Mio")          # annoncé
    sans = deposer(banc, (gros[i:i + 300] for i in range(0, len(gros), 300)))        # sans `Content-Length`
    assert sans.status_code == 413
    assert banc.db.ordres == [] and banc.db.journal == [] and fichiers() == []


@pytest.mark.parametrize("perte,attendu", [
    ("droit", (403, "Réservé à l'administrateur.")),
    ("pas-prete", (409, "Instance pas prête : attend la prochaine mission.")),
    ("base", None),
])
def test_ce_qui_change_pendant_l_envoi_ne_laisse_rien(banc, monkeypatch, perte, attendu):
    pret(banc)
    personne(banc, "chef")
    contenu = miz()

    def pendant(_rang):
        if perte == "droit":
            banc.db.appartenances = []
        elif perte == "pas-prete":
            banc.db.etats[0].instances[0]["pilotable"] = False
        else:
            async def refuse():
                raise RuntimeError("la base refuse l'ordre")
            monkeypatch.setattr(banc.db, "commit", refuse)

    requete = _requete_jouee([contenu[:50], contenu[50:]], pendant=pendant)
    if attendu is None:
        with pytest.raises(RuntimeError):
            asyncio.run(_poster(banc, requete))
    else:
        with pytest.raises(centre.HTTPException) as vu:
            asyncio.run(_poster(banc, requete))
        assert (vu.value.status_code, vu.value.detail) == attendu
        assert banc.db.ordres == []
    assert fichiers() == []


def test_deux_depots_a_la_fois_un_seul_passe(banc):
    pret(banc)
    contenu = miz()

    async def jouer():
        lent_au_milieu, second_fini = asyncio.Event(), asyncio.Event()

        class Lente:
            async def stream(self):
                yield contenu[:50]
                lent_au_milieu.set()
                await second_fini.wait()
                yield contenu[50:]

        lent = asyncio.create_task(_poster(banc, Lente(), "Premier.miz"))
        await lent_au_milieu.wait()
        second = await _poster(banc, _requete_jouee([contenu]), "Second.miz")
        second_fini.set()
        with pytest.raises(centre.HTTPException) as vu:
            await lent
        return second, vu.value

    _, perdu = asyncio.run(jouer())
    assert (perdu.status_code, perdu.detail) == (409, "Un dépôt est déjà en cours sur cette instance.")
    [o] = banc.db.ordres
    assert o.mission_nom == "Second.miz" and fichiers() == [f"_serveur/{o.id}.miz"]


def test_le_fichier_se_sert_jusqu_au_resultat(banc):
    jeton = pret(banc)
    contenu = miz("y" * 3_000_000)
    assert deposer(banc, contenu).status_code == 201
    [o] = banc.db.ordres
    for _ in range(2):
        r = lire_le_fichier(banc, jeton, o.id)
        assert r.status_code == 200 and r.content == contenu
        assert (r.headers["content-type"], r.headers["content-length"], r.headers["cache-control"]) == (
            "application/octet-stream", str(len(contenu)), "no-store")
        assert "content-encoding" not in r.headers
        appeler(banc, jeton)                   # `pose` puis `remis`
    assert rendre(banc, jeton, o.id, {"statut": "fait", "detail": "mission ajoutée"}).status_code == 200
    assert lire_le_fichier(banc, jeton, o.id).status_code == 404 and fichiers() == []


def test_qui_ne_doit_pas_le_lire_ne_le_lit_pas(banc):
    jeton = pret(banc)
    deposer(banc)
    supprimer(banc)
    depot, suppression = banc.db.ordres
    banc.db.serveurs.append(serveur_dcs(2))
    autre = donner_un_jeton(banc.db, serveur_id=2)
    assert banc.client.get(FICHIERS + depot.id).status_code == 401
    assert lire_le_fichier(banc, "rra_inconnu", depot.id).status_code == 401
    assert lire_le_fichier(banc, autre, depot.id).status_code == 404
    for ordre_id in (suppression.id, "inconnu", "a%00b"):
        assert lire_le_fichier(banc, jeton, ordre_id).status_code == 404, ordre_id
    banc.horloge["t"] = T0 + 2 * MIN                # expiré
    assert lire_le_fichier(banc, jeton, depot.id).status_code == 404
    banc.horloge["t"] = T0
    (Path(settings.DEPOT_STORAGE_DIR) / fichiers()[0]).unlink()
    assert lire_le_fichier(banc, jeton, depot.id).status_code == 404      # le fichier absent


def test_aucune_connexion_tenue(banc, monkeypatch):
    jeton = pret(banc)
    emprunt = {"pris": False}

    def suivre(nom, pris):
        geste = getattr(banc.db, nom)

        async def suivi(*args, **kwargs):
            emprunt["pris"] = pris
            return await geste(*args, **kwargs)

        monkeypatch.setattr(banc.db, nom, suivi)

    for nom, pris in (("execute", True), ("get", True), ("commit", False), ("rollback", False), ("close", False)):
        suivre(nom, pris)
    contenu = miz("z" * 200_000)
    morceaux = [contenu[i:i + 65536] for i in range(0, len(contenu), 65536)]
    pendant: list[bool] = []

    async def jouer():
        await _poster(banc, _requete_jouee(morceaux, pendant=lambda _r: pendant.append(emprunt["pris"])))
        [o] = banc.db.ordres
        requete = Request({"type": "http", "method": "GET", "path": FICHIERS + o.id, "query_string": b"",
                           "headers": [(b"authorization", f"Bearer {jeton}".encode())], "path_params": {"id": o.id}})
        reponse = await agent.donner_le_fichier(requete, banc.db)
        lus = []
        async for paquet in reponse.body_iterator:
            pendant.append(emprunt["pris"])
            lus.append(paquet)
        return b"".join(lus)

    assert asyncio.run(jouer()) == contenu
    assert len(pendant) > len(morceaux) > 1 and not any(pendant)


def test_l_effacement_et_la_purge_des_depots(banc, monkeypatch):
    pret(banc)
    dossier = Path(settings.DEPOT_STORAGE_DIR) / "_serveur"
    dossier.mkdir(parents=True)
    (dossier / "ancien.miz").write_bytes(b"x")
    assert deposer(banc).status_code == 201            # à chaque dépôt
    [o] = banc.db.ordres
    assert fichiers() == [f"_serveur/{o.id}.miz"]
    # La purge des dépôts ne voit ni n'efface ce dossier.
    assert depots._fichiers_des_depots() == [] and depots._purger_temporaires() == 0
    assert fichiers() == [f"_serveur/{o.id}.miz"]
    (dossier / "orphelin.miz").write_bytes(b"x")
    asyncio.run(agent_missions.effacer_les_fichiers(banc.db))      # le passage quotidien : l'actif reste
    assert fichiers() == [f"_serveur/{o.id}.miz"]
    # Un ordre actif de 24 h ne garde plus son fichier.
    o.etat, o.remis_le = "remis", T0
    o.emis_le = T0 - timedelta(hours=24)
    asyncio.run(agent_missions.effacer_les_fichiers(banc.db))
    assert fichiers() == []


def test_retirer_un_serveur_efface_le_fichier_qu_il_attendait(banc):
    pret(banc)
    assert deposer(banc).status_code == 201 and len(fichiers()) == 1
    assert banc.centre.delete(CENTRE + "/serveurs/1").status_code == 204
    assert fichiers() == []


def test_le_passage_quotidien_efface_les_fichiers_que_rien_n_attend(banc, monkeypatch):
    class _Fin(BaseException):
        pass

    class _Session:
        async def __aenter__(self):
            return banc.db

        async def __aexit__(self, *_a):
            return False

    async def rien(*_a):
        return None

    echeances = iter([datetime(2000, 1, 1, tzinfo=timezone.utc)])

    def echeance(_maintenant):
        for e in echeances:
            return e
        raise _Fin

    monkeypatch.setattr(discord_rsvp, "prochaine_echeance", echeance)
    monkeypatch.setattr(discord_rsvp, "AsyncSessionLocal", _Session)
    monkeypatch.setattr(discord_rsvp, "reconcile_discord_surface", rien)
    monkeypatch.setattr(discord_rsvp, "purger_depots", rien)
    monkeypatch.setattr(discord_rsvp, "purger_photos", lambda: 0)
    dossier = Path(settings.DEPOT_STORAGE_DIR) / "_serveur"
    dossier.mkdir(parents=True)
    (dossier / "orphelin.miz").write_bytes(b"x")
    with pytest.raises(_Fin):
        asyncio.run(discord_rsvp.boucle_quotidienne())
    assert fichiers() == []


# --- 5 · le gestionnaire de la liste, le journal --------------------------------------------------------------------------------


def test_le_gestionnaire_de_la_liste(banc):
    jeton = pret(banc)

    def dit():
        return banc.centre.get(CENTRE).json()["etat"]["serveurs"][0]["instances"][0]["missions"]

    assert dit() == {"n": 3, "change_le": T0.isoformat(), "gestionnaire": None}
    for rang, (recu, garde) in enumerate((("dcsserverbot", "dcsserverbot"), ("autre-bot", None), (3, None),
                                          ("dcsserverbot", "dcsserverbot"), (None, None)), start=1):
        banc.horloge["t"] = T0 + rang * SEC
        contenu = corps(LISTE, en_cours="m-1") | ({} if recu is None else {"gestionnaire": recu})
        assert envoyer(banc, jeton, contenu).status_code == 200
        assert dit()["gestionnaire"] == garde, recu
    assert dit()["change_le"] == (T0 + 5 * SEC).isoformat()
    banc.horloge["t"] = T0 + 9 * SEC                 # rien ne change : `change_le` reste
    assert envoyer(banc, jeton, corps(LISTE, en_cours="m-1")).status_code == 200
    assert dit()["change_le"] == (T0 + 5 * SEC).isoformat()


def test_le_journal_dit_le_nom_et_le_sha256_les_logs_aucun_nom(banc, caplog):
    caplog.set_level(logging.DEBUG, logger="app")
    pret(banc)
    contenu = miz()
    deposer(banc, contenu, nom="Secret_de_nuit.miz")
    supprimer(banc)
    assert [(j.action, j.objet) for j in banc.db.journal] == [
        ("agent.ordre.pose", "mission-deposer · Campagne Caucase · Secret_de_nuit.miz · "
                             + hashlib.sha256(contenu).hexdigest()),
        ("agent.ordre.pose", "mission-supprimer · Campagne Caucase · Convoi de nuit"),
    ]
    assert not any(n in r.getMessage() for r in caplog.records if r.name.startswith("app")
                   for n in ("Secret_de_nuit", "Convoi de nuit"))
    # La ligne d'accès d'uvicorn porte la requête : le nom y est masqué, le reste non.
    adresse = f"{MISSIONS}?serveur=1&instance={CLE}&nom=Secret_de_nuit.miz&remplacer=m-2"
    ligne = logging.LogRecord("uvicorn.access", logging.INFO, __file__, 1, '%s - "%s %s HTTP/%s" %d',
                              ("127.0.0.1:1", "POST", adresse, "1.1", 201), None)
    assert all(f.filter(ligne) for f in logging.getLogger("uvicorn.access").filters)
    assert ligne.getMessage() == (f'127.0.0.1:1 - "POST {MISSIONS}?serveur=1&instance={CLE}&nom=***&remplacer=m-2 '
                                  'HTTP/1.1" 201')
