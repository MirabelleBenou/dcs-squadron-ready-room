"""Lot « La carte d'opérations reçoit ses données » (`rr-v1.2.0+6`), hors ligne -- ni base, ni réseau, ni navigateur :
six invariants déterministes sur des entrées synthétiques (les doubles de `test_debrief_carte.py`).

1. `test_positions_tirs_touches` -- `tireur_*` et `cible_*` des tirs et des touches ;
2. `test_lancers` -- la clé `lancers` (évènements `shot`) ;
3. `test_chutes_pose` -- `pose` des chutes : évènement, épave ou rien ;
4. `test_vols_session` -- tous les vols, leur ordre, leur camp, leurs heures, leurs escadrilles ;
5. `test_escadrilles` -- la liste des escadrilles des vols ; sans théâtre, les clés neuves sont vides ;
6. `test_route_carte_donnees` -- `GET /sessions/{id}/carte` : les clés neuves, un nombre fixe de requêtes."""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from app.debrief import api, carte
from test_debrief_carte import ENTETE, XY, _FauxDb, _e, _g, _monde, _session, _vol

THEATRE = "germanycw"
# Des positions DCS (x nord, y est) près de Francfort : l'initiateur, puis la cible.
P_INI = (-444000.0, -853500.0)
P_CIB = (-443000.0, -852000.0)


def _lieu(t=1.0):
    """Un décollage à Francfort : il donne son théâtre à la session."""
    return _e(t, "takeoff", "100", itype="Mi-24P", place="Frankfurt")


def _pos(e, ini=None, cib=None):
    """Pose les positions d'un évènement (les doubles de `_e` les ont à `None`)."""
    if ini is not None:
        e.initiator_x, e.initiator_y = ini
    if cib is not None:
        e.target_x, e.target_y = cib
    return e


def _arrondi(xy):
    lon, lat = carte.dcs_vers_lonlat(THEATRE, *xy)
    return round(lon, 6), round(lat, 6)


def _construire(vols, evenements, cimetiere=(), noms=None, escadrilles=None):
    return carte.construire_carte(ENTETE, vols, evenements, list(cimetiere), noms or {}, escadrilles=escadrilles)


def test_positions_tirs_touches() -> None:
    vols = [_vol(1, "100", nom="CHARLIE-33 | Wren", t=1.0)]
    kill = _e(100.4, "kill", "100", itype="Mi-24P", icoal="2", ttype="T-72B", tcoal="1", weapon="9M114")
    hit = _e(90.0, "hit", "100", itype="Mi-24P", ttype="T-72B", tcoal="1")
    sans_kill = _e(110.0, "kill", "100", itype="Mi-24P", icoal="2", ttype="T-72B", tcoal="1", weapon="9M114")
    sans_hit = _e(95.0, "hit", "100", itype="Mi-24P", ttype="T-72B", tcoal="1")
    r = _construire(vols, [_lieu(), _pos(kill, P_INI, P_CIB), _pos(hit, P_INI, P_CIB), sans_kill, sans_hit])

    lon_i, lat_i = _arrondi(P_INI)
    lon_c, lat_c = _arrondi(P_CIB)
    posees = {"tireur_lon": lon_i, "tireur_lat": lat_i, "cible_lon": lon_c, "cible_lat": lat_c}
    vides = dict.fromkeys(posees)
    avec, sans = r["tirs"]
    assert {k: avec[k] for k in posees} == posees
    assert {k: sans[k] for k in posees} == vides
    assert [h["t"] for h in r["touches"]] == [90, 95]   # triées par `t`
    touche_posee = next(h for h in r["touches"] if h["t"] == 90)
    touche_vide = next(h for h in r["touches"] if h["t"] == 95)
    assert {k: touche_posee[k] for k in posees} == posees
    assert {k: touche_vide[k] for k in posees} == vides
    # Une seule position (x sans y) : `null`, jamais une estimation.
    demi = _e(120.0, "kill", "100", itype="Mi-24P", icoal="2", ttype="T-72B", tcoal="1")
    demi.initiator_x = P_INI[0]
    assert _construire(vols, [_lieu(), demi])["tirs"][0]["tireur_lon"] is None

    # Les champs d'aujourd'hui : inchangés.
    anciens = {k: v for k, v in avec.items() if k not in posees}
    assert anciens == {"t": 100, "vol": "F1", "tireur_type": "Mi-24P", "tireur_cle": "Mi-24P", "tireur_camp": "blue",
                       "cible": "T-72B", "cible_camp": "red", "arme": "9M114"}
    assert {k: v for k, v in touche_posee.items() if k not in posees} == {
        "t": 90, "vol": "F1", "tireur_type": "Mi-24P", "tireur_cle": "Mi-24P", "cible": "T-72B", "cible_camp": "red"}


