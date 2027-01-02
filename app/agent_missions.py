"""Lot « Piloter les missions : le socle » -- tout ce que le pilotage des missions porte hors des routes : la liste des
missions que l'agent envoie (`POST /api/agent/missions` : validation, écriture, effacements), ce que la pose d'un ordre de
mission vérifie et écrit (`POST /api/command/agent/ordres`), et ce que le Centre ajoute à l'état de chaque instance.

Les listes appartiennent au jeton, comme l'état : une ligne par jeton et par instance (`agent_missions`), effacée quand le
jeton est remplacé ou révoqué, quand le canal dit que le serveur ne se pilote pas, et quand l'état ne porte plus
l'instance. Toute transaction qui les touche verrouille le jeton d'abord et les listes ensuite, jamais l'inverse.

Aucun nom de mission dans les logs. L'heure est celle de `agent_ordres._maintenant`, que les routes passent.
"""
from __future__ import annotations

import asyncio
import logging
import re
import unicodedata
from datetime import datetime, timedelta
from pathlib import Path

from fastapi import HTTPException
from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app import agent_etat, agent_machine, agent_ordres, langue
from app.config import settings
from app.models import AgentEtat, AgentJeton, AgentMissions, AgentOrdre, AgentServeur

FORMAT = 1
MISSIONS_MAX = 100
NOM_MAX = 100               # le nom d'une mission, coupé au-delà
TEXTE_PREAVIS_MAX = 200
PREAVIS = (0, 60, 300)      # secondes
ECART_DEPUIS = agent_etat.ECART_DEPUIS
GESTIONNAIRE_BOT = "dcsserverbot"      # lot « rr-v2.0.1+47 » : ce bot tient la liste des missions du serveur

_FORME_ID = re.compile(r"[A-Za-z0-9-]{1,64}")
logger = logging.getLogger(__name__)

# Les états de l'instance qui se prêtent à chaque ordre.
_ETATS_PERMIS = {
    "mission-charger": ("en-cours", "en-pause", "mission-arretee"),
    "mission-relancer": ("en-cours", "en-pause"),
    "mission-arreter": ("en-cours", "en-pause"),
    "mission-pause": ("en-cours",),
    "mission-reprendre": ("en-pause",),
    # Lot « rr-v2.0.1+47 » : les mêmes états que pour charger.
    "mission-deposer": ("en-cours", "en-pause", "mission-arretee"),
    "mission-supprimer": ("en-cours", "en-pause", "mission-arretee"),
}
_SANS_PREAVIS = ("mission-pause", "mission-reprendre")
# La clé de `langue.TEXTES` du préavis de chaque ordre qui peut en porter un.
_CLES_PREAVIS = {
    "mission-charger": "preavis_charger",
    "mission-relancer": "preavis_relancer",
    "mission-arreter": "preavis_arreter",
    "machine-arreter": "preavis_eteindre",      # lot « rr-v2.0.1+48 »
}


def _sans_controle(texte: str) -> str:
    """Sans caractère de contrôle (catégorie Unicode `C*` : `NUL`, sauts de ligne et demi-substituts compris)."""
    return "".join(c for c in texte if not unicodedata.category(c).startswith("C"))


def _identifiant(valeur) -> bool:
    return isinstance(valeur, str) and _FORME_ID.fullmatch(valeur) is not None


# --- La liste des missions : la validation ----------------------------------------------------------------------------------


