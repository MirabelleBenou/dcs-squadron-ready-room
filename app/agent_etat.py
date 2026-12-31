"""Lot « L'état du serveur DCS » (`rr-v2.0.1+1`) -- tout ce que l'état des instances du serveur DCS porte hors des routes :
la validation du corps que l'agent envoie (`POST /api/agent/etat`), son écriture (une ligne par jeton, jamais
d'historique), l'en-tête qui dit « rien n'a changé », les comptes, les durées et la vue que lisent le Centre
(`GET /api/command/agent`, clé `etat`) et Discord (`/rr-agent statut`).

Seules les clés du contrat se gardent (`cle`, `nom`, `etat`, `depuis`, `mission`, `joueurs`, et `cause`, lot « Le
diagnostic de l'agent », et `pilotable`, lot « Piloter les missions : le socle », et `agent_service`, `agent_pose`,
`agent_attend`, lot « La version de l'agent, instance par instance », et `pause_auto`, lot « La pause automatique ») : toute autre est ignorée, jamais rangée ni écrite dans un log. Le nombre de joueurs seul, jamais leurs noms. L'heure est celle de
`agent_ordres._maintenant`, que les routes passent.
"""
from __future__ import annotations

import re
import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy import delete, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_ordres import (
    REGLES_PAUSE, TYPE_PAUSE_AUTO, TYPES_LUS, _aware, _iso, faits_depuis,
)
from app.models import AgentEtat, AgentJeton

FORMAT = 1
INSTANCES_MAX = 32
CLE_MAX = 64
TEXTE_MAX = 100             # `nom` et `mission`, tronqués au-delà
VERSION_MAX = 32
JOUEURS_MAX = 9999
INJOIGNABLE_APRES = timedelta(minutes=10)
# Lot « La pause automatique » : un en-tête « rien n'a changé » venu ce temps après le résultat d'un ordre l'emporte sur lui.
RELEVE_APRES = timedelta(seconds=30)
ECART_DEPUIS = timedelta(seconds=2)      # deux dates de début de mission à moins de 2 s sont la même

ETATS = ("en-cours", "en-pause", "mission-arretee", "dcs-arrete", "inconnu")
_AVEC_MISSION = ("en-cours", "en-pause")        # hors de ces deux états, `mission` et `joueurs` sont nuls
# Lot « Le diagnostic de l'agent » : pourquoi l'état d'une instance est `inconnu`.
CAUSES = ("attend-mission", "erreur-hook", "fige", "dossier", "illisible", "sans-fichier")
# Lot « La version de l'agent, instance par instance » : les trois clés de plus d'une instance, dès la 1.11.0 de l'agent.
_CLES_AGENT = ("agent_service", "agent_pose", "agent_attend")
_ATTENTES = ("mission", "demarrage", "echec")
_FORME_VERSION_AGENT = re.compile(r"[0-9]{1,4}\.[0-9]{1,4}\.[0-9]{1,4}")

_FORME_ETAT_ID = re.compile(r"[A-Za-z0-9-]{1,64}")


class CorpsRefuse(ValueError):
    """Le corps que l'agent envoie ne suit pas le contrat : `422`, le message en `detail`."""


# --- La validation --------------------------------------------------------------------------------------------------------


def _heure(valeur) -> datetime:
    """Une date ISO 8601 avec fuseau, rendue en UTC ; `CorpsRefuse` sinon."""
    if not isinstance(valeur, str):
        raise CorpsRefuse("Date illisible.")
    try:
        heure = datetime.fromisoformat(valeur)
        en_utc = heure.astimezone(timezone.utc) if heure.utcoffset() is not None else None
    except (ValueError, OverflowError) as exc:
        raise CorpsRefuse("Date illisible.") from exc
    if en_utc is None:
        raise CorpsRefuse("Date sans fuseau.")
    return en_utc


