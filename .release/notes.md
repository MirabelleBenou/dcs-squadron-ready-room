A fix to the operations map: an air-to-ground weapon's impact now always shows where the weapon came down, and what it hit is drawn on its own.

## The operations map

- **Impacts where the weapons came down**: an impact is never moved onto what it hit any more; bombs no longer pile up on a destroyed runway light, and runway hits are counted from the weapon's own point.
- **A red disc for a hit**: a weapon that came down on a runway, or within 15 m of a vehicle, a facility or a building.
- **What was hit, drawn on the map**: a cross for an object destroyed, a ring for an object only hit, shown at the time of the hit; the "Objects hit" line of the panel hides or shows them. The impact's card lists what it destroyed and hit, with the distance.
- Every session already on the server is recomputed once.

The full list of changes is in the [CHANGELOG](https://github.com/MirabelleBenou/dcs-squadron-ready-room/blob/main/CHANGELOG.md).

## Version numbers

Each release is a GitHub release tagged `RR-V<major>.<minor>.<patch>`:

- **Major** (**x**.0.0): a redesign, or a file format that breaks.
- **Minor** (1.**x**.0): a new tool, screen or feature, or a change visible everywhere.
- **Patch** (1.2.**x**): fixes.

The footer of the home page shows the version the server runs: `RR-V1.2.0` for a release, `RR-V1.2.0+3` for the third update installed on the server since that release.

