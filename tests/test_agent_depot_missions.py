"""Lot « rr-v2.0.1+47 » -- déposer un `.miz` sur le serveur DCS, et en supprimer un : le droit
(`capabilities.peut_gerer_missions`), les ordres `mission-deposer` et `mission-supprimer`, le fichier que la Ready Room
garde jusqu'à ce que l'agent le prenne, et le `gestionnaire` de la liste des missions.

Hors ligne : la base est celle de `test_agent_missions` ; l'heure est celle de `agent_ordres._maintenant`, à la main. La
base réelle (migration, verrou) se joue au rapport.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import api
from app.models import RoleCapability, SquadronMembership
from test_agent_missions import banc  # noqa: F401 -- la fixture
from test_agent_ordres import ADMIN, CENTRE, _Resultat, donner_un_jeton, poser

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