def _texte(valeur) -> str | None:
    """`nom` ou `mission` : nettoyé, tronqué à `TEXTE_MAX` (jamais refusé pour sa longueur), nul s'il est vide."""
    from app.agent import _nettoye      # local : `app.agent` importe ce module

    if valeur is None:
        return None
    if not isinstance(valeur, str):
        raise CorpsRefuse("Nom ou mission illisible.")
    propre = _nettoye(valeur)[:TEXTE_MAX]
    return propre if propre.strip() else None


def cle_valide(cle) -> bool:
    """La règle de la clé d'une instance (`cle`) : un texte de 1 à `CLE_MAX` caractères, sans barre ni contre-barre, que la
    base range tel quel. Lot « Piloter les missions : le socle » : la liste des missions la partage avec l'état."""
    from app.agent import _nettoye      # local : `app.agent` importe ce module

    # `_nettoye(cle) != cle` : un `NUL` ou un demi-substitut, que la base ne range pas.
    return (
        isinstance(cle, str) and 1 <= len(cle) <= CLE_MAX and "/" not in cle and "\\" not in cle
        and _nettoye(cle) == cle
    )


def _instance(brute, vues: set) -> dict:
    if not isinstance(brute, dict):
        raise CorpsRefuse("Instance illisible.")
    cle = brute.get("cle")
    if not cle_valide(cle) or cle in vues:
        raise CorpsRefuse("Clé d'instance refusée.")
    vues.add(cle)
    etat = brute.get("etat")
    if not isinstance(etat, str) or etat not in ETATS:
        raise CorpsRefuse("État inconnu.")
    nom, mission = _texte(brute.get("nom")), _texte(brute.get("mission"))
    depuis = brute.get("depuis")
    if depuis is not None:
        depuis = _iso(_heure(depuis))
    joueurs = brute.get("joueurs")
    if joueurs is not None and (type(joueurs) is not int or not 0 <= joueurs <= JOUEURS_MAX):
        raise CorpsRefuse("Nombre de joueurs refusé.")
    if etat not in _AVEC_MISSION:
        mission, joueurs = None, None
    # La cause ne se garde que pour `inconnu` et parmi `CAUSES` ; sinon nulle, jamais un refus, quel que soit son type.
    cause = brute.get("cause")
    if etat != "inconnu" or not isinstance(cause, str) or cause not in CAUSES:
        cause = None
    # Lot « Piloter les missions : le socle » : `pilotable` n'est vrai que s'il vaut exactement `true` ; jamais un refus.
    gardee = {
        "cle": cle, "nom": nom, "etat": etat, "depuis": depuis, "mission": mission, "joueurs": joueurs, "cause": cause,
        "pilotable": brute.get("pilotable") is True,
    }
    # Lot « La pause automatique » : la clé ne se garde que si l'agent la dit ; hors des règles, nulle, jamais un refus.
    if "pause_auto" in brute:
        regle = brute["pause_auto"]
        gardee["pause_auto"] = regle if isinstance(regle, str) and regle in REGLES_PAUSE else None
    return gardee | _versions_de_l_agent(brute)


def _versions_de_l_agent(brute: dict) -> dict:
    """Lot « La version de l'agent, instance par instance » : les trois clés, gardées si une au moins est présente, rien
    sinon. Une valeur hors forme vaut nul, jamais un refus."""
    if not any(cle in brute for cle in _CLES_AGENT):
        return {}

    def version(cle: str) -> str | None:
        valeur = brute.get(cle)
        return valeur if isinstance(valeur, str) and _FORME_VERSION_AGENT.fullmatch(valeur) else None

    attend = brute.get("agent_attend")
    return {
        "agent_service": version("agent_service"),
        "agent_pose": version("agent_pose"),
        "agent_attend": attend if isinstance(attend, str) and attend in _ATTENTES else None,
    }


