"""Lot « Les ordres à l'agent » (`rr-v1.3.0+60`, `rr-ordres-agent`) -- tout ce que le canal d'ordres de l'agent du serveur
DCS porte hors des routes : les délais, l'état affiché d'un ordre, le réveil en mémoire des attentes, les requêtes de la file
et la vue que lit le Centre.

Lot « Plusieurs serveurs DCS » : un ordre est destiné à un serveur (`serveur_id`) ; seul le jeton de ce serveur le reçoit et
le rend. Le réveil reste commun : une attente réveillée pour rien reprend la sienne.

Un ordre se pose au Centre (`POST /api/command/agent/ordres`), l'agent le récupère (`GET /api/agent/ordres`, qui attend
quelques secondes un ordre à venir) puis en rend le résultat (`POST /api/agent/ordres/{id}`). `etat` s'écrit `pose`, `remis`,
puis `fait`, `refuse` ou `echec` ; « expiré » et « sans réponse » ne s'écrivent jamais : `etat_affiche` les calcule à la
lecture.

Lot « Piloter les missions : le socle » : six ordres de mission (`TYPES_MISSION`). Ils expirent au bout de 2 min et non
de 15, leur « sans réponse » s'allonge du préavis, et l'agent peut dire `en-cours` (une étape, pas un état) avant le résultat.

Le réveil vit en mémoire : un seul processus uvicorn sert la production (`entrypoint.sh`). Une attente ne tient jamais de
connexion à la base : la route libère la sienne (`rollback`) avant d'appeler `attendre`.
"""
from __future__ import annotations

import asyncio
import unicodedata
import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy import and_, case, delete, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import AgentJeton, AgentOrdre

# Les délais. Un ordre posé et jamais récupéré expire après `EXPIRE_APRES` ; un ordre récupéré dont l'agent ne rend rien
# passe à « sans réponse » après `SANS_REPONSE_APRES` ; l'agent est « à l'écoute » quand il a appelé le canal dans les
# `ECOUTE` dernières secondes.
EXPIRE_APRES = timedelta(minutes=15)
EXPIRE_MISSION_APRES = timedelta(minutes=2)      # un ordre de mission, annulation comprise
SANS_REPONSE_APRES = timedelta(minutes=10)
# Lot « rr-v2.0.1+47 » : un dépôt coupé reprend de zéro au passage suivant de l'agent : il a plus de temps.
SANS_REPONSE_DEPOT = timedelta(minutes=20)
ECOUTE = timedelta(seconds=60)
# L'attente du canal, en secondes : celle que l'agent obtient sans la demander, la plus longue qu'il puisse demander, et le
# plafond tenu pour de bon -- sous la coupure d'une requête muette par le Tailscale Funnel (~20 s) : l'agent rappelle (`204`).
ATTENTE_DEFAUT = 25
ATTENTE_MAX = 30
ATTENTE_PLAFOND = 18
PAR_APPEL = 10      # les ordres qu'un appel du canal remet au plus
LISTE = 20          # les ordres que le Centre lit
GARDER = 200        # les ordres que la file garde : les plus récents
DETAIL_MAX = 200    # le détail d'un résultat, tronqué au-delà
VERSION_MAX = 32    # la version rendue, tronquée au-delà

