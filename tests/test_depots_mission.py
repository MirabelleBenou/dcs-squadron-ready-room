"""Lot « Préparer dans Mission Generator » : le `kind` `mission` du dépôt par occurrence, le `.miz` qu'un responsable
remet à l'évènement et que les seuls responsables lisent. Hors ligne -- ni base, ni réseau, ni navigateur : la base en
mémoire et la requête de `test_depots.py` ; la garde du corps se joue par HTTP sur l'application ; les missions sont de
petites archives fabriquées ici. Aucun identifiant réel.

1. `test_deposer_relire_remplacer` -- 201, relu à l'octet, remplacé sous le même `id` ; deux responsables, deux
   missions ; hors des 30 et de `/missions/miennes` ;
2. `test_qui` -- créateur, chef, adjoint, administrateur, inscrits ou non ; les autres : 403 ;
3. `test_le_secret` -- pour un présent, la liste d'avant le dépôt à l'octet, et chaque route de son identifiant rend la
   réponse d'un identifiant inconnu, évènement privé caché compris ;
4. `test_un_chef_qui_perd_son_rang` -- sa propre mission comprise ; il la retire toujours ;
5. `test_put_prevenir_retrait` -- les réponses d'un responsable, le retrait ;
6. `test_plafond` -- annoncé puis sans `Content-Length` ; rien d'autre que le `POST` d'une mission n'ouvre 100 Mio ;
7. `test_pannes` -- client coupé, fichier qui n'en est pas un, base qui refuse, renommage qui rate ;
8. `test_droit_ou_evenement_perdu_pendant_l_envoi` ;
9. `test_aucune_connexion_tenue` -- ni pendant l'envoi, ni pendant le téléchargement ;
10. `test_purge` -- échue, sans ligne, gardée ; les `.json.gz` inchangés ;
11. `test_nom_hostile` ;
12. `test_table_trop_grosse` -- la table d'une archive au-delà de la borne, en zip simple et en ZIP64 : 422, sans
    l'ouvrir ;
13. `test_acces_perdu_pendant_l_envoi` et `test_fiche_archivee_pendant_l_envoi` : 401 ;
14. `test_un_refuse_n_ecrit_rien` -- le corps d'un non-responsable ne se lit pas.
"""
from __future__ import annotations

import asyncio
import io
import json
import struct
import sys
import uuid
import zipfile
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import unquote

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest
from starlette.requests import ClientDisconnect, Request
from starlette.testclient import TestClient

import app.auth as auth
import app.defense as defense
import app.depots as depots
from app.auth import get_current_user
from app.db import get_db
from app.main import app
from app.models import Profile, RoleCapability
from test_acces_invite import INVITE
from test_depots import (
    ABSENT, ADJOINT, ADJOINT_CLOS, ADMIN, AUJOURDHUI, CHEF, CHEF_INACTIF, CREATEUR, MAYBE, MEMBRE_ESC, NOMS, OCC, P1, P2,
    SANS, _Base, _Resultat, _deposer, _fichiers, _lire, _lister, _liste, _monde, _params, _refus, _remplacer,
    _retirer, _temporaires, _travail,
)
from test_socle_defense import _session_membre

RESPONSABLES_SEULS = ("Réservé au propriétaire de l'évènement, aux administrateurs, aux chefs d'escadrille et à leurs "
                      "adjoints")
PAS_UNE_MISSION = "Le fichier n'est pas une mission DCS (.miz)"
INCONNU = (404, "Dépôt introuvable")
TROP = "Fichier de plus de 100 Mio"
R_ACCES = "910000000000000001"   # le rôle qui ouvre l'App, factice


def _miz(texte: str = "mission = {}", entree: str = "mission", compression=zipfile.ZIP_DEFLATED) -> bytes:
    """Une petite archive au gabarit d'un `.miz` : une entrée `mission` à la racine, un voisin."""
    tampon = io.BytesIO()
    with zipfile.ZipFile(tampon, "w", compression) as archive:
        archive.writestr(entree, texte)
        archive.writestr("l10n/DEFAULT/dictionary", "dictionary = {}")
    return tampon.getvalue()


