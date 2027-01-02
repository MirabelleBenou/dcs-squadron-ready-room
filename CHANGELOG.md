# Changelog — Squadron Ready Room

What changes in Squadron Ready Room, release by release, for the people who use it.

### Version numbers

Each release is a GitHub release tagged `RR-V<major>.<minor>.<patch>`:

- **Major** (**x**.0.0): a redesign, or a file format that breaks.
- **Minor** (1.**x**.0): a new tool, screen or feature, or a change visible everywhere.
- **Patch** (1.2.**x**): fixes.

The footer of the home page shows the version the server runs: `RR-V1.2.0` for a release, `RR-V1.2.0+3` for the third update installed on the server since that release.

## Unreleased

**Shut down the DCS server's machine**
- Administrators, squadron leaders and their deputies can shut down the server's machine from the DCS Server tab: missions stop, DCS closes, the agent sends the .rrlog files, then Windows shuts down.
- With players connected, a 5-minute in-game notice is offered. The order can be cancelled until the notice ends. While it runs, every other order to that server is refused.
- The screen then shows the machine as off, when and by whom, until the agent returns. The Ready Room cannot turn it back on. The agent must be RRA-V1.14.0 or later, with its "Shut down the machine from the Ready Room" box ticked.

**Upload a mission to the DCS server, or delete one**
- From an instance's panel, administrators, squadron leaders and their deputies upload a .miz (100 MB at most) to the DCS server: it joins the server's list without loading. A mission of the same name is replaced only once confirmed.
- They can also delete a mission from the list. What is replaced or deleted stays 30 days in a bin on the server. The current mission cannot be deleted or replaced.
- The DCS Server tab opens to squadron leaders and their deputies who have access to the Command Center; they see the status and the missions, not the other controls. The agent must be RRA-V1.13.0 or later, with its "Control the server" box ticked.

**Prepare a mission in Mission Generator**
- From the sheet of a DCS event, those in charge of the mission (who created the event, squadron leaders and their deputies, administrators) open Mission Generator with the title, the map, the length and the sign-ups already filled in.
- They can hand in the mission from Mission Generator: the .miz is kept with the event, 100 MB at most, for 30 days after the mission. Only those in charge see it, download it or remove it.

**Join a squadron from Discord**
- Command Center, Squadrons: open a squadron and members take its Discord role themselves, from a message posted by the bot or with `/readyroom`. They can join several squadrons and leave one at any time. Off by default.
- Needs the "Manage Roles" permission for the bot, with its role above the squadrons' roles. A role that carries sensitive Discord permissions or Command Center rights cannot be opened.
- A squadron can also be open "on approval": the leader and the deputy get each request as a private message with Accept and Decline, and see them in the Command Center. Without a leader or deputy, requests go to a Discord role you choose.
- When you choose a squadron's role, or the leaders' role, roles managed by a Discord integration, such as a bot's own role, are now marked.

**Many tabs open at once**
- The app stopped answering when about fifteen tabs were open at the same time, all users together. Fixed.

**Open the Ready Room to your whole Discord server**
- Command Center, Rights, Application access: a new option, off by default, lets every member of the Discord server into the Ready Room and the Wing module, without a role. They appear on the roster, as Free Agents, the first time they sign in or answer an event.
- They can read, answer and create events, and upload flights. The Command Center and private events stay closed to them. While the option is on, every member can create events, friends excepted. Members who have not accepted the server's rules cannot enter.

**DCS server: automatic pause, and a mission menu**
- Command Center, DCS server: each instance has an "Automatic pause" setting: DCS setting, never, without players, or on load. It is sent at once, without confirmation. Needs agent RRA-V1.12.0 or later.
- The server's missions are now in a menu, with one "Load" button.
- Once an order is done, the instance shows its effect right away, here and on Discord. "Status pending" means the server has not confirmed it yet.

**Command Center: a single card takes the full width**
- On a tablet held upright, a table with only one card no longer leaves half the page empty. The same goes for a DCS server with a single instance, on every screen.

**Operations map: the route of a flight handed over**
- The planned route also comes from a flight handed over with "Hand over my flight" in Mission Plan. Sharing the whole work as well is no longer needed.
- When a pilot has filed the same flight twice for a mission, the latest one counts.

**Home screen: Mission Generator**
- Mission Generator, which builds and edits DCS missions, opens from the home screen like the other suites. Setup guide §4.3: place its file with the others; without it, the tile opens the public version.
- The five tool tiles share one row, as wide as the three stations; on a tablet held upright, three then two.

**Discord: refusals are shown, and tried again**
- When Discord refuses the `/readyroom` command or a schedule message, the Ready Room tries again every 10 minutes until it goes through. The command used to wait for a restart, and the messages for the 6 a.m. update.
- Command Center, Configuration, "Discord — replies": "Discord status" says what Discord accepted or refused, why, and when the next try is. "Try again" does not wait.
- Setup guide: invite the bot first. Sections 7.6 and 13.4 are brought up to date.

**Prepare a mission in Mission Plan**
- From the sheet of a DCS event, "Prepare in Mission Plan" opens Mission Plan with the title, the map and the sign-ups of the mission already filled in. Work in progress is never replaced without asking.

**Home: your next mission**
- Above the stations, the home page shows your next mission: the date, the map, your answer and how many are present. Answer from there, or open the briefing and the mission map once they are uploaded.

**Squadron: a notebook**
- On a PC or a tablet in landscape, the Squadron module opens as a notebook: two facing pages use the whole screen, with far less scrolling. A tablet held upright shows one page in the same cover. On a very wide screen, the notebook grows with the window, text included.
- In Squadrons, two dividers on the edge of the notebook switch between the order of battle, with the DCS maps, and the organisation chart. In your record, two dividers separate your career from your DCS maps.
- The flight sheet puts what was counted first (summary, loadout, accuracy, kills), then what happened (log, threats), on phones too. A line drawing of the aircraft heads the summary when there is one.
- On a PC or a tablet, a session shows a line drawing of each type of aircraft flown, with its number of flights.
- Missions and Campaigns join the notebook: the list on the left, the sheet of the one you pick on the right; tap it again to open it. Both pages scroll together, and the sheet you pick comes to the top of the screen. On every screen, a mission takes one line, with the outlines of its aircraft.
- Administrators delete a mission from its sheet, or from "Edit" in the session: the bin leaves the list.
- Columns, bars and headings line up from one block to the next, and a photo never covers a line of text.
- The F-104 joins the aircraft of squadrons and sign-ups, with its drawings. Debriefings count a destroyed F-104G as an aircraft instead of an unknown type, in past sessions too.
- In a list of aircraft flown, the names stay aligned when an aircraft has no drawing.

