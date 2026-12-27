"""Lot « Les photos des points » (rr-v2.0.1+25) : recevoir, garder, servir et purger la photo qu'un membre joint à un
point du Route Planner. Sans base ni réseau : les images se fabriquent ici avec Pillow, le stockage va dans
`tmp_path`, les routes se jouent avec le `TestClient` sur `app.main.app` (le lifespan ne tourne pas), et la session
rendue par `get_current_user` est une doublure là où la vraie lirait la base."""
from __future__ import annotations

import asyncio
import hashlib
import io
import json
import logging
import os
import struct
import sys
import threading
import time
import warnings
from base64 import b64encode
from datetime import date, datetime, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

# À son import, `starlette.testclient` émet un DeprecationWarning d'anyio : il
# fausserait la ligne de `pytest`. On n'ignore que celui-là.
with warnings.catch_warnings():
    warnings.simplefilter("ignore", DeprecationWarning)
    from starlette.testclient import TestClient

import itsdangerous
from PIL import Image, ImageCms, ImageFile

from app import depots, discord_rsvp, photos
from app.auth import get_current_user
from app.config import settings
from app.debrief import routes_seance
from app.main import app

MEMBRE = {"id": "198347261540937728", "name": "Kestrel", "roles": [], "lang": "fr"}
INVITE = {"id": "402871516337258497", "name": "Tobias", "roles": [], "lang": "fr", "invite": True}
# Les segments qu'une photo gardée porte avant ses données : JFIF, quantification, image, Huffman.
SEGMENTS_PERMIS = {0xE0, 0xDB, 0xC0, 0xC4}
JOUR = 86_400


# --- Les doublures et les images --------------------------------------------------------------


@pytest.fixture(autouse=True)
def stockage(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "DEPOT_STORAGE_DIR", str(tmp_path))
    monkeypatch.setattr(settings, "MODE_DEMO", False)
    yield tmp_path / "_photos"
    app.dependency_overrides.pop(get_current_user, None)


def _cookie(session: dict) -> dict:
    donnees = b64encode(json.dumps(session).encode("utf-8"))
    signe = itsdangerous.TimestampSigner(str(settings.SESSION_SECRET)).sign(donnees).decode("utf-8")
    return {"cookie": f"session={signe}"}


def client_de(user: dict | None) -> TestClient:
    """Un client dont la session est celle de `user` (rien : sans session)."""
    entetes = {}
    if user is not None:
        app.dependency_overrides[get_current_user] = lambda: user
        session = {"id": user["id"], "roles": [], "exp": "2999-01-01T00:00:00+00:00"}
        if user.get("invite"):
            session["invite"] = True
        entetes = _cookie(session)
    return TestClient(app, follow_redirects=False, headers=entetes)


def jpeg(largeur: int = 40, hauteur: int = 30, mode: str = "RGB", couleur=None, **options) -> bytes:
    if couleur is None:
        couleur = {"RGB": (200, 40, 40), "L": 128, "CMYK": (0, 120, 200, 10)}[mode]
    sortie = io.BytesIO()
    Image.new(mode, (largeur, hauteur), couleur).save(sortie, "JPEG", **options)
    return sortie.getvalue()


def jpeg_bavard() -> bytes:
    """Une photo couchée (orientation 6) qui dit où et avec quoi elle a été prise."""
    exif = Image.Exif()
    exif[0x0112] = 6
    exif[0x010F] = "Appareil d'essai"
    exif[0x8825] = {1: "N", 2: (48.0, 51.0, 30.0), 3: "E", 4: (2.0, 17.0, 40.0)}
    return jpeg(
        64, 48, exif=exif.tobytes(), xmp=b"<x:xmpmeta>position</x:xmpmeta>",
        icc_profile=ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes(), comment=b"commentaire",
    )


def segments(octets: bytes) -> list[int]:
    """Les marqueurs des segments d'un JPEG, jusqu'aux données."""
    assert octets[:2] == b"\xff\xd8"
    marqueurs, i = [], 2
    while True:
        assert octets[i] == 0xFF
        marqueur = octets[i + 1]
        if marqueur == 0xDA:
            return marqueurs
        marqueurs.append(marqueur)
        i += 2 + struct.unpack(">H", octets[i + 2:i + 4])[0]


def taille(octets: bytes) -> tuple[int, int]:
    with Image.open(io.BytesIO(octets)) as image:
        return image.size