class _BaseMission(_Base):
    """La base de `test_depots.py`, qui note aussi si une connexion est empruntée, comme une session SQLAlchemy : prise
    à la première lecture, rendue au `commit`, au `rollback` ou au `close`. Les profils portent le rôle qui ouvre l'App
    (sauf ceux de `sans_acces`), leurs autres rôles, et sont archivés pour ceux de `archives`."""

    emprunt = False
    refuse = False

    async def get(self, modele, cle, **kw):
        self.emprunt = True
        if modele is Profile:
            nom, global_name = NOMS[str(cle)]
            porte = [] if cle in self.sans_acces else [R_ACCES]
            return SimpleNamespace(username=nom, global_name=global_name, roles_snapshot=porte + self.roles.get(cle, []),
                                   archived_at=AUJOURDHUI if cle in self.archives else None)
        return await super().get(modele, cle, **kw)

    async def execute(self, stmt):
        self.emprunt = True
        entite = getattr(stmt, "column_descriptions", [{}])[0].get("entity")
        if entite is RoleCapability and _params(stmt)["capability_1"] != "event.edit_any":
            return _Resultat([])   # le rôle de la porte ne porte aucune autre capacité (`planif.ami`, évènement privé)
        return await super().execute(stmt)

    async def commit(self):
        if self.refuse:
            self.ajouts.clear()
            raise RuntimeError("la base refuse la ligne")
        await super().commit()
        self.emprunt = False

    async def rollback(self):
        await super().rollback()
        self.emprunt = False

    async def close(self):
        self.ajouts.clear()
        self.emprunt = False


def _monde_mission(monkeypatch, tmp_path, **options):
    """Le monde de `test_depots.py`, plus un créateur, un chef et un adjoint. Rend (base, évènement, signaux,
    annulées)."""
    for user, nom in ((CREATEUR, "Cree"), (CHEF, "Chef_esc"), (ADJOINT, "Adjoint"), (CHEF_INACTIF, "Sommeil"),
                      (ADJOINT_CLOS, "Clos"), (MEMBRE_ESC, "Membre")):
        monkeypatch.setitem(NOMS, user["id"], (nom.lower(), nom))
    base, evenement, signaux, annulees = _monde(monkeypatch, tmp_path, createur=CREATEUR, **options)
    base.__class__ = _BaseMission
    base.roles, base.sans_acces, base.archives = {}, set(), set()
    monkeypatch.setattr(auth, "_app_access_cache", {R_ACCES})
    base.appartient(CHEF, "leader")
    base.appartient(ADJOINT, "deputy")
    base.appartient(CHEF_INACTIF, "leader", statut="sommeil")
    base.appartient(ADJOINT_CLOS, "deputy", close=True)
    base.appartient(MEMBRE_ESC, "member")
    return base, evenement, signaux, annulees


def _remettre(base, ev, user, corps=None, nom="Mission du soir"):
    statut, rendu = _deposer(base, ev, user, _miz() if corps is None else corps, kind="mission", nom=nom)
    return statut, rendu


def _envoyer(reponse, pendant=None) -> bytes:
    """Le corps d'une réponse joué en ASGI, comme par le serveur ; `pendant()` à chaque message envoyé."""
    morceaux: list[bytes] = []

    async def recevoir():
        return {"type": "http.disconnect"}

    async def envoyer(message):
        if pendant:
            pendant()
        morceaux.append(message.get("body", b""))

    # ASGI 2.4 : la réponse n'écoute pas la déconnexion, elle envoie tout.
    scope = {"type": "http", "method": "GET", "headers": [], "asgi": {"spec_version": "2.4"}}
    asyncio.run(reponse(scope, recevoir, envoyer))
    return b"".join(morceaux)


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
        corps, rang = morceaux[rang], rang + 1
        return {"type": "http.request", "body": corps, "more_body": coupe or rang < len(morceaux)}

    return Request({"type": "http", "method": "POST", "path": "/", "query_string": b"", "headers": []}, recevoir)


def _poster(base, ev, user, requete, nom="Mission du soir"):
    return asyncio.run(depots.deposer(requete, ev.id, OCC, "mission", nom, user, base))