def valider(corps) -> dict:
    """Le corps du contrat, normalisé : `{"releve_le", "version", "instances"}` ; `CorpsRefuse` sinon."""
    from app.agent import _nettoye      # local : `app.agent` importe ce module

    if not isinstance(corps, dict):
        raise CorpsRefuse("Corps illisible.")
    if type(corps.get("format")) is not int or corps["format"] != FORMAT:
        raise CorpsRefuse("Format inconnu.")
    releve_le = _heure(corps.get("releve_le"))
    instances = corps.get("instances")
    if not isinstance(instances, list) or len(instances) > INSTANCES_MAX:
        raise CorpsRefuse("Liste des instances refusée.")
    vues: set = set()
    version = corps.get("version")
    return {
        "releve_le": releve_le,
        "version": (_nettoye(version)[:VERSION_MAX] or None) if isinstance(version, str) else None,
        "instances": [_instance(i, vues) for i in instances],
    }


# --- L'écriture -------------------------------------------------------------------------------------------------------------


async def ecrire(db: AsyncSession, jeton_id: int, donnees: dict, maintenant: datetime) -> str | None:
    """Remplace la ligne d'état du jeton et rend son identifiant neuf ; `None`, rien d'écrit, si le jeton n'est plus actif.
    Le jeton se relit verrouillé (`FOR SHARE`) jusqu'à la fin de la transaction : une révocation concurrente attend, puis
    efface la ligne ; aucun état ne reste pour un jeton révoqué. Sans commit : l'appelant le fait."""
    actif = (
        await db.execute(
            select(AgentJeton.id)
            .where(AgentJeton.id == jeton_id, AgentJeton.revoque_le.is_(None))
            .with_for_update(read=True)
        )
    ).scalars().first()
    if actif is None:
        return None
    etat_id = str(uuid.uuid4())
    valeurs = {
        "etat_id": etat_id,
        "recu_le": maintenant,
        "vu_le": maintenant,
        "releve_le": donnees["releve_le"],
        "version": donnees["version"],
        "instances": donnees["instances"],
    }
    await db.execute(
        pg_insert(AgentEtat)
        .values(jeton_id=jeton_id, **valeurs)
        .on_conflict_do_update(index_elements=[AgentEtat.jeton_id], set_=valeurs)
    )
    return etat_id


async def noter_l_en_tete(db: AsyncSession, jeton_id: int, en_tete: str | None, maintenant: datetime) -> None:
    """L'en-tête `X-RR-Agent-Etat` du canal des ordres : l'état relu est le même. Il rafraîchit `vu_le`, et lui seul, quand
    l'identifiant est celui de la ligne de CE jeton ; absent, mal formé ou inconnu, rien. Sans commit."""
    if not en_tete or not _FORME_ETAT_ID.fullmatch(en_tete):
        return
    await db.execute(
        update(AgentEtat)
        .where(AgentEtat.jeton_id == jeton_id, AgentEtat.etat_id == en_tete)
        .values(vu_le=maintenant)
        .execution_options(synchronize_session=False)
    )


async def effacer(db: AsyncSession) -> None:
    """Un jeton remplacé ou révoqué : la ligne d'état des jetons révoqués s'efface, dans la transaction de l'appelant, après
    la révocation."""
    revoques = select(AgentJeton.id).where(AgentJeton.revoque_le.is_not(None))
    await db.execute(
        delete(AgentEtat).where(AgentEtat.jeton_id.in_(revoques)).execution_options(synchronize_session=False)
    )


# --- Après « Fait » ---------------------------------------------------------------------------------------------------------
# Lot « La pause automatique » : une règle de lecture, rien ne s'écrit en base.


def _effet(instance: dict, ordre, sans_joueur: bool) -> dict:
    """Ce que change à l'instance lue un des cinq ordres qui agissent, rendu `fait`. `sans_joueur` : le dernier état n'avait
    aucun joueur."""
    etat = instance["etat"]
    if ordre.type == "mission-pause":
        return {"etat": "en-pause"} if etat == "en-cours" else {}
    if ordre.type == "mission-reprendre":
        return {"etat": "en-cours"} if etat == "en-pause" else {}
    vide = {"joueurs": None, "depuis": None, "cause": None}
    if ordre.type == "mission-arreter":
        return {"etat": "mission-arretee", "mission": None, **vide}
    regle = instance.get("pause_auto")
    pause = regle == "chargement" or (regle == "sans-joueur" and sans_joueur)
    change = {"etat": "en-pause" if pause else "en-cours", **vide}
    if ordre.type == "mission-charger":
        change["mission"] = ordre.mission_nom
    return change


