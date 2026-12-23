"""Lot « Le calque Battleground » (`rr-v1.3.0+20`, `rr-calque-battleground`) -- `POST /api/agent/battleground` (l'agent
du serveur DCS envoie le calque des dessins de Battleground de la coalition de l'escadre), `GET /api/calques/battleground`
(les membres le lisent) et la clé `battleground` de `GET /api/command/agent` (la ligne du Centre).

Hors ligne, sur le patron de `test_agent_reception.py` : la base est une fausse session en mémoire (`FausseBase`, étendue
à `AgentCalque`) que les dépendances de FastAPI remplacent ; la route se rejoue avec le `TestClient` de `app.main.app`, ou
directement en ASGI quand le test doit pouvoir dire que le corps n'a pas été lu. Le calque des tests est construit ici,
avec des noms inventés : rien n'est lu hors du dépôt.
"""
from __future__ import annotations

import asyncio
import gzip
import hashlib
import json
import os
import sys
import warnings
from base64 import b64encode
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import itsdangerous
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

# À son import, `starlette.testclient` émet un DeprecationWarning d'anyio : on n'ignore que celui-là.
with warnings.catch_warnings():
    warnings.simplefilter("ignore", DeprecationWarning)
    from starlette.testclient import TestClient

from sqlalchemy.exc import IntegrityError

from app import agent
from app.auth import get_current_user
from app.capabilities import require_command_access
from app.config import settings
from app.db import get_db
from app.main import app
from app.models import AgentCalque, AgentJeton, AgentServeur, CommandJournal, Profile
from test_agent_ordres import lire_les_serveurs, serveur_dcs

CHEMIN = "/api/agent/battleground"
LECTURE = "/api/calques/battleground"
ADMIN = {"id": "111", "name": "Kestrel", "roles": []}
MEMBRE = {"id": "222", "name": "Odin", "roles": []}
INVITE = {"id": "333", "name": "Visiteur", "roles": [], "invite": True}
REFUS = {"detail": "Jeton refusé."}
HORS_FORMAT = {"detail": "Calque hors format."}


def cookie_de_session(user: dict) -> str:
    """Le cookie de session d'un membre, signé comme `SessionMiddleware` le signe (la garde du corps exige une session
    aux routes du Centre ; les dépendances, elles, sont remplacées)."""
    session = {"id": user["id"], "roles": [], "exp": "2999-01-01T00:00:00+00:00"}
    donnees = b64encode(json.dumps(session).encode("utf-8"))
    return "session=" + itsdangerous.TimestampSigner(str(settings.SESSION_SECRET)).sign(donnees).decode("utf-8")


def sha(octets: bytes) -> str:
    return hashlib.sha256(octets).hexdigest()


# --- Le calque des tests : construit ici, noms inventés ----------------------------------------


def objet(i: int = 0, type_: str = "point", **plus) -> dict:
    base = {"id": f"bg-{i}", "type": type_, "name": f"Repère {i}", "color": "#3366cc"}
    if type_ == "point":
        base.update(kind="other", pos=[41.65 + i / 1000, 41.63])
    elif type_ == "zone":
        base.update(kind="lines", closed=True, points=[[41.0, 41.0], [41.1, 41.0], [41.1, 41.1]])
    else:
        base.update(center=[41.5, 41.5], radiusNm=2.5, showName=True)
    base.update(plus)
    return base


def calque(n: int = 3, serveur: str = "Serveur-Essai", maj: str = "2026-12-15T09:30:00Z", **plus) -> dict:
    types = ("point", "zone", "circle")
    return {
        "format": "dcs-layers-v1",
        "layers": [{
            "id": f"battleground-{serveur}", "name": f"Battleground · {serveur}", "visible": True,
            "source": {"kind": "battleground", "server": serveur, "updated": maj},
            "items": [objet(i, types[i % 3], author="Pseudo-Essai", note="Zone dégagée — ligne 2\nÉté ☀") for i in range(n)],
            **plus,
        }],
    }