def _appels_de_son_id(base, depot_id, user) -> list[tuple]:
    """(statut, détail) des cinq routes d'un identifiant, dans l'ordre : `GET`, `PUT`, `DELETE`, puis les deux
    `…/prevenir`."""
    corps = depots._PrevenirCorps(salon_id="1", role_id=None)
    rendus = []
    for appel in (
        lambda: _lire(base, depot_id, user),
        lambda: _remplacer(base, depot_id, user, _miz()),
        lambda: _retirer(base, depot_id, user),
        lambda: asyncio.run(depots.choix_prevenir(depot_id, user, base)),
        lambda: asyncio.run(depots.prevenir(depot_id, corps, user, base)),
    ):
        with pytest.raises(depots.HTTPException) as e:
            appel()
        rendus.append((e.value.status_code, e.value.detail))
    return rendus


# --- Déposer, relire, remplacer -----------------------------------------------------------------


def test_deposer_relire_remplacer(monkeypatch, tmp_path):
    base, ev, signaux, _ = _monde_mission(monkeypatch, tmp_path)
    premier_corps = _miz("mission = {1}")
    statut, rendu = _remettre(base, ev, CHEF, premier_corps)
    assert statut == 201 and set(rendu) == {"id", "sha256"}
    depot_id = uuid.UUID(rendu["id"])
    ligne = base.depots[depot_id]
    assert (ligne.kind, ligne.format, ligne.taille, ligne.nom) == ("mission", "miz", len(premier_corps), "Mission du soir")
    # Les octets reçus tels quels, sous `<id>.miz`, sans gzip ; aucun `.json.gz`, rien dans `_tmp/`.
    fichier = tmp_path / "depots" / f"{depot_id}.miz"
    assert fichier.read_bytes() == premier_corps and _fichiers(tmp_path) == [] and _temporaires(tmp_path) == []
    reponse = _lire(base, depot_id, CHEF)
    assert reponse.status_code == 200 and _envoyer(reponse) == premier_corps
    assert reponse.headers["content-type"] == "application/octet-stream"
    assert reponse.headers["content-disposition"] == (
        "attachment; filename=\"mission.miz\"; filename*=UTF-8''Mission%20du%20soir.miz")
    assert reponse.headers["cache-control"] == "private, no-store"
    assert reponse.headers["content-length"] == str(len(premier_corps))
    # Sans `304`, même à un `If-None-Match` de son empreinte.
    assert _lire(base, depot_id, CHEF, entetes=[("If-None-Match", f'"{rendu["sha256"]}"')]).status_code == 200

    second_corps = _miz("mission = {2}")
    statut, remplace = _remettre(base, ev, CHEF, second_corps, nom="Revue")
    assert statut == 200 and remplace["id"] == rendu["id"] and remplace["sha256"] != rendu["sha256"]
    assert (ligne.nom, ligne.taille) == ("Revue", len(second_corps))
    assert [p.name for p in (tmp_path / "depots").glob("*.miz")] == [f"{depot_id}.miz"]
    assert fichier.read_bytes() == second_corps

    # Un autre responsable a la sienne ; le travail d'un pilote vit à côté.
    statut, autre = _remettre(base, ev, ADMIN)
    assert statut == 201 and autre["id"] != rendu["id"]
    assert _deposer(base, ev, P1, _travail())[0] == 201
    assert sorted(d.kind for d in base.depots.values()) == ["mission", "mission", "travail"]
    assert len(signaux) == 4 and _temporaires(tmp_path) == []
    # Hors du plafond des 30 et des comptes de `/missions/miennes`.
    assert "mission" not in depots.KINDS_MULTIPLES
    assert asyncio.run(depots._compter_multiples(base, ev.id, OCC)) == 0


def test_qui(monkeypatch, tmp_path):
    base, ev, signaux, _ = _monde_mission(monkeypatch, tmp_path)
    # Ni présent ni inscrit d'aucune façon, sauf mention : le droit seul compte.
    for i, user in enumerate((CREATEUR, CHEF, ADJOINT, ADMIN), start=1):
        assert _remettre(base, ev, user)[0] == 201
        assert len(base.depots) == i
    base.repondre(ev, CHEF, "present")
    assert _remettre(base, ev, CHEF)[0] == 200
    signaux.clear()
    # Être présent ne suffit pas ; « peut-être », non inscrit, invité, chef d'une escadrille en sommeil, adjoint dont
    # l'appartenance est close, simple membre : refusés avant le nom comme avant le corps.
    for user in (P1, P2, MAYBE, ABSENT, SANS, INVITE, CHEF_INACTIF, ADJOINT_CLOS, MEMBRE_ESC):
        _refus(lambda: _remettre(base, ev, user, b"pas une mission", nom="  "), 403, RESPONSABLES_SEULS)
    assert len(base.depots) == 4 and signaux == [] and _temporaires(tmp_path) == []
    _refus(lambda: _remettre(base, ev, CHEF, nom="  "), 422, "Le nom doit faire de 1 à 120 caractères")
    # Les autres `kind` gardent leur ordre : un responsable non inscrit ne dépose pas un travail.
    _refus(lambda: _deposer(base, ev, CHEF_INACTIF, _travail()), 403, "Réservé aux présents de la mission")
    _refus(lambda: _deposer(base, ev, ADJOINT, _travail()), 403, "Réservé aux présents de la mission")


