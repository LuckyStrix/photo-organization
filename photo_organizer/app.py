"""The desktop app: a page in its own window, talking to the same functions as the command line.

The page is served only to this computer, and every request must carry a secret made at
startup, so neither other computers nor other web pages can use it.
"""

import io
import json
import mimetypes
import os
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

from . import __version__, albums, dates, files, organize, plan, report, scan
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
        self.current_plan = None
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

    def save_config(self, **changes):
        self.config.update(changes)
        try:
            self.config_file.parent.mkdir(parents=True, exist_ok=True)
            self.config_file.write_text(json.dumps(self.config), encoding="utf-8")
        except OSError:
            pass  # only means the app won't remember this next time

    # --- What's going on ---

    def state(self):
        base = {"version": __version__, "theme": self.config.get("theme", "auto"), "job": self.job}
        if self.job and not self.job["finished"]:
            return base  # the library is busy
        with self.lock:
            if not self.library:
                return base | {"library": None, "problem": self.open_problem, "lastLibrary": self.config.get("library")}
            db = self.library.db
            base |= {
                "library": str(self.library.folder), "sources": self.library.sources(),
                "settings": vars(self.library.settings), "layouts": LAYOUTS, "scanned": self.library.scan_finished,
                "copied": db.execute("SELECT count(*) FROM copies WHERE state = 'done'").fetchone()[0],
                "canUndo": bool(db.execute("SELECT 1 FROM runs WHERE NOT undone AND EXISTS (SELECT 1 FROM copies "
                                           "WHERE run_id = runs.id AND state = 'done')").fetchone())}
            if self.library.scan_finished:
                ready = self.ready()
                base["counts"] = {
                    "found": db.execute("SELECT count(*) FROM files WHERE present AND kind != 'sidecar'").fetchone()[0],
                    "ready": len(ready.items), "waiting": len(scan.needs_help(self.library)),
                    "duplicates": len(ready.duplicates), "albums": len(albums.albums(self.library)),
                    "misplaced": len(ready.misplaced)}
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

    def open_library(self, path, sources=(), settings=None):
        """Open a tidy library, making it if it's new."""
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
            if self.library:
                self.library.close()
                self.library = None
            self.library = Library(folder)
            self.open_problem = None
            for source in sources:
                self.library.add_source(source)
            if settings:
                self.change_settings(settings)
        self.save_config(library=str(folder))

    def add_source(self, path):
        self.library.add_source(path)
        self.library.scan_finished = False

    def remove_source(self, path):
        self.library.remove_source(path)

    def change_settings(self, settings):
        current = vars(self.library.settings)
        for name, value in settings.items():
            valid = value in LAYOUTS if name == "layout" else isinstance(value, bool)
            if name not in current or not valid:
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

    # --- Albums ---

    def list_albums(self):
        found = {c["path"]: c for c in albums.candidates(self.library)}
        places = self.ready().album_places if self.library.scan_finished else {}
        result = [album | {"places": sorted(places.get(album["id"], ())), "folders": [found.get(path) or {"path": path, "label": Path(path).name, "photos": 0,
                                                           "first": None, "last": None} for path in album["folders"]]}
                  for album in albums.albums(self.library)]
        return {"albums": result, "others": [c for c in found.values() if not c["album_id"]]}

    def make_album(self, folders, name, type=albums.EVENT, by_year=True):
        return {"id": albums.create(self.library, folders, name, type, by_year)}

    def edit_album(self, id, name=None, type=None, by_year=None):
        albums.edit(self.library, id, name, type, by_year)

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
        jobs = {"scan": self._scan, "copy": self._copy, "check": self._check, "undo": self._undo}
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
        self.current_plan = None
        self.job = self.job | changes | {"finished": True}

    def _scan(self, progress):
        scan.scan(self.library, progress)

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

    def thumbnail(self, id):
        """(content type, bytes) of a small picture, or None if there's no way to show it."""
        if not self.lock.acquire(timeout=2):
            return None  # busy with a job
        try:
            row = self.library and self.library.db.execute("SELECT path, kind FROM files WHERE id = ?", (id,)).fetchone()
        finally:
            self.lock.release()
        if not row or row["kind"] not in ("image", "raw"):
            return None
        try:
            from PIL import Image, ImageOps
            with Image.open(files.os_path(row["path"])) as image:
                image.draft("RGB", (640, 640))
                image = ImageOps.exif_transpose(image).convert("RGB")
                image.thumbnail((320, 320))
                out = io.BytesIO()
                image.save(out, "JPEG", quality=80)
                return "image/jpeg", out.getvalue()
        except Exception:  # many formats, many ways to be damaged; a missing picture is no problem
            return None


ACTIONS = {"state", "folders", "new_folder", "look_at_place", "open_library", "add_source", "remove_source",
           "change_settings", "set_theme", "questions", "read_date", "answer_dates", "list_albums", "make_album",
           "edit_album", "put_in_album", "preview", "preview_folder", "save_report", "show_folder", "start", "stop",
           "clear_job"}
ANYTIME = {"state", "folders", "new_folder", "look_at_place", "open_library", "set_theme", "read_date", "start", "stop",
           "clear_job"}  # the rest need an open library that isn't busy


CHANGES = {"open_library", "add_source", "remove_source", "change_settings", "answer_dates", "make_album", "edit_album",
           "put_in_album"}  # these make the current plan out of date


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
                picture = app.thumbnail(int(id)) if id.isdecimal() else None
                return self.reply(200, picture[1], picture[0], "private, max-age=3600") if picture else self.reply(404, b"")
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
                app.current_plan = None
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
