"""Lot « Les impacts sur une piste » (`rr-v1.3.0+48`) -- la piste de chaque impact, comptée par tireur, montrée au journal
du vol, au Bilan du vol, au Bilan des destructions de la séance et à la fiche d'un impact de la carte.

Hors ligne, sur des `.rrlog` v6 SYNTHÉTIQUES construits ici (noms inventés, aucune donnée de production) et sur la vraie
donnée des pistes (`app/data/pistes_dcs.json`) ; dix tests :

1. `test_piste_de` -- le centre, un bord à 1 m dedans et dehors, le seuil, entre deux pistes parallèles, un croisement
   et sa règle d'égalité, deux pistes du même nom, un théâtre sans pistes, `None`.
2. `test_donnee` -- la pièce : son sha256, ses trois théâtres, la forme de chaque piste.
3. `test_extraire_la_piste` -- un `.rrlog` v6 sur Syria : la clé `piste` de chaque impact, un `hit` sur une balise
   `RUNWAY_…` -> l'impact reste au point de l'arme (`coups` nomme la balise), un théâtre sans pistes, un hit sur une balise hors de toute piste.
4. `test_resume_par_piste` -- `resume` : `impacts_piste_par_tireur` (n, t, tri) ; seulement les tireurs qui en ont.
5. `test_pistes_des_tireurs` -- le regroupement par `(aerodrome, piste)`, les `n` additionnés, le plus petit `t`, le tri ; `None`.
6. `test_fichier_sans_piste` -- le format 2 relu : un impact du `+46` (sans `piste`) vaut `None` ; l'aller-retour garde la clé.
7. `test_route_carte_piste` -- `/carte` : la clé `piste` de chaque impact, `None` hors piste ; aucune requête de plus.
8. `test_routes_vol_et_seance` -- de bout en bout (ingestion, recalcul) : `pistes_impacts` du vol et de la séance, et la
   touche de piste par passe a disparu de `stats`.
9. `test_balise_sans_effet_sur_le_bilan` -- un `hit` sur une balise ne change ni les évènements, ni le cimetière, ni les kills.
10. `test_donnee_dans_l_empreinte` -- `pistes_dcs.json` entre dans l'empreinte du moteur.
"""
from __future__ import annotations

import asyncio
import gzip
import hashlib
import json
import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from app.debrief import api, engine, pistes, revision
from app.debrief_models import DebriefSession
from test_debrief_carte import _FauxDb, _monde, _session
from test_impacts import _coup, _impact, _journal as _journal_texte, _ecrire, _l, _o_arme, _p, _e as _e_impact
from test_rrlog_batiments import AVION, _journal, _vols
from test_rrlog_ingestion import _base, banc, chiffres, lire_rrlog  # noqa: F401 -- `banc` est une fixture pytest
from test_rrlog_sources import ADMIN, _base_lot, admin  # noqa: F401 -- `admin` est une fixture pytest

DONNEE = Path(__file__).resolve().parent.parent / "app" / "data" / "pistes_dcs.json"
SHA256_DONNEE = "3d50961ffc7ee021b5bcbd41d6f2d863709acd688eebd06ad01f2b8e1b0a084e"

# Abu al-Duhur 27-09 (Syria) : centre (76049,0 ; 111344,9), 2 660,8 m sur 60 m. Les points ci-dessous sont à `long` mètres
# du centre le long de la piste et `trav` mètres de travers (calculés hors du code, à 0,1 m).
CENTRE = (76049.0, 111344.9)
SEUIL_DEDANS, SEUIL_DEHORS = (76138.2, 110018.5), (76138.3, 110016.5)          # long = 1 329,4 m et 1 331,4 m
BORD_DEDANS, BORD_DEHORS = (76077.9, 111346.8), (76079.9, 111347.0)            # trav = 29 m et 31 m
# Deux pistes qui se croisent : Hamburg 23-05 (|trav| 10) et 33-15 (30) ; Wunstorf 26-08 et 21-03 (19 et 19).
HAMBURG, WUNSTORF = (-62454.5, -690978.1), (-186485.4, -748735.1)
# Hannover : 27L-09R et 27R-09L, deux pistes parallèles, leurs centres et le point à mi-chemin.
HANNOVER_L, HANNOVER_R = (-189701.6, -731558.7), (-188116.2, -732281.8)
TEL_NOF = ("Tel Nof", "33-15")
PISTE_ABU = {"aerodrome": "Abu al-Duhur", "piste": "27-09"}


