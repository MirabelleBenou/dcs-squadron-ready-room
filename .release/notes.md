The Ready Room V2: a redrawn interface — Planning and the Command Center in the squadron-file style, text, colours and spacing easier to read, the phone and the tablet finished; pilots can follow the events they attend in their own calendar; the Command Center gets a DCS server tab that sends orders to the server agent, also from Discord; and the operations map takes the whole screen, plays a session back and shows a pilot's altitude.

**The operations map: "Full labels" becomes "Take-offs and landings"**
- The setting under Layers now says what it shows: each airfield's full name and its number of take-offs and landings.
- Pilot Manual: section 2-13 brought up to date.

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

**The operations map: one label per pilot, a head for ships and ground vehicles**
- Each pilot now has a single label on the operations map, on what they have in hand at the cursor’s time: their aircraft, their parachute after an ejection, or the place where they were killed. A pilot who took off again after a crash no longer leaves a label on every flight; departure and arrival times are in the track’s card.
- Ships now show a hull at the head of their track, turned to their heading, and ground vehicles a small square.
- Ejection and pilot-killed marks are drawn above wrecks, and screen readers announce the map as "Operations map".

**The operations map: zoom by gesture, an overview button, the map view first**
- The + and − buttons are gone from the operations map: zoom with the mouse wheel, a pinch, a double-click or double-tap, or the keyboard; the new "Overview" button reframes the map as it first opened, in one click or tap.
- The operations map now opens on its "Map" background, even on a theatre that has a satellite photo; "Sat" is one click away.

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

**Sides, flights and labels on the operations map**
- On the operations map, blue and red are now the DCS coalition colours, brightened in the dark theme; the colour tells the side, the symbol tells the object. Each human flight has its own letter and line pattern, listed under "Human flights" in the legend, where any flight can be unticked; the AI keeps its thin dashed line. Labels are short by default (letter and callsign at departure), full when zoomed in or with "Full labels", and no longer overlap.

**The operations map takes the whole screen**
- The operations map now fills the screen under the top bar: the session's label sits on it at the top left, the legend and filters panel on its right, where it can be folded away, the "When" bar runs along its bottom and the altitude profile opens above it with its own button. The zoom, compass, Map / Sat and credits buttons take the look of the app's buttons, at 44 px.

**Weapon impacts on runways**
- On Caucasus, Germany Cold War and Syria, the air-to-ground weapons that came down inside a runway's outline are now counted per runway in the flight's log, under its destructions and the session's, and the map card of such an impact names its runway; a weapon that hits a runway light marks its impact there. This replaces the runway hit counted from destroyed runway lights. The map card of an impact no longer carries a note on how its point was found. All past sessions are recomputed once.

**"Map / Sat" fits its buttons on a touch screen**
- On the operations map, the background switch now reads "Map / Sat". On a tablet or a phone, each of its buttons takes the width of its label (44 px at least): "Satellite" no longer overflowed its button and got cut off at the edge of the map.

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

**The operations map plays back and shows a pilot's altitude**
- The operations map can now replay the mission: a play button at the top of the time bar moves the slider on its own, ten, thirty or sixty times faster than the flight, and stops at the end; taking the slider by hand pauses it. When a pilot is chosen, their altitude profile above sea level shows under the map, with the slider's time marked on it.

**The operations map fills large screens**
- On a computer or a tablet held landscape, the operations map and its panel now take the whole width of the window and the height of the screen, where they used to stay in a narrow frame in the middle; phones and upright tablets are unchanged.

**Attaching a flight by hand says what it entails; detaching undoes it**
- Before attaching a flight to a member, a confirmation now says which name will be retained, whether the flight's DCS account will be linked (and taken from another member if so), and how many other missions will be recalculated.
- Detaching a flight that was attached by hand now also undoes the retained name and the DCS account link that attachment set, giving the account back to its previous member, unless they have changed since; the confirmation says what will be undone. Attachments made before this version keep the former behaviour.

**The pilot record's error follows the language switch**
- When the pilot record could not be loaded, switching language now translates its message too.

**Battleground drawings in Mission Plan**
- With the new Battleground drawings setting (Configuration, Suites), the Ready Room receives from the DCS server agent the drawings your coalition makes in DCS Battleground and shows them to members in Mission Plan's Route Planner. Only the latest layer is kept; Archives › DCS server shows when it arrived. Off by default.

**The operations map uses your labels**
- In the operations map's pop-ups, wrecks, AI shooters, aircraft at airfields and weapons now show the labels set in the Command Center's Reference lists, as the flight's log does; without a label, the name the server knows is kept.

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

**Airfields of DCS 2.9.32 on the operations map**
- The operations map now knows the airfields DCS 2.9.32 added to Cold War Germany (Ahlhorn, Bremerhaven, Lahr, Stuttgart and sixteen more) and to Kola (Hasvik, Honningsvåg, Vardø): take-offs and landings there are placed on the map.
- When a mission log does not name its theatre, the Ready Room now recognises any theatre from the airfields the log names; an airfield name shared by two theatres (Syria and Sinai, Normandy and The Channel) counts for neither.

## Version numbers

Each release is a GitHub release tagged `RR-V<major>.<minor>.<patch>`:

- **Major** (**x**.0.0): a redesign, or a file format that breaks.
- **Minor** (1.**x**.0): a new tool, screen or feature, or a change visible everywhere.
- **Patch** (1.2.**x**): fixes.

The footer of the home page shows the version the server runs: `RR-V1.2.0` for a release, `RR-V1.2.0+3` for the third update installed on the server since that release.
