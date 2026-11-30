# Moving saves between an Xbox 360 and Android

The game on Android runs the console's own code, so a GTA IV save is the same file on both. Only
the container around it differs:

| | Where the slot lives |
|---|---|
| **Xbox 360** | an STFS package `Content/<profile ID>/545407F2/00000001/SGTA400` (one per slot) |
| **Android** | `LibertyRecomp/saves/<player ID>/545407F2/00000001/SGTA400/SGTA400` plus `LibertyRecomp/saves/<player ID>/545407F2/Headers/00000001/SGTA400.header` |

`<player ID>` is a random ID the game creates for itself on first start and stores in
`LibertyRecomp/saves/liberty_live_identity.bin`. It is different on every installation and never
matches the 360 profile ID. **Copying the 360 file into `saves/` by hand therefore does not work**.
The game looks under its own ID and expects a folder, not a package. Leftover files that do not
belong in `saves/` can stop the game from starting even after the original saves are copied back
(copying back does not delete them). If that happened to you, see [Cleaning up](#cleaning-up).

## Getting the save off the console

Copy the save to a USB drive in the dashboard (System Settings > Storage > select the save >
Copy), then take the file from `Xbox360/Content/<profile ID>/545407F2/00000001/` on the drive on a
PC. Horizon, Velocity or any FATX tool works as well. The file has no extension: `SGTA400`,
`SGTA401` and so on.

## In the launcher

The **Xbox 360 saves** panel (right side, under Game):

- **Import from 360...** Start the game once beforehand (to the main menu), so that it has created
  its player ID. Then pick one or more save packages. A save already in the same slot is moved to
  `LibertyRecomp/saves/backup/<date>/`. A copy of the 360 package is kept in
  `LibertyRecomp/saves/xbox360/` for export. The game is closed first if it is running.
- **Export to 360...** Choose a slot and where to save the package. The package is for the same
  360 profile as the save you imported earlier, so import at least one save before exporting.

### Before the console accepts an exported save

The console only loads a save package that carries a valid signature, and signing needs console
keys, which this project does not have or handle. The exported package is complete and rehashed
but not re-signed. On a PC:

1. Open the exported file in **Horizon** (or Velocity).
2. Use **Rehash & Resign** and save.
3. Copy it to `Xbox360/Content/<profile ID>/545407F2/00000001/` on a USB drive, keeping the slot
   name (`SGTA400`...), and copy it from there to the console's storage in the dashboard.

Consoles that skip signature checks (RGH/JTAG) take the exported package directly.

## On a PC instead

`tools/save_transfer/gta4_save_transfer.py` does the same with Python 3 and nothing else.
Connect the device over USB (file transfer) and copy
`Android/data/com.libertyrecomp/files/LibertyRecomp/saves` to the PC. Then:

```
python tools/save_transfer/gta4_save_transfer.py info   SGTA400
python tools/save_transfer/gta4_save_transfer.py import SGTA400 saves
python tools/save_transfer/gta4_save_transfer.py export saves SGTA400 SGTA400_for_360
```

Copy the `saves` folder back after an import. `export` uses the package that `import` keeps in
`saves/xbox360/`, or any GTA IV package from the same profile given with `--template`.

## Cleaning up

If the game stopped starting after saves were copied by hand:

1. Copy `LibertyRecomp/saves/` to a PC as a backup.
2. In `saves/`, delete everything that was added by hand, such as a 360 profile folder
   (`FFFE07D1`), a folder named after the 360 profile ID (`E000...`) or a loose 360 package. Leave
   `liberty_live_identity.bin` and the game's own folders alone.
3. In `saves/<player ID>/545407F2/00000001/`, each entry must be a **folder** holding a file of
   the same name. Delete any plain file there.
4. Start the game. Then import the 360 save from the launcher.

If it still does not start, use **Play (Debug Log)**. The crash report or debug log shows the
last file the game opened (lines with `[PortableSave]`).

## Notes

- The Load Game menu skips any save whose `.header` has no display name. Packages copied off a
  360 often have an empty one. In that case the import names the save
  `Xbox 360 save - <date it was made on the 360>`, in the same `name - MM/dd/yy HH:mm:ss` form the
  game uses. Once you save over it in the game, it gets the game's own name (the mission name).
- Only the story saves (`SGTA4xx`) are converted. The 360 profile's own data (achievements,
  settings in the profile's GPD) is not.
- Only GTA IV saves (title `545407F2`) are accepted. Episode saves (The Lost and Damned, The
  Ballad of Gay Tony) have not been tried.
- The game here runs with Title Update 8. Saves from a console that has the same update are the
  safest. Saves from older versions have not been tested.