def _entete(theatre: str) -> str:
    return f"H\trrlog\t6\t1.2.0\tMission_Essai\t{theatre}\t1985-06-12\t25200\t2026-12-10T20:00:00Z"


def _texte(theatre: str = "Syria") -> str:
    """Un `.rrlog` v6 synthétique : le tireur 100 lâche cinq bombes (301 au centre de la piste, 302 au seuil, 303 à son bord,
    304 et 305 hors piste), 306 touche une balise de piste, 307 une balise hors piste ; l'IA 110 en lâche une (308)
    sur la piste. Chaque bombe finit à moins de 5 m du sol : l'impact est `mesure`, au dernier point."""
    objets = [
        _l("O", 1.0, 100, "SLOT-A", "avion", "F-4E-45MC", "Unite-A", 2, 2, "Groupe-A", "Pilote A"),
        _l("O", 1.0, 110, "", "avion", "A-10C", "Unite-B", 2, 2, "Groupe-B", ""),
        _l("O", 1.0, 400, "", "decor", "RUNWAY_OMNI_WHITE", "", 1, 1, "", ""),      # une balise de piste
        _l("O", 1.0, 401, "", "decor", "RUNWAY_OMNI_YELLOW", "", 1, 1, "", ""),     # une autre, hors piste
        _l("O", 1.0, 410, "", "decor", "Arbre", "", 1, 1, "", ""),                  # un arbre : pas une cible
    ] + [_o_arme(oid, "Mk-82", "3") for oid in range(301, 309)]
    fins = {
        301: CENTRE, 302: SEUIL_DEDANS, 303: BORD_DEDANS, 304: SEUIL_DEHORS, 305: BORD_DEHORS,
        306: (5.0, 5.0), 307: (9000.0, 9000.0), 308: CENTRE,
    }
    trajets = []
    for k, (oid, (x, y)) in enumerate(fins.items()):
        t = 20.0 + 10 * k
        trajets += [_p(t, oid, x - 5, y, 50, 40), _p(t + 1, oid, x, y, 3, 2)]
    evenements = [_e_impact(19.0 + 10 * k, "S_EVENT_SHOT", 110 if oid == 308 else 100, arme_id=oid, arme="Mk-82")
                  for k, oid in enumerate(fins)]
    # 306 : un coup au but sur une balise, à sa position (le point d'impact est celui de la balise, pas la fin de la trajectoire) ;
    # 307 : un coup au but sur une balise hors de toute piste ; un arbre n'est pas une cible.
    evenements += [
        _e_impact(51.0, "S_EVENT_HIT", 100, 410, 306, "Mk-82", pos_cible=(1, 1, 1)),
        _e_impact(51.5, "S_EVENT_HIT", 100, 400, 306, "Mk-82", pos_cible=(int(CENTRE[0]), int(CENTRE[1]), 5)),
        _e_impact(61.0, "S_EVENT_HIT", 100, 401, 307, "Mk-82", pos_cible=(9000, 9000, 5)),
    ]
    return _journal_texte(*objets, *trajets, *evenements, entete=_entete(theatre))


def _par_arme(impacts: list[dict]) -> dict[str, dict]:
    return {i["arme_id"]: i for i in impacts}


# =============================================================================
# 1. La fonction pure
# =============================================================================


