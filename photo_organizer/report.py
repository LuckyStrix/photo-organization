"""Explains what happened to every file, and points out results that look odd."""

import csv
import json
import os
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

from . import dates
from .library import UserError

COLUMNS = ["Result", "Old folder", "Old name", "New place", "Date", "Date came from", "Question or reason"]
DATE_SOURCES = {"user": "Your answer", "metadata": "Inside the photo", "digitized": "Inside the photo (date digitized)",
                "clock fix": "Inside the photo, clock corrected", "takeout": "Google Photos", "filename": "File name",
                "folder": "Folder name", "title": "File name (typed)", "xmp": "Its .xmp file",
                "uploaded": "When Google got it (a guess)", "modified": "File's modified date (a guess)"}


def rows(library, plan):
    """One dictionary per file found, including everything that was left out."""
    result = []

    def add(outcome, row, dest="", reason=""):
        guess = _guess(row)
        result.append(dict(zip(COLUMNS, [
            outcome, str(Path(row["path"]).parent), Path(row["path"]).name, dest, guess.describe() if guess else "",
            DATE_SOURCES.get(row["date_source"], ""), reason or row["date_problem"] or ""])))

    for item in plan.items:
        if not item.converted:
            add("Ready to copy", item.file, item.dest)
    for row in plan.already_done:
        add("In the library", row, row["dest"])
    for row in plan.waiting:
        add("Waiting for a date", row)
    for row, kept in plan.duplicates:
        add("Extra copy, skipped", row, reason=f"Identical to {kept['path']}" if row["kind"] != "sidecar" else "")
    for row, why in plan.left_out:
        add("Left out", row, reason=why)
    for row in library.db.execute("SELECT * FROM files WHERE present AND hash IS NULL AND path NOT IN "
                                  "(SELECT path FROM notices)"):
        add("Left out", row, reason="Couldn't be read. Scan again to retry.")
    for notice in library.db.execute("SELECT path, message FROM notices"):
        path = Path(notice["path"])
        result.append(dict(zip(COLUMNS, ["Left out", str(path.parent), path.name, "", "", "", notice["message"]])))
    return sorted(result, key=lambda r: (r["Old folder"], r["Old name"]))


def write_csv(library, report_rows, path):
    """Save the report, taking care never to replace anything but an earlier report."""
    if path.suffix.lower() != ".csv":
        raise UserError("The report's name needs to end in .csv.")
    if any(path.is_relative_to(source) for source in library.sources()):
        raise UserError("Save the report somewhere other than the folders being organized.")
    def safe(text):  # stops a spreadsheet from running a file name as a formula
        return "'" + text if text.startswith(("=", "+", "-", "@")) else text
    try:
        if path.exists():
            with open(path, encoding="utf-8-sig", errors="replace") as f:
                if f.readline().strip() != ",".join(COLUMNS):
                    raise UserError(f"{path} is something else, not an earlier report. Choose another name.")
        unfinished = path.with_name(path.name + ".tmp")
        with open(unfinished, "w", newline="", encoding="utf-8-sig") as f:  # the signature makes Excel show accents
            writer = csv.writer(f)
            writer.writerow(COLUMNS)
            writer.writerows([safe(row[c]) for c in COLUMNS] for row in report_rows)
        os.replace(unfinished, path)
    except OSError as e:
        raise UserError(f"Couldn't save {path}. If it's open in another program, close it and try again.") from e


def summary(report_rows):
    left_out = Counter(Path(r["Old name"]).suffix.lower() or r["Old name"] for r in report_rows if r["Result"] == "Left out")
    return {"Results": Counter(r["Result"] for r in report_rows).most_common(),
            "Where dates came from": Counter(r["Date came from"] for r in report_rows if r["Date came from"]).most_common(),
            "Left out, by type": left_out.most_common()}


