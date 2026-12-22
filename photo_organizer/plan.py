"""Decides what goes where in the tidy library. Only plans: nothing here touches a file."""

import calendar
import json
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from . import dates
from .files import os_path, safe_name


@dataclass
class Item:
    file: dict       # row from the files table
    dest: str        # relative to the library, with forward slashes
    lead: dict       # the photo whose date it uses (often itself)
    lead_hash: str | None  # set for sidecars only
    event: str | None = None


@dataclass
class Plan:
    items: list = field(default_factory=list)
    waiting: list = field(default_factory=list)       # held until someone checks the date
    duplicates: list = field(default_factory=list)    # (extra copy, the one being kept)
    already_done: list = field(default_factory=list)
    left_out: list = field(default_factory=list)      # sidecars, when switched off

    def folders(self):
        """{folder: number of files}, for the preview."""
        return dict(sorted(Counter(item.dest.rpartition("/")[0] for item in self.items).items()))

    def bytes_needed(self):
        return sum(item.file["size"] for item in self.items)


# --- Events ----------------------------------------------------------------

def suggest_events(library):
    """Old folders whose names mean something, for the user to tick the real events."""
    chosen = {row["path"] for row in library.db.execute("SELECT path FROM events")}
    found = defaultdict(list)
    for row in library.db.execute("SELECT source, path, date, date_problem FROM files WHERE present AND kind != 'sidecar'"):
        folder, source = Path(row["path"]).parent, Path(row["source"])
        found[str(folder)].append(row)
        while folder != source:  # "Beach Trip/2009-06-14/IMG_1.JPG" belongs to the beach trip too
            folder = folder.parent
            if folder != source:
                found[str(folder)].append(row)
    result = []
    for folder, rows in sorted(found.items()):
        if label := dates.folder_label(Path(folder).name):
            known = sorted(r["date"] for r in rows if r["date"] and not r["date_problem"])
            named = dates.parse_folder(Path(folder).name)[0]
            if named and named.precision == dates.YEAR and known and \
                    not any(date[:4] == str(named.when.year) for date in known):
                label = Path(folder).name  # the year isn't when these were taken, so it's part of the name
            result.append({"path": folder, "label": label, "photos": len(rows), "chosen": folder in chosen,
                           "first": known[0][:10] if known else None, "last": known[-1][:10] if known else None})
    return result


def choose_event(library, folder, label=None):
    label = label or dates.folder_label(Path(folder).name) or Path(folder).name
    with library.db as db:
        db.execute("INSERT INTO events (path, label) VALUES (?, ?) "
                   "ON CONFLICT (path) DO UPDATE SET label = excluded.label", (str(folder), label))


def unchoose_event(library, folder):
    with library.db as db:
        db.execute("DELETE FROM events WHERE path = ?", (str(folder),))


# --- Plan ------------------------------------------------------------------

def make_plan(library):
    db, settings = library.db, library.settings
    plan = Plan()
    rows = [dict(r) for r in db.execute("SELECT * FROM files WHERE present AND hash IS NOT NULL ORDER BY path")]
    by_id = {r["id"]: r for r in rows}
    events = {r["path"]: dict(r) for r in db.execute("SELECT * FROM events")} if settings.layout == "events" else {}
    media = [r for r in rows if r["kind"] != "sidecar"]
    for row in media:
        row["event"] = next((str(p) for p in Path(row["path"]).parents if str(p) in events), None)

    # One copy of each identical photo.
    same = defaultdict(list)
    for row in media:
        same[row["hash"]].append(row)
    keepers = {digest: min(group, key=_keep_order) for digest, group in same.items()}
    plan.duplicates = [(row, keepers[row["hash"]]) for row in media if row is not keepers[row["hash"]]]

    def lead_of(row):
        """The photo this one follows, stepping over duplicates."""
        visited = set()
        while row["lead_id"] and row["id"] not in visited:
            visited.add(row["id"])
            row = keepers[by_id[row["lead_id"]]["hash"]]
        return row

    # Units: a lead photo with everything that travels with it.
    units = defaultdict(list)
    for keeper in keepers.values():
        units[lead_of(keeper)["hash"]].append(keeper)
    seen = set()
    for row in rows:
        if row["kind"] == "sidecar" and row["lead_id"]:
            lead = lead_of(row)
            key = (lead["hash"], row["hash"])
            if not settings.copy_sidecars:
                plan.left_out.append(row)
            elif key in seen:
                plan.duplicates.append((row, lead))
            else:
                seen.add(key)
                units[lead["hash"]].append(row)

    done = db.execute("SELECT original_hash, lead_hash, dest FROM copies WHERE state = 'done'").fetchall()
    done_media = {r["original_hash"]: r["dest"] for r in done if not r["lead_hash"]}
    done_sidecars = {(r["lead_hash"], r["original_hash"]) for r in done if r["lead_hash"]}
    event_folders = _event_folders(library, events, keepers.values())
    names = _Names(library, [r["dest"] for r in done])

    for lead_hash, members in sorted(units.items(), key=lambda u: (keepers[u[0]]["date"] or "", keepers[u[0]]["path"])):
        lead = keepers[lead_hash]
        todo = []
        for row in members:
            is_done = (lead_hash, row["hash"]) in done_sidecars if row["kind"] == "sidecar" else row["hash"] in done_media
            if is_done:
                plan.already_done.append(row)
            else:
                todo.append(row)
        if not todo:
            continue
        unsure = not lead["date"] or lead["date_problem"]
        if unsure and settings.hold_unsure_dates and lead_hash not in done_media:
            plan.waiting.extend(todo)
            continue
        if lead_hash in done_media:  # e.g. a Live Photo's video that turned up later
            folder, _, name = done_media[lead_hash].rpartition("/")
            stem = name.rpartition(".")[0]
        else:
            folder = _folder_for(lead, settings, event_folders)
            stem = _stem_for(lead, settings)
        endings = _endings(todo, lead)
        stem = names.claim(folder, stem, endings)
        for row, ending in zip(todo, endings):
            plan.items.append(Item(row, f"{folder}/{stem}{ending}", lead,
                                   lead_hash if row["kind"] == "sidecar" else None, lead["event"]))
    return plan