def valider(corps) -> dict:
    """Le corps du contrat, normalisé : `{"instance", "en_cours", "tronquee", "missions", "gestionnaire"}` ;
    `agent_etat.CorpsRefuse` sinon. Une clé inconnue s'ignore. Lot « rr-v2.0.1+47 » : `gestionnaire` vaut `dcsserverbot`,
    ou nul pour toute autre valeur, sans refus."""
    refus = agent_etat.CorpsRefuse
    if not isinstance(corps, dict):
        raise refus("Corps illisible.")
    if type(corps.get("format")) is not int or corps["format"] != FORMAT:
        raise refus("Format inconnu.")
    instance = corps.get("instance")
    if not agent_etat.cle_valide(instance):
        raise refus("Clé d'instance refusée.")
    tronquee = corps.get("tronquee")
    if type(tronquee) is not bool:
        raise refus("Liste des missions refusée.")
    brutes = corps.get("missions")
    if not isinstance(brutes, list) or len(brutes) > MISSIONS_MAX:
        raise refus("Liste des missions refusée.")
    missions, vues = [], set()
    for brute in brutes:
        if not isinstance(brute, dict):
            raise refus("Mission illisible.")
        ident, nom = brute.get("id"), brute.get("nom")
        if not _identifiant(ident) or ident in vues:
            raise refus("Identifiant de mission refusé.")
        vues.add(ident)
        nom = _sans_controle(nom)[:NOM_MAX] if isinstance(nom, str) else ""
        if not nom.strip():
            raise refus("Nom de mission refusé.")
        missions.append({"id": ident, "nom": nom})
    en_cours = corps.get("en_cours")
    if en_cours is not None and not _identifiant(en_cours):
        raise refus("Mission en cours refusée.")
    if en_cours not in vues:        # absent de la liste envoyée
        en_cours = None
    gestionnaire = GESTIONNAIRE_BOT if corps.get("gestionnaire") == GESTIONNAIRE_BOT else None
    return {
        "instance": instance, "en_cours": en_cours, "tronquee": tronquee, "missions": missions,
        "gestionnaire": gestionnaire,
    }


# --- La liste des missions : la base ----------------------------------------------------------------------------------------


async def lire(db: AsyncSession, jeton_id: int, instance: str) -> AgentMissions | None:
    """La liste d'une instance de ce jeton, ou `None`."""
    return (
        await db.execute(
            select(AgentMissions).where(AgentMissions.jeton_id == jeton_id, AgentMissions.instance == instance)
        )
    ).scalars().first()


async def ecrire(db: AsyncSession, jeton_id: int, donnees: dict, maintenant: datetime) -> bool:
    """Remplace la liste de cette instance ; faux, rien d'écrit, si le jeton n'est plus actif. Le jeton se relit verrouillé
    (`FOR UPDATE`) jusqu'à la fin de la transaction : une révocation concurrente attend, puis efface la liste. `recu_le`
    avance à chaque envoi, `change_le` seulement si le contenu change. Sans commit : l'appelant le fait."""
    actif = (
        await db.execute(
            select(AgentJeton.id)
            .where(AgentJeton.id == jeton_id, AgentJeton.revoque_le.is_(None))
            .with_for_update()
        )
    ).scalars().first()
    if actif is None:
        return False
    ancienne = await lire(db, jeton_id, donnees["instance"])
    contenu = {cle: donnees[cle] for cle in ("en_cours", "tronquee", "missions", "gestionnaire")}
    change_le = maintenant
    if ancienne is not None and all(getattr(ancienne, cle) == valeur for cle, valeur in contenu.items()):
        change_le = ancienne.change_le
    valeurs = {"recu_le": maintenant, "change_le": change_le, **contenu}
    await db.execute(
        pg_insert(AgentMissions)
        .values(jeton_id=jeton_id, instance=donnees["instance"], **valeurs)
        .on_conflict_do_update(index_elements=[AgentMissions.jeton_id, AgentMissions.instance], set_=valeurs)
    )
    return True


async def effacer_des_revoques(db: AsyncSession) -> None:
    """Un jeton remplacé ou révoqué : les listes des jetons révoqués s'effacent, dans la transaction de l'appelant, après
    la révocation."""
    revoques = select(AgentJeton.id).where(AgentJeton.revoque_le.is_not(None))
    await db.execute(
        delete(AgentMissions).where(AgentMissions.jeton_id.in_(revoques)).execution_options(synchronize_session=False)
    )


async def effacer_du_jeton(db: AsyncSession, jeton_id: int) -> None:
    """Toutes les listes de ce jeton (son serveur ne se pilote pas). Sans commit."""
    await db.execute(
        delete(AgentMissions).where(AgentMissions.jeton_id == jeton_id).execution_options(synchronize_session=False)
    )


async def effacer_hors(db: AsyncSession, jeton_id: int, instances: list[str]) -> None:
    """Les listes des instances de ce jeton que `instances` (l'état reçu) ne porte plus. Sans commit."""
    await db.execute(
        delete(AgentMissions)
        .where(AgentMissions.jeton_id == jeton_id, AgentMissions.instance.not_in(instances))
        .execution_options(synchronize_session=False)
    )


