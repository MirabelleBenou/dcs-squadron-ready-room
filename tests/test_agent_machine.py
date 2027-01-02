"""Lot « rr-v2.0.1+48 » -- arrêter la machine du serveur DCS depuis la Ready Room (`app/agent_machine.py`) : le droit
(`capabilities.peut_gerer_missions`), les ordres `machine-arreter` et `machine-annuler`, le refus de tout autre ordre tant
qu'un arrêt court, la règle « éteint » et le journal.

Hors ligne : la base est celle de `test_agent_missions` ; l'heure est celle de `agent_ordres._maintenant`, à la main. La
base réelle (migration, verrou, deux arrêts vraiment simultanés) se joue au rapport.
"""
from __future__ import annotations

import asyncio
import sys
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import agent, agent_discord, agent_etat, agent_machine, agent_ordres
from app.models import AgentOrdre
from test_agent_depot_missions import (  # noqa: F401 -- `_dossiers` est la fixture automatique du stockage
    GERENT, PERSONNES, _dossiers, charger, deposer, personne, pret, profil, refus, supprimer,
)
from test_agent_etat import corps as corps_etat, envoyer as envoyer_etat, instance
from test_agent_missions import appeler, banc  # noqa: F401 -- `banc` est la fixture
from test_agent_ordres import ADMIN, CENTRE, T0, donner_un_jeton, poser, rendre

ORDRES = CENTRE + "/ordres"
CLE = "DCS.server1"
MIN = timedelta(minutes=1)
SEC = timedelta(seconds=1)
EN_COURS = (409, "Un arrêt de la machine est en cours.")
TEXTE = "Le serveur va s'éteindre."


def arreter(banc, preavis=300, vus=14, **plus):
    return banc.centre.post(ORDRES, json={"type": "machine-arreter", "preavis_s": preavis, "joueurs_vus": vus, **plus})


def annuler(banc, ident):
    return banc.centre.post(ORDRES, json={"type": "machine-annuler", "annule": ident})


def ordre(banc, type_="machine-arreter") -> AgentOrdre:
    return [o for o in banc.db.ordres if o.type == type_][-1]


def avancer(banc, jeton, ident, etape):
    return rendre(banc, jeton, ident, {"statut": "en-cours", "detail": etape})


def vu_au_centre(banc, rang=0) -> dict:
    return banc.centre.get(CENTRE).json()["etat"]["serveurs"][rang]


def eteindre(banc) -> str:
    """Un arrêt posé, pris par l'agent et rendu `fait` à T0 ; rend le jeton."""
    jeton = pret(banc)
    banc.db.jetons[0].emis_le = T0 - MIN      # le jeton est d'avant le résultat
    assert arreter(banc).status_code == 201
    appeler(banc, jeton)
    assert rendre(banc, jeton, ordre(banc).id, {"statut": "fait", "detail": "arrêt de Windows demandé"}).status_code == 200
    return jeton


# --- 1 · qui ----------------------------------------------------------------------------------------------------------------


def test_qui_arrete_annule_et_lit(banc):
    """Administrateur, chef et adjoint ; « Piloter l'agent » sans escadrille, un membre et l'invité n'y ont pas droit."""
    pret(banc)
    for qui in PERSONNES:
        banc.db.ordres = []
        personne(banc, qui)
        r = arreter(banc)
        if qui not in GERENT:
            assert refus(r) == (403, "Réservé à l'administrateur."), qui
            assert refus(annuler(banc, "x")) == (403, "Réservé à l'administrateur."), qui
            assert banc.db.ordres == [], qui
            continue
        assert r.status_code == 201, (qui, r.text)
        assert [o["type"] for o in r.json()["ordres"]["liste"]] == ["machine-arreter"], qui
        assert annuler(banc, ordre(banc).id).status_code == 201, qui
        lus = banc.client.get(CENTRE).json()["ordres"]["liste"]
        assert [o["type"] for o in lus] == ["machine-arreter"], qui


# --- 2 · ce que lit l'agent, les délais, les étapes, le jeton -----------------------------------------------------------------