# Lot « Piloter les missions : le socle » : les cinq ordres qui agissent sur une instance, et celui qui en annule un.
TYPES_AGIR = ("mission-charger", "mission-relancer", "mission-pause", "mission-reprendre", "mission-arreter")
TYPE_ANNULER = "mission-annuler"
# Lot « La pause automatique » : le réglage qu'un ordre donne à une instance. Il n'agit pas sur la mission : il n'occupe pas
# l'instance, n'a pas d'étape et ne s'annule pas.
TYPE_PAUSE_AUTO = "pause-auto"
# Lot « rr-v2.0.1+47 » : les deux ordres qui changent les missions du serveur. Leur droit n'est pas « Piloter l'agent »
# (`capabilities.peut_gerer_missions`).
TYPE_DEPOSER = "mission-deposer"
TYPE_SUPPRIMER = "mission-supprimer"
TYPES_CHANGER = (TYPE_DEPOSER, TYPE_SUPPRIMER)
# Lot « rr-v2.0.1+47 » : la suppression occupe l'instance comme les cinq qui agissent ; elle n'a ni préavis ni annulation et
# ne change pas la mission jouée, elle n'est donc pas de `TYPES_AGIR`. Le dépôt n'occupe pas l'instance.
TYPES_OCCUPANTS = (*TYPES_AGIR, TYPE_SUPPRIMER)
TYPES_MISSION = (*TYPES_OCCUPANTS, TYPE_ANNULER)
# Lot « rr-v2.0.1+48 » : arrêter la machine du serveur DCS, et annuler cet arrêt. Ils visent le serveur entier, sans
# instance ; les règles sont dans `app.agent_machine`, leur droit est `capabilities.peut_gerer_missions`.
TYPE_ARRETER_MACHINE = "machine-arreter"
TYPE_ANNULER_MACHINE = "machine-annuler"
TYPES_MACHINE = (TYPE_ARRETER_MACHINE, TYPE_ANNULER_MACHINE)
# Ce que lit de la liste des ordres qui change les missions ou arrête la machine sans piloter l'agent.
TYPES_GERER = (*TYPES_CHANGER, *TYPES_MACHINE)
REGLES_PAUSE = ("dcs", "jamais", "sans-joueur", "chargement")
TYPES_BREFS = (*TYPES_MISSION, TYPE_PAUSE_AUTO, TYPE_DEPOSER, *TYPES_MACHINE)     # 2 min, remise sous le verrou, refusés quand le jeton part
TYPES_LUS = (*TYPES_AGIR, TYPE_PAUSE_AUTO)          # rendus `fait`, ils se lisent avant le relevé suivant
TYPES = (
    "rrlog", "agent-maj", "agent-version", "diagnostic", *TYPES_MISSION, TYPE_PAUSE_AUTO, TYPE_DEPOSER, *TYPES_MACHINE,
)
STATUTS_RENDUS = ("fait", "refuse", "echec")
STATUT_EN_COURS = "en-cours"      # pour un ordre de mission : DCS l'a pris, le résultat suivra
ETAPE_TELECHARGEMENT = "telechargement"      # lot « rr-v2.0.1+47 » : d'un dépôt seul
ETAPES = ("preavis", "chargement", ETAPE_TELECHARGEMENT, "fermeture", "envoi")
# Ce que dit l'agent (sans accents, casse ignorée) -> l'étape gardée.
_ETAPES_DITES = {
    "preavis": "preavis", "chargement": "chargement", "telechargement": ETAPE_TELECHARGEMENT,
    "fermeture de dcs": "fermeture", "envoi des .rrlog": "envoi",      # lot « rr-v2.0.1+48 » : de `machine-arreter`
}


def _maintenant() -> datetime:
    """Le seul point d'heure du module (et des routes d'ordres) : les tests le remplacent."""
    return datetime.now(timezone.utc)


def _aware(dt: datetime) -> datetime:
    """Une heure lue sans fuseau se lit en UTC."""
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


def _iso(dt: datetime | None) -> str | None:
    """L'heure en ISO UTC (la forme de `_iso_utc` du Centre), ou `None`."""
    return dt.astimezone(timezone.utc).isoformat() if dt is not None else None


def expire_apres(type: str) -> timedelta:
    """Le délai au-delà duquel un ordre de ce type, jamais récupéré, expire."""
    return EXPIRE_MISSION_APRES if type in TYPES_BREFS else EXPIRE_APRES


def etat_affiche(ordre, maintenant: datetime) -> str:
    """L'état qu'on montre : `pose` depuis 15 min ou plus (2 min pour un ordre de mission) devient `expire` ; `remis`, sans
    résultat, depuis 10 min ou plus (plus le préavis de l'ordre ; 20 min pour un dépôt) devient `sans_reponse` ; tout autre
    état est celui de la ligne. Pure : rien ne s'écrit en base."""
    if ordre.etat == "pose" and maintenant - _aware(ordre.emis_le) >= expire_apres(ordre.type):
        return "expire"
    if (
        ordre.etat == "remis"
        and ordre.rendu_le is None
        and ordre.remis_le is not None
        and maintenant - _aware(ordre.remis_le) >= (
            SANS_REPONSE_DEPOT if ordre.type == TYPE_DEPOSER else SANS_REPONSE_APRES
        ) + timedelta(seconds=ordre.preavis_s or 0)
    ):
        return "sans_reponse"
    return ordre.etat


