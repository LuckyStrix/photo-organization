"""Albums, folder names and reports."""

import csv
import os
from datetime import datetime
from unittest import mock

from photo_organizer import albums, exiftool, files, organize, plan, report, scan

from .helpers import LibraryTest, jpeg


class Folders(LibraryTest):
    def test_cars_year_is_not_the_photos_year(self):
        for i in range(3):
            self.add(f"1957 Tractor/{i}.jpg", taken=f"2012:05:0{i + 1} 10:00:00")
        self.add("1957 Tractor/undated.jpg")
        result = self.scan()
        self.assertEqual((len(result.items), len(result.waiting)), (0, 4))  # ask, never guess 1957

    def test_events_above_dated_folders(self):
        self.add("Lake Trip/2010-01-02/a.jpg", taken="2010:01:02 03:04:05")
        self.add("Lake Trip/2010/b.jpg")
        self.scan()
        event = next(c for c in albums.candidates(self.library) if c["label"] == "Lake Trip")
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
        code, _ = self.run_command("albums", "--add", os.path.join(self.messy, "..", "messy", "Lake Trip"))
        self.assertEqual(code, 0)
        self.assertEqual(set(plan.make_plan(self.library).folders()), {"2010/2010-01-02 Lake Trip"})

    def test_changing_an_answer_for_a_folder(self):
        self.add("2012/1957 Tractor/a.jpg")
        self.scan()
        for answer in ("2010", "2011"):
            self.assertEqual(self.run_command("dates", self.messy / "2012" / "1957 Tractor", answer)[0], 0)
            self.assertEqual([r["date"][:4] for r in self.library.db.execute("SELECT date FROM answers")], [answer])
        self.assertIn("1957 Tractor", [c["label"] for c in albums.candidates(self.library)])  # the year stays in the name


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
        self.assertEqual(self.names(), {"Lake Trip", "Fair", "Town"})  # Town has a month, so it's an event whatever its photos say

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
        self.add("b.jpg")
        self.scan()
        self.library.db.executescript("""
            DROP TABLE albums; DROP TABLE album_folders; DROP TABLE answers; DROP TABLE looks;
            DROP TABLE decisions; DROP TABLE unpacked; DROP TABLE album_photos; DROP TABLE copies;
            CREATE TABLE copies (id INTEGER PRIMARY KEY, run_id INTEGER NOT NULL, source_path TEXT NOT NULL, dest TEXT NOT NULL,
                lead_hash TEXT, original_hash TEXT NOT NULL, final_hash TEXT NOT NULL, state TEXT NOT NULL);
            PRAGMA user_version = 1;
            ALTER TABLE files ADD COLUMN user_date TEXT; ALTER TABLE files ADD COLUMN user_precision TEXT;
            UPDATE files SET user_date = '1985-01-01T12:00:00', user_precision = 'year' WHERE path LIKE '%b.jpg';
            CREATE TABLE events (path TEXT PRIMARY KEY, label TEXT NOT NULL, folder TEXT);""")
        with self.library.db as db:
            db.execute("INSERT INTO events VALUES (?, 'Lake', NULL)", (str(path.parent),))
        for _ in range(2):
            self.reopen()
            self.assertEqual(set(self.scan().folders()), {"2010/2010-01-02 Lake", "1985/1985 (month unknown)"})
        self.assertTrue((self.library.data / "library-before-v2.db").exists())

    def test_one_stray_date_does_not_move_an_event(self):
        for day in range(1, 5):
            self.add(f"Lake Trip/{day}.jpg", taken=f"2010:07:0{day} 10:00:00")
        stray = self.add("Lake Trip/stray.jpg", taken="2004:03:12 10:00:00")
        self.add("Lake Trip/undated.jpg")
        self.scan()
        albums.create(self.library, [stray.parent], "Lake Trip")
        [row] = scan.needs_help(self.library)
        scan.set_date(self.library, [row["id"]], datetime(1980, 1, 1), "decade")
        self.assertEqual(self.folders(), {"2010/2010-07-01 Lake Trip"})
        [odd] = report.worth_checking(self.library, plan.make_plan(self.library))
        self.assertEqual((odd["title"], len(odd["photos"])),
                         ("1 photo in the album “Lake Trip” is from another time (2004-03-12)", 1))

    def test_backup_of_an_event_joins_it(self):
        self.add("2010-07 Lake Trip/a.jpg", taken="2010:07:02 10:00:00")
        self.add("Backup/Copy of 2010-07 Lake Trip/b.jpg", taken="2010:07:03 10:00:00")
        self.scan()
        self.assertEqual(self.folders(), {"2010/2010-07-02 Lake Trip"})

    def test_album_takes_over_events_chosen_by_the_app_inside_it(self):
        outer = self.add("Tractor/2010-07 Paint/a.jpg", taken="2010:07:02 10:00:00").parent.parent
        self.scan()
        self.assertEqual(self.names(), {"Paint"})
        albums.create(self.library, [outer], "Tractor", albums.SUBJECT, by_year=False)
        self.scan()
        self.assertEqual((self.names(), self.folders()), ({"Tractor"}, {"Subjects/Tractor"}))

    def test_source_folder_with_a_dated_name(self):
        self.library.remove_source(self.messy)
        self.messy = self.root / "Smith 2009"
        self.add("a.jpg", taken="2009:05:05 10:00:00")
        for year in (2011, 2012, 2013):
            self.add(f"{year}/b{year}.jpg", taken=f"{year}:05:05 10:00:00")
        self.library.add_source(self.messy)
        self.scan()
        self.assertEqual(self.names(), set())

    def test_edit_that_changes_nothing_keeps_the_folder(self):
        self.add("2010-07 Lake Trip/a.jpg", taken="2010:07:03 10:00:00")
        self.copy()
        albums.edit(self.library, albums.albums(self.library)[0]["id"], by_year=False)
        self.add("2010-07 Lake Trip/b.jpg", taken="2010:07:01 10:00:00")
        self.assertEqual(set(self.scan().folders()), {"2010/2010-07-03 Lake Trip"})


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
        report.write_csv(self.library, rows, self.root / "report.csv")
        with open(self.root / "report.csv", newline="", encoding="utf-8-sig") as f:
            self.assertIn("'=notes.txt", [r["Old name"] for r in csv.DictReader(f)])

    def test_odd_results_are_pointed_out(self):
        for i in range(5):
            self.add(f"2003/{i}.jpg", taken="2010:01:02 03:04:05")
        self.library.settings.flag_date_conflicts = False
        def titles():
            return " ".join(odd["title"] for odd in report.worth_checking(self.library, plan.make_plan(self.library)))
        self.scan()
        self.assertIn("5 photos in “2003” are dated 2010-01-02", titles())
        self.assertIn("5 photos all have exactly the same date", titles())
        scan.accept_dates(self.library, [r["id"] for r in self.library.db.execute("SELECT id FROM files")])
        self.assertEqual(titles(), "")  # never question what the user has confirmed

    def test_unclear_folder_date_is_asked_about(self):
        self.add("2003/2003-04 Town/a.jpg", taken="2004:03:12 10:00:00")
        self.assertEqual(len(self.scan().waiting), 1)
        [album] = albums.albums(self.library)
        self.assertEqual((album["name"], album["auto"]), ("Town", 1))
        scan.accept_dates(self.library, [scan.needs_help(self.library)[0]["id"]])
        ready = plan.make_plan(self.library)
        self.assertEqual(ready.album_places, {album["id"]: {"2004/2004-03-12 Town"}})

    def test_clumsy_name_chosen_by_the_app_is_improved(self):
        self.add("2010-01 Trip/a.jpg", taken="2010:01:02 03:04:05")
        self.scan()
        with self.library.db as db:
            db.execute("UPDATE albums SET name = '2010-01 Trip'")
        self.scan()
        self.assertEqual([a["name"] for a in albums.albums(self.library)], ["Trip"])
        albums.edit(self.library, albums.albums(self.library)[0]["id"], name="Our trip")
        self.scan()
        self.assertEqual([a["name"] for a in albums.albums(self.library)], ["Our trip"])