def test_piste_de() -> None:
    # Le centre ; un bord à 1 m dedans (29 m de travers) et à 1 m dehors (31 m) ; le seuil à 1 m dedans et dehors.
    assert pistes.piste_de("syria", *CENTRE) == PISTE_ABU
    assert pistes.piste_de("syria", *BORD_DEDANS) == PISTE_ABU and pistes.piste_de("syria", *BORD_DEHORS) is None
    assert pistes.piste_de("syria", *SEUIL_DEDANS) == PISTE_ABU and pistes.piste_de("syria", *SEUIL_DEHORS) is None
    # Aucune marge : la piste rendue est exactement `{"aerodrome", "piste"}` ; le bord exact compte (point sur le centre du bord).
    p = next(p for p in json.loads(DONNEE.read_text(encoding="utf-8"))["theatres"]["syria"] if p["piste"] == "27-09" and p["aerodrome"] == "Abu al-Duhur")
    assert list(pistes.piste_de("syria", *CENTRE)) == ["aerodrome", "piste"]
    c, s = math.cos(p["cap"]), math.sin(p["cap"])
    sur_le_bord = (p["x"] + p["largeur"] / 2 * s, p["y"] + p["largeur"] / 2 * c)
    assert pistes.piste_de("syria", *sur_le_bord) == PISTE_ABU                      # |trav| == largeur / 2 : compris
    # Le même point sur un autre théâtre, un théâtre sans pistes dans la donnée, `None` : aucune piste.
    assert pistes.piste_de("caucasus", *CENTRE) is None
    assert pistes.piste_de("kola", *CENTRE) is None and pistes.piste_de("sinai", *CENTRE) is None
    assert pistes.piste_de(None, *CENTRE) is None and pistes.piste_de("", *CENTRE) is None
    # Une piste à chaque centre de deux parallèles ; à mi-chemin entre elles, aucune.
    assert pistes.piste_de("germanycw", *HANNOVER_L) == {"aerodrome": "Hannover", "piste": "27L-09R"}
    assert pistes.piste_de("germanycw", *HANNOVER_R) == {"aerodrome": "Hannover", "piste": "27R-09L"}
    milieu = ((HANNOVER_L[0] + HANNOVER_R[0]) / 2, (HANNOVER_L[1] + HANNOVER_R[1]) / 2)
    assert pistes.piste_de("germanycw", *milieu) is None
    # Un croisement : la piste dont le point est le plus près de l'axe (Hamburg : 10 m contre 30 m)...
    assert pistes.piste_de("germanycw", *HAMBURG) == {"aerodrome": "Hamburg", "piste": "23-05"}
    # ... et, à égalité de `int(|trav|)` (19 et 19), la première du fichier (Wunstorf 26-08 avant 21-03).
    ordre = [p["piste"] for p in json.loads(DONNEE.read_text(encoding="utf-8"))["theatres"]["germanycw"] if p["aerodrome"] == "Wunstorf"]
    assert ordre.index("26-08") < ordre.index("21-03")
    assert pistes.piste_de("germanycw", *WUNSTORF) == {"aerodrome": "Wunstorf", "piste": "26-08"}
    # Deux pistes du même nom (Tel Nof, 33-15) : l'une comme l'autre rend le même nom, qui se compte ensemble.
    deux = [p for p in json.loads(DONNEE.read_text(encoding="utf-8"))["theatres"]["syria"] if (p["aerodrome"], p["piste"]) == TEL_NOF]
    assert len(deux) == 2
    assert {tuple(pistes.piste_de("syria", p["x"], p["y"]).values()) for p in deux} == {TEL_NOF}


def test_donnee() -> None:
    octets = DONNEE.read_bytes()
    assert hashlib.sha256(octets).hexdigest() == SHA256_DONNEE
    d = json.loads(octets)
    assert d["format"] == "rr-pistes-dcs-v1" and set(d["theatres"]) == {"caucasus", "germanycw", "syria"}
    for liste in d["theatres"].values():
        assert liste and all(set(p) == {"aerodrome", "piste", "x", "y", "cap", "longueur", "largeur"} for p in liste)