# --- La pose d'un ordre de mission --------------------------------------------------------------------------------------------


def _refus(code: int, detail: str) -> HTTPException:
    return HTTPException(status_code=code, detail=detail)


def lire_le_preavis(type_: str, valeur) -> int:
    """`preavis_s` du corps : absent (0), ou l'entier 0, 60 ou 300, et 0 pour pause et reprendre ; `422` sinon."""
    if valeur is None:
        return 0
    if type(valeur) is not int or valeur not in PREAVIS or (valeur and type_ in _SANS_PREAVIS):
        raise _refus(422, "Préavis refusé.")
    return valeur


def lire_la_date(valeur) -> datetime | None:
    """`attendue_depuis` du corps : absente, ou une date ISO 8601 avec fuseau ; `422` sinon."""
    if valeur is None:
        return None
    try:
        return agent_etat._heure(valeur)
    except agent_etat.CorpsRefuse as exc:
        raise _refus(422, "Date illisible.") from exc


def texte_du_preavis(type_: str, preavis_s: int, demandee, mission_nom: str | None) -> str | None:
    """Le texte que l'agent affiche aux joueurs, dans la langue demandée (`fr`, tout le reste `en`) : nul sans préavis. Le
    nom de la mission s'y met par simple remplacement : une accolade dans un nom ne change rien."""
    if not preavis_s:
        return None
    texte = langue.textes("fr" if demandee == "fr" else "en")[_CLES_PREAVIS[type_]]
    if mission_nom is not None:
        texte = texte.replace("{mission}", mission_nom)
    return _sans_controle(texte)[:TEXTE_PREAVIS_MAX]


def verifier_le_jeton(jeton: AgentJeton | None, type_: str) -> None:
    """Le jeton actif, le pilotage que son serveur autorise, puis le type que son agent annonce ; `409` sinon."""
    if jeton is None:
        raise _refus(409, "Aucun jeton actif.")
    if jeton.pilotage_serveur is not True:
        raise _refus(409, "Pilotage non autorisé par ce serveur.")
    if not agent_ordres.annonce(jeton, type_):
        raise _refus(409, "L'agent de ce serveur ne sait pas faire cet ordre.")


async def _instance_recue(db: AsyncSession, jeton: AgentJeton, instance, maintenant: datetime) -> tuple[AgentEtat, dict]:
    """Le dernier état de ce jeton et l'instance qu'il porte sous cette `cle` ; `409` sans état ou injoignable, `404` sans
    elle. Lot « rr-v2.0.1+48 » : `409` d'abord pendant un arrêt de la machine, puis quand elle est éteinte."""
    etat = (await db.execute(select(AgentEtat).where(AgentEtat.jeton_id == jeton.id))).scalars().first()
    await agent_machine.refuser_si_arret(db, jeton.serveur_id, maintenant)
    await agent_machine.refuser_si_eteinte(db, jeton, etat)
    if etat is None or agent_etat.injoignable(etat, maintenant):
        raise _refus(409, "Serveur injoignable.")
    vue = next((i for i in etat.instances if i["cle"] == instance), None)
    if vue is None:
        raise _refus(404, "Instance inconnue.")
    return etat, vue


# Lot « La pause automatique » : l'ordre `pause-auto`.


def lire_la_regle(valeur) -> str:
    """`regle` du corps : une des règles, exactement ; `422` sinon."""
    if not isinstance(valeur, str) or valeur not in agent_ordres.REGLES_PAUSE:
        raise _refus(422, "Règle inconnue.")
    return valeur


async def preparer_la_regle(
    db: AsyncSession, jeton: AgentJeton | None, *, instance, regle: str, maintenant: datetime
) -> dict:
    """Vérifie, dans l'ordre, qu'un `pause-auto` peut se poser (le premier refus arrête), et rend les colonnes à écrire. Ni
    `pilotable` ni l'état de l'instance ne comptent : il se pose DCS arrêté ou sans mission. L'appelant tient
    `verrouiller_emission`."""
    verifier_le_jeton(jeton, agent_ordres.TYPE_PAUSE_AUTO)
    _, vue = await _instance_recue(db, jeton, instance, maintenant)
    if vue.get("pause_auto") is None:
        raise _refus(409, "Instance pas prête : attend la prochaine mission.")
    return {"instance": vue["cle"], "instance_nom": (vue.get("nom") or vue["cle"])[:NOM_MAX], "regle": regle}


