"""Random messy folders and random actions, checking after each step that no photo is ever lost.

Every file carries a unique label inside it, so the checks don't rely on the app's own records.
Run more rounds with STRESS_ROUNDS=100, and repeat one with STRESS_SEED=42.
"""

import os
import random
import re
import shutil
import struct
import unittest
from collections import Counter
from datetime import datetime, timedelta
from unittest import mock

from photo_organizer import albums, organize, plan, report, review, scan
from photo_organizer.library import UserError

from .helpers import LibraryTest, jpeg

FOLDERS = ["", "2003", "2003/2003-04 Town", "2003/1957 Tractor", "Photos/Photos/DCIM/100CANON", "Backup 2015/Lake Trip",
           "Lake Trip 2009/2009-06-14", "Lake Trip 2009", "1980s", "Christmas 2009", "Copy of Christmas 2009", "Zoë & Co",
           "CON", "Subjects", "Date Unknown"]
STEMS = ["IMG_1", "IMG_2", "img_1", "IMG_E1", "IMG_1(1)", "IMG_20090614_101112", "2009-06-14_101112", "scan", "a b", "CON"]
ENDINGS = [".jpg", ".JPG", ".jpeg", ".png", ".cr2", ".mov", ".avi", ".xmp", ".aae", ".jpg.xmp", ".jpg.json", ".json",
           ".thm", ".txt"]
CAMERAS = ["", "PowerShot", "MX100 series"]
LABEL = re.compile(rb"label-\d+-end")


def photo(label, taken, camera):
    """A JPEG with a hand-made EXIF block, because starting exiftool for each file would be slow."""
    content = jpeg(label)
    if not taken:
        return content
    date, model = taken.strftime("%Y:%m:%d %H:%M:%S").encode() + b"\0", camera.encode().ljust(5) + b"\0"
    tiff = b"II*\0" + struct.pack("<IH", 8, 2) + struct.pack("<HHII", 0x0110, 2, len(model), 38)
    tiff += struct.pack("<HHII", 0x8769, 4, 1, 38 + len(model)) + bytes(4) + model
    tiff += struct.pack("<H", 1) + struct.pack("<HHII", 0x9003, 2, 20, 38 + len(model) + 18) + bytes(4) + date
    exif = b"Exif\0\0" + tiff
    return content[:2] + b"\xff\xe1" + struct.pack(">H", len(exif) + 2) + exif + content[2:]


