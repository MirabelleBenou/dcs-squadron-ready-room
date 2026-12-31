"""Lot « Mon agenda » (`rr-v1.3.0+63`) : le flux iCalendar personnel d'un pilote (`app/agenda.py`). Hors ligne -- ni
base, ni réseau : la base est une doublure en mémoire qui lit les requêtes de l'application (patron de
`test_presence_retrait.py`) ; une base PostgreSQL réelle joue la carte des droits (`test_droits_routes.py`).

1. `construire_ics` (fonction pure) : un flux vide valide, un Présent et un Peut-être, la durée par défaut, l'UID
   stable, les heures en `Z`, l'échappement, le pliage à 75 octets en UTF-8, les CRLF ;
2. `selectionner` : Présent seul par défaut, Peut-être avec la case, Absent jamais, occurrence annulée absente,
   occurrence modifiée à son titre modifié, hors fenêtre absente, un privé caché à un rôle `planif.ami` mais pas à un
   administrateur ni à un pilote ;
3. les routes : créer puis lire le flux ; la base ne garde que l'empreinte ; remplacer l'adresse ; effacer ; jeton mal
   formé, inconnu ou profil archivé : 404 au même corps vide ; l'invité refusé aux quatre routes ; la case enregistrée
   adresse inactive ; le journal d'accès sans le jeton.
"""
from __future__ import annotations

import asyncio
import logging
import sys
import uuid
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qs, quote, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest
from fastapi import HTTPException, Response
from fastapi.routing import APIRoute
from sqlalchemy.dialects import postgresql

import app.agenda as agenda
from app import auth
from app.config import settings
from app.models import Event, OccurrenceOverride, Presence, Profile, RoleCapability

# Des identifiants fictifs de 18 chiffres.
ROLE_PILOTE = "700000000000000601"
ROLE_AMI = "700000000000000602"
ID_PILOTE, ID_AMI, ID_ADMIN = 700000000000000701, 700000000000000702, 700000000000000703
MAINTENANT = datetime(2026, 12, 20, 10, 0, tzinfo=timezone.utc)   # J = 20 décembre 2026 (Europe/Paris)
HOTE = "readyroom.example.org"


def _occ(**kw):
    """Une occurrence du flux, aux valeurs par défaut d'un Présent d'une heure et demie."""
    base = dict(event_id="11111111-1111-1111-1111-111111111111", occ_date=date(2026, 12, 21),
                start_at_utc=datetime(2026, 12, 21, 17, 0, tzinfo=timezone.utc), duree_min=90, titre="Soirée",
                description="", map_name=None, peut_etre=False, lien="")
    base.update(kw)
    return agenda.OccAgenda(**base)


def _lignes(ics: str) -> list[str]:
    """Les lignes logiques du flux (dépliées), sans la fin vide."""
    assert ics.endswith("\r\n")
    return ics.replace("\r\n ", "")[:-2].split("\r\n")


# --- 1. construire_ics ---------------------------------------------------------------------------------------------


def test_flux_vide_valide():
    ics = agenda.construire_ics([], MAINTENANT, HOTE)
    assert _lignes(ics) == [
        "BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Squadron Ready Room//Mon agenda//FR", "CALSCALE:GREGORIAN",
        "METHOD:PUBLISH", "X-WR-CALNAME:Ready Room", "REFRESH-INTERVAL;VALUE=DURATION:PT1H",
        "X-PUBLISHED-TTL:PT1H", "END:VCALENDAR"]


def test_present_et_peut_etre():
    ics = agenda.construire_ics(
        [_occ(titre="Mission", lien="https://x.example/#planif/evenement/e/2026-12-21", map_name="Syria"),
         _occ(event_id="22222222-2222-2222-2222-222222222222", titre="Briefing", peut_etre=True,
              start_at_utc=datetime(2026, 12, 22, 17, 0, tzinfo=timezone.utc), occ_date=date(2026, 12, 22))],
        MAINTENANT, HOTE)
    ls = _lignes(ics)
    assert ls.count("BEGIN:VEVENT") == 2 and ls.count("END:VEVENT") == 2
    assert "SUMMARY:Mission" in ls and "STATUS:CONFIRMED" in ls
    assert "SUMMARY:? Briefing" in ls and "STATUS:TENTATIVE" in ls
    assert "LOCATION:Syria" in ls
    assert "URL:https://x.example/#planif/evenement/e/2026-12-21" in ls
    # La description : le lien profond seul quand la description est vide.
    assert "DESCRIPTION:https://x.example/#planif/evenement/e/2026-12-21" in ls
    assert ls.index("SUMMARY:Mission") < ls.index("SUMMARY:? Briefing")   # triés par début