def test_les_deux_ordres_remis_a_l_agent_cle_par_cle(banc):
    jeton = pret(banc)
    assert arreter(banc, 300, 14, instance=CLE, langue="fr").status_code == 201
    arret = ordre(banc)
    assert (arret.serveur_id, arret.instance, arret.instance_nom, arret.preavis_s, arret.joueurs_vus) == (
        1, None, None, 300, 14)
    assert appeler(banc, jeton).json()["ordres"] == [{
        "id": arret.id, "type": "machine-arreter", "emis": T0.isoformat(), "preavis_s": 300, "preavis_texte": TEXTE,
        "joueurs_vus": 14}]
    assert annuler(banc, arret.id).status_code == 201
    assert appeler(banc, jeton).json()["ordres"] == [{
        "id": ordre(banc, "machine-annuler").id, "type": "machine-annuler", "emis": T0.isoformat(), "annule": arret.id}]
    # Sans préavis : zéro et aucun texte ; en anglais pour tout autre langue.
    banc.db.ordres, banc.db.etats[0].instances = [], [instance(CLE, joueurs=0)]
    assert arreter(banc, 0, 0).status_code == 201
    assert appeler(banc, jeton).json()["ordres"][0] == {
        "id": ordre(banc).id, "type": "machine-arreter", "emis": T0.isoformat(), "preavis_s": 0, "preavis_texte": None,
        "joueurs_vus": 0}
    banc.db.ordres = []
    assert arreter(banc, 60, 0, langue="de").status_code == 201
    assert ordre(banc).preavis_texte == "The server is about to shut down."


def test_les_delais_a_leurs_bornes(banc):
    pret(banc)
    for preavis, sans_reponse in ((0, 10 * MIN), (60, 11 * MIN), (300, 15 * MIN)):
        arret = poser(banc.db, f"o-{preavis}", type="machine-arreter", preavis_s=preavis)
        assert agent_ordres.etat_affiche(arret, T0 + 2 * MIN - SEC) == "pose"
        assert agent_ordres.etat_affiche(arret, T0 + 2 * MIN) == "expire"
        arret.etat, arret.remis_le = "remis", T0
        assert agent_ordres.etat_affiche(arret, T0 + sans_reponse - SEC) == "remis"
        assert agent_ordres.etat_affiche(arret, T0 + sans_reponse) == "sans_reponse"


def test_une_etape_ne_recule_jamais(banc):
    jeton = pret(banc)
    assert arreter(banc).status_code == 201
    appeler(banc, jeton)
    ident = ordre(banc).id
    for dite, gardee in (
        ("PRÉAVIS", "preavis"), ("chargement", "preavis"), ("téléchargement", "preavis"), ("Fermeture de DCS", "fermeture"),
        ("préavis", "fermeture"), ("envoi des .rrlog", "envoi"), ("fermeture de dcs", "envoi"), ("préavis", "envoi"),
        ("autre chose", "envoi"),
    ):
        assert avancer(banc, jeton, ident, dite).status_code == 200, dite
        assert (ordre(banc).etape, ordre(banc).etat) == (gardee, "remis"), dite
    # `fermeture` et `envoi` ne se notent que sur un `machine-arreter`.
    autre = poser(banc.db, "o-charger", type="mission-charger", etat="remis", remis_le=T0, instance=CLE)
    for dite in ("fermeture de DCS", "envoi des .rrlog"):
        assert avancer(banc, jeton, autre.id, dite).status_code == 200 and autre.etape is None, dite


def test_un_jeton_parti_refuse_les_ordres_poses(banc):
    pret(banc)
    assert arreter(banc).status_code == 201
    assert banc.centre.delete(CENTRE + "/jeton").status_code == 204
    assert (ordre(banc).etat, ordre(banc).detail) == ("refuse", "jeton révoqué")


# --- 3 · la pose et ses refus ---------------------------------------------------------------------------------------------------


