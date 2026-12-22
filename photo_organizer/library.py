"""A library: the tidy folder, plus the small database that remembers what was done."""

import os
import shutil
import sqlite3
from pathlib import Path

from . import settings as settings_module
from .files import os_path

DATA_FOLDER = ".photo-organizer"
SCHEMA_VERSION = 4

SCHEMA = """
CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE sources (path TEXT PRIMARY KEY);

-- Every photo, video and sidecar found in the source folders.
CREATE TABLE files (
    id INTEGER PRIMARY KEY,
    source TEXT NOT NULL,
    path TEXT NOT NULL UNIQUE,
    kind TEXT NOT NULL,              -- image, raw, video, sidecar
    size INTEGER NOT NULL,
    mtime REAL NOT NULL,
    hash TEXT,                       -- NULL if the file couldn't be read
    meta TEXT NOT NULL DEFAULT '{}', -- JSON from exiftool, or from a Google Takeout file
    present INTEGER NOT NULL DEFAULT 1,
    lead_id INTEGER,                 -- the photo this file belongs with
    date TEXT, precision TEXT, date_source TEXT,
    date_problem TEXT                -- why a person should look at the date
);
CREATE INDEX files_hash ON files(hash);

-- The user's own dates. Kept by content, so they follow a photo that's moved, renamed or
-- duplicated, and never stick to a different photo that takes over its name.
CREATE TABLE answers (hash TEXT PRIMARY KEY, date TEXT NOT NULL, precision TEXT NOT NULL);

-- Things the scan came across and did not include. Nothing is skipped silently.
CREATE TABLE notices (source TEXT NOT NULL, path TEXT NOT NULL, reason TEXT NOT NULL, message TEXT NOT NULL);

-- Named groups of photos that get their own folder. See albums.py.
CREATE TABLE albums (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    type TEXT NOT NULL,                  -- event or subject
    by_year INTEGER NOT NULL DEFAULT 1,  -- subjects: inside each year, or one folder for all years
    folder TEXT,                         -- events: where it is in the library, once something was copied
    auto INTEGER NOT NULL DEFAULT 0      -- chosen by the app, and not yet touched by the user
);
-- Which old folders make up each album. No album_id means the user said it isn't one.
CREATE TABLE album_folders (path TEXT PRIMARY KEY, album_id INTEGER);
-- Photos put in an album one by one, which counts for more than their folder. Kept by content.
-- No album_id means the user said they aren't an event.
CREATE TABLE album_photos (hash TEXT PRIMARY KEY, album_id INTEGER);

-- "This camera's clock was wrong" fixes.
CREATE TABLE clock_fixes (id INTEGER PRIMARY KEY, camera TEXT NOT NULL,
    first TEXT NOT NULL, last TEXT NOT NULL, seconds INTEGER NOT NULL);

-- What was seen by looking at the pictures themselves. See looks.py and ai.py.
CREATE TABLE looks (
    hash TEXT PRIMARY KEY,
    problem TEXT,                    -- why it's thought to be damaged
    width INTEGER, height INTEGER,
    shades BLOB, contrast REAL, sharpness REAL,
    labels TEXT                      -- JSON scores from the AI model, if it's used
);
-- What the user decided about suggestions, kept by content. The choices are listed in review.py.
CREATE TABLE decisions (hash TEXT NOT NULL, choice TEXT NOT NULL, PRIMARY KEY (hash, choice));
-- Phone exports that were unpacked already.
CREATE TABLE unpacked (path TEXT PRIMARY KEY, size INTEGER NOT NULL, mtime REAL NOT NULL);

CREATE TABLE runs (id INTEGER PRIMARY KEY, started TEXT NOT NULL, undone INTEGER NOT NULL DEFAULT 0);

-- What was copied where. original_hash is the source file; final_hash is the finished
-- copy, which differs if a corrected date was written into it.
CREATE TABLE copies (
    id INTEGER PRIMARY KEY,
    run_id INTEGER NOT NULL REFERENCES runs(id),
    source_path TEXT NOT NULL,
    dest TEXT NOT NULL,              -- relative to the library, with forward slashes
    lead_hash TEXT,                  -- for sidecars: the photo they belong with
    original_hash TEXT NOT NULL,
    final_hash TEXT NOT NULL,
    state TEXT NOT NULL,             -- copying, done, undoing, undone
    date TEXT,                       -- the date it was filed by
    converted INTEGER NOT NULL DEFAULT 0  -- 1 for a JPG made from an iPhone photo, beside the original
);
CREATE INDEX copies_hash ON copies(original_hash);
"""