# --- Le secret ----------------------------------------------------------------------------------


@pytest.mark.parametrize("prive", [False, True])
def test_le_secret(monkeypatch, tmp_path, prive):
    base, ev, _, _ = _monde_mission(monkeypatch, tmp_path, prive=prive)
    _deposer(base, ev, P1, _travail())
    avant = {user["id"]: json.dumps(_liste(base, ev, user)) for user in (P1, P2, MAYBE)}
    _, rendu = _remettre(base, ev, CHEF, nom="Nom secret")
    depot_id = uuid.UUID(rendu["id"])
    for user in (P1, P2, MAYBE):
        assert json.dumps(_liste(base, ev, user)) == avant[user["id"]]
    if prive:   # l'évènement caché à ce lecteur : son 404 ne doit pas trahir qu'un dépôt existe

        async def cache(db, user):
            return user["id"] == P2["id"]

        monkeypatch.setattr(depots, "_prive_cache", cache)
    for user in (P1, P2, MAYBE, ABSENT, SANS, INVITE, CHEF_INACTIF):
        inconnu = _appels_de_son_id(base, uuid.uuid4(), user)
        assert inconnu == [INCONNU] * 5
        assert _appels_de_son_id(base, depot_id, user) == inconnu, user["id"]
    assert depot_id in base.depots and (tmp_path / "depots" / f"{depot_id}.miz").exists()


def test_un_chef_qui_perd_son_rang(monkeypatch, tmp_path):
    base, ev, _, _ = _monde_mission(monkeypatch, tmp_path)
    base.repondre(ev, CHEF, "present")
    _, sienne = _remettre(base, ev, CHEF)
    _, autre = _remettre(base, ev, ADJOINT)
    assert len(_lister(base, ev, CHEF)) == 2
    base.appartenances = [a for a in base.appartenances if a[0] != int(CHEF["id"])]
    assert _liste(base, ev, CHEF) == {"depots": [], "lecteur": True, "responsable": False}
    for rendu in (sienne, autre):
        depot_id = uuid.UUID(rendu["id"])
        _refus(lambda: _lire(base, depot_id, CHEF), *INCONNU)
        _refus(lambda: _remplacer(base, depot_id, CHEF, _miz()), *INCONNU)
        _refus(lambda: asyncio.run(depots.choix_prevenir(depot_id, CHEF, base)), *INCONNU)
    _refus(lambda: _remettre(base, ev, CHEF), 403, RESPONSABLES_SEULS)
    _refus(lambda: _retirer(base, uuid.UUID(autre["id"]), CHEF), *INCONNU)
    # La seule exception : il retire toujours la sienne.
    _retirer(base, uuid.UUID(sienne["id"]), CHEF)
    assert list(base.depots) == [uuid.UUID(autre["id"])]
    assert [p.stem for p in (tmp_path / "depots").glob("*.miz")] == [autre["id"]]


