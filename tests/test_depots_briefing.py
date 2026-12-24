"""Lot « Le briefing PDF d'un évènement » : le `kind` `briefing` du dépôt par occurrence, le PDF que Mission Plan envoie
à la fiche et que « Poster sur Discord » joint au message. Hors ligne -- ni base, ni réseau, ni navigateur : la base en
mémoire et la requête de `test_depots.py`, le faux Discord de `test_discord_droits.py`, et pour `_bot_request` le
client `httpx` doublé par un transport factice. Aucun identifiant réel.

1. `test_deposer_briefing_puis_remplacer` -- 201, puis 200 et le même `id` ; `format` « pdf » ; un briefing et un
   travail du même pilote côte à côte ; la course de deux premiers dépôts se reprend en remplacement ;
2. `test_deux_pilotes` -- chacun le sien ; la liste les porte, et un responsable non inscrit les retire ;
3. `test_pas_un_pdf_422` -- au dépôt et au remplacement, corps vide compris ; rien d'écrit ;
4. `test_refus_dans_leur_ordre` -- 403 d'un « peut-être », 422 du nom, 413 avant « pas un PDF » ;
5. `test_lire_briefing` -- type, disposition, `ETag`, `304`, un « peut-être » lit, un « absent » non ;
6. `test_noms_de_fichier` -- accents, guillemet, saut de ligne, barres, `.PDF` déjà là, points seuls ;
7. `test_travail_lu_comme_avant` -- les en-têtes d'un travail ;
8. `test_hors_des_comptes` -- ni dans le plafond des 30, ni dans `/missions/miennes` ;
9. `test_salons_avec_joindre_des_fichiers` -- seuls les salons où le bot peut joindre, refus et accord du salon compris ;
   la liste d'un travail ne change pas ;
10. `test_message_et_piece_jointe` -- le message exact, le fichier, le délai de 60 s ;
11. `test_fichier_absent_404` -- rien d'envoyé, le délai non armé ;
12. `test_message_garde_puis_efface` -- `depot_message` gardé ; un remplacement n'y touche pas ; effacé au retrait et à
    la purge ;
13. `test_bot_request_sans_fichier_inchange` -- les mêmes arguments au client qu'avant, 10 s ;
14. `test_bot_request_multipart` -- la forme du `multipart`, le délai ;
15. `test_bot_request_429_rejoue_le_fichier` -- le fichier entier à chaque essai, ni nom ni contenu au journal.
"""
from __future__ import annotations

import asyncio
import json
import logging
import sys
import uuid
from datetime import timedelta
from email import message_from_bytes
from email.policy import HTTP
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import unquote

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import httpx
import pytest

import app.depots as depots
import app.discord_droits as dd
from app import discord_rsvp
from app.config import settings
from test_depots import (
    ABSENT, ADMIN, AUJOURDHUI, DEBUT, MAYBE, P1, P2, SANS, _calque, _choix, _deposer, _fichiers, _jouer, _lire,
    _lister, _monde, _monde_missions, _paquet, _prevenir, _refus, _remplacer, _retirer, _suivre_taches, _temporaires,
    _travail,
)
from test_discord_droits import (
    BOT_ID, C_PRIVE, C_PUBLIC, C_SANS_TOUS, R_A, R_BOT, VOIR_ECRIRE, Reponse, membre, monde_discord, overwrite, role,
    salon, serveur,
)

PDF = b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n1 0 obj << /Type /Catalog >> endobj\ntrailer\n%%EOF\n"
PDF_2 = b"%PDF-1.4\nun second briefing\n%%EOF\n"
SEULS = "Seuls un travail et un briefing se postent sur Discord"


@pytest.fixture(autouse=True)
def _memoire_propre():
    """Le délai des envois et le cache de Discord sont en mémoire du processus."""
    depots._prevenus.clear()
    dd.vider_cache()
    yield
    depots._prevenus.clear()
    dd.vider_cache()


def _briefing(base, ev, user, corps=PDF, nom="Briefing du soir"):
    return _deposer(base, ev, user, corps, kind="briefing", nom=nom)


# --- 1 à 4 : le dépôt ---------------------------------------------------------------------------