# --- Le réveil en mémoire -------------------------------------------------------------------------------------------------
# Un ordre posé réveille toutes les attentes en cours. `_generation` compte les signaux : une route la lit AVANT de
# chercher les ordres puis la passe à `attendre`, qui rend aussitôt si un signal est arrivé entre-temps (aucun signal perdu
# entre la lecture de la base et le début de l'attente). Une attente est un futur de la boucle qui l'attend : le réveil
# passe par `call_soon_threadsafe`, de sorte qu'il vaut d'où qu'il parte.

_generation = 0
_attentes: set[asyncio.Future] = set()


def generation() -> int:
    """Le nombre de signaux donnés jusqu'ici."""
    return _generation


def _reveiller(futur: asyncio.Future) -> None:
    if not futur.done():
        futur.set_result(True)


def signaler() -> None:
    """Réveille toutes les attentes en cours (un ordre vient d'être posé)."""
    global _generation
    _generation += 1
    for futur in list(_attentes):
        try:
            futur.get_loop().call_soon_threadsafe(_reveiller, futur)
        except RuntimeError:     # la boucle de cette attente est fermée : rien à réveiller
            _attentes.discard(futur)


async def attendre(secondes: float, depuis: int | None = None) -> bool:
    """Rend dès un signal (vrai), ou à la fin du délai (faux). `depuis` : la valeur de `generation()` lue avant de chercher
    les ordres ; un signal arrivé depuis rend aussitôt."""
    if depuis is not None and depuis != _generation:
        return True
    if secondes <= 0:
        return False
    futur = asyncio.get_running_loop().create_future()
    _attentes.add(futur)
    try:
        await asyncio.wait_for(futur, secondes)
        return True
    except asyncio.TimeoutError:
        return False
    finally:
        _attentes.discard(futur)


# Lot « /dcs et « Piloter l'agent » » (`rr-v1.3.0+61`) : un second réveil, distinct du premier -- un résultat vient d'être rendu
# (`POST /api/agent/ordres/{id}`, après son commit). Le suivi d'un ordre posé depuis Discord l'attend, au lieu de relire la
# base à intervalle serré. Même patron que `signaler`/`attendre`, ses propres compteurs et ses propres attentes.

_generation_rendu = 0
_attentes_rendu: set[asyncio.Future] = set()


def generation_rendu() -> int:
    """Le nombre de résultats signalés jusqu'ici."""
    return _generation_rendu


def signaler_rendu() -> None:
    """Réveille toutes les attentes de résultat (un résultat vient d'être écrit et validé)."""
    global _generation_rendu
    _generation_rendu += 1
    for futur in list(_attentes_rendu):
        try:
            futur.get_loop().call_soon_threadsafe(_reveiller, futur)
        except RuntimeError:     # la boucle de cette attente est fermée : rien à réveiller
            _attentes_rendu.discard(futur)


async def attendre_rendu(secondes: float, depuis: int | None = None) -> bool:
    """Rend dès un résultat signalé (vrai), ou à la fin du délai (faux). `depuis` : la valeur de `generation_rendu()` lue
    avant de relire l'ordre ; un signal arrivé depuis rend aussitôt."""
    if depuis is not None and depuis != _generation_rendu:
        return True
    if secondes <= 0:
        return False
    futur = asyncio.get_running_loop().create_future()
    _attentes_rendu.add(futur)
    try:
        await asyncio.wait_for(futur, secondes)
        return True
    except asyncio.TimeoutError:
        return False
    finally:
        _attentes_rendu.discard(futur)


# --- La file ------------------------------------------------------------------------------------------------------------


async def poser(
    db: AsyncSession, type: str, *, serveur_id: int, par_id: str, par_nom: str, source: str, **mission
) -> AgentOrdre:
    """Lot « /dcs et « Piloter l'agent » » : pose pour ce serveur un ordre `pose` (id `uuid4`, heure de `_maintenant`, `par_nom` tronqué à 100
    caractères) puis purge la file au-delà de ses `GARDER` plus récents. Ni commit, ni journal, ni signal : l'appelant
    les fait (Centre : `post_agent_ordre` ; Discord : `agent_discord.traiter`). `mission` : les colonnes d'un ordre de
    mission (`app.agent_missions`)."""
    ordre = AgentOrdre(
        id=str(uuid.uuid4()), serveur_id=serveur_id, type=type, etat="pose", emis_le=_maintenant(),
        par_id=par_id, par_nom=par_nom[:100], source=source, **mission,
    )
    db.add(ordre)
    await purger(db)
    return ordre