def test_description_puis_ligne_vide_puis_lien():
    ics = agenda.construire_ics([_occ(description="Au programme", lien="https://x.example/#a")], MAINTENANT, HOTE)
    assert "DESCRIPTION:Au programme\\n\\nhttps://x.example/#a" in _lignes(ics)


def test_duree_par_defaut_120_minutes_et_heures_en_z():
    ics = agenda.construire_ics([_occ(duree_min=None), _occ(duree_min=90, occ_date=date(2026, 12, 22),
                                 start_at_utc=datetime(2026, 12, 22, 17, 0, tzinfo=timezone.utc))], MAINTENANT, HOTE)
    ls = _lignes(ics)
    assert "DTSTART:20261221T170000Z" in ls and "DTEND:20261221T190000Z" in ls   # absente : 120 minutes
    assert "DTSTART:20261222T170000Z" in ls and "DTEND:20261222T183000Z" in ls   # 90 minutes
    assert "DTSTAMP:20261220T100000Z" in ls


def test_uid_stable_d_une_lecture_a_l_autre():
    a = agenda.construire_ics([_occ()], MAINTENANT, HOTE)
    b = agenda.construire_ics([_occ()], MAINTENANT + timedelta(hours=3), HOTE)
    uid = "UID:11111111-1111-1111-1111-111111111111-20261221@" + HOTE
    assert uid in _lignes(a) and uid in _lignes(b)


def test_echappement_des_valeurs_texte():
    ics = agenda.construire_ics([_occ(titre="a\\b;c,d", description="ligne 1\nligne 2\r\nligne 3", map_name="Mer, Noire")],
                                MAINTENANT, HOTE)
    ls = _lignes(ics)
    assert "SUMMARY:a\\\\b\\;c\\,d" in ls
    assert "DESCRIPTION:ligne 1\\nligne 2\\nligne 3" in ls
    assert "LOCATION:Mer\\, Noire" in ls


def test_pliage_a_75_octets_en_utf8_et_depliage_a_l_identique():
    longue = "Départ à 20 h — réunion des équipages ; vérifiez vos cartes, ✈ 🚁 « très important ». " * 6
    ics = agenda.construire_ics([_occ(description=longue, titre="Titre éé" * 20)], MAINTENANT, HOTE)
    brut = ics.encode("utf-8")
    physiques = brut.split(b"\r\n")[:-1]
    assert max(len(l) for l in physiques) <= 75
    assert any(l.startswith(b" ") for l in physiques)   # au moins une ligne repliée
    for l in physiques:
        l.decode("utf-8")   # aucune ligne ne coupe un caractère
    attendu = "DESCRIPTION:" + agenda._echapper(longue)
    assert attendu in _lignes(ics)   # le dépliage rend la ligne à l'identique


def test_crlf_partout():
    ics = agenda.construire_ics([_occ(description="a\nb")], MAINTENANT, HOTE)
    assert "\n" not in ics.replace("\r\n", "")
    assert "\r" not in ics.replace("\r\n", "")


# --- 2. selectionner -----------------------------------------------------------------------------------------------


class _Resultat:
    def __init__(self, valeurs):
        self._valeurs = list(valeurs)

    def scalars(self):
        return self

    def all(self):
        return self._valeurs

    def first(self):
        return self._valeurs[0] if self._valeurs else None