def test_chaque_refus_de_la_pose_dans_l_ordre(banc):
    assert refus(arreter(banc)) == (409, "Aucun jeton actif.")
    jeton = pret(banc)
    ligne, etat = banc.db.jetons[0], banc.db.etats[0]
    ligne.pilotage_serveur = False
    assert refus(arreter(banc)) == (409, "Pilotage non autorisé par ce serveur.")
    ligne.pilotage_serveur, annonces = True, ligne.ordres_annonces
    ligne.ordres_annonces = "rrlog,mission-charger"
    assert refus(arreter(banc)) == (409, "L'agent de ce serveur ne sait pas faire cet ordre.")
    ligne.ordres_annonces = annonces
    banc.horloge["t"] = T0 + 10 * MIN
    assert refus(arreter(banc)) == (409, "Serveur injoignable.")
    banc.horloge["t"] = T0
    banc.db.etats = []
    assert refus(arreter(banc)) == (409, "Serveur injoignable.")
    banc.db.etats = [etat]
    # Un joueur que l'écran n'avait pas vu, sans préavis ; un compte inconnu vaut zéro.
    assert refus(arreter(banc, 0, 0)) == (409, "Des joueurs sont connectés.")
    etat.instances = [instance(CLE, joueurs=None, pilotable=False), instance("DCS.server2", "dcs-arrete", joueurs=None)]
    assert arreter(banc, 0, 0).status_code == 201
    # Un arrêt court déjà : un seul des deux gestes passe, même depuis l'état précédent.
    assert refus(arreter(banc)) == EN_COURS
    assert [o.type for o in banc.db.ordres] == ["machine-arreter"]
    assert appeler(banc, jeton).status_code == 200


def test_le_preavis_et_les_joueurs_vus_se_refusent(banc):
    pret(banc)
    for preavis in (None, 30, -1, 60.0, "60", True):
        assert refus(arreter(banc, preavis, 1)) == (422, "Préavis refusé."), preavis
    for vus in (None, -1, 1001, 2.0, "2", True):
        assert refus(arreter(banc, 60, vus)) == (422, "Nombre de joueurs refusé."), vus
    assert banc.db.ordres == [] and arreter(banc, 60, 1000).status_code == 201


def test_un_resultat_entre_les_deux_lectures_ne_laisse_pas_poser_un_second_arret(banc, monkeypatch):
    """L'arrêt en cours se lit avant « éteinte » : le premier arrêt rendu `fait` entre les deux n'en laisse pas passer un
    second."""
    jeton = pret(banc)
    banc.db.jetons[0].emis_le = T0 - MIN
    assert arreter(banc).status_code == 201
    appeler(banc, jeton)
    premier, lectures = ordre(banc), []

    def suivie(vraie):
        async def lire(*args):
            try:
                return await vraie(*args)
            finally:
                if not lectures:      # après la première des deux : le résultat de l'agent arrive
                    premier.etat, premier.rendu_le = "fait", T0
                lectures.append(vraie.__name__)
        return lire

    for nom in ("refuser_si_arret", "refuser_si_eteinte"):
        monkeypatch.setattr(agent_machine, nom, suivie(getattr(agent_machine, nom)))
    assert refus(arreter(banc)) == EN_COURS
    assert premier.etat == "fait" and [o.type for o in banc.db.ordres] == ["machine-arreter"]


def test_un_ordre_en_cours_refuse_l_arret(banc):
    """Un ordre qui occupe une instance, ou un dépôt ; ni un ordre d'entretien, ni un `pause-auto` en attente."""
    pret(banc)
    for type_ in (*agent_ordres.TYPES_OCCUPANTS, agent_ordres.TYPE_DEPOSER):
        banc.db.ordres = []
        poser(banc.db, "o-1", type=type_, instance=CLE)
        assert refus(arreter(banc)) == (409, "Un ordre est déjà en cours sur ce serveur."), type_
    banc.db.ordres = []
    for type_ in ("rrlog", "agent-maj", "agent-version", "diagnostic", "pause-auto"):
        poser(banc.db, type_, type=type_, instance=CLE if type_ == "pause-auto" else None)
    assert arreter(banc).status_code == 201


