Mission Map joins the Ready Room with the flight packages and drawings pilots share with each mission, the operations map now draws every flight's track on every theatre, crewed aircraft fly as one flight, and a demo mode opens a read-only visit without signing in.

**Sharing zones in the Pilot Manual**
- The Pilot Manual now shows, on an event's page, where shared work lives: the “Shared work” block and its “Mission map” line. Its sharing annex explains Mission Map in shared mode: depositing flight packages, the shared drawing, “My missions this week”, and what to do when sharing does not work.

**A sharing annex in the Pilot Manual**
- The Pilot Manual has a new annex, “Sharing between the tools”: what passes between Mission Plan, the Ready Room, Mission Map and Discord, who can see it and how long it stays, with a diagram and answers to the most common difficulties.

**Mission Map in the Ready Room**
- Mission Map, the map to keep open while flying, has its tile on the home page. On an event's page, pilots signed up as present or maybe get a "Mission map" line that opens the map of that occurrence in a new tab and shows how many flight packages and layers have been shared for it.

**Demo mode: a read-only visit without signing in**
- A Ready Room started with MODE_DEMO=1 lets any visitor in as a read-only guest, without signing in: every change is refused, Discord sign-in is closed, and nothing is sent out (no Discord messages, no AI writing, no server agent uploads). A banner says it is a demonstration with fictional data. Without the variable, nothing changes.

**Ready for Mission Map: shared flight packages and drawn layers**
- The Ready Room can now keep the flight packages and drawn layers that attending pilots share with a mission, for the coming Mission Map: sign-ups (and maybes) see them, each pilot can update or remove their own, and mission leads can remove any. Up to 30 per mission; they are deleted 30 days after it. Nothing changes on screen yet: shared work stays the only list on the mission card.

**The operations map on every theatre**
- The operations map now opens on Kola, Afghanistan, Sinai, the Mariana Islands, the Persian Gulf, Nevada, the South Atlantic, Normandy and The Channel, as well as Syria, Cold War Germany and the Caucasus; until a theatre's base map is built, the map is drawn on its grid. Iraq still has no map.

**"Warn the mission" is now "Post on Discord"**
- The button that has the bot post a shared work's link in a Discord channel is now called "Post on Discord", and so is every text that names it, in the app and in the installation guide.

**Remove any shared work**
- The event's creator, anyone who can edit every event, squadron leaders and deputies, and administrators now see a mission's shared works and can remove any of them, even when they are not signed up; they still cannot open them. Removing a work, or its automatic deletion 30 days after the mission, also deletes the "Warn the mission" messages posted for it on Discord.

**Warn the mission on Discord**
- On your own shared work, "Warn the mission" has the bot post its link in the Discord channel you choose, mentioning the role you choose or none. Only channels the bot can write to and that you can see are offered, and only roles the bot can mention. A given work can be announced at most once every 15 minutes.

**Mission Plan work shared with the mission**
- The mission card gains a "Shared work" list: pilots attending (or maybe attending) can open in Mission Plan the work that attending pilots have shared, and remove their own. Sharing itself comes with the next Mission Plan update. Shared work is deleted 30 days after the mission.

**The Ready Room reads the next server agent's recordings**
- Recordings from the coming server agent 1.2.0 (log format 6) are accepted and read as today. The scenery objects hit and the height above ground that it adds will be used by later updates; nothing changes on screen.

**The operations map shows the flights' tracks**
- The session map now draws every flight's track over the base map, with 5-minute marks, direction chevrons and callsigns, and the shots, hits, kills, ejections and airfield movements along them. The legend is the filter: who (all squadrons or one, all pilots or one, all AI, none or one), what, and when, with a time slider over the density of events that draws tracks and marks from the start up to it. Hits by the same shooter on the same target within 10 seconds show as one mark with their count. A flight's page opens the map on its pilot. On a phone, the time slider stays under the map, the credits fold into an “i” and the legend closes from a visible button; each track ends in a top-view silhouette of its aircraft, faded once the flight is over, and shots, hits, kills and ejections are drawn in their own colours.

**Map tiles and backgrounds come from a shared service first**
- A new setting, Shared tiles, gives the address of a shared tile service, the author's by default. The DCS map of the suites takes each tile from it first and the Ready Room keeps what it receives; when the service lacks a tile, limits requests or does not answer, the Ready Room falls back to its own tiles, then to DCS Olympus, as before. The operations map reads its backgrounds there too, so every Ready Room shows them, whatever its address.

**The operations map gets its data**
- The session map now receives, from the server agent's recording, where each shot was fired, where each hit and kill happened and where each ejection or pilot loss took place, along with every flight of the session with its side, times and Command Center squadrons. Nothing changes on screen yet: the map that draws them comes next.

**A recording split into parts completes its session**
- The server agent 1.1.0 splits a long or idle recording into several files. Each part now joins the session of the part before it, in order, whatever order they arrive in: a flight that crosses a split stays one flight, and manual corrections are kept. When the server was left empty, the next part opens a new session: one session per flying evening.

**Sessions without any flight are hidden**
- A session where nobody flew (a mission loaded on the server, players connected only as spectators) no longer shows in the mission list, the evening sheet, the home page, nor in the squadron and campaign counts, the Command Center's included; it stays stored, opens from its direct link, and comes back by itself once a flight is added to it.

**Balanced columns on the debriefing screens**
- When one column of a pair is much shorter than the other, the last panels of the left column move under the short one, in reading order; the AQAP stamp still closes the screen.

**Crewed aircraft in debriefs**
- A flight with a crew (F-14 pilot and RIO, Mi-24P pilot and operator…) is now one flight showing each crew member at their seat; it goes to every member's personal record and counts once for squadron and wing totals, past sessions included.
- A crew member who joins during the flight is credited with the time aboard and what happened during it.
- Fixed: boarding another player's aircraft no longer takes the flight from its pilot, and no longer gives one player's callsign to the other's aircraft.

**Flight tracks from the DCS server log**
- Sessions recorded by the server agent now keep the tracks of every aircraft, vehicle, ship and weapon, and where each event happened, ready for the upcoming operations map; past sessions are recomputed once at startup.

## Version numbers

Each release is a GitHub release tagged `RR-V<major>.<minor>.<patch>`:

- **Major** (**x**.0.0): a redesign, or a file format that breaks.
- **Minor** (1.**x**.0): a new tool, screen or feature, or a change visible everywhere.
- **Patch** (1.2.**x**): fixes.

The footer of the home page shows the version the server runs: `RR-V1.2.0` for a release, `RR-V1.2.0+3` for the third update installed on the server since that release.