class _Base:
    """Une base en mémoire : des profils, évènements, exceptions, réponses et capacités. Elle lit les requêtes de
    l'application (l'entité sélectionnée, ses paramètres compilés) ; `commits` compte les validations."""

    def __init__(self, profils=(), evenements=(), exceptions=(), presences=(), capacites=()):
        self.profils = {p.id: p for p in profils}
        self.evenements = list(evenements)
        self.exceptions = list(exceptions)
        self.presences = list(presences)
        self.capacites = set(capacites)
        self.commits = 0

    async def get(self, modele, cle, **_kw):
        assert modele is Profile, modele
        return self.profils.get(cle)

    async def execute(self, stmt):
        entite = stmt.column_descriptions[0]["entity"]
        p = stmt.compile(dialect=postgresql.dialect()).params
        if entite is Profile:   # la recherche par l'empreinte
            return _Resultat([x for x in self.profils.values() if x.agenda_empreinte == p["agenda_empreinte_1"]])
        if entite is Presence:   # le profil, les états et la fenêtre, lus des paramètres de la requête
            return _Resultat([x for x in self.presences
                              if x.profile_id == p["profile_id_1"] and x.state in p["state_1"]
                              and p["occ_date_1"] <= x.occ_date <= p["occ_date_2"]])
        if entite is Event:
            return _Resultat(self.evenements)
        if entite is OccurrenceOverride:
            return _Resultat(self.exceptions)
        assert entite is RoleCapability, entite   # la seule autre lecture : les rôles du profil qui portent `planif.ami`
        roles = next(v for v in p.values() if isinstance(v, list))
        return _Resultat(sorted(r for r, c in self.capacites if c == "planif.ami" and r in roles))

    async def commit(self):
        self.commits += 1


def _profil(pid=ID_PILOTE, roles=(ROLE_PILOTE,), peut_etre=False, archive=False, empreinte=None):
    return Profile(id=pid, username=f"pilote-{pid}", locale="fr", tz="Europe/Paris", roles_snapshot=list(roles),
                   agenda_empreinte=empreinte, agenda_le=None, agenda_peut_etre=peut_etre,
                   archived_at=MAINTENANT if archive else None)


def _evenement(titre="Soirée", debut=None, duree=None, prive=False, recurrence=None, map_name=None, description=""):
    debut = debut or datetime(2026, 12, 22, 19, 0, tzinfo=timezone.utc)
    return Event(id=uuid.uuid4(), type="jeulibre", game_label=None, map_name=map_name, title=titre,
                 description=description, start_at=debut, duration_min=duree, recurrence=recurrence, prive=prive,
                 created_by=ID_ADMIN, created_at=debut, updated_at=debut)


def _rep(ev, jour, etat, pid=ID_PILOTE):
    return Presence(id=uuid.uuid4(), event_id=ev.id, occ_date=jour, profile_id=pid, state=etat)


def _reglages(monkeypatch):
    monkeypatch.setattr(auth, "_acces_serveur_cache", False)   # l'ouverture à tout le serveur éteinte
    monkeypatch.setattr(settings, "BASE_URL", "https://" + HOTE + "/")
    monkeypatch.setattr(settings, "ADMIN_IDS", str(ID_ADMIN))
    monkeypatch.setattr(settings, "ADMINS_NOMMES", frozenset())


def _choisir(base, profil=None):
    return asyncio.run(agenda.selectionner(base, profil or _profil(), MAINTENANT))


def test_present_seul_par_defaut_puis_peut_etre_avec_la_case(monkeypatch):
    _reglages(monkeypatch)
    ev_p, ev_m, ev_a = _evenement("Présent"), _evenement("Peut-être"), _evenement("Absent")
    jour = date(2026, 12, 22)
    base = _Base(evenements=[ev_p, ev_m, ev_a],
                 presences=[_rep(ev_p, jour, "present"), _rep(ev_m, jour, "maybe"), _rep(ev_a, jour, "absent")])
    assert [o.titre for o in _choisir(base)] == ["Présent"]
    avec = sorted((o.titre, o.peut_etre) for o in _choisir(base, _profil(peut_etre=True)))
    assert avec == [("Peut-être", True), ("Présent", False)]   # Absent : jamais


def test_la_reponse_d_un_autre_pilote_n_entre_pas(monkeypatch):
    _reglages(monkeypatch)
    ev = _evenement()
    base = _Base(evenements=[ev], presences=[_rep(ev, date(2026, 12, 22), "present", pid=ID_AMI)])
    assert _choisir(base) == []