def vieillir(chemin: Path, secondes: float) -> float:
    date_posee = time.time() - secondes
    os.utime(chemin, (date_posee, date_posee))
    return chemin.stat().st_mtime


def contenu(dossier: Path) -> list[str]:
    return sorted(c.name for c in dossier.iterdir()) if dossier.is_dir() else []


def envoyer(client: TestClient, octets: bytes):
    return client.post("/api/photos", content=octets, headers={"content-type": "image/jpeg"})


class _Requete:
    """Ce que la route de dépôt attend d'une requête, appelée sans le serveur."""

    def __init__(self, *morceaux: bytes, faits: list | None = None):
        self.morceaux, self.faits = morceaux, faits if faits is not None else []

    async def stream(self):
        for morceau in self.morceaux:
            self.faits.append("lecture")
            yield morceau


class _Session:
    def __init__(self, faits: list | None = None):
        self.faits = faits if faits is not None else []

    async def rollback(self):
        self.faits.append("rendue")


def deposer_sans_serveur(requete: _Requete, session: _Session | None = None):
    return photos.recevoir_une_photo(requete, MEMBRE, session or _Session())


# --- Le nettoyage -----------------------------------------------------------------------------


def test_nettoyer_ote_toute_metadonnee_et_redresse():
    source = jpeg_bavard()
    assert {0xE1, 0xE2, 0xFE} <= set(segments(source))
    propre = photos.nettoyer(source)
    assert set(segments(propre)) == SEGMENTS_PERMIS
    assert taille(propre) == (48, 64)
    with Image.open(io.BytesIO(propre)) as image:
        assert not dict(image.getexif())
        assert image.mode == "RGB"


@pytest.mark.parametrize("avant, apres", [((4000, 3000), (1600, 1200)), ((3000, 4000), (1200, 1600)), ((40, 30), (40, 30))])
def test_nettoyer_reduit_sans_agrandir(avant, apres):
    assert taille(photos.nettoyer(jpeg(*avant))) == apres


@pytest.mark.parametrize("mode", ["L", "CMYK"])
def test_nettoyer_convertit_en_rvb(mode):
    with Image.open(io.BytesIO(photos.nettoyer(jpeg(mode=mode)))) as image:
        assert image.mode == "RGB"


def _png() -> bytes:
    sortie = io.BytesIO()
    Image.new("RGB", (8, 8)).save(sortie, "PNG")
    return sortie.getvalue()