def test_lancers() -> None:
    vols = [_vol(1, "100", nom="CHARLIE-33 | Wren", t=1.0), _vol(2, "200", nom="Autre", t=2.0)]
    evenements = [
        _lieu(),
        _pos(_e(300.0, "shot", "200", itype="Mi-24P", icoal="2", weapon="S-8"), P_INI),
        _pos(_e(50.4, "shot", "100", itype="Mi-24P", icoal="2", weapon="9M114"), P_INI, P_CIB),
        _e(200.0, "shot", None, itype="2S6 Tunguska", icoal="red", weapon="9M311"),     # l'IA, sans position
        _e(60.0, "start shooting", "100"),                                              # une rafale : pas un lancer
        _e(61.0, "end shooting", "100"),
    ]
    r = _construire(vols, evenements)
    assert [x["t"] for x in r["lancers"]] == [50, 200, 300]
    avec, ia, autre = r["lancers"]
    lon, lat = _arrondi(P_INI)
    lon_c, lat_c = _arrondi(P_CIB)
    assert avec == {"t": 50, "vol": "F1", "tireur_type": "Mi-24P", "tireur_cle": "Mi-24P", "tireur_camp": "blue", "arme": "9M114",
                    "lon": lon, "lat": lat, "cible_lon": lon_c, "cible_lat": lat_c}
    assert ia == {"t": 200, "vol": None, "tireur_type": 'SAM SA-19 Tunguska "Grison" ',
                  "tireur_cle": "2S6 Tunguska", "tireur_camp": "red",
                  "arme": "9M311", "lon": None, "lat": None, "cible_lon": None, "cible_lat": None}
    assert (autre["vol"], autre["arme"], autre["lon"], autre["cible_lon"]) == ("F2", "S-8", lon, None)
    # Un lancer cite son vol : le vol 2 n'a que ce lancer, et il est dans `vols`.
    assert set(r["vols"]) == {"F1", "F2"}
    assert len(r["lancers"]) == 3


def test_chutes_pose() -> None:
    vols = [_vol(1, "100", nom="Wren", t=1.0)]
    cimetiere = [_g("F-4E-45MC", "2", XY["d"]), _g("Mi-24P", "2", XY["a"]), _g("Mi-24P", "2", XY["b"])]
    evenements = [
        _lieu(),
        # Avec position : l'évènement prime, même si une épave unique du type existe (le F-4E).
        _pos(_e(500.0, "eject", None, itype="F-4E-45MC", icoal="2"), P_INI),
        # Le siège suivant (4 s) : dédoublé comme avant, une seule chute.
        _e(504.0, "pilot dead", None, itype="F-4E-45MC", icoal="2"),
        # Sans position, épave unique du type : posée sur l'épave.
        _e(600.0, "eject", None, itype="F-4E-45MC", icoal="red"),
        # Sans rien : un groupe de deux épaves (homonymes), pas de position.
        _e(700.0, "eject", "100", itype="Mi-24P", icoal="2"),
    ]
    cimetiere.append(_g("F-4E-45MC", "red", XY["c"]))     # l'épave unique du F-4E rouge
    r = _construire(vols, evenements, cimetiere)
    assert [(c["t"], c["vol"], c["quoi"], c["camp"]) for c in r["chutes"]] == [
        (500, None, "ejection", "blue"), (600, None, "ejection", "red"), (700, "F1", "ejection", "blue"),
    ]
    evt, epave, rien = r["chutes"]
    lon, lat = _arrondi(P_INI)
    assert (evt["pose"], evt["lon"], evt["lat"]) == ("evenement", lon, lat)
    unique = next(e for e in r["epaves"] if e["type"] == "F-4E-45MC" and e["camp"] == "red")
    assert (epave["pose"], epave["lon"], epave["lat"]) == ("epave", unique["lon"], unique["lat"])
    assert (rien["pose"], rien["lon"], rien["lat"]) == (None, None, None)
    # L'épave unique du F-4E bleu existe : la chute à position n'en prend pas la place.
    bleu = next(e for e in r["epaves"] if e["type"] == "F-4E-45MC" and e["camp"] == "blue")
    assert (evt["lon"], evt["lat"]) != (bleu["lon"], bleu["lat"])