def test_pendant_un_arret_tout_autre_ordre_du_serveur_se_refuse(banc, monkeypatch):
    """Les six poses, à la forme du tableau ; l'autre serveur n'est jamais touché."""
    pret(banc)
    autre = donner_un_jeton(banc.db, serveur_id=2, pilotage_serveur=True, ordres_annonces=",".join(agent_ordres.TYPES))
    assert envoyer_etat(banc, autre, corps_etat([instance(CLE, pilotable=True)])).status_code == 200
    ligne = banc.db.jetons[0]
    ligne.annonce_pilotage, ligne.annonce_version, ligne.annonce_le = True, "RRA-V1.8.0", T0
    designee = SimpleNamespace(version="RRA-V1.14.0", sha256="a" * 64, designee_le=T0, designee_par=ADMIN["id"])

    async def _designee(db, serveur_id):
        return designee

    async def _releases():
        return {"disponible": True, "releases": [{"version": "RRA-V1.14.0", "publiee_le": None, "sha256": "a" * 64}]}

    monkeypatch.setattr(agent, "version_designee", _designee)
    monkeypatch.setattr(agent, "lister_releases", _releases)

    def au_centre(**corps):
        return banc.centre.post(ORDRES + "?serveur=1", json=corps)

    assert banc.centre.post(ORDRES + "?serveur=1", json={
        "type": "machine-arreter", "preavis_s": 300, "joueurs_vus": 14}).status_code == 201
    commits = banc.db.commits
    gestes = {
        "charger": lambda: banc.centre.post(ORDRES + "?serveur=1", json={
            "type": "mission-charger", "instance": CLE, "mission": "m-2"}),
        "pause": lambda: au_centre(type="mission-pause", instance=CLE),
        "supprimer": lambda: au_centre(type="mission-supprimer", instance=CLE, mission="m-2"),
        "pause-auto": lambda: au_centre(type="pause-auto", instance=CLE, regle="jamais"),
        "deposer": lambda: deposer(banc, serveur=1),
        "rrlog": lambda: au_centre(type="rrlog"),
        "agent-maj": lambda: au_centre(type="agent-maj"),
        "agent-version": lambda: au_centre(type="agent-version"),
        "diagnostic": lambda: au_centre(type="diagnostic"),
        "maintenant": lambda: banc.centre.post(CENTRE + "/maintenant?serveur=1"),
        "version": lambda: banc.centre.put(CENTRE + "/version?serveur=1",
                                           json={"version": "RRA-V1.14.0", "maintenant": True}),
    }
    for nom, geste in gestes.items():
        assert refus(geste()) == EN_COURS, nom
    assert [o.type for o in banc.db.ordres] == ["machine-arreter"]
    assert banc.db.commits == commits and ligne.maintenant_le is None
    assert banc.centre.post(ORDRES + "?serveur=2", json={"type": "rrlog"}).status_code == 201
    assert banc.centre.post(ORDRES + "?serveur=2", json={"type": "mission-pause", "instance": CLE,
                                                        "attendue": "Foothold Caucasus"}).status_code == 201


def test_le_dernier_refus_du_depot_se_relit_apres_le_corps(banc, monkeypatch):
    """Un arrêt posé pendant que le fichier arrive : ni ordre, ni fichier."""
    from app.command import api as centre

    pret(banc)
    recevoir = centre._recevoir_mission

    async def _recevoir(request):
        rendu = await recevoir(request)
        poser(banc.db, "o-arret", type="machine-arreter", preavis_s=0)
        return rendu

    monkeypatch.setattr(centre, "_recevoir_mission", _recevoir)
    assert refus(deposer(banc)) == EN_COURS
    assert [o.id for o in banc.db.ordres] == ["o-arret"]


def test_depuis_discord(banc):
    """`/rr-agent rrlog` et `maj` répondent le refus, en privé ; le panneau le traduit. Rien ne se pose."""
    from test_agent_discord_missions import bouton, clic, commande, contenu, serveur

    serveur(banc.db, instances=[instance(CLE, pilotable=True, cause=None)])
    panneau = commande(banc.db, permissions="8", locale="fr")
    poser(banc.db, "o-arret", type="machine-arreter", preavis_s=300)
    for sous in ("rrlog", "maj"):
        recu = asyncio.run(agent_discord.traiter(banc.db, {
            "type": 2, "locale": "fr", "token": "t",
            "member": {"user": {"id": ADMIN["id"], "username": "a"}, "roles": [], "permissions": "8"},
            "data": {"name": "rr-agent", "type": 1, "options": [{"name": sous, "type": 1}]}}))
        assert (recu["data"]["content"], recu["data"]["flags"]) == ("Un arrêt de la machine est en cours.", 64), sous
    rep = clic(banc.db, bouton(panneau, "Pause"), permissions="8")
    assert contenu(rep).split("\n")[0] == "Un arrêt de la machine est en cours."
    assert [o.id for o in banc.db.ordres] == ["o-arret"]