async def ordres_poses(db: AsyncSession, maintenant: datetime, serveur_id: int) -> list[AgentOrdre]:
    """Les ordres `pose` non expirés de ce serveur, dans l'ordre d'émission, `PAR_APPEL` au plus. Le délai dépend du type
    (`expire_apres`) : un ordre de mission expiré n'occupe pas une place."""
    return list(
        (
            await db.execute(
                select(AgentOrdre)
                .where(
                    AgentOrdre.serveur_id == serveur_id, AgentOrdre.etat == "pose",
                    or_(
                        and_(AgentOrdre.type.in_(TYPES_BREFS), AgentOrdre.emis_le > maintenant - EXPIRE_MISSION_APRES),
                        and_(AgentOrdre.type.not_in(TYPES_BREFS), AgentOrdre.emis_le > maintenant - EXPIRE_APRES),
                    ),
                )
                .order_by(AgentOrdre.emis_le, AgentOrdre.id)
                .limit(PAR_APPEL)
            )
        ).scalars().all()
    )


async def remettre(db: AsyncSession, ids: list[str], maintenant: datetime, *, serveur_id: int) -> set[str]:
    """Passe à `remis` ceux des ordres `ids` de ce serveur encore `pose` ; rend les identifiants effectivement passés."""
    return set(
        (
            await db.execute(
                update(AgentOrdre)
                .where(AgentOrdre.id.in_(ids), AgentOrdre.serveur_id == serveur_id, AgentOrdre.etat == "pose")
                .values(etat="remis", remis_le=maintenant)
                .returning(AgentOrdre.id)
                .execution_options(synchronize_session=False)
            )
        ).scalars().all()
    )


async def rendre(
    db: AsyncSession, ordre_id: str, statut: str, detail: str | None, version: str | None, maintenant: datetime, *,
    serveur_id: int,
) -> bool:
    """Écrit le résultat de l'agent sur un ordre `remis` (un résultat tardif, après « sans réponse », s'accepte) ; faux
    quand l'ordre n'existe pas, est d'un autre serveur ou n'est pas `remis` (jamais remis, ou déjà rendu)."""
    lignes = (
        await db.execute(
            update(AgentOrdre)
            .where(AgentOrdre.id == ordre_id, AgentOrdre.serveur_id == serveur_id, AgentOrdre.etat == "remis")
            .values(etat=statut, rendu_le=maintenant, detail=detail, version=version)
            .returning(AgentOrdre.id)
            .execution_options(synchronize_session=False)
        )
    ).scalars().all()
    return bool(lignes)


def pour_l_agent(ordre: AgentOrdre) -> dict:
    """Ce que le canal remet d'un ordre. Un ordre d'aujourd'hui : ses trois clés, rien d'autre. Un des cinq ordres qui
    agissent y ajoute l'instance, la mission attendue et le préavis (et `mission` pour charger) ; une annulation,
    l'instance et l'ordre visé ; `pause-auto`, l'instance et la règle. Lot « rr-v2.0.1+47 » : une suppression, l'instance
    et la mission ; un dépôt, l'instance, le nom du fichier, sa taille, son sha256 et la mission remplacée (nulle sans
    remplacement). Lot « rr-v2.0.1+48 » : un arrêt de la machine, le préavis et les joueurs vus, sans instance ;
    son annulation, l'ordre visé."""
    remis = {"id": ordre.id, "type": ordre.type, "emis": _iso(ordre.emis_le)}
    if ordre.type == TYPE_PAUSE_AUTO:
        remis |= {"instance": ordre.instance, "regle": ordre.regle}
    elif ordre.type == TYPE_ANNULER:
        remis |= {"instance": ordre.instance, "annule": ordre.annule}
    elif ordre.type == TYPE_ARRETER_MACHINE:
        remis |= {"preavis_s": ordre.preavis_s or 0, "preavis_texte": ordre.preavis_texte, "joueurs_vus": ordre.joueurs_vus}
    elif ordre.type == TYPE_ANNULER_MACHINE:
        remis |= {"annule": ordre.annule}
    elif ordre.type == TYPE_SUPPRIMER:
        remis |= {"instance": ordre.instance, "mission": ordre.mission}
    elif ordre.type == TYPE_DEPOSER:
        remis |= {
            "instance": ordre.instance, "nom": ordre.mission_nom, "octets": ordre.octets, "sha256": ordre.sha256,
            "remplacer": ordre.remplacer,
        }
    elif ordre.type in TYPES_AGIR:
        remis["instance"] = ordre.instance
        if ordre.type == "mission-charger":
            remis["mission"] = ordre.mission
        remis |= {
            "attendue": ordre.attendue,
            "attendue_depuis": _iso(ordre.attendue_depuis),
            "preavis_s": ordre.preavis_s or 0,
            "preavis_texte": ordre.preavis_texte,
        }
    return remis