# {version: what brings it to the next version}
UPGRADES = {
    1: """
        CREATE TABLE albums (id INTEGER PRIMARY KEY, name TEXT NOT NULL, type TEXT NOT NULL,
            by_year INTEGER NOT NULL DEFAULT 1, folder TEXT, auto INTEGER NOT NULL DEFAULT 0);
        CREATE TABLE album_folders (path TEXT PRIMARY KEY, album_id INTEGER);
        INSERT INTO albums (id, name, type, folder) SELECT rowid, label, 'event', folder FROM events;
        INSERT INTO album_folders (path, album_id) SELECT path, rowid FROM events;
        DROP TABLE events;
        CREATE TABLE answers (hash TEXT PRIMARY KEY, date TEXT NOT NULL, precision TEXT NOT NULL);
        INSERT OR IGNORE INTO answers SELECT hash, user_date, user_precision FROM files
            WHERE user_date IS NOT NULL AND hash IS NOT NULL;
        ALTER TABLE files DROP COLUMN user_date;
        ALTER TABLE files DROP COLUMN user_precision;
        UPDATE files SET hash = NULL;  -- read them again, as we now look at more details
    """,
    2: """
        CREATE TABLE looks (hash TEXT PRIMARY KEY, problem TEXT, width INTEGER, height INTEGER,
            shades BLOB, contrast REAL, sharpness REAL, labels TEXT);
        CREATE TABLE decisions (hash TEXT NOT NULL, choice TEXT NOT NULL, PRIMARY KEY (hash, choice));
        CREATE TABLE unpacked (path TEXT PRIMARY KEY, size INTEGER NOT NULL, mtime REAL NOT NULL);
        ALTER TABLE copies ADD COLUMN date TEXT;
        ALTER TABLE copies ADD COLUMN converted INTEGER NOT NULL DEFAULT 0;
    """,
    3: "CREATE TABLE album_photos (hash TEXT PRIMARY KEY, album_id INTEGER);",
}


class UserError(Exception):
    """A problem to show to the user as is."""