# =============================================================================
# 2. La lecture du `.rrlog`
# =============================================================================


def test_extraire_la_piste(tmp_path) -> None:
    p = pistes.extraire(_ecrire(tmp_path, _texte()))
    vus = _par_arme(p.impacts)
    assert all("piste" in i and list(i)[-3:] == ["piste", "coups", "but"] for i in p.impacts)
    # Dans le rectangle : au centre, au seuil et au bord (1 m dedans) ; hors : à 1 m dehors.
    assert vus["301"]["piste"] == PISTE_ABU and vus["302"]["piste"] == PISTE_ABU and vus["303"]["piste"] == PISTE_ABU
    assert vus["304"]["piste"] is None and vus["305"]["piste"] is None
    assert vus["308"]["piste"] == PISTE_ABU and vus["308"]["tireur_id"] == "110"       # une IA aussi : le calcul est au fichier
    assert [vus[k]["etat"] for k in ("301", "302", "303", "304", "305")] == ["mesure"] * 5
    # Une balise de piste touchée par une arme tombée ailleurs : l'impact reste au point de l'arme (5, 5), hors piste -- la piste ne
    # vient plus de la balise ; `coups` garde la balise (genre `balise`, à sa position) et l'arbre (genre `decor`).
    b = vus["306"]
    assert (b["etat"], (b["x"], b["y"]), b["piste"], b["t"]) == ("mesure", (5, 5), None, 71.0)
    assert [(k["objet"], k["genre"], k["type"], k["t"]) for k in b["coups"]] == [
        ("410", "decor", "Arbre", 51.0), ("400", "balise", "RUNWAY_OMNI_WHITE", 51.5)]
    assert [(k["x"], k["y"]) for k in b["coups"]] == [(1, 1), (76049, 111344)]
    assert b["coups"][1]["d"] == round(math.hypot(76049 - 5, 111344 - 5))
    # Une balise hors de toute piste, au point de l'arme : distance 0.
    h = vus["307"]
    assert (h["etat"], (h["x"], h["y"]), h["piste"]) == ("mesure", (9000, 9000), None)
    assert [(k["genre"], k["type"], k["d"]) for k in h["coups"]] == [("balise", "RUNWAY_OMNI_YELLOW", 0)]
    # Le même journal sur un théâtre sans pistes dans la donnée, ou inconnu : aucune piste, les points ne changent pas.
    for theatre in ("Kola", "Inconnu", ""):
        q = pistes.extraire(_ecrire(tmp_path, _texte(theatre), nom="autre.rrlog.gz"))
        assert [i["piste"] for i in q.impacts] == [None] * len(q.impacts)
        assert [(i["arme_id"], i["x"], i["y"]) for i in q.impacts] == [(i["arme_id"], i["x"], i["y"]) for i in p.impacts]
    # Le théâtre de la ligne `H`, quelle que soit la casse : `GermanyCW` n'a pas les pistes de Syria.
    assert {i["piste"] for i in pistes.extraire(_ecrire(tmp_path, _texte("GermanyCW"), nom="de.rrlog.gz")).impacts} == {None}
    assert pistes.extraire(_ecrire(tmp_path, _texte("SYRIA"), nom="maj.rrlog.gz")).impacts == p.impacts