def test_deposer_briefing_puis_remplacer(monkeypatch, tmp_path):
    base, ev, signaux, _ = _monde(monkeypatch, tmp_path)
    statut, rendu = _briefing(base, ev, P1)
    assert statut == 201 and set(rendu) == {"id", "sha256"}
    depot_id = uuid.UUID(rendu["id"])
    ligne = base.depots[depot_id]
    assert (ligne.kind, ligne.format, ligne.taille, ligne.nom) == ("briefing", "pdf", len(PDF), "Briefing du soir")
    # Le stockage ne change pas : gzip, `<id>.json.gz`, les octets d'origine à la lecture.
    (fichier,) = _fichiers(tmp_path)
    assert fichier.name == f"{depot_id}.json.gz" and _lire(base, depot_id, P1).body == PDF

    statut, remplace = _briefing(base, ev, P1, PDF_2, nom="Briefing revu")
    assert statut == 200 and remplace["id"] == rendu["id"] and remplace["sha256"] != rendu["sha256"]
    assert len(base.depots) == 1 and _lire(base, depot_id, P1).body == PDF_2 and ligne.nom == "Briefing revu"

    # Un travail du même pilote vit à côté, et se remplace de son côté.
    statut, travail = _deposer(base, ev, P1, _travail())
    assert statut == 201 and travail["id"] != rendu["id"]
    assert sorted(d.kind for d in base.depots.values()) == ["briefing", "travail"]
    assert len(signaux) == 3 and _temporaires(tmp_path) == []

    # Le `PUT` suit : même `id`, le nom gardé quand il manque.
    reponse = _remplacer(base, depot_id, P1, PDF)
    assert reponse[0] == 200 and reponse[1]["id"] == rendu["id"] and base.depots[depot_id].nom == "Briefing revu"
    assert base.depots[depot_id].format == "pdf"

    # Deux premiers dépôts simultanés : l'index refuse le second, qui se reprend en remplacement.
    base, ev, _, _ = _monde(monkeypatch, tmp_path / "course")
    _, premier = _briefing(base, ev, P1)
    base.course = True
    statut, second = _briefing(base, ev, P1, PDF_2)
    assert statut == 200 and second["id"] == premier["id"] and len(base.depots) == 1


def test_deux_pilotes(monkeypatch, tmp_path):
    base, ev, _, _ = _monde(monkeypatch, tmp_path)
    assert _briefing(base, ev, P1)[0] == 201
    assert _briefing(base, ev, P2, PDF_2)[0] == 201
    lignes = _lister(base, ev, P2)   # `P2` n'est pas responsable : il ne retire que le sien
    assert [(d["kind"], d["format"], d["par"]["nom"]) for d in lignes] == [
        ("briefing", "pdf", "ghost"), ("briefing", "pdf", "Kestrel")]
    assert [(d["mien"], d["peut_retirer"]) for d in lignes] == [(True, True), (False, False)]
    # Un responsable non inscrit les voit sans les lire, et les retire.
    lignes = _lister(base, ev, ADMIN)
    assert all(d["peut_retirer"] and not d["mien"] for d in lignes)
    _refus(lambda: _lire(base, uuid.UUID(lignes[0]["id"]), ADMIN), 403, "Réservé aux inscrits de la mission")
    _retirer(base, uuid.UUID(lignes[0]["id"]), ADMIN)
    assert len(base.depots) == 1 and len(_fichiers(tmp_path)) == 1


@pytest.mark.parametrize("corps", [b"", b"%PDF", b" %PDF-1.4", b"%pdf-1.4", _travail(), b"\x89PNG\r\n"])
def test_pas_un_pdf_422(monkeypatch, tmp_path, corps):
    base, ev, signaux, _ = _monde(monkeypatch, tmp_path)
    _refus(lambda: _briefing(base, ev, P1, corps), 422, "Le fichier n'est pas un PDF")
    assert base.depots == {} and _fichiers(tmp_path) == [] and _temporaires(tmp_path) == [] and signaux == []

    _, rendu = _briefing(base, ev, P1)
    depot_id = uuid.UUID(rendu["id"])
    signaux.clear()
    _refus(lambda: _remplacer(base, depot_id, P1, corps), 422, "Le fichier n'est pas un PDF")
    assert _lire(base, depot_id, P1).body == PDF and _temporaires(tmp_path) == [] and signaux == []


