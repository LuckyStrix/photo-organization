"""A library: the tidy folder, plus the small database that remembers what was done."""

import sqlite3
from pathlib import Path

from . import settings as settings_module
from .files import os_path

DATA_FOLDER = ".photo-organizer"
SCHEMA_VERSION = 1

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
    user_date TEXT, user_precision TEXT,
    date TEXT, precision TEXT, date_source TEXT,
    date_problem TEXT                -- why a person should look at the date
);
CREATE INDEX files_hash ON files(hash);

-- Things the scan came across and did not include. Nothing is skipped silently.
CREATE TABLE notices (source TEXT NOT NULL, path TEXT NOT NULL, reason TEXT NOT NULL, message TEXT NOT NULL);

-- Old folders the user says were real events.
CREATE TABLE events (path TEXT PRIMARY KEY, label TEXT NOT NULL, folder TEXT);

-- "This camera's clock was wrong" fixes.
CREATE TABLE clock_fixes (id INTEGER PRIMARY KEY, camera TEXT NOT NULL,
    first TEXT NOT NULL, last TEXT NOT NULL, seconds INTEGER NOT NULL);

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
    state TEXT NOT NULL              -- copying, done, undone
);
CREATE INDEX copies_hash ON copies(original_hash);
"""


class UserError(Exception):
    """A problem to show to the user as is."""


class Library:
    def __init__(self, folder):
        self.folder = Path(folder).expanduser().resolve()
        self.data = self.folder / DATA_FOLDER
        try:
            Path(os_path(self.data)).mkdir(parents=True, exist_ok=True)
            self.db = sqlite3.connect(self.data / "library.db")
        except (OSError, sqlite3.Error) as e:
            raise UserError(f"Can't use {self.folder} as the library: {e}") from e
        self.db.row_factory = sqlite3.Row
        version = self.db.execute("PRAGMA user_version").fetchone()[0]
        if version == 0:
            self.db.executescript(f"BEGIN; {SCHEMA} PRAGMA user_version = {SCHEMA_VERSION}; COMMIT;")
        elif version != SCHEMA_VERSION:
            self.db.close()
            raise UserError("This library was made by a different version of Photo Organizer. "
                            "Please update the app.")
        self.settings = settings_module.load(self.db)

    def save_settings(self):
        settings_module.save(self.db, self.settings)

    def path_of(self, dest):
        return self.folder.joinpath(*dest.split("/"))

    def sources(self):
        return [row["path"] for row in self.db.execute("SELECT path FROM sources ORDER BY path")]

    def add_source(self, folder):
        path = Path(folder).expanduser().resolve()
        if not path.is_dir():
            raise UserError(f"Can't find the folder {path}. If it's on a drive, check that it's plugged in.")
        if path.is_relative_to(self.folder):
            raise UserError("That folder is inside the tidy library. Choose the messy folder instead.")
        for other in map(Path, self.sources()):
            if path != other and (path.is_relative_to(other) or other.is_relative_to(path)):
                raise UserError(f"{path} overlaps with {other}, which is already added.")
        with self.db:
            self.db.execute("INSERT OR IGNORE INTO sources VALUES (?)", (str(path),))

    def close(self):
        self.db.close()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()
