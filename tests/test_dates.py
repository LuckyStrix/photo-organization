import unittest
from datetime import datetime

from photo_organizer import dates

MTIME = datetime(2021, 5, 5, 12).timestamp()


def resolve(name="IMG_1.jpg", folders=(), taken=None, **kwargs):
    meta = {"DateTimeOriginal": taken} if taken else {}
    meta |= kwargs.pop("meta", {})
    return dates.resolve(name, list(folders), meta, kwargs.pop("mtime", MTIME), **kwargs)


class Folders(unittest.TestCase):
    def test_names(self):
        for name, date, label in [
            ("2009-06-14 Grandma's 80th", "2009-06-14", "Grandma's 80th"),
            ("Christmas 2003", "2003", "Christmas"),
            ("2003_12 Christmas", "December 2003", "Christmas"),
            ("June 2009", "June 2009", ""),
            ("14 June 2009 Picnic", "2009-06-14", "Picnic"),
            ("June 14th, 2009", "2009-06-14", ""),
            ("Beach 25-12-2003", "2003-12-25", "Beach"),
            ("Beach 06-07-2009", "2009", "Beach"),
            ("1980s", "1980s", ""),
            ("Copy of Vacation 2009 (2)", "2009", "Vacation"),
            ("Photos from 2015", "2015", ""),
            ("Backup 2015", "2015", ""),
            ("Wedding - Copy", None, "Wedding"),
            ("DCIM", None, ""),
            ("100CANON", None, ""),
            ("New Folder (3)", None, ""),
            ("1920x1080", None, ""),
            ("Noël à Québec", None, "Noël à Québec"),
            ("2003-05 to 2003-07 Lake", "2003", "Lake"),
            ("2003-05-01 to 2003-05-09 Lake", "May 2003", "Lake"),
            ("2003-05 to 2004-05 First year", "2003 to 2004", "First year"),
            ("1998-2003 School", "1998 to 2003", "School"),
            ("2003-04 Town", "2003 to 2004", "Town"),  # April, or a winter, or a school year
            ("2003-05 Town", "May 2003", "Town"),
            ("Hockey 2010-11", "2010 to 2011", "Hockey"),
            ("June-August 2009", "2009", ""),
            ("2009-06 to 08", "2009", ""),
            ("14-20 June 2009", "2009", ""),
            ("2003 & 2004", "2003 to 2004", ""),
            ("1999 — 2003", "1999 to 2003", ""),
            ("Spring 2004 to Fall 2005", "2004 to 2005", ""),
            ("1970s-1980s", "1970 to 1989", ""),
            ("before 1960", None, ""),
            ("2009-6-14 Fair", "2009-06-14", "Fair"),
            ("1920X1080", None, ""),
            ("Canon EOS 2000D", None, "Canon EOS 2000D"),
            ("Roll 12-14 1998", "1998", ""),
            ("Seagate 2012", "2012", ""),
            ("Summer 2004", "2004", ""),
            ("Mark and Jan 2010", "January 2010", "Mark and"),
        ]:
            with self.subTest(name):
                guess, _ = dates.parse_folder(name)
                self.assertEqual((guess and guess.describe(), dates.folder_label(name)), (date, label))


class Filenames(unittest.TestCase):
    def test_names(self):
        for name, expected in [
            ("IMG_20090614_153022.jpg", "2009-06-14 15:30"),
            ("PXL_20210401_153022123.jpg", "2021-04-01 15:30"),
            ("Screenshot 2019-02-03 at 10.11.12.png", "2019-02-03 10:11"),
            ("IMG-20190614-WA0001.jpg", "2019-06-14"),
            ("2009-06-14.jpg", "2009-06-14"),
            ("WhatsApp Image 2019-06-14 at 10.30.22 PM.jpeg", "2019-06-14 22:30"),
            ("Screen Shot 2019-06-14 at 12.05.06 AM.png", "2019-06-14 00:05"),
            ("DSC_1234.jpg", None),
            ("IMG_20091340.jpg", None),
            ("120090614999.jpg", None),
        ]:
            with self.subTest(name):
                guess = dates.from_filename(name)
                self.assertEqual(guess and guess.describe(), expected)