async def _instance_prete(db: AsyncSession, jeton: AgentJeton | None, type_: str, instance, maintenant: datetime) -> dict:
    """Les refus communs à tout ordre qui porte sur les missions d'une instance, dans l'ordre : jeton, pilotage, type
    annoncé, serveur joignable, instance connue, instance prête, ordre en cours (sauf pour un dépôt, qui n'occupe pas
    l'instance), état. Rend l'instance telle que l'écran la lit. L'appelant tient `verrouiller_emission`."""
    verifier_le_jeton(jeton, type_)
    etat, vue = await _instance_recue(db, jeton, instance, maintenant)
    # Lot « La pause automatique » : la même lecture que l'écran, ordres faits compris.
    recu_le = agent_ordres._aware(etat.recu_le)
    faits = await agent_ordres.faits_depuis(db, [jeton.serveur_id], recu_le)
    vue, _ = agent_etat.apres_les_ordres(vue, faits, recu_le, agent_ordres._aware(etat.vu_le))
    if vue.get("pilotable") is not True:
        raise _refus(409, "Instance pas prête : attend la prochaine mission.")
    if type_ != agent_ordres.TYPE_DEPOSER:
        actifs = await agent_ordres.actifs_de_mission(db, maintenant, jeton.serveur_id)
        if any(o.instance == vue["cle"] and o.type in agent_ordres.TYPES_OCCUPANTS for o in actifs):
            raise _refus(409, "Un ordre est déjà en cours sur cette instance.")
    if vue["etat"] not in _ETATS_PERMIS[type_]:
        raise _refus(409, "Impossible dans l'état actuel de l'instance.")
    return vue


def _nom_d_instance(vue: dict) -> str:
    return (vue.get("nom") or vue["cle"])[:NOM_MAX]


async def preparer(
    db: AsyncSession, jeton: AgentJeton | None, type_: str, *, instance, mission, attendue,
    attendue_depuis: datetime | None, preavis_s: int, demandee, maintenant: datetime,
) -> dict:
    """Vérifie, dans l'ordre, qu'un des cinq ordres qui agissent peut se poser (le premier refus arrête), et rend les
    colonnes à écrire : elles viennent de l'App (dernier état, liste des missions), jamais du corps. L'appelant tient
    `verrouiller_emission`."""
    vue = await _instance_prete(db, jeton, type_, instance, maintenant)
    en_cours, depuis = vue.get("mission"), vue.get("depuis")
    depuis = datetime.fromisoformat(depuis) if en_cours is not None and depuis is not None else None
    if attendue != en_cours or (
        depuis is not None and attendue_depuis is not None and abs(attendue_depuis - depuis) > ECART_DEPUIS
    ):
        raise _refus(409, "La mission a changé.")
    mission_nom = None
    if type_ == "mission-charger":
        liste = await lire(db, jeton.id, vue["cle"])
        mission_nom = next((m["nom"] for m in liste.missions if m["id"] == mission), None) if liste else None
        if mission_nom is None:
            raise _refus(409, "Mission introuvable.")
    return {
        "instance": vue["cle"],
        "instance_nom": _nom_d_instance(vue),
        "mission": mission if type_ == "mission-charger" else None,
        "mission_nom": mission_nom,
        "attendue": en_cours,
        "attendue_depuis": depuis,
        "preavis_s": preavis_s,
        "preavis_texte": texte_du_preavis(type_, preavis_s, demandee, mission_nom),
    }


# --- Déposer et supprimer -----------------------------------------------------------------------------------------------------
# Lot « rr-v2.0.1+47 » : changer les missions du serveur. Le nom d'un fichier déposé ne se réécrit jamais : admis tel quel,
# ou refusé. L'App garde le fichier (`DEPOT_STORAGE_DIR/_serveur/<id de l'ordre>.miz`) le temps que l'agent le prenne.

NOM_FICHIER_MIN = 5
_INTERDITS = re.compile(r'[<>:"/\\|?*]')
_RESERVES = re.compile(r"(CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|(COM|LPT)[0-9¹²³]) *(\.|\Z)", re.IGNORECASE)
DOSSIER_FICHIERS = "_serveur"
FICHIER_GARDE = timedelta(hours=24)


