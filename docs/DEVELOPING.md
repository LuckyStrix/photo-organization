# Developing

Plain Python. The engine needs no packages; Pillow and pi-heif are for looking at pictures, pywebview for the window, and onnxruntime and numpy for the optional AI. It does without any of them if it has to. Run the tests with `python3 -m tests`, or one file with `python3 -m unittest tests.test_dates`. They need exiftool and Pillow.

`tests/test_stress.py` does random things to random messy folders and checks that nothing is ever lost. After changing how files are planned, copied or undone, run more of it: `STRESS_ROUNDS=300 python3 -m unittest tests.test_stress`.

## How it fits together

```
scan.py ──> database ──> plan.py ──> organize.py
  │                                    copy, check, undo
  └─ dates.py decides each photo's date
```

| File | Job |
|---|---|
| `library.py` | The tidy folder and its database (`.photo-organizer/library.db`). The schema is explained there. |
| `scan.py` | Finds files, reads them, pairs ones that belong together, records dates |
| `dates.py` | Date rules. Pure functions, so they're easy to test and extend |
| `albums.py` | Events and subjects: named groups that get their own folder |
| `plan.py` | Decides where everything goes, without touching any files |
| `organize.py` | Carries out a plan, checks the result, undoes it |
| `looks.py` | Opens each picture to see whether it's whole, and stores a tiny grey version to compare |
| `review.py` | Suggests damaged, similar and junk photos to set aside, and remembers the answers |
| `ai.py` | The optional AI model. `packaging/make_labels.py` makes its descriptions |
| `exports.py` | Unpacks .zip files from Google and iCloud |
| `backup.py` | Compares a backup with the library |
| `report.py` | Explains the result for every file, and points out odd ones |
| `exiftool.py` | Talks to exiftool |
| `files.py` | File types, safe names, hashing, copying |
| `settings.py` | What users can switch on and off |
| `app.py` | The app: a small server for this computer only. Each method in `ACTIONS` is one request from the page |
| `web/app.js` | The app's screens, one function each, in plain JavaScript |
| `packaging/` (top folder) | `build.py` makes the download, `try_build.py` tries it out. GitHub runs both |
| `__main__.py` | Opens the app, or runs a command. Both use the same functions |

## Rules to keep

1. Never write to, move or delete anything in a source folder.
2. Never overwrite anything in the library.
3. Leave nothing out silently. If a file isn't copied, it's in `notices`, in the plan's `waiting`, `duplicates` or `left_out`, or in the copy report's `failed`.
4. Photos and details about them never leave the computer.
5. Raise `UserError` with plain wording for anything a user can act on.
6. When clues about a date disagree, ask. A wrong date nobody notices is worse than a question.
7. Only suggest setting photos aside, never delete them. Test new suggestions on real family photos: a false alarm costs trust.
8. Never say photos are safe unless that was checked just now.
9. In `app.js`, build the page with `h()`, never with HTML strings. File names can contain anything.
10. Use `files.os_path()` when opening paths, so that deep folders work on Windows.

## Common changes

- **Support a file type:** add its extension in `files.py`.
- **Recognise a date format:** add a pattern in `dates.py` and an example in `tests/test_dates.py`.
- **Add a setting:** add a field in `settings.py`. Unknown saved settings are ignored, so removing one is safe too.
- **Change the database:** change `SCHEMA`, raise `SCHEMA_VERSION`, and add a step to `UPGRADES` in `library.py`. The old database is backed up first.
- **Add an album type:** add it in `albums.py`, and say where it goes in `plan._folder_for`.
