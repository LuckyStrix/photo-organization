"""Explains what happened to every file, and points out results that look odd."""

import csv
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

from . import dates
from .library import UserError

COLUMNS = ["Result", "Old folder", "Old name", "New place", "Date", "Date came from", "Question or reason"]
DATE_SOURCES = {"user": "Your answer", "metadata": "Inside the photo", "digitized": "Inside the photo (date digitized)",
                "clock fix": "Inside the photo, clock corrected", "takeout": "Google Photos", "filename": "File name",
                "folder": "Folder name", "modified": "File's modified date (a guess)"}


def rows(library, plan):
    """One dictionary per file found, including everything that was left out."""
    dests = {r["source_path"]: r["dest"] for r in
             library.db.execute("SELECT source_path, dest FROM copies WHERE state = 'done'")}
    result = []

    def add(outcome, row, dest="", reason=""):
        guess = _guess(row)
        result.append(dict(zip(COLUMNS, [
            outcome, str(Path(row["path"]).parent), Path(row["path"]).name, dest, guess.describe() if guess else "",
            DATE_SOURCES.get(row["date_source"], ""), reason or row["date_problem"] or ""])))

    for item in plan.items:
        add("Ready to copy", item.file, item.dest)
    for row in plan.already_done:
        add("In the library", row, dests.get(row["path"], ""))
    for row in plan.waiting:
        add("Waiting for a date", row)
    for row, kept in plan.duplicates:
        add("Extra copy, skipped", row, reason=f"Identical to {kept['path']}" if row["kind"] != "sidecar" else "")
    for row in plan.left_out:
        add("Left out", row, reason="Copying sidecar files is switched off")
    for row in library.db.execute("SELECT * FROM files WHERE present AND kind = 'sidecar' AND lead_id IS NULL"):
        add("Left out", row, reason="No matching photo was found for this sidecar file")
    for notice in library.db.execute("SELECT path, message FROM notices"):
        path = Path(notice["path"])
        result.append(dict(zip(COLUMNS, ["Left out", str(path.parent), path.name, "", "", "", notice["message"]])))
    return sorted(result, key=lambda r: (r["Old folder"], r["Old name"]))


def write_csv(report_rows, path):
    def safe(text):  # stops a spreadsheet from running a file name as a formula
        return "'" + text if text.startswith(("=", "+", "-", "@")) else text
    try:
        with open(path, "w", newline="", encoding="utf-8-sig") as f:  # the signature makes Excel show accents
            writer = csv.writer(f)
            writer.writerow(COLUMNS)
            writer.writerows([safe(row[c]) for c in COLUMNS] for row in report_rows)
    except OSError as e:
        raise UserError(f"Couldn't save {path}. If it's open in another program, close it and try again.") from e


def summary(report_rows):
    left_out = Counter(Path(r["Old name"]).suffix.lower() or r["Old name"] for r in report_rows if r["Result"] == "Left out")
    return {"Results": Counter(r["Result"] for r in report_rows).most_common(),
            "Where dates came from": Counter(r["Date came from"] for r in report_rows if r["Date came from"]).most_common(),
            "Left out, by type": left_out.most_common()}


def worth_checking(library, plan):
    """Things that aren't certainly wrong, but where a person might spot a mistake."""
    settled = [item.file for item in plan.items] + plan.already_done
    settled = [row for row in settled if row["kind"] != "sidecar" and row["date"] and not row["date_problem"]]
    result = []

    doubtful = sum(1 for row in plan.already_done if row["date_problem"] and row["kind"] != "sidecar")
    if doubtful:
        result.append(f"{doubtful} photos already in the library have a date that needs checking. To place them again: "
                      "undo, answer the dates, then copy.")

    disagree, sizes = Counter(), Counter()
    for row in settled:
        source, guess = Path(row["source"]), _guess(row)
        for folder in Path(row["path"]).parents:
            sizes[folder] += 1
            named = dates.parse_folder(folder.name)[0]
            if named and dates.far_apart(guess, named, dates.FOLDER_SLACK):
                disagree[folder] += 1
            if folder == source:
                break
    for folder, count in disagree.most_common():
        result.append(f"{count} of {sizes[folder]} photos in “{folder}” were given a date that doesn't fit the folder's name.")

    same_second = defaultdict(int)
    for row in settled:
        if row["precision"] == dates.SECOND and row["kind"] == "image" and not row["lead_id"]:
            same_second[row["date"]] += 1
    for when, count in sorted(same_second.items()):
        if count >= 5:
            result.append(f"{count} different photos all say {when.replace('T', ' ')}. That date may not be real.")

    by_folder = Counter(str(Path(row["path"]).parent) for row in settled if row["date_source"] == "folder")
    for folder, count in by_folder.most_common():
        result.append(f"{count} photos in “{folder}” were dated only from a folder's name.")
    return result


def _guess(row):
    if not row["date"]:
        return None
    return dates.Guess(datetime.fromisoformat(row["date"]), row["precision"], row["date_source"])