def test_put_prevenir_retrait(monkeypatch, tmp_path):
    base, ev, signaux, _ = _monde_mission(monkeypatch, tmp_path)
    corps = _miz()
    _, rendu = _remettre(base, ev, CHEF, corps)
    depot_id = uuid.UUID(rendu["id"])
    # La liste d'un responsable non inscrit : la ligne, `responsable` toujours présent.
    liste = _liste(base, ev, ADJOINT)
    assert (liste["lecteur"], liste["responsable"]) == (False, True)
    (ligne,) = liste["depots"]
    assert (ligne["kind"], ligne["format"], ligne["par"]["nom"]) == ("mission", "miz", "Chef_esc")
    assert (ligne["mien"], ligne["peut_retirer"]) == (False, True)
    assert _liste(base, ev, P1) == {"depots": [], "lecteur": True, "responsable": False}
    for user in (CHEF, ADJOINT, ADMIN):
        _refus(lambda: _remplacer(base, depot_id, user, _miz("autre")), 422,
               "Une mission se remplace par un nouveau dépôt")
    for appel in (lambda user: asyncio.run(depots.choix_prevenir(depot_id, user, base)),
                  lambda user: asyncio.run(depots.prevenir(
                      depot_id, depots._PrevenirCorps(salon_id="1"), user, base))):
        _refus(lambda: appel(CHEF), 422, "Seuls un travail et un briefing se postent sur Discord")
        _refus(lambda: appel(ADJOINT), 403, "Réservé à celui qui a déposé ce travail")
    assert (tmp_path / "depots" / f"{depot_id}.miz").read_bytes() == corps
    signaux.clear()
    _retirer(base, depot_id, ADJOINT)   # un autre responsable retire
    assert base.depots == {} and list((tmp_path / "depots").glob("*.miz")) == [] and len(signaux) == 1
    assert signaux[0][0] == ("depots", str(ev.id), OCC.isoformat())


# --- Le plafond ---------------------------------------------------------------------------------


def test_plafond(monkeypatch, tmp_path):
    base, ev, _, _ = _monde_mission(monkeypatch, tmp_path)
    chemin = f"/api/events/{ev.id}/occurrences/{OCC.isoformat()}/depots"
    cent, dix = 104_857_600, 10_485_760
    assert defense.PLAFOND_DEPOT_MISSION == cent
    assert defense.plafond_du_corps(chemin) == dix
    assert defense.plafond_du_corps(chemin, "POST", b"kind=mission&nom=x") == cent
    assert defense.plafond_du_corps(chemin, "POST", b"nom=x&kind=mission") == cent
    for requete in (b"", b"kind=travail", b"kind=Mission", b"kind=MISSION", b"kind=mission%20", b"Kind=mission",
                    b"kind=mission&kind=mission", b"kind=mission&kind=travail", b"kind=travail&kind=mission",
                    b"kind=mission&kind=", b"nom=kind%3Dmission"):
        assert defense.plafond_du_corps(chemin, "POST", requete) == dix, requete
    for methode in ("PUT", "PATCH", "DELETE"):
        assert defense.plafond_du_corps(chemin, methode, b"kind=mission") == dix
    assert defense.plafond_du_corps(f"/api/depots/{uuid.uuid4()}", "POST", b"kind=mission") == dix
    assert defense.plafond_du_corps(chemin + "/", "POST", b"kind=mission") == 8_388_608
    assert defense.plafond_du_corps("/api/events", "POST", b"kind=mission") == 8_388_608

    # Par HTTP, à travers la garde du corps : 11 Mio passent pour une mission, pas pour un travail.
    monkeypatch.setitem(app.dependency_overrides, get_current_user, lambda: CHEF)
    monkeypatch.setitem(app.dependency_overrides, get_db, lambda: base)
    client = TestClient(app)
    entetes = _session_membre()
    lourd = _miz("x" * (11 * 1024 * 1024), compression=zipfile.ZIP_STORED)
    assert len(lourd) > dix
    r = client.post(f"{chemin}?kind=mission&nom=Lourde", content=lourd, headers=entetes)
    assert r.status_code == 201, r.text
    assert (tmp_path / "depots" / f"{r.json()['id']}.miz").read_bytes() == lourd
    assert client.post(f"{chemin}?kind=travail&nom=x", content=lourd, headers=entetes).status_code == 413

    # Une valeur abaissée : annoncé, puis sans `Content-Length` ; la mission d'avant reste, sans temporaire.
    petit = _miz()
    assert client.post(f"{chemin}?kind=mission&nom=x", content=petit, headers=entetes).status_code == 200
    fichier = tmp_path / "depots" / f"{r.json()['id']}.miz"
    monkeypatch.setattr(defense, "PLAFOND_DEPOT_MISSION", len(petit))
    assert client.post(f"{chemin}?kind=mission&nom=x", content=petit, headers=entetes).status_code == 200
    trop = petit + b"\0"
    for corps in (trop, iter([petit, b"\0"])):
        r = client.post(f"{chemin}?kind=mission&nom=x", content=corps, headers=entetes)
        assert r.status_code == 413 and r.json() == {"detail": TROP}
        assert fichier.read_bytes() == petit and _temporaires(tmp_path) == []
    # La route tient le même plafond, sans la garde.
    _refus(lambda: _remettre(base, ev, CHEF, trop), 413, TROP)
    assert fichier.read_bytes() == petit and _temporaires(tmp_path) == []


