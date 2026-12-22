"""End-to-end: messy folders in, tidy library out."""

import contextlib
import csv
import io
import json
import os
import shutil
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

from photo_organizer import albums, exiftool, files, organize, plan, report, scan
from photo_organizer.__main__ import main
from photo_organizer.library import Library, UserError

from .helpers import LibraryTest, jpeg


class Copying(LibraryTest):
    def test_tidy_layout_and_untouched_originals(self):
        party = self.add("stuff/Grandma's 80th/DCIM/IMG_1.JPG", taken="2009:06:14 15:30:22")
        self.add("stuff/New Folder/IMG_2.JPG", taken="2009:06:20 10:00:00")
        self.add("1985/scan0001.jpg")
        self.add("mystery.jpg")
        self.scan()
        albums.create(self.library, [party.parent.parent], "Grandma's 80th")
        before = self.snapshot()
        report = self.copy()
        self.assertEqual((report.copied, report.failed), (3, []))
        self.assertEqual(self.tidy_files(), [
            "1985/1985 (month unknown)/1985_scan0001.jpg",
            "2009/2009-06 June/2009-06-20_100000.jpg",
            "2009/2009-06-14 Grandma's 80th/2009-06-14_153022.jpg"])
        self.assertEqual(self.snapshot(), before)
        checked = self.check()
        self.assertEqual((checked.found, checked.safe, checked.waiting, checked.all_safe), (4, 3, 1, False))

    def test_answering_dates_releases_the_photo(self):
        self.add("mystery.jpg")
        self.scan()
        [row] = scan.needs_help(self.library)
        scan.set_date(self.library, [row["id"]], datetime(1980, 1, 1, 12), "decade")
        self.assertEqual(self.copy().dates_saved, 1)
        [name] = self.tidy_files()
        self.assertEqual(name, "1980s/1980s_mystery.jpg")
        with exiftool.ExifTool() as tool:
            path = self.library.path_of(name)
            self.assertEqual(tool.read([path])[path]["DateTimeOriginal"], "1980:01:01 12:00:00")
        self.assertTrue(self.check().all_safe)

    def test_duplicates_are_copied_once(self):
        for name in ("a.jpg", "copies/a (1).jpg", "Beach/deep/er/a.jpg"):
            self.add(name, jpeg("same"), taken="2010:01:02 03:04:05")
        report = self.copy()
        self.assertEqual(report.copied, 1)
        self.assertEqual(self.check().safe, 3)

    def test_same_moment_and_running_twice(self):
        for i in range(3):
            self.add(f"{i}.jpg", taken="2010:01:02 03:04:05")
        self.copy()
        self.assertEqual(len(self.tidy_files()), 3)
        self.add("late.jpg", taken="2010:01:02 03:04:05")
        result = self.scan()
        self.assertEqual((len(result.items), len(result.already_done)), (1, 3))
        self.copy()
        self.assertEqual(len(self.tidy_files()), 4)

    def test_never_overwrites_a_strangers_file(self):
        self.add("a.jpg", taken="2010:01:02 03:04:05")
        theirs = self.library.folder / "2010/2010-01 January/2010-01-02_030405.JPG"
        theirs.parent.mkdir(parents=True)
        theirs.write_text("mine!")
        self.copy()
        self.assertEqual(theirs.read_text(), "mine!")
        self.assertEqual(len(self.tidy_files()), 2)

    def test_awkward_names(self):
        for name in ("  spaces  .jpg", "Noël été.jpg", "日本.jpg", "#hash.jpg", "-dash.jpg", "100%.jpg"):
            self.add(f"Zoë's  & Co/{name}", taken="2010:01:02 03:04:05")
        self.library.settings.rename_files = False
        self.assertEqual(self.copy().copied, 6)
        self.assertEqual({name.split("/")[0] for name in self.tidy_files()}, {"2010"})  # dates were read
        self.assertTrue(self.check().all_safe)

    @unittest.skipIf(os.name == "nt", "Windows doesn't allow these names")
    def test_unusable_names_are_reported(self):
        self.add("line\nbreak.jpg")
        with open(os.fsencode(self.messy) + b"/caf\xe9.jpg", "wb") as f:
            f.write(jpeg("latin"))
        self.assertEqual(self.scan().items, [])
        self.assertEqual(len(self.check().unreadable), 2)

    def test_very_long_paths(self):
        deep = "/".join(["a rather long folder name for photos"] * 9)
        path = self.messy / deep / "IMG_20100102_030405.jpg"
        os.makedirs(files.os_path(path.parent))
        with open(files.os_path(path), "wb") as f:
            f.write(jpeg("deep"))
        self.addCleanup(shutil.rmtree, files.os_path(self.messy), ignore_errors=True)
        self.assertEqual(self.copy().copied, 1)
        self.assertEqual(self.tidy_files(), ["2010/2010-01 January/2010-01-02_030405.jpg"])

    def test_empty_and_other_files_are_reported(self):
        self.add("empty.jpg", b"")
        self.add("notes.txt", b"hello")
        self.scan()
        reasons = {r["reason"] for r in self.library.db.execute("SELECT reason FROM notices")}
        self.assertEqual(reasons, {"empty", "other"})
        self.assertFalse(self.check().all_safe)

    def test_corrupt_photo_is_still_copied(self):
        self.add("IMG_20100102_030405.jpg", b"not really a jpeg")
        self.assertEqual(self.copy().copied, 1)
        self.assertEqual(self.library.path_of(self.tidy_files()[0]).read_bytes(), b"not really a jpeg")

    def test_file_changed_after_scan(self):
        path = self.add("a.jpg", taken="2010:01:02 03:04:05")
        ready = self.scan()
        path.write_bytes(jpeg("edited"))
        report = organize.copy_plan(self.library, ready)
        self.assertEqual(report.copied, 0)
        self.assertIn("changed", report.failed[0][1])
        self.assertEqual(self.tidy_files(), [])

    def test_layouts_and_names(self):
        self.add("a.jpg", taken="2010:01:02 03:04:05", Make="Canon", Model="Canon EOS 5D")
        self.library.settings.layout, self.library.settings.camera_in_names = "year", True
        self.assertEqual(self.scan().items[0].dest, "2010/2010-01-02_030405_Canon-EOS-5D.jpg")

    def test_unsure_dates_can_go_to_their_own_folder(self):
        self.add("mystery.jpg")
        self.library.settings.hold_unsure_dates = False
        self.assertEqual(self.scan().items[0].dest, "Date Unknown/mystery.jpg")


