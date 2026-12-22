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
            ("2003-05 to 2003-07 Summer", "2003", "Summer"),
            ("2003-05-01 to 2003-05-09 Lake", "May 2003", "Lake"),
            ("2003-05 to 2004-05 First year", "2000s", "First year"),
            ("1998-2003 School", None, "School"),
            ("2003-04 Town", "April 2003", "Town"),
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
        self.assertIn("reset", problem)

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
        self.assertIsNone(resolve(folders=["1957 Tractor", "2012"], taken="2012:05:05 10:00:00")[1])
        self.assertIsNone(resolve(folders=["2012-05-05 Fair", "2010"])[1])
        self.assertIsNone(resolve(folders=["Christmas 1985", "Scans 2015"])[1])

    def test_backup_folders_do_not_date_photos(self):
        self.assertEqual(resolve(folders=["Backup 2015"])[0].source, "modified")
        self.assertEqual(resolve(folders=["Photos from 2015"])[0].source, "folder")

    def test_misleading_years(self):
        def cleaned(folders, *years):
            found = [dates.Guess(datetime(y, 6, 1), "second", "metadata") for y in years]
            return dates.without_misleading_years(folders, [found] * len(folders))[0]
        self.assertEqual(cleaned(["1957 Tractor"], 2012, 2012, 2012), "Tractor")
        self.assertEqual(cleaned(["2001 Cottage", "2012"], 2012, 2012, 2012), "Cottage")
        self.assertEqual(cleaned(["1957 Tractor"], 2012), "1957 Tractor")                 # too little to go on
        self.assertEqual(cleaned(["Christmas 2003"], 2012, 2012, 2012), "Christmas 2003")  # could be the clock
        self.assertEqual(cleaned(["2003-04 Town", "2012"], 2012, 2012, 2012), "2003-04 Town")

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