# --- Les pannes ---------------------------------------------------------------------------------


def test_pannes(monkeypatch, tmp_path):
    base, ev, signaux, _ = _monde_mission(monkeypatch, tmp_path)
    corps = _miz()
    _, rendu = _remettre(base, ev, CHEF, corps)
    depot_id = uuid.UUID(rendu["id"])
    fichier = tmp_path / "depots" / f"{depot_id}.miz"
    signaux.clear()

    def intacte():
        ligne = base.depots[depot_id]
        assert len(base.depots) == 1 and (ligne.taille, ligne.sha256) == (len(corps), rendu["sha256"])
        assert fichier.read_bytes() == corps and _temporaires(tmp_path) == [] and signaux == []

    # Le client coupe au milieu.
    with pytest.raises(ClientDisconnect):
        _poster(base, ev, CHEF, _requete_jouee([corps[:10]], coupe=True))
    intacte()
    # Pas une mission : pas un zip, un zip sans `mission`, `mission` dans un dossier, un zip tronqué, un corps vide.
    for faux in (b"pas une archive", _miz(entree="autre"), _miz(entree="dossier/mission"), _miz(entree="mission/"),
                 corps[:-10], b""):
        _refus(lambda: _remettre(base, ev, CHEF, faux), 422, PAS_UNE_MISSION)
        intacte()
    # La base refuse la ligne : une ligne neuve (rien d'écrit), puis un remplacement (le fichier d'avant reste ; la
    # ligne, la base l'annule : la doublure ne le rejoue pas, elle se remet à la main).
    base.refuse = True
    with pytest.raises(RuntimeError):
        _remettre(base, ev, ADJOINT, _miz("neuve"))
    intacte()
    with pytest.raises(RuntimeError):
        _remettre(base, ev, CHEF, _miz("neuve"))
    assert fichier.read_bytes() == corps and _temporaires(tmp_path) == [] and signaux == []
    base.refuse = False
    base.depots[depot_id].taille, base.depots[depot_id].sha256 = len(corps), rendu["sha256"]

    # Le renommage rate après le commit : l'erreur ; un second dépôt répare.
    neuve = _miz("neuve")

    def en_echec(tmp, ident, suffixe):
        raise OSError("disque plein")

    with monkeypatch.context() as m:
        m.setattr(depots, "_finaliser", en_echec)
        with pytest.raises(OSError):
            _remettre(base, ev, CHEF, neuve)
    assert fichier.read_bytes() == corps and _temporaires(tmp_path) == [] and signaux == []
    assert _remettre(base, ev, CHEF, neuve)[0] == 200
    assert fichier.read_bytes() == neuve and base.depots[depot_id].taille == len(neuve)


def test_droit_ou_evenement_perdu_pendant_l_envoi(monkeypatch, tmp_path):
    base, ev, signaux, annulees = _monde_mission(monkeypatch, tmp_path)
    corps = _miz()
    moities = [corps[:20], corps[20:]]

    def perd_son_rang(rang):
        if rang:
            base.appartenances.clear()

    _refus(lambda: _poster(base, ev, CHEF, _requete_jouee(moities, pendant=perd_son_rang)), 403, RESPONSABLES_SEULS)
    # Un droit qui tient à un rôle du profil : il se relit, pas celui du début de la requête.
    base.roles_edit_any = {"910000000000000050"}
    editeur = {"id": ADJOINT_CLOS["id"], "roles": ["910000000000000050"]}
    base.roles = {int(editeur["id"]): ["910000000000000050"]}

    def perd_son_role(rang):
        if rang:
            base.roles = {}

    _refus(lambda: _poster(base, ev, editeur, _requete_jouee(moities, pendant=perd_son_role)), 403,
           RESPONSABLES_SEULS)
    base.roles = {int(editeur["id"]): ["910000000000000050"]}
    assert _poster(base, ev, editeur, _requete_jouee(moities)).status_code == 201
    base.depots.clear()
    signaux.clear()
    for f in (tmp_path / "depots").glob("*.miz"):
        f.unlink()

    def annule(rang):
        if rang:
            annulees.add((ev.id, OCC))

    _refus(lambda: _poster(base, ev, CREATEUR, _requete_jouee(moities, pendant=annule)), 404,
           "Occurrence introuvable ou annulée")
    annulees.clear()

    def supprime(rang):
        if rang:
            base.events.clear()

    _refus(lambda: _poster(base, ev, CREATEUR, _requete_jouee(moities, pendant=supprime)), 404,
           "Évènement introuvable")
    assert base.depots == {} and signaux == [] and _temporaires(tmp_path) == []
    assert list((tmp_path / "depots").glob("*.miz")) == []