# --- 4 · annuler -------------------------------------------------------------------------------------------------------------------


def test_annuler_un_arret(banc):
    jeton = pret(banc)
    # Encore `pose` : l'App annule seule.
    assert arreter(banc).status_code == 201
    assert annuler(banc, ordre(banc).id).status_code == 201
    assert [(o.type, o.etat, o.detail) for o in banc.db.ordres] == [("machine-arreter", "refuse", "annulé")]
    # Remis, en préavis : l'ordre d'annulation se pose, par une autre personne que l'auteur, une seule fois.
    banc.db.ordres = []
    assert arreter(banc).status_code == 201
    appeler(banc, jeton)
    arret = ordre(banc)
    assert avancer(banc, jeton, arret.id, "préavis").status_code == 200
    assert refus(banc.centre.post(ORDRES, json={"type": "mission-annuler", "annule": arret.id})) == (404, "Ordre inconnu.")
    personne(banc, "chef")
    assert annuler(banc, arret.id).status_code == 201
    assert (ordre(banc, "machine-annuler").annule, ordre(banc, "machine-annuler").par_id) == (arret.id, "301")
    assert refus(annuler(banc, arret.id)) == (409, "Annulation déjà demandée.")
    # Après le préavis, ou sans préavis : rien à annuler.
    banc.db.ordres = [arret]
    for etape, preavis in (("fermeture", 300), ("envoi", 300), ("preavis", 0), (None, 0)):
        arret.etape, arret.preavis_s = etape, preavis
        assert refus(annuler(banc, arret.id)) == (409, "Rien à annuler."), (etape, preavis)
    # Un autre type, un autre serveur, un identifiant inconnu.
    poser(banc.db, "o-rrlog", type="rrlog")
    poser(banc.db, "o-ailleurs", type="machine-arreter", serveur_id=2)
    for ident in ("o-rrlog", "o-ailleurs", "inconnu", None, 3):
        assert refus(annuler(banc, ident)) == (404, "Ordre inconnu."), ident


# --- 5 · « éteint » ------------------------------------------------------------------------------------------------------------------


def test_eteint_puis_revenu_a_deux_minutes(banc):
    """Chacun des quatre signes de l'agent, 1 min 59 puis 2 min après le résultat."""
    eteindre(banc)
    ligne, etat = banc.db.jetons[0], banc.db.etats[0]
    s = vu_au_centre(banc)
    assert (s["etat"], s["comptes"], s["machine_ordre"]) == ("eteint", None, None)
    assert s["eteint"] == {"le": T0.isoformat(), "par": "Kestrel"} and len(s["instances"]) == 2
    banc.horloge["t"] = T0 + 30 * MIN
    assert vu_au_centre(banc)["etat"] == "eteint"
    avant = (ligne.ordres_appel_le, ligne.dernier_envoi_le, ligne.annonce_le, etat.vu_le)
    for rang in range(4):
        for ecart, attendu in ((2 * MIN - SEC, "eteint"), (2 * MIN, "revenu")):
            signes = list(avant)
            signes[rang] = T0 + ecart
            ligne.ordres_appel_le, ligne.dernier_envoi_le, ligne.annonce_le, etat.vu_le = signes
            banc.horloge["t"] = T0 + ecart
            s = vu_au_centre(banc)
            assert (s["etat"] == "eteint") == (attendu == "eteint"), (rang, ecart, s["etat"])
            assert (s["eteint"] is None) == (attendu != "eteint"), (rang, ecart)


def test_eteint_seulement_apres_un_arret_fait_par_ce_jeton(banc):
    eteindre(banc)
    assert vu_au_centre(banc)["etat"] == "eteint"
    # Un jeton émis après le résultat : une autre installation.
    banc.db.jetons[0].emis_le = T0 + SEC
    assert vu_au_centre(banc)["etat"] == "ok"
    banc.db.jetons[0].emis_le = T0 - SEC
    # Un arrêt refusé, ou en échec, n'éteint rien.
    for statut in ("refuse", "echec"):
        ordre(banc).etat = statut
        assert vu_au_centre(banc)["etat"] == "ok", statut
    # Le dernier arrêt seul compte.
    ordre(banc).etat = "fait"
    banc.horloge["t"] = T0 + MIN
    poser(banc.db, "o-plus-tard", il_y_a=-MIN, type="machine-arreter", etat="refuse", rendu_le=T0 + MIN)
    assert vu_au_centre(banc)["etat"] == "ok"


