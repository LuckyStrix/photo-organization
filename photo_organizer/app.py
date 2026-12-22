"""The desktop app: a page in its own window, talking to the same functions as the command line.

The page is served only to this computer, and every request must carry a secret made at
startup, so neither other computers nor other web pages can use it.
"""

import json
import mimetypes
import os
import re
import secrets
import shutil
import sqlite3
import string
import subprocess
import sys
import threading
import time
import traceback
import urllib.request
import webbrowser
from collections import defaultdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from . import __version__, ai, albums, backup, dates, exports, files, looks, organize, plan, report, review, scan
from .library import Library, UserError, full_path, is_library
from .settings import LAYOUTS

WEB = Path(__file__).parent / "web"
IDLE_SECONDS = 300  # with no page open for this long, a browser-based session ends


class Stopped(BaseException):
    """The user pressed Stop. Not an Exception, so nothing mistakes it for a problem with a photo."""


def config_folder():
    if folder := os.environ.get("PHOTO_ORGANIZER_CONFIG"):
        return Path(folder)
    if os.name == "nt":
        return Path(os.environ.get("APPDATA", Path.home())) / "Photo Organizer"
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "photo-organizer"


class App:
    """Everything the page can ask for. Each method named in ACTIONS is one request."""

    def __init__(self):
        self.lock = threading.RLock()  # held while the library is in use, since SQLite allows one at a time
        self.starting = threading.Lock()
        self.library = None
        self.job = None  # {"name", "done", "total", "message", "result", "error", "finished"}
        self.current_plan = self.current_review = None
        self.compared = {}  # remembers which pictures are alike, as comparing them takes a while
        self.incoming_new = 0
        self.stop_requested = False
        self.last_request = time.monotonic()
        self.config_file = config_folder() / "config.json"
        try:
            self.config = json.loads(self.config_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self.config = {}
        self.open_problem = None
        if folder := self.config.get("library"):
            try:
                self.library = Library(folder, create=False)
                self.incoming_new = self._look_in_incoming()
            except (UserError, sqlite3.Error) as e:
                self.open_problem = str(e)

    def refuse_if_busy(self):
        if self.job and not self.job["finished"]:
            raise UserError("The app is busy. Wait for it to finish, or stop it.")

    def ready(self):
        """The current plan. Kept until something changes, because making it takes seconds in a big library."""
        if not self.current_plan:
            self.current_plan = plan.make_plan(self.library)
        return self.current_plan

    def suggestions(self):
        if not self.current_review:
            self.current_review = review.review(self.library, self.ready(), self.compared)
            self.current_review["events"] = albums.suggest_events(self.library, self.ready())
        return self.current_review

    def forget(self):
        """Something changed, so work the plan and suggestions out again when they're next needed."""
        self.current_plan = self.current_review = None

    def save_config(self, **changes):
        self.config.update(changes)
        try:
            self.config_file.parent.mkdir(parents=True, exist_ok=True)
            unfinished = self.config_file.with_suffix(".new")
            unfinished.write_text(json.dumps(self.config), encoding="utf-8")
            os.replace(unfinished, self.config_file)  # so a power cut can't lose the list of libraries
        except OSError:
            pass  # only means the app won't remember this next time

    # --- What's going on ---

    def state(self):
        base = {"version": __version__, "aiPossible": ai.possible(), "heicPossible": looks.HEIC_WORKS,
                "libraries": [{"path": p, "name": Path(p).name or p, "found": is_library(p)} for p in self._remembered()],
                "theme": self.config.get("theme", "auto"), "job": self.job}
        if self.job and not self.job["finished"]:
            return base  # the library is busy
        with self.lock:
            if not self.library:
                return base | {"library": None, "problem": self.open_problem, "lastLibrary": self.config.get("library")}
            base["lastBackup"] = self.config.get("backup")
            db = self.library.db
            base |= {
                "library": str(self.library.folder), "sources": self.library.sources(),
                "settings": vars(self.library.settings), "layouts": LAYOUTS, "scanned": self.library.scan_finished,
                "incomingNew": self.incoming_new, "zips": exports.waiting(self.library),
                "copied": db.execute("SELECT count(*) FROM copies WHERE state = 'done'").fetchone()[0],
                "canUndo": bool(db.execute("SELECT 1 FROM runs WHERE NOT undone AND EXISTS (SELECT 1 FROM copies "
                                           "WHERE run_id = runs.id AND state = 'done')").fetchone())}
            if self.library.scan_finished:
                ready = self.ready()
                base["counts"] = {
                    "found": db.execute("SELECT count(*) FROM files WHERE present AND kind != 'sidecar'").fetchone()[0],
                    "ready": len(ready.items), "waiting": len(scan.needs_help(self.library)),
                    "duplicates": len(ready.duplicates), "albums": len(albums.albums(self.library)),
                    "misplaced": len(ready.misplaced), "cleanUp": sum(self._suggestion_counts().values()),
                    "events": len(self.suggestions()["events"])}
            return base

    # --- Setup ---

    def folders(self, path=None):
        """What's inside a folder, for choosing one. Starts with the usual places."""
        if not path:
            return {"path": None, "parent": None, "folders": self._places()}
        here = full_path(path)
        try:
            with os.scandir(files.os_path(here)) as listing:
                names = sorted((e.name for e in listing if _is_visible_folder(e)), key=str.casefold)
        except OSError as e:
            raise UserError(f"Can't open {here}: {e.strerror}") from e
        return {"path": str(here), "parent": str(here.parent) if here.parent != here else None,
                "folders": [{"name": name, "path": str(here / name)} for name in names]}

    @staticmethod
    def _places():
        home = Path.home()
        places = [("Home", home)] + [(n, home / n) for n in ("Pictures", "Desktop", "Documents", "Downloads")]
        if os.name == "nt":
            places += [(f"Drive {d}:", Path(f"{d}:\\")) for d in string.ascii_uppercase]
        else:
            for root in (Path("/media") / home.name, Path("/run/media") / home.name, Path("/mnt")):
                try:
                    places += [(drive.name, drive) for drive in sorted(root.iterdir())]
                except OSError:
                    pass
            places.append(("Whole computer", Path("/")))
        return [{"name": name, "path": str(path)} for name, path in places if path.is_dir()]

    def new_folder(self, path, name):
        if not name.strip():
            raise UserError("Give the folder a name.")
        folder = full_path(path) / files.safe_name(name)
        try:
            folder.mkdir()
        except OSError as e:
            raise UserError(f"Couldn't make that folder: {e.strerror}") from e
        return {"path": str(folder)}

    def look_at_place(self, path):
        """What the user should know before keeping the library in this folder."""
        folder = full_path(path)
        existing = next((p for p in (folder, *folder.parents) if p.is_dir()), None)
        if not existing:
            raise UserError(f"Can't find {folder}.")
        known = is_library(folder)
        try:
            crowded = not known and folder.is_dir() and any(folder.iterdir())
        except OSError as e:
            raise UserError(f"Can't open {folder}: {e.strerror}") from e
        return {"free": shutil.disk_usage(existing).free, "isLibrary": known, "hasOtherFiles": crowded}

    def open_library(self, path, sources=(), settings=None, existing=False):
        """Open a tidy library, making it if it's new. existing: never make one, in case its drive is just unplugged."""
        self.refuse_if_busy()
        folder = full_path(path)
        for source in map(full_path, sources):  # check first, so a mistake doesn't leave a stray library behind
            if not source.is_dir():
                raise UserError(f"Can't find {source}.")
            if folder == source:
                raise UserError("The tidy library can't be the same folder as the messy photos.")
            if source.is_relative_to(folder):
                raise UserError(f"{source} is inside {folder}. Choose a separate place for the tidy library.")
        with self.lock:
            same, is_new = self.library and self.library.folder == folder, not is_library(folder)
            opened = self.library if same else Library(folder, create=not existing)
            try:
                for source in sources:
                    opened.add_source(source)
            except UserError:
                if not same:
                    opened.close()
                raise
            if self.library and not same:  # only now, so a failure leaves the current one open
                self.library.close()
            self.library, self.open_problem, self.compared = opened, None, {}
            if settings and is_new:  # a library made earlier keeps its own
                self.change_settings(settings)
            self.incoming_new = self._look_in_incoming()
            self.save_config(library=str(folder), libraries=[str(folder), *(p for p in self._remembered() if p != str(folder))])

    def _remembered(self):
        """Every library opened before, latest first."""
        latest = self.config.get("library")
        return list(dict.fromkeys(([latest] if latest else []) + self.config.get("libraries", [])))

    def forget_library(self, path):
        """Take a library off the list. The library itself isn't touched."""
        if self.library and str(self.library.folder) == path:
            raise UserError("That library is open. Open another one first.")
        changes = {"libraries": [p for p in self._remembered() if p != path]}
        if self.config.get("library") == path:
            changes["library"] = None
        self.save_config(**changes)

    def add_source(self, path):
        self.library.add_source(path)
        self.library.scan_finished = False

    def remove_source(self, path):
        self.library.remove_source(path)
        self.incoming_new = self._look_in_incoming()

    def set_incoming(self, path=None):
        if path:
            self.library.set_incoming(path)
        else:
            self.library.settings.incoming = ""
            self.library.save_settings()
        self.incoming_new = self._look_in_incoming()

    def _look_in_incoming(self):
        """How many files in the incoming folder haven't been scanned yet."""
        folder = self.library.settings.incoming
        if not folder or not os.path.isdir(files.os_path(folder)):
            return 0
        known = {(r["path"], r["size"], r["mtime"]) for r in self.library.db.execute("SELECT path, size, mtime FROM files WHERE present")}
        return sum((path, size, mtime) not in known for _, path, _, size, mtime in scan.list_files(folder)[0])

    def zips_in(self, path):
        return {"zips": exports.zips_in(path), "target": str(exports.default_folder(self.library))}

    def change_settings(self, settings):
        current = vars(self.library.settings)
        for name, value in settings.items():
            valid = value in LAYOUTS if name == "layout" else isinstance(value, bool) and isinstance(current.get(name), bool)
            if not valid:
                raise UserError(f"Can't change the setting {name}.")
            setattr(self.library.settings, name, value)
        self.library.save_settings()
        scan.update_dates(self.library)

    def set_theme(self, theme):
        self.save_config(theme=theme if theme in ("light", "dark") else "auto")

    # --- Dates ---

    def questions(self):
        """Photos that need a date, grouped by folder, since one answer often covers them all."""
        groups = defaultdict(list)
        for row in scan.needs_help(self.library):
            groups[str(Path(row["path"]).parent)].append(row)
        return [{"folder": folder, "photos": [_photo(r) for r in rows]} for folder, rows in groups.items()]

    def read_date(self, text):
        """What a typed date means, to show before it's used."""
        return self._typed_date(text).describe()

    @staticmethod
    def _typed_date(text):
        guess = dates.parse_folder(" ".join(text.replace("/", "-").replace(",", " ").split()))[0]
        if not guess or guess.until:
            raise UserError("Try something like 1985, June 1985, 14 June 1985 or 1980s.")
        return guess

    def answer_dates(self, ids, text=None):
        if text is None:
            scan.accept_dates(self.library, ids)
        else:
            guess = self._typed_date(text)
            scan.set_date(self.library, ids, guess.when, guess.precision)

    # --- Clocks ---

    def list_cameras(self):
        found = scan.cameras(self.library)
        fixes = [{"id": f["id"], "camera": f["camera"], "first": f["first"][:10], "last": f["last"][:10], "shift": _shift_text(f["seconds"])}
                 for f in self.library.db.execute("SELECT * FROM clock_fixes ORDER BY id")]
        return {"fixes": fixes, "cameras": [{"camera": camera, "count": len(rows), "first": str(rows[0]["taken"])[:10], "last": str(rows[-1]["taken"])[:10]}
                                            for camera, rows in found.items()]}

    def camera_photos(self, camera):
        return [_photo(row) | {"taken": f"{row['taken']:%Y-%m-%d %H:%M}"} for row in scan.cameras(self.library).get(camera, ())]

    def set_clock(self, camera, id, text, everything=False, save=False):
        """What correcting a camera's clock would do, judging by one photo whose real date is known. Does it if save is set."""
        rows = scan.cameras(self.library).get(camera, [])
        example = next((row for row in rows if row["id"] == id), None)
        if not example:
            raise UserError("Choose a photo first.")
        time_part = re.search(r"\b(\d{1,2}):(\d{2})(?::\d{2})? *([ap]m)?$", text.strip(), re.I)
        guess = self._typed_date(text[:text.rindex(time_part[0])] if time_part else text)
        if guess.precision != dates.DAY:
            raise UserError("Give the full date, such as 14 June 2009, and the time too if you know it, such as 14 June 2009 15:30.")
        clock = example["taken"].time()
        if time_part:
            hour, minute, half = int(time_part[1]), int(time_part[2]), (time_part[3] or "").lower()
            if hour > (12 if half else 23) or minute > 59 or half and not hour:
                raise UserError("That isn't a time. Try something like 15:30 or 3:30 pm.")
            clock = clock.replace(hour=hour % 12 + 12 * (half == "pm") if half else hour, minute=minute, second=0)
        shift = dates.datetime.combine(guess.when.date(), clock) - example["taken"]
        chosen = rows if everything else scan.same_stretch(rows, id)
        first, last = chosen[0]["taken"], chosen[-1]["taken"]
        if not shift:
            raise UserError("That's the date it already has, so there's nothing to correct.")
        if not dates.is_possible(first + shift) or not dates.is_possible(last + shift):
            raise UserError("That would give some photos a date that can't be right, such as one in the future.")
        if save:
            scan.fix_clock(self.library, camera, first, last, shift)
        return {"count": len(chosen), "total": len(rows), "shift": _shift_text(shift.total_seconds()),
                "from": f"{first:%Y-%m-%d} to {last:%Y-%m-%d}", "to": f"{first + shift:%Y-%m-%d} to {last + shift:%Y-%m-%d}"}

    def remove_clock_fix(self, id):
        scan.remove_clock_fix(self.library, id)

    # --- Clean up ---

    def _suggestion_counts(self):
        found = self.suggestions()
        return {"damaged": len(found["damaged"]), "same": len(found["same"]), "moments": len(found["moments"]),
                "junk": sum(map(len, found["junk"].values()))}

    def clean_up(self, limit=60):
        """Suggestions to show. Long lists are cut to the limit, and the rest follow as the user works through them."""
        found = self.suggestions()
        return {"counts": self._suggestion_counts() | {"aside": len(found["aside"])},
                "damaged": [_photo(p) | _details(p) | {"why": p["look"]["problem"], "good": good and good["path"]} for p, good in found["damaged"][:limit]],
                **{kind: [[_photo(p) | _details(p) for p in group] for group in found[kind][:limit]] for kind in ("same", "moments")},
                "junk": [{"reason": reason, "photos": [_photo(p) | _details(p) for p in photos]} for reason, photos in sorted(found["junk"].items())],
                "aside": [_photo(p) | _details(p) for p in found["aside"]]}

    def keep_some(self, keep, aside, same=False):
        """Settle a group. same: they're copies of one picture, so they can share a date."""
        if not keep:
            raise UserError("Keep at least one.")
        if same:
            review.share_dates(self.library, [(keep, aside)])
        review.keep_some(self.library, keep, aside)

    def keep_best_copies(self):
        """Take the suggestion for every group of copies of the same picture."""
        groups = [([best["id"]], [p["id"] for p in rest]) for best, *rest in self.suggestions()["same"]]
        if not groups:
            return {"groups": 0}
        review.share_dates(self.library, groups)
        review.keep_some(self.library, [id for keep, _ in groups for id in keep], [id for _, aside in groups for id in aside])
        return {"groups": len(groups)}

    def set_aside(self, ids):
        review.decide(self.library, ids, review.ASIDE)

    def bring_back(self, ids):
        review.bring_back(self.library, ids)

    def leave_alone(self, ids, about):
        choices = {"damaged": review.NOT_DAMAGED, "junk": review.NOT_JUNK}
        if about not in choices:
            raise UserError("Unknown choice.")
        review.decide(self.library, ids, choices[about])

    # --- Albums ---

    def list_albums(self):
        found = {c["path"]: c for c in albums.candidates(self.library)}
        places = self.ready().album_places if self.library.scan_finished else {}
        result = [album | {"places": sorted(places.get(album["id"], ())), "folders": [found.get(path) or {"path": path, "label": Path(path).name, "photos": 0,
                                                           "first": None, "last": None} for path in album["folders"]]}
                  for album in albums.albums(self.library)]
        events = [{"name": albums.likely_name([row for rows in days.values() for row in rows]),
                   "days": [{"day": f"{day:%A} {day.day} {day:%B %Y}", "photos": [_photo(row) for row in rows]} for day, rows in days.items()]}
                  for days in self.suggestions()["events"][:10]] if self.library.scan_finished else []
        return {"albums": result, "others": [c for c in found.values() if not c["album_id"]], "events": events}

    def make_album(self, folders, name, type=albums.EVENT, by_year=True):
        return {"id": albums.create(self.library, folders, name, type, by_year)}

    def edit_album(self, id, name=None, type=None, by_year=None):
        albums.edit(self.library, id, name, type, by_year)

    def make_event(self, ids, name):
        albums.create_from_photos(self.library, ids, name)

    def put_photos_in_album(self, ids, id=None):
        albums.add_photos(self.library, ids, id)

    def remove_album(self, id):
        albums.remove(self.library, id)

    def put_in_album(self, folders, id=None):
        albums.assign(self.library, folders, id)

    # --- Preview ---

    def preview(self):
        ready = self.ready()
        return {"folders": [{"path": path, "count": count} for path, count in ready.folders().items()],
                "count": len(ready.items), "bytes": ready.bytes_needed(), "free": shutil.disk_usage(self.library.folder).free,
                "waiting": len(ready.waiting), "duplicates": len(ready.duplicates),
                "already": len(ready.already_done), "worthChecking": [item | {"photos": [_photo(row) for row in item["photos"]]}
                                  for item in report.worth_checking(self.library, ready)]}

    def preview_folder(self, path):
        items = [i for i in self.ready().items if i.dest.rpartition("/")[0] == path]
        return [{"id": i.file["id"], "name": i.dest.rpartition("/")[2], "was": i.file["path"]} for i in items[:300]]

    def save_report(self):
        path = self.library.folder / "report.csv"
        rows = report.rows(self.library, self.ready())
        report.write_csv(self.library, rows, path)
        return {"path": str(path), "summary": report.summary(rows)}

    def show_folder(self, path=""):
        """Open part of the library in the computer's own file manager."""
        folder = self.library.path_of(path) if path else self.library.folder
        if not folder.resolve().is_relative_to(self.library.folder) or not folder.is_dir():
            raise UserError("That folder isn't there yet.")
        if os.name == "nt":
            os.startfile(folder)
        else:
            subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", str(folder)],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    # --- Long jobs ---

    def start(self, name, **options):
        jobs = {"scan": self._scan, "copy": self._copy, "check": self._check, "undo": self._undo, "move": self._move,
                "unpack": self._unpack, "backup": self._backup}
        if name not in jobs:
            raise UserError("Unknown job.")
        with self.starting:  # not self.lock, which a running job holds until it ends
            self.refuse_if_busy()
            self.stop_requested = False
            self.job = {"name": name, "done": 0, "total": 0, "message": "Starting", "result": None, "error": None,
                        "finished": False}
        threading.Thread(target=self._run_job, args=(jobs[name], options), daemon=True).start()

    def stop(self):
        self.stop_requested = True

    def clear_job(self):
        if self.job and self.job["finished"]:
            self.job = None

    def _run_job(self, work, options):
        def progress(done, total, message):
            if self.stop_requested:
                raise Stopped
            self.job.update(done=done, total=total, message=message)
        changes = {}
        try:
            with self.lock:
                changes["result"] = work(progress, **options)
        except Stopped:
            changes["error"] = "Stopped. Nothing was damaged, and you can carry on whenever you like."
        except BaseException as e:
            changes["error"] = explain(e)
        self.forget()
        self.job = self.job | changes | {"finished": True}

    def _scan(self, progress):
        scan.scan(self.library, progress)
        self.incoming_new = self._look_in_incoming()
        problem = ai.run(self.library, config_folder() / "models", progress)
        self.forget()
        self.suggestions()  # so that the next screen opens quickly
        return {"problem": problem}

    def _move(self, progress):
        return vars(organize.move_misplaced(self.library, plan.make_plan(self.library), progress))

    def _unpack(self, progress, paths):
        return exports.unpack(self.library, paths, progress) | self._scan(progress)

    def _backup(self, progress, path):
        result = backup.check(self.library, path, progress)
        self.save_config(backup=str(full_path(path)))
        return vars(result) | {"all_safe": result.all_safe, "missing_count": len(result.missing), "missing": result.missing[:200]}

    def _copy(self, progress, missing=False):
        if missing:
            organize.forget_missing(self.library)
        return vars(organize.copy_plan(self.library, plan.make_plan(self.library), progress))

    def _check(self, progress):
        result = organize.check(self.library, plan.make_plan(self.library), progress=progress)
        return vars(result) | {"all_safe": result.all_safe}

    def _undo(self, progress):
        return vars(organize.undo_last(self.library, progress))

    # --- Pictures ---

    def thumbnail(self, id, side=320):
        """A small picture as JPEG, or None if there's no way to show it."""
        if not self.lock.acquire(timeout=2):
            return None  # busy with a job
        try:
            row = self.library and self.library.db.execute("SELECT path, kind FROM files WHERE id = ?", (id,)).fetchone()
        finally:
            self.lock.release()
        if not row or row["kind"] not in ("image", "raw"):
            return None
        try:
            return looks.small_picture(row["path"], side)
        except Exception:  # many formats, many ways to be damaged; a missing picture is no problem
            return None


# These change what goes where, so the current plan is worked out again afterwards.
CHANGES = {"open_library", "add_source", "remove_source", "set_incoming", "change_settings", "answer_dates", "set_clock", "remove_clock_fix",
           "make_album", "edit_album", "put_in_album", "remove_album", "make_event", "put_photos_in_album",
           "keep_some", "keep_best_copies", "set_aside", "bring_back", "leave_alone"}
# These work without an open library, or while it's busy.
ANYTIME = {"state", "folders", "new_folder", "look_at_place", "open_library", "forget_library", "set_theme", "read_date", "start", "stop",
           "clear_job"}
ACTIONS = CHANGES | ANYTIME | {"questions", "list_albums", "list_cameras", "camera_photos", "clean_up", "preview", "preview_folder",
                               "save_report", "show_folder", "zips_in"}


def explain(error):
    if isinstance(error, UserError):
        return str(error)
    if isinstance(error, sqlite3.Error):
        return "Couldn't use the library's records. Check that the drive is plugged in, has space and isn't read-only."
    try:
        with open(config_folder() / "errors.log", "a", encoding="utf-8") as log:
            traceback.print_exception(error, file=log)
    except OSError:
        pass
    return f"Something unexpected went wrong. Your original photos weren't changed. Details are in {config_folder() / 'errors.log'}"


def _is_visible_folder(entry):
    try:
        return entry.is_dir() and not entry.name.startswith((".", "$"))
    except OSError:
        return False


def _photo(row):
    guess = dates.Guess(dates.datetime.fromisoformat(row["date"]), row["precision"], "").describe() if row["date"] else None
    return {"id": row["id"], "name": Path(row["path"]).name, "problem": row["date_problem"], "guess": guess}


def _details(photo):
    look = photo["look"]
    return {"size": photo["size"], "width": look.get("width"), "height": look.get("height"), "folder": str(Path(photo["path"]).parent)}


def _shift_text(seconds):
    """'2 years and 30 days later', near enough to recognize."""
    days, rest = divmod(abs(int(seconds)), 86400)
    years, days = divmod(days, 365)
    amounts = [(years, "year"), (days, "day"), (rest // 3600, "hour"), (rest % 3600 // 60, "minute")]
    words = [f"{n} {word}{'' if n == 1 else 's'}" for n, word in amounts if n][:2]
    return f"{' and '.join(words) or 'less than a minute'} {'later' if seconds > 0 else 'earlier'}"


def make_server(app):
    token = secrets.token_urlsafe(24)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def reply(self, status, content, type="application/json", cache="no-store"):
            self.send_response(status)
            self.send_header("Content-Type", type)
            self.send_header("Content-Length", str(len(content)))
            self.send_header("Cache-Control", cache)
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", "default-src 'self'; img-src 'self' data:; frame-ancestors 'none'")
            self.end_headers()
            try:
                self.wfile.write(content)
            except OSError:
                pass  # the page went away

        def allowed(self, given):
            app.last_request = time.monotonic()
            host = self.headers.get("Host", "")
            return host == f"127.0.0.1:{self.server.server_port}" and secrets.compare_digest(given or "", token)

        def do_GET(self):
            url = urlparse(self.path)
            if url.path == "/picture":
                query = parse_qs(url.query)
                if not self.allowed(query.get("t", [""])[0]):
                    return self.reply(403, b"{}")
                id = query.get("id", [""])[0]
                side = 1600 if query.get("big") else 320
                picture = app.thumbnail(int(id), side) if id.isdecimal() else None
                return self.reply(200, picture, "image/jpeg", "private, max-age=3600") if picture else self.reply(404, b"")
            name = "index.html" if url.path == "/" else url.path.lstrip("/")
            if name not in ("index.html", "style.css", "app.js", "icon.svg"):
                return self.reply(404, b"")
            type = "text/javascript" if name.endswith(".js") else mimetypes.guess_type(name)[0]
            self.reply(200, (WEB / name).read_bytes(), type + "; charset=utf-8")

        def do_POST(self):
            name = self.path.removeprefix("/api/")
            if not self.allowed(self.headers.get("X-Token")) or name not in ACTIONS:
                return self.reply(403, b"{}")
            try:
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                arguments = json.loads(body or b"{}")
                if name in ANYTIME:
                    result = getattr(app, name)(**arguments)
                else:
                    app.refuse_if_busy()
                    with app.lock:
                        if not app.library:
                            raise UserError("Choose a tidy library first.")
                        result = getattr(app, name)(**arguments)
                reply = {"result": result}
            except Exception as e:
                reply = {"error": explain(e)}
            if name in CHANGES:
                app.forget()
            self.reply(200, json.dumps(reply).encode())

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    return server, f"http://127.0.0.1:{server.server_port}/#{token}"


def _answers(url):
    address, _, token = url.partition("#")
    try:
        with urllib.request.urlopen(urllib.request.Request(f"{address}api/state", b"{}", {"X-Token": token}), timeout=5) as reply:
            return "result" in json.load(reply)
    except (OSError, ValueError):
        return False


def main():
    if getattr(sys, "frozen", False) and sys.platform == "linux":
        # The download carries its own system libraries. Other programs, like the browser, must not use them.
        os.environ["LD_LIBRARY_PATH"] = os.environ.pop("LD_LIBRARY_PATH_ORIG", "")
    running = config_folder() / "running"  # the address, while the app is open in a browser
    if running.exists() and _answers(url := running.read_text("utf-8")):
        webbrowser.open(url)  # it's still going from before, perhaps with its tab closed
        return 0
    app = App()
    server, url = make_server(app)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        import webview
        webview.create_window("Photo Organizer", url, width=1160, height=780, min_size=(480, 560))
        webview.start()
    except Exception as e:  # no window toolkit on this computer, so use the browser
        if not isinstance(e, ImportError):
            explain(e)  # keeps the details in errors.log
        running.parent.mkdir(parents=True, exist_ok=True)
        running.touch(0o600)  # the address holds this session's key
        running.write_text(url, "utf-8")
        webbrowser.open(url)
        print(f"Photo Organizer is open in your web browser. If it isn't, go to {url}\nPress Ctrl+C here to close it.")
        try:
            while time.monotonic() - app.last_request < IDLE_SECONDS or (app.job and not app.job["finished"]):
                time.sleep(2)
        except KeyboardInterrupt:
            pass
        running.unlink(missing_ok=True)
    app.stop_requested = True
    if app.lock.acquire(timeout=20):  # let a running copy finish its current photo
        if app.library:
            app.library.close()
    return 0