class Folders(LibraryTest):
    def test_cars_year_is_not_the_photos_year(self):
        for i in range(3):
            self.add(f"1957 Tractor/{i}.jpg", taken=f"2012:05:0{i + 1} 10:00:00")
        self.add("1957 Tractor/undated.jpg")
        result = self.scan()
        self.assertEqual({item.dest.split("/")[0] for item in result.items}, {"2012"})
        self.assertEqual(len(result.waiting), 1)

    def test_events_above_dated_folders(self):
        self.add("Lake Trip/2010-01-02/a.jpg", taken="2010:01:02 03:04:05")
        self.add("Lake Trip/2010/b.jpg")
        self.scan()
        [event] = albums.candidates(self.library)
        self.assertEqual((event["label"], event["photos"]), ("Lake Trip", 2))
        albums.create(self.library, [event["path"]], event["label"])
        self.assertEqual(set(self.scan().folders()), {"2010/2010-01-02 Lake Trip"})  # the exact date names it

    def test_date_from_a_camera_sidecar(self):
        self.add("MVI_1.AVI", b"movie")
        self.add("MVI_1.THM", jpeg("thumb"))
        with exiftool.ExifTool() as tool:
            tool.run("-DateTimeOriginal=2010:01:02 03:04:05", "-overwrite_original", str(self.messy / "MVI_1.THM"))
        self.assertEqual({item.dest for item in self.scan().items},
                         {"2010/2010-01 January/2010-01-02_030405.avi", "2010/2010-01 January/2010-01-02_030405.thm"})


    def test_choosing_an_album_by_relative_path(self):
        self.add("Lake Trip/a.jpg", taken="2010:01:02 03:04:05")
        self.scan()
        relative = os.path.join(self.messy, "..", "messy", "Lake Trip")
        with contextlib.redirect_stdout(io.TextIOWrapper(io.BytesIO(), encoding="utf-8")):
            self.assertEqual(main([str(self.library.folder), "albums", "--add", relative]), 0)
        self.assertEqual(set(plan.make_plan(self.library).folders()), {"2010/2010-01-02 Lake Trip"})


    def test_changing_an_answer_for_a_folder(self):
        self.add("1957 Tractor/a.jpg")
        self.add("other.jpg")
        messy = self.messy.rename(self.root / "2012")
        with Library(self.root / "tidy2") as library:
            library.add_source(messy)
            scan.scan(library)
            folder = str(messy / "1957 Tractor")
            for answer in ("2010", "2011"):
                with contextlib.redirect_stdout(io.TextIOWrapper(io.BytesIO(), encoding="utf-8")):
                    self.assertEqual(main([str(library.folder), "dates", folder, answer]), 0)
                answered = library.db.execute("SELECT date FROM files WHERE user_date IS NOT NULL").fetchall()
                self.assertEqual([row["date"][:4] for row in answered], [answer])
            [event] = albums.candidates(library)
            self.assertEqual(event["label"], "1957 Tractor")  # the tractor's year stays in the name