def test_occurrence_annulee_absente_et_modifiee_a_son_titre(monkeypatch):
    _reglages(monkeypatch)
    # Un lundi à 19 h de Paris (18 h UTC) ; trois lundis dans la fenêtre.
    serie = _evenement("Série", debut=datetime(2026, 12, 21, 18, 0, tzinfo=timezone.utc),
                       recurrence={"freq": "weekly", "interval": 1, "weekdays": [0], "end": {"type": "never"}})
    j1, j2, j3 = date(2026, 12, 21), date(2026, 12, 28), date(2027, 1, 4)
    base = _Base(evenements=[serie],
                 exceptions=[OccurrenceOverride(id=uuid.uuid4(), event_id=serie.id, occ_date=j2, status="cancelled", patch=None),
                             OccurrenceOverride(id=uuid.uuid4(), event_id=serie.id, occ_date=j3, status="modified",
                                                patch={"title": "Titre changé", "duration_min": 45})],
                 presences=[_rep(serie, j1, "present"), _rep(serie, j2, "present"), _rep(serie, j3, "present")])
    occs = {o.occ_date: o for o in _choisir(base)}
    assert sorted(occs) == [j1, j3]   # le 28 : annulée, absente
    assert occs[j1].titre == "Série"
    assert occs[j3].titre == "Titre changé" and occs[j3].duree_min == 45
    assert occs[j1].lien == f"https://{HOTE}/#planif/evenement/{serie.id}/2026-12-21"   # `BASE_URL` sans `/` final


def test_une_date_sans_reponse_n_entre_pas(monkeypatch):
    _reglages(monkeypatch)
    serie = _evenement("Série", debut=datetime(2026, 12, 21, 18, 0, tzinfo=timezone.utc),
                       recurrence={"freq": "weekly", "interval": 1, "weekdays": [0], "end": {"type": "never"}})
    base = _Base(evenements=[serie], presences=[_rep(serie, date(2026, 12, 28), "present")])
    assert [o.occ_date for o in _choisir(base)] == [date(2026, 12, 28)]


def test_hors_fenetre_absente(monkeypatch):
    _reglages(monkeypatch)   # J = 20/12/2026 : la fenêtre va du 20/11/2026 au 20/03/2027
    dans_av, dans_ap = date(2026, 11, 20), date(2027, 3, 20)
    avant, apres = date(2026, 11, 19), date(2027, 3, 21)
    ev = [_evenement(f"e{i}", debut=datetime.combine(j, datetime.min.time(), tzinfo=timezone.utc) + timedelta(hours=19))
          for i, j in enumerate([dans_av, dans_ap, avant, apres])]
    base = _Base(evenements=ev, presences=[_rep(e, j, "present") for e, j in zip(ev, [dans_av, dans_ap, avant, apres])])
    assert sorted(o.occ_date for o in _choisir(base)) == [dans_av, dans_ap]


def test_prive_cache_a_un_role_ami_present_pour_un_admin_et_un_pilote(monkeypatch):
    _reglages(monkeypatch)
    ev = _evenement("Privé", prive=True)
    jour = date(2026, 12, 22)
    capacites = {(ROLE_AMI, "planif.ami")}
    ami = _profil(ID_AMI, roles=[ROLE_PILOTE, ROLE_AMI])
    admin = _profil(ID_ADMIN, roles=[ROLE_AMI])   # un administrateur ne se voit jamais cacher un privé
    pilote = _profil(ID_PILOTE, roles=[ROLE_PILOTE])
    base = _Base(evenements=[ev], capacites=capacites,
                 presences=[_rep(ev, jour, "present", pid=p.id) for p in (ami, admin, pilote)])
    assert _choisir(base, ami) == []
    assert [o.titre for o in _choisir(base, admin)] == ["Privé"]
    assert [o.titre for o in _choisir(base, pilote)] == ["Privé"]


# --- 3. les routes --------------------------------------------------------------------------------------------------


MEMBRE = {"id": str(ID_PILOTE), "roles": [ROLE_PILOTE]}


def _poster(base, user=MEMBRE, corps=None):
    return asyncio.run(agenda.creer_agenda(Response(), corps, user=user, db=base))


def _jeton_de(reponse: dict) -> str:
    return reponse["url"].rsplit("/", 1)[1].removesuffix(".ics")


def _client(base):
    from starlette.testclient import TestClient

    from app.db import get_db
    from app.main import app

    async def _db():
        return base

    app.dependency_overrides[get_db] = _db
    return TestClient(app, base_url="https://t", raise_server_exceptions=True, follow_redirects=False), app