def worth_checking(library, plan):
    """Results that may be fine, but where a person could spot a mistake. Never questions the user's own dates.

    Each is {"title": what's odd, "why": what that means, "photos": rows it's about}.
    """
    settled = [row for row in [item.file for item in plan.items if not item.converted] + plan.already_done
               if row["kind"] != "sidecar" and row["date"] and not row["date_problem"] and row["date_source"] != "user"
               and not row["aside"]]
    result = []

    def add(title, why, photos=()):
        result.append({"title": title, "why": why, "photos": list(photos)})

    if plan.misplaced:
        add(f"{_files(plan.misplaced)} already in the library would go somewhere else now",
            "A date, album or setting changed after copying. You can move them from the Overview.")

    events = defaultdict(list)
    for row in settled:
        if row["album"] and row["album"]["type"] == "event" and row["precision"] in (dates.SECOND, dates.DAY):
            events[row["album"]["id"]].append(row)
    for group in events.values():
        group.sort(key=lambda row: row["date"])
        middle = _guess(group[(len(group) - 1) // 2])
        strays = [row for row in group if dates.far_apart(_guess(row), middle, dates.FOLDER_SLACK)]
        if strays:
            add(f"{_files(strays)} in the album “{group[0]['album']['name']}” {_are(strays)} from another time ({_when(strays)})",
                f"The rest of the album is from around {middle.when:%B %Y}. A camera with the wrong date could cause this.", strays)

    unlike_folder = defaultdict(list)
    for row in settled:
        for folder in Path(row["path"]).parents:
            named = dates.parse_folder(folder.name)[0] if dates.dates_photos(folder.name) else None
            if named and dates.far_apart(_guess(row), named, dates.FOLDER_SLACK):
                unlike_folder[folder, named.describe()].append(row)
            if named or str(folder) == row["source"]:
                break
    for (folder, named), group in unlike_folder.items():
        add(f"{_files(group)} in “{folder.name}” {_are(group)} dated {_when(group)}",
            f"The folder's name says {named}. The date came from: {_sources(group)}.", group)

    same_second = defaultdict(list)
    for row in settled:
        if row["precision"] == dates.SECOND and row["kind"] == "image" and not row["lead_id"]:
            same_second[row["date"]].append(row)
    for group in same_second.values():
        if len(group) >= 5:
            add(f"{_files(group)} all have exactly the same date and time ({_when(group)})",
                "That usually means the date was set by a program, not a camera, so it may not be when they were taken.", group)

    bare = defaultdict(list)
    for row in settled:
        meta = json.loads(row["meta"])
        if row["kind"] == "image" and row["date_source"] == "metadata" and row["date"] >= "1995" \
                and dates.camera_name(meta) and not dates.has_camera_settings(meta):
            bare[dates.camera_name(meta)].append(row)
    for camera, group in bare.items():
        add(f"{_files(group)} may be scans ({camera})",
            f"They don't say how the picture was taken, as cameras usually do. If they're scans, {_when(group)} is when they were "
            "scanned.", group)

    only_folder = defaultdict(list)
    for row in settled:
        if row["date_source"] == "folder":
            only_folder[Path(row["path"]).parent.name, _guess(row).describe()].append(row)
    for (folder, when), group in only_folder.items():
        add(f"{_files(group)} in “{folder}” will be dated {when}",
            "There's no date inside, so this comes from the name of the folder it's in." if len(group) == 1 else
            "There's no date inside them, so this comes from the name of the folder they're in.", group)
    return result


def _files(group):
    kinds = {row["kind"] for row in group}
    word = "video" if kinds == {"video"} else "photo" if "video" not in kinds else "file"
    return f"{len(group):,} {word}{'' if len(group) == 1 else 's'}"


def _are(group):
    return "is" if len(group) == 1 else "are"


def _when(group):
    guesses = sorted((_guess(row) for row in group), key=lambda g: g.when)
    first, last = (g.describe()[:10] if g.precision == dates.SECOND else g.describe() for g in (guesses[0], guesses[-1]))
    return first if first == last else f"{first} to {last}"


def _sources(group):
    return ", ".join(sorted({DATE_SOURCES[row["date_source"]].lower() for row in group}))


def _guess(row):
    if not row["date"]:
        return None
    return dates.Guess(datetime.fromisoformat(row["date"]), row["precision"], row["date_source"])