def test_refus_dans_leur_ordre(monkeypatch, tmp_path):
    base, ev, _, _ = _monde(monkeypatch, tmp_path)
    for user in (MAYBE, ABSENT, SANS):
        _refus(lambda: _briefing(base, ev, user, b"pas un PDF"), 403, "Réservé aux présents de la mission")
    _refus(lambda: _briefing(base, ev, P1, b"pas un PDF", nom="  "), 422, "Le nom doit faire de 1 à 120 caractères")
    trop = b"%PDF-" + b"x" * (10 * 1024 * 1024)
    for corps in (trop, trop[5:] + b"xxxxx"):   # trop lourd : 413, que ce soit un PDF ou non
        _refus(lambda: _briefing(base, ev, P1, corps), 413, "Fichier de plus de 10 Mio")
    assert base.depots == {} and _fichiers(tmp_path) == []


# --- 5 à 8 : la lecture et les comptes ----------------------------------------------------------


def test_lire_briefing(monkeypatch, tmp_path):
    base, ev, _, _ = _monde(monkeypatch, tmp_path)
    _, rendu = _briefing(base, ev, P1, nom="Briefing du soir")
    depot_id, etag = uuid.UUID(rendu["id"]), f'"{rendu["sha256"]}"'
    for lecteur in (P1, P2, MAYBE):
        lu = _lire(base, depot_id, lecteur)
        assert lu.status_code == 200 and lu.body == PDF
        assert lu.headers["content-type"] == "application/pdf"
        assert lu.headers["content-disposition"] == (
            "inline; filename=\"briefing.pdf\"; filename*=UTF-8''Briefing%20du%20soir.pdf")
        assert lu.headers["etag"] == etag and lu.headers["cache-control"] == "private, no-cache"
    conditionnel = _lire(base, depot_id, P2, entetes=[("If-None-Match", etag)])
    assert conditionnel.status_code == 304 and conditionnel.body == b"" and conditionnel.headers["etag"] == etag
    for refuse in (ABSENT, SANS):
        _refus(lambda: _lire(base, depot_id, refuse), 403, "Réservé aux inscrits de la mission")
        _refus(lambda: _lire(base, depot_id, refuse, entetes=[("If-None-Match", etag)]), 403,
               "Réservé aux inscrits de la mission")
    _fichiers(tmp_path)[0].unlink()
    _refus(lambda: _lire(base, depot_id, P1), 404, "Dépôt introuvable")


@pytest.mark.parametrize("nom, attendu", [
    ("Éclair à l'aube — Mi-24P", "Éclair à l'aube — Mi-24P.pdf"),
    ('Le "gros" raid', "Le _gros_ raid.pdf"),
    ("deux\r\nlignes\tet\x00\x7f\x85", "deux__lignes_et___.pdf"),
    ("a/b\\c:d*e?f\"g<h>i|j", "a_b_c_d_e_f_g_h_i_j.pdf"),
    ("Plan.PDF", "Plan.PDF"),
    ("Plan.pdf", "Plan.pdf"),
    ("Plan. . .", "Plan.pdf"),
    ("...", "briefing.pdf"),
    (".", "briefing.pdf"),
    ("x; filename=autre.exe", "x; filename=autre.exe.pdf"),
])
def test_noms_de_fichier(monkeypatch, tmp_path, nom, attendu):
    assert depots._nom_pdf(nom) == attendu
    base, ev, _, _ = _monde(monkeypatch, tmp_path)
    _, rendu = _briefing(base, ev, P1, nom=nom)
    entete = _lire(base, uuid.UUID(rendu["id"]), P1).headers["content-disposition"]
    debut = "inline; filename=\"briefing.pdf\"; filename*=UTF-8''"
    assert entete.startswith(debut)
    # Le nom est encodé en entier : rien qui puisse casser l'en-tête, et il se relit à l'identique.
    code = entete[len(debut):]
    assert code.isascii() and not set(code) & set(' ";\'\r\n/\\') and unquote(code) == depots._nom_pdf(nom.strip())