**Mission Plan: photos of points**
- The Ready Room can keep the photos a pilot attaches to a point of the Route Planner, and shows them to members only. Location and camera data are removed from each photo. A photo nobody opens for 180 days is deleted. Mission Plan will use it in a coming version.

**DCS server: the agent version, instance by instance**
- The "Agent version" box is redrawn: one line per subject, and the version running in each DCS instance, with what a new one is waiting for: a mission, or a start of DCS. It needs agent RRA-V1.11.0 or later.
- "Switch to" designates a release and installs it within 5 minutes, without interrupting the running mission. "Update now" no longer waits for the hourly check.
- On Discord, `/rr-agent version` answers at once, with the server and each instance.

**Easier to read and to reach**
- In a mission report, each flight in the roster opens from the keyboard: the pilot's name is a link.
- On a large screen, the Command Center tabs are written in full.
- Command Center, change log: on a tablet held upright, the cards have the same width and stay on the screen. On every screen, a long value wraps instead of running over the edge.
- Command Center, Configuration: each group of settings has its own box, folded at first, with a summary of what is filled in.
- On a screen 1,600 pixels wide or more, each Command Center page fills the window on a single sheet: the list on the left, what you can change on the right. On a very wide screen, the text grows with the window, as in the notebook.
- The form that creates a campaign shows a title above each field.
- On a phone, the Wing's pages gain width, and the home screen shows its three stations at once on small devices.
- The theme menu says what "System" does.

**Planning: easier to read**
- On a large screen, The Board and "Upcoming" share a single sheet; on a very wide one, the text grows with the window.
- On a large screen, a title in the month is never cut through its letters: it ends with "…", and the full title shows on hover. When a day holds more events than fit, "+2" next to its number counts the others.
- If The Board or the Weekly Table cannot load, the screen says so and offers "Retry", instead of an empty month.
- On a tablet held upright, the Weekly Table shows its cards in two columns.
- In the dark theme, "absent" is readable everywhere.

**Squadron: altitudes in metres and feet**
- The flight sheet, the altitude profile and the wrecks on the operations map give every altitude in metres and in feet.
- An aircraft that touches the ground again on take-off no longer gets a landing profile.

**Flight sheet: landing profile**
- "Landing profile", in the flight log's header, shows each landing: height, ground speed and, on a known runway, the offset from the centreline, down to touchdown. The last kilometre for a helicopter, the last three for a plane.
- Touchdown speed, distance from the threshold, offset and average descent are given as facts, without a score. Heights read in metres and feet, speeds in km/h and knots. It needs the DCS server log; runways are known on Caucasus, Germany Cold War and Syria.

**Phone and tablet: no more empty scrolling**
- A page that fits on the screen no longer scrolls: its height follows what the browser's bars leave visible.
- On a tablet held upright, the Board no longer keeps an empty strip under the last event.

**Event sheet: PDF briefings**
- A pilot marked present can send a briefing from Mission Plan's Briefing Generator to the event sheet. Everyone signed up as present or maybe opens it there, in a new tab.
- "Post on Discord" attaches the PDF to the bot's message: anyone in the channel can open it. The bot needs the "Attach Files" permission; channels where it lacks it are not offered.

**Event sheet: a clearer layout**
- One order for everyone: your answer, the description, the briefings, the shared files, then the roster. On a phone, the briefing shows as soon as the sheet opens.
- "My choices" folds into one line that sums them up; it opens by itself after a first answer.
- Every shared file now uses the same line, the mission map included.

**DCS server: control the missions**
- Command Center, DCS Server tab: pick an instance to pause, resume, restart or stop its mission, or to load another one from the server's list. Requires agent RRA-V1.11.0, with "Control the server from the Ready Room" ticked.
- With players connected, a notice shows in the game first: 1 minute by default, 5 minutes or none. The order can be cancelled during the notice.
- On a large screen, the tab uses the full width.
- On Discord, `/rr-agent missions` opens the same controls in a message visible to the requester only: buttons to pause, resume, restart or stop, a menu to load a mission. The message follows the order through to its result.

**Operations map: the planned route**
- Pick a pilot: the route from the Mission Plan work shared on that day's event is drawn under the flown track. A table gives, for each point, the planned and actual times, the difference and the closest distance.
- "Hide" takes the route off the map; the choice stays on the device.
- The Ready Room finds the route by the DCS group name, then by the track. The flight's pilot, squadron leaders and admins can pick another one. Routes from a private event only show to the pilots signed up for it.

