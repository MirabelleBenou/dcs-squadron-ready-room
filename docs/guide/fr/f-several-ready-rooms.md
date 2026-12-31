# F · Plusieurs Ready Room sur une machine { #several-ready-rooms }

Une Ready Room sert une escadre, ses escadrilles comprises (**Centre de Commandement > Escadrilles**). Un autre groupe,
avec son propre serveur Discord, demande sa propre Ready Room. Plusieurs peuvent tourner sur la même machine Linux :
chacune est une copie de la release dans son propre dossier, avec son `.env`, sa base, ses volumes, ses sauvegardes et
son adresse HTTPS. Toutes tournent sur la même release.

## F.1 · Une adresse par Ready Room, jamais un chemin { #one-address }

Donnez à chaque Ready Room **son propre nom d'hôte** (`https://escadre-a.example.org`, `https://escadre-b.example.org`),
jamais un chemin sous un nom partagé (`https://example.org/escadre-a/`).

!!! warning "Attention"
    Le navigateur garde ce que Mission Plan enregistre (la configuration de l'escadre, les missions, les préréglages)
    par adresse. Deux Ready Room sous le même nom d'hôte partageraient une seule configuration d'escadre et
    mêleraient leurs missions.

## F.2 · Ce que chaque Ready Room a à elle { #own }

| quoi | où | à quoi il sert |
|---|---|---|
| un dossier | `/opt/readyroom-<nom>` ([§4.1](04-get-the-ready-room.md#folder)) | son `.env`, `backups/` et `data/` |
| `COMPOSE_PROJECT_NAME` | son `.env` ([annexe A](a-environment.md#compose-variables)) | Docker Compose nomme ses conteneurs et ses volumes d'après lui : `<nom>_pgdata`, `<nom>_crests`… ; posé avant le premier démarrage, jamais changé ensuite |
| `APP_PORT` | son `.env` | le port de ce serveur où son proxy la joint : `8000`, `8001`, `8002`… |
| `BASE_URL` | son `.env` ([§5.2](05-configure.md#required-variables)) | sa propre adresse HTTPS ([F.1](#one-address)) |
| une application Discord | [chapitre 3](03-discord-application.md) | sa connexion, son bot et sa commande `/readyroom`, sur le serveur Discord de son groupe |
| `SESSION_SECRET`, `CONFIG_KEY` | son `.env` ([§5.1](05-configure.md#write-env)) | écrits par `sh init-env.sh` ; jamais copiés d'une autre Ready Room |
| ses administrateurs | `ADMIN_IDS` ([§5.3](05-configure.md#founders)), puis le **Centre de Commandement** | les fondateurs se connectent d'abord et ajoutent les autres |
| sa clé Anthropic | **Centre de Commandement > Configuration** | les récits sont facturés à son groupe |
| l'agent de son serveur DCS | [chapitre 10](10-dcs-agent.md) | envoie ses missions à sa propre adresse |

## F.3 · Ce qu'elles peuvent partager { #shared }

- **Mission Plan, Mission Generator, Mission Tools et Mission Map** (`SUITES_HOST_DIR`) et **les tuiles que vous avez déjà** (`TILES_HOST_DIR`) : chaque
  Ready Room les monte en lecture seule ([annexe B](b-files-volumes-ports.md#mounts)), un seul dossier de l'hôte peut
  donc les servir toutes. Les fichiers sont les mêmes pour tous ; chaque Ready Room y ajoute l'identité de sa propre
  escadre.
- **Les tuiles gardées** (`TILES_CACHE_HOST_DIR`) sont écrites par chaque Ready Room : laissez à chacune son dossier.

## F.4 · Ajouter une Ready Room { #add }

1. Préparez son dossier et téléchargez-y la release ([§4.1](04-get-the-ready-room.md#folder),
   [§4.2](04-get-the-ready-room.md#download)), par exemple dans `/opt/readyroom-<nom>`.
2. Créez son application Discord ([chapitre 3](03-discord-application.md)), avec sa propre adresse de redirection.
3. Dans son dossier, `sh init-env.sh` ([§5.1](05-configure.md#write-env)), puis ajoutez à son `.env` :

    ```sh
    COMPOSE_PROJECT_NAME=readyroom-<nom>
    APP_PORT=<un port libre, 8001 par exemple>
    ```

    et, pour partager les suites et les tuiles de la première Ready Room :

    ```sh
    SUITES_HOST_DIR=/opt/readyroom/data/suites
    TILES_HOST_DIR=/opt/readyroom/data/tiles
    ```

4. Donnez-lui son adresse HTTPS ([chapitre 6](06-https.md)), vers `http://127.0.0.1:<APP_PORT>` :
    - **option A, Caddy** : `compose.caddy.yml` prend les ports 80 et 443, une seule Ready Room par machine peut donc
      l'utiliser ; choisissez B ou C pour les autres ;
    - **option B, Tailscale Funnel** : Funnel ne donne à une machine qu'un seul nom, `<machine>.<tailnet>.ts.net` ;
      chaque Ready Room de plus demande son propre nom, donc son propre nœud Tailscale, par exemple un conteneur
      Tailscale à côté d'elle (documentation de Tailscale, *Using Tailscale with Docker*) ;
    - **option C, un tunnel Cloudflare** : un seul tunnel peut porter plusieurs noms d'hôte, chacun vers son propre
      `http://localhost:<APP_PORT>`.
5. Démarrez-la depuis son dossier ([chapitre 7](07-first-start.md)).

!!! success "Vérifier"
    `docker compose ps`, lancé dans chaque dossier, ne liste que les conteneurs de cette Ready Room, nommés d'après
    son `COMPOSE_PROJECT_NAME`.

## F.5 · Au quotidien { #day-to-day }

- **Chaque commande `docker compose` se lance dans le dossier de la Ready Room** : Docker Compose lit le `.env` de ce
  dossier, et avec lui le nom du projet.
- Les commandes de ce guide qui nomment un volume (`readyroom_debrief_raw`, `readyroom_crests`, au
  [chapitre 11](11-backup-and-restore.md) et à l'[annexe C](c-commands.md)) prennent le nom du projet : pour une Ready
  Room dont le `COMPOSE_PROJECT_NAME` est `readyroom-<nom>`, écrivez `readyroom-<nom>_debrief_raw`.
- Les mises à jour ([chapitre 12](12-update.md)) et les sauvegardes ([chapitre 11](11-backup-and-restore.md)) se font
  pour chaque Ready Room, dans son dossier. Une Ready Room qui n'est pas mise à jour garde sa release.
- Chaque Ready Room fait tourner sa propre application et sa propre base : vérifiez la mémoire de la machine avant d'en
  ajouter une.
