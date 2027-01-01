# 3 · Créer l'application Discord { #discord-application }

La Ready Room ne garde aucun mot de passe : vos membres se connectent avec Discord. Il lui faut pour cela **une
application Discord**, créée au portail développeur, et quelques identifiants de votre serveur. Ce chapitre les relève ;
le [§3.9](#what-goes-where) dit où chacun servira.

!!! note "La langue du portail"
    Le portail développeur de Discord suit la langue de votre compte Discord. Ce guide cite ses menus en anglais ; les
    captures le montrent en français.

## 3.1 · Le mode développeur et les identifiants { #developer-mode }

Le mode développeur de Discord ajoute « Copier l'identifiant » aux menus. Dans votre client Discord : **Paramètres
utilisateur › Avancés › Mode développeur**, allumé.

![Le mode développeur, dans les paramètres de Discord](../images/discord-developer-mode-fr.png)

Relevez ensuite, par un clic droit :

- l'**identifiant du serveur** : clic droit sur l'icône du serveur › **Copier l'identifiant du serveur** ;
- **votre identifiant** : clic droit sur votre nom › **Copier l'identifiant de l'utilisateur** — et celui de chaque
  autre administrateur fondateur que vous voulez ([§5.3](05-configure.md#founders)) ;
- l'**identifiant du salon** où le bot postera les évènements, si vous voulez les boutons de présence : clic droit sur le salon › **Copier l'identifiant du salon**.

Un identifiant Discord est un nombre de 17 à 20 chiffres.

## 3.2 · Créer l'application { #create-application }

1. Ouvrez <https://discord.com/developers/applications> et connectez-vous avec votre compte Discord.
2. **New Application** ; donnez-lui un nom que vos membres reconnaîtront (il s'affiche quand ils se connectent), par
   exemple « Ready Room » suivi du nom de votre escadre ; acceptez les conditions ; **Create**.
3. Page **Informations générales** (*General Information*) : relevez l'**Application ID** et la **Public Key**.

    ![La page Informations générales du portail](../images/discord-general-information-fr.png)

4. Page **OAuth2** : sous **Client Secret**, **Reset Secret**, confirmez, et relevez le secret affiché.

!!! warning "Attention"
    Le *Client Secret* ne s'affiche qu'une fois. Perdu, il se régénère (**Reset Secret**) : il faut alors changer
    `DISCORD_CLIENT_SECRET` dans `.env` ([§5.2](05-configure.md#required-variables)).

## 3.3 · L'adresse de retour { #redirect }

Toujours dans **OAuth2**, sous **Redirects**, **Add Redirect** :

```text
https://<adresse>/auth/callback
```

…puis **Save Changes** en bas de page.

![La page OAuth2 : le Client Secret et les Redirects](../images/discord-oauth2-fr.png)

!!! failure "Si ça ne marche pas"
    À la connexion, Discord répond *Invalid OAuth2 redirect_uri* : l'adresse saisie ici n'est pas **exactement**
    `BASE_URL` suivi de `/auth/callback` — un `/` en trop, `http` à la place de `https`, une faute dans le nom.

## 3.4 · Le bot { #bot }

Le bot est **obligatoire** : la Ready Room lit avec lui les rôles et les membres de votre serveur (chapitre 8). Il ouvre
aussi la commande `/readyroom`, les boutons de présence dans Discord et l'appel des membres. Créez-le maintenant.

Page **Bot** :

1. **Reset Token**, confirmez, et relevez le **jeton** affiché (il ne s'affiche qu'une fois).
2. Sous **Privileged Gateway Intents**, allumez **Server Members Intent**, puis **Save Changes**.
3. Éteignez **Public Bot**, pour que vous seul puissiez l'inviter. Discord le refuse tant qu'un lien d'installation existe : d'abord page **Installation**, **Install Link** à **None**, **Save Changes**, puis revenez à la page **Bot**. Si ce n'est pas vous qui administrez le serveur Discord de l'escadre, lisez d'abord le [§3.5](#invite-bot).

![La page Bot : Reset Token et Server Members Intent](../images/discord-bot-fr.png)

!!! warning "Attention"
    Le jeton du bot donne la main sur le bot. Ne le collez nulle part ailleurs qu'à l'écran **Configuration** de la
    Ready Room (chapitre 7). S'il fuit, **Reset Token**, et saisissez le nouveau.

!!! failure "Si ça ne marche pas"
    Sans **Server Members Intent**, l'appel des membres ne liste personne et le dit dans son compte rendu (« serveur non
    listé »).

## 3.5 · Inviter le bot { #invite-bot }

Page **OAuth2** › **Générateur d'URL OAuth2** (*URL Generator*) : cochez les portées **`bot`** et **`applications.commands`**, puis les permissions
**View Channels**, **Send Messages**, **Embed Links** et **Read Message History**. Ouvrez l'adresse générée en bas de
page, choisissez votre serveur, **Autoriser**.

Facultatif : la permission « Mentionner @everyone, @here et tous les rôles » permet à « Poster sur Discord » de proposer aussi les rôles que Discord ne laisse pas mentionner ; sans elle, seuls les rôles mentionnables sont proposés, et le bot ne mentionne jamais `@everyone` ni `@here`.

Facultatif : la permission **Attach Files** (« Joindre des fichiers ») permet à « Poster sur Discord » de joindre le PDF
d'un briefing. Sans elle, aucun salon n'est proposé pour un briefing. Dans un salon privé, donnez-la aussi au bot sur le
salon lui-même.

Facultatif : la permission **Manage Roles** (« Gérer les rôles ») ne sert qu'à « Rejoindre depuis Discord »
([§8.3](08-first-settings.md#squadrons)) : le bot donne et retire le rôle d'une escadrille ouverte. Pour l'accorder en
invitant le bot, ou à un bot déjà invité, ouvrez le lien ci-dessous avec `permissions=268553216`. Sur votre serveur, le
rôle du bot doit être placé **au-dessus** des rôles des escadrilles. Si le serveur exige la double authentification, le
propriétaire de l'application doit l'avoir activée. Attention : **un rôle qui ouvre des salons privés les ouvre à qui
le prend**. Un rôle qui porte une permission sensible, sur le serveur ou dans un salon, ne s'ouvre pas. Le rôle
automatique d'un bot ne peut pas être celui d'une escadrille : Discord ne le donne à personne d'autre.

![Générateur d'URL OAuth2 : les portées](../images/discord-url-generator-scopes-fr.png)

![Générateur d'URL OAuth2 : les permissions](../images/discord-url-generator-permissions-fr.png)

![Générateur d'URL OAuth2 : l'adresse générée](../images/discord-url-generator-url-fr.png)

C'est le même lien que celui-ci, « Attach Files » compris, à ouvrir avec votre *Application ID* :

```text
https://discord.com/oauth2/authorize?client_id=<Application ID>&scope=bot+applications.commands&permissions=117760
```

!!! success "Vérifier"
    Le bot apparaît dans la liste des membres de votre serveur, hors ligne : c'est normal, il n'a pas besoin d'être
    connecté.

!!! note "Note"
    Un bot privé (**Public Bot** éteint) ne s'invite que par le propriétaire de l'application, et seulement sur un
    serveur où il a le droit **Gérer le serveur**. Si le serveur Discord de l'escadre est administré par quelqu'un
    d'autre : rallumez **Public Bot** le temps que cette personne ouvre l'adresse générée et choisisse le serveur, puis
    éteignez-le de nouveau (le lien d'installation reste à **None**, [§3.4](#bot)). Le bot reste sur le serveur.

## 3.6 · L'adresse des interactions { #interactions-url }

Discord doit savoir où envoyer les clics de boutons et la commande `/readyroom` : c'est l'**Interactions Endpoint URL**
de la page **Informations générales** (*General Information*). **Ne la remplissez pas maintenant** : Discord la vérifie aussitôt, et la Ready Room
doit tourner et connaître la *Public Key* pour lui répondre. Vous la poserez au
[§7.6](07-first-start.md#discord-settings).

## 3.7 · Facultatif : le webhook du digest { #webhook }

La Ready Room peut montrer le planning dans Discord de deux façons, **l'une ou l'autre** : le **digest** ou les
**réponses dans Discord**. Le bot est là dans les deux cas ([§3.4](#bot)) ; vous choisissez à l'écran **Configuration**
([§7.6](07-first-start.md#discord-settings)), et vous pouvez changer d'avis plus tard.

| | le digest | les réponses dans Discord |
|---|---|---|
| dans le salon | un seul message : le planning de la semaine en cours et à venir, tenu à jour | un message par séance des prochains jours (14 par défaut), tenu à jour |
| les boutons de présence | non : on répond dans la Ready Room | oui : on répond sans quitter Discord |
| ce qu'il faut | ce webhook | le **Salon des réponses**, les droits du bot sur ce salon et l'adresse des interactions ([§3.6](#interactions-url)) |
| quand le choisir | un salon calme, des membres qui répondent dans la Ready Room | des membres qui veulent répondre sans quitter Discord |

Allumer les réponses dans Discord remplace le digest. **Le webhook n'est à créer que pour le digest.** Dans Discord :
paramètres du salon › **Intégrations › Webhooks › Nouveau webhook** ; donnez-lui un nom et un avatar ; **Copier l'URL
du webhook**.

!!! warning "Attention"
    L'adresse d'un webhook est un secret : qui la connaît peut poster dans le salon.

**Pour les réponses dans Discord, donnez au bot ses droits sur le Salon des réponses lui-même.** Les droits de
l'invitation ([§3.5](#invite-bot)) valent pour le serveur ; un salon privé, ou un salon dont les permissions ont été
changées, les retire au bot. Dans Discord :

1. clic droit sur le salon › **Modifier le salon** › **Permissions** ;
2. **Permissions avancées** › **+** : ajoutez le bot ;
3. autorisez (coche verte) **Voir le salon**, **Envoyer des messages**, **Intégrer des liens** et **Voir les anciens
   messages** ;
4. **Enregistrer les modifications**.

!!! success "Vérifier"
    Dans les **Permissions** du salon, le bot est listé, et ses quatre droits portent la coche verte.

!!! failure "Si ça ne marche pas"
    Sans ces droits, le bot ne poste rien dans le salon, et le journal écrit `échec POST message (status=403…)` : le
    [§13.11](13-troubleshooting.md#replies-missing).

**Le Salon des réponses privées** (Configuration › *Salon des réponses privées*, facultatif) reçoit les évènements
privés : réservez-le à l'escadre, sans les rôles amis, et donnez au bot les mêmes quatre droits.

## 3.8 · Les rôles à prévoir { #roles }

La Ready Room décide qui entre, qui modifie le planning et qui appartient à quelle escadrille **d'après les rôles
Discord**. Prévoyez sur votre serveur, si vous ne les avez pas :

- un rôle (ou plusieurs) qui **ouvre la Ready Room** — souvent le rôle de membre de l'escadre ;
- un rôle pour ceux qui **créent les évènements** du planning ;
- un rôle pour les **chefs d'escadrille** (un seul pour toute l'escadre) ;
- **un rôle par escadrille**.

Vous les relierez à la Ready Room à l'écran, au chapitre 8. D'ici là, seuls les administrateurs fondateurs entrent.

## 3.9 · Ce que vous avez relevé, et où cela va { #what-goes-where }

| relevé | où | quand |
|---|---|---|
| identifiant du serveur | `.env` : `DISCORD_GUILD_ID` | chapitre 5 |
| votre identifiant (et ceux des autres fondateurs) | `.env` : `ADMIN_IDS` | chapitre 5 |
| *Application ID* | `.env` : `DISCORD_CLIENT_ID` | chapitre 5 |
| *Client Secret* | `.env` : `DISCORD_CLIENT_SECRET` | chapitre 5 |
| jeton du bot | **Configuration** : *Jeton du bot* | chapitre 7 |
| *Public Key* | **Configuration** : *Clé publique de l'application* | chapitre 7 |
| adresse du webhook | **Configuration** : *Adresse du webhook du digest* | chapitre 7 |
| identifiant du salon | **Configuration** : *Salon des réponses* | chapitre 7 |

Gardez ces valeurs dans un gestionnaire de mots de passe le temps de l'installation ; une fois saisies, la Ready Room
n'en a plus besoin ailleurs.
