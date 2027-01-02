"""Lot « /dcs et « Piloter l'agent » » (`rr-v1.3.0+61`, `rr-ordres-agent`) -- la commande Discord `/rr-agent`, qui pose à l'agent du
serveur DCS les mêmes ordres que des boutons de l'onglet Serveur DCS du Centre : `rrlog`, `agent-maj`.
(Lot `rr-v1.3.0+62` : la commande s'appelait `/dcs`, nom pris par un autre bot du serveur ; ses sous-commandes sont `rrlog`,
`maj`, `version`.)
(Lot « La version de l'agent, instance par instance » : `version` ne pose plus d'ordre ; elle répond aussitôt par la version
du serveur, celle de chaque instance et le passage de l'agent, sans verrou, écriture ni suivi.)

Une interaction `/rr-agent` arrive à `POST /discord/interactions` (signature déjà vérifiée) ; `traiter` la prend et ne lève jamais.
La réponse est immédiate et éphémère (visible du seul demandeur) ; le suivi la modifie ensuite, au résultat de l'agent.
(Lot « L'état du serveur DCS », `rr-v2.0.1+1` : une quatrième sous-commande, `statut`, la première déclarée, répond par le
dernier état reçu des instances ; elle ne pose aucun ordre, n'a aucun suivi et est ouverte à qui a accès à l'application.)
(Lot « Plusieurs serveurs DCS : Discord » : à partir de deux serveurs, les ordres portent l'option `serveur`, complétée à la
frappe (interaction de type 4, `completer`), le serveur se nomme dans les réponses, et `statut` en fait un bloc chacun.)
(Lot « Piloter les missions depuis Discord » : `missions`, déclarée après `statut`, ouvre le panneau de
`app.agent_discord_missions`, qui porte aussi ses clics et leur suivi.)

Le jeton d'interaction ne vit qu'en mémoire : il passe de `traiter` à `suivre`, jamais en base, jamais au journal ni dans un
log (le chemin du webhook est masqué par `discord_rsvp._masquer` dans les logs de `_bot_request`).
"""
from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta, timezone

from sqlalchemy.ext.asyncio import AsyncSession

from app import agent as agent_mod
from app import agent_etat, agent_machine, agent_ordres, agent_versions, langue, taches
from app.auth import _app_access_role_ids
from app.capabilities import AGENT_PILOT, has_capability
from app.command import journal
from app.config import settings
from app.db import AsyncSessionLocal
from app.models import AgentOrdre, AgentServeur, Profile

logger = logging.getLogger(__name__)

# Le bit ADMINISTRATOR des permissions d'un membre (`member.permissions`, un entier en texte).
_ADMINISTRATOR = 1 << 3

# Le suivi : tant que le jeton d'interaction vit (15 min), on s'arrête à 14 ; l'attente se fait par tranches de 30 s.
SUIVI_MAX = timedelta(minutes=14)
SUIVI_ATTENTE = 30

# Un résultat rendu : `fait`, `refuse`, `echec` (`agent_ordres.STATUTS_RENDUS`).
_CODES_MAJ = ("a-jour", "disponible", "installee", "manuelle", "echec")


# Lot `rr-v1.3.0+62` : la table unique sous-commande Discord -> type d'ordre (`agent_ordres.TYPES`, le contrat avec l'agent, ne
# change pas). L'ordre de la table est celui des sous-commandes déclarées.
NOM_COMMANDE = "rr-agent"
SOUS_COMMANDES = {"rrlog": "rrlog", "maj": "agent-maj"}
# Lot « La version de l'agent, instance par instance » : `version` lit et répond, sans ordre ; déclarée après les ordres.
SOUS_VERSION = "version"
# Lot « L'état du serveur DCS » : `statut` ne pose aucun ordre, elle n'est pas dans la table.
SOUS_STATUT = "statut"
# Lot « Piloter les missions depuis Discord » : `missions` ouvre un panneau (`agent_discord_missions`), sans option.
SOUS_MISSIONS = "missions"
# Lot « Plusieurs serveurs DCS : Discord » : le nom de l'option des ordres ; la limite de choix que Discord accepte.
OPTION_SERVEUR = "serveur"
CHOIX_MAX = 25
# La longueur d'un message Discord, au plus ; les caractères du Markdown de Discord, échappés dans un nom.
MESSAGE_MAX = 2000
_MARKDOWN = re.compile(r"([\\*_~|>`\[\]])")
# L'état d'une instance, celui d'un serveur : le texte de `dcs_statut_*`.
_ETATS_INSTANCE = {etat: "dcs_statut_" + etat.replace("-", "_") for etat in agent_etat.ETATS}


