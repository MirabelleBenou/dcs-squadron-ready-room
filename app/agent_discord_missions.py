"""Lot « Piloter les missions depuis Discord » -- le panneau `/rr-agent missions` : un message visible du seul demandeur, avec
des boutons et des menus, pour les gestes du Centre (charger, relancer, pause, reprendre, arrêter, annuler).

`agent_discord` lui passe la sous-commande (`commande`) ; `discord_rsvp` lui passe tout clic dont le `custom_id` commence par
`rra:` (`clic`). La commande répond par un message neuf (type 4, éphémère), un clic modifie ce message (type 7). Les
vérifications d'un ordre sont celles du Centre (`agent_missions.preparer` et `annuler`) ; les règles d'affichage sont les
siennes (`app/static/app.js`, `commandSrv…`).

Rien ne vit en mémoire entre deux clics : le `custom_id` porte l'action, le serveur, l'empreinte de la `cle` de l'instance et,
pour un geste qui agit, ce que la personne a vu (l'empreinte de la mission, son `depuis`, l'empreinte de la mission à charger,
le préavis) ; une annulation porte l'identifiant de l'ordre qu'elle vise. Ni nom ni `cle` en clair.

Le jeton d'interaction ne va qu'à la tâche de suivi : jamais en base, au journal ni dans un log.
"""
from __future__ import annotations

import asyncio
import functools
import hashlib
import logging
import re
import traceback
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app import agent as agent_mod
from app import agent_discord, agent_etat, agent_missions, agent_ordres, langue, taches
from app.capabilities import AGENT_PILOT, has_capability
from app.command import journal
from app.db import AsyncSessionLocal
from app.models import AgentOrdre, Profile

logger = logging.getLogger(__name__)

# Le préfixe des `custom_id` du panneau ; les limites de Discord.
PREFIXE = "rra:"
LIBELLE_MAX = 100
OPTIONS_MAX = 25
MENUS_INSTANCES_MAX = 5
MENUS_MISSIONS_MAX = 4
# Le suivi : l'attente d'un résultat, par tranches ; il s'arrête à `agent_discord.SUIVI_MAX` après le clic. Une
# modification refusée se réessaie : trois échecs de suite au plus, au moins 2 s entre deux essais.
SUIVI_ATTENTE = 10
SUIVI_ESSAIS = 3
SUIVI_ENTRE_ESSAIS = 2

# Les styles de bouton de Discord : bleu, gris, rouge.
_BLEU, _GRIS, _ROUGE = 1, 2, 4
_EPOQUE = datetime(1970, 1, 1, tzinfo=timezone.utc)
_MILLI = timedelta(milliseconds=1)

# Les gestes : le code court des `custom_id` -> le type d'ordre.
_GESTES = {"pa": "mission-pause", "re": "mission-reprendre", "rl": "mission-relancer", "ar": "mission-arreter",
           "ch": "mission-charger"}
_CODES = {type_: code for code, type_ in _GESTES.items()}
_A_CONFIRMER = ("mission-charger", "mission-relancer", "mission-arreter")
_TOURNE = ("en-cours", "en-pause")

# Les détails que l'App et l'agent rendent en français -> leur texte : la table `COMMAND_SRV_DETAILS` du Centre, mêmes clés.
DETAILS = {
    "pilotage non autorisé par ce serveur": "dcs_m_srv_p_non",
    "l'agent de ce serveur ne sait pas faire cet ordre": "dcs_m_srv_p_requis",
    "serveur injoignable": "dcs_m_srv_p_injoignable",
    "instance pas prête : attend la prochaine mission": "dcs_m_srv_p_pas_prete",
    "pas prêt : attend la prochaine mission": "dcs_m_srv_p_pas_prete",
    # Lot « rr-v2.0.1+48 » : les refus d'une pose pendant un arrêt de la machine, ou quand elle est éteinte.
    "un arrêt de la machine est en cours": "dcs_m_srv_p_machine_en_cours",
    "machine éteinte": "dcs_m_srv_p_machine_eteinte",
    "aucun jeton actif": "dcs_m_agent_ordres_sans_jeton",
    "en pause": "dcs_m_srv_en_pause",
    "mission arrêtée": "dcs_m_srv_mission_arretee",
    "dcs arrêté": "dcs_m_srv_dcs_arrete",
    "annulé": "dcs_m_agent_ordre_annule",
    "la mission a changé": "dcs_m_srv_d_changee",
    "mission introuvable": "dcs_m_srv_d_introuvable",
    "rien à annuler": "dcs_m_srv_d_rien",
    "instance inconnue": "dcs_m_srv_d_instance",
    "un ordre est déjà en cours sur cette instance": "dcs_m_srv_d_deja",
    "impossible dans l'état actuel de l'instance": "dcs_m_srv_d_etat",
    "ordre inconnu": "dcs_m_srv_d_ordre",
    "annulation déjà demandée": "dcs_m_srv_d_annulation",
    "mission chargée": "dcs_m_srv_d_chargee",
    "mission relancée": "dcs_m_srv_d_relancee",
    "reprise": "dcs_m_srv_d_reprise",
    "trop tard : redemander": "dcs_m_srv_d_tard",
    "dcs n'a pas répondu": "dcs_m_srv_d_muet",
    "dcs s'est arrêté": "dcs_m_srv_d_arret",
    "chargement refusé par dcs": "dcs_m_srv_d_charge_refus",
    "chargement trop long": "dcs_m_srv_d_charge_long",
    "refusé sur le serveur": "dcs_m_srv_d_refus",
    "commande absente de cette version de dcs": "dcs_m_srv_d_absente",
    "jeton remplacé": "dcs_m_srv_d_jeton_remplace",
    "jeton révoqué": "dcs_m_srv_d_jeton_revoque",
    # Lot « La pause automatique ». « canal ferme » : un agent d'avant la 1.12.0 le rend encore.
    "réglage pris": "dcs_m_srv_d_regle_prise",
    "réglage non écrit": "dcs_m_srv_d_regle_non_ecrite",
    "règle inconnue": "dcs_m_srv_d_regle_inconnue",
    "remplacé": "dcs_m_srv_d_remplace",
    "canal ferme": "dcs_m_srv_d_tard",
    # Lot « rr-v2.0.1+47 » : déposer et supprimer une mission.
    "mission ajoutée": "dcs_m_srv_d_ajoutee",
    "mission remplacée": "dcs_m_srv_d_remplacee",
    "mission supprimée": "dcs_m_srv_d_supprimee",
    "retirée de la liste, fichier gardé": "dcs_m_srv_d_retiree",
    "existe déjà": "dcs_m_srv_d_existe",
    "cette mission existe déjà sur le serveur": "dcs_m_srv_d_existe",
    "mission en cours": "dcs_m_srv_d_en_cours",
    "mission de départ du serveur": "dcs_m_srv_d_depart",
    "nom refusé": "dcs_m_srv_d_nom",
    "nom de fichier refusé": "dcs_m_srv_d_nom",
    "fichier refusé": "dcs_m_srv_d_fichier",
    "place insuffisante": "dcs_m_srv_d_place",
    "dossier missions non pris en charge": "dcs_m_srv_d_dossier",
    "liste gérée par dcsserverbot": "dcs_m_srv_d_bot_liste",
    "mission gérée par dcsserverbot": "dcs_m_srv_d_bot_mission",
    "réglages du serveur illisibles": "dcs_m_srv_d_reglages",
    "fichier non reçu": "dcs_m_srv_d_non_recu",
    "fichier non écrit": "dcs_m_srv_d_non_ecrit",
    "fichier tenu par dcs": "dcs_m_srv_d_tenu",
    "un dépôt est déjà en cours sur cette instance": "dcs_m_srv_d_depot",
    "fichier de plus de 100 mio": "dcs_m_srv_m_trop_gros",
    "le fichier n'est pas une mission dcs (.miz)": "dcs_m_srv_d_pas_mission",
}