@pytest.mark.parametrize("octets", [
    b"",
    jpeg(600, 400)[: len(jpeg(600, 400)) // 2],
    _png(),
    b'<svg xmlns="http://www.w3.org/2000/svg" width="8" height="8"/>',
], ids=["vide", "tronquee", "png", "svg"])
def test_nettoyer_refuse(octets):
    with pytest.raises(photos.PhotoIllisible):
        photos.nettoyer(octets)


def _annonce(largeur: int, hauteur: int) -> bytes:
    """Un petit JPEG dont l'en-tête annonce d'autres dimensions."""
    octets = bytearray(jpeg(8, 8))
    debut = octets.index(b"\xff\xc0")
    octets[debut + 5:debut + 9] = struct.pack(">HH", hauteur, largeur)
    return bytes(octets)


@pytest.mark.parametrize("dimensions", [(4097, 4096), (9000, 9000), (30000, 30000)])
def test_nettoyer_refuse_les_dimensions_avant_de_decoder(dimensions, monkeypatch):
    decodages = []
    monkeypatch.setattr(ImageFile.ImageFile, "load", lambda self: decodages.append(1))
    with pytest.raises(photos.PhotoIllisible):
        photos.nettoyer(_annonce(*dimensions))
    assert not decodages


def test_nettoyer_accepte_la_limite_exacte_des_pixels():
    assert taille(photos.nettoyer(jpeg(4096, 4096))) == (1600, 1600)


def _a_passes(nombre: int) -> bytes:
    """Un JPEG d'une seule passe dont les octets portent `nombre` marqueurs `FF DA` (le reste dans un commentaire)."""
    octets = jpeg(comment=b"\xff\xda" * (nombre - 1))
    assert octets.count(b"\xff\xda") == nombre
    return octets


def test_nettoyer_borne_le_nombre_de_passes(monkeypatch):
    assert taille(photos.nettoyer(_a_passes(100))) == (40, 30)
    progressif = jpeg(64, 48, progressive=True)
    assert 1 < progressif.count(b"\xff\xda") < 100
    assert taille(photos.nettoyer(progressif)) == (64, 48)
    trop = _a_passes(101)
    decodages = []
    monkeypatch.setattr(ImageFile.ImageFile, "load", lambda self: decodages.append(1))
    with pytest.raises(photos.PhotoIllisible):
        photos.nettoyer(trop)
    assert not decodages


def test_nettoyer_rend_toujours_les_memes_octets():
    source = jpeg_bavard()
    assert photos.nettoyer(source) == photos.nettoyer(source)


# --- Le dépôt ----------------------------------------------------------------------------------


def test_deposer_201_puis_200(stockage):
    client = client_de(MEMBRE)
    source = jpeg_bavard()
    premier = envoyer(client, source)
    empreinte = hashlib.sha256(photos.nettoyer(source)).hexdigest()
    assert premier.status_code == 201
    assert premier.json() == {"sha256": empreinte, "type": "image/jpeg", "url": f"/api/photos/{empreinte}"}
    assert contenu(stockage) == [f"{empreinte}.jpg"]
    assert (stockage / f"{empreinte}.jpg").read_bytes() == photos.nettoyer(source)
    avant = vieillir(stockage / f"{empreinte}.jpg", 100 * JOUR)
    # `Content-Type` n'est pas lu.
    second = client.post("/api/photos", content=source, headers={"content-type": "text/plain"})
    assert second.status_code == 200 and second.json() == premier.json()
    assert contenu(stockage) == [f"{empreinte}.jpg"]
    assert (stockage / f"{empreinte}.jpg").stat().st_mtime > avant


def test_deposer_413(stockage):
    client = client_de(MEMBRE)
    trop = b"x" * (2_097_152 + 1)
    assert envoyer(client, trop).status_code == 413

    def morceaux():
        yield trop[:1_000_000]
        yield trop[1_000_000:]

    assert client.post("/api/photos", content=morceaux()).status_code == 413
    # Au plafond exactement, le corps passe et c'est la lecture qui refuse.
    assert envoyer(client, trop[:-1]).status_code == 422
    assert contenu(stockage) == []


def test_deposer_413_de_la_route(stockage):
    """La route borne sa lecture elle-même, sans le middleware."""
    with pytest.raises(photos.HTTPException) as refus:
        asyncio.run(deposer_sans_serveur(_Requete(b"x" * 2_097_152, b"x")))
    assert refus.value.status_code == 413
    assert contenu(stockage) == []


def test_deposer_422(stockage):
    reponse = envoyer(client_de(MEMBRE), _png())
    assert reponse.status_code == 422 and reponse.json() == {"detail": "Photo illisible."}
    assert contenu(stockage) == []


def test_deposer_507(stockage, monkeypatch):
    client = client_de(MEMBRE)
    premiere = jpeg(couleur=(1, 2, 3))
    assert envoyer(client, premiere).status_code == 201
    gardees = contenu(stockage)
    autre = jpeg(couleur=(250, 250, 0))
    plein = (stockage / gardees[0]).stat().st_size + len(photos.nettoyer(autre))
    # Un fichier étranger et un temporaire ne comptent pas dans le quota.
    (stockage / "notes.txt").write_bytes(b"x" * 10_000)
    monkeypatch.setattr(photos, "QUOTA", plein - 1)
    refus = envoyer(client, autre)
    assert refus.status_code == 507 and refus.json() == {"detail": "Plus de place pour les photos."}
    # Une photo déjà gardée ne prend pas de place : 200.
    assert envoyer(client, premiere).status_code == 200
    assert contenu(stockage) == sorted(gardees + ["notes.txt"])
    monkeypatch.setattr(photos, "QUOTA", plein)
    assert envoyer(client, autre).status_code == 201


@pytest.mark.parametrize("panne", ["ecriture", "lien", "dossier"])
def test_deposer_503(stockage, monkeypatch, panne):
    def echoue(*_a, **_k):
        raise OSError("disque")

    if panne == "ecriture":
        monkeypatch.setattr(photos.os, "fsync", echoue)
    elif panne == "lien":
        monkeypatch.setattr(photos.os, "link", echoue)
    else:
        stockage.write_bytes(b"pas un dossier")
    reponse = envoyer(client_de(MEMBRE), jpeg())
    assert reponse.status_code == 503
    assert reponse.json() == {"detail": "Écriture de la photo impossible, réessayer."}
    assert contenu(stockage) == []


def test_deposer_en_meme_temps_200(stockage, monkeypatch):
    lier = os.link

    def devance(source, cible):
        lier(source, cible)
        raise FileExistsError

    monkeypatch.setattr(photos.os, "link", devance)
    reponse = envoyer(client_de(MEMBRE), jpeg())
    assert reponse.status_code == 200
    assert contenu(stockage) == [f"{reponse.json()['sha256']}.jpg"]


def test_deposer_n_ecrase_jamais(stockage, monkeypatch):
    source = jpeg()
    nom = f"{hashlib.sha256(photos.nettoyer(source)).hexdigest()}.jpg"
    stockage.mkdir(parents=True)
    (stockage / nom).write_bytes(b"deja la")
    # La photo arrive entre le contrôle et l'écriture.
    monkeypatch.setattr(Path, "is_file", lambda _c: False)
    assert envoyer(client_de(MEMBRE), source).status_code == 200
    assert (stockage / nom).read_bytes() == b"deja la"
    assert contenu(stockage) == [nom]


def test_deposer_refuse_qui_n_est_pas_membre(stockage, monkeypatch):
    assert envoyer(client_de(None), jpeg()).status_code == 401
    assert envoyer(client_de(INVITE), jpeg()).status_code == 403
    app.dependency_overrides.pop(get_current_user)
    monkeypatch.setattr(settings, "MODE_DEMO", True)
    assert envoyer(TestClient(app, follow_redirects=False), jpeg()).status_code == 403
    assert contenu(stockage) == []


def test_deposer_rend_la_session_avant_de_lire_le_corps():
    faits = []
    source = jpeg()
    reponse = asyncio.run(deposer_sans_serveur(_Requete(source[:10], source[10:], faits=faits), _Session(faits)))
    assert reponse.status_code == 201
    assert faits == ["rendue", "lecture", "lecture"]


def test_deposer_traite_hors_de_la_boucle_une_photo_a_la_fois(monkeypatch):
    nettoyer, ranger = photos.nettoyer, photos._ranger
    fils, en_cours, ensemble = [], [], []

    def nettoyer_lent(octets):
        en_cours.append(1)
        ensemble.append(len(en_cours))
        fils.append(threading.current_thread())
        time.sleep(0.05)
        return nettoyer(octets)

    def ranger_note(sha, octets):
        fils.append(threading.current_thread())
        try:
            return ranger(sha, octets)
        finally:
            en_cours.pop()

    monkeypatch.setattr(photos, "nettoyer", nettoyer_lent)
    monkeypatch.setattr(photos, "_ranger", ranger_note)

    async def deux_envois():
        boucle = threading.current_thread()
        reponses = await asyncio.gather(
            *(deposer_sans_serveur(_Requete(jpeg(couleur=(n, n, n)))) for n in (10, 200))
        )
        return boucle, [r.status_code for r in reponses]

    boucle, codes = asyncio.run(deux_envois())
    assert codes == [201, 201]
    assert ensemble == [1, 1]
    assert len(fils) == 4 and len(set(fils)) == 1 and fils[0] is not boucle
    assert fils[0].name.startswith("photos")


def test_deposer_vide_sur_le_disque_avant_de_lier(stockage, monkeypatch):
    faits = []
    vider, lier = os.fsync, os.link

    def vide(descripteur):
        faits.append(("vide", os.fstat(descripteur).st_size))
        vider(descripteur)

    def lie(source, cible):
        faits.append(("lie", os.stat(source).st_size))
        lier(source, cible)

    monkeypatch.setattr(photos.os, "fsync", vide)
    monkeypatch.setattr(photos.os, "link", lie)
    assert envoyer(client_de(MEMBRE), jpeg()).status_code == 201
    poids = len(photos.nettoyer(jpeg()))
    assert faits == [("vide", poids), ("lie", poids)]


def test_un_disque_en_echec_se_voit_au_journal(stockage, monkeypatch, caplog):
    client = client_de(MEMBRE)
    source = jpeg()
    empreinte = hashlib.sha256(photos.nettoyer(source)).hexdigest()

    def avertissements() -> list[str]:
        lignes = [r.getMessage() for r in caplog.records if r.name == "app.photos" and r.levelno == logging.WARNING]
        traces = [r for r in caplog.records if r.name == "app.photos" and r.exc_info]
        assert not traces
        caplog.clear()
        return lignes

    def echoue(*_a, **_k):
        raise PermissionError(13, "disque", str(stockage / f"{empreinte}.jpg"))

    with caplog.at_level(logging.DEBUG, logger="app"):
        with monkeypatch.context() as panne:
            panne.setattr(photos.os, "link", echoue)
            assert envoyer(client, source).status_code == 503
        assert avertissements() == ["Photos : écriture impossible"]
        with monkeypatch.context() as panne:
            panne.setattr(photos, "QUOTA", 0)
            assert envoyer(client, source).status_code == 507
        assert avertissements() == ["Photos : plus de place"]
        # Une photo absente n'est pas une panne.
        assert client.get(f"/api/photos/{empreinte}").status_code == 404
        assert avertissements() == []
        assert envoyer(client, source).status_code == 201
        with monkeypatch.context() as panne:
            panne.setattr(Path, "read_bytes", echoue)
            refus = client.get(f"/api/photos/{empreinte}")
        assert refus.status_code == 404 and refus.json() == {"detail": "Aucune photo."}
        assert avertissements() == ["Photos : une photo gardée ne se lit pas"]


# --- La lecture --------------------------------------------------------------------------------


def _deposer(client: TestClient) -> str:
    reponse = envoyer(client, jpeg())
    assert reponse.status_code == 201
    return reponse.json()["sha256"]


def test_lire_les_en_tetes_et_le_304(stockage):
    client = client_de(MEMBRE)
    empreinte = _deposer(client)
    lue = client.get(f"/api/photos/{empreinte}", headers={"accept-encoding": "gzip"})
    assert lue.status_code == 200
    assert lue.content == (stockage / f"{empreinte}.jpg").read_bytes()
    assert hashlib.sha256(lue.content).hexdigest() == empreinte
    attendus = {
        "content-type": "image/jpeg", "etag": f'"{empreinte}"', "cache-control": "private, max-age=86400",
        "x-content-type-options": "nosniff",
    }
    assert {cle: lue.headers[cle] for cle in attendus} == attendus
    assert "content-encoding" not in lue.headers
    for valeur in (f'"{empreinte}"', f'W/"{empreinte}"', f'"autre", "{empreinte}"'):
        inchangee = client.get(f"/api/photos/{empreinte}", headers={"if-none-match": valeur})
        assert inchangee.status_code == 304 and inchangee.content == b"", valeur
        assert inchangee.headers["etag"] == f'"{empreinte}"'
        assert inchangee.headers["cache-control"] == "private, max-age=86400"
    assert client.get(f"/api/photos/{empreinte}", headers={"if-none-match": '"autre"'}).status_code == 200


def test_lire_404(stockage):
    client = client_de(MEMBRE)
    empreinte = _deposer(client)
    for adresse in ("a" * 64, empreinte.upper(), empreinte[:-1], empreinte + "0", "g" * 64, f"{empreinte}.jpg"):
        reponse = client.get(f"/api/photos/{adresse}")
        assert reponse.status_code == 404 and reponse.json() == {"detail": "Aucune photo."}, adresse
    absente = client.get(f"/api/photos/{'a' * 64}", headers={"if-none-match": "*"})
    assert absente.status_code == 404


def test_lire_refuse_qui_n_est_pas_membre(stockage, monkeypatch):
    empreinte = _deposer(client_de(MEMBRE))
    app.dependency_overrides.pop(get_current_user)
    assert client_de(None).get(f"/api/photos/{empreinte}").status_code == 401
    refus = client_de(INVITE).get(f"/api/photos/{empreinte}")
    assert refus.status_code == 403 and refus.json() == {"detail": "Réservé aux membres"}
    app.dependency_overrides.pop(get_current_user)
    monkeypatch.setattr(settings, "MODE_DEMO", True)
    assert TestClient(app).get(f"/api/photos/{empreinte}").status_code == 403


@pytest.mark.parametrize("condition", [False, True], ids=["200", "304"])
def test_lire_rafraichit_la_date_apres_24_h_seulement(stockage, condition):
    client = client_de(MEMBRE)
    empreinte = _deposer(client)
    chemin = stockage / f"{empreinte}.jpg"
    entetes = {"if-none-match": f'"{empreinte}"'} if condition else {}
    recente = vieillir(chemin, 23 * 3600)
    assert client.get(f"/api/photos/{empreinte}", headers=entetes).status_code == (304 if condition else 200)
    assert chemin.stat().st_mtime == recente
    vieillir(chemin, 25 * 3600)
    client.get(f"/api/photos/{empreinte}", headers=entetes)
    assert time.time() - chemin.stat().st_mtime < 60


def test_lire_sert_quand_la_date_ne_bouge_pas(stockage, monkeypatch):
    client = client_de(MEMBRE)
    empreinte = _deposer(client)
    vieillir(stockage / f"{empreinte}.jpg", 25 * 3600)

    def echoue(*_a, **_k):
        raise PermissionError

    monkeypatch.setattr(photos.os, "utime", echoue)
    assert client.get(f"/api/photos/{empreinte}").status_code == 200
    # Un nouvel envoi d'une photo gardée répond 200 de même.
    assert envoyer(client, jpeg()).status_code == 200


# --- La purge ----------------------------------------------------------------------------------


def _poser(dossier: Path, nom: str, age: float) -> None:
    dossier.mkdir(parents=True, exist_ok=True)
    (dossier / nom).write_bytes(b"x")
    vieillir(dossier / nom, age)


def test_purger(stockage, caplog):
    _poser(stockage, "a" * 64 + ".jpg", 179 * JOUR)
    _poser(stockage, "b" * 64 + ".jpg", 181 * JOUR)
    _poser(stockage, ".tmp-recent", 23 * 3600)
    _poser(stockage, ".tmp-vieux", 25 * 3600)
    _poser(stockage, "notes.txt", 400 * JOUR)
    _poser(stockage, "c" * 64 + ".png", 400 * JOUR)
    with caplog.at_level(logging.INFO, logger="app.photos"):
        assert photos.purger_photos() == 2
    assert contenu(stockage) == sorted(["a" * 64 + ".jpg", ".tmp-recent", "notes.txt", "c" * 64 + ".png"])
    assert [r.getMessage() for r in caplog.records] == ["Purge des photos : 2 fichier(s) effacé(s)"]


def test_purger_sans_dossier(stockage):
    assert photos.purger_photos() == 0
    assert not stockage.exists()


def test_le_journal_ne_nomme_rien(stockage, caplog):
    with caplog.at_level(logging.DEBUG, logger="app"):
        client = client_de(MEMBRE)
        empreinte = _deposer(client)
        client.get(f"/api/photos/{empreinte}")
        vieillir(stockage / f"{empreinte}.jpg", 181 * JOUR)
        photos.purger_photos()
    lignes = " ".join(r.getMessage() for r in caplog.records if r.name.startswith("app"))
    assert empreinte not in lignes and MEMBRE["id"] not in lignes and MEMBRE["name"] not in lignes


def test_la_purge_des_depots_ne_touche_pas_les_photos(stockage, monkeypatch):
    class _Resultat:
        def scalars(self):
            return self

        def all(self):
            return []

    class _Base:
        async def execute(self, _requete):
            return _Resultat()

    async def aucune(_db):
        return 0

    monkeypatch.setattr(routes_seance, "effacer_routes_sans_seance", aucune)
    _poser(stockage, "a" * 64 + ".jpg", 400 * JOUR)
    _poser(stockage, ".tmp-vieux", 400 * JOUR)
    assert asyncio.run(depots.purger_depots(_Base(), date(2030, 1, 1))) == (0, 0)
    assert contenu(stockage) == [".tmp-vieux", "a" * 64 + ".jpg"]


@pytest.mark.parametrize("panne", [None, "depots", "photos"])
def test_la_boucle_quotidienne_joue_les_deux_purges(monkeypatch, panne):
    joues = []

    class _Fin(BaseException):
        pass

    class _Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_a):
            return False

    echeances = iter([datetime(2000, 1, 1, tzinfo=timezone.utc)])

    def echeance(_maintenant):
        try:
            return next(echeances)
        except StopIteration:
            raise _Fin

    async def reconcile(_db):
        pass

    async def purge_des_depots(_db, _jour):
        joues.append("depots")
        if panne == "depots":
            raise RuntimeError

    def purge_des_photos():
        joues.append("photos")
        if panne == "photos":
            raise RuntimeError
        return 0

    monkeypatch.setattr(discord_rsvp, "prochaine_echeance", echeance)
    monkeypatch.setattr(discord_rsvp, "AsyncSessionLocal", _Session)
    monkeypatch.setattr(discord_rsvp, "reconcile_discord_surface", reconcile)
    monkeypatch.setattr(discord_rsvp, "purger_depots", purge_des_depots)
    monkeypatch.setattr(discord_rsvp, "purger_photos", purge_des_photos)
    with pytest.raises(_Fin):
        asyncio.run(discord_rsvp.boucle_quotidienne())
    assert joues == ["depots", "photos"]