def _cle_ordre(type_: str) -> str:
    return "dcs_" + type_.replace("-", "_")


def commande_dcs(plusieurs: bool = False) -> dict:
    """La définition de la commande, telle que Discord la reçoit : `/rr-agent` et ses cinq sous-commandes (`statut`
    d'abord, puis `missions`), décrites en anglais (par défaut) et en français (localisation).
    Lot « Plusieurs serveurs DCS : Discord » : `plusieurs` (deux serveurs au moins) ajoute à chaque ordre et à `version`,
    jamais à `statut` ni à `missions`, l'option obligatoire `serveur`, complétée à la frappe."""
    en, fr = langue.TEXTES["en"], langue.TEXTES["fr"]
    sous_commandes = []
    sans_option = [(SOUS_STATUT, "dcs_statut_desc"), (SOUS_MISSIONS, "dcs_m_desc")]
    ordres = [(sous, _cle_ordre(type_)) for sous, type_ in SOUS_COMMANDES.items()]
    for sous, cle in sans_option + ordres + [(SOUS_VERSION, "dcs_agent_version")]:
        definition = {
            "type": 1,
            "name": sous,
            "description": en[cle],
            "description_localizations": {"fr": fr[cle]},
        }
        if plusieurs and sous not in (SOUS_STATUT, SOUS_MISSIONS):
            definition["options"] = [{
                "type": 3,
                "name": OPTION_SERVEUR,
                "description": en["dcs_serveur_desc"],
                "description_localizations": {"fr": fr["dcs_serveur_desc"]},
                "required": True,
                "autocomplete": True,
            }]
        sous_commandes.append(definition)
    return {
        "name": NOM_COMMANDE,
        "type": 1,
        "description": en["dcs_desc"],
        "description_localizations": {"fr": fr["dcs_desc"]},
        "options": sous_commandes,
    }


def _ephemere(contenu: str) -> dict:
    """Une réponse éphémère (type 4, flags 64) -- jamais d'« interaction failed » côté Discord."""
    return {"type": 4, "data": {"flags": 64, "content": contenu}}


def _remplir(modele: str, **valeurs: str) -> str:
    """Remplit les `{…}` d'un texte ; un `{resultat}` vide ne laisse pas d'espace final."""
    for cle, valeur in valeurs.items():
        modele = modele.replace("{" + cle + "}", valeur)
    return modele.rstrip()


def _etat_maj(t: dict, code: str | None) -> str:
    """`{état}` : le code de mise à jour traduit par `dcs_maj_<etat>` ; un autre texte, tel quel."""
    if not code:
        return ""
    return t["dcs_maj_" + code] if code in _CODES_MAJ else code


def _resultat(t: dict, type_: str, detail: str | None) -> str:
    """Ce que l'agent a rendu, affiché : `agent-maj` -> `{état}` ; `rrlog` -> le détail tel quel. Rien d'autre."""
    if type_ == "agent-maj":
        return _etat_maj(t, detail)
    return detail or ""


def _droit(member: dict, user: dict) -> bool:
    """Le premier droit qui se présente, hors la capacité (qui demande la base) : un administrateur de la Ready Room, ou un
    administrateur du serveur Discord (le bit 8 de `member.permissions`)."""
    if str(user.get("id")) in settings.admin_ids_set:
        return True
    # Une chaîne de chiffres seuls (ASCII) : « -1 », « 8 », « 1_0 » ou un chiffre non ASCII ne comptent pas.
    permissions = member.get("permissions")
    if not (isinstance(permissions, str) and permissions.isascii() and permissions.isdigit()):
        return False
    return bool(int(permissions) & _ADMINISTRATOR)


def _nom(member: dict, user: dict) -> str:
    """Le nom que garde l'ordre : le pseudo du serveur, sinon le nom affiché, sinon le nom d'utilisateur."""
    return member.get("nick") or user.get("global_name") or user.get("username") or str(user.get("id"))