# Un suivi au plus par message : `message.id` -> sa tâche, qu'un nouveau clic sur le message annule.
_SUIVIS: dict[str, asyncio.Task] = {}


@dataclass
class _Vue:
    """Ce que montre le message. `ordre` : l'ordre actif montré (un suivi le prend) ; `sans_tete` : le contenu sans la ligne
    de refus, ce que le suivi compare."""

    contenu: str
    composants: list = field(default_factory=list)
    ordre: str | None = None
    sans_tete: str | None = None


@dataclass
class _Monde:
    """Ce qu'on relit à chaque clic : les serveurs non retirés, la vue d'`agent_etat` et ses instances, dans l'ordre."""

    maintenant: datetime
    serveurs: list
    vues: list
    instances: list      # (serveur de la vue, instance de la vue)

    @property
    def plusieurs(self) -> bool:
        return len(self.serveurs) >= 2

    def nom_serveur(self, serveur_id: int) -> str | None:
        """Le nom du serveur, à partir de deux ; `None` sinon."""
        if not self.plusieurs:
            return None
        return next((s.nom for s in self.serveurs if s.id == serveur_id), None)

    def trouver(self, serveur_id: int, empreinte: str):
        return next(
            ((s, i) for s, i in self.instances if s["id"] == serveur_id and _empreinte(i["cle"]) == empreinte), None
        )


# --- Les petites aides --------------------------------------------------------------------------------------------------


def _empreinte(texte: str) -> str:
    """12 caractères hexadécimaux du SHA-256."""
    return hashlib.sha256(texte.encode("utf-8", "surrogatepass")).hexdigest()[:12]


def _empreinte_vue(mission: str | None) -> str:
    """La mission vue ; vide quand aucune ne l'est."""
    return "" if mission is None else _empreinte(mission)


def _empreinte_mission(mission: dict) -> str:
    """Une mission de la liste : son identifiant et son nom, pour qu'une liste changée ne fasse pas charger autre chose."""
    return _empreinte(mission["id"] + "\0" + mission["nom"])


