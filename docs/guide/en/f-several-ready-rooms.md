# F · Several Ready Rooms on one machine { #several-ready-rooms }

One Ready Room serves one wing, its squadrons included (**Command Center > Squadrons**). Another group, with its own
Discord server, needs a Ready Room of its own. Several can run on the same Linux machine: each one is a copy of the
release in its own folder, with its own `.env`, database, volumes, backups and HTTPS address. They all run the same
release.

## F.1 · One address per Ready Room, never a path { #one-address }

Give each Ready Room **its own host name** (`https://wing-a.example.org`, `https://wing-b.example.org`), never a path
under a shared name (`https://example.org/wing-a/`).

!!! warning "Warning"
    The browser keeps what Mission Plan saves (the wing's configuration, the missions, the presets) per address. Two
    Ready Rooms under the same host name would share a single wing configuration and mix their missions.

## F.2 · What each Ready Room has of its own { #own }

| what | where | what for |
|---|---|---|
| a folder | `/opt/readyroom-<name>` ([§4.1](04-get-the-ready-room.md#folder)) | its `.env`, `backups/` and `data/` |
| `COMPOSE_PROJECT_NAME` | its `.env` ([appendix A](a-environment.md#compose-variables)) | Docker Compose names its containers and volumes after it: `<name>_pgdata`, `<name>_crests`…; set before the first start, never changed afterwards |
| `APP_PORT` | its `.env` | the port of this server where its proxy reaches it: `8000`, `8001`, `8002`… |
| `BASE_URL` | its `.env` ([§5.2](05-configure.md#required-variables)) | its own HTTPS address ([F.1](#one-address)) |
| a Discord application | [chapter 3](03-discord-application.md) | its sign-in, its bot and its `/readyroom` command, on its group's Discord server |
| `SESSION_SECRET`, `CONFIG_KEY` | its `.env` ([§5.1](05-configure.md#write-env)) | written by `sh init-env.sh`; never copied from another Ready Room |
| its administrators | `ADMIN_IDS` ([§5.3](05-configure.md#founders)), then **Command Center** | the founders sign in first and add the others |
| its Anthropic key | **Command Center > Configuration** | the narratives are billed to its group |
| its DCS server agent | [chapter 10](10-dcs-agent.md) | sends its missions to its own address |

## F.3 · What they can share { #shared }

- **Mission Plan, Mission Generator, Mission Tools and Mission Map** (`SUITES_HOST_DIR`) and **the tiles you already have** (`TILES_HOST_DIR`): every
  Ready Room mounts them read-only ([appendix B](b-files-volumes-ports.md#mounts)), so one host folder can serve them
  all. The files are the same for everyone; each Ready Room adds the identity of its own wing.
- **The kept tiles** (`TILES_CACHE_HOST_DIR`) are written by each Ready Room: leave each one its own folder.

## F.4 · Add a Ready Room { #add }

1. Prepare its folder and download the release there ([§4.1](04-get-the-ready-room.md#folder),
   [§4.2](04-get-the-ready-room.md#download)), for example in `/opt/readyroom-<name>`.
2. Create its Discord application ([chapter 3](03-discord-application.md)), with its own redirect address.
3. In its folder, `sh init-env.sh` ([§5.1](05-configure.md#write-env)), then add to its `.env`:

    ```sh
    COMPOSE_PROJECT_NAME=readyroom-<name>
    APP_PORT=<a free port, 8001 for example>
    ```

    and, to share the suites and the tiles of the first Ready Room:

    ```sh
    SUITES_HOST_DIR=/opt/readyroom/data/suites
    TILES_HOST_DIR=/opt/readyroom/data/tiles
    ```

4. Give it its HTTPS address ([chapter 6](06-https.md)), pointing to `http://127.0.0.1:<APP_PORT>`:
    - **option A, Caddy**: `compose.caddy.yml` takes ports 80 and 443, so only one Ready Room per machine can use it;
      choose B or C for the others;
    - **option B, Tailscale Funnel**: Funnel gives a machine a single name, `<machine>.<tailnet>.ts.net`; each further
      Ready Room needs a name of its own, so a Tailscale node of its own, for example a Tailscale container next to it
      (Tailscale's documentation, *Using Tailscale with Docker*);
    - **option C, a Cloudflare tunnel**: one tunnel can carry several host names, each one to its own
      `http://localhost:<APP_PORT>`.
5. Start it from its folder ([chapter 7](07-first-start.md)).

!!! success "Check"
    `docker compose ps`, run in each folder, lists only that Ready Room's containers, named after its
    `COMPOSE_PROJECT_NAME`.

## F.5 · Day to day { #day-to-day }

- **Every `docker compose` command runs in the Ready Room's own folder**: Docker Compose reads that folder's `.env`, and
  with it the project name.
- The commands of this guide that name a volume (`readyroom_debrief_raw`, `readyroom_crests`, in
  [chapter 11](11-backup-and-restore.md) and [appendix C](c-commands.md)) use the project name: for a Ready Room whose
  `COMPOSE_PROJECT_NAME` is `readyroom-<name>`, write `readyroom-<name>_debrief_raw`.
- Updates ([chapter 12](12-update.md)) and backups ([chapter 11](11-backup-and-restore.md)) are done for each Ready
  Room, in its folder. A Ready Room that is not updated keeps its release.
- Each Ready Room runs its own application and its own database: check the machine's memory before adding one.