def test_eteinte_refuse_les_gestes_sans_rien_changer_pour_discord(banc):
    eteindre(banc)
    eteinte = (409, "Machine éteinte.")
    assert refus(arreter(banc)) == eteinte
    assert refus(charger(banc)) == eteinte
    assert refus(supprimer(banc)) == eteinte
    assert refus(deposer(banc)) == eteinte
    assert refus(banc.centre.post(ORDRES, json={"type": "pause-auto", "instance": CLE, "regle": "jamais"})) == eteinte
    # L'état que lit Discord ne dit jamais « eteint ».
    lu = asyncio.run(agent_etat.vue(banc.db, T0))["serveurs"][0]
    assert lu["etat"] == "ok" and "eteint" not in lu and lu["comptes"] is not None


def test_l_arret_en_cours_au_centre(banc):
    jeton = pret(banc)
    assert vu_au_centre(banc)["machine_ordre"] is None
    assert arreter(banc, 60).status_code == 201
    arret = ordre(banc)
    attendu = {"id": arret.id, "etape": None, "preavis_s": 60, "emis_le": T0.isoformat(), "remis_le": None,
               "annulation": False}
    assert vu_au_centre(banc)["machine_ordre"] == attendu
    appeler(banc, jeton)
    avancer(banc, jeton, arret.id, "préavis")
    assert annuler(banc, arret.id).status_code == 201
    assert vu_au_centre(banc)["machine_ordre"] == {
        **attendu, "etape": "preavis", "remis_le": T0.isoformat(), "annulation": True}


# --- 6 · le journal ----------------------------------------------------------------------------------------------------------------


def test_le_journal_de_la_pose_et_du_resultat(banc):
    jeton = pret(banc)
    profil(banc, int(ADMIN["id"]), [])
    assert arreter(banc, 300, 3).status_code == 201
    assert [(j.action, j.objet, j.par_id) for j in banc.db.journal] == [
        ("agent.ordre.pose", "machine-arreter · préavis 5 min · 3 joueurs", int(ADMIN["id"]))]
    appeler(banc, jeton)
    avancer(banc, jeton, ordre(banc).id, "préavis")
    assert len(banc.db.journal) == 1      # une étape n'écrit rien
    assert rendre(banc, jeton, ordre(banc).id, {"statut": "refuse", "detail": "droit d'éteindre absent"}).status_code == 200
    assert (banc.db.journal[-1].action, banc.db.journal[-1].objet, banc.db.journal[-1].par_id) == (
        "agent.machine.rendu", "refuse · droit d'éteindre absent", int(ADMIN["id"]))
    # Sans préavis, un joueur au plus ; le serveur à partir de deux ; sans profil, rien.
    banc.db.ordres, banc.db.journal = [], []
    donner_un_jeton(banc.db, serveur_id=2)
    banc.db.etats[0].instances = [instance(CLE, joueurs=0)]
    assert banc.centre.post(ORDRES + "?serveur=1", json={
        "type": "machine-arreter", "preavis_s": 0, "joueurs_vus": 0}).status_code == 201
    assert banc.db.journal[-1].objet == "machine-arreter · sans préavis · 0 joueur · Serveur DCS"
    appeler(banc, jeton)
    del banc.db.profils[int(ADMIN["id"])]
    assert rendre(banc, jeton, ordre(banc).id, {"statut": "fait"}).status_code == 200
    assert len(banc.db.journal) == 1
    # Un ordre d'un autre type n'écrit toujours rien à son résultat.
    profil(banc, int(ADMIN["id"]), [])
    poser(banc.db, "o-rrlog", type="rrlog", etat="remis", remis_le=T0)
    assert rendre(banc, jeton, "o-rrlog", {"statut": "fait"}).status_code == 200 and len(banc.db.journal) == 1