class SuggestedEvents(LibraryTest):
    def shoot(self, day, count, folder="DCIM"):
        """Records of photos, without files, as only the dates matter here."""
        with self.library.db as db:
            for i in range(count):
                path = self.messy / folder / f"{day}-{i}.jpg"
                db.execute("INSERT INTO files (source, path, kind, size, mtime, hash, date, precision, date_source) "
                           "VALUES (?, ?, 'image', 1, 1, ?, ?, 'second', 'metadata')",
                           (str(self.messy), str(path), f"{day}{folder}{i}", f"{day}T{10 + i % 10}:{i % 60:02}:00"))
        self.library.scan_finished = True

    def suggested(self):
        return [[(str(day), len(rows)) for day, rows in days.items()]
                for days in albums.suggest_events(self.library, plan.make_plan(self.library))]

    def test_for_someone_who_rarely_takes_photos(self):
        for day, count in (("2010-05-01", 3), ("2010-07-02", 8), ("2010-07-04", 9), ("2010-07-05", 1), ("2010-07-07", 1), ("2010-09-01", 12)):
            self.shoot(day, count)
        self.assertEqual(self.suggested(), [[("2010-07-02", 8), ("2010-07-04", 9), ("2010-07-05", 1)]])

    def test_for_someone_who_takes_photos_daily(self):
        for month in (5, 6, 7):
            for day in range(1, 29):
                self.shoot(f"2020-{month:02}-{day:02}", 50 if (month, day) in ((6, 10), (6, 11)) else 6)
        self.assertEqual(self.suggested(), [[("2020-06-10", 50), ("2020-06-11", 50)]])

    def test_after_midnight_is_the_same_day(self):
        self.shoot("2010-07-02", 14)
        with self.library.db as db:
            db.execute("UPDATE files SET date = '2010-07-03T01:30:00' WHERE id = 1")
        self.shoot("2010-07-02", 1, "Phone")
        self.assertEqual(self.suggested(), [[("2010-07-02", 15)]])

    def test_making_refusing_and_removing(self):
        for day in ("2010-07-02", "2010-09-02"):
            self.shoot(day, 20)
        ids = [r["id"] for r in self.library.db.execute("SELECT id FROM files ORDER BY date")]
        album = albums.create_from_photos(self.library, ids[:20], "Beach")
        self.assertEqual(plan.make_plan(self.library).folders(), {"2010/2010-07-02 Beach": 20, "2010/2010-09 September": 20})
        albums.add_photos(self.library, ids[20:], None)
        self.assertEqual(self.suggested(), [])
        albums.remove(self.library, album)
        self.assertEqual((albums.albums(self.library), self.suggested()), ([], []))
        self.assertEqual(plan.make_plan(self.library).folders(), {"2010/2010-07 July": 20, "2010/2010-09 September": 20})

    def test_picked_photos_count_for_more_than_their_folder(self):
        self.shoot("2010-07-02", 20, "Lake")
        albums.create(self.library, [self.messy / "Lake"], "Lake")
        self.assertEqual(self.suggested(), [])  # already in an album
        beach = albums.create_from_photos(self.library, [1, 2], "Beach")
        self.assertEqual(sorted(plan.make_plan(self.library).folders().values()), [2, 18])
        albums.assign(self.library, [self.messy / "Other"], None)  # must not clear out an album without folders
        self.assertEqual(albums.get(self.library, beach)["name"], "Beach")

    def test_photos_already_copied_move_to_a_new_event(self):
        self.add("DCIM/a.jpg", taken="2010:07:02 10:00:00")
        self.add("DCIM/b.jpg", taken="2010:07:20 10:00:00")
        self.scan()
        self.copy()
        id = self.library.db.execute("SELECT id FROM files WHERE path LIKE '%a.jpg'").fetchone()["id"]
        albums.create_from_photos(self.library, [id], "Beach")
        self.assertEqual(organize.move_misplaced(self.library, plan.make_plan(self.library)).moved, 1)
        self.assertEqual(sorted(self.tidy_files()), ["2010/2010-07 July/2010-07-20_100000.jpg", "2010/2010-07-02 Beach/2010-07-02_100000.jpg"])
        with self.library.db as db:
            db.execute("DELETE FROM album_photos")
            db.execute("DELETE FROM albums")
        with mock.patch.object(organize, "_copy_one", side_effect=OSError("no")):
            report = organize.move_misplaced(self.library, plan.make_plan(self.library))
        self.assertEqual((report.moved, len(report.failed)), (0, 1))
        self.assertEqual(self.copy().copied, 1)  # nothing lost: it's simply ready to copy again

    def test_likely_name(self):
        rows = [{"path": f"/a/{folder}/1.jpg", "source": "/a"} for folder in ("Beach stuff", "Beach stuff/100CANON", "DCIM")]
        self.assertEqual((albums.likely_name(rows), albums.likely_name(rows[2:])), ("Beach stuff", ""))