def _deja_dit(instance: dict, ordre) -> bool:
    """L'état lu montre déjà ce que l'ordre a fait (reçu juste avant son résultat) : il n'y a rien à en déduire. Pour un
    chargement ou une relance : la mission visée y tourne, depuis une autre date que celle que la pose avait vue."""
    etat = instance["etat"]
    if ordre.type == "mission-arreter":
        return etat in ("mission-arretee", "dcs-arrete")
    if ordre.type not in ("mission-charger", "mission-relancer") or etat not in _AVEC_MISSION:
        return False
    visee = ordre.mission_nom if ordre.type == "mission-charger" else ordre.attendue
    depuis = instance.get("depuis")
    if visee is None or instance.get("mission") != visee or depuis is None:
        return False
    return ordre.attendue_depuis is None or abs(datetime.fromisoformat(depuis) - _aware(ordre.attendue_depuis)) > ECART_DEPUIS


def apres_les_ordres(instance: dict, ordres: list, recu_le: datetime, vu_le: datetime) -> tuple[dict, bool]:
    """L'instance gardée, relue avec les ordres de son serveur que le dernier état (`recu_le`, `vu_le`) ne peut pas encore
    dire : rendus `fait` depuis sa réception, sans en-tête « rien n'a changé » venu `RELEVE_APRES` après eux. Rend une copie
    et `deduit` : un des ordres qui agissent y a changé quelque chose. La copie porte `mission_chargee`, la mission du
    dernier « Charger » retenu, sinon nulle. Pure : ni base, ni heure."""
    suite = sorted(
        (
            o for o in ordres
            if o.instance == instance["cle"] and o.etat == "fait" and o.type in TYPES_LUS
            and _aware(o.rendu_le) >= recu_le and vu_le < _aware(o.rendu_le) + RELEVE_APRES
        ),
        key=lambda o: (_aware(o.rendu_le), _aware(o.emis_le), o.id),
    )
    lue, deduit, sans_joueur = dict(instance, mission_chargee=None), False, not instance.get("joueurs")
    for o in suite:
        if o.type == TYPE_PAUSE_AUTO:
            lue["pause_auto"] = o.regle
            continue
        if o.type == "mission-charger":
            lue["mission_chargee"] = o.mission
        if _deja_dit(lue, o):
            continue
        change = _effet(lue, o, sans_joueur)
        deduit = deduit or any(lue.get(cle) != valeur for cle, valeur in change.items())
        lue |= change
    return lue, deduit


# --- La vue ----------------------------------------------------------------------------------------------------------------


def comptes(instances: list[dict]) -> dict:
    """Les comptes qui s'enchaînent : les instances ; les démarrées (toutes sauf « DCS arrêté » : « inconnu » compte, DCS
    tourne) ; les missions (en cours ou en pause) ; les pauses ; les joueurs."""
    return {
        "instances": len(instances),
        "demarrees": sum(1 for i in instances if i["etat"] != "dcs-arrete"),
        "missions": sum(1 for i in instances if i["etat"] in _AVEC_MISSION),
        "pauses": sum(1 for i in instances if i["etat"] == "en-pause"),
        "joueurs": sum(i.get("joueurs") or 0 for i in instances),
    }


def _duree(depuis: str | None, releve_le: datetime, recu_le: datetime, fin: datetime) -> int | None:
    """La durée, en secondes, sans jamais mêler les deux horloges : ce que l'agent avait compté à son relevé
    (`releve_le - depuis`), plus le temps écoulé à l'heure de la Ready Room depuis la réception (`fin - recu_le`)."""
    if depuis is None:
        return None
    ecoule = (releve_le - datetime.fromisoformat(depuis)) + (fin - recu_le)
    return max(0, int(ecoule.total_seconds()))