def test_aucune_connexion_tenue(monkeypatch, tmp_path):
    base, ev, _, _ = _monde_mission(monkeypatch, tmp_path)
    corps = _miz("x" * 200_000, compression=zipfile.ZIP_STORED)
    morceaux = [corps[i:i + 65536] for i in range(0, len(corps), 65536)]
    pendant_envoi: list[bool] = []
    requete = _requete_jouee(morceaux, pendant=lambda _rang: pendant_envoi.append(base.emprunt))
    reponse = _poster(base, ev, CHEF, requete)
    assert reponse.status_code == 201 and pendant_envoi == [False] * len(morceaux) and len(morceaux) > 1

    depot_id = uuid.UUID(json.loads(reponse.body)["id"])
    reponse = _lire(base, depot_id, CHEF)
    pendant_lecture: list[bool] = []
    assert _envoyer(reponse, pendant=lambda: pendant_lecture.append(base.emprunt)) == corps
    assert pendant_lecture and not any(pendant_lecture)


# --- La purge et les noms -----------------------------------------------------------------------


def test_purge(monkeypatch, tmp_path):
    base, ev, _, _ = _monde_mission(monkeypatch, tmp_path)
    ids = {nom: uuid.UUID(_remettre(base, ev, user)[1]["id"])
           for nom, user in (("echue", CHEF), ("gardee", ADJOINT))}
    base.depots[ids["echue"]].occ_date = AUJOURDHUI - timedelta(days=31)
    base.depots[ids["gardee"]].occ_date = AUJOURDHUI - timedelta(days=30)
    travail = uuid.UUID(_deposer(base, ev, P1, _travail())[1]["id"])
    dossier = tmp_path / "depots"
    json_avant = (dossier / f"{travail}.json.gz").read_bytes()
    sans_ligne = dossier / f"{uuid.uuid4()}.miz"
    sans_ligne.write_bytes(_miz())
    etranger = dossier / "notes.miz"
    etranger.write_bytes(b"x")
    assert asyncio.run(depots.purger_depots(base, AUJOURDHUI)) == (1, 1)
    assert set(base.depots) == {ids["gardee"], travail}
    assert sorted(p.name for p in dossier.glob("*.miz")) == sorted([f"{ids['gardee']}.miz", "notes.miz"])
    assert (dossier / f"{travail}.json.gz").read_bytes() == json_avant and _fichiers(tmp_path) != []


@pytest.mark.parametrize("nom, attendu", [
    ('Le "gros" raid\r\nX-Essai: 1', "Le _gros_ raid__X-Essai_ 1.miz"),
    ("a/b\\c; filename=autre.exe", "a_b_c; filename=autre.exe.miz"),
    ("Opération Éclair.MIZ", "Opération Éclair.MIZ"),
    ("...", "mission.miz"),
])
def test_nom_hostile(monkeypatch, tmp_path, nom, attendu):
    base, ev, _, _ = _monde_mission(monkeypatch, tmp_path)
    _, rendu = _remettre(base, ev, CHEF, nom=nom)
    entete = _lire(base, uuid.UUID(rendu["id"]), CHEF).headers["content-disposition"]
    debut = "attachment; filename=\"mission.miz\"; filename*=UTF-8''"
    assert entete.startswith(debut)
    code = entete[len(debut):]
    assert code.isascii() and not set(code) & set(' ";\'\r\n/\\') and unquote(code) == attendu


# --- La table de l'archive ----------------------------------------------------------------------


