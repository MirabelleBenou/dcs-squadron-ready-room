"""Lot « rr-public-pages-bilingues » (v1.0121) : la langue des pages d'avant la connexion
(connexion, accès refusé, lien d'entrée), des réponses de `POST /auth/lien` et de la
commande Discord `/readyroom`.

Une fonction pure choisit la langue (`?lang`, puis le cookie `rr_langue`, puis
`Accept-Language`) ; un seul dictionnaire, par langue, porte les textes. La langue de
l'App une fois connecté (celle du profil) n'en dépend pas.
"""
from __future__ import annotations

LANGUES = ("fr", "en")
COOKIE = "rr_langue"
UN_AN = 365 * 24 * 3600

# Les textes, une langue par entrée. Rien n'est écrit en dur deux fois.
TEXTES: dict[str, dict[str, str]] = {
    "fr": {
        "selecteur": "Langue",
        "login_titre": "Squadron Ready Room — Connexion",
        "login_paragraphe": "Accès réservé aux membres autorisés de l'escadre.",
        "login_bouton": "Se connecter avec Discord",
        "noaccess_titre_page": "Squadron Ready Room — Accès refusé",
        "noaccess_titre": "Accès refusé",
        "noaccess_compte": "Compte Discord utilisé :",
        "noaccess_non_membre": "Ce compte n'est pas membre du serveur Discord de l'escadre.",
        "noaccess_sans_role": "Ce compte n'a aucun rôle qui ouvre la Ready Room.",
        "noaccess_mauvais_compte": "Pas le bon compte ? Déconnecte-toi de Discord dans ce navigateur, sur discord.com, puis réessaie.",
        "noaccess_commande": "Tu peux aussi taper /readyroom dans le serveur Discord de l'escadre : tu recevras un lien d'entrée.",
        "noaccess_fin": "Sinon, contacte le staff.",
        "noaccess_bouton": "Retour",
        "lien_titre_page": "Squadron Ready Room — Lien de connexion",
        "lien_paragraphe": "Lien de connexion de secours. Il ouvre ta session une seule fois.",
        "lien_bouton": "Entrer",
        "lien_incomplet": "Ce lien est incomplet : ouvre-le tel qu'il t'a été remis.",
        "lien_echec": "La connexion n'a pas abouti. Réessaie dans un instant.",
        "auth_415": "Le corps doit être du JSON.",
        "auth_403_origine": "Origine refusée.",
        "auth_400": "Lien invalide.",
        "auth_410": "Ce lien a expiré ou a déjà servi. Demandes-en un nouveau : tape /readyroom dans le serveur Discord de l'escadre, ou adresse-toi au staff.",
        "auth_403_droit": "Ton compte n'a plus accès à la Ready Room — contacte le staff.",
        "cmd_inconnue": "Commande inconnue.",
        "cmd_hors_serveur": "Tape cette commande dans le serveur Discord de l'escadre.",
        "cmd_sans_acces": "Ton compte Discord n'a pas accès à la Ready Room — contacte le staff.",
        "cmd_erreur": "La Ready Room n'a pas pu préparer ton lien. Réessaie dans un instant.",
        "cmd_lien": "Ton lien d'entrée dans la Ready Room : valable 5 minutes, une seule fois. Ne le partage pas.",
        "cmd_bouton": "Entrer dans la Ready Room",
        # Lot « /dcs et « Piloter l'agent » » (rr-v1.3.0+61) : la commande `/rr-agent` (`app/agent_discord.py`).
        "dcs_desc": "Serveur DCS : état, missions, ordres à l'agent",
        "dcs_rrlog": "Envoyer les .rrlog",
        "dcs_agent_maj": "Vérifier les mises à jour",
        "dcs_agent_version": "Lire la version de l'agent",
        "dcs_refus_droit": "Droit « Piloter l'agent » requis.",
        "dcs_sans_jeton": "Aucun jeton actif : envoi impossible.",
        "dcs_serveur_desc": "Serveur DCS visé",
        "dcs_serveur_a_preciser": "Serveur à préciser : option « serveur ».",
        "dcs_serveur_inconnu": "Serveur inconnu.",
        "dcs_pose": "{ordre} : ordre posé, en attente de l'agent.",
        "dcs_version_annoncee": "Dernière version annoncée : {version}, {heure}.",
        "dcs_fait": "{ordre} : fait. {resultat}",
        "dcs_refuse": "{ordre} : refusé. {resultat}",
        "dcs_echec": "{ordre} : échec. {resultat}",
        "dcs_sans_reponse": "{ordre} : sans réponse. Récupéré, aucun résultat sous 10 min.",
        "dcs_sans_resultat": "{ordre} : récupéré, aucun résultat au bout de 14 min.",
        "dcs_non_recupere": "{ordre} : non récupéré sous 14 min. L'agent n'a pas appelé.",
        "dcs_erreur": "Ordre impossible. Réessaie dans un instant.",
        "dcs_maj_a-jour": "À jour",
        "dcs_maj_disponible": "Version disponible",
        "dcs_maj_installee": "Version installée",
        "dcs_maj_manuelle": "Installation manuelle requise",
        "dcs_maj_echec": "Échec de la mise à jour",
        # Lot « L'état du serveur DCS » (rr-v2.0.1+1) : `/rr-agent statut`.
        "dcs_statut_desc": "État du serveur DCS",
        "dcs_statut_refus": "Accès à la Ready Room requis.",
        "dcs_statut_ok": "État serveur : OK · {releve}",
        "dcs_statut_injoignable": "État serveur : injoignable · dernier état reçu {heure}",
        "dcs_statut_releve_s": "relevé il y a {n} s",
        "dcs_statut_releve_min": "relevé il y a {n} min",
        "dcs_statut_comptes": "Instances démarrées : {demarrees} · Missions démarrées : {missions} · Missions en pause : {pauses} · Joueurs : {joueurs}",
        "dcs_statut_instance": "- **{nom}** : {details}",
        "dcs_statut_en_cours": "En cours",
        "dcs_statut_en_pause": "En pause",
        "dcs_statut_mission_arretee": "Mission arrêtée",
        "dcs_statut_dcs_arrete": "DCS arrêté",
        "dcs_statut_inconnu": "État inconnu",
        "dcs_statut_joueur": "{n} joueur",
        "dcs_statut_joueurs": "{n} joueurs",
        "dcs_statut_minutes": "{m} min",
        "dcs_statut_heures": "{h} h {mm}",
        "dcs_statut_jours": "{j} j",
        "dcs_statut_non_transmis": "Aucun état reçu. Requis : agent RRA-V1.9.0 ou plus.",
        "dcs_statut_sans_jeton": "Aucun jeton actif : aucun état reçu.",
        "dcs_statut_aucune": "Aucune instance avec l'agent.",
        "dcs_statut_reste": "… et {n} de plus",
        "dcs_statut_erreur": "État indisponible. Réessaie dans un instant.",
        # Lot « Piloter les missions depuis Discord » : le panneau `/rr-agent missions` (`app/agent_discord_missions.py`).
        "dcs_m_desc": "Piloter les missions du serveur",
        "dcs_m_choisir": "Choisir une instance",
        "dcs_m_charger_menu": "Charger une mission",
        "dcs_m_charger_menu_rangs": "Charger une mission ({a} à {b})",
        "dcs_m_actualiser": "Actualiser",
        "dcs_m_autre": "Autre instance",
        "dcs_m_retour": "Retour",
        "dcs_m_retour_panneau": "Retour au panneau",
        "dcs_m_attente": "{ordre} : en attente de l'agent.",
        "dcs_m_en_cours": "{ordre} : en cours.",
        "dcs_m_etape_preavis": "{ordre} : préavis {m} min.",
        "dcs_m_etape_chargement": "{ordre} : chargement.",
        "dcs_m_annule": "{ordre} : annulé.",
        "dcs_m_expire": "{ordre} : non récupéré sous 2 min. L'agent n'a pas appelé.",
        # Repris mot pour mot du Centre (`app/static/app.js`) : la clé `cc_…` est celle-ci sans `dcs_m_`.
        "dcs_m_agent_ordre_mission_charger": "Charger",
        "dcs_m_agent_ordre_mission_relancer": "Relancer",
        "dcs_m_agent_ordre_mission_pause": "Pause",
        "dcs_m_agent_ordre_mission_reprendre": "Reprendre",
        "dcs_m_agent_ordre_mission_arreter": "Arrêter",
        "dcs_m_agent_ordre_mission_annuler": "Annuler l'ordre",
        "dcs_m_agent_ordre_charger_nom": "Charger « {mission} »",
        "dcs_m_srv_p_non": "Pilotage non autorisé : case décochée dans l'agent.",
        "dcs_m_srv_p_requis": "Commandes de mission : agent RRA-V1.11.0 ou plus requis.",
        "dcs_m_srv_p_injoignable": "Serveur injoignable.",
        "dcs_m_srv_p_pas_prete": "Instance pas prête : attend la prochaine mission.",
        "dcs_m_srv_p_annulation": "Annulation demandée",
        "dcs_m_srv_p_liste_attente": "Liste des missions non reçue.",
        "dcs_m_srv_p_liste_vide": "Aucune mission dans la liste du serveur.",
        "dcs_m_srv_p_liste_coupee": "Les 100 premières missions seulement.",
        "dcs_m_srv_p_conf_charger": "Charger « {mission} » ?",
        "dcs_m_srv_p_conf_charger_texte": "La mission en cours s'arrête.",
        "dcs_m_srv_p_conf_charger_vide": "Le serveur repart sur cette mission.",
        "dcs_m_srv_p_conf_relancer": "Relancer « {mission} » ?",
        "dcs_m_srv_p_conf_relancer_texte": "La mission repart de zéro.",
        "dcs_m_srv_p_conf_arreter": "Arrêter « {mission} » ?",
        "dcs_m_srv_p_conf_arreter_texte": "DCS reste ouvert, sans mission.",
        "dcs_m_srv_p_aucun_joueur": "Aucun joueur connecté.",
        "dcs_m_srv_p_un_joueur": "1 joueur connecté.",
        "dcs_m_srv_p_n_joueurs": "{n} joueurs connectés.",
        "dcs_m_srv_p_preavis": "Préavis en jeu",
        "dcs_m_srv_p_sans_preavis": "Aucun",
        "dcs_m_agent_ordres_sans_jeton": "Aucun jeton actif : envoi impossible.",
        "dcs_m_srv_en_pause": "En pause",
        "dcs_m_srv_mission_arretee": "Mission arrêtée",
        "dcs_m_srv_dcs_arrete": "DCS arrêté",
        "dcs_m_agent_ordre_annule": "Annulé",
        "dcs_m_srv_d_changee": "La mission a changé.",
        "dcs_m_srv_d_introuvable": "Mission introuvable.",
        "dcs_m_srv_d_rien": "Rien à annuler.",
        "dcs_m_srv_d_instance": "Instance inconnue.",
        "dcs_m_srv_d_deja": "Un ordre est déjà en cours sur cette instance.",
        "dcs_m_srv_d_etat": "Impossible dans l'état actuel de l'instance.",
        "dcs_m_srv_d_ordre": "Ordre inconnu.",
        "dcs_m_srv_d_annulation": "Annulation déjà demandée.",
        "dcs_m_srv_d_chargee": "Mission chargée",
        "dcs_m_srv_d_relancee": "Mission relancée",
        "dcs_m_srv_d_reprise": "Mission reprise",
        "dcs_m_srv_d_tard": "Trop tard : à redemander",
        "dcs_m_srv_d_muet": "DCS n'a pas répondu",
        "dcs_m_srv_d_arret": "DCS s'est arrêté",
        "dcs_m_srv_d_charge_refus": "Chargement refusé par DCS",
        "dcs_m_srv_d_charge_long": "Chargement trop long",
        "dcs_m_srv_d_refus": "Refusé sur le serveur",
        "dcs_m_srv_d_absente": "Commande absente de cette version de DCS",
        "dcs_m_srv_d_jeton_remplace": "Jeton remplacé",
        "dcs_m_srv_d_jeton_revoque": "Jeton révoqué",
        # Lot « Piloter les missions : le socle » : le préavis que l'agent affiche en jeu (`app/agent_missions.py`).
        "preavis_charger": "Changement de mission : {mission}.",
        "preavis_relancer": "La mission va redémarrer.",
        "preavis_arreter": "La mission va s'arrêter.",
    },
    "en": {
        "selecteur": "Language",
        "login_titre": "Squadron Ready Room — Sign in",
        "login_paragraphe": "Access restricted to the wing's authorised members.",
        "login_bouton": "Sign in with Discord",
        "noaccess_titre_page": "Squadron Ready Room — Access denied",
        "noaccess_titre": "Access denied",
        "noaccess_compte": "Discord account used:",
        "noaccess_non_membre": "This account is not a member of the wing's Discord server.",
        "noaccess_sans_role": "This account has no role that opens the Ready Room.",
        "noaccess_mauvais_compte": "Wrong account? Sign out of Discord in this browser, on discord.com, then try again.",
        "noaccess_commande": "You can also type /readyroom in the wing's Discord server: you will receive an entry link.",
        "noaccess_fin": "Otherwise, contact the staff.",
        "noaccess_bouton": "Back",
        "lien_titre_page": "Squadron Ready Room — Sign-in link",
        "lien_paragraphe": "Backup sign-in link. It opens your session once only.",
        "lien_bouton": "Enter",
        "lien_incomplet": "This link is incomplete: open it exactly as you received it.",
        "lien_echec": "Sign-in failed. Try again in a moment.",
        "auth_415": "The body must be JSON.",
        "auth_403_origine": "Origin refused.",
        "auth_400": "Invalid link.",
        "auth_410": "This link has expired or has already been used. Ask for a new one: type /readyroom in the wing's Discord server, or ask the staff.",
        "auth_403_droit": "Your account no longer has access to the Ready Room — contact the staff.",
        "cmd_inconnue": "Unknown command.",
        "cmd_hors_serveur": "Type this command in the wing's Discord server.",
        "cmd_sans_acces": "Your Discord account has no access to the Ready Room — contact the staff.",
        "cmd_erreur": "The Ready Room could not prepare your link. Try again in a moment.",
        "cmd_lien": "Your entry link to the Ready Room: valid for 5 minutes, once only. Do not share it.",
        "cmd_bouton": "Enter the Ready Room",
        # Lot « /dcs et « Piloter l'agent » » (rr-v1.3.0+61) : the `/rr-agent` command (`app/agent_discord.py`).
        "dcs_desc": "DCS server: status, missions, agent orders",
        "dcs_rrlog": "Send .rrlog files",
        "dcs_agent_maj": "Check for updates",
        "dcs_agent_version": "Read the agent version",
        "dcs_refus_droit": "\"Agent control\" right required.",
        "dcs_sans_jeton": "No active token: cannot send.",
        "dcs_serveur_desc": "Target DCS server",
        "dcs_serveur_a_preciser": "Server required: “serveur” option.",
        "dcs_serveur_inconnu": "Unknown server.",
        "dcs_pose": "{ordre}: order posted, waiting for the agent.",
        "dcs_version_annoncee": "Last version announced: {version}, {heure}.",
        "dcs_fait": "{ordre}: done. {resultat}",
        "dcs_refuse": "{ordre}: refused. {resultat}",
        "dcs_echec": "{ordre}: failed. {resultat}",
        "dcs_sans_reponse": "{ordre}: no reply. Fetched, no result within 10 min.",
        "dcs_sans_resultat": "{ordre}: fetched, no result after 14 min.",
        "dcs_non_recupere": "{ordre}: not fetched within 14 min. The agent did not call.",
        "dcs_erreur": "Order failed to post. Try again in a moment.",
        "dcs_maj_a-jour": "Up to date",
        "dcs_maj_disponible": "Update available",
        "dcs_maj_installee": "Update installed",
        "dcs_maj_manuelle": "Manual install required",
        "dcs_maj_echec": "Update failed",
        # Lot « L'état du serveur DCS » (rr-v2.0.1+1) : `/rr-agent statut`.
        "dcs_statut_desc": "DCS server status",
        "dcs_statut_refus": "Ready Room access required.",
        "dcs_statut_ok": "Server status: OK · {releve}",
        "dcs_statut_injoignable": "Server status: unreachable · last status received {heure}",
        "dcs_statut_releve_s": "read {n} s ago",
        "dcs_statut_releve_min": "read {n} min ago",
        "dcs_statut_comptes": "Instances running: {demarrees} · Missions running: {missions} · Missions paused: {pauses} · Players: {joueurs}",
        "dcs_statut_instance": "- **{nom}**: {details}",
        "dcs_statut_en_cours": "Running",
        "dcs_statut_en_pause": "Paused",
        "dcs_statut_mission_arretee": "Mission stopped",
        "dcs_statut_dcs_arrete": "DCS stopped",
        "dcs_statut_inconnu": "Status unknown",
        "dcs_statut_joueur": "{n} player",
        "dcs_statut_joueurs": "{n} players",
        "dcs_statut_minutes": "{m} min",
        "dcs_statut_heures": "{h} h {mm}",
        "dcs_statut_jours": "{j} d",
        "dcs_statut_non_transmis": "No status received. Required: agent RRA-V1.9.0 or later.",
        "dcs_statut_sans_jeton": "No active token: no status received.",
        "dcs_statut_aucune": "No instance with the agent.",
        "dcs_statut_reste": "… and {n} more",
        "dcs_statut_erreur": "Status unavailable. Try again in a moment.",
        # Lot « Piloter les missions depuis Discord » : the `/rr-agent missions` panel (`app/agent_discord_missions.py`).
        "dcs_m_desc": "Control the server's missions",
        "dcs_m_choisir": "Choose an instance",
        "dcs_m_charger_menu": "Load a mission",
        "dcs_m_charger_menu_rangs": "Load a mission ({a} to {b})",
        "dcs_m_actualiser": "Refresh",
        "dcs_m_autre": "Other instance",
        "dcs_m_retour": "Back",
        "dcs_m_retour_panneau": "Back to the panel",
        "dcs_m_attente": "{ordre}: waiting for the agent.",
        "dcs_m_en_cours": "{ordre}: in progress.",
        "dcs_m_etape_preavis": "{ordre}: {m} min notice.",
        "dcs_m_etape_chargement": "{ordre}: loading.",
        "dcs_m_annule": "{ordre}: cancelled.",
        "dcs_m_expire": "{ordre}: not fetched within 2 min. The agent did not call.",
        # Copied verbatim from the Command Center (`app/static/app.js`): the `cc_…` key is this one without `dcs_m_`.
        "dcs_m_agent_ordre_mission_charger": "Load",
        "dcs_m_agent_ordre_mission_relancer": "Restart",
        "dcs_m_agent_ordre_mission_pause": "Pause",
        "dcs_m_agent_ordre_mission_reprendre": "Resume",
        "dcs_m_agent_ordre_mission_arreter": "Stop",
        "dcs_m_agent_ordre_mission_annuler": "Cancel the order",
        "dcs_m_agent_ordre_charger_nom": "Load “{mission}”",
        "dcs_m_srv_p_non": "Control not allowed: box unticked in the agent.",
        "dcs_m_srv_p_requis": "Mission commands: agent RRA-V1.11.0 or later required.",
        "dcs_m_srv_p_injoignable": "Server unreachable.",
        "dcs_m_srv_p_pas_prete": "Instance not ready: waiting for the next mission.",
        "dcs_m_srv_p_annulation": "Cancellation requested",
        "dcs_m_srv_p_liste_attente": "Mission list not received.",
        "dcs_m_srv_p_liste_vide": "No mission in the server's list.",
        "dcs_m_srv_p_liste_coupee": "First 100 missions only.",
        "dcs_m_srv_p_conf_charger": "Load “{mission}”?",
        "dcs_m_srv_p_conf_charger_texte": "The current mission stops.",
        "dcs_m_srv_p_conf_charger_vide": "The server starts again on this mission.",
        "dcs_m_srv_p_conf_relancer": "Restart “{mission}”?",
        "dcs_m_srv_p_conf_relancer_texte": "The mission restarts from the beginning.",
        "dcs_m_srv_p_conf_arreter": "Stop “{mission}”?",
        "dcs_m_srv_p_conf_arreter_texte": "DCS stays open, with no mission.",
        "dcs_m_srv_p_aucun_joueur": "No player connected.",
        "dcs_m_srv_p_un_joueur": "1 player connected.",
        "dcs_m_srv_p_n_joueurs": "{n} players connected.",
        "dcs_m_srv_p_preavis": "In-game notice",
        "dcs_m_srv_p_sans_preavis": "None",
        "dcs_m_agent_ordres_sans_jeton": "No active token: cannot send.",
        "dcs_m_srv_en_pause": "Paused",
        "dcs_m_srv_mission_arretee": "Mission stopped",
        "dcs_m_srv_dcs_arrete": "DCS stopped",
        "dcs_m_agent_ordre_annule": "Cancelled",
        "dcs_m_srv_d_changee": "The mission has changed.",
        "dcs_m_srv_d_introuvable": "Mission not found.",
        "dcs_m_srv_d_rien": "Nothing to cancel.",
        "dcs_m_srv_d_instance": "Unknown instance.",
        "dcs_m_srv_d_deja": "An order is already in progress on this instance.",
        "dcs_m_srv_d_etat": "Not possible in the instance's current state.",
        "dcs_m_srv_d_ordre": "Unknown order.",
        "dcs_m_srv_d_annulation": "Cancellation already requested.",
        "dcs_m_srv_d_chargee": "Mission loaded",
        "dcs_m_srv_d_relancee": "Mission restarted",
        "dcs_m_srv_d_reprise": "Mission resumed",
        "dcs_m_srv_d_tard": "Too late: ask again",
        "dcs_m_srv_d_muet": "DCS did not respond",
        "dcs_m_srv_d_arret": "DCS stopped",
        "dcs_m_srv_d_charge_refus": "Loading refused by DCS",
        "dcs_m_srv_d_charge_long": "Loading took too long",
        "dcs_m_srv_d_refus": "Refused on the server",
        "dcs_m_srv_d_absente": "Command missing in this DCS version",
        "dcs_m_srv_d_jeton_remplace": "Token replaced",
        "dcs_m_srv_d_jeton_revoque": "Token revoked",
        # Lot « Piloter les missions : le socle » : the in-game warning the agent shows (`app/agent_missions.py`).
        "preavis_charger": "Mission change: {mission}.",
        "preavis_relancer": "The mission is about to restart.",
        "preavis_arreter": "The mission is about to stop.",
    },
}