def _millisecondes(depuis: str | None) -> str:
    return "" if depuis is None else str((datetime.fromisoformat(depuis) - _EPOQUE) // _MILLI)


def _couper(texte: str) -> str:
    """Un libellé de menu : tel quel, sur une ligne, `LIBELLE_MAX` caractères au plus."""
    ligne = " ".join(texte.splitlines()).strip() or "…"
    return ligne if len(ligne) <= LIBELLE_MAX else ligne[: LIBELLE_MAX - 1] + "…"


def _bouton(libelle: str, custom_id: str, style: int = _GRIS) -> dict:
    return {"type": 2, "style": style, "label": libelle, "custom_id": custom_id}


def _rangee(*composants: dict) -> dict:
    return {"type": 1, "components": list(composants)}


def _menu(custom_id: str, titre: str, options: list) -> dict:
    return _rangee({"type": 3, "custom_id": custom_id, "placeholder": titre, "options": options})


def _norme(texte: str) -> str:
    return texte.strip().rstrip(".").strip().lower()


def _detail(t: dict, texte: str | None) -> str:
    """Un détail de l'App ou de l'agent : traduit, avec un point final ; inconnu, tel quel, échappé."""
    if not texte:
        return ""
    cle = DETAILS.get(_norme(texte))
    return t[cle].rstrip(".") + "." if cle else agent_discord._echappe(texte)


def _nom_ordre(t: dict, type_: str, mission: str | None) -> str:
    """`commandSrvNomOrdre` du Centre."""
    if type_ == "mission-charger" and mission:
        return agent_discord._remplir(t["dcs_m_agent_ordre_charger_nom"], mission=agent_discord._echappe(mission))
    return t["dcs_m_agent_ordre_" + type_.replace("-", "_")]


def _titre(monde: _Monde, serveur_id: int, nom: str) -> str:
    """Le nom de l'instance en gras ; `· {serveur}` à partir de deux serveurs."""
    serveur = monde.nom_serveur(serveur_id)
    titre = f"**{agent_discord._echappe(nom)}**"
    return titre if serveur is None else f"{titre} · {agent_discord._echappe(serveur)}"


def _inconnue(t: dict) -> _Vue:
    return _Vue(t["dcs_m_srv_d_instance"], [_rangee(_bouton(t["dcs_m_autre"], PREFIXE + "l"))])


def _reponse(type_: int, vue: _Vue) -> dict:
    """La réponse de l'interaction : ni mention, et toujours la liste complète des composants."""
    data = {"content": vue.contenu[: agent_discord.MESSAGE_MAX], "components": vue.composants,
            "allowed_mentions": {"parse": []}}
    if type_ == 4:
        data["flags"] = 64
    return {"type": type_, "data": data}


async def _peut(db: AsyncSession, member, user: dict) -> bool:
    """Le droit des ordres d'aujourd'hui ; faux hors du serveur Discord."""
    if not isinstance(member, dict):
        return False
    roles = [str(r) for r in member.get("roles", [])]
    return agent_discord._droit(member, user) or await has_capability(db, roles, AGENT_PILOT)


async def _lire(db: AsyncSession) -> _Monde:
    maintenant = agent_ordres._maintenant()
    serveurs = await agent_mod.serveurs(db)
    vivants = {s.id for s in serveurs}
    vues = [s for s in (await agent_etat.vue(db, maintenant))["serveurs"] if s["id"] in vivants]
    return _Monde(maintenant, serveurs, vues, [(s, i) for s in vues for i in s["instances"]])


async def _ordre_actif(db: AsyncSession, monde: _Monde, serveur_id: int, cle: str) -> AgentOrdre | None:
    """L'ordre actif de l'instance, parmi ceux qui l'occupent (les cinq qui agissent et, lot « rr-v2.0.1+47 », la
    suppression) ; le plus récent l'emporte."""
    actifs = await agent_ordres.actifs_de_mission(db, monde.maintenant, serveur_id)
    ordres = [o for o in actifs if o.type in agent_ordres.TYPES_OCCUPANTS and o.instance == cle]
    return ordres[-1] if ordres else None


def _barre(jeton) -> str:
    """`commandSrvBarre` du Centre : la clé du texte qui barre toute commande à ce serveur, ou `""`."""
    pilotage = jeton.pilotage_serveur if jeton is not None else None
    if pilotage is False:
        return "dcs_m_srv_p_non"
    if pilotage is not True or not any(agent_ordres.annonce(jeton, x) for x in agent_ordres.TYPES_AGIR):
        return "dcs_m_srv_p_requis"
    return ""


def _possible(type_: str, serveur: dict, instance: dict, jeton) -> bool:
    """`commandSrvPossible` du Centre, hors de l'ordre actif (qui a sa propre vue)."""
    return (
        not _barre(jeton) and agent_ordres.annonce(jeton, type_) and serveur["etat"] == "ok"
        and instance["pilotable"] is True and instance["etat"] in agent_missions._ETATS_PERMIS[type_]
    )


# --- Les vues -----------------------------------------------------------------------------------------------------------


async def _accueil(db: AsyncSession, t: dict, langue_: str, monde: _Monde) -> _Vue:
    """Une seule instance : son panneau. Sinon une ligne d'état par serveur et les menus « Choisir une instance » ; sans
    instance, la ligne d'état, `dcs_statut_aucune` et « Actualiser »."""
    if len(monde.instances) == 1:
        serveur, instance = monde.instances[0]
        return await _panneau(db, t, langue_, monde, serveur, instance)

    par_id = {s["id"]: s for s in monde.vues}

    def etat_de(serveur_id: int) -> str:
        if serveur_id not in par_id:
            return t["dcs_statut_sans_jeton"]
        return agent_discord._lignes_serveur(t, langue_, par_id[serveur_id])[0][0]

    if monde.plusieurs:
        lignes = [f"**{agent_discord._echappe(s.nom)}** · {etat_de(s.id)}" for s in monde.serveurs]
    else:
        lignes = [etat_de(s["id"]) for s in monde.vues] or [t["dcs_statut_sans_jeton"]]

    if not monde.instances:
        fin = [t["dcs_statut_aucune"]]
        composants = [_rangee(_bouton(t["dcs_m_actualiser"], PREFIXE + "l"))]
    else:
        options = []
        for serveur, i in monde.instances:
            nom_serveur = monde.nom_serveur(serveur["id"])
            options.append({
                "label": _couper(i["nom"] if nom_serveur is None else f"{nom_serveur} · {i['nom']}"),
                "value": f"{serveur['id']}:{_empreinte(i['cle'])}",
                "description": _couper(agent_discord._details_instance(t, langue_, i, nommer=str, duree=False)),
            })
        montrees = options[: OPTIONS_MAX * MENUS_INSTANCES_MAX]
        composants = [
            _menu(f"{PREFIXE}i{n}", t["dcs_m_choisir"], montrees[rang: rang + OPTIONS_MAX])
            for n, rang in enumerate(range(0, len(montrees), OPTIONS_MAX))
        ]
        reste = len(options) - len(montrees)
        fin = [agent_discord._remplir(t["dcs_statut_reste"], n=str(reste))] if reste else []

    # 2000 caractères au plus, sans couper une ligne.
    contenu, enlevees = "\n".join(lignes + fin), 0
    while len(contenu) > agent_discord.MESSAGE_MAX and lignes:
        lignes.pop()
        enlevees += 1
        contenu = "\n".join(lignes + [agent_discord._remplir(t["dcs_statut_reste"], n=str(enlevees))] + fin)
    return _Vue(contenu, composants)


def _tetes(tete: str | None, lignes: list) -> tuple[str, str]:
    """Le contenu, avec la ligne de refus en première ligne, et le contenu sans elle."""
    sans = "\n".join(lignes)
    return (f"{tete}\n{sans}" if tete else sans), sans


async def _vue_ordre(
    db: AsyncSession, t: dict, monde: _Monde, ordre: AgentOrdre, serveur_id: int, instance: dict | None,
    tete: str | None = None,
) -> _Vue:
    """L'ordre actif, à la place du panneau. « Annuler l'ordre » aux conditions de `commandSrvBandeOrdreHtml`, absent plutôt
    que grisé."""
    jeton = await agent_mod.jeton_actif(db, serveur_id)
    actifs = await agent_ordres.actifs_de_mission(db, monde.maintenant, serveur_id)
    annulation = any(o.type == agent_ordres.TYPE_ANNULER and o.annule == ordre.id for o in actifs)
    nom_ordre = _nom_ordre(t, ordre.type, ordre.mission_nom)
    if ordre.remis_le is None:
        etape = agent_discord._remplir(t["dcs_m_attente"], ordre=nom_ordre)
    elif ordre.etape == "preavis" and ordre.preavis_s:
        etape = agent_discord._remplir(t["dcs_m_etape_preavis"], m=str(ordre.preavis_s // 60), ordre=nom_ordre)
    elif ordre.etape == "chargement":
        etape = agent_discord._remplir(t["dcs_m_etape_chargement"], ordre=nom_ordre)
    else:
        etape = agent_discord._remplir(t["dcs_m_en_cours"], ordre=nom_ordre)
    if annulation:
        etape += " " + t["dcs_m_srv_p_annulation"] + "."

    empreinte = _empreinte(ordre.instance)
    boutons = []
    if (
        ordre.type != agent_ordres.TYPE_SUPPRIMER       # lot « rr-v2.0.1+47 » : elle ne s'annule pas
        and not _barre(jeton) and not annulation
        and (ordre.remis_le is None or (ordre.preavis_s and ordre.etape != "chargement"))
        and (ordre.remis_le is None or agent_ordres.annonce(jeton, agent_ordres.TYPE_ANNULER))
    ):
        boutons.append(_bouton(t["dcs_m_agent_ordre_mission_annuler"], f"{PREFIXE}x:{serveur_id}:{empreinte}:{ordre.id}"))
    boutons.append(_bouton(t["dcs_m_actualiser"], f"{PREFIXE}p:{serveur_id}:{empreinte}"))
    if _une_autre(monde, serveur_id, empreinte):
        boutons.append(_bouton(t["dcs_m_autre"], PREFIXE + "l"))
    nom = instance["nom"] if instance is not None else (ordre.instance_nom or ordre.instance)
    contenu, sans = _tetes(tete, [_titre(monde, serveur_id, nom), etape])
    return _Vue(contenu, [_rangee(*boutons)], ordre=ordre.id, sans_tete=sans)


def _une_autre(monde: _Monde, serveur_id: int, empreinte: str) -> bool:
    return any((s["id"], _empreinte(i["cle"])) != (serveur_id, empreinte) for s, i in monde.instances)


async def _panneau(
    db: AsyncSession, t: dict, langue_: str, monde: _Monde, serveur: dict, instance: dict, tete: str | None = None
) -> _Vue:
    """Le panneau d'une instance, ou la vue de son ordre actif."""
    ordre = await _ordre_actif(db, monde, serveur["id"], instance["cle"])
    if ordre is not None:
        return await _vue_ordre(db, t, monde, ordre, serveur["id"], instance, tete)

    jeton = await agent_mod.jeton_actif(db, serveur["id"])
    empreinte = _empreinte(instance["cle"])
    lignes = [_titre(monde, serveur["id"], instance["nom"]), agent_discord._details_instance(t, langue_, instance)]
    # La raison, si rien n'est possible : l'ordre de `commandSrvBarre` puis de l'aide de `commandSrvChoisieHtml`.
    raison = _barre(jeton)
    if not raison:
        if serveur["etat"] == "injoignable":
            raison = "dcs_m_srv_p_injoignable"
        elif not instance["pilotable"] and instance["etat"] not in ("dcs-arrete", "inconnu"):
            raison = "dcs_m_srv_p_pas_prete"
    if raison:
        lignes.append(t[raison])

    ident = f"{serveur['id']}:{empreinte}"
    vue = f"{ident}:{_empreinte_vue(instance['mission'])}:{_millisecondes(instance['depuis'])}"
    boutons = [
        _bouton(t["dcs_m_agent_ordre_" + type_.replace("-", "_")], f"{PREFIXE}g{_CODES[type_]}:{vue}", style)
        for type_, style in (
            ("mission-pause", _GRIS), ("mission-reprendre", _GRIS), ("mission-relancer", _GRIS),
            ("mission-arreter", _ROUGE),
        )
        if _possible(type_, serveur, instance, jeton)
    ]
    boutons.append(_bouton(t["dcs_m_actualiser"], f"{PREFIXE}p:{ident}"))
    if _une_autre(monde, serveur["id"], empreinte):
        boutons.append(_bouton(t["dcs_m_autre"], PREFIXE + "l"))
    composants = [_rangee(*boutons)]

    if _possible("mission-charger", serveur, instance, jeton):
        liste = await agent_missions.lire(db, jeton.id, instance["cle"])
        if liste is None:
            lignes.append(t["dcs_m_srv_p_liste_attente"])
        elif not liste.missions:
            lignes.append(t["dcs_m_srv_p_liste_vide"])
        else:
            tourne = instance["etat"] in _TOURNE
            # Lot « La pause automatique » : après un « Charger » fait, la mission en cours est la sienne.
            courante = instance.get("mission_chargee") or liste.en_cours
            missions = [m for m in liste.missions if not (tourne and m["id"] == courante)]
            missions = missions[: OPTIONS_MAX * MENUS_MISSIONS_MAX]
            rangs = range(0, len(missions), OPTIONS_MAX)
            for n, rang in enumerate(rangs):
                part = missions[rang: rang + OPTIONS_MAX]
                titre = t["dcs_m_charger_menu"] if len(rangs) == 1 else agent_discord._remplir(
                    t["dcs_m_charger_menu_rangs"], a=str(rang + 1), b=str(rang + len(part))
                )
                composants.append(_menu(
                    f"{PREFIXE}m{n}:{vue}", titre,
                    [{"label": _couper(m["nom"]), "value": _empreinte_mission(m)} for m in part],
                ))
            if liste.tronquee:
                lignes.append(t["dcs_m_srv_p_liste_coupee"])

    contenu, sans = _tetes(tete, lignes)
    return _Vue(contenu, composants, sans_tete=sans)


# --- Les gestes -----------------------------------------------------------------------------------------------------------


@dataclass
class _Geste:
    """Ce qu'un `custom_id` qui agit porte : ce que la personne a vu."""

    type: str
    serveur_id: int
    instance: str                  # l'empreinte de la `cle`
    vue: str                       # l'empreinte de la mission vue, vide sans mission
    depuis_ms: str                 # le `depuis` vu, en millisecondes, vide s'il est nul
    depuis: datetime | None
    mission: str = ""              # l'empreinte de la mission à charger
    preavis: str = ""              # vide : aucun choix de préavis n'a été offert

    def changee(self, instance: dict) -> bool:
        """La mission vue n'est plus là : un autre nom, ou un `depuis` à plus de 2 s (`commandSrvChangee`)."""
        if _empreinte_vue(instance["mission"]) != self.vue:
            return True
        return (
            instance["mission"] is not None and self.depuis is not None and instance["depuis"] is not None
            and abs(datetime.fromisoformat(instance["depuis"]) - self.depuis) > agent_missions.ECART_DEPUIS
        )


async def _mission_vue(db: AsyncSession, serveur_id: int, instance: dict, empreinte: str) -> dict | None:
    """La mission de la liste que la personne a vue, ou `None` si la liste ne la porte plus."""
    jeton = await agent_mod.jeton_actif(db, serveur_id)
    liste = await agent_missions.lire(db, jeton.id, instance["cle"]) if jeton is not None else None
    return next((m for m in liste.missions if _empreinte_mission(m) == empreinte), None) if liste else None


async def _preparer(
    db: AsyncSession, langue_: str, monde: _Monde, geste: _Geste, instance: dict, preavis_s: int
) -> dict:
    """Les vérifications du Centre sur ce que la personne a vu : d'abord la mission vue, puis `agent_missions.preparer`.
    Rend les colonnes de l'ordre ; `HTTPException` sinon."""
    if geste.changee(instance):
        raise HTTPException(status_code=409, detail="La mission a changé.")
    mission = None
    if geste.type == "mission-charger":
        mission = await _mission_vue(db, geste.serveur_id, instance, geste.mission)
        if mission is None:
            raise HTTPException(status_code=409, detail="Mission introuvable.")
    jeton = await agent_mod.jeton_actif(db, geste.serveur_id)
    colonnes = await agent_missions.preparer(
        db, jeton, geste.type, instance=instance["cle"], mission=mission["id"] if mission else None,
        attendue=instance["mission"], attendue_depuis=geste.depuis, preavis_s=preavis_s, demandee=langue_,
        maintenant=monde.maintenant,
    )
    # La liste a pu changer entre les deux lectures : rien ne part sur une mission que la personne n'a pas vue.
    if mission is not None and colonnes["mission_nom"] != mission["nom"]:
        raise HTTPException(status_code=409, detail="Mission introuvable.")
    return colonnes


def _demande_un_preavis(type_: str, instance: dict) -> bool:
    """La mission tourne et des joueurs sont connectés, ou leur nombre est inconnu."""
    return type_ in _A_CONFIRMER and instance["etat"] in _TOURNE and instance["joueurs"] != 0


async def _refus(db: AsyncSession, t: dict, langue_: str, serveur_id: int, empreinte: str, detail: str) -> _Vue:
    """Un refus annule la transaction et s'affiche en première ligne du panneau relu."""
    await db.rollback()
    monde = await _lire(db)
    trouve = monde.trouver(serveur_id, empreinte)
    if trouve is None:
        return _inconnue(t)
    return await _panneau(db, t, langue_, monde, *trouve, tete=_detail(t, detail))


async def _confirmer(db: AsyncSession, t: dict, langue_: str, geste: _Geste) -> _Vue:
    """La question, l'instance, l'effet, les joueurs : les phrases et les cas de `commandSrvNoteHtml`. Rien ne se pose."""
    monde = await _lire(db)
    trouve = monde.trouver(geste.serveur_id, geste.instance)
    if trouve is None:
        return _inconnue(t)
    serveur, instance = trouve
    try:
        colonnes = await _preparer(db, langue_, monde, geste, instance, 0)
    except HTTPException as exc:
        return await _refus(db, t, langue_, geste.serveur_id, geste.instance, exc.detail)

    nom_geste = geste.type.removeprefix("mission-")
    tourne = instance["etat"] in _TOURNE
    mission = colonnes["mission_nom"] or instance["mission"] or instance["nom"]
    question = agent_discord._remplir(
        t["dcs_m_srv_p_conf_" + nom_geste], mission=agent_discord._echappe(mission)
    )
    if nom_geste != "charger":
        effet = t[f"dcs_m_srv_p_conf_{nom_geste}_texte"]
    else:
        effet = t["dcs_m_srv_p_conf_charger_texte" if tourne else "dcs_m_srv_p_conf_charger_vide"]
    n = instance["joueurs"]
    if (not tourne and instance["mission"] is None) or n is None:
        joueurs = ""
    elif n == 0:
        joueurs = t["dcs_m_srv_p_aucun_joueur"]
    elif n == 1:
        joueurs = t["dcs_m_srv_p_un_joueur"]
    else:
        joueurs = agent_discord._remplir(t["dcs_m_srv_p_n_joueurs"], n=str(n))
    # Le nom en gras : une instance nommée « # Alpha » ou « - x » ne devient ni un titre ni une liste.
    nom = _titre(monde, geste.serveur_id, instance["nom"])
    lignes = [f"**{question}**", " ".join(p for p in (nom + ".", effet, joueurs) if p)]

    ident = f"{geste.serveur_id}:{geste.instance}"
    pose = (f"{PREFIXE}o{_CODES[geste.type]}:{ident}:{geste.vue}:{geste.depuis_ms}:{geste.mission}:")
    retour = _bouton(t["dcs_m_retour"], f"{PREFIXE}p:{ident}")
    if _demande_un_preavis(geste.type, instance):
        lignes.append(t["dcs_m_srv_p_preavis"] + (" :" if langue_ == "fr" else ":"))
        boutons = [
            _bouton(agent_discord._remplir(t["dcs_statut_minutes"], m="1"), pose + "60", _BLEU),
            _bouton(agent_discord._remplir(t["dcs_statut_minutes"], m="5"), pose + "300", _GRIS),
            _bouton(t["dcs_m_srv_p_sans_preavis"], pose + "0", _ROUGE),
            retour,
        ]
    else:
        libelle = t["dcs_m_agent_ordre_mission_" + nom_geste]
        boutons = [_bouton(libelle, pose, _ROUGE if tourne else _BLEU), retour]
    return _Vue("\n".join(lignes), [_rangee(*boutons)])


async def _consigner(db: AsyncSession, user_id: str, serveur, type_: str, *precisions: str | None) -> None:
    """Le journal, avec l'objet du Centre ; il ne s'écrit que si un profil existe, comme pour `/rr-agent`."""
    if await db.get(Profile, int(user_id)) is not None:
        objet = await agent_missions.objet_de_l_ordre(db, serveur, type_, *precisions)
        journal.consigner(db, {"id": user_id}, "agent.ordre.pose", objet=objet, toujours=True)


async def _relire_apres_commit(
    db: AsyncSession, t: dict, langue_: str, jeton_interaction, serveur_id: int, empreinte: str, ligne: str,
    ordre_id: str | None,
) -> _Vue:
    """Le panneau relu après un commit. L'ordre est parti : une relecture qui échoue se journalise, et la réponse dit
    `ligne` avec « Actualiser » seul ; `ordre_id`, l'ordre encore actif, est suivi."""
    try:
        return await _a_nouveau(db, t, langue_, serveur_id, empreinte)
    except Exception:
        await _journaliser(db, jeton_interaction)
        actualiser = _bouton(t["dcs_m_actualiser"], f"{PREFIXE}p:{serveur_id}:{empreinte}")
        return _Vue(ligne, [_rangee(actualiser)], ordre=ordre_id, sans_tete=ligne)


async def _poser(
    db: AsyncSession, t: dict, langue_: str, member: dict, user: dict, geste: _Geste, jeton_interaction
) -> _Vue:
    """La pose, comme `post_agent_ordre` : verrou, vérifications, `poser`, journal, commit, signal."""
    await agent_mod.verrouiller_emission(db)
    monde = await _lire(db)
    trouve = monde.trouver(geste.serveur_id, geste.instance)
    if trouve is None:
        await db.rollback()
        return _inconnue(t)
    instance = trouve[1]
    demande = _demande_un_preavis(geste.type, instance)
    if demande and not geste.preavis and not geste.changee(instance):
        # Des joueurs sont arrivés depuis la confirmation : le choix du préavis se présente, rien ne se pose.
        await db.rollback()
        return await _confirmer(db, t, langue_, geste)
    # Comme le Centre : sans joueur connecté, ou sans mission qui tourne, aucun préavis.
    preavis_s = int(geste.preavis or 0) if demande else 0
    try:
        colonnes = await _preparer(db, langue_, monde, geste, instance, preavis_s)
    except HTTPException as exc:
        return await _refus(db, t, langue_, geste.serveur_id, geste.instance, exc.detail)

    cible = next(s for s in monde.serveurs if s.id == geste.serveur_id)
    user_id = str(user["id"])
    ordre = await agent_ordres.poser(
        db, geste.type, serveur_id=cible.id, par_id=user_id, par_nom=agent_discord._nom(member, user),
        source="discord", **colonnes,
    )
    await _consigner(db, user_id, cible, geste.type, colonnes["instance_nom"], colonnes["mission_nom"])
    ordre_id = ordre.id
    ligne = agent_discord._remplir(t["dcs_m_attente"], ordre=_nom_ordre(t, geste.type, colonnes["mission_nom"]))
    await db.commit()
    agent_ordres.signaler()
    return await _relire_apres_commit(
        db, t, langue_, jeton_interaction, geste.serveur_id, geste.instance, ligne, ordre_id
    )


async def _a_nouveau(db: AsyncSession, t: dict, langue_: str, serveur_id: int, empreinte: str) -> _Vue:
    """Le panneau relu (ou la vue de son ordre actif)."""
    monde = await _lire(db)
    trouve = monde.trouver(serveur_id, empreinte)
    return _inconnue(t) if trouve is None else await _panneau(db, t, langue_, monde, *trouve)


async def _annuler(
    db: AsyncSession, t: dict, langue_: str, member: dict, user: dict, serveur_id: int, empreinte: str, ordre_id: str,
    jeton_interaction,
) -> _Vue:
    """L'annulation de l'ordre que la personne a vu, comme `post_agent_ordre`."""
    await agent_mod.verrouiller_emission(db)
    monde = await _lire(db)
    trouve = monde.trouver(serveur_id, empreinte)
    if trouve is None:
        await db.rollback()
        return _inconnue(t)
    cle = trouve[1]["cle"]
    cible = next(s for s in monde.serveurs if s.id == serveur_id)
    jeton = await agent_mod.jeton_actif(db, serveur_id)
    try:
        vise, colonnes = await agent_missions.annuler(db, serveur_id, jeton, ordre_id, monde.maintenant)
        if vise.instance != cle:
            raise HTTPException(status_code=404, detail="Ordre inconnu.")
    except HTTPException as exc:
        return await _refus(db, t, langue_, serveur_id, empreinte, exc.detail)

    user_id = str(user["id"])
    if colonnes is None:      # annulé par l'App seule : rien à poser
        verdict = agent_discord._remplir(t["dcs_m_annule"], ordre=_nom_ordre(t, vise.type, vise.mission_nom))
        vue = _vue_resultat(t, _titre(monde, serveur_id, vise.instance_nom or cle), serveur_id, empreinte, verdict)
        await _consigner(db, user_id, cible, agent_ordres.TYPE_ANNULER, vise.instance_nom)
        await db.commit()
        agent_ordres.signaler_rendu()     # après le commit, comme un résultat rendu
        return vue
    await agent_ordres.poser(
        db, agent_ordres.TYPE_ANNULER, serveur_id=serveur_id, par_id=user_id,
        par_nom=agent_discord._nom(member, user), source="discord", **colonnes,
    )
    await _consigner(
        db, user_id, cible, agent_ordres.TYPE_ANNULER, colonnes.get("instance_nom"), colonnes.get("mission_nom")
    )
    vise_id = vise.id
    await db.commit()
    agent_ordres.signaler()
    ligne = t["dcs_m_srv_p_annulation"] + "."
    return await _relire_apres_commit(db, t, langue_, jeton_interaction, serveur_id, empreinte, ligne, vise_id)


def _vue_resultat(t: dict, titre: str, serveur_id: int, empreinte: str, verdict: str) -> _Vue:
    bouton = _bouton(t["dcs_m_retour_panneau"], f"{PREFIXE}p:{serveur_id}:{empreinte}")
    return _Vue(f"{titre}\n{verdict}", [_rangee(bouton)])


# --- Le décodage d'un clic --------------------------------------------------------------------------------------------------

_SERVEUR = r"(?P<serveur>[0-9]{1,19})"
_INSTANCE = r"(?P<instance>[0-9a-f]{12})"
_VUE = _SERVEUR + ":" + _INSTANCE + r":(?P<vue>(?:[0-9a-f]{12})?):(?P<depuis>(?:-?[0-9]{1,15})?)"
_FORMES = tuple(re.compile(re.escape(PREFIXE) + forme) for forme in (
    r"(?P<action>l)",
    r"(?P<action>i)[0-4]",
    r"(?P<action>p):" + _SERVEUR + ":" + _INSTANCE,
    r"(?P<action>g)(?P<code>pa|re|rl|ar):" + _VUE,
    r"(?P<action>m)[0-3]:" + _VUE,
    r"(?P<action>o)(?P<code>ch|rl|ar):" + _VUE + r":(?P<mission>(?:[0-9a-f]{12})?):(?P<preavis>(?:0|60|300)?)",
    r"(?P<action>x):" + _SERVEUR + ":" + _INSTANCE + r":(?P<ordre>[A-Za-z0-9-]{1,64})",
))
_CHOIX_INSTANCE = re.compile(_SERVEUR + ":" + _INSTANCE)
_CHOIX_MISSION = re.compile(r"[0-9a-f]{12}")


def _decoder(data) -> dict | None:
    """Le `custom_id` (et la valeur choisie d'un menu) : `{"action", …}`, ou `None` s'il est mal formé."""
    if not isinstance(data, dict):
        return None
    custom_id = data.get("custom_id")
    if not isinstance(custom_id, str):
        return None
    trouve = next((m for m in (forme.fullmatch(custom_id) for forme in _FORMES) if m), None)
    if trouve is None:
        return None
    lu = trouve.groupdict()
    valeurs = data.get("values")
    choisie = valeurs[0] if isinstance(valeurs, list) and len(valeurs) == 1 and isinstance(valeurs[0], str) else ""
    if lu["action"] == "i":      # choisir une instance : son panneau
        choix = _CHOIX_INSTANCE.fullmatch(choisie)
        if choix is None:
            return None
        lu = {"action": "p", **choix.groupdict()}
    elif lu["action"] == "m":    # choisir la mission à charger
        if _CHOIX_MISSION.fullmatch(choisie) is None:
            return None
        lu |= {"code": "ch", "mission": choisie}
    if "serveur" in lu:
        lu["serveur"] = int(lu["serveur"])
    if "depuis" in lu:
        lu["depuis_ms"] = lu["depuis"]
        try:
            lu["depuis"] = _EPOQUE + int(lu["depuis"]) * _MILLI if lu["depuis"] else None
        except OverflowError:
            return None
    if lu.get("code") == "ch" and not lu.get("mission"):
        return None
    return lu


async def _traiter_clic(db: AsyncSession, body: dict, t: dict, langue_: str) -> _Vue:
    member = body.get("member")
    user = (member.get("user") if isinstance(member, dict) else None) or {}
    if not await _peut(db, member, user):      # le droit d'abord
        return _Vue(t["dcs_refus_droit"])
    lu = _decoder(body.get("data"))
    if lu is None or lu.get("serveur", 0) >= 2 ** 63:
        return _inconnue(t)
    action = lu["action"]
    if action == "l":
        return await _accueil(db, t, langue_, await _lire(db))
    if action == "p":
        return await _a_nouveau(db, t, langue_, lu["serveur"], lu["instance"])
    if action == "x":
        return await _annuler(
            db, t, langue_, member, user, lu["serveur"], lu["instance"], lu["ordre"], body.get("token")
        )
    geste = _Geste(
        type=_GESTES[lu["code"]], serveur_id=lu["serveur"], instance=lu["instance"], vue=lu["vue"],
        depuis_ms=lu["depuis_ms"], depuis=lu["depuis"], mission=lu.get("mission") or "", preavis=lu.get("preavis") or "",
    )
    if action == "o" or (action == "g" and geste.type not in _A_CONFIRMER):
        return await _poser(db, t, langue_, member, user, geste, body.get("token"))
    return await _confirmer(db, t, langue_, geste)


# --- Les deux entrées -------------------------------------------------------------------------------------------------------


async def _journaliser(db: AsyncSession, jeton) -> None:
    """L'exception en cours, au journal sans le jeton d'interaction ; la transaction annulée."""
    trace = traceback.format_exc()
    if isinstance(jeton, str) and jeton:
        trace = trace.replace(jeton, "***")
    logger.error("Commande /rr-agent missions : erreur imprévue\n%s", trace)
    try:
        await db.rollback()
    except Exception as exc:
        logger.error("Commande /rr-agent missions : annulation de la transaction impossible (%s).", type(exc).__name__)


async def _erreur(db: AsyncSession, body: dict, t: dict) -> dict:
    """Une exception imprévue avant tout commit : journalisée, puis l'éphémère neuf."""
    await _journaliser(db, body.get("token"))
    return _reponse(4, _Vue(t["dcs_erreur"]))


def _arreter_le_suivi(message_id: str | None) -> None:
    """Annule le suivi de ce message, s'il y en a un : son attente, une limite de débit comprise, s'arrête là."""
    tache = _SUIVIS.pop(message_id, None)
    if tache is not None:
        tache.cancel()


def _oublier(message_id: str, tache: asyncio.Task) -> None:
    """Un suivi fini quitte la mémoire."""
    if _SUIVIS.get(message_id) is tache:
        del _SUIVIS[message_id]


async def commande(db: AsyncSession, body: dict) -> dict:
    """`/rr-agent missions` : un message neuf, sans suivi. Ne lève jamais."""
    langue_ = langue.langue_discord(body.get("locale"))
    t = langue.textes(langue_)
    try:
        member = body.get("member")
        user = (member.get("user") if isinstance(member, dict) else None) or {}
        if not await _peut(db, member, user):
            return _reponse(4, _Vue(t["dcs_refus_droit"]))
        return _reponse(4, await _accueil(db, t, langue_, await _lire(db)))
    except Exception:
        return await _erreur(db, body, t)


async def clic(db: AsyncSession, body: dict) -> dict:
    """Un clic sur le panneau (`custom_id` en `rra:`) : modifie le message, et suit l'ordre actif qu'il montre. Ne lève
    jamais. Tout clic annule, dès son arrivée, le suivi d'avant sur ce message."""
    langue_ = langue.langue_discord(body.get("locale"))
    t = langue.textes(langue_)
    try:
        message = body.get("message")
        message_id = str(message["id"]) if isinstance(message, dict) and message.get("id") else None
        _arreter_le_suivi(message_id)
        vue = await _traiter_clic(db, body, t, langue_)
        _arreter_le_suivi(message_id)      # un autre clic a pu en lancer un entre-temps
        jeton = body.get("token")
        if vue.ordre is not None and message_id is not None and isinstance(jeton, str) and jeton:
            base = _Vue(vue.sans_tete, vue.composants)
            tache = taches.lancer(suivre(vue.ordre, jeton, langue_, base, agent_ordres._maintenant()))
            _SUIVIS[message_id] = tache
            tache.add_done_callback(functools.partial(_oublier, message_id))
        return _reponse(7, vue)
    except Exception:
        return await _erreur(db, body, t)


# --- Le suivi -----------------------------------------------------------------------------------------------------------------


def _verdict(t: dict, ordre: AgentOrdre, maintenant: datetime) -> str | None:
    """Le verdict d'un ordre fini, ou `None` tant qu'il est actif (`etat_affiche`, préavis compris)."""
    etat = agent_ordres.etat_affiche(ordre, maintenant)
    nom = _nom_ordre(t, ordre.type, ordre.mission_nom)
    if etat == "refuse" and _norme(ordre.detail or "") == "annulé":
        cle = "dcs_m_annule"
    else:
        cle = {"fait": "dcs_fait", "refuse": "dcs_refuse", "echec": "dcs_echec", "expire": "dcs_m_expire",
               "sans_reponse": "dcs_sans_reponse"}.get(etat)
    if cle is None:
        return None
    return agent_discord._remplir(t[cle], resultat=_detail(t, ordre.detail), ordre=nom)


async def _ou_en_est(db: AsyncSession, t: dict, ordre_id: str, fini: bool) -> tuple[_Vue, bool] | None:
    """Ce que le message doit montrer de cet ordre, et « c'est fini » ; `None` quand la file ne le garde plus. `fini` : le
    jeton de Discord touche à sa fin."""
    ordre = await db.get(AgentOrdre, ordre_id)
    if ordre is None:
        return None
    monde = await _lire(db)
    empreinte = _empreinte(ordre.instance)
    trouve = monde.trouver(ordre.serveur_id, empreinte)
    instance = trouve[1] if trouve else None
    titre = _titre(monde, ordre.serveur_id, instance["nom"] if instance else ordre.instance_nom or ordre.instance)
    verdict = _verdict(t, ordre, monde.maintenant)
    if verdict is not None:
        return _vue_resultat(t, titre, ordre.serveur_id, empreinte, verdict), True
    if fini:
        texte = agent_discord._remplir(t["dcs_sans_resultat"], ordre=_nom_ordre(t, ordre.type, ordre.mission_nom))
        bouton = _bouton(t["dcs_m_actualiser"], f"{PREFIXE}p:{ordre.serveur_id}:{empreinte}")
        return _Vue(f"{titre}\n{texte}", [_rangee(bouton)]), True
    vue = await _vue_ordre(db, t, monde, ordre, ordre.serveur_id, instance)
    return _Vue(vue.contenu, vue.composants), False


async def suivre(ordre_id: str, jeton: str, langue_: str, base: _Vue, debut: datetime) -> None:
    """Le suivi d'un ordre : modifie le message à chaque étape neuve puis au résultat, jusqu'à `SUIVI_MAX` après le clic.
    Une vue ne se tient pour écrite, et le suivi ne finit, que si Discord l'a acceptée ; sinon il relit et réessaie
    (`SUIVI_ESSAIS` échecs de suite au plus ; après `SUIVI_MAX`, un seul essai). Un autre clic sur le message annule la
    tâche (`clic`). Ne lève jamais."""
    try:
        t = langue.textes(langue_)
        dernier = (base.contenu, base.composants)
        echecs = 0
        while True:
            depuis = agent_ordres.generation_rendu()
            ecoule = agent_ordres._maintenant() - debut
            tard = ecoule >= agent_discord.SUIVI_MAX
            async with AsyncSessionLocal() as db:      # une session neuve, fermée avant l'attente
                lu = await _ou_en_est(db, t, ordre_id, tard)
            if lu is None:
                return
            vue, fini = lu
            if (vue.contenu, vue.composants) == dernier:
                echecs = 0
            elif asyncio.current_task().cancelling():      # juste avant d'écrire
                return
            elif await agent_discord._modifier_la_reponse(jeton, vue.contenu, True, vue.composants):
                dernier, echecs = (vue.contenu, vue.composants), 0
            else:
                echecs += 1
                if tard or echecs >= SUIVI_ESSAIS:
                    logger.warning(
                        "Commande /rr-agent missions : suivi abandonné, message non modifié (essais : %d).", echecs
                    )
                    return
            if fini and not echecs:
                return
            pause = min(SUIVI_ATTENTE, (agent_discord.SUIVI_MAX - ecoule).total_seconds())
            if echecs:      # au moins `SUIVI_ENTRE_ESSAIS` avant l'essai suivant, même si un réveil arrive
                await asyncio.sleep(SUIVI_ENTRE_ESSAIS)
                pause -= SUIVI_ENTRE_ESSAIS
            await agent_ordres.attendre_rendu(pause, depuis)
    except Exception as exc:
        logger.warning("Commande /rr-agent missions : suivi interrompu (%s).", type(exc).__name__)