def corps_json(doc) -> bytes:
    return json.dumps(doc, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


# --- La fausse base ---------------------------------------------------------------


class _Resultat:
    def __init__(self, lignes):
        self._lignes = lignes

    def scalars(self):
        return self

    def all(self):
        return list(self._lignes)

    def first(self):
        return self._lignes[0] if self._lignes else None


class FausseBase:
    """Une session SQLAlchemy asynchrone qui tient en mémoire : `add`, `flush` (dont le conflit d'unicité de la ligne
    unique, à la demande), `commit`, `rollback`, `get`, et les `select` que les routes émettent (jeton actif, calque,
    reçus)."""

    def __init__(self):
        self.serveurs: list = []         # lot « Plusieurs serveurs DCS » : les lignes d'`agent_serveur`
        self.jetons: list = []
        self.calques: list = []          # la table `agent_calque` : une ligne au plus
        self.en_attente: list = []
        self.profils = {int(ADMIN["id"]): SimpleNamespace(global_name="Kestrel", username="kestrel")}
        self.echecs = 0                  # les prochains `flush` lèvent un conflit d'unicité sans qu'aucune ligne n'apparaisse
        self.conflit = None              # un calque (dict) : au prochain `flush`, il vient d'être inséré par un envoi simultané
        self.sur_rollback = None         # un geste joué une fois, au prochain `rollback` (une révocation « entre-temps »)
        self.commits = 0
        self.rollbacks = 0
        self.lectures = 0                # les `select` reçus
        self.tables: set = set()
        self.exige_verrou = False        # la route d'écriture lit `agent_calque` sous `FOR UPDATE`
        self._id = 0

    def prochain(self) -> int:
        self._id += 1
        return self._id

    def add(self, obj):
        self.en_attente.append(obj)

    async def get(self, modele, cle):
        assert modele is Profile
        return self.profils.get(cle)

    async def flush(self):
        if self.echecs:
            self.echecs -= 1
            self.en_attente = []
            raise IntegrityError("INSERT INTO agent_calque", {}, Exception("duplicate key"))
        if self.conflit is not None:
            gagnant, self.conflit = self.conflit, None
            self.en_attente = []
            self.calques.append(gagnant)
            raise IntegrityError("INSERT INTO agent_calque", {}, Exception("duplicate key"))

    async def commit(self):
        for obj in self.en_attente:
            if isinstance(obj, AgentCalque):
                assert not self.calques, "une seule ligne : la contrainte `id = 1`"
                self.calques.append(obj)
            elif isinstance(obj, CommandJournal):
                pass
            else:
                raise AssertionError(type(obj))
        self.en_attente = []
        self.commits += 1

    async def rollback(self):
        self.en_attente = []
        self.rollbacks += 1
        geste, self.sur_rollback = self.sur_rollback, None
        if geste:
            geste()

    async def execute(self, instruction, parametres=None):
        entite = instruction.column_descriptions[0]["entity"]
        self.tables.add(entite.__tablename__)
        self.lectures += 1
        if entite is AgentServeur:
            return _Resultat(lire_les_serveurs(instruction, self.serveurs, self.jetons))
        if entite is AgentJeton:
            return _Resultat([j for j in self.jetons if j.revoque_le is None])
        if entite is AgentCalque:
            # A3 : la ligne unique se lit sous verrou (`SELECT … FOR UPDATE`) -- la fausse base lève sinon, mais pas la lecture du Centre.
            if self.exige_verrou and instruction._for_update_arg is None:
                raise AssertionError("le select de agent_calque doit porter FOR UPDATE")
            return _Resultat(list(self.calques))
        return _Resultat([])           # les reçus du Centre, etc. : aucun


@pytest.fixture
def banc(monkeypatch):
    """La fausse base, le réglage allumé, un client sans cookie (l'agent), un client membre ; les dépendances remplacées."""
    monkeypatch.setattr(settings, "ADMIN_IDS", ADMIN["id"])
    monkeypatch.setattr(settings, "BATTLEGROUND_LAYER_ENABLED", True)
    db = FausseBase()
    acteur = {"user": ADMIN}

    async def _db():
        return db

    async def _acces():
        return acteur["user"]

    app.dependency_overrides[get_db] = _db
    app.dependency_overrides[get_current_user] = _acces
    app.dependency_overrides[require_command_access] = _acces
    try:
        yield SimpleNamespace(
            db=db, acteur=acteur,
            client=TestClient(app, follow_redirects=False),    # l'agent : aucun cookie
            centre=TestClient(app, follow_redirects=False, headers={"cookie": cookie_de_session(ADMIN)}),
        )
    finally:
        app.dependency_overrides.clear()


def en_tant_que(banc, user: dict) -> None:
    banc.acteur["user"] = user
    banc.centre.headers["cookie"] = cookie_de_session(user)


def donner_un_jeton(db: FausseBase, revoque: bool = False) -> str:
    """Pose un jeton au registre, au serveur 1 (créé au besoin), et rend le clair."""
    clair, empreinte = agent.nouveau_jeton()
    if not db.serveurs:
        db.serveurs.append(serveur_dcs())
    db.jetons.append(
        AgentJeton(
            id=db.prochain(), serveur_id=1, empreinte=empreinte, emis_le=datetime.now(timezone.utc), emis_par=ADMIN["id"],
            revoque_le=datetime.now(timezone.utc) if revoque else None, dernier_envoi_le=None,
        )
    )
    return clair


def envoyer(banc, octets: bytes, jeton: str, *, empreinte: str | None = None, comprime: bool = True, **en_tetes):
    """Envoie `octets` (le JSON non compressé) comme l'agent : gzip, `X-RR-Sha256` du non compressé."""
    corps = gzip.compress(octets) if comprime else octets
    tetes = {
        "Authorization": f"Bearer {jeton}", "Content-Type": "application/json; charset=utf-8",
        "Content-Encoding": "gzip", "X-RR-Sha256": empreinte if empreinte is not None else sha(octets),
    }
    tetes.update(en_tetes)
    tetes = {k: v for k, v in tetes.items() if v is not None}
    return banc.client.post(CHEMIN, content=corps, headers=tetes)


def appeler_asgi(en_tetes: dict, recevoir) -> tuple[int, dict]:
    """Appelle l'application en ASGI, `recevoir` étant ce que le corps lit : permet de dire qu'il n'a pas été lu."""
    scope = {
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "POST", "scheme": "http",
        "path": CHEMIN, "raw_path": CHEMIN.encode(), "query_string": b"", "root_path": "",
        "headers": [(k.lower().encode(), v.encode()) for k, v in en_tetes.items()],
        "client": ("127.0.0.1", 50000), "server": ("testserver", 80),
    }
    reponse = {"status": None, "corps": b""}

    async def envoyer_(message):
        if message["type"] == "http.response.start":
            reponse["status"] = message["status"]
        elif message["type"] == "http.response.body":
            reponse["corps"] += message.get("body", b"")

    asyncio.run(app(scope, recevoir, envoyer_))
    return reponse["status"], json.loads(reponse["corps"] or b"{}")


async def _lit_et_leve():
    raise AssertionError("le corps a été lu")


# --- 4.1 · le jeton d'abord ---------------------------------------------------------------


def test_jeton_d_abord_corps_non_lu(banc, monkeypatch):
    valide = donner_un_jeton(banc.db)
    revoque = donner_un_jeton(banc.db, revoque=True)
    inconnu = "rra_" + "A" * 43
    octets = corps_json(calque())
    for autorisation in (None, "", f"Basic {valide}", valide, "Bearer", "Bearer abc", f"Bearer {valide[4:]}",
                         f"Bearer {inconnu}", f"Bearer {revoque}", f"bearer {valide}"):
        en_tetes = {"X-RR-Sha256": sha(octets)}
        if autorisation is not None:
            en_tetes["Authorization"] = autorisation
        r = banc.client.post(CHEMIN, content=gzip.compress(octets), headers=en_tetes)
        assert r.status_code == 401 and r.json() == REFUS, autorisation
    # Le jeton refusé : le corps n'est jamais lu, quel que soit l'état du réglage -- le jeton passe avant lui.
    for reglage in (True, False):
        monkeypatch.setattr(settings, "BATTLEGROUND_LAYER_ENABLED", reglage)
        for autorisation in (None, f"Bearer {inconnu}", f"Bearer {revoque}"):
            en_tetes = {"X-RR-Sha256": sha(octets)}
            if autorisation is not None:
                en_tetes["Authorization"] = autorisation
            assert appeler_asgi(en_tetes, _lit_et_leve) == (401, REFUS), (reglage, autorisation)
    assert not banc.db.calques and banc.db.commits == 0
    # Le jeton juste, mais tout le reste oublié : ce n'est plus un 401.
    monkeypatch.setattr(settings, "BATTLEGROUND_LAYER_ENABLED", True)
    r = banc.client.post(CHEMIN, headers={"Authorization": f"Bearer {valide}"})
    assert r.status_code == 422


# --- 4.2 · le réglage éteint ----------------------------------------------------------------


def test_reglage_eteint_403_corps_non_lu(banc, monkeypatch):
    jeton = donner_un_jeton(banc.db)
    octets = corps_json(calque())
    monkeypatch.setattr(settings, "BATTLEGROUND_LAYER_ENABLED", False)
    r = envoyer(banc, octets, jeton)
    assert r.status_code == 403 and r.json() == {"detail": "Calque non activé."}
    # Sans en-tête de sha non plus : le réglage passe avant les en-têtes, et le corps n'est pas lu.
    en_tetes = {"Authorization": f"Bearer {jeton}"}
    assert appeler_asgi(en_tetes, _lit_et_leve) == (403, {"detail": "Calque non activé."})
    assert not banc.db.calques and banc.db.commits == 0
    # Le réglage écrit au Centre vaut aussitôt : allumé, le même envoi est reçu.
    monkeypatch.setattr(settings, "BATTLEGROUND_LAYER_ENABLED", True)
    assert envoyer(banc, octets, jeton).status_code == 201


# --- 4.4 · les en-têtes ------------------------------------------------------------------------


def test_entetes_422(banc):
    jeton = donner_un_jeton(banc.db)
    octets = corps_json(calque())
    bon = sha(octets)
    for valeur in (None, "", bon.upper(), bon[:63], bon + "0", "g" * 64, " " + bon[1:], bon[:-1] + "G"):
        r = envoyer(banc, octets, jeton, empreinte=valeur) if valeur is not None else envoyer(
            banc, octets, jeton, **{"X-RR-Sha256": None})
        assert r.status_code == 422 and "detail" in r.json(), repr(valeur)
        assert jeton not in r.text
    for valeur in ("", "a", "-1", " 1", "1 ", "12345", "2001", "9999", "1.5", "0x10"):
        r = envoyer(banc, octets, jeton, **{"X-RR-Calque-Ignores": valeur})
        assert r.status_code == 422 and "detail" in r.json(), repr(valeur)
    assert not banc.db.calques
    # Les limites permises : absent (0), 0, 2000.
    assert envoyer(banc, octets, jeton).status_code == 201 and banc.db.calques[0].ignores == 0
    for valeur, attendu in (("0", 0), ("2000", 2000), ("0007", 7)):
        envoyer(banc, octets, jeton, **{"X-RR-Calque-Ignores": valeur})
        assert banc.db.calques[0].ignores == attendu
    # `Content-Type`, `Content-Encoding` et `X-RR-Agent-*` ne sont pas lus : aucun ne peut faire refuser l'envoi.
    r = envoyer(banc, octets, jeton, **{"Content-Type": "text/plain", "Content-Encoding": "identity",
                                        "X-RR-Agent-Version": "n'importe quoi", "X-RR-Agent-Mode": "?"})
    assert r.status_code == 200 and r.json() == {"statut": "inchange", "images_manquantes": []}


# --- 4.5 · le gzip ---------------------------------------------------------------------------------


def test_gzip_invalide_et_tronque_422(banc):
    jeton = donner_un_jeton(banc.db)
    octets = corps_json(calque())
    gz = gzip.compress(octets)
    for corps in (b"", b"ceci n'est pas du gzip", octets, gz[:-10], gz[:12], gz + b"zzzz", gz + gz):
        r = banc.client.post(CHEMIN, content=corps, headers={"Authorization": f"Bearer {jeton}", "X-RR-Sha256": sha(octets)})
        assert r.status_code == 422, corps[:20]
        assert jeton not in r.text
    assert not banc.db.calques and banc.db.commits == 0


# --- 4.5 · les plafonds : 1 Mio gzip, 1 Mio décompressé --------------------------------------------


def test_plafond_decompresse_et_gzip(banc):
    jeton = donner_un_jeton(banc.db)
    refus = {"detail": "Requête trop volumineuse."}
    plafond = 1_048_576
    # Pile 1 Mio décompressé (le JSON, puis des espaces) : reçu.
    base = corps_json(calque(1))
    plein = base + b" " * (plafond - len(base))
    assert len(plein) == plafond
    assert envoyer(banc, plein, jeton).status_code == 201
    # 1 Mio + 1 octet décompressé : 413, la mémoire reste bornée (la bombe : des espaces).
    trop = plein + b" "
    r = envoyer(banc, trop, jeton)
    assert r.status_code == 413 and r.json() == {"detail": "Calque décompressé trop volumineux."}
    bombe = gzip.compress(b" " * (130 * 1024 * 1024), compresslevel=9)
    assert len(bombe) < plafond
    assert envoyer(banc, b" ", jeton, comprime=False, **{"X-RR-Sha256": "0" * 64}).status_code == 422   # témoin : pas un gzip
    r = banc.client.post(CHEMIN, content=bombe, headers={"Authorization": f"Bearer {jeton}", "X-RR-Sha256": "0" * 64})
    assert r.status_code == 413
    # Le gzip dépasse 1 Mio : `Content-Length` annoncé, 413 avant toute lecture du corps...
    en_tetes = {"Authorization": f"Bearer {jeton}", "X-RR-Sha256": sha(base)}
    assert appeler_asgi({**en_tetes, "Content-Length": str(plafond + 1)}, _lit_et_leve) == (413, refus)
    # ... et, sans `Content-Length`, par morceaux : les octets se comptent à la lecture.
    gros = gzip.compress(os.urandom(plafond + 1024), compresslevel=0)
    pas = 64 * 1024
    servis = iter([gros[i:i + pas] for i in range(0, len(gros), pas)])

    async def par_morceaux():
        try:
            return {"type": "http.request", "body": next(servis), "more_body": True}
        except StopIteration:
            return {"type": "http.request", "body": b"", "more_body": False}

    assert appeler_asgi(en_tetes, par_morceaux) == (413, refus)
    assert len(banc.db.calques) == 1 and banc.db.calques[0].sha256 == sha(plein)     # seul l'envoi pile à 1 Mio a été gardé


# --- 4.6 · le sha256 ------------------------------------------------------------------------------


def test_sha_faux_422(banc):
    jeton = donner_un_jeton(banc.db)
    octets = corps_json(calque())
    autre = corps_json(calque(2))
    r = envoyer(banc, octets, jeton, empreinte=sha(autre))
    assert r.status_code == 422 and "detail" in r.json()
    r = envoyer(banc, octets, jeton, empreinte="0" * 64)
    assert r.status_code == 422
    assert not banc.db.calques and banc.db.commits == 0


# --- 4.7 · le format : une forme refusée par puce, en un test paramétré --------------------------------


def _avec(modifier):
    doc = calque()
    modifier(doc, doc["layers"][0])
    return doc


FORMES_REFUSEES = {
    "pas du JSON": b"ceci n'est pas du JSON",
    "pas de l'UTF-8": b"\xff\xfe{\"format\":\"dcs-layers-v1\"}",
    "NaN": corps_json(calque()).replace(b'"radiusNm":2.5', b'"radiusNm":NaN'),
    "Infinity": corps_json(calque()).replace(b'"radiusNm":2.5', b'"radiusNm":Infinity'),
    "-Infinity": corps_json(calque()).replace(b'"radiusNm":2.5', b'"radiusNm":-Infinity'),
    "trop profond": b"[" * 200_000 + b"]" * 200_000,
    "une liste": corps_json([calque()]),
    "le format manque": corps_json(_avec(lambda d, c: d.pop("format"))),
    "un autre format": corps_json(_avec(lambda d, c: d.update(format="dcs-layers-v2"))),
    "layers manque": corps_json(_avec(lambda d, c: d.pop("layers"))),
    "layers n'est pas une liste": corps_json(_avec(lambda d, c: d.update(layers=c))),
    "aucun calque": corps_json(_avec(lambda d, c: d.update(layers=[]))),
    "deux calques": corps_json(_avec(lambda d, c: d["layers"].append(dict(c)))),
    "le calque n'est pas un objet": corps_json(_avec(lambda d, c: d.update(layers=["battleground-x"]))),
    "id manque": corps_json(_avec(lambda d, c: c.pop("id"))),
    "id n'est pas du texte": corps_json(_avec(lambda d, c: c.update(id=12))),
    "id sans le préfixe": corps_json(_avec(lambda d, c: c.update(id="osmose-Serveur"))),
    "id de 201 caractères": corps_json(_avec(lambda d, c: c.update(id="battleground-" + "x" * 188))),
    "source manque": corps_json(_avec(lambda d, c: c.pop("source"))),
    "source n'est pas un objet": corps_json(_avec(lambda d, c: c.update(source="battleground"))),
    "kind manque": corps_json(_avec(lambda d, c: c["source"].pop("kind"))),
    "kind autre": corps_json(_avec(lambda d, c: c["source"].update(kind="olympus"))),
    "server manque": corps_json(_avec(lambda d, c: c["source"].pop("server"))),
    "server vide": corps_json(_avec(lambda d, c: c["source"].update(server=""))),
    "server n'est pas du texte": corps_json(_avec(lambda d, c: c["source"].update(server=["x"]))),
    # Les échappements `\u0000` et `\ud800` s'écrivent en ASCII : `json.loads` les accepte, `valider_calque` les refuse.
    "server avec un octet nul": json.dumps(_avec(lambda d, c: c["source"].update(server="Serveur\u0000Essai"))).encode(),
    "server avec un demi-substitut": json.dumps(_avec(lambda d, c: c["source"].update(server="Serveur\ud800Essai"))).encode(),
    "server de 201 caractères": corps_json(_avec(lambda d, c: c["source"].update(server="s" * 201))),
    "updated manque": corps_json(_avec(lambda d, c: c["source"].pop("updated"))),
    "updated n'est pas du texte": corps_json(_avec(lambda d, c: c["source"].update(updated=1765790000))),
    "updated sans Z": corps_json(_avec(lambda d, c: c["source"].update(updated="2026-12-15T09:30:00+00:00"))),
    "updated d'un autre fuseau": corps_json(_avec(lambda d, c: c["source"].update(updated="2026-12-15T09:30:00+02:00Z"))),
    "updated illisible": corps_json(_avec(lambda d, c: c["source"].update(updated="hier soirZ"))),
    "updated impossible": corps_json(_avec(lambda d, c: c["source"].update(updated="2026-13-45T25:61:00Z"))),
    "items manque": corps_json(_avec(lambda d, c: c.pop("items"))),
    "items n'est pas une liste": corps_json(_avec(lambda d, c: c.update(items={}))),
    "2001 objets": corps_json(_avec(lambda d, c: c.update(items=[objet(i) for i in range(2001)]))),
    "un objet n'est pas un objet": corps_json(_avec(lambda d, c: c["items"].append("point"))),
    "un objet sans type": corps_json(_avec(lambda d, c: c["items"][1].pop("type"))),
    "un objet de type inconnu": corps_json(_avec(lambda d, c: c["items"][1].update(type="polygon"))),
    "un type qui n'est pas du texte": corps_json(_avec(lambda d, c: c["items"][1].update(type=["point"]))),
    "side dans un objet": corps_json(_avec(lambda d, c: c["items"][0].update(side="blue"))),
    "side imbriqué": corps_json(_avec(lambda d, c: c["items"][2].update(tasks=[{"title": "t", "meta": {"side": "red"}}]))),
    "side dans une liste imbriquée": corps_json(_avec(lambda d, c: c["items"][0].update(links=[[{"side": 2}]]))),
    "side dans la source": corps_json(_avec(lambda d, c: c["source"].update(side="blue"))),
    "side au calque": corps_json(_avec(lambda d, c: c.update(side="blue"))),
    "side en tête du corps": corps_json(_avec(lambda d, c: d.update(side="blue"))),
    "avatar dans un objet": corps_json(_avec(lambda d, c: c["items"][0].update(avatar="https://exemple.invalid/a.png"))),
    "avatar imbriqué": corps_json(_avec(lambda d, c: c["items"][1].update(author={"name": "Pseudo", "avatar": "x"}))),
    "avatar dans une liste imbriquée": corps_json(_avec(lambda d, c: c["items"][2].update(tasks=[[{"avatar": None}]]))),
    "avatar au calque": corps_json(_avec(lambda d, c: c.update(avatar="x"))),
}


@pytest.mark.parametrize("nom", sorted(FORMES_REFUSEES))
def test_format_refuse_422(banc, nom):
    jeton = donner_un_jeton(banc.db)
    r = envoyer(banc, FORMES_REFUSEES[nom], jeton)
    assert r.status_code == 422 and r.json() == HORS_FORMAT, nom
    assert not banc.db.calques and banc.db.commits == 0


def test_valider_calque_pure():
    """`valider_calque` rend le serveur et le nombre d'objets, sans rien lire d'autre ; les limites permises passent."""
    assert agent.valider_calque(corps_json(calque(0, serveur="Alpha"))) == ("Alpha", 0)
    long = calque(5, serveur="s" * 200)
    long["layers"][0]["id"] = "battleground-" + "x" * 187       # l'`id` (200 au plus) et le serveur (200 au plus) se mesurent à part
    assert agent.valider_calque(corps_json(long)) == ("s" * 200, 5)
    assert agent.valider_calque(corps_json(calque(2000)))[1] == 2000
    # Les champs des objets ne sont pas vérifiés (le lecteur est tolérant) ; un mot qui ressemble à `side` passe.
    doc = calque(1)
    doc["layers"][0]["items"][0].update(pos="n'importe quoi", sidewalk=1, Avatar=2, note="side avatar", extra={"profil": 1})
    doc["layers"][0].update(id="battleground-" + "x" * 187, name=None)
    doc["layers"][0]["source"]["updated"] = "2026-12-15T09:30:00.250Z"
    assert agent.valider_calque(corps_json(doc)) == ("Serveur-Essai", 1)
    with pytest.raises(ValueError):
        agent.valider_calque(b'{"format":"dcs-layers-v1","layers":[{"x":NaN}]}')


# --- 4.9 · l'écriture : 201, 200, 201 -----------------------------------------------------------------


def test_premier_envoi_201(banc):
    jeton = donner_un_jeton(banc.db)
    octets = corps_json(calque(4, serveur="Serveur-Essai"))
    avant = datetime.now(timezone.utc)
    r = envoyer(banc, octets, jeton, **{"X-RR-Calque-Ignores": "3"})
    assert r.status_code == 201 and r.json() == {"statut": "recu", "images_manquantes": []}
    ligne = banc.db.calques[0]
    assert (ligne.id, ligne.jeton_id, ligne.sha256, ligne.serveur, ligne.objets, ligne.ignores) == (
        1, banc.db.jetons[0].id, sha(octets), "Serveur-Essai", 4, 3)
    assert ligne.contenu.encode("utf-8") == octets            # le JSON non compressé, tel que reçu
    assert avant <= ligne.recu_le <= datetime.now(timezone.utc) and ligne.change_le == ligne.recu_le
    # `dernier_envoi_le` reste l'heure du dernier `.rrlog` : il ne bouge pas.
    assert banc.db.jetons[0].dernier_envoi_le is None


def test_meme_contenu_200_change_le_inchange(banc):
    jeton = donner_un_jeton(banc.db)
    octets = corps_json(calque())
    assert envoyer(banc, octets, jeton, **{"X-RR-Calque-Ignores": "1"}).status_code == 201
    ligne = banc.db.calques[0]
    recu_0, change_0 = ligne.recu_le, ligne.change_le
    # Le jeton est remplacé entre-temps : le nouveau jeton fait le second envoi.
    for j in banc.db.jetons:
        j.revoque_le = datetime.now(timezone.utc)
    autre = donner_un_jeton(banc.db)
    r = envoyer(banc, octets, autre, **{"X-RR-Calque-Ignores": "2"})
    assert r.status_code == 200 and r.json() == {"statut": "inchange", "images_manquantes": []}
    assert len(banc.db.calques) == 1 and banc.db.calques[0] is ligne
    assert ligne.change_le == change_0                       # le contenu n'a pas changé
    assert ligne.recu_le > recu_0                            # l'heure du dernier envoi avance
    assert (ligne.ignores, ligne.jeton_id) == (2, banc.db.jetons[1].id)
    assert banc.db.jetons[0].dernier_envoi_le is None and banc.db.jetons[1].dernier_envoi_le is None


def test_contenu_change_201_tout_remplace(banc):
    jeton = donner_un_jeton(banc.db)
    premier = corps_json(calque(2, serveur="Alpha", maj="2026-12-15T09:00:00Z"))
    second = corps_json(calque(5, serveur="Bravo", maj="2026-12-15T09:05:00Z"))
    assert envoyer(banc, premier, jeton).status_code == 201
    ligne = banc.db.calques[0]
    change_0 = ligne.change_le
    r = envoyer(banc, second, jeton, **{"X-RR-Calque-Ignores": "4"})
    assert r.status_code == 201 and r.json() == {"statut": "recu", "images_manquantes": []}
    assert len(banc.db.calques) == 1
    assert (ligne.sha256, ligne.serveur, ligne.objets, ligne.ignores) == (sha(second), "Bravo", 5, 4)
    assert ligne.contenu.encode("utf-8") == second
    assert ligne.change_le > change_0 and ligne.recu_le == ligne.change_le


# --- 4.8 · le jeton relu avant l'écriture ----------------------------------------------------------------


def test_jeton_revoque_pendant_la_lecture_401(banc):
    jeton = donner_un_jeton(banc.db)
    octets = corps_json(calque())

    def revoquer_entre_temps():
        for j in banc.db.jetons:
            j.revoque_le = datetime.now(timezone.utc)

    banc.db.sur_rollback = revoquer_entre_temps          # le premier `rollback` : avant la lecture du corps
    r = envoyer(banc, octets, jeton)
    assert r.status_code == 401 and r.json() == REFUS
    assert not banc.db.calques and banc.db.commits == 0 and not banc.db.en_attente


# --- 4.9 · sûr en concurrence : jamais de 500 --------------------------------------------------------------


def _ligne_gagnante(banc, octets: bytes, jeton_id: int, **plus) -> AgentCalque:
    maintenant = datetime.now(timezone.utc) - timedelta(seconds=30)
    serveur, objets = agent.valider_calque(octets)
    return AgentCalque(id=1, jeton_id=jeton_id, sha256=sha(octets), contenu=octets.decode("utf-8"), serveur=serveur,
                       objets=objets, ignores=0, recu_le=maintenant, change_le=maintenant, **plus)


def test_envois_simultanes_jamais_500(banc):
    jeton = donner_un_jeton(banc.db)
    jeton_id = banc.db.jetons[0].id
    octets = corps_json(calque())
    # Le même contenu des deux côtés : le perdant de l'insertion reprend en mise à jour -> 200.
    banc.db.conflit = _ligne_gagnante(banc, octets, jeton_id)
    r = envoyer(banc, octets, jeton)
    assert r.status_code == 200 and r.json() == {"statut": "inchange", "images_manquantes": []}
    assert len(banc.db.calques) == 1 and banc.db.rollbacks >= 2
    # Un autre contenu : le perdant remplace la ligne du gagnant -> 201, toujours une seule ligne.
    banc.db.calques.clear()
    autre = corps_json(calque(7, serveur="Charlie"))
    banc.db.conflit = _ligne_gagnante(banc, octets, jeton_id)
    r = envoyer(banc, autre, jeton)
    assert r.status_code == 201 and r.json() == {"statut": "recu", "images_manquantes": []}
    assert len(banc.db.calques) == 1 and banc.db.calques[0].sha256 == sha(autre) and banc.db.calques[0].objets == 7


# --- 5 · GET /api/calques/battleground ----------------------------------------------------------------------


def _poser(banc, octets: bytes) -> AgentCalque:
    donner_un_jeton(banc.db)
    ligne = _ligne_gagnante(banc, octets, banc.db.jetons[0].id)
    banc.db.calques.append(ligne)
    return ligne


def test_lecture_garde_et_404(banc, monkeypatch):
    octets = corps_json(calque())
    _poser(banc, octets)
    # 401 sans session : la dépendance réelle refuse, sans cookie.
    app.dependency_overrides.pop(get_current_user)
    assert banc.client.get(LECTURE).status_code == 401
    app.dependency_overrides[get_current_user] = lambda: banc.acteur["user"]
    # Un invité n'est pas un membre : 403, sans lire la base.
    en_tant_que(banc, INVITE)
    lectures = banc.db.lectures
    r = banc.centre.get(LECTURE)
    assert r.status_code == 403 and banc.db.lectures == lectures
    # Un membre : réglage éteint -> 404 (le calque existe, mais rien n'est servi) ; allumé sans ligne -> 404.
    en_tant_que(banc, MEMBRE)
    monkeypatch.setattr(settings, "BATTLEGROUND_LAYER_ENABLED", False)
    r = banc.centre.get(LECTURE)
    assert r.status_code == 404 and r.json() == {"detail": "Aucun calque."}
    monkeypatch.setattr(settings, "BATTLEGROUND_LAYER_ENABLED", True)
    banc.db.calques.clear()
    r = banc.centre.get(LECTURE)
    assert r.status_code == 404 and r.json() == {"detail": "Aucun calque."}


def test_lecture_200_a_l_octet_etag_et_304(banc):
    en_tant_que(banc, MEMBRE)
    # Un corps que le JSON n'a pas écrit comme Python l'aurait fait : espaces, ordre des clés, accents et un caractère hors du plan de base.
    doc = calque(3)
    doc["layers"][0]["items"][0]["note"] = "Ligne 1\nÉté ☀ 𝄞 \"cité\""
    octets = json.dumps(doc, ensure_ascii=False, indent=1, sort_keys=True).encode("utf-8") + b"\n"
    _poser(banc, octets)
    r = banc.centre.get(LECTURE)
    assert r.status_code == 200 and r.content == octets
    assert r.headers["content-type"] == "application/json"
    assert r.headers["etag"] == f'"{sha(octets)}"' and r.headers["cache-control"] == "private, no-cache"
    # `If-None-Match` égal -> 304 sans corps, avec ses en-têtes ; une liste et la forme faible passent aussi.
    etiquette = r.headers["etag"]
    for propose in (etiquette, f"W/{etiquette}", f'"autre", {etiquette}'):
        r304 = banc.centre.get(LECTURE, headers={"If-None-Match": propose})
        assert r304.status_code == 304 and r304.content == b"", propose
        assert r304.headers["etag"] == etiquette and r304.headers["cache-control"] == "private, no-cache"
    for propose in ('"autre"', '""', etiquette[1:-1]):
        assert banc.centre.get(LECTURE, headers={"If-None-Match": propose}).status_code == 200, propose
    # Un envoi de l'agent change le contenu : l'ancienne étiquette ne vaut plus.
    jeton = donner_un_jeton(banc.db)
    nouveau = corps_json(calque(9, serveur="Delta"))
    assert envoyer(banc, nouveau, jeton).status_code == 201
    r = banc.centre.get(LECTURE, headers={"If-None-Match": etiquette})
    assert r.status_code == 200 and r.content == nouveau and r.headers["etag"] == f'"{sha(nouveau)}"'


# --- 6 · le Centre : la clé `battleground` de GET /api/command/agent -------------------------------------------


def test_centre_cle_battleground_trois_etats(banc, monkeypatch):
    from app.command import api as command_api

    async def _maj(db, *serveur_et_jeton):
        return {}

    monkeypatch.setattr(command_api, "_agent_maj", _maj)
    # Réglage éteint : `null`, même avec un calque en base.
    monkeypatch.setattr(settings, "BATTLEGROUND_LAYER_ENABLED", False)
    octets = corps_json(calque(6))
    _poser(banc, octets)
    banc.db.calques[0].ignores = 2
    r = banc.centre.get("/api/command/agent")
    assert r.status_code == 200 and "battleground" in r.json() and r.json()["battleground"] is None
    # Allumé, sans ligne : `{"recu_le": null}`.
    monkeypatch.setattr(settings, "BATTLEGROUND_LAYER_ENABLED", True)
    ligne = banc.db.calques.pop()
    r = banc.centre.get("/api/command/agent")
    assert r.json()["battleground"] == {"recu_le": None}
    # Allumé, avec une ligne : l'heure (ISO, UTC), le nombre d'objets, ceux que l'agent a sautés.
    banc.db.calques.append(ligne)
    r = banc.centre.get("/api/command/agent")
    attendu = ligne.recu_le.astimezone(timezone.utc).isoformat()
    assert r.json()["battleground"] == {"recu_le": attendu, "objets": 6, "ignores": 2}
    assert attendu.endswith("+00:00")


# --- Addendum 1 : A2 · A3 · A4 -------------------------------------------------------------------------------


def test_ecriture_qui_echoue_deux_fois_503(banc):
    """A2 : au second conflit, la ligne n'apparaissant toujours pas, la route rend 503 (panne passagère), jamais un 500."""
    jeton = donner_un_jeton(banc.db)
    octets = corps_json(calque())
    banc.db.echecs = 2
    r = envoyer(banc, octets, jeton)
    assert r.status_code == 503 and r.json() == {"detail": "Écriture du calque impossible, réessayer."}
    assert not banc.db.calques and banc.db.commits == 0 and not banc.db.en_attente and banc.db.rollbacks >= 3
    # Un seul échec : la reprise réussit (201).
    banc.db.echecs = 1
    assert envoyer(banc, octets, jeton).status_code == 201


def test_la_ligne_se_lit_sous_verrou(banc):
    """A3 : sans `.with_for_update()`, le `select` de la ligne `agent_calque` n'a pas de `_for_update_arg` : la base lève."""
    jeton = donner_un_jeton(banc.db)
    banc.db.exige_verrou = True
    octets = corps_json(calque())
    assert envoyer(banc, octets, jeton).status_code == 201          # premier envoi : lecture sous verrou, puis insertion
    assert envoyer(banc, octets, jeton).status_code == 200          # même contenu : lecture sous verrou, mise à jour
    assert envoyer(banc, corps_json(calque(2)), jeton).status_code == 201
    # L'épreuve de la fausse base elle-même : un `select` sans verrou la fait lever.
    from sqlalchemy import select
    with pytest.raises(AssertionError, match="FOR UPDATE"):
        asyncio.run(banc.db.execute(select(AgentCalque).where(AgentCalque.id == 1)))
    asyncio.run(banc.db.execute(select(AgentCalque).where(AgentCalque.id == 1).with_for_update()))


def test_entetes_avant_le_corps_non_lu(banc):
    """A4 : un `X-RR-Sha256` absent ou mal formé, un `X-RR-Calque-Ignores` invalide : 422 sans lire le corps."""
    jeton = donner_un_jeton(banc.db)
    base = {"Authorization": f"Bearer {jeton}"}
    bon = sha(b"x")
    cas = [
        {}, {"X-RR-Sha256": "pas-un-sha"}, {"X-RR-Sha256": bon.upper()},
        {"X-RR-Sha256": bon, "X-RR-Calque-Ignores": "abc"}, {"X-RR-Sha256": bon, "X-RR-Calque-Ignores": "2001"},
    ]
    for plus in cas:
        statut, corps = appeler_asgi({**base, **plus}, _lit_et_leve)
        assert statut == 422 and "detail" in corps, plus
    assert not banc.db.calques and banc.db.commits == 0