class Albums(LibraryTest):
    def folders(self):
        return set(plan.make_plan(self.library).folders())

    def names(self):
        return {a["name"] for a in albums.albums(self.library)}

    def test_only_dated_names_that_fit_are_preselected(self):
        self.add("2010-01 Lake Trip/a.jpg", taken="2010:01:02 03:04:05")
        self.add("Fair 2011/b.jpg", taken="2011:03:02 03:04:05")
        self.add("Crafts/c.jpg", taken="2010:01:02 03:04:05")
        self.add("2005-01 Town/d.jpg", taken="2010:01:02 03:04:05")
        self.add("2010-01/e.jpg", taken="2010:01:02 03:04:05")
        self.add("Backup 2010/f.jpg", taken="2010:01:02 03:04:05")
        self.scan()
        self.assertEqual(self.names(), {"Lake Trip", "Fair"})

    def test_saying_no_is_remembered(self):
        path = self.add("2010-01 Lake Trip/a.jpg", taken="2010:01:02 03:04:05")
        self.scan()
        albums.assign(self.library, [path.parent], None)
        self.scan()
        self.assertEqual((self.names(), self.folders()), (set(), {"2010/2010-01 January"}))

    def test_preselecting_can_be_switched_off(self):
        self.library.settings.preselect_events = False
        self.add("2010-01 Lake Trip/a.jpg", taken="2010:01:02 03:04:05")
        self.scan()
        self.assertEqual(self.names(), set())

    def test_same_event_name_in_different_years(self):
        self.add("Christmas 2009/a.jpg", taken="2009:12:25 10:00:00")
        self.add("Christmas 2010/b.jpg", taken="2010:12:25 10:00:00")
        self.scan()
        self.assertEqual(self.folders(), {"2009/2009-12-25 Christmas", "2010/2010-12-25 Christmas"})

    def test_subject_from_several_folders(self):
        one = self.add("Tractor/a.jpg", taken="2010:01:02 03:04:05").parent
        two = self.add("Old tractor/b.jpg", taken="2012:01:02 03:04:05").parent
        self.scan()
        number = albums.create(self.library, [one], "Red Tractor", albums.SUBJECT)
        albums.assign(self.library, [two], number)
        self.assertEqual(self.folders(), {"2010/Red Tractor", "2012/Red Tractor"})
        albums.edit(self.library, number, by_year=False)
        self.assertEqual(self.folders(), {"Subjects/Red Tractor"})
        albums.edit(self.library, number, type=albums.EVENT)
        self.assertEqual(self.folders(), {"2010/2010-01-02 Red Tractor"})
        albums.assign(self.library, [one, two], None)
        self.assertEqual(self.names(), set())

    def test_event_folder_stays_put_for_later_photos(self):
        self.add("2010-01 Lake Trip/a.jpg", taken="2010:01:05 03:04:05")
        self.copy()
        self.add("2010-01 Lake Trip/b.jpg", taken="2010:01:02 03:04:05")
        self.copy()
        self.assertEqual({n.rpartition("/")[0] for n in self.tidy_files()}, {"2010/2010-01-05 Lake Trip"})

    def test_undated_photo_does_not_drag_its_event_along(self):
        self.library.settings.hold_unsure_dates = False
        folder = self.add("Lake Trip/a.jpg").parent
        self.scan()
        albums.create(self.library, [folder], "Lake Trip")
        self.copy()
        self.add("Lake Trip/b.jpg", taken="2010:01:05 03:04:05")
        self.scan()
        self.assertEqual(self.folders(), {"2010/2010-01-05 Lake Trip"})

    def test_library_from_the_first_version_is_upgraded(self):
        path = self.add("Lake Trip/a.jpg", taken="2010:01:02 03:04:05")
        self.scan()
        self.library.db.executescript("""
            DROP TABLE albums; DROP TABLE album_folders; PRAGMA user_version = 1;
            CREATE TABLE events (path TEXT PRIMARY KEY, label TEXT NOT NULL, folder TEXT);""")
        with self.library.db as db:
            db.execute("INSERT INTO events VALUES (?, 'Lake', '2010/Kept')", (str(path.parent),))
        for _ in range(2):
            with Library(self.library.folder) as again:
                self.assertEqual(set(plan.make_plan(again).folders()), {"2010/Kept"})
        self.assertTrue((self.library.data / "library-before-v2.db").exists())