def test_resume_par_piste(tmp_path) -> None:
    p = pistes.extraire(_ecrire(tmp_path, _texte()))
    r = pistes.resume(p, 99)
    # Le tireur 100 : 301 (t 21), 302 (t 31) et 303 (t 41) sur la même piste -> n = 3, t = 21 (306 touche une balise de la piste,
    # mais tombe hors piste : elle ne compte plus) ;
    # le tireur 110 : 308 ; le tireur sans impact sur une piste n'a pas d'entrée.
    assert r["impacts_piste_par_tireur"] == {
        "100": [{"aerodrome": "Abu al-Duhur", "piste": "27-09", "n": 3, "t": 21.0}],
        "110": [{"aerodrome": "Abu al-Duhur", "piste": "27-09", "n": 1, "t": 91.0}],
    }
    assert r["impacts_par_tireur"] == {"100": 7, "110": 1}
    assert pistes.resume(pistes.Pistes(), 0)["impacts_piste_par_tireur"] == {}
    # Une entrée par piste, triées par `t`, puis `aerodrome`, puis `piste`.
    a = pistes.Pistes(impacts=[
        _impact(50.0, "1", "100", "mesure", (0, 0), piste={"aerodrome": "B", "piste": "09-27"}),
        _impact(40.0, "2", "100", "mesure", (0, 0), piste={"aerodrome": "A", "piste": "10-28"}),
        _impact(40.0, "3", "100", "mesure", (0, 0), piste={"aerodrome": "A", "piste": "09-27"}),
        _impact(60.0, "4", "100", "mesure", (0, 0), piste={"aerodrome": "B", "piste": "09-27"}),
        _impact(70.0, "5", "100", "mesure", (0, 0)),
        _impact(80.0, "6", "200", "mesure", (0, 0)),
    ])
    assert pistes.resume(a, 0)["impacts_piste_par_tireur"] == {"100": [
        {"aerodrome": "A", "piste": "09-27", "n": 1, "t": 40.0},
        {"aerodrome": "A", "piste": "10-28", "n": 1, "t": 40.0},
        {"aerodrome": "B", "piste": "09-27", "n": 2, "t": 50.0},
    ]}


def test_pistes_des_tireurs() -> None:
    abu = {"aerodrome": "Abu al-Duhur", "piste": "27-09"}
    resume = {"impacts_piste_par_tireur": {
        "100": [{**abu, "n": 4, "t": 21.0}, {"aerodrome": "Beirut-Rafic Hariri", "piste": "34-16", "n": 1, "t": 10.0}],
        "110": [{**abu, "n": 1, "t": 5.0}],
        "120": [{"aerodrome": "Hatzor", "piste": "11-29", "n": 2, "t": 5.0}],
    }}
    # Regroupés : `n` additionnés, le plus petit `t` ; trié par `t`, puis `aerodrome`, puis `piste`.
    assert pistes.pistes_des_tireurs(resume, {"100", "110", "120"}) == [
        {**abu, "n": 5, "t": 5.0},
        {"aerodrome": "Hatzor", "piste": "11-29", "n": 2, "t": 5.0},
        {"aerodrome": "Beirut-Rafic Hariri", "piste": "34-16", "n": 1, "t": 10.0},
    ]
    assert pistes.pistes_des_tireurs(resume, {"100"}) == [
        {"aerodrome": "Beirut-Rafic Hariri", "piste": "34-16", "n": 1, "t": 10.0}, {**abu, "n": 4, "t": 21.0}]
    assert pistes.pistes_des_tireurs(resume, {"999"}) == [] and pistes.pistes_des_tireurs(resume, set()) == []
    # Sans résumé, ou sans la clé (un résumé d'avant le lot) : `[]`. Le résumé n'est pas modifié.
    assert pistes.pistes_des_tireurs(None, {"100"}) == [] and pistes.pistes_des_tireurs({}, {"100"}) == []
    assert pistes.pistes_des_tireurs({"impacts_par_tireur": {"100": 3}}, {"100"}) == []
    assert resume["impacts_piste_par_tireur"]["100"][0]["n"] == 4


