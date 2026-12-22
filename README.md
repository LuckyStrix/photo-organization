# Photo Organizer

Turns years of messy photo folders into one tidy library, sorted by date and event. It runs entirely on your own computer.

```
Before                                        After
Photos/Photos/New Folder/DCIM/IMG_0412.JPG    2009/2009-06 June/2009-06-20_100000.jpg
stuff/Grandma's 80th/IMG_0398.JPG             2009/2009-06-14 Grandma's 80th/2009-06-14_153022.jpg
stuff/Copy of Grandma's 80th/IMG_0398.JPG     (identical, so only one copy is kept)
```

**It's safe to try.** Your original folders are never changed. Photos are copied, every copy is checked against the original, and you can undo.

## Status

This is an early version. The engine works from the command line. The desktop app, with guided setup and a one-click download, comes next.

| | |
|---|---|
| Working | Scanning, finding dates, identical duplicates, folder layout, renaming, verified copying, checking, undo |
| Next | Desktop app, similar photos, junk and damaged photos, HEIC to JPG, incoming folder, backup check |
| Planned | [Event, place and face grouping, and video conversion](docs/PLANS.md) |

## Try it

You need Python 3.12 or newer and [exiftool](https://exiftool.org/install.html).

- **Linux (Debian, Ubuntu):** `sudo apt install python3 libimage-exiftool-perl`
- **Windows:** `winget install Python.Python.3.13 OliverBetz.ExifTool`

Then, from this folder (use `python` instead of `python3` on Windows):

```sh
python3 -m photo_organizer ~/Tidy scan ~/MessyPhotos   # look; add more folders the same way
python3 -m photo_organizer ~/Tidy events               # list possible events; --choose FOLDER to pick one
python3 -m photo_organizer ~/Tidy dates                # photos whose date needs checking
python3 -m photo_organizer ~/Tidy preview              # see the result before anything is copied
python3 -m photo_organizer ~/Tidy copy
python3 -m photo_organizer ~/Tidy report               # explain what happened to every file
python3 -m photo_organizer ~/Tidy check                # confirm everything arrived
python3 -m photo_organizer ~/Tidy undo                 # remove the last batch of copies
```

## How dates are chosen

The app uses the best clue it can find: the date inside the photo, Google Takeout data, the file name, the folder name, and finally the file's modified date. If the clues disagree, or there aren't any good ones, the photo waits for you to decide and the rest carry on.

Answer for one photo by its number, or for a whole folder at once:

```sh
python3 -m photo_organizer ~/Tidy dates 525 2009-06-14
python3 -m photo_organizer ~/Tidy dates "~/MessyPhotos/Old Prints" 1980s   # or 2009-06, 2009, or ok for the app's guess
```

## Checking the results

`report` prints a summary, points out results that look odd, and saves `report.csv` in the tidy library. Open that in Excel or LibreOffice to see where every file went, where its date came from, and why anything was left out.

The report contains your folder and file names, so look it over before sharing it.

## Settings

Change one with, for example, `settings rename_files=off`.

| Setting | Default | What it does |
|---|---|---|
| `layout` | `events` | `events` (chosen events, otherwise months), `month` or `year` |
| `rename_files` | on | Names photos by date and time |
| `camera_in_names` | off | Adds the camera to the name |
| `save_dates_in_photos` | on | Writes corrected dates, and Google Takeout places and descriptions, into the copies |
| `copy_sidecars` | on | Keeps `.xmp`, `.aae` and Google `.json` files next to their photo |
| `flag_date_conflicts` | on | Asks when a photo's dates disagree |
| `hold_unsure_dates` | on | Holds those photos until you answer; off puts them in a "Date Unknown" folder |

## Contributing

See [docs/DEVELOPING.md](docs/DEVELOPING.md). Please don't put personal photos in issues or pull requests.

[MIT license](LICENSE)