def test_table_trop_grosse(monkeypatch, tmp_path):
    base, ev, _, _ = _monde_mission(monkeypatch, tmp_path)
    simple = _miz()
    with monkeypatch.context() as m:   # une fin d'archive ZIP64, sans les 65 536 entrées qui l'imposeraient
        m.setattr(zipfile, "ZIP_FILECOUNT_LIMIT", 0)
        zip64 = _miz()
    assert b"PK\x06\x06" in zip64 and b"PK\x06\x06" not in simple
    # La taille de la table, au champ de l'enregistrement de fin classique ; en ZIP64 ce champ ment ensuite (zéro),
    # seul l'enregistrement ZIP64, que `ZipFile` utilise, dit vrai.
    tables = [struct.unpack("<I", corps[-10:-6])[0] for corps in (simple, zip64)]
    zip64 = zip64[:-10] + struct.pack("<I", 0) + zip64[-6:]
    ouvertes: list = []
    for corps, table in zip((simple, zip64), tables):
        monkeypatch.setattr(depots, "TABLE_MISSION_MAX", table)   # à la borne : reçue
        statut, rendu = _remettre(base, ev, CHEF, corps)
        assert statut in (200, 201)
        monkeypatch.setattr(depots, "TABLE_MISSION_MAX", table - 1)
        with monkeypatch.context() as m:
            m.setattr(zipfile, "ZipFile", lambda *a, **k: ouvertes.append(a))
            _refus(lambda: _remettre(base, ev, CHEF, corps), 422, PAS_UNE_MISSION)
        assert ouvertes == [] and _temporaires(tmp_path) == []
        assert (tmp_path / "depots" / f"{rendu['id']}.miz").read_bytes() == corps


# --- L'accès, relu après la réception -----------------------------------------------------------


def _refuse_apres_envoi(base, ev, signaux, tmp_path, perd):
    """Le chef a déjà une mission ; `perd()` au milieu du second envoi : 401, la première intacte, aucun temporaire."""
    premiere = _miz("mission = {1}")
    statut, rendu = _remettre(base, ev, CHEF, premiere)
    assert statut == 201
    signaux.clear()
    corps = _miz("mission = {2}")
    requete = _requete_jouee([corps[:20], corps[20:]], pendant=lambda rang: rang and perd())
    _refus(lambda: _poster(base, ev, CHEF, requete), 401, "Accès retiré")
    assert (tmp_path / "depots" / f"{rendu['id']}.miz").read_bytes() == premiere
    assert base.depots[uuid.UUID(rendu["id"])].sha256 == rendu["sha256"] and len(base.depots) == 1
    assert signaux == [] and _temporaires(tmp_path) == []


def test_acces_perdu_pendant_l_envoi(monkeypatch, tmp_path):
    base, ev, signaux, annulees = _monde_mission(monkeypatch, tmp_path)

    def perd():
        base.sans_acces.add(int(CHEF["id"]))
        annulees.add((ev.id, OCC))   # l'accès se relit avant l'occurrence : 401, et non 404

    _refuse_apres_envoi(base, ev, signaux, tmp_path, perd)


def test_fiche_archivee_pendant_l_envoi(monkeypatch, tmp_path):
    base, ev, signaux, _ = _monde_mission(monkeypatch, tmp_path)
    # Sans le rôle de la porte, il n'entre que par l'ouverture à tout le serveur, fermée à une fiche archivée.
    monkeypatch.setattr(auth, "_acces_serveur_cache", True)
    base.sans_acces.add(int(CHEF["id"]))
    _refuse_apres_envoi(base, ev, signaux, tmp_path, lambda: base.archives.add(int(CHEF["id"])))


def test_un_refuse_n_ecrit_rien(monkeypatch, tmp_path):
    base, ev, signaux, _ = _monde_mission(monkeypatch, tmp_path)

    def lu(_rang):
        raise AssertionError("le corps d'un refusé ne se lit pas")

    for user in (P1, SANS):   # un présent, un non-inscrit
        requete = _requete_jouee([_miz()], pendant=lu)
        _refus(lambda: _poster(base, ev, user, requete), 403, RESPONSABLES_SEULS)
    assert base.depots == {} and signaux == []
    assert [p for p in (tmp_path / "depots").rglob("*")] == []