def nom_de_fichier_admis(nom: str) -> bool:
    """5 à 100 caractères, fini par `.miz` (casse libre), sans caractère de contrôle ni `< > : " / \\ | ? *`, et pas un nom
    réservé de Windows."""
    return (
        NOM_FICHIER_MIN <= len(nom) <= NOM_MAX
        and nom.lower().endswith(".miz")
        and not _INTERDITS.search(nom)
        and not any(unicodedata.category(c) in ("Cc", "Cs") for c in nom)
        and not _RESERVES.match(nom)
    )


def nom_compare(nom: str) -> str:
    """La forme sous laquelle deux noms de mission se comparent : NFC, sans la casse. `commandSrvNomCompare` du Centre."""
    return unicodedata.normalize("NFC", nom).lower()


def _meme_mission(nom_de_la_liste: str, fichier: str) -> bool:
    """L'agent envoie ses noms sans `.miz` : l'extension du fichier déposé se retire avant de comparer."""
    return nom_compare(nom_de_la_liste) == nom_compare(fichier[: -len(".miz")])


def _est_en_cours(vue: dict, liste: AgentMissions | None, mission: str) -> bool:
    """`commandSrvEstCourante` du Centre, ce que ni la suppression ni le remplacement ne touchent : la mission que la liste
    dit en cours et, l'instance en cours ou en pause, celle du dernier « Charger » fait que l'état relu ne dit pas encore."""
    if liste is not None and mission == liste.en_cours:
        return True
    return vue["etat"] in ("en-cours", "en-pause") and mission == vue.get("mission_chargee")


async def preparer_le_depot(
    db: AsyncSession, jeton: AgentJeton | None, *, instance, nom: str, remplacer: str | None, maintenant: datetime
) -> dict:
    """Vérifie, dans l'ordre, qu'un dépôt du fichier `nom` peut se poser, et rend les colonnes à écrire (ni la taille ni le
    sha256, que donne la réception). Un seul dépôt actif par instance. L'appelant tient `verrouiller_emission` quand il
    écrit."""
    vue = await _instance_prete(db, jeton, agent_ordres.TYPE_DEPOSER, instance, maintenant)
    actifs = await agent_ordres.actifs_de_mission(
        db, maintenant, jeton.serveur_id, types=(agent_ordres.TYPE_DEPOSER,)
    )
    if any(o.instance == vue["cle"] for o in actifs):
        raise _refus(409, "Un dépôt est déjà en cours sur cette instance.")
    liste = await lire(db, jeton.id, vue["cle"])
    missions = liste.missions if liste else []
    if remplacer is None:
        if any(_meme_mission(m["nom"], nom) for m in missions):
            raise _refus(409, "Cette mission existe déjà sur le serveur.")
    else:
        if _est_en_cours(vue, liste, remplacer):
            raise _refus(409, "Mission en cours.")
        if not any(m["id"] == remplacer and _meme_mission(m["nom"], nom) for m in missions):
            raise _refus(409, "Mission introuvable.")
    return {
        "instance": vue["cle"], "instance_nom": _nom_d_instance(vue), "mission_nom": nom, "remplacer": remplacer,
    }


async def preparer_la_suppression(
    db: AsyncSession, jeton: AgentJeton | None, *, instance, mission, maintenant: datetime
) -> dict:
    """Vérifie, dans l'ordre, qu'un `mission-supprimer` peut se poser, et rend les colonnes à écrire. L'appelant tient
    `verrouiller_emission`."""
    vue = await _instance_prete(db, jeton, agent_ordres.TYPE_SUPPRIMER, instance, maintenant)
    liste = await lire(db, jeton.id, vue["cle"])
    trouvee = next((m for m in liste.missions if m["id"] == mission), None) if liste else None
    if trouvee is None:
        raise _refus(409, "Mission introuvable.")
    if _est_en_cours(vue, liste, mission):
        raise _refus(409, "Mission en cours.")
    if liste.gestionnaire == GESTIONNAIRE_BOT:
        raise _refus(409, "Liste gérée par DCSServerBot.")
    return {"instance": vue["cle"], "instance_nom": _nom_d_instance(vue), "mission": mission, "mission_nom": trouvee["nom"]}


