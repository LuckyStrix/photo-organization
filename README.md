# Photo Organizer

Turns years of messy photo folders into one tidy library, sorted by date and album. It runs entirely on your own computer.

```
Before                                        After
Photos/Photos/New Folder/DCIM/IMG_0412.JPG    2009/2009-06 June/2009-06-20_100000.jpg
stuff/2009-06 Grandma's 80th/IMG_0398.JPG     2009/2009-06-14 Grandma's 80th/2009-06-14_153022.jpg
stuff/New Folder (2)/IMG_0398.JPG             (identical, so only one copy is kept)
```

**It's safe to try.** Your original folders are never changed. Photos are copied, every copy is checked against the original, and you can undo.

## Status

This is an early version. It's well tested, but new, so keep your original folders.

| | |
|---|---|
| Working | One-click download, the app with guided setup, scanning, finding dates, identical duplicates, suggested events, folder layout, renaming, verified copying, checking, undo, similar and damaged photos, screenshots and other clutter, HEIC to JPG, Google and iCloud exports, incoming folder, backup check, fixing a camera's clock |
| Maybe later | [Video conversion and smaller ideas](docs/PLANS.md) |

## Install

Get the file for your computer from the [latest release](https://github.com/LuckyStrix/photo-organization/releases/latest). Everything it needs is included.

**Windows 10 or 11:** open `Photo-Organizer-Setup-….exe` and follow the steps. Windows may say it "protected your PC", because the app is new and isn't signed with a paid certificate. If you downloaded it from the page above, choose **More info**, then **Run anyway**.

**Linux (Ubuntu 22.04, Debian 12 or newer):** unpack `photo-organizer-…-linux.tar.gz`, then open `photo-organizer` inside the folder. It opens in your web browser, but runs only on your computer.

To remove it, uninstall it as usual on Windows, or delete the folder on Linux. Your photos and library stay.

## Coming back later

The app opens the last library you used, with its folders, settings, dates and albums. Press **Look for new photos** to pick up anything added since. You can keep several libraries, such as one for family and one for work, and switch between them in Settings.

## Clean up

After looking through your photos, the app can suggest some to set aside:

- **Damaged:** photos and videos that are cut short or don't open, and where a good copy is.
- **Extra copies:** the same picture saved smaller, saved again, or turned upright.
- **Same moment:** several shots of one scene, seconds apart.
- **Not really photos:** screenshots, tiny pictures from websites and blank shots. An optional AI model also spots receipts, documents and memes. It's a single 99 MB download, and it runs on your computer.

Nothing is ever deleted. What you set aside is copied into a `Set Aside` folder in the library, and you can bring it back. Each kind of check can be switched off in Settings.

## Run it from the code

You need Python 3.12 or newer and [exiftool](https://exiftool.org/install.html).

- **Linux (Debian, Ubuntu):** `sudo apt install python3 libimage-exiftool-perl`
- **Windows:** `winget install Python.Python.3.13 OliverBetz.ExifTool`

Then, from this folder (use `python` instead of `python3` on Windows):

```sh
python3 -m photo_organizer
```

The app opens in its own window if `pip install pywebview` is set up, and otherwise in your web browser. Either way it runs only on your computer. `pip install pillow pi-heif` lets it show pictures and find damaged and similar ones, and `pip install onnxruntime numpy` allows the optional AI.

## Command line

Everything can also be done with commands:

```sh
python3 -m photo_organizer ~/Tidy scan ~/MessyPhotos   # look; add more folders the same way
python3 -m photo_organizer ~/Tidy albums               # see and change albums (explained below)
python3 -m photo_organizer ~/Tidy dates                # photos whose date needs checking
python3 -m photo_organizer ~/Tidy preview              # see the result before anything is copied
python3 -m photo_organizer ~/Tidy copy
python3 -m photo_organizer ~/Tidy report               # explain what happened to every file
python3 -m photo_organizer ~/Tidy check                # confirm everything arrived
python3 -m photo_organizer ~/Tidy move                 # re-file copies after changing a date or album
python3 -m photo_organizer ~/Tidy unpack takeout-*.zip # open an export from Google or iCloud, then scan again
python3 -m photo_organizer ~/Tidy backup /media/drive  # check that a backup has everything
python3 -m photo_organizer ~/Tidy undo                 # remove the last batch of copies
```

## Albums

An album is a named group of photos with its own folder. There are two types:

| Type | For | Goes in |
|---|---|---|
| Event | A trip, a birthday | `2009/2009-06-14 Lake Trip` |
| Subject | A car, a pet, a craft | `2009/Red Tractor`, or `Subjects/Red Tractor` to keep every year together |

Folders with a date and a name, like "2009-06 Lake Trip", start as events. You choose the rest:

```sh
python3 -m photo_organizer ~/Tidy albums --add "~/MessyPhotos/Tractor" "~/MessyPhotos/Old tractor" --name "Red Tractor" --subject
python3 -m photo_organizer ~/Tidy albums 3 --one-folder             # change album 3: also --by-year, --event, --subject, --name
python3 -m photo_organizer ~/Tidy albums --remove "~/MessyPhotos/2009 Misc"   # not an album
```

The app also points out days with far more photos than usual, such as a trip still sitting in a "DCIM" folder, so you can name them on the Albums page.

If you change an album after copying, `move` puts the copies where they now belong.

## How dates are chosen

The app uses the best clue it can find: the date inside the photo, Google Takeout data, the file name, the folder name, and finally the file's modified date. If the clues disagree, or the only clue is a weak one, the photo waits for you to decide and the rest carry on. Scanned prints always need a date from you or from their folder, because the date inside is when they were scanned.

Answer for one photo by its number, or for a whole folder at once:

```sh
python3 -m photo_organizer ~/Tidy dates 525 2009-06-14
python3 -m photo_organizer ~/Tidy dates "~/MessyPhotos/Old Prints" 1980s   # or 2009-06, 2009, or ok for the app's guess
```

Answers belong to the photo itself, so they still apply if you move or rename it.

## Checking the results

`report` prints a summary, points out results that look odd, and saves `report.csv` in the tidy library. Open that in Excel or LibreOffice to see where every file went, where its date came from, and why anything was left out.

`check` compares the library with your folders as they are now. If it says "Keep the originals", do. If something was deleted from the library by accident, `copy --missing` brings it back. If a messy folder has gone for good, `scan --remove FOLDER` stops the app looking for it.

The report contains your folder and file names, so look it over before sharing it.

## Settings

Change one with, for example, `settings rename_files=off`.

| Setting | Default | What it does |
|---|---|---|
| `layout` | `albums` | `albums` (albums get a folder, the rest go by month), `month` or `year` |
| `preselect_events` | on | Starts with dated, named folders already chosen as events |
| `suggest_events` | on | Points out days with far more photos than usual |
| `rename_files` | on | Names photos by date and time |
| `camera_in_names` | off | Adds the camera to the name |
| `save_dates_in_photos` | on | Writes corrected dates, and Google Takeout places and descriptions, into the copies |
| `copy_sidecars` | on | Keeps `.xmp`, `.aae` and Google `.json` files next to their photo |
| `flag_date_conflicts` | on | Asks when a photo's dates disagree |
| `hold_unsure_dates` | on | Holds those photos until you answer; off puts them in a "Date Unknown" folder |
| `find_damaged` | on | Looks for photos and videos that are cut short or don't open |
| `find_similar` | on | Looks for extra copies and several shots of one moment |
| `find_junk` | on | Looks for screenshots, tiny pictures and blank shots |
| `use_ai` | off | Also looks for receipts, documents and memes, after a 99 MB download |
| `convert_heic` | off | Adds a JPG beside each iPhone photo |

## Viewing your photos

This app only sorts photos. To browse them by person, place or map, try [Immich](https://immich.app/), which is free and runs on your own computer. Your tidy library is ordinary folders and files, so any photo app can open it.

## Contributing

See [docs/DEVELOPING.md](docs/DEVELOPING.md). Please don't put personal photos in issues or pull requests.

[MIT license](LICENSE)