def etape_dite(detail: str | None) -> str | None:
    """L'étape que dit le `detail` d'un `en-cours` (« préavis », « chargement », « téléchargement », « fermeture de DCS »
    ou « envoi des .rrlog »), accents et casse ignorés ; `None` pour tout autre texte."""
    nu = "".join(c for c in unicodedata.normalize("NFKD", detail or "") if not unicodedata.combining(c)).casefold().strip()
    return _ETAPES_DITES.get(nu)


async def avancer(db: AsyncSession, ordre_id: str, etape: str | None, *, serveur_id: int) -> bool:
    """`en-cours` sur un ordre de mission, un dépôt ou un arrêt de la machine `remis` et non rendu de ce serveur : note
    l'étape (aucune si `etape` est nulle), l'ordre reste `remis`. Une étape ne recule jamais (`chargement`, `fermeture` et
    `envoi` ne reviennent pas à `preavis`, ni `envoi` à `fermeture`) ; `telechargement` ne se note que sur un dépôt,
    `fermeture` et `envoi` que sur un `machine-arreter`, `chargement` jamais sur lui. Faux quand l'ordre n'est pas de
    ceux-là."""
    arret = AgentOrdre.type == TYPE_ARRETER_MACHINE
    if etape is None:
        valeur = AgentOrdre.etape
    elif etape == ETAPE_TELECHARGEMENT:
        valeur = case((AgentOrdre.type == TYPE_DEPOSER, ETAPE_TELECHARGEMENT), else_=AgentOrdre.etape)
    elif etape == "preavis":
        valeur = case((AgentOrdre.etape.in_(("chargement", "fermeture", "envoi")), AgentOrdre.etape), else_="preavis")
    elif etape == "fermeture":
        valeur = case((and_(arret, or_(AgentOrdre.etape.is_(None), AgentOrdre.etape != "envoi")), "fermeture"),
                      else_=AgentOrdre.etape)
    elif etape == "envoi":
        valeur = case((arret, "envoi"), else_=AgentOrdre.etape)
    else:
        valeur = case((arret, AgentOrdre.etape), else_=etape)
    lignes = (
        await db.execute(
            update(AgentOrdre)
            .where(
                AgentOrdre.id == ordre_id, AgentOrdre.serveur_id == serveur_id, AgentOrdre.etat == "remis",
                AgentOrdre.type.in_((*TYPES_MISSION, TYPE_DEPOSER, TYPE_ARRETER_MACHINE)),
            )
            .values(etape=valeur)
            .returning(AgentOrdre.id)
            .execution_options(synchronize_session=False)
        )
    ).scalars().all()
    return bool(lignes)


async def ordre_du_serveur(db: AsyncSession, ordre_id: str, serveur_id: int) -> AgentOrdre | None:
    """Un ordre de ce serveur, relu en base (une relecture voit ce qu'une autre transaction a validé)."""
    return (
        await db.execute(
            select(AgentOrdre)
            .where(AgentOrdre.id == ordre_id, AgentOrdre.serveur_id == serveur_id)
            .execution_options(populate_existing=True)
        )
    ).scalars().first()


async def annuler_le_pose(db: AsyncSession, ordre_id: str, maintenant: datetime, *, serveur_id: int) -> bool:
    """L'App annule seule un ordre encore `pose` : refusé, « annulé ». Faux si l'agent l'a pris entre-temps : la remise et
    l'annulation portent toutes deux sur `etat = 'pose'`, une seule touche la ligne."""
    lignes = (
        await db.execute(
            update(AgentOrdre)
            .where(AgentOrdre.id == ordre_id, AgentOrdre.serveur_id == serveur_id, AgentOrdre.etat == "pose")
            .values(etat="refuse", rendu_le=maintenant, detail="annulé")
            .returning(AgentOrdre.id)
            .execution_options(synchronize_session=False)
        )
    ).scalars().all()
    return bool(lignes)