def chemin_du_fichier(ordre_id: str) -> Path:
    """Le fichier d'un dépôt, sous un dossier que la purge des dépôts ne lit pas."""
    return Path(settings.DEPOT_STORAGE_DIR) / DOSSIER_FICHIERS / f"{ordre_id}.miz"


def _fichiers_poses() -> list[Path]:
    dossier = Path(settings.DEPOT_STORAGE_DIR) / DOSSIER_FICHIERS
    return [f for f in dossier.iterdir() if f.is_file()] if dossier.is_dir() else []


async def effacer_les_fichiers(db: AsyncSession) -> None:
    """La seule fonction qui efface un fichier de dépôt : ne reste que celui d'un ordre actif de moins de 24 h. Appelée
    après le résultat d'un ordre, à chaque dépôt, quand un jeton est révoqué ou remplacé, et au passage quotidien. Sous
    `verrouiller_emission`, que prend aussi le dépôt pour poser son fichier et son ordre : jamais le fichier d'un ordre pas
    encore validé. Sans fichier, la base n'est pas lue ; avec, la transaction se clôt ici. Jamais fatale."""
    try:
        fichiers = await asyncio.to_thread(_fichiers_poses)
        if not fichiers:
            return
        from app.agent import verrouiller_emission      # local : `app.agent` importe ce module

        await verrouiller_emission(db)
        maintenant = agent_ordres._maintenant()
        actifs = await agent_ordres.actifs_de_mission(db, maintenant, types=(agent_ordres.TYPE_DEPOSER,))
        gardes = {
            chemin_du_fichier(o.id).name for o in actifs
            if maintenant - agent_ordres._aware(o.emis_le) < FICHIER_GARDE
        }
        for fichier in fichiers:
            if fichier.name not in gardes:
                fichier.unlink(missing_ok=True)
        await db.commit()
    except Exception:
        logger.exception("Effacement des fichiers de dépôt : erreur non bloquante")
        await db.rollback()


async def annuler(
    db: AsyncSession, serveur_id: int | None, jeton: AgentJeton | None, annule, maintenant: datetime
) -> tuple[AgentOrdre, dict | None]:
    """L'annulation de l'ordre `annule` de ce serveur. Encore `pose` : l'App l'annule seule (refusé, « annulé »), sans rien
    demander à l'agent, et rend `(visé, None)`. Remis, actif, avec un préavis, pas encore au chargement : rend
    `(visé, colonnes de l'ordre mission-annuler à poser)`. Sinon un refus. Sans commit ni signal ; l'appelant tient
    `verrouiller_emission`."""
    vise = None
    if serveur_id is not None and _identifiant(annule):
        vise = await agent_ordres.ordre_du_serveur(db, annule, serveur_id)
    if vise is None or vise.type not in agent_ordres.TYPES_AGIR:
        raise _refus(404, "Ordre inconnu.")
    if agent_ordres.etat_affiche(vise, maintenant) == "pose":
        if await agent_ordres.annuler_le_pose(db, vise.id, maintenant, serveur_id=serveur_id):
            return vise, None
        # L'agent l'a pris entre la lecture et l'écriture : on le relit.
        vise = await agent_ordres.ordre_du_serveur(db, vise.id, serveur_id)
    if not (
        vise is not None and agent_ordres.etat_affiche(vise, maintenant) == "remis" and vise.preavis_s
        and vise.etape != "chargement"
    ):
        raise _refus(409, "Rien à annuler.")
    await agent_machine.refuser_si_arret(db, serveur_id, maintenant)      # lot « rr-v2.0.1+48 »
    verifier_le_jeton(jeton, agent_ordres.TYPE_ANNULER)
    actifs = await agent_ordres.actifs_de_mission(db, maintenant, serveur_id)
    if any(o.type == agent_ordres.TYPE_ANNULER and o.annule == vise.id for o in actifs):
        raise _refus(409, "Annulation déjà demandée.")
    return vise, {"instance": vise.instance, "instance_nom": vise.instance_nom, "annule": vise.id}


# --- Le journal d'un ordre ----------------------------------------------------------------------------------------------------


