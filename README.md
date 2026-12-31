![Squadron Ready Room](.github/marque/banniere-ready-room.png)

# Squadron Ready Room

**The web portal of a DCS World virtual squadron** — flight scheduling and attendance, the wing and its debriefings,
the Command Center, and the Pilot's Manual, behind a Discord sign-in.

*[Version française](README.fr.md)*

![License](https://img.shields.io/badge/license-AGPL--3.0--or--later-blue) ![Platform](https://img.shields.io/badge/platform-Web-green) ![Tablet & mobile](https://img.shields.io/badge/tablet%20%26%20mobile-yes-success)

> ☕ **The Ready Room is free and open source, and will stay that way.** If it helps your squadron, you can [support the project on Ko-fi](https://ko-fi.com/mirabellebenou). A big thank you for your support!

## What it does

- **Scheduling** — the month, week and agenda boards, event sheets with their series, attendance answers, the
  Discord reminders that go with them, and **My calendar**, which sends the events you attend to your own calendar.
- **Wing** — the squadrons and their pilots, mission debriefings built from the server's logs, and the **operations
  map**: each mission replayed flight by flight over a map or satellite background, with every weapon impact where it
  came down.
- **Command Center** — members, ranks and rights, squadrons and their liveries, configuration, backups, the journal
  of every change, and the **DCS server**: the agent that sends the server's logs, its orders and what it last sent.
- **Pilot's Manual** — the illustrated guide to every screen, served with the application.
- **Other tools** — opens [DCS Mission Plan](https://github.com/MirabelleBenou/dcs-mission-plan),
  [DCS Mission Generator](https://github.com/MirabelleBenou/dcs-mission-generator), [DCS Mission Tools](https://github.com/MirabelleBenou/dcs-mission-tools) and
  [DCS Mission Map](https://github.com/MirabelleBenou/dcs-mission-map) from the home screen.

Every screen works on a desktop, a tablet and a phone, in English and in French, with a dark and a light theme.

## A look inside

*Screens from the demonstration data of the tests (“Example Air Wing”).*

<p align="center"><img src=".github/captures/home-en.png" alt="Home — the three stations and the other tools" width="100%"><br><b>Home</b> — the three stations and the other tools</p>

### The operations map

<p align="center"><img src=".github/captures/map-en.png" alt="The operations map — a mission replayed, flight by flight" width="100%"><br><b>The operations map</b> — a mission replayed, flight by flight</p>

<table>
<tr><td width="50%"><img src=".github/captures/map-profile-en.png" alt="A flight — its track and altitude profile"></td><td width="50%"><img src=".github/captures/strike-large-en.png" alt="A runway strike — on the satellite background"></td></tr>
<tr><td align="center"><b>A flight</b> — its track and altitude profile</td><td align="center"><b>A runway strike</b> — on the satellite background</td></tr>
</table>

<p align="center"><img src=".github/captures/runway-strike-en.png" alt="An impact — where the bomb came down, and what it destroyed" width="100%"><br><b>An impact</b> — where the bomb came down, and what it destroyed</p>

### The stations

<table>
<tr><td width="50%"><img src=".github/captures/board-en.png" alt="The Board — the month of the wing's events"></td><td width="50%"><img src=".github/captures/mission-en.png" alt="A mission — the roster built from the server's logs"></td></tr>
<tr><td align="center"><b>The Board</b> — the month of the wing's events</td><td align="center"><b>A mission</b> — the roster built from the server's logs</td></tr>
<tr><td><img src=".github/captures/wing-chart-en.png" alt="The wing — its organisation chart"></td><td><img src=".github/captures/squadron-en.png" alt="A squadron — its unit file"></td></tr>
<tr><td align="center"><b>The wing</b> — its organisation chart</td><td align="center"><b>A squadron</b> — its unit file</td></tr>
<tr><td><img src=".github/captures/pilot-file-en.png" alt="A pilot's personal file"></td><td><img src=".github/captures/flight-en.png" alt="A flight — its log, shot by shot"></td></tr>
<tr><td align="center"><b>A pilot's personal file</b></td><td align="center"><b>A flight</b> — its log, shot by shot</td></tr>
<tr><td><img src=".github/captures/members-en.png" alt="Command Center — the members"></td><td><img src=".github/captures/dcs-server-en.png" alt="Command Center — the DCS server and its agent"></td></tr>
<tr><td align="center"><b>Command Center</b> — the members</td><td align="center"><b>Command Center</b> — the DCS server and its agent</td></tr>
<tr><td colspan="2" align="center">
<table>
<tr><td align="center"><img src=".github/captures/board-phone-en.png" alt="The Board on a phone" width="220"></td><td align="center"><img src=".github/captures/map-phone-en.png" alt="The operations map on a phone" width="220"></td></tr>
<tr><td align="center"><b>The Board</b> on a phone</td><td align="center"><b>The operations map</b> on a phone</td></tr>
</table>
</td></tr>
</table>

## Installation

The application runs with Docker Compose (the application and PostgreSQL) on a Linux server, and signs members in
through a Discord application. The installation guide, in English and in French, takes you from preparing the server
to the first start, then through backups, updates, troubleshooting and uninstalling. It is attached as a PDF to every
release, and online at <https://mirabellebenou.github.io/dcs-squadron-ready-room/>.

## 📦 Publishing a release (maintainers)

Releases are created by the workflow `.github/workflows/release.yml`, not by hand. On `main`, `python3 release.py --release RR-V<x.y.z>` first gives the changes under `## Unreleased` in the CHANGELOG their version heading `## RR-V<x.y.z> — YYYY-MM-DD`. Then a branch `release/RR-V<x.y.z>` is pushed: that `main` commit plus files under `.release/` only — `notes.md` (the release text, ending with a `## Version numbers` paragraph copied word for word from the CHANGELOG header — the workflow checks it), optional files to download under `assets/`, and last `manifest.json` (tag, title, `main` commit, and the name, size and SHA-256 of each file). The release itself is the source archive GitHub attaches to the tag.

The workflow checks all of it, creates the release, publishes it as the latest release (which creates the tag on the `main` commit) and deletes the branch. If anything fails, nothing stays published and the branch gets `.release/FAILED.md` with the reason. A branch `release/essai-<name>` runs the same checks without publishing anything and writes `.release/CHECK.md`. Between releases, each update installed on a server is numbered `RR-V<x.y.z>+<n>`. Tests run on every pull request.

## 📄 License

[GNU AGPL-3.0-or-later](LICENSE) — free to use, modify and share, commercial use included (a paid service too),
**provided the source code of your version is published under the same licence**, hosted services included
(section 13). Every interface must keep the credit line “Based on Squadron Ready Room by MirabelleBenou and the 4th VEAW virtual wing” (an additional term under section 7(b), see [`LICENSE`](LICENSE)).

Images, fonts and data tables, with their origin and their own terms: [`ASSETS.md`](ASSETS.md).

Squadron Ready Room insignia: original artwork of the project; lettering from Oswald (SIL Open Font License 1.1), converted to outlines.

## 🙏 Acknowledgments

- Built for the DCS World virtual aviation community.
- Fonts: Oswald, Zilla Slab and JetBrains Mono (SIL Open Font License 1.1), Special Elite (Apache License 2.0) — their
  licences are in [`app/static/assets/fonts/`](app/static/assets/fonts/LICENSES.md).
- Theatre thumbnails drawn from GSHHG (P. Wessel and W. H. F. Smith, LGPL).
- A companion to **[DCS Mission Plan](https://github.com/MirabelleBenou/dcs-mission-plan)**,
  **[DCS Mission Generator](https://github.com/MirabelleBenou/dcs-mission-generator)**, **[DCS Mission Tools](https://github.com/MirabelleBenou/dcs-mission-tools)** and
  **[DCS Mission Map](https://github.com/MirabelleBenou/dcs-mission-map)**.

---

*This project is not affiliated with or endorsed by Eagle Dynamics, the developers of DCS World.*