def test_travail_lu_comme_avant(monkeypatch, tmp_path):
    base, ev, _, _ = _monde(monkeypatch, tmp_path)
    for kind, corps in (("travail", _travail()), ("paquet", _paquet()), ("calque", _calque())):
        _, rendu = _deposer(base, ev, P1, corps, kind=kind)
        lu = _lire(base, uuid.UUID(rendu["id"]), P1)
        assert dict(lu.headers) == {
            "etag": f'"{rendu["sha256"]}"', "cache-control": "private, no-cache",
            "content-type": "application/json", "content-length": str(len(corps))}


def test_hors_des_comptes(monkeypatch, tmp_path):
    base, ev, _, _ = _monde(monkeypatch, tmp_path)
    assert _briefing(base, ev, P1)[0] == 201
    for i in range(30):
        assert _deposer(base, ev, P1, _paquet(marque=str(i)), kind="paquet", nom=f"p{i}")[0] == 201
    _refus(lambda: _deposer(base, ev, P1, _calque(), kind="calque"), 409, "La mission a déjà 30 paquets et calques")
    assert _briefing(base, ev, P2)[0] == 201   # le plafond ne le touche pas

    maintenant = depots.datetime(2026, 12, 9, 12, 0, tzinfo=depots.timezone.utc)
    base, occurrence = _monde_missions(monkeypatch, tmp_path / "miennes", maintenant)
    evenement, jour = occurrence("Ce soir", maintenant + timedelta(hours=6))
    ligne = depots.Depot(id=uuid.uuid4(), event_id=evenement.id, occ_date=jour, profile_id=int(P1["id"]),
                         kind="briefing", nom="x", format="pdf", taille=1, sha256="0" * 64)
    base.depots[ligne.id] = ligne
    (mission,) = asyncio.run(depots.mes_missions(P1, base))["missions"]
    assert (mission["paquets"], mission["calques"]) == (0, 0) and "briefings" not in mission


# --- 9 à 12 : « Poster sur Discord » ------------------------------------------------------------

JOINT = dd.ATTACH_FILES
SALON_REFUSE = "920000000000000011"


def _monde_envoi(monkeypatch, tmp_path, *, titre="Sortie", nom="Briefing du soir", bot_au_serveur=0):
    """Un briefing et un travail de P1, le bot configuré. Salons : `C_PUBLIC` lui accorde « Joindre des fichiers » par
    le salon lui-même, `C_PRIVE` ne lui donne rien de plus que le serveur, `SALON_REFUSE` le lui retire,
    `C_SANS_TOUS` retire `SEND_MESSAGES`. Rend (base, évènement, Discord, envois de fichiers, briefing, travail)."""
    base, ev, _, _ = _monde(monkeypatch, tmp_path, titre=titre)
    monkeypatch.setattr(settings, "DISCORD_BOT_TOKEN", "jeton-factice")
    monkeypatch.setattr(settings, "BASE_URL", "https://rr.example.org/")
    monkeypatch.setattr(settings, "DISCORD_NOTIFY_CHANNEL_ID", C_PUBLIC)
    s = serveur([role(R_BOT, "Bot", bot_au_serveur, managed=True), role(R_A, "Alpha", mentionable=True)])
    salons = [
        salon(C_PUBLIC, "general", position=0, overwrites=[overwrite(R_BOT, allow=JOINT)]),
        salon(C_PRIVE, "prive", position=1),
        salon(SALON_REFUSE, "sans-fichier", position=2, overwrites=[overwrite(R_BOT, deny=JOINT)]),
        salon(C_SANS_TOUS, "muet", position=3, overwrites=[overwrite(R_BOT, allow=JOINT, deny=dd.SEND_MESSAGES)]),
    ]
    faux = monde_discord(monkeypatch, s, salons, {BOT_ID: membre(BOT_ID, [R_BOT]), P1["id"]: membre(P1["id"])})
    fichiers: list = []

    async def bot(methode, chemin, *, json_body=None, fichier=None, delai=10.0):
        if fichier is not None:
            fichiers.append((fichier, delai))
        return await faux(methode, chemin, json_body=json_body)

    monkeypatch.setattr(discord_rsvp, "_bot_request", bot)
    briefing = uuid.UUID(_briefing(base, ev, P1, nom=nom)[1]["id"])
    travail = uuid.UUID(_deposer(base, ev, P1, _travail())[1]["id"])
    return base, ev, faux, fichiers, briefing, travail