def test_fichier_sans_piste(tmp_path) -> None:
    p = pistes.extraire(_ecrire(tmp_path, _texte()))
    chemin = tmp_path / "pistes.json.gz"
    pistes.ecrire(p, chemin)
    lu = pistes.lire_fichier(chemin)
    assert lu.impacts == p.impacts and pistes.FORMAT == 4      # lot « Le profil d'atterrissage »
    brut = json.loads(gzip.decompress(chemin.read_bytes()))
    assert brut["format"] == 4 and all("piste" in i and "coups" in i for i in brut["impacts"])
    # Un fichier du `+46` : sans `piste` (ni `coups`), des impacts sans `piste` -> relus avec `"piste": None`.
    for i in brut["impacts"]:
        del i["piste"]
    ancien = tmp_path / "ancien.json.gz"
    ancien.write_bytes(gzip.compress(json.dumps(brut).encode("utf-8")))
    vieux = pistes.lire_fichier(ancien)
    assert len(vieux.impacts) == len(p.impacts) and all(i["piste"] is None for i in vieux.impacts)
    assert pistes.resume(vieux, 1)["impacts_piste_par_tireur"] == {}
    # `fusionner` garde la clé telle quelle.
    f = pistes.fusionner([p])
    assert [i["piste"] for i in f.impacts] == [i["piste"] for i in p.impacts]


# =============================================================================
# 3. Les routes
# =============================================================================


def test_route_carte_piste(monkeypatch, tmp_path) -> None:
    from app.debrief import carte
    morceau = {"t": [1.0], "x": [1], "y": [2], "alt": [3]}
    objets = [{"id": "100", "categorie": "avion", "type": "Mi-24P", "coalition": "2", "morceaux": [morceau]}]
    impacts = [
        _impact(100.4, "5", "100", "mesure", (-444000.0, -853500.0), piste={"aerodrome": "Hamburg", "piste": "23-05"}),
        _impact(130.6, "7", "100", "mesure", (-443000.0, -852000.0)),
        _impact(140.0, "8", "100", "mesure", (-430000.0, -850000.0), [_coup("9", "balise", "RUNWAY_OMNI_WHITE", (-430030.0, -850000.0), 139.0, 30)],
                piste={"aerodrome": "Hamburg", "piste": "33-15"}),
    ]
    chemin = tmp_path / "pistes.json.gz"
    pistes.ecrire(pistes.Pistes(sources=["s"], objets=objets, impacts=impacts), chemin)
    monkeypatch.setattr(engine, "_chemin_pistes", lambda session_id: chemin)
    vols, evenements, cimetiere = _monde()
    session = _session()
    session.jeu = {"theatre": "GermanyCW"}
    session.pistes = {"impacts_par_tireur": {"100": 3}}
    db = _FauxDb(session, vols, evenements, cimetiere, [(7, "Wren-nom", "wren")])
    r = asyncio.run(api.get_session_carte(session_id=session.id, user={}, db=db))
    a, b, c = r["impacts"]
    assert "piste" in a and "coups" in a
    assert a["piste"] == {"aerodrome": "Hamburg", "piste": "23-05"} and b["piste"] is None
    assert (c["piste"], c["etat"]) == ({"aerodrome": "Hamburg", "piste": "33-15"}, "mesure")
    assert [(k["genre"], k["d"], k["detruit"]) for k in c["coups"]] == [("balise", 30, False)]
    # Le nombre de requêtes ne change pas : sans pistes, le même compte.
    sans = _session()
    sans.pistes = None
    db_sans = _FauxDb(sans, vols, evenements, cimetiere, [(7, "Wren-nom", "wren")])
    asyncio.run(api.get_session_carte(session_id=sans.id, user={}, db=db_sans))
    assert db_sans.requetes == db.requetes
    # La construction pure : un impact sans `piste` (appelant ancien) rend `None`.
    sans_cle = {k: v for k, v in impacts[0].items() if k != "piste"}
    assert carte.construire_impacts("germanycw", [sans_cle], {}, {})[0]["piste"] is None