class Library:
    def __init__(self, folder, create=True):
        self.folder = full_path(folder)
        self.data = self.folder / DATA_FOLDER
        if not create and not is_library(self.folder):
            raise UserError(f"There's no tidy library at {self.folder}. If it's on a drive, check that it's plugged in. If it's new, scan some photos into it first.")
        try:
            Path(os_path(self.data)).mkdir(parents=True, exist_ok=True)
            self._lock = _lock(self.data / "lock")
            self.db = sqlite3.connect(self.data / "library.db", check_same_thread=False)  # the app uses a lock
        except (OSError, sqlite3.Error) as e:
            raise UserError(f"Can't use {self.folder} as the library: {e}") from e
        self.db.row_factory = sqlite3.Row
        version = self.db.execute("PRAGMA user_version").fetchone()[0]
        if version == 0:
            self.db.executescript(f"BEGIN; {SCHEMA} PRAGMA user_version = {SCHEMA_VERSION}; COMMIT;")
        elif version > SCHEMA_VERSION:
            self.close()
            raise UserError("This library was made by a newer version of Photo Organizer. Please update the app.")
        for old in range(version or SCHEMA_VERSION, SCHEMA_VERSION):
            shutil.copy2(self.data / "library.db", self.data / f"library-before-v{old + 1}.db")
            self.db.executescript(f"BEGIN; {UPGRADES[old]} PRAGMA user_version = {old + 1}; COMMIT;")
        self.settings = settings_module.load(self.db)
        self.recover()

    def recover(self):
        """Tidy up after copying or undoing was interrupted, even by a power cut."""
        shutil.rmtree(self.data / "working", ignore_errors=True)
        for row in self.db.execute("SELECT * FROM copies WHERE state IN ('copying', 'undoing')").fetchall():
            exists = os.path.lexists(os_path(self.path_of(row["dest"])))
            # A damaged arrival still counts as done, so that a check compares it and reports it.
            state = "done" if exists else "undone"
            with self.db as db:
                db.execute("UPDATE copies SET state = ? WHERE id = ?", (state, row["id"]))
        self.release_events()

    def release_events(self):
        """An event with nothing left in the library is free to get a new folder."""
        with self.db as db:
            db.execute("""UPDATE albums SET folder = NULL WHERE folder IS NOT NULL AND NOT EXISTS (SELECT 1 FROM copies
                          WHERE state = 'done' AND substr(dest, 1, length(folder) + 1) = folder || '/')""")

    @property
    def scan_finished(self):
        """False before the first scan, and if the latest one was interrupted."""
        row = self.db.execute("SELECT value FROM settings WHERE key = 'scan_finished'").fetchone()
        return bool(row) and row["value"] == "true"

    @scan_finished.setter
    def scan_finished(self, value):
        with self.db as db:
            db.execute("INSERT OR REPLACE INTO settings VALUES ('scan_finished', ?)", ("true" if value else "false",))

    def save_settings(self):
        settings_module.save(self.db, self.settings)

    def path_of(self, dest):
        return self.folder.joinpath(*dest.split("/"))

    def sources(self):
        return [row["path"] for row in self.db.execute("SELECT path FROM sources ORDER BY path")]

    def add_source(self, folder):
        path = full_path(folder)
        if not path.is_dir():
            raise UserError(f"Can't find the folder {path}. If it's on a drive, check that it's plugged in.")
        if path.is_relative_to(self.folder) or is_library(path):
            raise UserError("That folder is inside the tidy library. Choose the messy folder instead.")
        for other in map(Path, self.sources()):
            if path != other and (path.is_relative_to(other) or other.is_relative_to(path)):
                raise UserError(f"{path} overlaps with {other}, which is already added.")
        with self.db:
            self.db.execute("INSERT OR IGNORE INTO sources VALUES (?)", (str(path),))

    def remove_source(self, folder):
        """Stop looking in a folder. Photos already copied from it stay in the library."""
        path = str(full_path(folder))
        if path not in self.sources():
            raise UserError(f"{path} isn't one of the folders being organized.")
        with self.db as db:
            db.execute("DELETE FROM sources WHERE path = ?", (path,))
            db.execute("DELETE FROM notices WHERE source = ?", (path,))
            db.execute("UPDATE files SET present = 0 WHERE source = ?", (path,))
        if self.settings.incoming and Path(self.settings.incoming).is_relative_to(path):
            self.settings.incoming = ""
            self.save_settings()

    def set_incoming(self, folder):
        """The folder where new photos get dropped, which the app looks in whenever it opens."""
        path = full_path(folder)
        if not any(path.is_relative_to(source) for source in self.sources()):
            self.add_source(path)
            self.scan_finished = False
        self.settings.incoming = str(path)
        self.save_settings()

    def close(self):
        self.db.close()
        self._lock.close()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


def full_path(text):
    try:
        return Path(text).expanduser().resolve()
    except (OSError, RuntimeError, ValueError) as e:
        raise UserError(f"{text} isn't a folder this computer can find.") from e


def is_library(folder):
    """True for a tidy library, however it was reached (another drive letter, a link, a mount)."""
    return os.path.exists(os_path(Path(folder) / DATA_FOLDER / "library.db"))


def _lock(path):
    """Hold a file so that only one app at a time can use this library. Released if the app dies."""
    f = open(path, "a+b")
    try:
        if os.name == "nt":
            import msvcrt
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as e:
        f.close()
        raise UserError("This library is already open in another window. Close that one first.") from e
    return f