def test_salons_avec_joindre_des_fichiers(monkeypatch, tmp_path):
    assert JOINT == 1 << 15 and not VOIR_ECRIRE & JOINT
    base, ev, faux, fichiers, briefing, travail = _monde_envoi(monkeypatch, tmp_path)
    ids = lambda rendu: [s["id"] for s in rendu["salons"]]
    # Sans le droit au serveur : le seul salon qui l'accorde.
    assert ids(_choix(base, P1, briefing)) == [C_PUBLIC]
    assert ids(_choix(base, P1, travail)) == [C_PUBLIC, C_PRIVE, SALON_REFUSE]
    assert _choix(base, P1, briefing)["salon"] == C_PUBLIC
    # Le `POST` passe par la même liste.
    for hors in (C_PRIVE, SALON_REFUSE, C_SANS_TOUS):
        _refus(lambda: _prevenir(base, P1, briefing, hors), 422, "Salon non disponible")
    assert faux.messages == [] and fichiers == [] and depots._prevenus == {}

    # Le droit au serveur : tous les salons où il écrit, sauf celui qui le retire.
    base, ev, faux, fichiers, briefing, travail = _monde_envoi(monkeypatch, tmp_path / "s", bot_au_serveur=JOINT)
    assert ids(_choix(base, P1, briefing)) == [C_PUBLIC, C_PRIVE]
    assert ids(_choix(base, P1, travail)) == [C_PUBLIC, C_PRIVE, SALON_REFUSE]
    # Le salon par défaut n'est pas proposé s'il refuse le fichier.
    monkeypatch.setattr(settings, "DISCORD_NOTIFY_CHANNEL_ID", SALON_REFUSE)
    assert _choix(base, P1, briefing)["salon"] is None and _choix(base, P1, travail)["salon"] == SALON_REFUSE


def test_message_et_piece_jointe(monkeypatch, tmp_path):
    base, ev, faux, fichiers, briefing, travail = _monde_envoi(
        monkeypatch, tmp_path, titre="Raid @everyone", nom="Briefing: du soir")
    assert _prevenir(base, P1, briefing, C_PUBLIC, R_A) == {"message_id": "930000000000000001"}
    (chemin, corps), = faux.messages
    assert chemin == f"/channels/{C_PUBLIC}/messages"
    assert corps == {
        "content": (f"<@&{R_A}> — **Kestrel** a partagé le briefing de **Raid @\u200beveryone**, "
                    f"le <t:{DEBUT}:F>."),
        "allowed_mentions": {"parse": [], "roles": [R_A]},
    }
    assert fichiers == [(("Briefing_ du soir.pdf", PDF, "application/pdf"), 60.0)]
    _refus(lambda: _prevenir(base, P1, briefing), 429, "Déjà posté sur Discord il y a moins de 15 minutes.")

    # Sans rôle : aucune mention. Le délai est par dépôt : le travail du même pilote part encore.
    depots._prevenus.clear()
    _prevenir(base, P1, briefing)
    assert faux.messages[-1][1] == {
        "content": f"**Kestrel** a partagé le briefing de **Raid @\u200beveryone**, le <t:{DEBUT}:F>.",
        "allowed_mentions": {"parse": []},
    }
    _prevenir(base, P1, travail)
    assert faux.messages[-1][1]["flags"] == 4 and len(fichiers) == 2

    # Déposant seul ; un paquet ou un calque ne se poste pas.
    for autre in (P2, ADMIN):
        _refus(lambda: _choix(base, autre, briefing), 403, "Réservé à celui qui a déposé ce travail")
        _refus(lambda: _prevenir(base, autre, briefing), 403, "Réservé à celui qui a déposé ce travail")
    paquet = uuid.UUID(_deposer(base, ev, P1, _paquet(), kind="paquet")[1]["id"])
    _refus(lambda: _choix(base, P1, paquet), 422, SEULS)
    _refus(lambda: _prevenir(base, P1, paquet), 422, SEULS)

    # Refus de Discord : 502 avec la raison, le délai non armé.
    depots._prevenus.clear()
    faux.envoi = Reponse(403, {"code": 50013, "message": "Missing Permissions"})
    _refus(lambda: _prevenir(base, P1, briefing), 502,
           "Discord a refusé le message (statut 403, code 50013 : Missing Permissions).")
    assert depots._prevenus == {} and not depots._en_cours

    # La réponse à l'envoi se perd : un briefing a pu arriver, le texte fait vérifier le salon ; celui d'un travail ne
    # change pas. Le délai ne s'arme pas.
    faux.envoi = None
    gardes = len(base.messages)
    _refus(lambda: _prevenir(base, P1, briefing), 502, "Discord ne répond pas. Vérifiez le salon avant de reposter.")
    _refus(lambda: _prevenir(base, P1, travail), 502, "Discord ne répond pas, réessayez plus tard.")
    assert depots._prevenus == {} and not depots._en_cours and len(base.messages) == gardes