class Resolving(unittest.TestCase):
    def test_trusts_the_photo_first(self):
        guess, problem = resolve("IMG_20090614_153022.jpg", ["2009"], "2009:06:14 15:30:25")
        self.assertEqual((guess.source, problem), ("metadata", None))

    def test_only_a_modified_date_needs_help(self):
        guess, problem = resolve()
        self.assertEqual(guess.source, "modified")
        self.assertIn("No date found", problem)

    def test_nearest_folder_wins(self):
        self.assertEqual(resolve(folders=["DCIM", "June 2009", "1990s"])[0].describe(), "June 2009")

    def test_clock_reset(self):
        guess, problem = resolve(folders=["Christmas 2003"], taken="2000:01:01 00:03:10")
        self.assertEqual(guess.describe(), "2003")
        self.assertIn("clock", problem)
        camera = {"Model": "PowerShot A70", "ISO": 100}
        self.assertIn("clock", resolve(taken="1980:01:04 10:00:00", meta=camera)[1])
        self.assertIn("clock", resolve(taken="2021:01:01 00:00:10", meta=camera)[1])
        self.assertIn("clock", resolve("a.mov", taken="2014:12:31 19:00:00", meta=camera)[1])
        self.assertIn("reset", resolve(taken="2005:01:09 10:00:00", meta=camera, resets=[datetime(2005, 1, 1)])[1])
        self.assertIsNone(resolve("IMG_20150101_000612.jpg", taken="2015:01:01 00:06:12", meta=camera)[1])

    def test_conflicts(self):
        self.assertIn("“Christmas 2003”", resolve(folders=["Christmas 2003"], taken="2012:05:05 10:00:00")[1])
        self.assertIn("file name", resolve("IMG_20090614_153022.jpg", taken="2012:05:05 10:00:00")[1])
        self.assertIsNone(resolve(folders=["Christmas 2003"], taken="2004:01:01 10:00:00")[1])
        self.assertIsNone(resolve(folders=["Backup 2015"], taken="2012:05:05 10:00:00")[1])
        self.assertIsNone(resolve(folders=["Christmas 2003"], taken="2012:05:05 10:00:00", flag_conflicts=False)[1])

    def test_scans(self):
        scanner = {"meta": {"Model": "CanoScan 9000F"}, "taken": "2015:03:03 10:00:00"}
        self.assertIn("scanned", resolve(**scanner)[1])
        guess, problem = resolve(folders=["1985"], **scanner)
        self.assertEqual((guess.describe(), problem), ("1985", None))

    def test_printers_that_scan(self):
        for model, scanned in (("MX100 series", True), ("Officejet 1000", True), ("EPSON Scan", True),
                               ("Canon PowerShot S100", False), ("DMC-FZ50", False), ("COOLPIX P100", False)):
            with self.subTest(model):
                problem = resolve(taken="2015:03:03 10:00:00", meta={"Model": model})[1]
                self.assertEqual(problem is not None, scanned)
        self.assertIn("scanned", resolve(meta={"Model": "MX100 series"})[1])

    def test_year_that_may_not_be_a_date(self):
        self.assertIn("inside “2012”", resolve(folders=["1957 Tractor", "2012"])[1])
        self.assertIn("1957", resolve(folders=["1957 Tractor", "2012"], taken="2012:05:05 10:00:00")[1])
        self.assertIsNone(resolve(folders=["2012-05-05 Fair", "2010"])[1])
        self.assertIsNone(resolve(folders=["Christmas 1985", "Scans 2015"])[1])

    def test_old_prints_photographed_with_a_phone(self):
        phone = {"Model": "iPhone 6", "ISO": 50, "ExposureTime": 0.03}
        self.assertIsNotNone(resolve(folders=["Wedding 1962"], taken="2016:05:05 10:00:00", meta=phone)[1])
        self.assertIsNotNone(resolve("Christmas 1985.jpg", taken="2016:05:05 10:00:00", meta=phone)[1])

    def test_folders_about_copying_do_not_date_photos(self):
        for name in ("Backup 2015", "Grandma's scans 2015", "John's iPhone backup 2019", "Seagate 2012",
                     "facebook-someone-2020-01-05", "takeout-20200105T101112Z-001", "Sicherung 2015", "CD burned 2003-04-05"):
            with self.subTest(name):
                self.assertEqual(resolve(folders=[name])[0].source, "modified")
                self.assertIsNone(resolve(folders=[name], taken="2009:05:05 10:00:00")[1])
        self.assertEqual(resolve(folders=["Photos from 2015"])[0].source, "folder")

    def test_real_cameras_are_not_scanners(self):
        for model in ("MB860", "HP PhotoSmart 43x Series"):
            meta = {"Model": model, "ExposureTime": 0.01}
            guess, problem = resolve(folders=["2011-07 Beach"], taken="2011:07:09 14:22:10", meta=meta)
            self.assertEqual((guess.source, problem), ("metadata", None))

    def test_more_scanners(self):
        for meta in ({"Make": "EPSON", "Model": "FF-680W"}, {"Model": "ENVY 4500 series"}, {"Make": "NORITSU KOKI"},
                     {"Software": "SilverFast 8"}, {"FileSource": 2}, {"Model": "Nikon LS-5000 ED"}):
            with self.subTest(meta):
                self.assertIsNotNone(resolve(folders=["2015-03-03"], taken="2015:03:03 10:00:00", meta=meta)[1])
        self.assertIsNotNone(resolve("Scan_20150303.jpg", folders=["2015"])[1])
        # Someone already corrected this one.
        self.assertIsNone(resolve(taken="1985:06:01 10:00:00", meta={"Make": "EPSON"})[1])

    def test_month_or_two_years(self):
        folders = ["2003-04 Town", "2003"]
        for taken in ("2003:04:10 10:00:00", "2003:11:10 10:00:00"):  # fits either meaning, or the outer folder
            self.assertIsNone(resolve("a.jpg", folders, taken)[1])
        guess, problem = resolve("a.jpg", folders, "2004:03:12 10:00:00")
        self.assertEqual(guess.when.year, 2004)
        self.assertIn("could mean one month, or 2003 to 2004", problem)
        self.assertIsNone(resolve("a.jpg", ["2003-04 Town"], "2004:03:12 10:00:00")[1])
        self.assertIsNotNone(resolve("a.jpg", folders)[1])  # no date inside, so never picked silently

    def test_scan_whose_other_clues_disagree(self):
        meta = {"Model": "MX100 series"}
        self.assertIn("file name says 2013", resolve("last day 2013.jpg", ["1957 Tractor", "2003"], "2019:02:03 10:00:00", meta=meta)[1])
        self.assertIsNone(resolve("last day 2003.jpg", ["2003"], "2019:02:03 10:00:00", meta=meta)[1])

    def test_date_the_file_was_made(self):
        made = {"meta": {"CreateDate": "2015:03:03 10:00:00", "Software": "Adobe Photoshop"}}
        self.assertIn("file was made", resolve(**made)[1])
        self.assertIsNone(resolve("Screenshot_20150303-100000.png", meta=dict(made["meta"]))[1])
        self.assertIsNone(resolve("clip.mp4", meta={"CreateDate": "2015:03:03 10:00:00"})[1])

    def test_vague_folder_alone_asks(self):
        self.assertIn("anything from", resolve(folders=["Hockey 2010-11"])[1])
        self.assertIsNone(resolve(folders=["Hockey 2010-11"], taken="2011:01:05 10:00:00")[1])

    def test_google_upload_time_is_not_a_date_taken(self):
        self.assertIn("added to Google", resolve(folders=["Photos from 2016"], takeout={"taken": 1462500000, "uploaded": 1462500005})[1])
        self.assertIsNone(resolve(takeout={"taken": 1262500000, "uploaded": 1462500005})[1])

    def test_corrected_xmp(self):
        xmp = dates.Guess(datetime(2009, 6, 14), "second", "xmp")
        self.assertIn(".xmp", resolve(taken="2005:03:01 10:00:00", xmp_date=xmp)[1])
        self.assertEqual(resolve(xmp_date=xmp)[0].when.year, 2009)

    def test_counters_are_not_years(self):
        for name in ("IMG_2003.jpg", "DSC_2010.jpg", "100_2003.jpg", "P1012003.jpg", "DSC02003.jpg"):
            with self.subTest(name):
                self.assertEqual(resolve(name)[0].source, "modified")

    def test_unread_file(self):
        self.assertIn("couldn't be read", resolve("IMG_20090614_101112.jpg", meta={"Unread": True})[1])

    def test_impossible_dates_are_ignored(self):
        for bad in ("0000:00:00 00:00:00", "2009:02:31 10:00:00", "2199:01:01 10:00:00", "garbage"):
            self.assertEqual(resolve(taken=bad)[0].source, "modified")

    def test_takeout_before_1970(self):
        self.assertEqual(resolve(takeout={"taken": -300000000})[0].when.year, 1960)

    def test_clock_fix(self):
        fix = {"camera": "Canon A70", "first": "2005-01-01", "last": "2006-01-01", "seconds": 366 * 86400}
        guess, problem = resolve(taken="2005:03:01 10:00:00", meta={"Make": "Canon", "Model": "Canon A70"}, clock_fixes=[fix])
        self.assertEqual((guess.when.isoformat(), problem), ("2006-03-02T10:00:00", None))
        self.assertEqual(resolve(taken="2005:03:01 10:00:00", clock_fixes=[fix])[0].when.year, 2005)