class Reporting(LibraryTest):
    def test_every_file_is_listed(self):
        self.add("a.jpg", taken="2010:01:02 03:04:05")
        self.add("sub/a.jpg", (self.messy / "a.jpg").read_bytes())
        self.copy()
        self.add("mystery.jpg")
        self.add("=notes.txt", b"hello")
        self.add("1985/b.jpg")
        rows = report.rows(self.library, self.scan())
        self.assertEqual({r["Old name"]: r["Result"] for r in rows if r["Old folder"] == str(self.messy)},
                         {"a.jpg": "In the library", "mystery.jpg": "Waiting for a date", "=notes.txt": "Left out"})
        self.assertEqual(len(rows), 5)
        report.write_csv(rows, self.root / "report.csv")
        with open(self.root / "report.csv", newline="", encoding="utf-8-sig") as f:
            self.assertIn("'=notes.txt", [r["Old name"] for r in csv.DictReader(f)])

    def test_odd_results_are_pointed_out(self):
        for i in range(5):
            self.add(f"2003/{i}.jpg", taken="2010:01:02 03:04:05")
        self.library.settings.flag_date_conflicts = False
        found = " ".join(report.worth_checking(self.library, self.scan()))
        self.assertIn("5 of 5 photos", found)
        self.assertIn("5 different photos all say", found)


class Together(LibraryTest):
    def names(self):
        return sorted(Path(item.dest).name for item in self.scan().items)

    def test_raw_live_and_sidecars_share_a_name(self):
        self.add("IMG_1.JPG", taken="2010:01:02 03:04:05")
        for name in ("IMG_1.CR2", "IMG_1.MOV", "IMG_1.AAE", "IMG_1.JPG.xmp"):
            self.add(name, name.encode())
        stem = "2010-01-02_030405"
        self.assertEqual(self.names(), [stem + e for e in (".aae", ".cr2", ".jpg", ".jpg.xmp", ".mov")])
        self.library.settings.copy_sidecars = False
        self.assertEqual(len(self.names()), 3)

    def test_nothing_is_lost_when_duplicates_have_different_companions(self):
        for folder, extra in (("a", "IMG_1.CR2"), ("b/c", "IMG_1.MOV")):
            self.add(f"{folder}/IMG_1.JPG", jpeg("same"), taken="2010:01:02 03:04:05")
            self.add(f"{folder}/{extra}", extra.encode())
            self.add(f"{folder}/IMG_1.xmp", folder.encode())
        self.assertEqual(self.copy().copied, 5)
        self.assertEqual({Path(n).name.split(".")[0] for n in self.tidy_files()}, {"2010-01-02_030405", "2010-01-02_030405_2"})

    def test_video_arriving_later_joins_its_photo(self):
        self.add("IMG_1.JPG", taken="2010:01:02 03:04:05")
        self.copy()
        self.add("IMG_1.MOV", b"movie")
        self.copy()
        self.assertEqual(self.tidy_files()[1], "2010/2010-01 January/2010-01-02_030405.mov")

    def test_google_takeout(self):
        taken = int(datetime(2010, 1, 2, 3, 4, 5).timestamp())
        data = json.dumps({"photoTakenTime": {"timestamp": str(taken)}, "description": "At the lake",
                           "geoData": {"latitude": -33.5, "longitude": 151.25}}).encode()
        for photo, sidecar in (("a.jpg", "a.jpg.json"), ("b.jpg", "b.jpg.supplemental-metadata.json"),
                               ("c(1).jpg", "c.jpg(1).json"), ("d.jpg", "d.jpg.suppl.json"), ("e.jpg", "e.jpg.json")):
            self.add(photo)
            self.add(sidecar, data)
        self.add("e-edited.jpg")
        self.copy()
        self.assertEqual(scan.needs_help(self.library), [])
        photos = [self.library.path_of(n) for n in self.tidy_files() if n.endswith(".jpg")]
        self.assertEqual(len(photos), 6)
        with exiftool.ExifTool() as tool:
            for meta in tool.read(photos).values():
                self.assertEqual(meta["DateTimeOriginal"], "2010:01:02 03:04:05")
                self.assertAlmostEqual(meta["GPSLatitude"], -33.5)
                self.assertEqual(meta["Description"], "At the lake")


