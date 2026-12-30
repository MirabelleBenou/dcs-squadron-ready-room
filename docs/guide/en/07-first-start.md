# 7 · First start { #first-start }

## 7.1 · Start { #start }

```sh
cd /opt/readyroom
docker compose up -d --build
```

The first time, Docker downloads the images, builds the application and creates the database: allow **3 to 10
minutes** depending on the server. Later starts take a few seconds.

```sh
docker compose ps
```

!!! success "Check"
    `db` is `healthy`, `app` is `Up` (and `caddy` too, for option A).

## 7.2 · Read the log { #logs }

```sh
docker compose logs -f app
```

(`Ctrl+C` stops reading; the Ready Room keeps running.) At first start you should see, in this order:

```text
[entrypoint] Database ready.
[entrypoint] Migration pending (current: none, target: …): backup before applying.
[entrypoint] Backup OK (…).
[entrypoint] Migrations applied (alembic upgrade head OK).
[entrypoint] Starting the application...
… Application startup complete.
```

Backing up an empty database is normal: the Ready Room takes a backup before every change to its database, the first
one included.

!!! failure "If it does not work"
    `app` keeps restarting; the log says why, most often on an `[entrypoint] Failure: …` line:

    - **`SESSION_SECRET refused`**: the secret is shorter than 32 characters, or it is still the example value
      ([§5.2](05-configure.md#required-variables));
    - **`configuration refused (CONFIG_KEY missing or invalid)`**: `CONFIG_KEY` missing or malformed
      ([§5.4](05-configure.md#config-key));
    - **`configuration refused (ADMIN_IDS empty: …)`**: no founding administrator ([§5.3](05-configure.md#founders));
    - **`DATABASE_URL, ou POSTGRES_USER, POSTGRES_PASSWORD et POSTGRES_DB, requis`** (*required*, in French in this
      release), at the end of a Python error rather than on a `Failure` line: one of the three database variables is
      missing. If `POSTGRES_PASSWORD` is the one missing, `db` itself does not start: read `docker compose logs db`.

    Fix `.env`, then recreate the container — a plain `restart` does not reread `.env`:
    ```sh
    docker compose up -d --force-recreate app
    ```

## 7.3 · Check the HTTPS address { #check-version }

From the server, or from any computer:

```sh
curl -s https://<address>/api/version ; echo
```

!!! success "Check"
    The answer is `{"version":"<release>"}`.

!!! failure "If it does not work"
    Nothing, or a certificate error: go back to chapter 6 for your option (`docker compose logs caddy` for option A,
    `tailscale funnel status` for option B). A `502` error: the proxy answers but `app` is not running
    ([§7.2](#logs)).

## 7.4 · First sign-in { #first-login }

Open `https://<address>` in your browser. The sign-in page follows the browser's language; the small **FR · EN**
selector, at the top of the card, changes it and keeps your choice. **Sign in with Discord**, then authorise the
application.

![The sign-in screen](../images/rr-connexion-en.png)

You land on the home page: the **Scheduling**, **Wing** and **Command Center** stations, and the **Pilot’s Manual**
tile.

![The home page](../images/rr-accueil-en.png)

!!! note "Other members wait for chapter 8"
    As long as no Discord role opens the Ready Room (**Command Center › Rights**, chapter 8), only founding
    administrators get in. Another member sees **Access denied** — "This account has no role that opens the Ready
    Room.": that is normal at this stage.

!!! failure "If it does not work"
    - *Invalid OAuth2 redirect_uri* at Discord: the redirect address of [§3.3](03-discord-application.md#redirect).
    - **Access denied** — "This account is not a member of the wing's Discord server.": the account is not on the
      `DISCORD_GUILD_ID` server, or the ID is wrong.
    - **Access denied** for you, a founder — "This account has no role…": your ID is not in `ADMIN_IDS`, or `.env`
      changed without recreating the container ([§7.2](#logs)).

## 7.5 · The wing's time zone { #time-zone }

The Ready Room sorts days, unrolls repeating events, writes the times of reports, and runs its daily 6:00 pass in
**the wing's time zone**; Discord messages show each time in the reader's own time zone. Set it **now**, before
creating the first event:

1. **Command Center › Configuration**, box **Time zone**.
2. **Wing time zone**: choose yours (for example `Europe/Paris` or `America/New_York`), **Save**.

![The Configuration page](../images/rr-configuration-en.png)

!!! warning "Warning"
    Changing the time zone later recalculates nothing already saved; repeating events then follow the new zone's
    daylight saving time.

## 7.6 · Connect the bot and the interactions { #discord-settings }

*The bot token is **required** before chapter 8: the Ready Room reads your server's roles and members with it. The public key and the interactions address (steps 4 to 6) are only needed for `/readyroom` and the attendance buttons.*

1. The bot is on your Discord server ([§3.5](03-discord-application.md#invite-bot)): invite it first.
2. Still in **Command Center › Configuration**, box **Discord — replies**.
3. **Bot token**: **Enter**, paste the token from [§3.4](03-discord-application.md#bot), **Save**.
4. **Application public key**: **Enter**, paste the *Public Key* from
   [§3.2](03-discord-application.md#create-application) (portal, **General Information** page), **Save**.
5. In the Discord Developer Portal, **General Information** page, **Interactions Endpoint URL**:

    ```text
    https://<address>/discord/interactions
    ```

    then **Save Changes**. Discord checks the address with the Ready Room right away.

    ![The Interactions Endpoint URL filled in](../images/discord-interactions-endpoint-fr.png)

6. In your Discord server, type `/readyroom`.

    ![The /readyroom command offered by Discord](../images/discord-readyroom-command-fr.png)

!!! success "Check"
    Discord saves the address without error; `/readyroom` answers with a message only you can see, holding an entry
    link to the Ready Room.

    ![The /readyroom reply](../images/discord-readyroom-reply-fr.png)

!!! failure "If it does not work"
    - Discord rejects the address (*The specified interactions endpoint URL could not be verified*): the public key is
      not saved in the Ready Room, or it is not this application's key.
    - `/readyroom` does not appear: **Configuration**, box **Discord — replies**, **Discord status** says why. Bot
      missing, or invited without the `applications.commands` scope: invite it again
      ([§3.5](03-discord-application.md#invite-bot)); the Ready Room tries again on its own every 10 minutes, or right
      away with **Try again**.

**The schedule in Discord**, if you want it, one or the other ([§3.7](03-discord-application.md#webhook)): **the digest** — **Discord — digest** group, **Digest webhook URL** (the one from [§3.7](03-discord-application.md#webhook)) and **Digest language**; **or replies in Discord** — **Discord — replies** group, **Replies channel** (the channel ID of [§3.1](03-discord-application.md#developer-mode)), then **Replies in Discord**: the Pilot’s Manual describes the buttons to your members. The **Manual update token**, in the **Discord — digest** group, is **optional**: leave it empty; it only serves the commands of [§9.5](09-running-on-its-own.md#manual-triggers).

## 7.7 · Where you are { #where-you-are }

- [ ] `docker compose ps` shows `db` healthy and `app` up.
- [ ] `https://<address>/api/version` returns the version.
- [ ] You sign in with Discord and see the home page.
- [ ] The wing's time zone is set.
- [ ] *(optional)* `/readyroom` answers in your Discord server.

The Ready Room is running. Chapter 8 sets up the wing, its squadrons and the rights, to open the door to your members.
