![Squadron Ready Room](.github/marque/banniere-ready-room.png)

# Squadron Ready Room

**Le portail web d'une escadre virtuelle de DCS World** — la planification des vols et les présences, l'escadre et
ses débriefings, le Centre de Commandement et le Manuel Pilote, derrière une connexion Discord.

*[English version](README.md)*

![Licence](https://img.shields.io/badge/licence-AGPL--3.0--or--later-blue) ![Plateforme](https://img.shields.io/badge/plateforme-Web-green) ![Tablette et téléphone](https://img.shields.io/badge/tablette%20et%20t%C3%A9l%C3%A9phone-oui-success)

> ☕ **La Ready Room est gratuite et libre, et le restera.** Si elle rend service à votre escadre, vous pouvez [soutenir le projet sur Ko-fi](https://ko-fi.com/mirabellebenou). Un grand merci pour votre soutien !

## Ce qu'elle fait

- **Planification** — la planche du mois, de la semaine et l'agenda, les fiches d'évènement et leurs séries, les
  réponses de présence, les rappels Discord qui vont avec, et **Mon agenda**, qui envoie les évènements où vous êtes
  présent dans votre agenda personnel.
- **Escadre** — les escadrilles et leurs pilotes, les débriefings de mission tirés des journaux du serveur, et la
  **carte d'opérations** : chaque mission rejouée vol par vol sur un fond de carte ou satellite, avec chaque impact
  d'arme là où elle est tombée.
- **Centre de Commandement** — les membres, les grades et les droits, les escadrilles et leurs livrées, la
  configuration, les sauvegardes, le journal de chaque changement, et le **Serveur DCS** : l'agent qui envoie les
  journaux du serveur, ses ordres et ses derniers envois.
- **Manuel Pilote** — le guide illustré de chaque écran, servi avec l'application.
- **Autres outils** — ouvre [DCS Mission Plan](https://github.com/MirabelleBenou/dcs-mission-plan),
  [DCS Mission Generator](https://github.com/MirabelleBenou/dcs-mission-generator), [DCS Mission Tools](https://github.com/MirabelleBenou/dcs-mission-tools) et
  [DCS Mission Map](https://github.com/MirabelleBenou/dcs-mission-map) depuis l'accueil.

Chaque écran s'utilise sur un ordinateur, une tablette et un téléphone, en français et en anglais, en thème sombre et
clair.

## Un aperçu

*Écrans tirés des données de démonstration des tests (« Example Air Wing »).*

<p align="center"><img src=".github/captures/home-fr.png" alt="Accueil — les trois stations et les autres outils" width="100%"><br><b>Accueil</b> — les trois stations et les autres outils</p>

### La carte d'opérations

<p align="center"><img src=".github/captures/map-fr.png" alt="La carte d'opérations — une mission rejouée, vol par vol" width="100%"><br><b>La carte d'opérations</b> — une mission rejouée, vol par vol</p>

<table>
<tr><td width="50%"><img src=".github/captures/map-profile-fr.png" alt="Un vol — sa trace et son profil d'altitude"></td><td width="50%"><img src=".github/captures/strike-large-fr.png" alt="Une frappe de piste — sur le fond satellite"></td></tr>
<tr><td align="center"><b>Un vol</b> — sa trace et son profil d'altitude</td><td align="center"><b>Une frappe de piste</b> — sur le fond satellite</td></tr>
</table>

<p align="center"><img src=".github/captures/runway-strike-fr.png" alt="Un impact — là où la bombe est tombée, et ce qu'elle a détruit" width="100%"><br><b>Un impact</b> — là où la bombe est tombée, et ce qu'elle a détruit</p>

### Les stations

<table>
<tr><td width="50%"><img src=".github/captures/board-fr.png" alt="La Planche — le mois des évènements de l'escadre"></td><td width="50%"><img src=".github/captures/mission-fr.png" alt="Une mission — le roster tiré des journaux du serveur"></td></tr>
<tr><td align="center"><b>La Planche</b> — le mois des évènements de l'escadre</td><td align="center"><b>Une mission</b> — le roster tiré des journaux du serveur</td></tr>
<tr><td><img src=".github/captures/wing-chart-fr.png" alt="L'escadre — son organigramme"></td><td><img src=".github/captures/squadron-fr.png" alt="Une escadrille — sa fiche d'unité"></td></tr>
<tr><td align="center"><b>L'escadre</b> — son organigramme</td><td align="center"><b>Une escadrille</b> — sa fiche d'unité</td></tr>
<tr><td><img src=".github/captures/pilot-file-fr.png" alt="Le dossier d'un pilote"></td><td><img src=".github/captures/flight-fr.png" alt="Un vol — son journal, tir par tir"></td></tr>
<tr><td align="center"><b>Le dossier d'un pilote</b></td><td align="center"><b>Un vol</b> — son journal, tir par tir</td></tr>
<tr><td><img src=".github/captures/members-fr.png" alt="Centre de Commandement — les membres"></td><td><img src=".github/captures/dcs-server-fr.png" alt="Centre de Commandement — le serveur DCS et son agent"></td></tr>
<tr><td align="center"><b>Centre de Commandement</b> — les membres</td><td align="center"><b>Centre de Commandement</b> — le serveur DCS et son agent</td></tr>
<tr><td colspan="2" align="center">
<table>
<tr><td align="center"><img src=".github/captures/board-phone-fr.png" alt="La Planche sur un téléphone" width="220"></td><td align="center"><img src=".github/captures/map-phone-fr.png" alt="La carte d'opérations sur un téléphone" width="220"></td></tr>
<tr><td align="center"><b>La Planche</b> sur un téléphone</td><td align="center"><b>La carte d'opérations</b> sur un téléphone</td></tr>
</table>
</td></tr>
</table>

## Installation

L'application tourne sous Docker Compose (l'application et PostgreSQL) sur un serveur Linux, et connecte les membres
par une application Discord. Le guide d'installation, en français et en anglais, mène de la préparation du serveur au
premier démarrage, puis aux sauvegardes, aux mises à jour, au dépannage et à la désinstallation. Il est joint en PDF à
chaque release, et en ligne à <https://mirabellebenou.github.io/dcs-squadron-ready-room/fr/>.

## 📄 Licence

[GNU AGPL-3.0-or-later](LICENSE) — libre d'utiliser, de modifier et de partager, usage commercial compris (un service
payant aussi), **à condition de publier le code source de votre version sous la même licence**, services hébergés
compris (article 13). Toute interface doit garder la ligne de crédit « Based on Squadron Ready Room by MirabelleBenou and the 4th VEAW virtual wing » (un terme additionnel de l'article 7(b), voir [`LICENSE`](LICENSE)).

Images, polices et tables de données, avec leur origine et leurs propres conditions : [`ASSETS.md`](ASSETS.md) (en
anglais).

Insigne de la Squadron Ready Room : création originale du projet ; lettrage tiré d'Oswald (SIL Open Font License 1.1), converti en tracés.

## 🙏 Remerciements

- Fait pour la communauté de l'aviation virtuelle de DCS World.
- Polices : Oswald, Zilla Slab et JetBrains Mono (SIL Open Font License 1.1), Special Elite (Apache License 2.0) —
  leurs licences sont dans [`app/static/assets/fonts/`](app/static/assets/fonts/LICENSES.md).
- Vignettes des théâtres dessinées d'après GSHHG (P. Wessel et W. H. F. Smith, LGPL).
- Compagnon de **[DCS Mission Plan](https://github.com/MirabelleBenou/dcs-mission-plan)**, de
  **[DCS Mission Generator](https://github.com/MirabelleBenou/dcs-mission-generator)**, de **[DCS Mission Tools](https://github.com/MirabelleBenou/dcs-mission-tools)** et de
  **[DCS Mission Map](https://github.com/MirabelleBenou/dcs-mission-map)**.

---

*Ce projet n'est ni affilié à Eagle Dynamics, l'éditeur de DCS World, ni approuvé par lui.*