@pytest.mark.parametrize("abime", ["absent", "illisible"])
def test_fichier_absent_404(monkeypatch, tmp_path, abime):
    base, ev, faux, fichiers, briefing, _travail_id = _monde_envoi(monkeypatch, tmp_path)
    chemin = tmp_path / "depots" / f"{briefing}.json.gz"
    if abime == "absent":
        chemin.unlink()
    else:
        chemin.write_bytes(b"ceci n'est pas du gzip")
    _refus(lambda: _prevenir(base, P1, briefing), 404, "Dépôt introuvable")
    assert faux.messages == [] and fichiers == [] and base.messages == []
    assert depots._prevenus == {} and not depots._en_cours


def test_message_garde_puis_efface(monkeypatch, tmp_path):
    lancees = _suivre_taches(monkeypatch)
    base, ev, faux, _fichiers_envoyes, briefing, _travail_id = _monde_envoi(monkeypatch, tmp_path)

    def prevenir(identifiant):
        depots._prevenus.clear()
        faux.envoi = Reponse(200, {"id": identifiant})
        corps = depots._PrevenirCorps(salon_id=C_PUBLIC, role_id=None)
        return _jouer(depots.prevenir(briefing, corps, P1, base), lancees)

    prevenir("930000000000000081")
    assert [(m.depot_id, m.message_id) for m in base.messages] == [(briefing, "930000000000000081")]
    # Un remplacement du PDF ne touche pas un message déjà posté.
    _briefing(base, ev, P1, PDF_2)
    assert len(base.messages) == 1 and faux.effaces == []
    # Le retrait l'efface.
    _jouer(depots.retirer_depot(briefing, P1, base), lancees)
    assert faux.effaces == [f"/channels/{C_PUBLIC}/messages/930000000000000081"] and base.messages == []

    # La purge aussi.
    briefing = uuid.UUID(_briefing(base, ev, P1)[1]["id"])
    prevenir("930000000000000082")
    base.depots[briefing].occ_date = AUJOURDHUI - timedelta(days=31)
    lignes, _ = asyncio.run(depots.purger_depots(base, AUJOURDHUI))
    assert lignes == 1 and faux.effaces[-1] == f"/channels/{C_PUBLIC}/messages/930000000000000082"
    assert not (tmp_path / "depots" / f"{briefing}.json.gz").exists()


# --- 13 à 15 : `_bot_request` -------------------------------------------------------------------

CHEMIN = "/channels/123/messages"
NOM_JOINT = "Briefing secret é.pdf"
CONTENU = {"content": "Le briefing, accentué", "allowed_mentions": {"parse": []}}


@pytest.fixture
def vrai_bot(monkeypatch):
    """Le vrai `_bot_request`, le transport `httpx` factice : `reponses` est la suite que le faux Discord rend ;
    `vus` les requêtes reçues ; `appels` les arguments donnés au client, `clients` ceux de sa construction."""
    reel = httpx.AsyncClient
    etat = SimpleNamespace(reponses=[], vus=[], appels=[], clients=[])

    def handler(request):
        etat.vus.append((request.headers, request.read()))
        element = etat.reponses.pop(0)
        if isinstance(element, Exception):
            raise element
        return element

    class Client(reel):
        def __init__(self, **kw):
            etat.clients.append(kw)
            super().__init__(transport=httpx.MockTransport(handler), **kw)

        async def request(self, method, url, **kw):
            etat.appels.append((method, url, kw))
            return await super().request(method, url, **kw)

    monkeypatch.setattr(discord_rsvp.httpx, "AsyncClient", Client)
    monkeypatch.setattr(settings, "DISCORD_BOT_TOKEN", "faux-jeton-bot")
    monkeypatch.setattr(discord_rsvp, "_attente_route", {})
    monkeypatch.setattr(discord_rsvp, "_attente_globale", 0.0)
    return etat