def _keep_order(row):
    """Of identical files, prefer the one whose location says the most."""
    path = Path(row["path"])
    looks_copied = bool(re.search(r"copy|\(\d+\)$", path.stem, re.I))
    return (row["date_source"] != "user", bool(row["date_problem"]), row["event"] is None,
            row["lead_id"] is None and row["kind"] == "video", looks_copied, len(path.parts), row["path"])


def _event_folders(library, events, rows):
    """{event path: folder}. Once files were copied for an event, its folder stays the same."""
    first = {}
    for row in rows:
        if row["event"] and row["date"] and not row["date_problem"]:
            best = first.get(row["event"])
            if not best or _exactness(row) < _exactness(best):
                first[row["event"]] = row
    result = {path: event["folder"] for path, event in events.items() if event["folder"]}
    for path, row in first.items():
        result.setdefault(path, f"{_year(row)}/{_date_text(row)} {safe_name(events[path]['label'], 60)}")
    return result


def _exactness(row):
    """Sorts exact dates before approximate ones, then by date."""
    return row["precision"] not in (dates.SECOND, dates.DAY), row["date"]


def _year(row):
    year = int(row["date"][:4])
    return f"{year // 10 * 10}s" if row["precision"] == dates.DECADE else str(year)


def _date_text(row):
    length = {dates.MONTH: 7, dates.YEAR: 4}.get(row["precision"], 10)
    return _year(row) if row["precision"] == dates.DECADE else row["date"][:length]


def _folder_for(row, settings, event_folders):
    if not row["date"] or row["date_problem"]:
        return "Date Unknown"
    if row["event"] in event_folders:
        return event_folders[row["event"]]
    year = _year(row)
    if settings.layout == "year" or row["precision"] == dates.DECADE:
        return year
    if row["precision"] == dates.YEAR:
        return f"{year}/{year} (month unknown)"
    month = int(row["date"][5:7])
    return f"{year}/{year}-{month:02} {calendar.month_name[month]}"


def _stem_for(row, settings):
    original = safe_name(Path(row["path"]).stem)
    if not settings.rename_files or not row["date"] or row["date_problem"]:
        return original
    if row["precision"] == dates.SECOND:
        stem = datetime.fromisoformat(row["date"]).strftime("%Y-%m-%d_%H%M%S")
    else:  # without a time, the old name is what tells photos apart
        stem = f"{_date_text(row)}_{original}"
    camera = dates.camera_name(json.loads(row["meta"])) if settings.camera_in_names else ""
    return f"{stem}_{safe_name(camera, 30).replace(' ', '-')}" if camera else stem


def _endings(rows, lead):
    """What follows the shared name for each file: '.jpg', '.mov', or '.jpg.xmp' if that's how it was named."""
    lead_path, result = Path(lead["path"]), []
    for row in rows:
        path = Path(row["path"])
        ending = path.suffix.lower()
        if row["kind"] == "sidecar" and path.name.lower().startswith(lead_path.name.lower() + "."):
            ending = lead_path.suffix.lower() + ending
        number, unique = 1, ending
        while unique in result:
            number += 1
            unique = f"_{number}{ending}"
        result.append(unique)
    return result


class _Names:
    """Hands out names nothing else is using. Ignores upper/lower case, as Windows does."""

    def __init__(self, library, taken):
        self.library = library
        self.taken = {dest.casefold() for dest in taken}

    def claim(self, folder, stem, endings):
        number, candidate = 1, stem
        while any(self._used(f"{folder}/{candidate}{e}") for e in endings):
            number += 1
            candidate = f"{stem}_{number}"
        self.taken.update(f"{folder}/{candidate}{e}".casefold() for e in endings)
        return candidate

    def _used(self, dest):
        return dest.casefold() in self.taken or Path(os_path(self.library.path_of(dest))).exists()
