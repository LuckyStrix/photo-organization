"""End-to-end: messy folders in, tidy library out."""

import json
import os
import shutil
import unittest
from datetime import datetime, timedelta
from pathlib import Path

from photo_organizer import albums, exiftool, files, organize, report, scan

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
        self.assertEqual({Path(n).name.split(".")[0] for n in self.tidy_files()}, {"2010-01-02_030405", "2010-01-02_030405 (2)"})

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