async def objet_de_l_ordre(db: AsyncSession, serveur: AgentServeur, type_: str, *precisions: str | None) -> str:
    """L'objet du journal d'`agent.ordre.pose` : le type, puis l'instance et la mission d'un ordre de mission, puis le serveur
    comme pour tout geste (`objet_du_geste`). Le Centre et le panneau Discord le composent ici."""
    from app.agent import objet_du_geste      # local : `app.agent` importe ce module

    objet = " · ".join([type_, *[p for p in precisions if p is not None]])
    return await objet_du_geste(db, serveur, objet)


# --- Ce que lit le Centre ---------------------------------------------------------------------------------------------------


async def completer_l_etat(db: AsyncSession, etat: dict, jetons: dict[int, AgentJeton], maintenant: datetime) -> dict:
    """Ajoute à chaque instance de la vue `etat` (`agent_etat.vue`) `missions` (`{"n", "change_le", "gestionnaire"}`, nul
    sans liste ou quand le serveur ne se pilote pas), `ordre`, l'ordre actif parmi ceux qui occupent l'instance (les cinq qui
    agissent et, lot « rr-v2.0.1+47 », la suppression ; nul sinon), `depot_ordre`, le dépôt actif (nul sinon), et
    `pause_auto_ordre`, le `pause-auto` actif le plus récent (`{"id", "regle", "remis_le"}`, nul sinon). `jetons` : le jeton
    actif de chaque serveur. Une requête pour les listes, une pour les ordres, quel que soit le nombre d'instances.
    Lot « rr-v2.0.1+48 » : chaque serveur reçoit aussi `machine_ordre` et `eteint` (`agent_machine.completer_l_etat`, une
    requête de plus)."""
    pilotes = [j.id for j in jetons.values() if j.pilotage_serveur is True]
    listes = {
        (ligne.jeton_id, ligne.instance): ligne
        for ligne in (
            await db.execute(select(AgentMissions).where(AgentMissions.jeton_id.in_(pilotes)))
        ).scalars().all()
    }
    actifs = await agent_ordres.actifs_de_mission(db, maintenant, types=agent_ordres.TYPES_BREFS)
    depots = {(o.serveur_id, o.instance): o for o in actifs if o.type == agent_ordres.TYPE_DEPOSER}
    regles = {(o.serveur_id, o.instance): o for o in actifs if o.type == agent_ordres.TYPE_PAUSE_AUTO}
    annules = {o.annule for o in actifs if o.type == agent_ordres.TYPE_ANNULER}
    # Du plus ancien au plus récent : le dernier l'emporte.
    ordres = {(o.serveur_id, o.instance): o for o in actifs if o.type in agent_ordres.TYPES_OCCUPANTS}
    for serveur in etat["serveurs"]:
        jeton = jetons.get(serveur["id"])
        for instance in serveur["instances"]:
            liste = listes.get((jeton.id, instance["cle"])) if jeton is not None else None
            instance["missions"] = None if not liste else {
                "n": len(liste.missions), "change_le": agent_ordres._iso(liste.change_le),
                "gestionnaire": liste.gestionnaire,      # lot « rr-v2.0.1+47 »
            }
            o = ordres.get((serveur["id"], instance["cle"]))
            instance["ordre"] = None if o is None else {
                "id": o.id,
                "type": o.type,
                "etape": o.etape,
                "mission": o.mission_nom,
                "preavis_s": o.preavis_s,
                "emis_le": agent_ordres._iso(o.emis_le),
                "remis_le": agent_ordres._iso(o.remis_le),
                "annulation": o.id in annules,
            }
            d = depots.get((serveur["id"], instance["cle"]))      # lot « rr-v2.0.1+47 »
            instance["depot_ordre"] = None if d is None else {
                "id": d.id,
                "nom": d.mission_nom,
                "octets": d.octets,
                "remplace": d.remplacer is not None,
                "etape": d.etape,
                "emis_le": agent_ordres._iso(d.emis_le),
                "remis_le": agent_ordres._iso(d.remis_le),
            }
            r = regles.get((serveur["id"], instance["cle"]))
            instance["pause_auto_ordre"] = None if r is None else {
                "id": r.id, "regle": r.regle, "remis_le": agent_ordres._iso(r.remis_le),
            }
    return await agent_machine.completer_l_etat(db, etat, jetons, actifs)      # lot « rr-v2.0.1+48 »
