"""Damaged and similar photos, junk, setting aside, moving, exports, backups, iPhone photos and clocks."""

import base64
import io
import json
import os
import shutil
import unittest
import zipfile
from datetime import datetime, timedelta
from unittest import mock

from PIL import Image, ImageDraw

from photo_organizer import ai, backup, exports, looks, organize, plan, review, scan
from photo_organizer.library import Library, UserError

from .helpers import OLD, LibraryTest

# A 64x48 photo by an "iPhone 8" on 2019-07-04, teal with a red corner.
_HEIC = base64.b64decode(
    "AAAAHGZ0eXBoZWljAAAAAG1pZjFoZWljbWlhZgAAAb5tZXRhAAAAAAAAACFoZGxyAAAAAAAAAABwaWN0AAAAAAAAAAAAAAAAAAAAADRpbG9jAAAAAERA"
    "AAIAAQAAAAAB4gABAAAAAAAAADYAAgAAAAACGAABAAAAAAAAAHIAAAA4aWluZgAAAAAAAgAAABVpbmZlAgAAAAABAABodmMxAAAAABVpbmZlAgAAAQAC"
    "AABFeGlmAAAAAA5waXRtAAAAAAABAAAA/WlwcnAAAADdaXBjbwAAAHZodmNDAQNwAAAAkAAAAAAAHvAA/P34+AAADwNgAAEAGEABDAH//wNwAAADAJAA"
    "AAMAAAMAHroCQGEAAQAqQgEBA3AAAAMAkAAAAwAAAwAeoCCBBZbq5Ka5uAhoMCAAAAMDIAAAAwAhYgABAAZEAcFzwIkAAAATY29scm5jbHgAAQANAAaA"
    "AAAAFGlzcGUAAAAAAAAAQAAAAEAAAAAoY2xhcAAAAEAAAAABAAAAMAAAAAEAAAAAAAAAAv////AAAAACAAAAEHBpeGkAAAAAAwgICAAAABhpcG1hAAAA"
    "AAAAAAEAAQWBAgMFhAAAABppcmVmAAAAAAAAAA5jZHNjAAIAAQABAAAAsG1kYXQAAAAyKAGvWPkS3f/WE/+dNIcNXLxzDUKweLJOfsWa2plOx9atc22O"
    "g2H/LU1oRMlGSpA4lWAAAAAGRXhpZgAATU0AKgAAAAgAAwEPAAIAAAAGAAAAMgEQAAIAAAAJAAAAOIdpAAQAAAABAAAAQgAAAABBcHBsZQBpUGhvbmUg"
    "OAAAAAGQAwACAAAAFAAAAFQAAAAAMjAxOTowNzowNCAxMDoxMToxMgA=")


def picture(seed=1, size=(640, 480), turn=0, quality=90, camera=None, taken=None, form="JPEG"):
    """A picture with enough going on to tell it apart from those with other seeds."""
    image = Image.new("RGB", (640, 480), ((seed * 53) % 256, (seed * 97) % 256, 120))
    draw = ImageDraw.Draw(image)
    for i in range(12):
        x, y = (seed * 131 + i * 173) % 600, (seed * 71 + i * 97) % 440
        draw.ellipse((x, y, x + 40 + i * 9, y + 30 + i * 11), fill=((i * 60 + seed * 11) % 256, (i * 90) % 256, (seed * 31) % 256))
    image = image.resize(size)
    if turn:
        image = image.rotate(turn, expand=True)
    exif = Image.Exif()
    if camera:
        exif[0x0110] = camera
    if taken:
        exif.get_ifd(0x8769)[0x9003] = taken
    out = io.BytesIO()
    image.save(out, form, quality=quality, exif=exif)
    return out.getvalue()


class CleanUpTest(LibraryTest):
    def suggestions(self):
        return review.review(self.library, self.scan())

    def names(self, photos):
        return [os.path.basename(p["path"]) for p in photos]

    def ids(self, *names):
        return [r["id"] for n in names for r in self.library.db.execute("SELECT id FROM files WHERE path LIKE ?", (f"%{n}",))]