async def actifs_de_mission(
    db: AsyncSession, maintenant: datetime, serveur_id: int | None = None, types: tuple = TYPES_MISSION
) -> list[AgentOrdre]:
    """Les ordres actifs (état affiché `pose` ou `remis`) de ces `types`, de mission par défaut, d'un serveur ou de tous, du
    plus ancien au plus récent. Un résultat, « sans réponse » ou l'expiration libèrent l'instance."""
    requete = select(AgentOrdre).where(AgentOrdre.type.in_(types), AgentOrdre.etat.in_(("pose", "remis")))
    if serveur_id is not None:
        requete = requete.where(AgentOrdre.serveur_id == serveur_id)
    lignes = (await db.execute(requete.order_by(AgentOrdre.emis_le, AgentOrdre.id))).scalars().all()
    return [o for o in lignes if etat_affiche(o, maintenant) in ("pose", "remis")]


async def faits_depuis(db: AsyncSession, serveur_ids: list[int], depuis: datetime) -> list[AgentOrdre]:
    """Lot « La pause automatique » : les ordres de `TYPES_LUS` de ces serveurs rendus `fait` à `depuis` ou après, ce que
    lit `agent_etat.apres_les_ordres`. Une seule requête, quel que soit le nombre d'instances."""
    return list((await db.execute(
        select(AgentOrdre).where(
            AgentOrdre.serveur_id.in_(serveur_ids), AgentOrdre.etat == "fait", AgentOrdre.type.in_(TYPES_LUS),
            AgentOrdre.rendu_le >= depuis,
        )
    )).scalars().all())


async def remplacer_la_regle_posee(db: AsyncSession, serveur_id: int, instance: str, maintenant: datetime) -> None:
    """Le dernier choix l'emporte : un `pause-auto` encore `pose` de cette instance passe à `refuse`, « remplacé ». Un ordre
    déjà `remis` ne change pas. Sans commit ni signal ; l'appelant tient `verrouiller_emission`."""
    await db.execute(
        update(AgentOrdre)
        .where(
            AgentOrdre.serveur_id == serveur_id, AgentOrdre.type == TYPE_PAUSE_AUTO, AgentOrdre.instance == instance,
            AgentOrdre.etat == "pose",
        )
        .values(etat="refuse", rendu_le=maintenant, detail="remplacé")
        .execution_options(synchronize_session=False)
    )


def types_annonces(en_tete: str | None) -> str | None:
    """Lot « Le diagnostic de l'agent » : ce qui se garde de `X-RR-Agent-Ordres` -- les seuls types de `TYPES`, dans l'ordre
    de `TYPES`, séparés par des virgules ; en-tête absent : nul."""
    if en_tete is None:
        return None
    annonces = {mot.strip() for mot in en_tete.split(",")}
    return ",".join(t for t in TYPES if t in annonces)


def annonce(jeton: AgentJeton | None, type: str) -> bool:
    """Lot « Le diagnostic de l'agent » : vrai quand ce jeton a annoncé ce type d'ordre à son dernier appel du canal."""
    return jeton is not None and type in (jeton.ordres_annonces or "").split(",")


async def noter_l_appel(
    db: AsyncSession, jeton_id: int, maintenant: datetime, pilotage_serveur: bool | None, ordres_annonces: str | None
) -> None:
    """Le jeton a appelé le canal à `maintenant` (la pastille « à l'écoute ») ; ce que cet appel dit du pilotage du serveur
    (nul : rien) et des types d'ordre qu'il sait faire (`types_annonces`) remplace ce que disait le précédent."""
    await db.execute(
        update(AgentJeton)
        .where(AgentJeton.id == jeton_id)
        .values(ordres_appel_le=maintenant, pilotage_serveur=pilotage_serveur, ordres_annonces=ordres_annonces)
        .execution_options(synchronize_session=False)
    )


