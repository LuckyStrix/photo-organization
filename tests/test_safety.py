"""Nothing lost, nothing overwritten, and honest answers when things go wrong."""

import csv
import json
import os
import shutil
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

from photo_organizer import albums, exiftool, files, organize, plan, report, scan
from photo_organizer.library import Library, UserError

from .helpers import OLD, LibraryTest, jpeg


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
            self.reopen()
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
        self.reopen()
        self.assertFalse(self.library.settings.rename_files)

    def test_only_one_app_at_a_time(self):
        with self.assertRaisesRegex(UserError, "already open"):
            Library(self.library.folder)

    def test_broken_exiftool_stops_the_scan(self):
        self.add("a.jpg", taken="2010:01:02 03:04:05")
        with mock.patch.object(exiftool.ExifTool, "run", side_effect=OSError), self.assertRaisesRegex(UserError, "exiftool"):
            self.scan()
        with self.assertRaisesRegex(UserError, "Scan first"):
            plan.make_plan(self.library)

    def test_unread_file_waits_and_is_read_next_time(self):
        self.add("IMG_20090505_101112.jpg", taken="2010:01:02 03:04:05")
        real = exiftool.ExifTool.run

        def fails_to_read(tool, *args, **kwargs):
            if "-json" in args:
                raise OSError
            return real(tool, *args, **kwargs)
        with mock.patch.object(exiftool.ExifTool, "run", fails_to_read):
            self.assertEqual(len(self.scan().waiting), 1)
        self.library.settings.flag_date_conflicts = False
        self.assertEqual(self.scan().items[0].dest, "2010/2010-01 January/2010-01-02_030405.jpg")

    def test_interrupted_scan_blocks_planning(self):
        self.add("a.jpg", taken="2010:01:02 03:04:05")
        self.copy()
        self.add("b.jpg", taken="2010:01:02 03:04:05")
        with mock.patch("photo_organizer.files.hash_file", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            self.scan()
        with self.assertRaisesRegex(UserError, "Scan first"):
            self.check()

    def test_check_looks_at_the_folders_as_they_are_now(self):
        self.add("a.jpg", taken="2010:01:02 03:04:05")
        self.copy()
        self.assertTrue(self.check().all_safe)
        self.add("new.jpg")
        report = self.check()
        self.assertEqual((len(report.new), report.all_safe), (1, False))
        self.messy.rename(self.root / "gone")
        self.assertFalse(self.check().all_safe)

    def test_check_mentions_what_was_left_out(self):
        self.add("a.jpg", taken="2010:01:02 03:04:05")
        self.add("a.xmp", b"edits")
        self.add("video.zip", b"zip")
        self.scan()
        self.library.settings.copy_sidecars = False
        organize.copy_plan(self.library, plan.make_plan(self.library))
        self.library.settings.copy_sidecars = True
        report = self.check()
        self.assertEqual((len(report.left_out), len(report.not_copied), report.all_safe), (1, 1, False))

    def test_emptied_source_is_questioned(self):
        path = self.add("a.jpg", taken="2010:01:02 03:04:05")
        self.scan()
        path.unlink()
        with self.assertRaisesRegex(UserError, "looks empty"):
            self.scan()

    def test_hidden_folders_and_other_libraries(self):
        self.add(".picasaoriginals/a.jpg", taken="2010:01:02 03:04:05")
        self.add(".thumbnails/b.jpg")
        with Library(self.messy / "another library"):
            self.add("another library/c.jpg")
        self.assertEqual(len(self.scan().items), 1)

    @unittest.skipIf(os.name == "nt", "needs permission on Windows")
    def test_undo_when_the_original_became_a_link_to_the_copy(self):
        path = self.add("a.jpg", taken="2010:01:02 03:04:05")
        self.copy()
        path.unlink()
        path.symlink_to(self.library.path_of(self.tidy_files()[0]))
        self.assertEqual(organize.undo_last(self.library).removed, 0)
        self.assertEqual(len(self.tidy_files()), 1)

    def test_undo_needs_the_originals_drive(self):
        self.add("a.jpg", taken="2010:01:02 03:04:05")
        self.copy()
        self.messy.rename(self.root / "unplugged")
        with self.assertRaisesRegex(UserError, "plug it in"):
            organize.undo_last(self.library)
        (self.root / "unplugged").rename(self.messy)
        self.assertEqual(organize.undo_last(self.library).removed, 1)

    def test_deleted_library_file_can_be_brought_back(self):
        self.add("a.jpg", taken="2010:01:02 03:04:05")
        self.copy()
        self.library.path_of(self.tidy_files()[0]).unlink()
        self.assertEqual(self.copy().copied, 0)
        self.assertEqual(organize.forget_missing(self.library), 1)
        self.assertEqual(self.copy().copied, 1)

    def test_answers_follow_the_photo_not_its_name(self):
        path = self.add("IMG_1.jpg")
        twin = self.add("other/IMG_1.jpg", path.read_bytes())
        self.scan()
        [row] = scan.needs_help(self.library)
        scan.set_date(self.library, [row["id"]], datetime(1985, 1, 1), "year")
        self.assertEqual(scan.needs_help(self.library), [])
        twin.unlink()
        self.add("IMG_1.jpg", jpeg("different"), taken="2015:03:03 10:00:00")
        self.assertEqual(self.scan().items[0].dest, "2015/2015-03 March/2015-03-03_100000.jpg")

    def test_identical_photos_in_disagreeing_folders(self):
        self.add("1985 Beach/a.jpg", jpeg("same"))
        self.add("1992 Birthday/a.jpg", jpeg("same"))
        self.assertEqual(len(self.scan().waiting), 1)

    def test_unrelated_files_sharing_a_name(self):
        self.add("IMG_1.JPG", taken="2010:01:02 03:04:05")
        self.add("IMG_1.AVI", b"another day", mtime=OLD - 10 ** 8)
        self.add("IMG_1.PNG", jpeg("another picture"))
        self.assertEqual(len(self.scan().waiting), 2)

    def test_photo_keeps_its_own_date_when_the_answer_is_vaguer(self):
        self.add("a.jpg", taken="2010:07:02 10:00:00", Model="MX100 series")
        self.scan()
        scan.set_date(self.library, [scan.needs_help(self.library)[0]["id"]], datetime(2010, 1, 1), "year")
        self.assertEqual(self.copy().dates_saved, 0)

    def test_long_names_in_any_language(self):
        name = ("日" * 80 + ".jpeg") if os.name == "nt" else ("日" * 83 + ".jpeg")
        self.add(f"1985-06-01 Beach/{name}")
        self.assertEqual((self.copy().failed, len(self.tidy_files())), ([], 1))
        self.scan()

    def test_date_that_cannot_be_written_twice_in_a_row(self):
        for i in range(3):
            self.add(f"1985/{i}.jpg")
        real, calls = exiftool.ExifTool.write, []

        def first_fails(tool, path, tags):
            calls.append(path)
            if len(calls) == 1:
                Path(f"{path}_exiftool_tmp").write_bytes(b"left behind")
                return False
            return real(tool, path, tags)
        with mock.patch.object(exiftool.ExifTool, "write", first_fails):
            report = self.copy()
        self.assertEqual((report.dates_saved, len(report.dates_failed), report.copied), (2, 1, 3))


class Commands(LibraryTest):
    def test_report_never_replaces_other_files(self):
        photo = self.add("a.jpg", taken="2010:01:02 03:04:05")
        inside = self.add("list.csv", b"mine")
        other = self.root / "other.csv"
        other.write_text("mine")
        self.scan()
        before = self.snapshot()
        for bad in (photo, inside, other):
            self.assertEqual(self.run_command("report", bad)[0], 2)
        self.assertEqual((self.snapshot(), other.read_text()), (before, "mine"))
        for _ in range(2):
            self.assertEqual(self.run_command("report")[0], 0)

    def test_mistyped_library(self):
        code, said = self.run_command("check", library=self.root / "tidyy")
        self.assertEqual(code, 2)
        self.assertIn("no tidy library", said)
        self.assertFalse((self.root / "tidyy").exists())

    def test_bad_answers(self):
        self.add("a.jpg")
        self.scan()
        for bad in (("999", "2009"), ("1", "2103-04-01"), ("1", "0209"), ("²", "2009"), ("1", "June"), ("~nobody/x", "2009")):
            with self.subTest(bad):
                self.assertEqual(self.run_command("dates", *bad)[0], 2)
        self.assertEqual(self.run_command("dates", "1", "2009")[0], 0)

    def test_every_command_runs(self):
        folder = self.add("2010-01 Trip/a.jpg", taken="2010:01:02 03:04:05").parent
        for command in (["scan"], ["albums"], ["albums", "1", "--subject", "--one-folder", "--name", "Trips"], ["dates"], ["preview"],
                        ["copy"], ["check"], ["report"], ["settings", "rename_files=off"], ["copy", "--missing"], ["undo"],
                        ["albums", "--remove", folder], ["scan", "--remove", self.messy]):
            with self.subTest(command):
                code, said = self.run_command(*command)
                self.assertEqual(code, 0, said)
