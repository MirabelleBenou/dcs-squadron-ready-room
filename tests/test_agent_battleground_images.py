"""Lot « Les images du calque Battleground » (`rr-v1.3.0+43`, `rr-calque-images`) -- la Ready Room garde et sert les images
que l'agent du serveur DCS joint aux objets du calque : la clé `images` du format, la réponse `images_manquantes` du
calque, `POST /api/agent/battleground/images` (une image par requête, octets bruts), l'entretien du dossier
`_battleground/`, `GET /api/calques/battleground` (l'`url` des images détenues) et
`GET /api/calques/battleground/images/{sha256}`.

Hors ligne, sur le patron de `test_agent_battleground.py` (la fausse base, ses aides importées). `DEBRIEF_STORAGE_DIR` est un
`tmp_path` ; les images des tests sont construites ici, quelques octets avec la bonne signature : rien n'est lu hors du dépôt.
Les noms sont inventés.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from app import agent
from app.auth import get_current_user
from app.config import settings
from app.db import get_db
from app.main import app
from app.models import AgentCalque

from test_agent_battleground import (  # noqa: F401 -- `banc` est la fixture de ce module, importée
    HORS_FORMAT, INVITE, LECTURE, MEMBRE, REFUS, _lit_et_leve, _ligne_gagnante, banc, calque, corps_json,
    donner_un_jeton, en_tant_que, envoyer, objet, sha,
)

IMAGES = "/api/agent/battleground/images"
SERVIE = "/api/calques/battleground/images/"
TYPES = {"png": "image/png", "jpg": "image/jpeg", "webp": "image/webp", "gif": "image/gif"}
SIGNATURES = {
    "png": b"\x89PNG\r\n\x1a\n", "jpg": b"\xff\xd8\xff\xe0", "gif": b"GIF89a",
    "webp": b"RIFF\x24\x00\x00\x00WEBPVP8 ",
}


def image(extension: str = "png", graine: str = "a") -> bytes:
    """Une « image » de test : la signature du format, puis quelques octets qui la rendent unique."""
    return SIGNATURES[extension] + f"-essai-{extension}-{graine}".encode()


def citation(octets: bytes, extension: str = "png") -> dict:
    return {"sha256": sha(octets), "type": TYPES[extension]}


def calque_avec(*images: list[dict], **plus) -> dict:
    """Un calque de trois objets : la liste d'images donnée à chaque objet, dans l'ordre, les suivants sans `images`."""
    doc = calque(max(3, len(images)), **plus)
    for objet_, liste in zip(doc["layers"][0]["items"], images):
        objet_["images"] = liste
    return doc


@pytest.fixture
def dossier(banc, monkeypatch, tmp_path):
    """Le volume du Débrief : un `tmp_path`. Rend le dossier des images (pas encore créé)."""
    monkeypatch.setattr(settings, "DEBRIEF_STORAGE_DIR", str(tmp_path / "volume"))
    return tmp_path / "volume" / "_battleground"


def poser(banc, doc) -> str:
    """Pose le calque comme dernier calque reçu (sans passer par la route) et rend un jeton actif."""
    jeton = donner_un_jeton(banc.db)
    banc.db.calques.append(_ligne_gagnante(banc, corps_json(doc), banc.db.jetons[0].id))
    return jeton


def ranger(dossier: Path, octets: bytes, extension: str = "png", age_s: float = 0) -> Path:
    """Pose une image détenue dans le dossier, datée de `age_s` secondes en arrière."""
    dossier.mkdir(parents=True, exist_ok=True)
    chemin = dossier / f"{sha(octets)}.{extension}"
    chemin.write_bytes(octets)
    date = time.time() - age_s
    os.utime(chemin, (date, date))
    return chemin


def envoyer_image(banc, octets: bytes, jeton: str, *, empreinte: str | None = None, **en_tetes):
    tetes = {"Authorization": f"Bearer {jeton}", "Content-Type": "application/octet-stream",
             "X-RR-Sha256": empreinte if empreinte is not None else sha(octets)}
    tetes.update(en_tetes)
    return banc.client.post(IMAGES, content=octets, headers={k: v for k, v in tetes.items() if v is not None})


def appeler_asgi_image(en_tetes: dict, recevoir) -> tuple[int, dict]:
    """Appelle l'application en ASGI sur la route d'image : permet de dire que le corps n'a pas été lu."""
    scope = {
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "POST", "scheme": "http",
        "path": IMAGES, "raw_path": IMAGES.encode(), "query_string": b"", "root_path": "",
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


def fichiers(dossier: Path) -> list[str]:
    return sorted(p.name for p in dossier.iterdir()) if dossier.exists() else []


# --- type_aux_premiers_octets -----------------------------------------------------------------


def test_type_aux_premiers_octets():
    for extension in TYPES:
        assert agent.type_aux_premiers_octets(image(extension)) == extension
    assert agent.type_aux_premiers_octets(b"GIF87a" + b"\x00" * 10) == "gif"
    assert agent.type_aux_premiers_octets(b"\xff\xd8\xff") == "jpg"        # la signature seule suffit
    # Un SVG, un texte, un fichier vide : refusés, quel que soit le nom ou l'en-tête qu'on leur donne.
    svg = b'<svg xmlns="http://www.w3.org/2000/svg" width="1" height="1"><rect/></svg>'
    texte_nomme_png = "ceci est un texte, enregistré sous le nom image.png".encode()
    for octets in (svg, b"<?xml version=\"1.0\"?>" + svg, texte_nomme_png, b"", b"\x00" * 16, b"GIF88a", b"\x89PNG"):
        assert agent.type_aux_premiers_octets(octets) is None, octets[:20]
    # `RIFF` sans `WEBP` aux octets 8-11 (un WAV, un AVI) : refusé ; `WEBP` ailleurs que là : refusé.
    assert agent.type_aux_premiers_octets(b"RIFF\x24\x00\x00\x00WAVEfmt ") is None
    assert agent.type_aux_premiers_octets(b"RIFF\x24\x00\x00\x00AVI LIST") is None
    assert agent.type_aux_premiers_octets(b"RIFF" + b"WEBP" + b"\x00" * 8) is None
    assert agent.type_aux_premiers_octets(b"XXXX\x24\x00\x00\x00WEBPVP8 ") is None
    assert agent.type_aux_premiers_octets(b"RIFF\x24\x00\x00\x00WEB") is None


# --- images_citees -----------------------------------------------------------------------------


def test_images_citees_ordre_et_doublons():
    a, b, c, d = (image("png", x) for x in "abcd")
    doc = calque_avec([citation(b), citation(a)], [], [citation(c, "jpg"), citation(a), citation(b)])
    doc["layers"][0]["items"].append(objet(7, "zone"))                                  # un objet sans `images`
    doc["layers"][0]["items"].append(objet(8, "circle", images=[citation(d, "gif"), citation(d, "gif")]))
    assert agent.images_citees(corps_json(doc).decode()) == [sha(b), sha(a), sha(c), sha(d)]
    assert agent.images_citees(corps_json(calque()).decode()) == []


def test_images_citees_illisible():
    for contenu in ("", "pas du JSON", "{", "null", "[]", "12", '"texte"', "{}", '{"layers":12}', '{"layers":[12]}',
                    '{"layers":[{"items":12}]}', '{"layers":[{"items":[7,"x",null]}]}',
                    '{"layers":[{"items":[{"images":12}]}]}', '{"layers":[{"items":[{"images":[1,"x",{"sha256":4}]}]}]}',
                    "[" * 100_000 + "]" * 100_000):
        assert agent.images_citees(contenu) == [], contenu[:30]
    # Une entrée de forme étrangère est ignorée, ses voisines comptent.
    bonne = sha(image())
    contenu = json.dumps({"layers": [{"items": [{"images": [{"sha256": "XYZ"}, 5, {"sha256": bonne}]}, "x"]}]})
    assert agent.images_citees(contenu) == [bonne]


# --- valider_calque : la clé `images` --------------------------------------------------------------


def _avec_images(valeur):
    doc = calque()
    doc["layers"][0]["items"][1]["images"] = valeur
    return doc


def _bonne(i: int = 0) -> dict:
    return citation(image("png", str(i)))


FORMES_IMAGES_REFUSEES = {
    "onze éléments": _avec_images([_bonne(i) for i in range(11)]),
    "une clé url venue de l'agent": _avec_images([{**_bonne(), "url": "/api/calques/battleground/images/" + "0" * 64}]),
    "une clé url vide": _avec_images([{**_bonne(), "url": ""}]),
    "une clé en trop": _avec_images([{**_bonne(), "nom": "x"}]),
    "une clé en moins : pas de type": _avec_images([{"sha256": sha(image())}]),
    "une clé en moins : pas de sha256": _avec_images([{"type": "image/png"}]),
    "un élément vide": _avec_images([{}]),
    "un sha256 trop court": _avec_images([{"sha256": "a" * 63, "type": "image/png"}]),
    "un sha256 trop long": _avec_images([{"sha256": "a" * 65, "type": "image/png"}]),
    "un sha256 en majuscules": _avec_images([{"sha256": "A" * 64, "type": "image/png"}]),
    "un sha256 non hexadécimal": _avec_images([{"sha256": "g" * 64, "type": "image/png"}]),
    "un sha256 avec un saut de ligne": _avec_images([{"sha256": "a" * 64 + "\n", "type": "image/png"}]),
    "un sha256 qui n'est pas du texte": _avec_images([{"sha256": 12, "type": "image/png"}]),
    "un type inconnu": _avec_images([{"sha256": "a" * 64, "type": "image/svg+xml"}]),
    "un type en majuscules": _avec_images([{"sha256": "a" * 64, "type": "IMAGE/PNG"}]),
    "un type qui est une extension": _avec_images([{"sha256": "a" * 64, "type": "png"}]),
    "un type qui n'est pas du texte": _avec_images([{"sha256": "a" * 64, "type": ["image/png"]}]),
    "images n'est pas une liste": _avec_images({"sha256": "a" * 64, "type": "image/png"}),
    "images est du texte": _avec_images("image/png"),
    "images est nul": _avec_images(None),
    "images est un nombre": _avec_images(3),
    "un élément qui est du texte": _avec_images(["a" * 64]),
    "un élément qui est une liste": _avec_images([["a" * 64, "image/png"]]),
}


@pytest.mark.parametrize("nom", sorted(FORMES_IMAGES_REFUSEES))
def test_valider_calque_images_refusees(banc, nom):
    corps = corps_json(FORMES_IMAGES_REFUSEES[nom])
    with pytest.raises(ValueError):
        agent.valider_calque(corps)
    jeton = donner_un_jeton(banc.db)
    r = envoyer(banc, corps, jeton)
    assert r.status_code == 422 and r.json() == HORS_FORMAT, nom
    assert not banc.db.calques and banc.db.commits == 0


def test_valider_calque_images_permises():
    for valeur in ([], [_bonne()], [_bonne(i) for i in range(10)], [citation(image(e), e) for e in TYPES]):
        assert agent.valider_calque(corps_json(_avec_images(valeur)))[1] == 3
    # Sur tout type d'objet ; un doublon d'empreinte, et la même image à deux objets, passent (le format ne le défend pas).
    doc = calque_avec([_bonne()], [_bonne(), _bonne()], [_bonne()])
    assert agent.valider_calque(corps_json(doc)) == ("Serveur-Essai", 3)
    # `links` reste non vérifié, comme avant.
    doc["layers"][0]["items"][0]["links"] = "n'importe quoi"
    assert agent.valider_calque(corps_json(doc)) == ("Serveur-Essai", 3)


# --- Le calque : `images_manquantes` --------------------------------------------------------------------------


def test_calque_201_et_200_disent_les_images_manquantes(banc, dossier):
    jeton = donner_un_jeton(banc.db)
    a, b, c = (image("png", x) for x in "abc")
    doc = calque_avec([citation(a), citation(b)], [citation(c, "gif"), citation(a)])
    octets = corps_json(doc)
    # Rien de détenu : les trois, dans l'ordre du calque, sans doublon.
    r = envoyer(banc, octets, jeton)
    assert r.status_code == 201 and r.json() == {"statut": "recu", "images_manquantes": [sha(a), sha(b), sha(c)]}
    # `b` arrive : le même calque rend `200` et ne dit plus que `a` et `c`.
    ranger(dossier, b)
    r = envoyer(banc, octets, jeton)
    assert r.status_code == 200 and r.json() == {"statut": "inchange", "images_manquantes": [sha(a), sha(c)]}
    # Tout détenu : la liste est vide (permise) ; un calque sans image aussi.
    ranger(dossier, a)
    ranger(dossier, c, "gif")
    assert envoyer(banc, octets, jeton).json() == {"statut": "inchange", "images_manquantes": []}
    r = envoyer(banc, corps_json(calque(2)), jeton)
    assert r.status_code == 201 and r.json() == {"statut": "recu", "images_manquantes": []}
    # Un refus ne porte pas la clé.
    r = envoyer(banc, b"pas du JSON", jeton)
    assert r.status_code == 422 and "images_manquantes" not in r.json()


def test_calque_sans_dossier_ni_erreur(banc, dossier):
    """Le dossier n'existe pas encore : toutes les images citées manquent, l'envoi réussit, rien n'est créé."""
    jeton = donner_un_jeton(banc.db)
    a = image()
    r = envoyer(banc, corps_json(calque_avec([citation(a)])), jeton)
    assert r.status_code == 201 and r.json()["images_manquantes"] == [sha(a)]
    assert not dossier.exists()


# --- La route d'image, règle par règle ----------------------------------------------------------------------------


def test_image_jeton_d_abord_corps_non_lu(banc, dossier, monkeypatch):
    valide = poser(banc, calque_avec([citation(image())]))
    revoque = donner_un_jeton(banc.db, revoque=True)
    inconnu = "rra_" + "A" * 43
    empreinte = sha(image())
    for autorisation in (None, "", f"Basic {valide}", valide, "Bearer", "Bearer abc", f"Bearer {valide[4:]}",
                         f"Bearer {inconnu}", f"Bearer {revoque}", f"bearer {valide}"):
        en_tetes = {"X-RR-Sha256": empreinte}
        if autorisation is not None:
            en_tetes["Authorization"] = autorisation
        r = banc.client.post(IMAGES, content=image(), headers=en_tetes)
        assert r.status_code == 401 and r.json() == REFUS, autorisation
    # Le jeton refusé : le corps n'est jamais lu, le réglage allumé ou non -- le jeton passe avant lui.
    for reglage in (True, False):
        monkeypatch.setattr(settings, "BATTLEGROUND_LAYER_ENABLED", reglage)
        for autorisation in (None, f"Bearer {inconnu}", f"Bearer {revoque}"):
            en_tetes = {"X-RR-Sha256": empreinte}
            if autorisation is not None:
                en_tetes["Authorization"] = autorisation
            assert appeler_asgi_image(en_tetes, _lit_et_leve) == (401, REFUS), (reglage, autorisation)
    assert not dossier.exists() and banc.db.commits == 0
    # Le jeton juste, tout le reste oublié : plus un 401.
    monkeypatch.setattr(settings, "BATTLEGROUND_LAYER_ENABLED", True)
    assert banc.client.post(IMAGES, headers={"Authorization": f"Bearer {valide}"}).status_code == 422


def test_image_reglage_eteint_403_corps_non_lu(banc, dossier, monkeypatch):
    a = image()
    jeton = poser(banc, calque_avec([citation(a)]))
    monkeypatch.setattr(settings, "BATTLEGROUND_LAYER_ENABLED", False)
    r = envoyer_image(banc, a, jeton)
    assert r.status_code == 403 and r.json() == {"detail": "Calque non activé."}
    # Sans en-tête de sha non plus : le réglage passe avant les en-têtes, et le corps n'est pas lu.
    assert appeler_asgi_image({"Authorization": f"Bearer {jeton}"}, _lit_et_leve) == (403, {"detail": "Calque non activé."})
    assert fichiers(dossier) == []
    monkeypatch.setattr(settings, "BATTLEGROUND_LAYER_ENABLED", True)
    assert envoyer_image(banc, a, jeton).status_code == 201


def test_image_entete_sha_422(banc, dossier):
    a = image()
    jeton = poser(banc, calque_avec([citation(a)]))
    bon = sha(a)
    for valeur in ("", bon.upper(), bon[:63], bon + "0", "g" * 64, " " + bon[1:], bon[:-1] + "G", bon + "\n"):
        r = envoyer_image(banc, a, jeton, empreinte=valeur)
        assert r.status_code == 422 and "detail" in r.json(), repr(valeur)
        assert jeton not in r.text
    r = envoyer_image(banc, a, jeton, **{"X-RR-Sha256": None})
    assert r.status_code == 422
    # 422 sans lire le corps.
    for plus in ({}, {"X-RR-Sha256": "pas-un-sha"}, {"X-RR-Sha256": bon.upper()}):
        assert appeler_asgi_image({"Authorization": f"Bearer {jeton}", **plus}, _lit_et_leve)[0] == 422, plus
    assert fichiers(dossier) == []


def test_image_non_citee_422_corps_non_lu(banc, dossier):
    a, autre = image("png", "a"), image("png", "autre")
    en_tetes = lambda jeton, octets: {"Authorization": f"Bearer {jeton}", "X-RR-Sha256": sha(octets)}   # noqa: E731
    # Aucune ligne `agent_calque` : rien n'est cité.
    jeton = donner_un_jeton(banc.db)
    assert appeler_asgi_image(en_tetes(jeton, a), _lit_et_leve) == (422, {"detail": "Image non citée."})
    # Une ligne qui ne cite que `a` : `autre` n'est pas citée, `a` l'est.
    banc.db.calques.append(_ligne_gagnante(banc, corps_json(calque_avec([citation(a)])), banc.db.jetons[0].id))
    assert appeler_asgi_image(en_tetes(jeton, autre), _lit_et_leve) == (422, {"detail": "Image non citée."})
    r = envoyer_image(banc, autre, jeton)
    assert r.status_code == 422 and r.json() == {"detail": "Image non citée."}
    assert fichiers(dossier) == []
    assert envoyer_image(banc, a, jeton).status_code == 201
    # Une image qu'un calque plus ancien citait ne l'est plus : le dernier calque seul compte, même pour une image
    # détenue (la citation se vérifie avant « déjà là »).
    banc.db.calques[0] = _ligne_gagnante(banc, corps_json(calque_avec([citation(autre)])), banc.db.jetons[0].id)
    assert appeler_asgi_image(en_tetes(jeton, a), _lit_et_leve) == (422, {"detail": "Image non citée."})
    assert envoyer_image(banc, autre, jeton).status_code == 201


def test_image_deja_la_200_corps_non_lu(banc, dossier):
    a = image()
    jeton = poser(banc, calque_avec([citation(a)]))
    ranger(dossier, a)
    avant = fichiers(dossier)
    assert appeler_asgi_image({"Authorization": f"Bearer {jeton}", "X-RR-Sha256": sha(a)}, _lit_et_leve) == (
        200, {"statut": "deja_la"})
    r = envoyer_image(banc, "n'importe quoi, jamais lu ni comparé".encode(), jeton, empreinte=sha(a))
    assert r.status_code == 200 and r.json() == {"statut": "deja_la"}
    assert fichiers(dossier) == avant


def test_image_trop_grosse_413(banc, dossier, monkeypatch):
    a = image() + b"\x00" * 200
    jeton = poser(banc, calque_avec([citation(a)]))
    monkeypatch.setattr(agent, "PLAFOND_IMAGE", len(a) - 1)
    r = envoyer_image(banc, a, jeton)
    assert r.status_code == 413 and r.json() == {"detail": "Image trop grosse."}
    assert fichiers(dossier) == []
    # Pile au plafond : reçue.
    monkeypatch.setattr(agent, "PLAFOND_IMAGE", len(a))
    assert envoyer_image(banc, a, jeton).status_code == 201


def test_image_plafond_de_la_garde_du_corps(banc, dossier):
    """La garde (`GardeDuCorps`) plafonne le chemin exact à 8 Mio, avant la route."""
    from app import defense
    assert defense.PLAFOND_IMAGE == 8_388_608 and defense.plafond_du_corps(IMAGES) == 8_388_608
    jeton = poser(banc, calque_avec([citation(image())]))
    refus = {"detail": "Requête trop volumineuse."}
    en_tetes = {"Authorization": f"Bearer {jeton}", "X-RR-Sha256": sha(image())}
    assert appeler_asgi_image({**en_tetes, "Content-Length": str(8_388_608 + 1)}, _lit_et_leve) == (413, refus)
    pas = 1_048_576
    servis = iter([b"\x00" * pas] * 9)

    async def par_morceaux():
        try:
            return {"type": "http.request", "body": next(servis), "more_body": True}
        except StopIteration:
            return {"type": "http.request", "body": b"", "more_body": False}

    assert appeler_asgi_image(en_tetes, par_morceaux) == (413, refus)
    assert fichiers(dossier) == []


def test_image_sha_faux_422(banc, dossier):
    a, autre = image("png", "a"), image("png", "autre")
    jeton = poser(banc, calque_avec([citation(a)]))
    r = envoyer_image(banc, autre, jeton, empreinte=sha(a))       # cité, mais les octets sont d'une autre image
    assert r.status_code == 422 and "detail" in r.json()
    r = envoyer_image(banc, a, jeton, empreinte=sha(a)[:-1] + ("0" if sha(a)[-1] != "0" else "1"))      # non cité : 422 aussi
    assert r.status_code == 422
    assert fichiers(dossier) == []


def test_image_type_refuse_422(banc, dossier):
    """Le type se relit aux premiers octets : ni l'en-tête `Content-Type`, ni le `type` du calque ne comptent."""
    svg = b'<svg xmlns="http://www.w3.org/2000/svg"><rect width="1" height="1"/></svg>'
    texte = "du texte, déclaré image/png partout".encode()
    for octets in (svg, texte, b""):
        jeton = poser(banc, calque_avec([{"sha256": sha(octets), "type": "image/png"}]))
        r = envoyer_image(banc, octets, jeton, **{"Content-Type": "image/png"})
        assert r.status_code == 422 and r.json() == {"detail": "Type refusé."}, octets[:10]
        banc.db.calques.clear()
        banc.db.jetons.clear()
    assert fichiers(dossier) == []


def test_image_le_type_vient_des_octets(banc, dossier):
    """Des octets PNG, un calque qui dit JPEG, un en-tête qui dit SVG : le fichier est un `.png`."""
    a = image("png", "vrai")
    jeton = poser(banc, calque_avec([{"sha256": sha(a), "type": "image/jpeg"}]))
    r = envoyer_image(banc, a, jeton, **{"Content-Type": "image/svg+xml", "Content-Encoding": "gzip",
                                         "X-RR-Agent-Version": "n'importe quoi", "X-RR-Agent-Mode": "?"})
    assert r.status_code == 201 and r.json() == {"statut": "gardee"}
    assert fichiers(dossier) == [f"{sha(a)}.png"]
    assert (dossier / f"{sha(a)}.png").read_bytes() == a


def test_image_quota_413(banc, dossier, monkeypatch):
    a, b = image("png", "a") + b"\x00" * 100, image("jpg", "b") + b"\x00" * 100
    jeton = poser(banc, calque_avec([citation(a), citation(b, "jpg")]))
    # Le dossier tient déjà du poids : des fichiers qui ne sont pas des images détenues ne comptent pas.
    dossier.mkdir(parents=True)
    (dossier / ".tmp-gros").write_bytes(b"\x00" * 5000)
    (dossier / "notes.txt").write_bytes(b"\x00" * 5000)
    (dossier / f"{'0' * 64}.svg").write_bytes(b"\x00" * 5000)
    ranger(dossier, image("gif", "ancien") + b"\x00" * 300, "gif")
    deja = len(image("gif", "ancien") + b"\x00" * 300)
    monkeypatch.setattr(agent, "IMAGES_QUOTA", deja + len(a) + len(b) - 1)
    assert envoyer_image(banc, a, jeton).status_code == 201                           # pile sous le quota
    r = envoyer_image(banc, b, jeton)                                                 # la deuxième le dépasse d'un octet
    assert r.status_code == 413 and r.json() == {"detail": "Quota atteint."}
    assert not (dossier / f"{sha(b)}.jpg").exists()
    assert not [n for n in fichiers(dossier) if n.startswith(".tmp-") and n != ".tmp-gros"]
    monkeypatch.setattr(agent, "IMAGES_QUOTA", deja + len(a) + len(b))               # pile au quota : reçue
    assert envoyer_image(banc, b, jeton).status_code == 201


def test_image_jeton_revoque_avant_l_ecriture_401(banc, dossier):
    a = image()
    jeton = poser(banc, calque_avec([citation(a)]))

    def revoquer_entre_temps():
        for j in banc.db.jetons:
            j.revoque_le = banc.db.jetons[0].emis_le + timedelta(seconds=1)

    banc.db.sur_rollback = revoquer_entre_temps          # le premier `rollback` : avant la lecture du corps
    r = envoyer_image(banc, a, jeton)
    assert r.status_code == 401 and r.json() == REFUS
    assert [n for n in fichiers(dossier) if n != ".tmp-"] == [] and banc.db.commits == 0


def test_image_ecriture_201_puis_deja_la(banc, dossier, caplog):
    a = image("webp", "vrai")
    jeton = poser(banc, calque_avec([citation(a, "webp")]))
    with caplog.at_level("DEBUG"):
        r = envoyer_image(banc, a, jeton)
        assert r.status_code == 201 and r.json() == {"statut": "gardee"}
        # Le fichier est là, avec la bonne extension, les bons octets, et aucun temporaire ne reste.
        assert fichiers(dossier) == [f"{sha(a)}.webp"]
        assert (dossier / f"{sha(a)}.webp").read_bytes() == a
        # Le même envoi : `200 deja_la`, le fichier n'est pas touché.
        date = (dossier / f"{sha(a)}.webp").stat().st_mtime_ns
        r = envoyer_image(banc, a, jeton)
        assert r.status_code == 200 and r.json() == {"statut": "deja_la"}
        assert (dossier / f"{sha(a)}.webp").stat().st_mtime_ns == date
    # Aucune ligne de log sur ce chemin ; `dernier_envoi_le` ne bouge pas ; rien n'est écrit en base.
    assert not [e for e in caplog.records if e.name.startswith("app.agent")]
    assert banc.db.jetons[0].dernier_envoi_le is None and banc.db.commits == 0
    # Les quatre types se rangent chacun sous leur extension.
    for extension in ("png", "jpg", "gif"):
        octets = image(extension, "multi")
        banc.db.calques[0] = _ligne_gagnante(banc, corps_json(calque_avec([citation(octets, extension)])), 1)
        assert envoyer_image(banc, octets, jeton).status_code == 201
        assert (dossier / f"{sha(octets)}.{extension}").read_bytes() == octets
    assert not [n for n in fichiers(dossier) if n.startswith(".tmp-")]


def test_image_jamais_d_ecrasement_et_pannes_disque(banc, dossier, monkeypatch):
    a = image("png", "course")
    jeton = poser(banc, calque_avec([citation(a)]))
    vrai_link = os.link
    # Un envoi simultané a rangé le fichier entre-temps : `os.link` lève `FileExistsError` -> `200`, l'existant reste.
    def link_concurrent(source, cible, *args, **kw):
        Path(cible).write_bytes(b"le fichier du gagnant")
        return vrai_link(source, cible, *args, **kw)

    monkeypatch.setattr(os, "link", link_concurrent)
    r = envoyer_image(banc, a, jeton)
    assert r.status_code == 200 and r.json() == {"statut": "deja_la"}
    assert fichiers(dossier) == [f"{sha(a)}.png"] and (dossier / f"{sha(a)}.png").read_bytes() == b"le fichier du gagnant"
    (dossier / f"{sha(a)}.png").unlink()
    # Le disque refuse (le lien, l'écriture du temporaire, la création du dossier) : `503`, jamais un `500`, rien ne reste.
    def link_qui_echoue(*args, **kw):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(os, "link", link_qui_echoue)
    r = envoyer_image(banc, a, jeton)
    assert r.status_code == 503 and r.json() == {"detail": "Écriture de l'image impossible, réessayer."}
    assert fichiers(dossier) == []
    monkeypatch.setattr(os, "link", vrai_link)

    def ecriture_qui_echoue(self, *args, **kw):
        raise OSError(5, "Input/output error")

    with monkeypatch.context() as m:
        m.setattr(Path, "write_bytes", ecriture_qui_echoue)
        assert envoyer_image(banc, a, jeton).status_code == 503
    assert fichiers(dossier) == []

    def mkdir_qui_echoue(self, *args, **kw):
        raise PermissionError(13, "Permission denied")

    import shutil
    shutil.rmtree(dossier)
    with monkeypatch.context() as m:
        m.setattr(Path, "mkdir", mkdir_qui_echoue)
        r = envoyer_image(banc, a, jeton)
        assert r.status_code == 503 and r.json() == {"detail": "Écriture de l'image impossible, réessayer."}
    assert envoyer_image(banc, a, jeton).status_code == 201


# --- L'entretien --------------------------------------------------------------------------------------------------


def _age(chemin: Path) -> float:
    return time.time() - chemin.stat().st_mtime


def test_entretien_les_quatre_cas(dossier):
    citee, recente, vieille = image("png", "citee"), image("jpg", "recente"), image("gif", "vieille")
    juste_avant = image("webp", "juste-avant")
    p_citee = ranger(dossier, citee, "png", age_s=3 * 86_400)          # citée, très vieille : sa date est rafraîchie
    p_recente = ranger(dossier, recente, "jpg", age_s=3_600)           # non citée, récente : gardée
    p_juste = ranger(dossier, juste_avant, "webp", age_s=86_400 - 600)    # non citée, à dix minutes de la limite : gardée
    p_vieille = ranger(dossier, vieille, "gif", age_s=86_400 + 600)    # non citée, plus de 24 h : effacée
    vieux_tmp, jeune_tmp = dossier / ".tmp-vieux", dossier / ".tmp-jeune"
    for chemin, age in ((vieux_tmp, 7_200), (jeune_tmp, 600)):
        chemin.write_bytes(b"x")
        os.utime(chemin, (time.time() - age, time.time() - age))
    autre = dossier / "notes.txt"                                     # pas une image : jamais touché
    autre.write_bytes(b"x")
    os.utime(autre, (time.time() - 10 * 86_400,) * 2)
    svg = dossier / f"{'0' * 64}.svg"                                 # une extension que l'App ne garde pas : jamais touchée
    svg.write_bytes(b"x")
    os.utime(svg, (time.time() - 10 * 86_400,) * 2)
    agent._entretenir_les_images([sha(citee)])
    assert _age(p_citee) < 60
    assert p_recente.exists() and p_juste.exists() and 3_000 < _age(p_recente) < 4_200
    assert not p_vieille.exists()
    assert not vieux_tmp.exists() and jeune_tmp.exists()
    assert autre.exists() and svg.exists() and _age(autre) > 9 * 86_400


def test_entretien_une_image_citee_vieille_se_garde(dossier):
    a = image()
    chemin = ranger(dossier, a, age_s=30 * 86_400)
    agent._entretenir_les_images([sha(a)])
    assert chemin.exists() and _age(chemin) < 60
    # Sans citation, elle repart après la grâce : une fois rafraîchie, elle vaut 24 h de plus.
    os.utime(chemin, (time.time() - 86_400 - 60,) * 2)
    agent._entretenir_les_images([])
    assert not chemin.exists()


def test_entretien_avale_les_oserror(dossier, monkeypatch, caplog):
    agent._entretenir_les_images([])                                  # le dossier n'existe pas : rien, sans erreur
    vieille, autre = image("png", "vieille"), image("png", "autre-vieille")
    p1 = ranger(dossier, vieille, age_s=2 * 86_400)
    p2 = ranger(dossier, autre, age_s=2 * 86_400)
    vrai_unlink = Path.unlink

    def unlink_refuse_le_premier(self, *args, **kw):
        if self.name == p1.name:
            raise PermissionError(13, "Permission denied")
        return vrai_unlink(self, *args, **kw)

    with caplog.at_level("DEBUG"):
        monkeypatch.setattr(Path, "unlink", unlink_refuse_le_premier)
        agent._entretenir_les_images([])                              # un échec n'empêche pas les autres
        assert p1.exists() and not p2.exists()
        monkeypatch.undo()
        vrai_iterdir = Path.iterdir

        def iterdir_qui_echoue(self):
            raise OSError(5, "Input/output error")

        monkeypatch.setattr(Path, "iterdir", iterdir_qui_echoue)
        agent._entretenir_les_images([sha(vieille)])
        monkeypatch.setattr(Path, "iterdir", vrai_iterdir)
        monkeypatch.undo()
    assert not [e for e in caplog.records if e.name.startswith("app.agent")]      # aucune ligne de log


def test_entretien_au_fil_des_envois_du_calque(banc, dossier):
    jeton = donner_un_jeton(banc.db)
    a, vieille = image("png", "citee"), image("png", "vieille")
    p_a = ranger(dossier, a, age_s=5 * 86_400)
    p_vieille = ranger(dossier, vieille, age_s=2 * 86_400)
    octets = corps_json(calque_avec([citation(a)]))
    r = envoyer(banc, octets, jeton)                                  # 201 : l'entretien a lieu
    assert r.status_code == 201 and r.json()["images_manquantes"] == []
    assert _age(p_a) < 60 and not p_vieille.exists()
    # Le même calque (200) rafraîchit encore : c'est l'agent qui le redit toutes les cinq minutes.
    os.utime(p_a, (time.time() - 4 * 86_400,) * 2)
    r = envoyer(banc, octets, jeton)
    assert r.status_code == 200 and _age(p_a) < 60
    # Un calque refusé (hors format) n'entretient rien.
    os.utime(p_a, (time.time() - 4 * 86_400,) * 2)
    assert envoyer(banc, corps_json(_avec_images("x")), jeton).status_code == 422
    assert _age(p_a) > 3 * 86_400
    # Le calque suivant ne cite plus `a` : elle reste dans sa grâce, puis part.
    assert envoyer(banc, octets, jeton).status_code == 200 and _age(p_a) < 60
    envoyer(banc, corps_json(calque(2)), jeton)
    assert p_a.exists()
    os.utime(p_a, (time.time() - 86_400 - 60,) * 2)
    envoyer(banc, corps_json(calque(2, serveur="Autre")), jeton)
    assert not p_a.exists()


# --- GET /api/calques/battleground ----------------------------------------------------------------------------


def test_lecture_sans_image_detenue_a_l_octet(banc, dossier):
    en_tant_que(banc, MEMBRE)
    a, b = image("png", "a"), image("jpg", "b")
    doc = calque_avec([citation(a), citation(b, "jpg")])
    octets = json.dumps(doc, ensure_ascii=False, indent=1, sort_keys=True).encode("utf-8") + b"\n"
    banc.db.calques.append(_ligne_gagnante(banc, octets, donner_un_jeton(banc.db) and banc.db.jetons[0].id))
    for _ in range(2):          # sans dossier, puis avec un dossier qui ne tient que des images non citées
        r = banc.centre.get(LECTURE)
        assert r.status_code == 200 and r.content == octets
        assert r.headers["etag"] == f'"{sha(octets)}"' and r.headers["cache-control"] == "private, no-cache"
        assert r.headers["content-type"] == "application/json"
        assert banc.centre.get(LECTURE, headers={"If-None-Match": r.headers["etag"]}).status_code == 304
        ranger(dossier, image("gif", "non-citee"), "gif")


def test_lecture_avec_une_image_detenue_les_url_et_l_etag(banc, dossier):
    en_tant_que(banc, MEMBRE)
    a, b, c = image("png", "a"), image("jpg", "b"), image("webp", "c")
    doc = calque_avec([citation(a), citation(b, "jpg")], [citation(c, "webp")])
    doc["layers"][0]["items"][0]["note"] = "Été ☀ 𝄞 \"cité\"\nligne 2"
    octets = json.dumps(doc, ensure_ascii=False, indent=1).encode("utf-8")
    banc.db.calques.append(_ligne_gagnante(banc, octets, donner_un_jeton(banc.db) and banc.db.jetons[0].id))
    avant = banc.centre.get(LECTURE)
    ranger(dossier, b, "jpg")                     # seule `b` est détenue
    ranger(dossier, image("png", "non-citee"))    # détenue mais non citée : jamais d'`url`
    r = banc.centre.get(LECTURE)
    attendu = json.loads(octets)
    attendu["layers"][0]["items"][0]["images"][1]["url"] = f"/api/calques/battleground/images/{sha(b)}"
    corps = json.dumps(attendu, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    assert r.status_code == 200 and r.content == corps
    assert r.headers["content-type"] == "application/json" and r.headers["cache-control"] == "private, no-cache"
    assert r.headers["etag"] == f'"{sha(corps)}"' != avant.headers["etag"]
    lu = r.json()
    images = [i for o in lu["layers"][0]["items"] for i in o.get("images", [])]
    assert [("url" in i) for i in images] == [False, True, False]            # `a` et `c` : pas détenues, pas d'`url`
    assert lu["layers"][0]["items"][0]["note"] == "Été ☀ 𝄞 \"cité\"\nligne 2"
    # `If-None-Match` : le nouvel `ETag` -> 304 ; l'ancien (le sha du calque) -> 200.
    etiquette = r.headers["etag"]
    for propose in (etiquette, f"W/{etiquette}", f'"autre", {etiquette}'):
        r304 = banc.centre.get(LECTURE, headers={"If-None-Match": propose})
        assert r304.status_code == 304 and r304.content == b"" and r304.headers["etag"] == etiquette
        assert r304.headers["cache-control"] == "private, no-cache"
    assert banc.centre.get(LECTURE, headers={"If-None-Match": avant.headers["etag"]}).status_code == 200
    # L'arrivée d'une image change le corps sans changer le calque : l'`ETag` change.
    jeton = banc.db.jetons[0]
    ranger(dossier, a)
    r2 = banc.centre.get(LECTURE, headers={"If-None-Match": etiquette})
    assert r2.status_code == 200 and r2.headers["etag"] != etiquette
    assert [("url" in i) for o in r2.json()["layers"][0]["items"] for i in o.get("images", [])] == [True, True, False]
    assert jeton is banc.db.jetons[0]


def test_lecture_calque_ancien_aux_formes_etrangeres(banc, dossier):
    """Une ligne reçue avant la règle des images peut porter n'importe quoi sous `images` : le calque se sert, sans erreur."""
    en_tant_que(banc, MEMBRE)
    a = image()
    doc = calque(3)
    doc["layers"][0]["items"][0]["images"] = 12
    doc["layers"][0]["items"][1]["images"] = ["texte", {"sha256": 3}, citation(a)]
    doc["layers"][0]["items"][2]["images"] = {"sha256": sha(a)}
    donner_un_jeton(banc.db)
    maintenant = datetime.now(timezone.utc)
    banc.db.calques.append(AgentCalque(
        id=1, jeton_id=banc.db.jetons[0].id, sha256=sha(corps_json(doc)), contenu=corps_json(doc).decode(), serveur="Serveur-Essai",
        objets=3, ignores=0, recu_le=maintenant, change_le=maintenant))
    ranger(dossier, a)
    r = banc.centre.get(LECTURE)
    assert r.status_code == 200
    lu = r.json()["layers"][0]["items"]
    assert lu[0]["images"] == 12 and lu[1]["images"][2]["url"].endswith(sha(a)) and "url" not in lu[2]["images"]


# --- GET /api/calques/battleground/images/{sha256} -----------------------------------------------------------------


def test_service_garde_et_404(banc, dossier, monkeypatch):
    a = image()
    ranger(dossier, a)
    # 401 sans session : la dépendance réelle refuse, sans cookie.
    app.dependency_overrides.pop(get_current_user)
    r = banc.client.get(SERVIE + sha(a))
    assert r.status_code == 401
    app.dependency_overrides[get_current_user] = lambda: banc.acteur["user"]
    # Un invité n'est pas un membre : 403, sans lire la base ni le disque.
    en_tant_que(banc, INVITE)
    lectures = banc.db.lectures
    assert banc.centre.get(SERVIE + sha(a)).status_code == 403 and banc.db.lectures == lectures
    # Un membre : réglage éteint -> 404.
    en_tant_que(banc, MEMBRE)
    monkeypatch.setattr(settings, "BATTLEGROUND_LAYER_ENABLED", False)
    r = banc.centre.get(SERVIE + sha(a))
    assert r.status_code == 404 and r.json() == {"detail": "Aucune image."}
    monkeypatch.setattr(settings, "BATTLEGROUND_LAYER_ENABLED", True)
    assert banc.centre.get(SERVIE + sha(a)).status_code == 200
    # Un sha256 mal formé, ou inconnu : 404 ; jamais un chemin bâti sur autre chose que 64 hexadécimaux.
    for mauvais in (sha(a).upper(), sha(a)[:63], sha(a) + "0", "g" * 64, "a.png", sha(a) + ".png", sha(a)[:60] + "%2e%2e",
                    "..%2f..%2f" + sha(a), sha(a) + "%0a"):
        r = banc.centre.get(SERVIE + mauvais)
        assert r.status_code == 404, mauvais
        assert "/" in mauvais or "%2f" in mauvais or r.json() == {"detail": "Aucune image."}, mauvais
    inconnue = sha(image("png", "inconnue"))
    r = banc.centre.get(SERVIE + inconnue)
    assert r.status_code == 404 and r.json() == {"detail": "Aucune image."}


def test_service_200_en_tetes_et_octets(banc, dossier):
    en_tant_que(banc, MEMBRE)
    for extension, type_ in TYPES.items():
        octets = image(extension, "servie") + bytes(range(256))
        ranger(dossier, octets, extension)
        r = banc.centre.get(SERVIE + sha(octets))
        assert r.status_code == 200 and r.content == octets, extension
        assert r.headers["content-type"] == type_
        assert r.headers["x-content-type-options"] == "nosniff"
        assert r.headers["cache-control"] == "private, max-age=31536000, immutable"
    # Une image détenue que le dernier calque ne cite plus (dans sa grâce) se sert encore, sans calque en base.
    assert not banc.db.calques


def test_de_bout_en_bout_calque_image_service(banc, dossier):
    """L'agent envoie le calque, apprend ce qui manque, envoie l'image ; un membre lit le calque avec l'`url`, puis l'image."""
    a, b = image("png", "premiere"), image("jpg", "seconde")
    doc = calque_avec([citation(a), citation(b, "jpg")])
    jeton = donner_un_jeton(banc.db)
    r = envoyer(banc, corps_json(doc), jeton)
    assert r.json()["images_manquantes"] == [sha(a), sha(b)]
    assert envoyer_image(banc, a, jeton).json() == {"statut": "gardee"}
    r = envoyer(banc, corps_json(doc), jeton)
    assert r.status_code == 200 and r.json() == {"statut": "inchange", "images_manquantes": [sha(b)]}
    en_tant_que(banc, MEMBRE)
    lu = banc.centre.get(LECTURE).json()["layers"][0]["items"][0]["images"]
    assert lu == [{**citation(a), "url": SERVIE + sha(a)}, citation(b, "jpg")]
    r = banc.centre.get(lu[0]["url"])
    assert r.status_code == 200 and r.content == a and r.headers["content-type"] == "image/png"


# --- Addendum 1 : images_detenues (une lecture) et image_detenue qui n'échoue jamais ---------------------------


def test_images_detenues_une_lecture(dossier, monkeypatch):
    assert agent.images_detenues() == {}                                   # dossier absent
    pose = {}
    for extension in TYPES:
        octets = image(extension, "detenue")
        pose[sha(octets)] = ranger(dossier, octets, extension)
    # Des noms étrangers sont ignorés : temporaire, texte, extension inconnue, sha mal formé, sans extension, sous-dossier.
    (dossier / ".tmp-abc").write_bytes(b"x")
    (dossier / "notes.txt").write_bytes(b"x")
    (dossier / f"{'0' * 64}.svg").write_bytes(b"x")
    (dossier / f"{'A' * 64}.png").write_bytes(b"x")
    (dossier / f"{'1' * 63}.png").write_bytes(b"x")
    (dossier / ("2" * 64)).write_bytes(b"x")
    (dossier / f"{'3' * 64}.png.bak").write_bytes(b"x")
    (dossier / f"{'4' * 64}.png").mkdir()                                  # un nom valide, mais ce n'est pas un fichier : compté (nom seul)
    lues = agent.images_detenues()
    assert {k: v for k, v in lues.items() if k in pose} == pose
    assert set(lues) == set(pose) | {"4" * 64}
    # Une `OSError` à la lecture du dossier : `{}`, jamais une exception.
    def iterdir_qui_echoue(self):
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(Path, "iterdir", iterdir_qui_echoue)
    assert agent.images_detenues() == {}


def test_image_detenue_n_echoue_jamais(dossier, monkeypatch):
    a = image()
    ranger(dossier, a)
    assert agent.image_detenue(sha(a)) == dossier / f"{sha(a)}.png"
    assert agent.image_detenue(sha(image("png", "autre"))) is None

    def is_file_qui_echoue(self, *args, **kw):
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(Path, "is_file", is_file_qui_echoue)
    assert agent.image_detenue(sha(a)) is None


def test_une_panne_du_dossier_ne_fait_pas_de_500(banc, dossier, monkeypatch):
    """Ni l'envoi du calque ni les `GET` ne rendent un 500 quand le dossier est illisible."""
    a = image()
    doc = calque_avec([citation(a)])
    jeton = donner_un_jeton(banc.db)
    ranger(dossier, a)

    def echoue(self, *args, **kw):
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(Path, "iterdir", echoue)
    monkeypatch.setattr(Path, "is_file", echoue)
    r = envoyer(banc, corps_json(doc), jeton)
    assert r.status_code == 201 and r.json() == {"statut": "recu", "images_manquantes": [sha(a)]}
    en_tant_que(banc, MEMBRE)
    r = banc.centre.get(LECTURE)
    assert r.status_code == 200 and r.content == corps_json(doc) and "url" not in r.text
    assert banc.centre.get(SERVIE + sha(a)).status_code == 404