async def refuser_du_serveur(db: AsyncSession, serveur_id: int, detail: str, maintenant: datetime) -> None:
    """Un serveur retiré : ses ordres encore `pose` passent à `refuse`, avec `detail`. Sans commit ni signal."""
    await db.execute(
        update(AgentOrdre)
        .where(AgentOrdre.serveur_id == serveur_id, AgentOrdre.etat == "pose")
        .values(etat="refuse", rendu_le=maintenant, detail=detail)
        .execution_options(synchronize_session=False)
    )


async def refuser_les_missions_posees(db: AsyncSession, serveur_id: int, detail: str, maintenant: datetime) -> bool:
    """Un jeton remplacé ou révoqué : les ordres de mission et `pause-auto` encore `pose` de ce serveur passent à `refuse`,
    avec `detail`, pour ne jamais partir au jeton suivant. Un ordre déjà `remis` et les autres types ne changent pas. Vrai si une ligne a
    changé. Sans commit ni signal."""
    lignes = (await db.execute(
        update(AgentOrdre)
        .where(AgentOrdre.serveur_id == serveur_id, AgentOrdre.etat == "pose", AgentOrdre.type.in_(TYPES_BREFS))
        .values(etat="refuse", rendu_le=maintenant, detail=detail)
        .returning(AgentOrdre.id)
        .execution_options(synchronize_session=False)
    )).scalars().all()
    return bool(lignes)


async def purger(db: AsyncSession) -> None:
    """Au-delà des `GARDER` ordres les plus récents, les plus anciens s'effacent (dans la transaction de l'appelant)."""
    gardes = select(AgentOrdre.id).order_by(AgentOrdre.emis_le.desc(), AgentOrdre.id.desc()).limit(GARDER)
    await db.execute(
        delete(AgentOrdre).where(AgentOrdre.id.not_in(gardes)).execution_options(synchronize_session=False)
    )


# --- Ce que lit le Centre ---------------------------------------------------------------------------------------------------


def ecoute(jeton: AgentJeton | None, maintenant: datetime) -> dict:
    """`a_l_ecoute` (le jeton a appelé le canal dans les `ECOUTE` dernières secondes), `ecoute_le` (son dernier appel,
    `None` s'il n'y en a jamais eu, ou sans jeton) et `passage` (lot « La version de l'agent, instance par instance » :
    `agent_versions.passage`)."""
    from app import agent_versions      # local : `agent_versions` importe ce module

    appel = jeton.ordres_appel_le if jeton is not None else None
    passage = agent_versions.passage(appel, maintenant)
    return {"a_l_ecoute": passage == "ecoute", "ecoute_le": _iso(appel), "passage": passage}


async def vue_centre(db: AsyncSession, maintenant: datetime, serveurs: list, types: tuple | None = None) -> dict:
    """La clé `ordres` de `GET /api/command/agent` et la réponse de la pose d'un ordre : `liste` (les `LISTE` ordres les plus
    récents, tous serveurs, du plus récent au plus ancien, chacun à son état affiché et avec le nom de son serveur, lu dans
    `serveurs` -- retirés compris). Lot « Plusieurs serveurs DCS : l'écran » : l'écoute et le jeton actif se lisent sur
    chaque élément de `serveurs`. `types` (lot « rr-v2.0.1+47 ») : les seuls types à lire, pour qui ne pilote pas."""
    noms = {s.id: {"id": s.id, "nom": s.nom} for s in serveurs}
    requete = select(AgentOrdre).order_by(AgentOrdre.emis_le.desc(), AgentOrdre.id.desc()).limit(LISTE)
    if types is not None:
        requete = requete.where(AgentOrdre.type.in_(types))
    liste = (await db.execute(requete)).scalars().all()
    return {
        "liste": [
            {
                "id": o.id,
                "type": o.type,
                "etat": etat_affiche(o, maintenant),
                "emis_le": _iso(o.emis_le),
                "par": {"nom": o.par_nom, "source": o.source},
                "remis_le": _iso(o.remis_le),
                "rendu_le": _iso(o.rendu_le),
                "detail": o.detail,
                "version": o.version,
                "serveur": noms.get(o.serveur_id),
                # Lot « Piloter les missions : le socle » : nuls pour les autres ordres.
                "instance": {"cle": o.instance, "nom": o.instance_nom} if o.instance is not None else None,
                "mission": o.mission_nom,
                "etape": o.etape,
                "preavis_s": o.preavis_s,
                "regle": o.regle,       # lot « La pause automatique » : nulle pour les autres ordres
            }
            for o in liste
        ],
    }