class Damaged(CleanUpTest):
    def test_finds_damage_and_a_good_copy(self):
        whole = picture(1, taken="2010:01:02 03:04:05")
        self.add("good/a.jpg", whole)
        self.add("bad/a.jpg", whole[:len(whole) * 2 // 3])
        self.add("bad/zeros.jpg", bytes(5000))
        self.add("bad/tail.jpg", picture(2)[:9000] + bytes(20000))
        self.add("bad/text.jpg", b"<html>Not found</html>" * 100)
        self.add("fine.png", picture(3, form="PNG"))
        found = {os.path.basename(p["path"]): good for p, good in self.suggestions()["damaged"]}
        self.assertEqual(set(found), {"a.jpg", "zeros.jpg", "tail.jpg", "text.jpg"})
        self.assertTrue(found["a.jpg"]["path"].endswith(os.path.join("good", "a.jpg")))
        self.assertIsNone(found["zeros.jpg"])

    def test_no_false_alarms(self):
        self.add("odd.jpg", picture(1) + b"extra data some phones add")
        self.add("padded.jpg", picture(2) + bytes(4096))
        self.add("really-heic.jpg", _HEIC)
        self.add("webp.jpg", picture(4, form="WEBP"))
        self.add("raw.cr2", b"II*\0" + bytes(range(256)) * 8)
        self.assertEqual(self.suggestions()["damaged"], [])

    def test_videos(self):
        def box(name, content):
            return (len(content) + 8).to_bytes(4, "big") + name + content
        whole = box(b"ftyp", b"isom" * 4) + box(b"moov", b"x" * 500) + box(b"mdat", b"y" * 5000)
        for name, content, damaged in (("ok.mp4", whole, False), ("junk-at-end.mp4", whole + b"\0" * 20, False), ("cut.mp4", whole[:3000], True),
                                       ("no-index.mp4", box(b"ftyp", b"isom" * 4) + box(b"mdat", b"y" * 500), True)):
            with self.subTest(name):
                self.assertEqual(bool(looks.movie_problem(self.add(name, content))), damaged)

    def test_damaged_photos_are_still_copied(self):
        path = self.add("a.jpg", picture(1, taken="2010:01:02 03:04:05")[:9000])
        self.assertEqual(self.copy().copied, 1)
        [name] = self.tidy_files()
        self.assertEqual((self.library.folder / name).read_bytes(), path.read_bytes())


class Similar(CleanUpTest):
    def test_smaller_resaved_and_turned_copies(self):
        taken = "2010:01:02 03:04:05"
        self.add("a/IMG_1.jpg", picture(1, taken=taken, camera="PowerShot"))
        self.add("b/small.jpg", picture(1, size=(320, 240), quality=60))
        self.add("a/IMG_2.jpg", picture(2, taken=taken, camera="PowerShot"))
        self.add("a/IMG_2_r1.jpg", picture(2, turn=90, taken=taken, camera="PowerShot", quality=85))
        self.add("other.jpg", picture(3))
        groups = sorted(self.names(g) for g in self.suggestions()["same"])
        self.assertEqual(groups, [["IMG_1.jpg", "small.jpg"], ["IMG_2_r1.jpg", "IMG_2.jpg"]])

    def test_same_view_on_another_day_is_not_a_copy(self):
        for day in (2, 9):
            self.add(f"{day}.jpg", picture(1, taken=f"2010:01:0{day} 03:04:05", camera="PowerShot", quality=80 + day))
        self.assertEqual(self.suggestions()["same"], [])

    def test_moments(self):
        for i, second in enumerate((0, 8, 15, 55)):
            content = Image.open(io.BytesIO(picture(1)))
            ImageDraw.Draw(content).rectangle((300 + i * 30, 100, 420 + i * 30, 300), fill="white")
            exif = Image.Exif()
            exif[0x0110] = "PowerShot"
            exif.get_ifd(0x8769)[0x9003] = f"2010:01:02 03:04:{second:02}"
            out = io.BytesIO()
            content.save(out, "JPEG", exif=exif)
            self.add(f"{i}.jpg", out.getvalue())
        [group] = self.suggestions()["moments"]
        self.assertEqual(sorted(self.names(group)), ["0.jpg", "1.jpg", "2.jpg"])

    def test_choice_is_remembered(self):
        self.add("big.jpg", picture(1))
        self.add("small.jpg", picture(1, size=(320, 240)))
        self.suggestions()
        review.keep_some(self.library, self.ids("big.jpg"), self.ids("small.jpg"))
        found = self.suggestions()
        self.assertEqual((found["same"], self.names(found["aside"])), ([], ["small.jpg"]))
        self.add("smallest.jpg", picture(1, size=(200, 150)))
        self.assertEqual([sorted(self.names(g)) for g in self.suggestions()["same"]], [["big.jpg", "smallest.jpg"]])
        review.bring_back(self.library, self.ids("small.jpg"))
        self.assertEqual(self.names(self.suggestions()["aside"]), [])

    def test_date_is_passed_on(self):
        self.add("big.jpg", picture(1))
        self.add("small.jpg", picture(1, size=(320, 240), taken="2010:01:02 03:04:05", camera="PowerShot"))
        self.scan()
        big, small = self.ids("big.jpg", "small.jpg")
        review.share_dates(self.library, [([big], [small])])
        self.assertEqual(self.library.db.execute("SELECT date FROM files WHERE id = ?", (big,)).fetchone()[0], "2010-01-02T03:04:05")


class Junk(CleanUpTest):
    def test_rules(self):
        self.add("Screenshot_2020.png", picture(1, form="PNG"))
        self.add("tiny.jpg", picture(2, size=(200, 150)))
        blank = io.BytesIO()
        Image.new("RGB", (640, 480), "black").save(blank, "JPEG")
        self.add("dark.jpg", blank.getvalue())
        self.add("photo.jpg", picture(3))
        self.add("early-phone.jpg", picture(4, size=(320, 240), camera="Nokia 7650"))
        found = {reason[:5]: self.names(photos) for reason, photos in self.suggestions()["junk"].items()}
        self.assertEqual(found, {"Scree": ["Screenshot_2020.png"], "Very ": ["tiny.jpg"], "Blank": ["dark.jpg"]})
        review.decide(self.library, self.ids("tiny.jpg"), review.NOT_JUNK)
        self.assertNotIn("Very small pictures, often from websites", self.suggestions()["junk"])

    def test_ai_scores(self):
        photo = {"path": "/a.jpg", "details": {}, "look": {"width": 900, "height": 900, "contrast": 50}}
        for scores, expected in (({"Receipts": 1, "keep": -8}, "Receipts"), ({"Receipts": -6, "keep": -7}, None)):
            photo["look"]["labels"] = json.dumps(scores)
            self.assertEqual(review.junk_reason(photo, use_ai=True), expected)
            self.assertIsNone(review.junk_reason(photo, use_ai=False))

    def test_a_broken_model_does_not_spoil_the_scan(self):
        self.add("a.jpg", picture(1))
        self.library.settings.use_ai = True
        self.scan()
        model = self.root / "model"
        model.write_bytes(b"broken")
        with mock.patch.object(ai, "possible", lambda: True), mock.patch.object(ai, "download", lambda *_: model):
            self.assertIn("didn't work", ai.run(self.library, self.root, lambda *_: None))
        self.assertFalse(model.exists())

    def test_a_bad_download_is_refused(self):
        with mock.patch("urllib.request.urlopen", lambda *a, **k: io.BytesIO(b"something else")), self.assertRaises(UserError):
            ai.download(self.root / "models")
        self.assertEqual(list((self.root / "models").iterdir()), [])


class SetAsideAndMove(CleanUpTest):
    def setUp(self):
        super().setUp()
        self.add("a.jpg", picture(1, taken="2010:01:02 03:04:05"))
        self.add("a.xmp", b"<x/>")
        self.add("b.jpg", picture(2, taken="2010:01:02 04:04:05"))
        self.add("undated.jpg", picture(3))

    def move(self):
        return organize.move_misplaced(self.library, plan.make_plan(self.library))

    def test_set_aside_before_copying(self):
        self.scan()
        review.decide(self.library, self.ids("a.jpg", "undated.jpg"), review.ASIDE)
        self.assertEqual(scan.needs_help(self.library), [])
        self.copy()
        self.assertEqual(self.tidy_files(), ["2010/2010-01 January/2010-01-02_040405.jpg", "Set Aside/2010/2010-01-02_030405.jpg",
                                             "Set Aside/2010/2010-01-02_030405.xmp", "Set Aside/Date Unknown/undated.jpg"])
        self.assertTrue(self.check().all_safe)

    def test_set_aside_after_copying_and_back(self):
        self.copy()
        before, originals = self.tidy_files(), self.snapshot()
        review.decide(self.library, self.ids("a.jpg"), review.ASIDE)
        self.assertEqual(self.move().moved, 1)
        self.assertEqual(self.tidy_files()[-2:], ["Set Aside/2010/2010-01-02_030405.jpg", "Set Aside/2010/2010-01-02_030405.xmp"])
        self.assertFalse(plan.make_plan(self.library).misplaced)
        review.bring_back(self.library, self.ids("a.jpg"))
        self.move()
        self.assertEqual(self.tidy_files(), before)
        self.assertEqual(self.snapshot(), originals)

    def test_moving_a_new_date(self):
        self.copy()
        scan.set_date(self.library, self.ids("b.jpg"), datetime(1999, 3, 4, 12), "day")
        self.assertEqual(self.move().moved, 1)
        self.assertIn("1999/1999-03 March/1999-03-04_b.jpg", self.tidy_files())

    def test_an_only_copy_is_never_moved(self):
        self.copy()
        self.scan()
        before = self.tidy_files()
        review.decide(self.library, self.ids("a.jpg"), review.ASIDE)
        ready = plan.make_plan(self.library)
        (self.messy / "a.jpg").unlink()
        result = organize.move_misplaced(self.library, ready)
        self.assertEqual((result.moved, len(result.kept)), (0, 1))
        self.assertEqual(self.tidy_files(), before)

    def test_edited_copy_stays(self):
        self.copy()
        copy = self.library.folder / "2010/2010-01 January/2010-01-02_030405.jpg"
        copy.write_bytes(picture(9))
        review.decide(self.library, self.ids("a.jpg"), review.ASIDE)
        self.assertEqual(self.move().moved, 0)
        self.assertEqual(copy.read_bytes(), picture(9))

    def test_a_question_after_copying_does_not_remove_anything(self):
        self.copy()
        with self.library.db as db:
            db.execute("UPDATE files SET date_problem = 'Hm' WHERE path LIKE '%b.jpg'")
        self.assertEqual(plan.make_plan(self.library).misplaced, [])


class Exports(CleanUpTest):
    def zip(self, name, contents):
        path = self.root / name
        with zipfile.ZipFile(path, "w") as z:
            for inside, content in contents.items():
                z.writestr(inside, content)
        return path

    def test_parts_are_joined(self):
        details = json.dumps({"photoTakenTime": {"timestamp": "1262401445"}})
        parts = [self.zip("takeout-001.zip", {"Takeout/Google Photos/Trip/IMG_1.jpg": picture(1)}),
                 self.zip("takeout-002.zip", {"Takeout/Google Photos/Trip/IMG_1.jpg.supplemental-metadata.json": details})]
        self.assertEqual([z["photos"] for z in exports.zips_in(self.root)], [1, 0])
        self.assertEqual(exports.unpack(self.library, parts)["files"], 2)
        self.assertEqual(exports.unpack(self.library, parts)["files"], 0)
        self.scan()
        row = self.library.db.execute("SELECT date, date_source FROM files WHERE kind = 'image'").fetchone()
        self.assertEqual((row["date"][:4], row["date_source"]), ("2010", "takeout"))

    def test_cannot_write_outside(self):
        target = exports.default_folder(self.library)
        evil = self.zip("evil.zip", {"../../evil.jpg": b"1", "/tmp/evil.jpg": b"2", "C:\\evil.jpg": b"3", "a/../../b.jpg": b"4"})
        before = {p for p in self.root.rglob("*")}
        exports.unpack(self.library, [evil])
        new = {p for p in self.root.rglob("*") if p.is_file()} - before
        self.assertEqual(len(new), 4)
        self.assertTrue(all(p.is_relative_to(target) for p in new))

    def test_different_files_with_one_name_are_all_kept(self):
        zips = [self.zip(f"iCloud {i}.zip", {"Photos/IMG_1.jpg": picture(i)}) for i in range(3)]
        exports.unpack(self.library, zips)
        self.assertEqual(sum(p.suffix == ".jpg" for p in exports.default_folder(self.library).rglob("*")), 3)

    def test_damaged_zip(self):
        path = self.zip("a.zip", {"a.jpg": picture(1)})
        content = bytearray(path.read_bytes())
        content[400] ^= 0xFF
        path.write_bytes(content)
        with self.assertRaisesRegex(UserError, "damaged"):
            exports.unpack(self.library, [path])
        self.assertEqual([p for p in exports.default_folder(self.library).rglob("*") if p.is_file()], [])
        path.write_bytes(b"PK half a download")
        with self.assertRaisesRegex(UserError, "finished downloading"):
            exports.unpack(self.library, [path])

    def test_zips_in_the_messy_folder_are_pointed_out(self):
        self.add("a.jpg")
        shutil.copy(self.zip("x.zip", {"p.jpg": picture(1)}), self.messy)
        self.scan()
        [path] = exports.waiting(self.library)
        before = self.snapshot()
        exports.unpack(self.library, [path])
        self.assertEqual((exports.waiting(self.library), self.snapshot()), ([], before))


    def test_never_unpacks_into_a_folder_of_originals(self):
        self.library.close()
        self.library = Library(self.messy / "tidy")
        self.addCleanup(self.library.close)
        self.library.add_source(self.messy)
        home = self.root / "home"
        home.mkdir()
        with mock.patch("pathlib.Path.home", lambda: home):
            exports.unpack(self.library, [self.zip("a.zip", {"a.jpg": picture(1)})])
        self.assertEqual([p.name for p in home.rglob("*.jpg")], ["a.jpg"])
        self.assertEqual([p for p in self.messy.rglob("*.jpg")], [])
        with mock.patch("pathlib.Path.home", lambda: self.messy), self.assertRaises(UserError):
            exports.default_folder(self.library)


class Backup(CleanUpTest):
    def test_backup(self):
        for i in range(3):
            self.add(f"{i}.jpg", picture(i, taken=f"2010:01:02 03:04:0{i}"))
        self.copy()
        copy = self.root / "drive" / "My backup"
        shutil.copytree(self.library.folder, copy)
        self.assertTrue(backup.check(self.library, copy.parent).all_safe)
        photos = sorted(copy.glob("2010/*/*.jpg"))
        photos[0].rename(copy / "renamed.jpg")  # still there, so still safe
        self.assertTrue(backup.check(self.library, copy).all_safe)
        photos[1].unlink()
        content = bytearray(photos[2].read_bytes())
        content[-10] ^= 1  # the same size, but gone bad
        photos[2].write_bytes(content)
        report = backup.check(self.library, copy)
        self.assertEqual((report.checked, report.safe, len(report.missing), report.all_safe), (3, 1, 2, False))
        for folder in (self.library.folder, self.library.folder / "2010", self.root / "nowhere"):
            with self.assertRaises(UserError):
                backup.check(self.library, folder)


@unittest.skipUnless(looks.HEIC_WORKS, "needs pi-heif")
class IPhonePhotos(CleanUpTest):
    def test_jpg_is_added_beside_the_original(self):
        self.add("IMG_1.heic", _HEIC)
        self.copy()
        self.assertEqual(self.tidy_files(), ["2019/2019-07 July/2019-07-04_101112.heic"])
        self.library.settings.convert_heic = True
        self.assertEqual(self.copy().copied, 1)
        self.assertEqual(self.tidy_files(), ["2019/2019-07 July/2019-07-04_101112.heic", "2019/2019-07 July/2019-07-04_101112.jpg"])
        self.assertEqual(self.copy().copied, 0)
        jpg = self.library.folder / "2019/2019-07 July/2019-07-04_101112.jpg"
        with Image.open(jpg) as image:
            self.assertEqual((image.format, image.size, image.getexif()[0x0110]), ("JPEG", (64, 48), "iPhone 8"))
            self.assertGreater(image.getpixel((5, 5))[0], 180)
        self.assertTrue(self.check().all_safe)
        jpg.with_suffix(".heic").unlink()
        self.assertFalse(self.check().all_safe)  # the JPG doesn't stand in for the original
        organize.undo_last(self.library)
        self.assertEqual(self.tidy_files(), [])

    def test_damaged_one_is_copied_without_a_jpg(self):
        self.library.settings.convert_heic = True
        self.add("IMG_1.heic", _HEIC[:-60], mtime=OLD)
        self.library.settings.hold_unsure_dates = False
        self.copy()
        self.assertEqual([os.path.splitext(n)[1] for n in self.tidy_files()], [".heic"])
        self.assertEqual(len(plan.make_plan(self.library).items), 0)

    def test_a_move_keeps_what_the_settings_would_leave_out_now(self):
        self.library.settings.convert_heic = True
        self.add("IMG_1.heic", _HEIC)
        self.add("IMG_1.aae", b"edits")
        self.scan()
        with self.library.db as db:
            db.execute("INSERT INTO answers SELECT hash, '2010-07-02T10:00:00', 'second' FROM files WHERE kind = 'image'")
        self.copy()
        before = [os.path.splitext(name)[1] for name in self.tidy_files()]
        self.assertEqual(before, [".aae", ".heic", ".jpg"])
        self.library.settings.convert_heic = self.library.settings.copy_sidecars = False
        self.library.settings.layout = "year"
        organize.move_misplaced(self.library, plan.make_plan(self.library))
        self.assertEqual([os.path.splitext(name)[1] for name in self.tidy_files()], before)
        self.assertEqual({name.count("/") for name in self.tidy_files()}, {1})  # and all three moved

    def test_both_move_together(self):
        self.library.settings.convert_heic = True
        self.add("IMG_1.heic", _HEIC)
        self.copy()
        review.decide(self.library, self.ids("IMG_1.heic"), review.ASIDE)
        organize.move_misplaced(self.library, plan.make_plan(self.library))
        self.assertEqual(self.tidy_files(), ["Set Aside/2019/2019-07-04_101112.heic", "Set Aside/2019/2019-07-04_101112.jpg"])


class Clocks(CleanUpTest):
    def test_correcting_one_stretch(self):
        for name, taken in (("a", "2003:01:05 10:00:00"), ("b", "2003:01:20 10:00:00"), ("c", "2009:06:01 10:00:00")):
            self.add(f"{name}.jpg", picture(ord(name), camera="PowerShot", taken=taken))
        self.scan()
        rows = scan.cameras(self.library)["PowerShot"]
        chosen = scan.same_stretch(rows, rows[0]["id"])
        self.assertEqual(self.names(chosen), ["a.jpg", "b.jpg"])
        scan.fix_clock(self.library, "PowerShot", chosen[0]["taken"], chosen[-1]["taken"], timedelta(days=365))

        def found():
            return [r["date"][:10] for r in self.library.db.execute("SELECT date FROM files ORDER BY path")]
        self.assertEqual(found(), ["2004-01-05", "2004-01-20", "2009-06-01"])
        scan.remove_clock_fix(self.library, 1)
        self.assertEqual(found(), ["2003-01-05", "2003-01-20", "2009-06-01"])


class Incoming(CleanUpTest):
    def test_may_be_emptied(self):
        incoming = self.root / "incoming"
        incoming.mkdir()
        self.library.set_incoming(incoming)
        (incoming / "a.jpg").write_bytes(picture(1, taken="2010:01:02 03:04:05"))
        self.copy()
        (incoming / "a.jpg").unlink()
        self.assertEqual(len(self.scan().items), 0)
        self.assertEqual(len(self.tidy_files()), 1)
        self.library.remove_source(incoming)
        self.assertEqual(self.library.settings.incoming, "")