class Fixing(LibraryTest):
    def test_clock_fix_is_written_to_the_copy(self):
        self.add("a.jpg", taken="2005:03:01 10:00:00", Make="Canon", Model="A70")
        self.scan()
        scan.fix_clock(self.library, "Canon A70", datetime(2005, 1, 1), datetime(2006, 1, 1), timedelta(days=365, hours=3))
        self.assertEqual(self.copy().dates_saved, 1)
        path = self.library.path_of(self.tidy_files()[0])
        with exiftool.ExifTool() as tool:
            self.assertEqual(tool.read([path])[path]["DateTimeOriginal"], "2006:03:01 13:00:00")


class Safety(LibraryTest):
    def test_undo(self):
        self.add("a.jpg", taken="2010:01:02 03:04:05")
        gone = self.add("b.jpg", taken="2011:01:02 03:04:05")
        self.add("c.jpg", taken="2012:01:02 03:04:05")
        self.copy()
        gone.unlink()
        edited = self.library.path_of("2012/2012-01 January/2012-01-02_030405.jpg")
        edited.write_bytes(b"edited")
        report = organize.undo_last(self.library)
        self.assertEqual((report.removed, len(report.kept)), (1, 2))
        self.assertFalse((self.library.folder / "2010").exists())
        self.assertEqual(len(self.tidy_files()), 2)
        with self.assertRaises(UserError):
            organize.undo_last(self.library)
        self.assertEqual(len(self.scan().items), 1)

    def test_check_notices_damage_and_loss(self):
        self.add("a.jpg", taken="2010:01:02 03:04:05")
        self.add("b.jpg", taken="2010:01:03 03:04:05")
        self.copy()
        first, second = map(self.library.path_of, self.tidy_files())
        first.write_bytes(b"damaged")
        second.unlink()
        report = self.check()
        self.assertEqual((len(report.changed), len(report.missing), report.all_safe), (1, 1, False))

    def test_interrupted_copy_recovers(self):
        self.add("a.jpg", taken="2010:01:02 03:04:05")
        self.add("b.jpg", taken="2010:01:03 03:04:05")
        ready, rename = self.scan(), os.rename

        for crash_after_rename in (False, True):
            def crash(source, dest):
                if crash_after_rename:
                    rename(source, dest)
                raise KeyboardInterrupt
            with mock.patch("os.rename", crash), self.assertRaises(KeyboardInterrupt):
                organize.copy_plan(self.library, ready)
            organize.recover(self.library)
            ready = self.scan()
            self.assertEqual(len(ready.items), 1 if crash_after_rename else 2)
        self.copy()
        self.assertEqual(len(self.tidy_files()), 2)
        self.assertTrue(self.check().all_safe)

    def test_drive_filling_up_stops_cleanly(self):
        self.add("a.jpg", taken="2010:01:02 03:04:05")
        ready = self.scan()
        with mock.patch("photo_organizer.files.copy_verified", side_effect=OSError(28, "No space left")), \
                self.assertRaisesRegex(UserError, "drive is full"):
            organize.copy_plan(self.library, ready)
        with mock.patch("shutil.disk_usage", return_value=mock.Mock(free=1000)), \
                self.assertRaisesRegex(UserError, "Not enough space"):
            organize.copy_plan(self.library, ready)

    def test_missing_drive_is_not_mistaken_for_deleted_photos(self):
        self.add("a.jpg", taken="2010:01:02 03:04:05")
        self.scan()
        self.messy.rename(self.root / "unplugged")
        with self.assertRaisesRegex(UserError, "plugged in"):
            self.scan()
        self.assertEqual(len(plan.make_plan(self.library).items), 1)

    def test_overlapping_folders_are_refused(self):
        inside = self.messy / "sub"
        inside.mkdir()
        for bad in (inside, self.root, self.library.folder, self.root / "nowhere"):
            with self.assertRaises(UserError):
                self.library.add_source(bad)

    def test_library_inside_the_messy_folder_is_not_scanned(self):
        self.add("a.jpg", taken="2010:01:02 03:04:05")
        with Library(self.messy / "tidy") as library:
            library.add_source(self.messy)
            for _ in range(2):
                scan.scan(library)
                organize.copy_plan(library, plan.make_plan(library))
            self.assertEqual(library.db.execute("SELECT count(*) FROM files").fetchone()[0], 1)

    def test_settings_are_remembered(self):
        self.library.settings.rename_files = False
        self.library.save_settings()
        with Library(self.library.folder) as again:
            self.assertFalse(again.settings.rename_files)