# --- `/rr-agent statut` -------------------------------------------------------------------------------------------------
# Lot « L'état du serveur DCS » : la vue d'`agent_etat`, en texte.


def _echappe(texte: str) -> str:
    """Un nom d'instance ou de mission dans le message : sur une ligne, le Markdown de Discord échappé. Aucune mention ne
    part : la réponse porte `allowed_mentions` vide."""
    return _MARKDOWN.sub(r"\\\1", " ".join(texte.splitlines()).strip())


def _duree(t: dict, secondes: int) -> str:
    """Sous 60 min `{m} min` ; sous 24 h `{h} h {mm}` ; au-delà `{j} j` (en anglais `d`). Arrondi en bas."""
    minutes = secondes // 60
    if minutes < 60:
        return _remplir(t["dcs_statut_minutes"], m=str(minutes))
    if minutes < 24 * 60:
        return _remplir(t["dcs_statut_heures"], h=str(minutes // 60), mm=f"{minutes % 60:02d}")
    return _remplir(t["dcs_statut_jours"], j=str(minutes // (24 * 60)))


def _joueurs(t: dict, langue_: str, n: int) -> str:
    """Le singulier : 0 et 1 en français, 1 seul en anglais."""
    singulier = n <= 1 if langue_ == "fr" else n == 1
    return _remplir(t["dcs_statut_joueur" if singulier else "dcs_statut_joueurs"], n=str(n))


def _compte(valeur: int, total: int) -> str:
    """`x / y` ; un « / y » nul ne s'écrit pas."""
    return f"{valeur} / {total}" if total else str(valeur)


def _details_instance(t: dict, langue_: str, i: dict, *, nommer=_echappe, duree: bool = True) -> str:
    """La ligne de détails d'une instance : son état, sa mission, sa durée, ses joueurs, ce qui est connu. Le menu du
    panneau des missions la prend sans durée et sans échappement (`nommer`)."""
    morceaux = [t[_ETATS_INSTANCE[i["etat"]]]]
    if i["mission"]:
        morceaux.append(nommer(i["mission"]))
    if duree and i["duree_s"] is not None:
        morceaux.append(_duree(t, i["duree_s"]))
    if i["joueurs"] is not None:
        morceaux.append(_joueurs(t, langue_, i["joueurs"]))
    return " · ".join(morceaux)


def _lignes_serveur(t: dict, langue_: str, serveur: dict) -> list[tuple[str, bool]]:
    """Les lignes d'un serveur, chacune avec « est une ligne d'instance » : l'état, les comptes, puis les instances."""
    if serveur["etat"] == "non-transmis":
        return [(t["dcs_statut_non_transmis"], False)]
    if serveur["etat"] == "injoignable":
        # `<t:…:f>` : Discord l'affiche dans le fuseau de chacun. Sans la ligne des comptes.
        unix = int(datetime.fromisoformat(serveur["vu_le"]).timestamp())
        lignes = [(_remplir(t["dcs_statut_injoignable"], heure=f"<t:{unix}:f>"), False)]
    else:
        age, c = serveur["age_s"], serveur["comptes"]
        releve = _remplir(t["dcs_statut_releve_s"], n=str(age)) if age < 60 else _remplir(t["dcs_statut_releve_min"], n=str(age // 60))
        lignes = [
            (_remplir(t["dcs_statut_ok"], releve=releve), False),
            (_remplir(
                t["dcs_statut_comptes"], demarrees=_compte(c["demarrees"], c["instances"]),
                missions=_compte(c["missions"], c["demarrees"]), pauses=_compte(c["pauses"], c["missions"]),
                joueurs=str(c["joueurs"]),
            ), False),
        ]
    if not serveur["instances"]:
        lignes.append((t["dcs_statut_aucune"], False))
    for i in serveur["instances"]:
        details = _details_instance(t, langue_, i)
        lignes.append((_remplir(t["dcs_statut_instance"], nom=_echappe(i["nom"]), details=details), True))
    return lignes


def _texte_statut(t: dict, langue_: str, vue: dict) -> str:
    """Le message, `MESSAGE_MAX` caractères au plus : les instances en trop se remplacent par une dernière ligne
    `dcs_statut_reste`, jamais une ligne coupée."""
    if not vue["serveurs"]:
        return t["dcs_statut_sans_jeton"]
    lignes = [ligne for serveur in vue["serveurs"] for ligne in _lignes_serveur(t, langue_, serveur)]
    message = "\n".join(texte for texte, _ in lignes)
    if len(message) <= MESSAGE_MAX:
        return message
    while lignes:
        lignes.pop()
        # Les instances retirées : celles du tout, moins celles qui restent.
        enlevees = sum(len(s["instances"]) for s in vue["serveurs"]) - sum(1 for _, instance in lignes if instance)
        message = "\n".join([texte for texte, _ in lignes] + [_remplir(t["dcs_statut_reste"], n=str(enlevees))])
        if len(message) <= MESSAGE_MAX:
            break
    return message


# Lot « Plusieurs serveurs DCS : Discord » : un bloc par serveur, sous son nom.


def _texte_statut_plusieurs(t: dict, langue_: str, serveurs: list[AgentServeur], vue: dict) -> str:
    """Le message à partir de deux serveurs : un bloc par serveur, ceux sans jeton actif compris, séparés d'une ligne vide.
    `MESSAGE_MAX` caractères au plus, sans couper une ligne : la dernière instance part du bloc qui en montre le plus (à
    égalité, le dernier), et ce bloc dit combien il en tait ; puis, sans instance à retirer, les derniers blocs partent."""
    par_id = {serveur["id"]: serveur for serveur in vue["serveurs"]}
    blocs = []
    for serveur in serveurs:
        lignes = (
            _lignes_serveur(t, langue_, par_id[serveur.id]) if serveur.id in par_id
            else [(t["dcs_statut_sans_jeton"], False)]
        )
        blocs.append({"lignes": [(f"**{_echappe(serveur.nom)}**", False)] + lignes, "enlevees": 0})

    def texte_du_bloc(bloc: dict) -> str:
        lignes = [texte for texte, _ in bloc["lignes"]]
        if bloc["enlevees"]:
            lignes.append(_remplir(t["dcs_statut_reste"], n=str(bloc["enlevees"])))
        return "\n".join(lignes)

    def montrees(bloc: dict) -> int:
        return sum(1 for _, instance in bloc["lignes"] if instance)

    message = "\n\n".join(map(texte_du_bloc, blocs))
    while len(message) > MESSAGE_MAX and any(map(montrees, blocs)):
        bloc = max(reversed(blocs), key=montrees)      # `max` garde le premier rencontré : ici, le dernier bloc
        rang = next(r for r in range(len(bloc["lignes"]) - 1, -1, -1) if bloc["lignes"][r][1])
        del bloc["lignes"][rang]
        bloc["enlevees"] += 1
        message = "\n\n".join(map(texte_du_bloc, blocs))
    gardes = len(blocs)
    while len(message) > MESSAGE_MAX and gardes:
        gardes -= 1
        reste = _remplir(t["dcs_statut_reste"], n=str(len(blocs) - gardes))
        message = "\n\n".join([texte_du_bloc(bloc) for bloc in blocs[:gardes]] + [reste])
    return message


async def _statut(db: AsyncSession, member: dict, user: dict, langue_: str) -> dict:
    """La réponse à `/rr-agent statut` : ouverte à un administrateur, à un rôle qui ouvre l'application et à qui peut déjà
    piloter l'agent. Immédiate, éphémère, sans mention ni suivi ; aucun ordre posé."""
    t = langue.textes(langue_)
    roles = [str(r) for r in member.get("roles", [])]
    if not (
        _droit(member, user)
        or set(roles) & await _app_access_role_ids(db)
        or await has_capability(db, roles, AGENT_PILOT)
    ):
        return _ephemere(t["dcs_statut_refus"])
    vue = await agent_etat.vue(db, agent_ordres._maintenant())
    serveurs = await agent_mod.serveurs(db)
    contenu = (
        _texte_statut_plusieurs(t, langue_, serveurs, vue) if len(serveurs) >= 2 else _texte_statut(t, langue_, vue)
    )
    reponse = _ephemere(contenu)
    reponse["data"]["allowed_mentions"] = {"parse": []}
    return reponse


# --- `/rr-agent version` --------------------------------------------------------------------------------------------------
# Lot « La version de l'agent, instance par instance » : ce que lit aussi le Centre (`agent_versions.lire`), en texte.


def _horodatage(quand: datetime) -> str:
    """`<t:…:f>` : Discord l'affiche dans le fuseau de chacun, aucune conversion ici."""
    return f"<t:{int(_aware(quand).timestamp())}:f>"


def _texte_situation(t: dict, lue: dict, designee: str, detail: str | None) -> str:
    """La situation du serveur en une phrase : les mots du Centre, sauf « à lancer », qui renvoie à la Ready Room."""
    code = lue["situation"]
    if code == "a-lancer":
        cle = "dcs_v_a_lancer"
    else:
        cle = "dcs_v_s_" + code.replace("-", "_")
        if code in ("en-cours", "programmee"):
            cle += "_" + lue["delai"]
        elif code == "manuelle" and not detail:
            cle = "dcs_v_s_assistant"
        elif code == "echec" and detail:
            cle += "_detail"
    return _remplir(t[cle], version=designee, detail=_echappe(detail or ""))


def _lignes_version(t: dict, lue: dict, jeton, designee: str) -> list[tuple[str, bool]]:
    """Les lignes du message, chacune avec « est une ligne d'instance » : le serveur, les instances (ou « requis »), le
    passage de l'agent."""
    annoncee = jeton.annonce_version if jeton.annonce_le is not None else None
    situation = _texte_situation(t, lue, designee, jeton.annonce_detail)
    lignes = [(_remplir(t["dcs_v_serveur"], version=annoncee or "—", etat=situation), False)]
    if lue["instances"] is None:
        lignes.append((t["dcs_v_requis"], False))
    else:
        if lue["instances_vu_le"]:
            vu_le = datetime.fromisoformat(lue["instances_vu_le"])
            lignes.append((_remplir(t["dcs_v_etat_ancien"], heure=_horodatage(vu_le)), False))
        for i in lue["instances"]:
            etat = _remplir(t["dcs_v_i_" + i["code"].replace("-", "_")], version=i["cible"] or "")
            lignes.append((_remplir(t["dcs_v_instance"], nom=_echappe(i["nom"]), version=i["version"] or "—", etat=etat), True))
    passage = lue["passage"]
    if passage == "loin":
        lignes.append((_remplir(t["dcs_v_loin"], heure=_horodatage(jeton.ordres_appel_le)), False))
    else:
        lignes.append((t["dcs_v_p_" + (passage or "jamais")], False))
    return lignes


def _borner_les_instances(t: dict, lignes: list[tuple[str, bool]]) -> str:
    """`MESSAGE_MAX` caractères au plus, sans couper une ligne : les dernières instances partent, remplacées à leur place
    par `dcs_statut_reste` ; le serveur et le passage de l'agent restent."""
    gardees, enlevees = list(lignes), 0
    message = "\n".join(texte for texte, _ in gardees)
    while len(message) > MESSAGE_MAX and any(instance for _, instance in gardees):
        rang = max(r for r, (_, instance) in enumerate(gardees) if instance)
        del gardees[rang]
        enlevees += 1
        textes = [texte for texte, _ in gardees]
        textes.insert(rang, _remplir(t["dcs_statut_reste"], n=str(enlevees)))
        message = "\n".join(textes)
    return message


async def _version(db: AsyncSession, serveur: AgentServeur, jeton, nom: str | None, t: dict) -> dict:
    """La réponse à `/rr-agent version`, pour un serveur et son jeton actif : immédiate, éphémère, sans mention ni suivi ;
    rien ne s'écrit. `nom` : le nom du serveur, en tête à partir de deux serveurs."""
    designee = await agent_mod.version_designee(db, serveur.id)
    lue = await agent_versions.lire(db, jeton, designee, agent_ordres._maintenant())
    lignes = _lignes_version(t, lue, jeton, designee.version if designee is not None else "")
    if nom is not None:
        lignes.insert(0, (f"**{_echappe(nom)}**", False))
    reponse = _ephemere(_borner_les_instances(t, lignes))
    reponse["data"]["allowed_mentions"] = {"parse": []}
    return reponse


def _sous_commande(body: dict):
    """Le nom de la sous-commande reçue ; `None` s'il n'y en a pas."""
    data = body.get("data")
    options = data.get("options") if isinstance(data, dict) else None
    return options[0].get("name") if isinstance(options, list) and options and isinstance(options[0], dict) else None


# --- L'option `serveur` -------------------------------------------------------------------------------------------------
# Lot « Plusieurs serveurs DCS : Discord ».


def _option_serveur(body: dict) -> str:
    """Le texte de l'option `serveur` reçue avec la sous-commande, sans espaces de bord ; `""` si elle est absente."""
    data = body.get("data")
    options = data.get("options") if isinstance(data, dict) else None
    sous = options[0] if isinstance(options, list) and options and isinstance(options[0], dict) else {}
    recues = sous.get("options")
    for option in recues if isinstance(recues, list) else []:
        if isinstance(option, dict) and option.get("name") == OPTION_SERVEUR:
            valeur = option.get("value")
            return "" if valeur is None else str(valeur).strip()
    return ""


def _serveur_nomme(serveurs: list[AgentServeur], nom: str) -> AgentServeur | None:
    """Le serveur de ce nom, sans casse ; le nom exact d'abord. `None` s'il n'y en a pas, ou si la casse ne départage pas."""
    trouves = [s for s in serveurs if s.nom.casefold() == nom.casefold()]
    exact = next((s for s in trouves if s.nom == nom), None)
    return exact or (trouves[0] if len(trouves) == 1 else None)


def _choix(noms: list[str]) -> dict:
    """La réponse à la frappe d'une option (type 8)."""
    return {"type": 8, "data": {"choices": [{"name": nom, "value": nom} for nom in noms]}}


async def _completer(db: AsyncSession, body: dict) -> list[str]:
    member = body.get("member")
    if not member:
        return []
    user = member.get("user") or {}
    roles = [str(r) for r in member.get("roles", [])]
    if not (_droit(member, user) or await has_capability(db, roles, AGENT_PILOT)):
        return []
    tape = _option_serveur(body).casefold()
    return [s.nom for s in await agent_mod.serveurs(db) if tape in s.nom.casefold()][:CHOIX_MAX]


async def completer(db: AsyncSession, body: dict) -> dict:
    """La frappe de l'option `serveur` (type 4) : les noms des serveurs, à qui peut poser un ordre. Lecture seule, sans
    verrou ni commit. Ne lève jamais : une exception se journalise (sans le jeton d'interaction), annule la transaction
    et rend une liste vide."""
    try:
        return _choix(await _completer(db, body))
    except Exception:
        logger.exception("Commande /rr-agent : complétion impossible")
        try:
            await db.rollback()
        except Exception:
            logger.exception("Commande /rr-agent : annulation de la transaction impossible")
        return _choix([])


def _libelle(t: dict, type_: str, nom: str | None) -> str:
    """`{ordre}` : le texte de l'ordre ; à partir de deux serveurs (`nom`), suivi du nom du serveur."""
    ordre = t[_cle_ordre(type_)]
    return ordre if nom is None else f"{ordre} · {_echappe(nom)}"


async def _traiter(db: AsyncSession, body: dict) -> dict:
    langue_ = langue.langue_discord(body.get("locale"))
    t = langue.textes(langue_)

    member = body.get("member")
    sous = _sous_commande(body)
    if sous == SOUS_MISSIONS:      # le panneau : son droit, ses réponses et ses erreurs sont à lui
        from app import agent_discord_missions      # local : ce module-là lit celui-ci
        return await agent_discord_missions.commande(db, body)
    type_ = SOUS_COMMANDES.get(sous) if isinstance(sous, str) else None
    if not member or (type_ is None and sous not in (SOUS_STATUT, SOUS_VERSION)):
        # Message privé (la commande ne vaut que dans le serveur) ou sous-commande inconnue.
        return _ephemere(t["dcs_refus_droit"])

    user = member.get("user") or {}
    if sous == SOUS_STATUT:   # avant le droit de piloter : aucun ordre, une autre porte
        return await _statut(db, member, user, langue_)
    user_id = str(user["id"])
    roles = [str(r) for r in member.get("roles", [])]
    if not (_droit(member, user) or await has_capability(db, roles, AGENT_PILOT)):
        return _ephemere(t["dcs_refus_droit"])

    # Lot « Plusieurs serveurs DCS » : le serveur visé se lit sous le verrou des gestes sur les serveurs (aucun ordre ne
    # naît sur un serveur qu'on retire). Lot « Plusieurs serveurs DCS : Discord » : un nom reçu désigne ce serveur ou rien,
    # même quand il n'en reste qu'un ; sans nom, à partir de deux, rien ne se pose.
    # Lot « La version de l'agent, instance par instance » : `version` choisit son serveur comme un ordre, mais ne fait que
    # lire : ni verrou, ni écriture.
    lecture = sous == SOUS_VERSION
    sans_jeton = t["dcs_statut_sans_jeton" if lecture else "dcs_sans_jeton"]
    if not lecture:
        await agent_mod.verrouiller_emission(db)
    serveurs = await agent_mod.serveurs(db)
    if not serveurs:
        return _ephemere(sans_jeton)
    voulu = _option_serveur(body)
    # Lot « Plusieurs serveurs DCS : l'écran » : un ordre sans l'option à deux serveurs ou plus, ou avec à un seul, dit que
    # la commande déclarée est périmée (Discord avait refusé) : elle se redéclare, en tâche de fond.
    if bool(voulu) == (len(serveurs) == 1):
        from app import connexion_secours      # local : `connexion_secours` lit ce module à la déclaration
        connexion_secours.lancer_redeclaration_agent()
    if voulu:
        cible = _serveur_nomme(serveurs, voulu)
        if cible is None:
            return _ephemere(t["dcs_serveur_inconnu"])
    elif len(serveurs) > 1:
        return _ephemere(t["dcs_serveur_a_preciser"])
    else:
        cible = serveurs[0]
    jeton_actif = await agent_mod.jeton_actif(db, cible.id)
    if jeton_actif is None:
        return _ephemere(sans_jeton)
    # Le nom est celui de la pose : le suivi le garde, même si le serveur est renommé ou retiré ensuite.
    nom = cible.nom if len(serveurs) > 1 else None
    if lecture:
        return await _version(db, cible, jeton_actif, nom, t)
    # Lot « rr-v2.0.1+48 » : aucun ordre pendant un arrêt de la machine.
    if await agent_machine.arret_en_cours(db, cible.id, agent_ordres._maintenant()) is not None:
        return _ephemere(t["dcs_m_srv_p_machine_en_cours"] + ".")

    # Poser l'ordre ; le journal ne s'écrit que si un profil existe (`command_journal.par_id` référence `profiles`) : sans
    # profil, la trace reste dans la ligne de l'ordre (`par_id`, `par_nom`, `source='discord'`). Aucun profil n'est créé.
    ordre = await agent_ordres.poser(
        db, type_, serveur_id=cible.id, par_id=user_id, par_nom=_nom(member, user), source="discord"
    )
    if await db.get(Profile, int(user_id)) is not None:
        objet = await agent_mod.objet_du_geste(db, cible, type_)
        journal.consigner(db, {"id": user_id}, "agent.ordre.pose", objet=objet, toujours=True)
    ordre_id = ordre.id
    await db.commit()
    agent_ordres.signaler()

    # Le suivi se lance avant de répondre ; le jeton d'interaction ne va nulle part ailleurs qu'à cette tâche.
    jeton_interaction = body.get("token")
    if isinstance(jeton_interaction, str) and jeton_interaction:
        taches.lancer(suivre(ordre_id, type_, jeton_interaction, langue_, nom))

    reponse = _ephemere(_remplir(t["dcs_pose"], ordre=_libelle(t, type_, nom)))
    if nom is not None:     # un nom de serveur dans le message : aucune mention ne part
        reponse["data"]["allowed_mentions"] = {"parse": []}
    return reponse


def _aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


async def traiter(db: AsyncSession, body: dict) -> dict:
    """Traite une interaction `/rr-agent` (type 2) pour `discord_interactions` : ne lève jamais -- toute exception imprévue se
    journalise (sans le jeton d'interaction), annule la transaction et rend l'éphémère `dcs_erreur` -- `dcs_statut_erreur`
    pour `statut` et `version`, qui ne posent aucun ordre."""
    try:
        return await _traiter(db, body)
    except Exception:
        logger.exception("Commande /rr-agent : erreur imprévue")
        try:
            await db.rollback()
        except Exception:
            logger.exception("Commande /rr-agent : annulation de la transaction impossible")
        cle = "dcs_statut_erreur" if _sous_commande(body) in (SOUS_STATUT, SOUS_VERSION) else "dcs_erreur"
        return _ephemere(langue.textes(langue.langue_discord(body.get("locale")))[cle])


# --- Le suivi ------------------------------------------------------------------------------------------------------------


async def _lire_ordre(ordre_id: str):
    """L'ordre, relu dans une session neuve fermée aussitôt (aucune connexion tenue pendant l'attente) : `(etat, remis_le,
    rendu_le, detail, version)`, ou `None` quand la file ne le garde plus."""
    async with AsyncSessionLocal() as db:
        ordre = await db.get(AgentOrdre, ordre_id)
        if ordre is None:
            return None
        return (ordre.etat, ordre.remis_le, ordre.rendu_le, ordre.detail, ordre.version)


def _verdict(t: dict, type_: str, ligne, ecoule: timedelta, maintenant: datetime, nom: str | None) -> str | None:
    """Le texte final de la réponse, ou `None` tant que l'ordre est en cours."""
    ordre = _libelle(t, type_, nom)
    etat, remis_le, _rendu_le, detail, _version = ligne
    if etat == "fait":
        return _remplir(t["dcs_fait"], ordre=ordre, resultat=_resultat(t, type_, detail))
    if etat in ("refuse", "echec"):
        return _remplir(t["dcs_" + etat], ordre=ordre, resultat=detail or "")
    if etat == "remis" and remis_le is not None and maintenant - _aware(remis_le) >= agent_ordres.SANS_REPONSE_APRES:
        return _remplir(t["dcs_sans_reponse"], ordre=ordre)
    if ecoule >= SUIVI_MAX:
        # Le jeton d'interaction touche à sa fin : encore `pose`, l'agent n'a pas appelé ; `remis`, il n'a rien rendu.
        return _remplir(t["dcs_sans_resultat" if etat == "remis" else "dcs_non_recupere"], ordre=ordre)
    return None


async def _modifier_la_reponse(jeton: str, contenu: str, sans_mention: bool, composants: list | None = None) -> bool:
    """Modifie la réponse éphémère (`PATCH …/messages/@original`). Un échec se journalise (une ligne, sans le jeton), sans
    nouvel essai, sans lever. L'import de `_bot_request` est local : `discord_rsvp` importe ce module. `composants` : la
    liste complète des composants du message (panneau des missions) ; nul, ils ne se disent pas. Vrai si Discord a accepté
    (2xx), faux sinon : seul le suivi du panneau le lit."""
    from app.discord_rsvp import _bot_request

    corps = {"content": contenu}
    if sans_mention:
        corps["allowed_mentions"] = {"parse": []}
    if composants is not None:
        corps["components"] = composants
    try:
        reponse = await _bot_request(
            "PATCH", f"/webhooks/{settings.DISCORD_CLIENT_ID}/{jeton}/messages/@original",
            json_body=corps,
        )
        if reponse is None:
            logger.warning("Commande /rr-agent : pas de réponse de Discord à la modification du message.")
        elif not 200 <= reponse.status_code < 300:
            logger.warning("Commande /rr-agent : modification du message refusée (%s).", reponse.status_code)
        else:
            return True
    except Exception as exc:
        logger.warning("Commande /rr-agent : modification du message impossible (%s).", type(exc).__name__)
    return False


async def suivre(ordre_id: str, type_: str, jeton: str, langue_: str, nom: str | None = None) -> None:
    """Le suivi d'un ordre posé : jusqu'à `SUIVI_MAX` après la pose, attend un résultat (`attendre_rendu`, par tranches de
    `SUIVI_ATTENTE` secondes), relit l'ordre dans une session neuve, et à la fin modifie la réponse. Ne lève jamais ; la
    tâche s'arrête une fois la réponse modifiée. Un redémarrage de l'App perd le suivi (le message reste « posé »)."""
    try:
        t = langue.textes(langue_)
        debut = agent_ordres._maintenant()
        while True:
            depuis = agent_ordres.generation_rendu()
            ligne = await _lire_ordre(ordre_id)
            if ligne is None:
                return
            maintenant = agent_ordres._maintenant()
            ecoule = maintenant - debut
            texte = _verdict(t, type_, ligne, ecoule, maintenant, nom)
            if texte is not None:
                await _modifier_la_reponse(jeton, texte, nom is not None)
                return
            await agent_ordres.attendre_rendu(min(SUIVI_ATTENTE, (SUIVI_MAX - ecoule).total_seconds()), depuis)
    except Exception as exc:
        logger.warning("Commande /rr-agent : suivi interrompu (%s).", type(exc).__name__)