def _lire_session(db, session_id, monkeypatch, significatifs) -> dict:
    """`GET /sessions/{id}` sur la fausse base (le patron de `test_rrlog_sources`), les vols significatifs donnés."""
    async def _sig(*args, **kwargs):
        return set(significatifs)

    async def _vide(*args, **kwargs):
        return set()

    async def _dict(*args, **kwargs):
        return {}

    async def _non(*args, **kwargs):
        return False

    with monkeypatch.context() as m:
        m.setattr(api, "_significant_object_ids", _sig)
        m.setattr(api, "_sessions_a_verifier", _vide)
        m.setattr(api, "_crest_refs_bulk", _dict)
        m.setattr(api, "_noms_membres_bulk", _dict)
        m.setattr(api, "can_edit_session", _non)
        return asyncio.run(api.get_session(session_id=session_id, user=ADMIN, db=db))


def _compte(db):
    """Compte chaque lecture (`get`, `execute`, `scalar`) de la fausse base."""
    db.requetes = 0
    for nom in ("get", "execute", "scalar"):
        original = getattr(db, nom)

        async def enveloppe(*a, _o=original, **k):
            db.requetes += 1
            return await _o(*a, **k)

        setattr(db, nom, enveloppe)
    return db


def _bombes(point: tuple[float, float], n: int, depart: int, tireur: str = AVION) -> list[list[str]]:
    """`n` bombes du tireur, chacune tombée au point donné : leur `O`, leur `P` (agl 2 m), leur `shot`, en lignes de la
    fixture (heures de vol de l'avion de la fixture : 1160 à 2005 s)."""
    x, y = point
    lignes = []
    for k in range(n):
        oid, t = str(depart + k), 1500.0 + 10 * (depart % 100) + 2 * k
        lignes += [
            ["O", f"{t:.3f}", oid, "", "arme", "Mk-82", "", "2", "2", "", "", "3", "", ""],
            ["P", f"{t:.3f}", oid, f"{x - 5}", f"{y}", "50", "90", "100", "40"],
            ["P", f"{t + 1:.3f}", oid, f"{x}", f"{y}", "3", "90", "100", "2"],
            ["E", f"{t - 1:.3f}", "1", "S_EVENT_SHOT", tireur, "", oid, "Mk-82"] + [""] * 12,
        ]
    return lignes


def test_routes_vol_et_seance(banc, admin, monkeypatch) -> None:
    # Trois bombes sur Abu al-Duhur 27-09 (la fixture est sur Syria), une hors de toute piste.
    lignes = _bombes(CENTRE, 3, 9001) + _bombes((9000.0, 9000.0), 1, 9101)
    db = _base_lot()
    recu = lire_rrlog(db, banc, _journal(*lignes))
    asyncio.run(engine.recompute_session(db, recu.session_id))
    session = next(s for s in db.lignes[DebriefSession] if s.id == recu.session_id)
    # La fixture a ses propres armes (leurs impacts sont hors piste) : seules les nôtres tombent dans une piste.
    assert session.pistes["impacts_par_tireur"][AVION] == 4
    assert list(session.pistes["impacts_piste_par_tireur"]) == [AVION]
    assert [(e["aerodrome"], e["piste"], e["n"]) for e in session.pistes["impacts_piste_par_tireur"][AVION]] == [("Abu al-Duhur", "27-09", 3)]
    assert session.pistes["impacts_piste_par_tireur"][AVION][0]["t"] == 1511.0
    # Aucune touche de piste par passe : la clé a disparu de `stats`.
    vols = _vols(db, recu.session_id)
    assert all("pistes_touchees" not in v.stats for v in vols.values())
    # `GET /sessions/{id}` : `pistes_impacts` à côté de `theatre`, pour les vols significatifs.
    s = _lire_session(db, recu.session_id, monkeypatch, {AVION})
    assert s["theatre"] == "syria"
    assert s["pistes_impacts"] == [{**PISTE_ABU, "n": 3, "t": 1511.0}]
    # `GET /sessions/{id}/flights/{fid}` : celles du vol ; `[]` pour un autre vol.
    async def _vide(*a, **k):
        return {}

    async def _non(*a, **k):
        return False

    async def _rien(*a, **k):
        return None

    monkeypatch.setattr(api, "_crest_ref", _rien)
    monkeypatch.setattr(api, "_noms_membres_bulk", _vide)
    monkeypatch.setattr(api, "can_edit_session", _non)
    f = asyncio.run(api.get_flight(session_id=recu.session_id, flight_id=vols[AVION].id, user=ADMIN, db=db))
    assert f["pistes_impacts"] == s["pistes_impacts"]
    autre = next(v for oid, v in vols.items() if oid != AVION)
    assert asyncio.run(api.get_flight(session_id=recu.session_id, flight_id=autre.id, user=ADMIN, db=db))["pistes_impacts"] == []
    # Le nombre de lectures de la base ne change pas : sans résumé de pistes, le même compte aux deux routes.
    base = _compte(db)

    def lectures() -> tuple[int, int]:
        base.requetes = 0
        asyncio.run(api.get_flight(session_id=recu.session_id, flight_id=vols[AVION].id, user=ADMIN, db=base))
        n_vol, base.requetes = base.requetes, 0
        _lire_session(base, recu.session_id, monkeypatch, {AVION})
        return n_vol, base.requetes
    avec_resume = session.pistes
    n1 = lectures()
    session.pistes = None
    n2 = lectures()
    session.pistes = avec_resume
    assert n1 == n2 and n1[0] > 0 and n1[1] > 0