def injoignable(ligne: AgentEtat, maintenant: datetime) -> bool:
    """Aucun signe de l'agent (envoi ou en-tête) depuis `INJOIGNABLE_APRES` ou plus."""
    return maintenant - _aware(ligne.vu_le) >= INJOIGNABLE_APRES


def ordonner(instances: list[dict]) -> list[dict]:
    """L'ordre des instances : celui des `cle`, casse ignorée ; il ne dépend jamais de l'état."""
    return sorted(instances, key=lambda i: (i["cle"].casefold(), i["cle"]))


def _serveur(ligne: AgentEtat | None, maintenant: datetime, ident: int, nom: str | None, faits: list) -> dict:
    if ligne is None:
        return {
            "id": ident, "nom": nom, "etat": "non-transmis", "age_s": None, "vu_le": None, "comptes": None, "instances": [],
        }
    vu_le, recu_le, releve_le = _aware(ligne.vu_le), _aware(ligne.recu_le), _aware(ligne.releve_le)
    muet = injoignable(ligne, maintenant)
    fin = vu_le if muet else maintenant
    lues = [apres_les_ordres(i, faits, recu_le, vu_le) for i in ordonner(ligne.instances)]
    instances = [lue for lue, _ in lues]
    return {
        "id": ident,
        "nom": nom,
        "etat": "injoignable" if muet else "ok",
        "age_s": max(0, int((maintenant - vu_le).total_seconds())),
        "vu_le": _iso(vu_le),
        "comptes": comptes(instances),
        "instances": [
            {
                "nom": i.get("nom") or i["cle"],
                "etat": i["etat"],
                "mission": i.get("mission"),
                "joueurs": i.get("joueurs"),
                "duree_s": _duree(i.get("depuis"), releve_le, recu_le, fin),
                "cause": i.get("cause"),     # nulle aussi pour une ligne d'avant
                # Lot « Piloter les missions : le socle » : ce que le Centre désigne en posant un ordre.
                "cle": i["cle"],
                "depuis": i.get("depuis"),
                "pilotable": i.get("pilotable") is True,     # faux aussi pour une ligne d'avant
                "pause_auto": i.get("pause_auto"),
                "deduit": deduit,
                "mission_chargee": i["mission_chargee"],
            }
            for i, deduit in lues
        ],
    }


async def vue(db: AsyncSession, maintenant: datetime) -> dict:
    """`{"serveurs": [...]}` : un serveur par jeton actif, dans l'ordre des serveurs, avec son `id` et son `nom` ; sans jeton
    actif, la liste est vide."""
    from app.agent import serveurs      # local : `app.agent` importe ce module

    jetons = (
        await db.execute(select(AgentJeton).where(AgentJeton.revoque_le.is_(None)).order_by(AgentJeton.serveur_id))
    ).scalars().all()
    if not jetons:
        return {"serveurs": []}
    lignes = (
        await db.execute(select(AgentEtat).where(AgentEtat.jeton_id.in_([j.id for j in jetons])))
    ).scalars().all()
    par_jeton = {ligne.jeton_id: ligne for ligne in lignes}
    noms = {s.id: s.nom for s in await serveurs(db)}
    # Lot « La pause automatique » : les ordres faits depuis le plus ancien des derniers états, en une requête.
    faits = [] if not lignes else await faits_depuis(
        db, [j.serveur_id for j in jetons], min(_aware(ligne.recu_le) for ligne in lignes)
    )
    return {
        "serveurs": [
            _serveur(
                par_jeton.get(j.id), maintenant, j.serveur_id, noms.get(j.serveur_id),
                [o for o in faits if o.serveur_id == j.serveur_id],
            )
            for j in jetons
        ]
    }