def test_vols_session() -> None:
    v1 = _vol(1, "100", nom="CHARLIE-33 | Wren", pid=7, t=30.0)
    v2 = _vol(2, "200", etat="anonyme", coalition="red", t=None)           # sans heure de début : en dernier
    v3 = _vol(3, "300", nom="Sans profil", t=10.0)
    v4 = _vol(4, "400", nom="Sans appartenance", pid=9, coalition="1", t=10.0)  # même t_start que F3 : par id
    v5 = _vol(5, "500", nom="Neutre", coalition=None, t=20.0)
    v1.t_end, v3.t_end = 3000.4, 99.6
    escadrilles = {
        7: [{"id": 5, "designation": "Escadrille B", "callsign": "Cobra"}, {"id": 2, "designation": "Escadrille A", "callsign": "Aigle"}],
        9: [],
    }
    # Un seul vol cité (le 1) : `vols` ne bouge pas, `vols_session` les porte tous.
    r = _construire([v5, v2, v4, v1, v3], [_lieu(), _e(100.0, "kill", "100", itype="Mi-24P", icoal="2", ttype="T-72B")],
                    noms={7: "Wren-nom"}, escadrilles=escadrilles)
    assert set(r["vols"]) == {"F1"}
    assert [v["id"] for v in r["vols_session"]] == ["F3", "F4", "F5", "F1", "F2"]
    f3, f4, f5, f1, f2 = r["vols_session"]
    assert f1 == {"id": "F1", "pilot_callsign": "CHARLIE-33 | Wren", "pilote_nom": "Wren-nom", "identity_state": "nomme",
                  "aircraft_type": "Mi-24P", "camp": "blue", "t_start": 30, "t_end": 3000, "escadrilles": [2, 5]}
    assert (f2["camp"], f2["t_start"], f2["t_end"], f2["identity_state"], f2["escadrilles"]) == ("red", None, None, "anonyme", [])
    assert (f3["t_start"], f3["t_end"], f3["escadrilles"], f3["pilote_nom"]) == (10, 100, [], None)   # sans profil
    assert (f4["camp"], f4["escadrilles"]) == ("red", [])                                           # profil sans appartenance
    assert f5["camp"] == "neutral"
    # Sans le paramètre : les escadrilles sont vides, le reste est identique.
    sans = _construire([v5, v2, v4, v1, v3], [_lieu()])
    assert [v["id"] for v in sans["vols_session"]] == ["F3", "F4", "F5", "F1", "F2"]
    assert all(v["escadrilles"] == [] for v in sans["vols_session"]) and sans["escadrilles"] == []


def test_escadrilles() -> None:
    v1 = _vol(1, "100", pid=7, t=1.0)
    v2 = _vol(2, "200", pid=8, t=2.0)
    v3 = _vol(3, "300", pid=9, t=3.0)
    q = {
        2: {"id": 2, "designation": "Escadrille A", "callsign": "Aigle"},
        5: {"id": 5, "designation": "Escadrille B", "callsign": "Cobra"},
        8: {"id": 8, "designation": "Absente", "callsign": "Loin"},
    }
    escadrilles = {7: [q[5], q[2]], 8: [q[2]], 9: [q[2], q[5]], 99: [q[8]]}     # le profil 99 n'a aucun vol
    r = _construire([v1, v2, v3], [_lieu()], escadrilles=escadrilles)
    assert r["escadrilles"] == [q[2], q[5]]                                      # triées par id, sans doublon, sans la 8
    assert all(set(e) == {"id", "designation", "callsign"} for e in r["escadrilles"])

    # Sans théâtre : les trois clés neuves sont présentes et vides.
    sans = _construire([v1, v2, v3], [_e(1.0, "takeoff", "100", place=None)], escadrilles=escadrilles)
    assert sans["theatre"] is None
    assert sans["lancers"] == [] and sans["vols_session"] == [] and sans["escadrilles"] == []


def test_route_carte_donnees() -> None:
    async def _non(db, user):
        return False
    api.can_edit_session, avant = _non, api.can_edit_session
    try:
        vols, evenements, cimetiere = _monde()
        evenements = evenements + [_pos(_e(50.0, "shot", "100", itype="Mi-24P", icoal="2", weapon="9M114"), P_INI)]
        appartenances = [(7, 3, "Escadrille B", "Cobra"), (7, 1, "Escadrille A", "Aigle")]
        session = _session()
        db = _FauxDb(session, vols, evenements, cimetiere, [(7, "Wren-nom", "wren")], appartenances)
        r = asyncio.run(api.get_session_carte(session_id=session.id, user={}, db=db))
        assert {"lancers", "vols_session", "escadrilles"} <= set(r)
        assert len(r["lancers"]) == 1 and r["lancers"][0]["vol"] == "F1"
        assert len(r["vols_session"]) == 5                                       # tous, cités ou non
        f1 = next(v for v in r["vols_session"] if v["id"] == "F1")
        assert f1["escadrilles"] == [1, 3]
        assert r["escadrilles"] == [
            {"id": 1, "designation": "Escadrille A", "callsign": "Aigle"},
            {"id": 3, "designation": "Escadrille B", "callsign": "Cobra"},
        ]

        # Un nombre fixe de requêtes : dix fois plus de vols, d'évènements et d'appartenances, le même compte.
        beaucoup = _FauxDb(session, vols * 10, evenements * 10, cimetiere * 10, [(7, "Wren-nom", "wren")],
                           appartenances * 10)
        asyncio.run(api.get_session_carte(session_id=session.id, user={}, db=beaucoup))
        assert beaucoup.requetes == db.requetes
    finally:
        api.can_edit_session = avant