def test_poster_puis_lire_le_flux_et_la_base_ne_garde_que_l_empreinte(monkeypatch):
    _reglages(monkeypatch)
    profil = _profil()
    ev = _evenement("Mission", map_name="Syria")
    base = _Base(profils=[profil], evenements=[ev], presences=[_rep(ev, date(2026, 12, 22), "present")])
    etat = asyncio.run(agenda.lire_agenda(user=MEMBRE, db=base))
    assert etat == {"actif": False, "depuis": None, "peut_etre": False}

    rep = _poster(base)
    jeton = _jeton_de(rep)
    assert len(jeton) == 43 and rep["url"] == f"https://{HOTE}/agenda/{jeton}.ics"
    assert rep["webcal"] == f"webcal://{HOTE}/agenda/{jeton}.ics"
    assert rep["google"] == "https://calendar.google.com/calendar/r?cid=" + quote(rep["webcal"], safe="")
    assert parse_qs(urlsplit(rep["google"]).query)["cid"] == [rep["webcal"]]
    assert rep["actif"] is True and rep["depuis"] and rep["peut_etre"] is False
    assert base.commits == 1
    # La base : l'empreinte seule, le jeton en clair nulle part dans le profil.
    assert profil.agenda_empreinte == agenda.empreinte(jeton) and len(profil.agenda_empreinte) == 64
    for nom, valeur in vars(profil).items():
        assert jeton not in str(valeur), nom

    client, app = _client(base)
    try:
        r = client.get(f"/agenda/{jeton}.ics")
    finally:
        app.dependency_overrides.clear()
    assert r.status_code == 200
    assert r.headers["content-type"] == "text/calendar; charset=utf-8"
    assert r.headers["cache-control"] == "no-cache, private"
    assert r.headers["content-disposition"] == 'inline; filename="ready-room.ics"'
    assert r.headers["x-robots-tag"] == "noindex"
    assert r.headers["referrer-policy"] == "no-referrer"
    assert "SUMMARY:Mission" in r.text and "LOCATION:Syria" in r.text and r.text.endswith("END:VCALENDAR\r\n")
    # Le flux ne porte pas le jeton non plus.
    assert jeton not in r.text


def test_head_du_flux_memes_statuts_et_en_tetes_sans_corps(monkeypatch):
    _reglages(monkeypatch)
    profil = _profil()
    base = _Base(profils=[profil])
    jeton = _jeton_de(_poster(base))
    client, app = _client(base)
    try:
        h = client.head(f"/agenda/{jeton}.ics")
        g = client.get(f"/agenda/{jeton}.ics")
        inconnu = client.head("/agenda/" + "A" * 43 + ".ics")
        mal_forme = client.head("/agenda/court.ics")
    finally:
        app.dependency_overrides.clear()
    assert h.status_code == 200 and h.content == b""
    assert h.headers["content-type"].startswith("text/calendar")
    for nom in ("cache-control", "content-disposition", "x-robots-tag", "referrer-policy"):
        assert h.headers[nom] == g.headers[nom], nom
    assert g.status_code == 200 and g.text.startswith("BEGIN:VCALENDAR")
    assert inconnu.status_code == 404 and mal_forme.status_code == 404 and inconnu.content == b""


def test_un_second_post_remplace_l_adresse(monkeypatch):
    _reglages(monkeypatch)
    profil = _profil()
    base = _Base(profils=[profil])
    ancien = _jeton_de(_poster(base))
    nouveau = _jeton_de(_poster(base))
    assert ancien != nouveau
    client, app = _client(base)
    try:
        assert client.get(f"/agenda/{ancien}.ics").status_code == 404
        assert client.get(f"/agenda/{nouveau}.ics").status_code == 200
    finally:
        app.dependency_overrides.clear()


def test_delete_efface_l_adresse_et_garde_la_case(monkeypatch):
    _reglages(monkeypatch)
    profil = _profil()
    base = _Base(profils=[profil])
    jeton = _jeton_de(_poster(base, corps=agenda.AgendaIn(peut_etre=True)))
    assert profil.agenda_peut_etre is True   # posée par le POST
    reponse = asyncio.run(agenda.effacer_agenda(user=MEMBRE, db=base))
    assert reponse.status_code == 204 and reponse.body == b""
    assert profil.agenda_empreinte is None and profil.agenda_le is None and profil.agenda_peut_etre is True
    client, app = _client(base)
    try:
        assert client.get(f"/agenda/{jeton}.ics").status_code == 404
    finally:
        app.dependency_overrides.clear()
    assert asyncio.run(agenda.lire_agenda(user=MEMBRE, db=base)) == {"actif": False, "depuis": None, "peut_etre": True}