def _parties(entetes, corps) -> dict:
    """Les parties d'un corps `multipart/form-data` : nom du champ -> (nom de fichier, type, octets)."""
    message = message_from_bytes(
        b"Content-Type: " + entetes["content-type"].encode() + b"\r\n\r\n" + corps, policy=HTTP)
    return {
        p.get_param("name", header="content-disposition"):
            (p.get_param("filename", header="content-disposition"), p.get_content_type(), p.get_payload(decode=True))
        for p in message.iter_parts()
    }


def test_bot_request_sans_fichier_inchange(vrai_bot):
    vrai_bot.reponses.append(httpx.Response(200, json={}))
    assert asyncio.run(discord_rsvp._bot_request("POST", CHEMIN, json_body=CONTENU)).status_code == 200
    ((methode, chemin, kw),) = vrai_bot.appels
    assert (methode, chemin) == ("POST", CHEMIN)
    assert kw == {"json": CONTENU, "headers": {"Authorization": "Bot faux-jeton-bot"}}
    assert vrai_bot.clients == [{"base_url": discord_rsvp._API_BASE, "timeout": 10.0}]
    assert vrai_bot.vus[0][0]["content-type"] == "application/json"


def test_bot_request_multipart(vrai_bot):
    vrai_bot.reponses.append(httpx.Response(200, json={"id": "1"}))
    reponse = asyncio.run(discord_rsvp._bot_request(
        "POST", CHEMIN, json_body=CONTENU, fichier=(NOM_JOINT, PDF, "application/pdf"), delai=60.0))
    assert reponse.status_code == 200
    assert vrai_bot.clients == [{"base_url": discord_rsvp._API_BASE, "timeout": 60.0}]
    ((entetes, corps),) = vrai_bot.vus
    assert entetes["content-type"].startswith("multipart/form-data; boundary=")
    assert entetes["authorization"] == "Bot faux-jeton-bot"
    assert b'filename="' + NOM_JOINT.encode() + b'"' in corps   # le nom part en UTF-8, tel quel
    parties = _parties(entetes, corps)
    assert set(parties) == {"payload_json", "files[0]"}
    assert json.loads(parties["payload_json"][2]) == CONTENU
    assert parties["files[0]"][1:] == ("application/pdf", PDF)


def test_bot_request_429_rejoue_le_fichier(vrai_bot, caplog):
    caplog.set_level(logging.DEBUG, logger="app")
    lourd = b"%PDF-" + bytes(range(256)) * 4096   # 1 Mio
    vrai_bot.reponses.extend([
        httpx.Response(429, headers={"Retry-After": "0"}, json={"retry_after": 0}),
        httpx.Response(200, json={"id": "1"}),
    ])
    reponse = asyncio.run(discord_rsvp._bot_request(
        "POST", CHEMIN, json_body=CONTENU, fichier=(NOM_JOINT, lourd, "application/pdf"), delai=60.0))
    assert reponse.status_code == 200 and len(vrai_bot.vus) == 2
    assert [_parties(*vu)["files[0]"][2] for vu in vrai_bot.vus] == [lourd, lourd]
    vrai_bot.reponses.append(httpx.ConnectError("boom"))
    assert asyncio.run(discord_rsvp._bot_request(
        "POST", CHEMIN, json_body=CONTENU, fichier=(NOM_JOINT, lourd, "application/pdf"))) is None
    journal = "\n".join(r.getMessage() for r in caplog.records if r.name.startswith("app"))
    assert "429" in journal and "boom" in journal
    assert "Briefing" not in journal and "%PDF" not in journal and CONTENU["content"] not in journal