**Operations map: two satellite views**
- "DCS sat" (our captures of the game, Syria for now) and "Real sat" (Esri's imagery, on every theatre) sit next to "Map". "DCS sat" is greyed out where there is no capture.
- The real imagery goes from Esri to the pilot's browser, only once "Real sat" is chosen. If Esri does not respond, the map goes back to "Map" and says so.

**Operations map: terrain relief**
- "Relief", in the legend, lays the terrain shading read in DCS over the map and the satellite photo (Syria, GermanyCW and Caucasus).

**Operations map: base map intensity**
- A slider in the legend softens the background, from 100% to 20%, so the tracks stand out. The map and the satellite photo each keep their own value, on the device.

**DCS server: remote diagnostic**
- Command Center, DCS Server tab: "Request a diagnostic" asks the agent for a report. The last five per server can be read on screen or downloaded, without access to the server. Requires agent RRA-V1.10.0.
- An instance whose status is unknown now says why: waiting for the next mission, DCS no longer responding, and so on.

**Operations map: gun bursts**
- Every gun burst now shows on the map, with a dashed line to its target that fades during playback. A click on the mark gives the number of bursts and their targets, and shows every line.
- A pilot's line only appears when the burst hits: the log does not say what a pilot aims at.

**Operations map: smoother playback**
- Aircraft, ships and vehicles now glide between two recorded points instead of jumping.

**Several DCS servers: the screen**
- Command Center, DCS Server tab: "Add a server" gives each DCS server its name, its token, its designated agent version and its orders. Rename it, replace its token or remove it from the same place.
- The Battleground drawings come from the server you choose. The last files received and the orders name their server.
- With a single server, the screen stays as it was. The theatre and date of a received file now sit under the mission.

**Agent 1.9.0**
- The messages no longer mention the two boxes the agent dropped. The screen says whether the agent allows server control.

**Several DCS servers: the Discord command**
- With two DCS servers or more, `/rr-agent` asks which server an order is for and suggests their names as you type. Its replies and the log name the server.
- `/rr-agent statut` shows every server under its name. With a single server, nothing changes.

**Several DCS servers: the groundwork**
- The Ready Room can now keep one token, one designated agent version and one order queue per DCS server. Nothing changes on screen yet: adding a server comes in the next versions.
- An order reaches only the server it is meant for.

**The bundled HTTPS proxy no longer logs the secret "My calendar" address**
- Option A of the guide: when the application is down or updating, Caddy used to write the full address in its errors. It now writes `/agenda/***`.
- After updating, run `docker compose up -d` once.

**The DCS map no longer waits for a tile server that is down**
- Route Planner: when the DCS Olympus server stops answering, a missing map tile is reported at once instead of after 8 seconds. The Ready Room tries again every 5 minutes.
- While that server is slow or down, the rest of the Ready Room keeps its normal speed.
- Tiles already kept on the server always show immediately; their update is checked afterwards.
- Operations map: a new edition of the satellite tiles shows as soon as it is online, instead of up to a day later.

**Access check: why a member stays a Free Agent**
- Command Center › Members › Access check: for a member without a squadron, a line lists what keeps their record: administrator, application access, friend role or friendly squadron.
- In English, the subtitle of the Command Center screens is no longer in French.

**The operations map no longer gives away enemy units**
- Enemy ground units and ships only appear on the map if they were targeted: by a shot, a hit, a kill, or an air-to-ground weapon that came down within 200 m. Aircraft and helicopters are still all shown.
- Applies to past sessions too, for everyone, without recomputing them.

**The DCS server's status, at a glance**
- DCS server tab: a band sums up the server (status, instances running, missions running, missions paused, players), and a card per instance gives its mission, its status, since when and the number of players. Player names are never sent.
- The tab refreshes itself. On large screens, the agent's token, version and files move to a second sheet.
- New Discord command /rr-agent statut: the same status, for every member with access to the Ready Room. The reply is visible to the requester only.
- Requires agent RRA-V1.8.0 or later, with "Send the server state to the Ready Room" ticked.
- Pilot Manual: figure A-2 and section A-9 brought up to date.

**DCS server: no more agent version reminders**
- The DCS Server tab and the Discord bot no longer state which agent version a feature requires. When a feature is not available on a server, they say so.

## RR-V2.0.1 — 2026-12-20

**The operations map: an impact stays where the weapon came down**
- An air-to-ground weapon's impact is now always drawn where the weapon came down, never on what it hit: a Durandal that broke runway lights is no longer moved onto a light, and the runway it came down on is counted from its own point.
- A red disc still marks a hit: a weapon that came down on a runway, or within 15 m of a vehicle, a facility or a building.
- What a weapon hit is drawn apart, at the time of the hit: a cross for an object destroyed, a ring for an object only hit; the "Objects hit" line of the panel hides or shows them. The impact's card lists what it destroyed and hit, with the distance.
- All sessions are recomputed once.

## RR-V2.0.0 — 2026-12-20

**The operations map takes the whole screen**
- The operations map now fills the screen under the top bar: the session's label sits on it at the top left, the legend and filters panel on its right, where it can be folded away, the "When" bar runs along its bottom and the altitude profile opens above it with its own button. The zoom, compass, Map / Sat and credits buttons take the look of the app's buttons, at 44 px.

**The operations map plays back and shows a pilot's altitude**
- The operations map can now replay the mission: a play button at the top of the time bar moves the slider on its own, ten, thirty or sixty times faster than the flight, and stops at the end; taking the slider by hand pauses it. When a pilot is chosen, their altitude profile above sea level shows under the map, with the slider's time marked on it.

**The operations map fills large screens**
- On a computer or a tablet held landscape, the operations map and its panel now take the whole width of the window and the height of the screen, where they used to stay in a narrow frame in the middle; phones and upright tablets are unchanged.

**The operations map: zoom by gesture, an overview button, the map view first**
- The + and − buttons are gone from the operations map: zoom with the mouse wheel, a pinch, a double-click or double-tap, or the keyboard; the new "Overview" button reframes the map as it first opened, in one click or tap.
- The operations map now opens on its "Map" background, even on a theatre that has a satellite photo; "Sat" is one click away.

**The operations map: one label per pilot, a head for ships and ground vehicles**
- Each pilot now has a single label on the operations map, on what they have in hand at the cursor’s time: their aircraft, their parachute after an ejection, or the place where they were killed. A pilot who took off again after a crash no longer leaves a label on every flight; departure and arrival times are in the track’s card.
- Ships now show a hull at the head of their track, turned to their heading, and ground vehicles a small square.
- Ejection and pilot-killed marks are drawn above wrecks, and screen readers announce the map as "Operations map".

**Sides, flights and labels on the operations map**
- On the operations map, blue and red are now the DCS coalition colours, brightened in the dark theme; the colour tells the side, the symbol tells the object. Each human flight has its own letter and line pattern, listed under "Human flights" in the legend, where any flight can be unticked; the AI keeps its thin dashed line. Labels are short by default (letter and callsign at departure), full when zoomed in or with "Full labels", and no longer overlap.

**The operations map uses your labels**
- In the operations map's pop-ups, wrecks, AI shooters, aircraft at airfields and weapons now show the labels set in the Command Center's Reference lists, as the flight's log does; without a label, the name the server knows is kept.

**"Map / Sat" fits its buttons on a touch screen**
- On the operations map, the background switch now reads "Map / Sat". On a tablet or a phone, each of its buttons takes the width of its label (44 px at least): "Satellite" no longer overflowed its button and got cut off at the edge of the map.

**Airfields of DCS 2.9.32 on the operations map**
- The operations map now knows the airfields DCS 2.9.32 added to Cold War Germany (Ahlhorn, Bremerhaven, Lahr, Stuttgart and sixteen more) and to Kola (Hasvik, Honningsvåg, Vardø): take-offs and landings there are placed on the map.
- When a mission log does not name its theatre, the Ready Room now recognises any theatre from the airfields the log names; an airfield name shared by two theatres (Syria and Sinai, Normandy and The Channel) counts for neither.

**Planning: "My calendar", the events you attend in your own calendar**
- A "My calendar" button in the Board's toolbar gives each pilot a personal, secret address (.ics) to add once to Google Calendar, Apple Calendar or Outlook.
- The feed carries the occurrences the pilot answered Present to (and Maybe, if ticked), from 30 days back to 90 days ahead; answers, changes and cancellations follow at each refresh of the calendar app.
- "New address" replaces the address and the old one stops answering; "Turn off" stops the feed. The address is shown once and stored hashed.
- Pilot Manual: section 1-1 describes "My calendar".

**Agent orders from Discord, and an "Agent control" right**
- New Discord command /rr-agent: rrlog, maj and version post the same orders as the DCS server tab. The reply, visible to the requester only, is completed with the agent's result.
- Rights: "Agent control" picks the Discord roles allowed to send orders, on Discord and in the DCS server tab. Ready Room administrators always can; on Discord, Discord server administrators too.
- A role with this right that enters the Command Center sees the DCS server tab reduced to the orders.
- Pilot Manual: figure A-1 and section A-9 brought up to date with the DCS server tab and the orders.

**Command Center: a DCS server tab, with orders to the server agent**
- The DCS server block leaves Archives for its own Command Center tab, "DCS server", for administrators: agent token, orders, agent version, files received.
- Three orders to the agent: send the .rrlog files, check for updates, read the agent version. The agent fetches them on its next call (agent RRA-V1.7.0 or later, "Accept commands from the Ready Room" ticked). The tab shows whether the agent is listening, and the last 20 orders with their result.
- An order not fetched within 15 min expires. An order fetched with no result within 10 min shows "No reply".
- On a phone, a mission name in the files received no longer runs under its label.

**The operations map opens to screen readers; a readable Save button in Command Center references**
- Screen readers now reach what the operations map holds: the map is announced once, as "Operations map", and its markers, info sheets and controls are no longer hidden.
- The button that closes a map info sheet is now named in the app's language.
- In Command Center references, the Save button shown while editing now has dark text on amber, like the other main buttons, instead of red text that could hardly be read.

**Command Center on a tablet held upright: values stay beside their labels**
- On a tablet held upright, the Command Center's squadron names, counts and action buttons now stay in the value column beside their label, as on a phone.
- On a phone and on a tablet held upright, a role with several duties under "What it does here" in Rights lists them one under the other, beside the label.

**Series edits clean up Discord, and the sheet names its creator**
- When you change a series so that some of its dates disappear (an earlier end, other days, another rhythm), the "Post on Discord" messages of the files shared on those dates are now removed from Discord too; the dates that stay keep theirs.
- An event sheet opened straight from its link now shows who created it by name, no longer by a number.

**The phone and the tablet, finished**
- On the phone and on a tablet held upright, the page footer now stays above the bottom bar, and in the Command Center a field, a key or a long name no longer drops under its label.
- On a touch screen, checkboxes and radio buttons are bigger and the whole line ticks them; an error message now stays on screen for at least 5 seconds, and the message that follows waits for it.

**Wrecks appear when they are destroyed**
- On the operations map, a wreck now shows only from the time of its destruction as you move the "When" slider, like shots and hits; a wreck whose time is unknown stays visible from the start.
- A shot-down aircraft now also appears at the time of its kill, even when its ejection is recorded a few metres from its wreck.

**The tools open faster**
- Mission Plan, Mission Tools and Mission Map now open quicker, most of all when several pilots open them right after an update: each tool is prepared once on the server instead of on every visit.

**Weapon impacts on runways**
- On Caucasus, Germany Cold War and Syria, the air-to-ground weapons that came down inside a runway's outline are now counted per runway in the flight's log, under its destructions and the session's, and the map card of such an impact names its runway; a weapon that hits a runway light marks its impact there. This replaces the runway hit counted from destroyed runway lights. The map card of an impact no longer carries a note on how its point was found. All past sessions are recomputed once.

**The strike on the satellite photo**
- The operations map now opens on the DCS F10 satellite photo where the theatre has one (Syria today), with a Map / Satellite switch, and marks where each air-to-ground weapon came down: on the target it hit, on the ground, or at its last known position. Impacts can be filtered like the other events. All past sessions are recomputed once.

**The evening's debrief folds away**
- On a past event's sheet, "The evening's debrief" now folds into a single line as soon as the evening has two sessions or more, giving their number, their total duration and their number of flights; a tap unfolds the list, which stays open while the sheet refreshes. The block now spans the full width of the sheet's header.

**Shared files: two clear ways in**
- In an event's shared files, the mission map line now stands in its own box with a single highlighted "Open in Mission Map" button, and Mission Plan works are listed under "Flight Leads' work", one line each with the author's callsign, day and time and "Open"; "Post on Discord" and "Remove" move into a "⋯" menu on the line, which keeps the keyboard focus and stays open when the list refreshes.

**Battleground drawings: pictures**
- The Ready Room now keeps the pictures attached to Battleground drawings (sent by DCS server agent RRA-V1.5.0 or later) and serves them to members with the layer, so Mission Plan can show them. Only the pictures of the latest layer are kept, 256 MiB at most.

**Small controls are easier to tap on a phone**
- On a phone, small controls now offer a 44-pixel target without changing how they look: the Debrief's campaign links, ribbons and participant rows, the close buttons of the Upload and Mission report windows, the language switch, the credit link of the home page, the remove buttons of choice chips, the mission type chips and the Pilot Manual's table of contents; a squadron's unit file without a badge no longer keeps an empty space before its title.

**The Command Center fits a phone**
- On a phone, the Command Center lines up: labels and values keep their columns, action buttons stay in the value column, a squadron's badge moves to the end of its row, checkboxes sit beside their labels, and folding sections share one shape, their summaries wrapping instead of being cut; across the app, the page footer now sits at the bottom of the screen, above the bottom bar.

**Shared files say what they are for**
- In an event's shared files, the mission map now sits under "For the flight" and each Mission Plan work under "Preparation", named after its author with its day and time; packages and layers are no longer listed one by one (they are in Mission Map), "Remove" becomes a discreet link, and admins get a folded "Packages and layers" list to remove them.
- On the home page, the language switch in the wheel menu sits evenly in its pill.

**The event window fits a phone**
- On a phone, an event's window now gives most of the screen to your answer: the type icon sits beside the category, the title uses the full width, the date, "Recurring" and the attendance count share one line, and the bottom bar holds the scope choice, Delete and Edit on a single row; the cross closes the window.

**Pictures on the home page and the mission report**
- On the home page, each station shows its picture above a paper label that says what it holds, and the three cards stay aligned even when a name takes two lines; "Operational" is gone, and on a phone the three stations fit on the first screen, one per line. The mission report gets a taped photo, the same one each time for a given mission.

**The Weekly Table without inner scroll bars on a PC**
- On a PC, the Weekly Table scrolls with the page instead of inside its tables, and its headers stay solid on the paper sheet.

**Scheduling in the file style; Upcoming on its own sheet**
- The Board and the Weekly Table now sit on the same paper sheet as the Command Center. On a PC, Upcoming is its own sheet beside the Board, and an event title too long for its line moves to the next one instead of being cut.

**The version moves into the settings menu; a wider Command Center on PC**
- The small version badge at the bottom right of the modules is gone. The settings wheel now shows at every screen size, with the version last in its menu; on a PC, language and theme move into that menu too. On a PC, the Command Center sheets are as wide as the Squadron files.

**The Command Center in the squadron-file style**
- Each Command Center tab now sits on a plain paper sheet with a title block, like the Squadron files. The Squadron files lose their inner double frames, and "Upcoming" on the Board uses the same title font as the other panels.

**More even spacing across the Ready Room**
- Margins, padding and gaps now follow one scale of seven steps, from 4 to 32 pixels, in the app and in the Pilot Manual. Most spacings move by one or two pixels; nothing else changes.

**Clearer buttons and error messages, and better screen-reader support**
- In every window and form, Cancel or Close now sits on the left and the main action on the right, highlighted; on a phone the main action spans the full width at the bottom. When a page cannot load, it says so in the same way everywhere, with a Retry button. Screen readers hear every button in the chosen language, each screen has one main title, and a “Skip to content” link comes first when moving with the keyboard. When the system asks for reduced motion, the Ready Room drops its transitions; the operations map can still be played back. A section header that has the focus keeps it when its content refreshes.

**The Pilot’s Manual follows the Ready Room’s layout and text sizes**
- The Pilot’s Manual now changes layout at the same screen widths as the Ready Room: a tablet held sideways gets the full layout, and the language and theme settings sit in the bar from 1,600 pixels wide. Its text uses the Ready Room’s seven sizes, never below 12 pixels, and its colours match the Ready Room’s in both themes. The buttons of its bar are read aloud in the chosen language, and the glossary now says “La Planche” and “The Board”.

**Tablets get the full layout and larger touch targets**
- On a tablet held sideways (1,024 pixels wide and more), the Ready Room now shows the full layout: the month grid and the week columns of the Board, the attendance matrix of the weekly board, and the operations map beside its controls. On any touch screen, every button, field and control you tap is now at least 44 pixels high, whatever the screen size; with a mouse, nothing changes. The small entries of the month grid stay as they are.

**Colours are easier to read**
- Every coloured text and line in the Ready Room and the Pilot Manual now stands out clearly from what it sits on, in both themes: some greens, blues, purples, reds and ambers are a little lighter at night and a little darker by day. In the dark theme, the "shot down" tag of the pilot file is now written in white on its red, and the red tags and labels have a brighter outline.

**Text is easier to read**
- Every text size in the Ready Room now comes from one scale of seven sizes, and nothing is smaller than 12 pixels: the small labels of the pilot file, the weekly board and the Command Centre grow a little, while a pilot's callsign stays large. In the Command Centre on a phone, a long label now wraps instead of running into its value.

**The light theme is called Light**
- In the settings, the light theme, until now named "Greaseboard", is now simply "Light" ("Clair" in French), next to "Dark" and "System".

**Attaching a flight by hand says what it entails; detaching undoes it**
- Before attaching a flight to a member, a confirmation now says which name will be retained, whether the flight's DCS account will be linked (and taken from another member if so), and how many other missions will be recalculated.
- Detaching a flight that was attached by hand now also undoes the retained name and the DCS account link that attachment set, giving the account back to its previous member, unless they have changed since; the confirmation says what will be undone. Attachments made before this version keep the former behaviour.

**The pilot record's error follows the language switch**
- When the pilot record could not be loaded, switching language now translates its message too.

**Battleground drawings in Mission Plan**
- With the new Battleground drawings setting (Configuration, Suites), the Ready Room receives from the DCS server agent the drawings your coalition makes in DCS Battleground and shows them to members in Mission Plan's Route Planner. Only the latest layer is kept; Archives › DCS server shows when it arrived. Off by default.

**Runway hits in the session's destruction summary**
- The session's destruction summary now shows its flights' runway hits under the bars, as each flight's summary does, still outside the kill count.

**Destroyed buildings and runway hits count in a flight's results**
- When the DCS server log of the Ready Room agent 1.2.0 or later names the map object destroyed, buildings now count as ground kills in two new categories, Airfield facilities and Buildings, also among the wrecks and on the operations map; trees, walls, fences and small objects still do not count. A pass that destroys runway lights shows as a runway hit in the flight's log and under its destruction summary, outside the kill count.

**A flight's summary also gives its greatest height above the ground**
- Under the maximum altitude above sea level (ASL), the Flight summary now shows the flight's greatest height above ground level (AGL), read from the DCS server log of the Ready Room agent 1.2.0 or later; earlier flights show the altitude as before, and the Pilot Manual says so.

**DCS map names stay in English**
- DCS map names read the same in both languages, as in the game: the mission debrief no longer translates them, and a browser's automatic translation leaves them as they are.

**Clearer on a phone, plainer for pilots**
- On the home screen, the settings button stays at the top right while you scroll and also picks the language; in the modules, the version now sits in the settings menu (at the foot of the page on wide screens only); on a phone, a report's stamp no longer covers its title, and pages end clear of the round + button.
- Pilots no longer see "needs recompute", which only administrators can act on; side markers are named and explained in the mission's highlights; avatars show the initial and number after squadron tags; carried weapons use the weapon labels, and Reference data lists them; the Record says when an account has none and offers Retry on other errors; the Command Center names a missing Discord role, says when no roll call has been made yet and shows No in the Admin column.

**The DCS server's update mode, made plain**
- When a DCS server lets the Ready Room manage its agent, the server mode is now Manual (the default: the update starts from the Ready Room with “Update now”) or Automatic; both settings stay greyed out until a version is designated, and a release newer than the designated one is pointed out, ready to designate in one click.

**The Ready Room can update the DCS server's agent**
- In Command Center › Archives, the DCS server block shows the agent version the server reports, its mode and where its update stands; an administrator designates the version to install, chosen among the agent's official releases, and, if the server allows it, sets its mode or has it update at its next call.

**The Board reads better and an answer can be taken back**
- The month grid shows an evening's title on two lines, and its events can be opened from the keyboard; the weekly table marks its counts with ✓ ~ ✗; absences read better in the dark theme and gold in the light one; on a touch screen, the toggles, filters and form fields are 44 px high.
- Tap your answer again to withdraw it, and a line under the answers says where it stands; an evening nobody has answered says so; saving an event with a missing or wrong field says which one, under it, and a new event starts on today's date; closing an event you are editing asks before discarding your changes, then goes back to it; an open event no longer reappears over the weekly table; Upload stays greyed out until a file is added.

**Deleting an event or cancelling a date also deletes its Discord posts of shared work**
- The messages posted with Post on Discord are now deleted when their event is deleted, and as soon as their date is cancelled, as they already were when the work was removed; a cancelled date's shared files are still kept until the usual clean-up.

**The mission sheet lists Mission Map packages and layers**
- The Shared files block (formerly Shared work) now lists the flight packages and layers dropped from Mission Map alongside Mission Plan work, each with its type; whoever shared one, or anyone responsible for the mission, can remove it from there, even without being signed up.

**In demo mode, the Record tab shows a designated pilot's record**
- A demonstration instance can name a profile with the new optional DEMO_DOSSIER_PROFIL setting: the guest then sees that pilot's personal record in the Record tab, read-only, instead of an error; without it, nothing changes. A guest no longer sees the button to change the declared DCS maps.

**A flight's fuel is shown as a share of the fuel at take-off**
- The Loadout panel of a flight now gives the fuel used as a share of the fuel on board at take-off, external tanks included, so it no longer goes above 100 % with external tanks; the Pilot Manual says the same. Flights already computed are recomputed when the update starts.

**A member can belong to several squadrons, and reserve squadrons**
- A member now belongs to every squadron whose Discord role they hold: one active squadron at most, and any number of reserve squadrons. They appear under each of them on the planning views, the order of battle and the Command Center, and their record shows all their squadrons. The leaders and deputies of each of their squadrons, and the administrators, manage them. A flight counts for the squadrons of the pilot that fly its aircraft type; when none does, it counts for the pilot's active squadron, and always once for the wing. A member holding the roles of two active squadrons is flagged on the Members screen of the Command Center.
- An administrator can mark a squadron as a reserve squadron on the Command Center. A member who belongs only to reserve squadrons receives no Discord reminders and is not counted by the daily roll call.

**An aircraft identifier reused by DCS gives the new pilot their own flight**
- When DCS gives a newly spawned aircraft the identifier of one that has left the mission, the Ready Room now starts a new flight for the pilot born in it: their take-off, shots, kills, hits and ejection no longer land on the previous pilot's flight. Its aircraft type shows as unknown until the server agent records it, and its highest altitude comes from the positions of its events. Sessions already recorded are recomputed.

**The hosting guide's overview diagram**
- The overview diagram now shows the shared service (our F10 tiles, basemaps and airfield charts, with its address), the tile cache and Mission Map; the text under it says the same.

**Mission Map in the hosting guide**
- The hosting guide now covers Mission Map alongside Mission Plan and Mission Tools: downloading it into the suites folder, keeping it up to date, and what it gains when the Ready Room serves it.

## RR-V1.3.0 — 2026-12-10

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

## RR-V1.2.0 — 2026-12-05

The debriefing now reads the DCS server's own log instead of the ACMI, friendly squadrons join the wing, events can be private, friends sign up through the bot, and each session gets a map of its destructions.

**Installation guide: language switch and side columns**
- On the home page of the online guide, the language switch now leads to the guide in the other language instead of the root of the website.
- The navigation on the left and the table of contents on the right now stand apart from the text, on a light background with a dividing line.

**Mission weather and theatre from the DCS server log**
- When a mission comes from the DCS server log, a line under the session title gives the theatre, the in-game date and time, then the weather: surface wind (the direction it blows from), temperature, QNH, clouds and visibility, plus fog, dust and turbulence when active, in metric and imperial units.
- Weather values that the log leaves blank or unreadable are left out of that line, rather than read as a clear sky or a zero visibility.
- The Map button now relies on the theatre named in the log rather than guessing it from airfield names.
- In the mission list, the ACMI / No ACMI stamp is left out when the mission comes from the DCS server log.
- The maximum altitude in the flight summary now reads in metres above sea level (m ASL).

**Fuel, loadout and exact flight time from the DCS server log**
- When a mission comes from the DCS server log, each flight sheet gains a Loadout section: the fuel used, as a share of internal fuel (it can exceed 100% with external tanks), then, weapon by weapon, what was loaded, fired and brought back, rearming between sorties included.
- The flight summary then shows the time actually spent in the air, take-off to landing, with the number of sorties when there are several.
- A touch-and-go, or any landing followed by a take-off less than two minutes later, no longer counts as a new sortie, as in the flight log; the time on the ground is not counted as time in the air.

**The DCS server log replaces the ACMI**
- When a mission's DCS server log is authoritative, an uploaded ACMI is kept but no longer read. A unit destroyed without a named author is credited to the unit that hit it last, according to the server log, and the ACMI no longer has a line in the Sources block.
- On a flight attached by its DCS account, the button that unlinks the account now reads "Forget this account".

**Friendly squadrons**
- On the Command Center's Squadrons screen, an administrator can mark a squadron as friendly: it stays out of the wing's order of battle, roster and statistics, and can neither be put to sleep nor deleted while marked. If it has members, a note counts them; they then leave the wing and become its pilots, unless they keep portal access or another squadron's role, and its leader and deputy lose their rank.
- Friendly pilots answer events with the Discord bot's buttons, without portal access, and appear under their squadron's name on the event sheet, in the weekly table and on debrief slips; a pilot who also holds a wing squadron's role belongs to the wing.
- A private event can admit friendly squadrons, none by default; removing one, or removing a squadron's friendly mark, removes its pilots' upcoming answers after a note that counts them.
- The roll call names friendly pilots with their squadron: one who moves to a friendly squadron, or leaves it after losing its role, is reported as such, never as a Free Agent or as leaving the roster; one who leaves moves to the archives like any departure. The Rights screen no longer lists friendly squadrons among the squadrons that need a leader.

**Weekly attendance table title centered**
- On the widest screens, the title of the weekly attendance table is centered, like the titles of the other screens.

**Up to eight aircraft per squadron**
- A squadron can declare up to eight aircraft in the Command Center (four until now). In the Wing screens, its aircraft silhouettes wrap onto a second line when they no longer fit on one.

**Friends sign up through the bot**
- A member whose only role is a friend role can now answer events with the Discord bot's buttons, and appears as a Free Agent; that role still does not open the portal, and private events stay closed to it.
- The Command Center's Rights screen lists friend roles in its table of Discord roles, even when no known member holds them, and shows "no known member" instead of 0.
- When you edit a single date of a recurring event, the form says whether the series is private, which only changes for the whole series.

**Maximum altitude and speed from the DCS server log**
- When a mission comes from the DCS server log, each flight shows its maximum altitude and, new, its maximum ground speed (in km/h and knots), taken from the positions the server recorded every two seconds; a Tacview ACMI is no longer needed for them.
- The mission's title, time and duration also come from the server log; an uploaded ACMI no longer overrides them.

**The DCS server log, version 5**
- The Ready Room reads the DCS server log written by agent 1.1.0 (format version 5), which until now was received and then refused. The map objects this version describes (buildings, trees) still count for nothing in the debrief, as before.

**Foldable boxes in the Command Center**
- The boxes of the Members, Rights, Archives and Configuration screens fold behind their title, as in Mission Plan: a folded box shows a one-line summary, and an icon at the right of each title folds or unfolds all the boxes of the screen. Everything is folded on the first visit; the browser then remembers what you opened. Tables and forms do not fold.
- The planning reminders box follows the same pattern: its recipients and refused DMs are now inside the box, and its summary counts the pilots behind and the recipients.

**Private events**
- An event (the whole series) can be made private: holders of the friends roles, declared on the Command Center's Rights screen, and guests no longer see it or answer it; administrators always do. A "Private" tag shows it to everyone else.
- The bot announces private events in an optional Private replies channel, set in the Discord group of the Configuration; without it, they go to the Replies channel. Changing either channel moves the messages, whose order is kept channel by channel.
- Making an event private removes the friends' upcoming replies; each is told by a DM from the bot, and the editor sees the count. The two-week digest leaves private events out.

**Weapon names from the DCS server log**
- Missions read from the DCS server log now name weapons as the pilots' debrief.log files do, for instance "9M120 Ataka (AT-9 Spiral-2)" instead of "Ataka_9M120"; sixteen weapons are matched so far, the others keep the server's name.

**The Sources block when the DCS server log is authoritative**
- When a mission comes from an authoritative DCS server log, its Sources block shows the server log first, notes how many uploaded debriefs it replaces, and says what the ACMI is still read for; the uploaded debriefs no longer have a line or a "Move…" button, and the "Mission documentation" gauge is hidden.
- The DCS server log can no longer be moved to another mission; it follows its mission when merged, two missions that each have one cannot be merged, and deleting its mission keeps the log file on the server.

**Identifying a pilot the first time**
- A pilot's debrief.log now prevails over a linked DCS account, the account over a retained name, and a retained name over a mere likeness of names; an administrator's gesture still prevails over all. A debrief.log also retains its flight's DCS account when no one holds it.
- When a debrief.log contradicts an account linked to another member, the flight goes to the uploader and its sheet shows "Contradiction" to administrators, who move the account or keep the link.
- The session lists its pilots by member name, with the DCS name underneath, and counts the flights still to identify. Administrators add or remove a member's DCS names from the member's sheet, without waiting for a flight.

**Flights from the DCS server log are complete**
- A flight read from the DCS server's log is now complete: no "Reconstructed" or "Incomplete" mark, its precision counts in the pilot's file, and the mission's documentation gauge fills up. A new badge, "Server log", says where the flight comes from.
- The server's log is authoritative whatever its version, as long as the agent did not stop recording; the pilots' debrief.log files stay attached and listed.
- When the agent stopped recording during a mission and no debrief.log was uploaded, only the flights that ended before it stopped are complete.

**Pilots recognised by their DCS account**
- A player on the DCS server is now recognised by their DCS account: once a flight is attached to a member by a retained name or by an administrator, the member's next flights follow that account, even under another callsign.
- The member's sheet shows the linked DCS account (the names seen and the start of its identifier) to the member and to administrators; an administrator can unlink it.
- "Forget" on a flight attached by the DCS account unlinks that account.

**Discord messages show each reader's own time**
- Session messages and the weekly digest give the date and time in each reader's own time zone, followed by a countdown ("in 3 days"); the digest footer says so.
- When Discord refuses a message, the log gives Discord's reason (no access to the channel, or a missing right), and the guide makes the bot's rights on the Replies channel a setup step.

**The DCS server's log feeds the debriefing**
- When the squadron flies on the DCS server, the Ready Room reads the log the server sends after each session: shots, hits, kills, take-offs and landings of every participant, without waiting for pilots to upload their debrief.log.
- A session already created from pilots' files picks up the server's log, which takes precedence; the pilots' files stay listed. Logs from earlier versions of the server agent, or interrupted logs, are kept without changing the figures once a pilot has uploaded a file.
- In Archives, the "DCS server" block shows whether each received log has been read, with a link to its session.

**The Pilot Manual catches up with the latest screens**
- The Pilot Manual shows the four lists of Missions and says it opens on the latest year, has a page for a session's destruction map, and explains how an administrator deletes a squadron that is asleep.

**A map of each session's destructions**
- From a session, "Map" shows where each wreck fell, by side and by type, on the map of the theatre (Syria, Germany (Cold War), Caucasus).
- Pick a pilot to show their kills: a wreck is credited by name only when it is the only one of its type. Ejections, pilots killed, take-offs and landings are listed beside the map.

**The mission list opens on the current year**
- Missions loads one year at a time: the most recent year opens first; pick another year, or "All years", in the filters.
- The squadron, year and month filters are now drop-down lists, lighter on a phone.

**A faster pilot file**
- Your logbook loads its full history only when you ask for it with "Show all".

**Lists drawn in the style of the screen**
- On Missions and on the destruction map, the filter and pilot lists now open as a sheet in the screen's paper-and-ink style, on a phone as on a computer, instead of the device's own list.
- They also work with the keyboard: arrows to move, Enter to choose, Escape to close.

**More aircraft for the squadrons**
- Squadrons and RSVP preferences can now pick 16 more aircraft: A-10C, A-10C II, AV-8B, Christen Eagle II, F-15E, F-86F, Hawk, J-11A, JF-17, Ka-50, M-2000C, MiG-15bis, MiG-19P, Mirage F1 BE, Su-33 and Yak-52.

**A side outline for every aircraft**
- The squadron header, the flight screens and the member lists now show a side outline for every aircraft type the wing can fly, not only seven.

**Three recent aircraft recognised in debriefs**
- Wrecks and tallies now count the F-100D, F-14A-95-GR and F-14BU as aircraft instead of an unknown type, in past sessions too; new debrief reports name them as aircraft.
- Fixed: the F-14A-135-GR-Early is no longer shown as an F-14B.

**Several Ready Rooms on one machine**
- Two new optional settings, the project name and the port, let another Ready Room run next to the first on the same server, each with its own web address, database and backups; an existing Ready Room keeps its name and its port.
- The installation guide gains appendix F, which explains how.

**Rights tab usable before the first squadron**
- The Rights tab now shows every setting even when no squadron exists yet; only squadron command waits for one.
- Choosing the squadron leaders' role, a leader or no leader now opens its confirmation right under the list, instead of at the bottom of the tab.

**Administrators outside the roster**
- An administrator who holds neither a squadron role nor an application access role no longer appears as a Free Agent: they keep their access and are listed nowhere (members, planning, order of battle, reminders).

**The roll call starts again on its own**
- Saving the bot token, the access roles or a squadron's role, or putting a squadron to sleep or waking it up, starts a roll call.
- After a failed roll call, the next try comes 15 minutes later instead of 24 hours.

**A wing ID that no longer follows the wing's name**
- The wing ID is written once from the wing's first designation, then stays: renaming the wing keeps members' Mission Plan settings. The setting is now called "Wing ID".

**Squadron screens**
- "Create a squadron" keeps each field's name above it once filled in.
- On a squadron's file, the aircraft outline stays to the right of the title, however short the squadron's name.
- The "Simulator" line is gone from the wing's details in the order of battle.

**Organisation chart on several columns**
- When a squadron has room, its members in the wing organisation chart spread over several columns, read top to bottom.

**Wing ID kept safe**
- The wing ID no longer has a "Reset to default" button: one click could change it after renaming the wing, and members would lose their Mission Plan settings.

**Installation guide**
- The private bot, and how to invite it when someone else runs the Discord server.
- The digest and replies in Discord explained as two alternatives, with when to choose each.
- The manual update token described as optional, with how to create and keep it, here and on the Configuration screen; the commands use each Ready Room's own port.
- A search box for the whole guide; the French guide names the Discord portal pages as the French portal shows them.

**Deleting a squadron**
- A squadron that is asleep can now be deleted for good from the Command Centre, once all its members have left it: its crest and the record of its past memberships go with it, and the Command Centre journal keeps the deletion.

## RR-V1.1.0 — 2026-11-26

Every time now reads in the wing's time zone, the Pilot Manual gains a Help annex, and four fixes.

**A Help annex in the Pilot Manual**
- The Pilot Manual has a new Help annex: a glossary of the Ready Room's words, each pointing to the page that explains it, and answers to the most common difficulties, from a refused sign-in to a missing flight.

**Pilot Manual brought up to date**
- The Pilot Manual now explains that times are read in the wing's time zone, with your own time added in the event sheet and form, and shown on hover in the Command Centre.
- Its Configuration chapter describes the read-only Server folders block, and its Rights chapter notes that the list of access roles is managed on that screen.

**Command Centre times in the wing's time zone**
- The Command Centre (members, archives and backups, journal, server agent, settings) and invitations show their dates and times in the wing's time zone, whatever the time zone of your device.
- Where your own time differs, hovering over a time shows it.

**Wing dates in the wing's time zone**
- The Wing home page, member files, the pilots' logbook and campaigns show their dates in the wing's time zone, whatever the time zone of your device.

**Forward after a link from an event**
- Fixed: after opening a debrief from an event sheet and changing tab, the browser's Forward button no longer brings back a screen you had left, and ‹ returns to the event sheet.

**An ACMI file that cannot be read**
- Fixed: uploading as ACMI a file that is not a Tacview archive is now refused with a clear message instead of a server error.

**Discord messages after a restart**
- Fixed: when the server restarted, an event's Discord message could keep its old answers until the next change; the Ready Room now follows Discord's sending limits.

**Times in the wing's time zone**
- The Board, the Weekly Table and the event sheet show every time in the wing's time zone, whatever the time zone of your device; when it differs, the event sheet and the event form also give your local time.
- Fixed: an event created or edited from a device in another time zone was saved at the wrong time.

**Access rights checked by a test**
- Nothing visible changes: an automated test now checks, for every address of the application and every kind of member, who gets in and who is refused.

## RR-V1.0.0 — 2026-11-25

The first public release: the web portal of a DCS World virtual squadron, behind a Discord sign-in, on a desktop, a tablet or a phone, in English and in French.

**Scheduling.**
- The Board shows the wing's trainings, missions, campaigns and free play by month, by week or as an agenda, with their series, cancellations and changes.
- Each member answers present, maybe or absent, in the Ready Room or from Discord; reminders go to those who have not answered.

**Wing and debriefings.**
- The order of battle and organisation chart of the wing, each squadron's unit file and each pilot's personal file.
- Mission debriefings built from the DCS server's logs: the roster, each flight's log, kills, shots and weapon accuracy, and an optional written account of the mission.

**Command Center.**
- Members, ranks and rights, squadrons with their crests and liveries, campaigns and reference lists.
- The server's settings on screen (time zone, Discord, the written account), backups, and the journal of every change.

**Pilot's Manual.**
- The illustrated guide to every screen, served with the application.

**Installation.**
- Docker Compose runs the application and PostgreSQL on a Linux server; members sign in through a Discord application.
- An installation guide in English and in French, online and as two PDF files attached to this release, from preparing the server to backups, updates and uninstalling.

**Known issue.**
- The DCS server agent, which sends the server's logs to the Ready Room, is not published yet: it will come with its own first release. Until then, debriefings are uploaded by hand.