class Stress(LibraryTest):
    def test_random_libraries(self):
        if seed := os.environ.get("STRESS_SEED"):
            seeds = [int(seed)]
        else:
            seeds = range(int(os.environ.get("STRESS_START", 0)), int(os.environ.get("STRESS_ROUNDS", 6)))
        for seed in seeds:
            with self.subTest(seed=seed):
                self.doCleanups()
                self.setUp()
                self.round(random.Random(seed))

    def round(self, rng):
        self.rng, self.made, self.steps, self.ever = rng, [], [], set()
        self.add_files(rng.randint(5, 30))
        scan.scan(self.library)
        actions = [self.add_files, self.rescan, self.copy_now, self.copy_now, self.crash, self.crash, self.copy_folder, self.undo, self.answer,
                   self.change_album, self.change_settings, self.lose_original, self.set_aside, self.move, self.move]
        for _ in range(12):
            action = rng.choice(actions)
            self.steps.append(action.__name__)
            before = self.snapshot()
            action()
            if action not in (self.add_files, self.copy_folder, self.lose_original):
                self.assertEqual(self.snapshot(), before, f"originals changed: {self.steps}")
            self.verify()

    # --- Actions ---

    def add_files(self, count=5):
        for _ in range(count):
            path = self.messy / self.rng.choice(FOLDERS) / (self.rng.choice(STEMS) + self.rng.choice(ENDINGS))
            if path.exists():
                continue
            if self.made and self.rng.random() < 0.3:
                content = self.rng.choice(self.made)
            else:
                taken = self.rng.choice([None, datetime(2009, 6, 14, 10, 11, 12), datetime(2003, 4, 2, 9),
                                         datetime(2000, 1, 1), datetime(2015, 3, 3, 3, 3, 3)])
                content = photo(f"label-{len(self.made)}-end", taken, self.rng.choice(CAMERAS))
                self.made.append(content)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)
            stamp = datetime(2016, 1, 1).timestamp() + self.rng.randint(0, 10 ** 7)
            os.utime(path, (stamp, stamp))

    def copy_folder(self):
        """The user's favourite backup method."""
        folders = [p for p in self.messy.iterdir() if p.is_dir()]
        if folders:
            folder = self.rng.choice(folders)
            target = self.messy / self.rng.choice(["Backup", "Lake Trip 2009"]) / f"Copy of {folder.name}"[:60]
            if not target.exists() and folder not in target.parents:
                shutil.copytree(folder, target)
        scan.scan(self.library)

    def rescan(self):
        scan.scan(self.library)

    def copy_now(self):
        result = organize.copy_plan(self.library, plan.make_plan(self.library))
        # A file that's gone or changed since the scan is a fair reason. Nothing else is.
        for path, why in result.failed:
            self.assertTrue(not os.path.exists(path) or "changed" in why, (path, why, self.steps))

    def crash(self):
        """Stop at a random moment, as if the power went out, then carry on."""
        name = self.rng.choice(["os.rename", "os.fsync", "os.utime", "photo_organizer.files.hash_file"])
        module, _, function = name.rpartition(".")
        real = getattr(__import__(module, fromlist=["x"]), function)
        countdown, after = [self.rng.randint(0, 4)], self.rng.random() < 0.5

        def interrupted(*args):
            countdown[0] -= 1
            if countdown[0] < 0 and not after:
                raise KeyboardInterrupt
            result = real(*args)
            if countdown[0] < 0:
                raise KeyboardInterrupt
            return result
        try:
            with mock.patch(name, interrupted):
                self.rng.choice([self.copy_now, self.undo, self.move])()
        except KeyboardInterrupt:
            pass

    def undo(self):
        try:
            organize.undo_last(self.library)
        except UserError:
            pass

    def set_aside(self):
        ids = [row["id"] for row in self.library.db.execute("SELECT id FROM files WHERE present AND kind != 'sidecar' ORDER BY id")]
        if ids:
            choice = self.rng.choice([review.decide, review.decide, review.bring_back])
            args = [review.ASIDE] if choice is review.decide else []
            choice(self.library, self.rng.sample(ids, self.rng.randint(1, min(5, len(ids)))), *args)

    def move(self):
        before = self.labels(self.library.folder)
        result = organize.move_misplaced(self.library, plan.make_plan(self.library))
        if not result.failed:
            self.assertEqual(self.labels(self.library.folder).keys() | before.keys(), self.labels(self.library.folder).keys(), self.steps)

    def answer(self):
        if waiting := scan.needs_help(self.library):
            ids = [row["id"] for row in self.rng.sample(waiting, self.rng.randint(1, len(waiting)))]
            if self.rng.random() < 0.5:
                scan.accept_dates(self.library, ids)
            else:
                scan.set_date(self.library, ids, datetime(1985, 1, 1, 12), self.rng.choice(["year", "decade", "month"]))
        if self.rng.random() < 0.3:
            scan.fix_clock(self.library, "PowerShot", datetime(2000, 1, 1), datetime(2010, 1, 1), timedelta(days=400))

    def change_album(self):
        choices = [c["path"] for c in albums.candidates(self.library)]
        existing = albums.albums(self.library)
        if choices and self.rng.random() < 0.6:
            folders = self.rng.sample(choices, self.rng.randint(1, min(3, len(choices))))
            if self.rng.random() < 0.3:
                albums.assign(self.library, folders, None)
            else:
                albums.create(self.library, folders, self.rng.choice(["Lake", "???", "CON", "a/b"]),
                              self.rng.choice(albums.TYPES), self.rng.random() < 0.5)
        elif existing and self.rng.random() < 0.3:
            albums.remove(self.library, self.rng.choice(existing)["id"])
        elif ids := [row["id"] for row in self.library.db.execute("SELECT id FROM files WHERE present ORDER BY id")]:
            picked = self.rng.sample(ids, min(4, len(ids)))
            if existing and self.rng.random() < 0.5:
                albums.add_photos(self.library, picked, self.rng.choice([None, self.rng.choice(existing)["id"]]))
            else:
                albums.create_from_photos(self.library, picked, self.rng.choice(["Party", "???"]))
        if existing := albums.albums(self.library):
            albums.edit(self.library, self.rng.choice(existing)["id"], type=self.rng.choice(albums.TYPES),
                        by_year=self.rng.random() < 0.5)

    def change_settings(self):
        settings = self.library.settings
        for name, value in vars(settings).items():
            if isinstance(value, bool):
                setattr(settings, name, self.rng.random() < 0.6)
        settings.layout = self.rng.choice(["albums", "albums", "month", "year"])
        self.library.save_settings()
        scan.update_dates(self.library)

    def lose_original(self):
        """The user deletes an original that is already in the library."""
        stored = self.labels(self.library.folder)
        safe = [p for p, (content, _) in self.snapshot().items() if LABEL.search(content)[0] in stored]
        if safe:
            self.rng.choice(safe).unlink()

    # --- Promises ---

    def labels(self, folder):
        found = Counter()
        for path in folder.rglob("*"):
            if path.is_file() and self.library.data not in path.parents:
                found[LABEL.search(path.read_bytes())[0]] += 1
        return found

    def verify(self):
        messy, tidy = self.labels(self.messy), self.labels(self.library.folder)
        # 1. No photo that was ever made has vanished from both places.
        written = messy.keys() | tidy.keys()
        self.ever |= written
        self.assertEqual(self.ever - written, set(), f"lost: {self.steps}")

        # 2. The records match the files on the drive, both ways.
        done = {row["dest"]: row for row in self.library.db.execute("SELECT * FROM copies WHERE state = 'done'")}
        self.assertEqual(sorted(done), self.tidy_files(), self.steps)
        self.assertEqual(len({dest.casefold() for dest in done}), len(done), "names that clash on Windows")

        # 3. Every file has exactly one outcome.
        ready = plan.make_plan(self.library)
        outcomes = Counter([i.file["path"] for i in ready.items] + [r["path"] for r in ready.waiting]
                           + [r["path"] for r, _ in ready.duplicates] + [r["path"] for r in ready.already_done]
                           + [r["path"] for r, _ in ready.left_out])
        known = {r["path"]: r for r in self.library.db.execute("SELECT * FROM files WHERE present")}
        for path, row in known.items():
            self.assertEqual(outcomes[path], 1 if row["hash"] else 0, (path, self.steps))
        dests = [i.dest.casefold() for i in ready.items]
        self.assertEqual(len(set(dests)), len(dests), self.steps)
        self.assertFalse(set(dests) & {d.casefold() for d in done}, self.steps)
        listed = Counter(os.path.join(r["Old folder"], r["Old name"]) for r in report.rows(self.library, ready))
        self.assertEqual({p for p in known if listed[p] != 1}, set(), self.steps)

        # 4. "Safe" means the photo really is in the library.
        checked = organize.check(self.library, ready)
        scanned = [p for p, r in known.items() if r["kind"] != "sidecar" and os.path.exists(p)]
        self.assertEqual(checked.changed, [], self.steps)
        if checked.all_safe:
            for path in scanned:
                with open(path, "rb") as f:
                    self.assertIn(LABEL.search(f.read())[0], tidy, (path, self.steps))