def test_trois_404_au_meme_corps_vide(monkeypatch):
    _reglages(monkeypatch)
    archive = _profil(ID_AMI, archive=True)
    base = _Base(profils=[_profil(), archive])
    jeton_archive = _jeton_de(_poster(base, user={"id": str(ID_AMI), "roles": []}))
    assert archive.agenda_empreinte is not None
    client, app = _client(base)
    try:
        reponses = [client.get("/agenda/" + "x" * 42 + ".ics"),            # mal formé : trop court
                    client.get("/agenda/" + "x" * 43 + "!.ics"),           # mal formé : un caractère hors de l'alphabet
                    client.get("/agenda/" + "A" * 43 + ".ics"),            # bien formé, inconnu
                    client.get(f"/agenda/{jeton_archive}.ics")]            # profil archivé
    finally:
        app.dependency_overrides.clear()
    assert [r.status_code for r in reponses] == [404, 404, 404, 404]
    assert {r.content for r in reponses} == {b""}


def test_put_enregistre_la_case_adresse_inactive(monkeypatch):
    _reglages(monkeypatch)
    profil = _profil()
    base = _Base(profils=[profil])
    etat = asyncio.run(agenda.regler_agenda(agenda.CaseIn(peut_etre=True), user=MEMBRE, db=base))
    assert etat == {"actif": False, "depuis": None, "peut_etre": True} and profil.agenda_peut_etre is True
    assert profil.agenda_empreinte is None
    etat = asyncio.run(agenda.regler_agenda(agenda.CaseIn(peut_etre=False), user=MEMBRE, db=base))
    assert etat["peut_etre"] is False and base.commits == 2


def test_les_routes_ne_lisent_que_le_profil_du_compte(monkeypatch):
    _reglages(monkeypatch)
    moi, autre = _profil(), _profil(ID_AMI)
    base = _Base(profils=[moi, autre])
    _poster(base)
    assert moi.agenda_empreinte is not None and autre.agenda_empreinte is None


def test_l_invite_est_refuse_aux_quatre_routes():
    invite = {"id": "0", "roles": [], "invite": True}
    with pytest.raises(HTTPException) as e:
        asyncio.run(agenda.pilote_connecte(invite))
    assert e.value.status_code == 403
    assert asyncio.run(agenda.pilote_connecte(MEMBRE)) == MEMBRE
    # Les quatre routes de pilote passent toutes par cette garde (le 401 anonyme vient de `get_current_user`).
    from app.main import app

    routes = [r for r in app.routes if isinstance(r, APIRoute) and r.path == "/api/agenda"]
    assert sorted(m for r in routes for m in r.methods) == ["DELETE", "GET", "POST", "PUT"]
    for r in routes:
        assert agenda.pilote_connecte in [d.call for d in r.dependant.dependencies], r.methods


def test_l_invite_refuse_en_http():
    from starlette.testclient import TestClient

    from app.auth import get_current_user
    from app.main import app

    async def _invite():
        return {"id": "0", "roles": [], "invite": True}

    app.dependency_overrides[get_current_user] = _invite
    try:
        r = TestClient(app, base_url="https://t").get("/api/agenda")
    finally:
        app.dependency_overrides.clear()
    assert r.status_code == 403


def test_le_journal_d_acces_ne_porte_pas_le_jeton():
    jeton = agenda.nouveau_jeton()
    enr = logging.LogRecord("uvicorn.access", logging.INFO, "x", 1, '%s - "%s %s HTTP/%s" %d',
                            ("10.0.0.1:5000", "GET", f"/agenda/{jeton}.ics", "1.1", 200), None)
    assert agenda._MasqueJeton().filter(enr) is True
    ligne = enr.getMessage()
    assert jeton not in ligne and "/agenda/***.ics" in ligne
    # Les autres chemins ne bougent pas.
    autre = logging.LogRecord("uvicorn.access", logging.INFO, "x", 1, '%s - "%s %s HTTP/%s" %d',
                              ("10.0.0.1:5000", "GET", "/api/me", "1.1", 200), None)
    agenda._MasqueJeton().filter(autre)
    assert "/api/me" in autre.getMessage()
    # Le filtre est bien posé sur le journal d'accès d'uvicorn.
    assert any(isinstance(f, agenda._MasqueJeton) for f in logging.getLogger("uvicorn.access").filters)


def test_jeton_43_caracteres_url_safe_et_empreinte_sha256():
    j = agenda.nouveau_jeton()
    assert agenda._FORME_JETON.fullmatch(j)
    assert agenda.empreinte(j) == __import__("hashlib").sha256(j.encode()).hexdigest()
    assert agenda.nouveau_jeton() != j