DESCRIPTION_COMMANDE = {
    "en": "Get a link to enter the Ready Room when Discord sign-in fails",
    "fr": "Recevoir un lien pour entrer dans la Ready Room, si la connexion Discord ne passe pas",
}


def _valide(valeur: str | None) -> str | None:
    return valeur if valeur in LANGUES else None


def _langue_preferee(accept_language: str | None) -> str | None:
    """La sous-étiquette primaire de la langue préférée (le plus haut `q`, le premier à
    `q` égal), ou `None` si l'en-tête est vide ou illisible."""
    meilleure: tuple[float, str] | None = None
    for morceau in (accept_language or "").split(","):
        parties = [p.strip() for p in morceau.split(";")]
        etiquette = parties[0].lower()
        if not etiquette:
            continue
        q = 1.0
        for p in parties[1:]:
            if p.lower().startswith("q="):
                try:
                    q = float(p[2:])
                except ValueError:
                    q = -1.0
        if q < 0 or q > 1:
            continue
        if meilleure is None or q > meilleure[0]:
            meilleure = (q, etiquette.split("-")[0])
    return meilleure[1] if meilleure else None


def langue_de(param: str | None, cookie: str | None, accept_language: str | None) -> str:
    """`fr` ou `en` : `param`, puis le cookie, puis `Accept-Language` ; `en` à défaut."""
    choisie = _valide(param) or _valide(cookie)
    if choisie:
        return choisie
    return "fr" if _langue_preferee(accept_language) == "fr" else "en"


def langue_requete(request) -> str:
    """La langue d'une requête : le cookie `rr_langue`, puis l'en-tête (pas de `param`)."""
    return langue_de(None, request.cookies.get(COOKIE), request.headers.get("accept-language"))


def textes(langue: str) -> dict[str, str]:
    return TEXTES[langue if langue in TEXTES else "en"]


def langue_discord(locale: str | None) -> str:
    """La langue d'une interaction Discord : `fr` si le `locale` commence par `fr`, sinon `en`."""
    return "fr" if isinstance(locale, str) and locale.lower().startswith("fr") else "en"