def test_balise_sans_effet_sur_le_bilan(banc) -> None:
    """Un `hit` sur une balise de piste donne un impact, rien d'autre : ni évènement, ni cimetière, ni kill de plus."""
    sans = _bombes(CENTRE, 1, 9201)
    avec = sans + [
        ["O", "1500.000", "9300", "", "decor", "RUNWAY_OMNI_WHITE", "Balise 9300"] + [""] * 7,
        ["E", "1520.000", "2", "S_EVENT_HIT", AVION, "9300", "9201", "Mk-82", "", "", "", "",
         str(int(CENTRE[0])), str(int(CENTRE[1])), "5"] + [""] * 5,
    ]
    resultats = []
    for lignes in (sans, avec):
        db = _base()
        recu = lire_rrlog(db, banc, _journal(*lignes))
        asyncio.run(engine.recompute_session(db, recu.session_id))
        c = chiffres(db, recu.session_id)
        kills = {oid: v.stats["kills"] for oid, v in _vols(db, recu.session_id).items()}
        impacts = pistes.lire_fichier(banc / str(recu.session_id) / "pistes.json.gz").impacts
        resultats.append((c["evenements"], c["cimetiere"], kills, impacts))
    (ev0, cim0, k0, i0), (ev1, cim1, k1, i1) = resultats
    assert ev0 == ev1 and cim0 == cim1 and k0 == k1
    # La fixture a ses propres impacts : on ne regarde que celui de notre bombe (9201) ; les autres sont les mêmes des deux côtés.
    # L'impact est au même point des deux côtés ; seule la liste `coups` nomme la balise.
    assert [(i["etat"], i["piste"], i["coups"]) for i in i0 if i["arme_id"] == "9201"] == [("mesure", PISTE_ABU, [])]
    p1 = [i for i in i1 if i["arme_id"] == "9201"]
    assert [(i["etat"], i["piste"]) for i in p1] == [("mesure", PISTE_ABU)]
    assert [(k["genre"], k["type"], k["detruit"]) for k in p1[0]["coups"]] == [("balise", "RUNWAY_OMNI_WHITE", False)]
    assert [(i["x"], i["y"]) for i in i0 if i["arme_id"] == "9201"] == [(i["x"], i["y"]) for i in p1]
    assert [i for i in i0 if i["arme_id"] != "9201"] == [i for i in i1 if i["arme_id"] != "9201"]


def test_donnee_dans_l_empreinte() -> None:
    assert revision._DONNEES == ("object_db_v2_index.json", "pistes_dcs.json")
    assert "pistes.py" in revision._MODULES and "engine.py" in revision._MODULES
