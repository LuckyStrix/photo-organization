"""Works out when each photo was taken, and notices when the answer is doubtful.

Clues, most trusted first: the user's own answer, the date inside the file, Google Takeout
data, the file name, the folder name, and finally the file's modified date.
"""

import calendar
import re
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone

SECOND, DAY, MONTH, YEAR, DECADE = "second", "day", "month", "year", "decade"
FOLDER_SLACK = timedelta(days=31)  # New Year's photos in last year's folder are fine
PRECISIONS = (SECOND, DAY, MONTH, YEAR, DECADE)

# Cameras reset to January 1st of one of these when their battery dies.
CLOCK_RESET_YEARS = {1970, 1980, 1990, 1995, 1998, 1999, *range(2000, 2021)}


@dataclass(frozen=True)
class Guess:
    when: datetime
    precision: str
    source: str  # user, metadata, digitized, takeout, filename, folder, modified

    def span(self):
        """First and last moment this guess could mean."""
        w = self.when
        if self.precision == SECOND:
            return w, w
        day = w.replace(hour=0, minute=0, second=0)
        if self.precision == DAY:
            return day, day + timedelta(hours=23, minutes=59, seconds=59)
        if self.precision == MONTH:
            last = calendar.monthrange(w.year, w.month)[1]
            return day.replace(day=1), datetime(w.year, w.month, last, 23, 59, 59)
        if self.precision == YEAR:
            return datetime(w.year, 1, 1), datetime(w.year, 12, 31, 23, 59, 59)
        decade = w.year // 10 * 10
        return datetime(decade, 1, 1), datetime(decade + 9, 12, 31, 23, 59, 59)

    def describe(self):
        w = self.when
        return {SECOND: f"{w:%Y-%m-%d %H:%M}", DAY: f"{w:%Y-%m-%d}", MONTH: f"{calendar.month_name[w.month]} {w.year}",
                YEAR: str(w.year), DECADE: f"{w.year // 10 * 10}s"}[self.precision]


def far_apart(a, b, tolerance):
    a_first, a_last = a.span()
    b_first, b_last = b.span()
    return a_first - b_last > tolerance or b_first - a_last > tolerance


def _make(source, precision, year, month=1, day=1, hour=12, minute=0, second=0):
    try:
        when = datetime(int(year), int(month), int(day), int(hour), int(minute), int(second))
    except ValueError:
        return None
    if when.year < 1826 or when > datetime.now() + timedelta(days=2):  # 1826: the first photograph
        return None
    return Guess(when, precision, source)


# --- Clues -----------------------------------------------------------------

def from_metadata(meta):
    for tag, source in (("DateTimeOriginal", "metadata"), ("CreationDate", "metadata"), ("CreateDate", "digitized")):
        m = re.match(r"(\d{4}):(\d\d):(\d\d)(?:[ T](\d\d):(\d\d)(?::(\d\d))?)?", str(meta.get(tag, "")))
        if m:
            year, month, day, hour, minute, second = m.groups()
            if hour:
                guess = _make(source, SECOND, year, month, day, hour, minute, second or 0)
            else:
                guess = _make(source, DAY, year, month, day)
            if guess:
                return guess
    return None


def from_timestamp(seconds, source):
    try:
        utc = datetime(1970, 1, 1, tzinfo=timezone.utc) + timedelta(seconds=float(seconds))
    except (ValueError, OverflowError, TypeError):
        return None
    try:
        w = utc.astimezone()
    except (OSError, OverflowError, ValueError):  # Windows can't convert dates before 1970
        w = utc
    return _make(source, SECOND, w.year, w.month, w.day, w.hour, w.minute, w.second)


_DAY = r"(?<!\d)((?:19|20)\d\d)([-_. ]?)(0[1-9]|1[0-2])\2(0[1-9]|[12]\d|3[01])"
_DAY_TIME = re.compile(_DAY + r"(?:[-_ T.]|\s*at\s*){0,3}([01]\d|2[0-3])[-_.:h]?([0-5]\d)[-_.:m]?([0-5]\d)")
_DAY_ONLY = re.compile(_DAY + r"(?!\d)")
_MILLISECONDS = re.compile(r"(?:^|FB_IMG_|mmexport)(1\d{12})(?!\d)")


def from_filename(name):
    if m := _MILLISECONDS.search(name):
        return from_timestamp(int(m[1]) / 1000, "filename")
    if m := _DAY_TIME.search(name):
        return _make("filename", SECOND, m[1], m[3], m[4], m[5], m[6], m[7])
    if m := _DAY_ONLY.search(name):
        return _make("filename", DAY, m[1], m[3], m[4])
    return None


_MONTHS = {name[:3].lower(): i for i, name in enumerate(calendar.month_name) if name}
_MONTH = (r"\b(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|"
          r"sept?(?:ember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)")
_YEAR = r"((?:19|20)\d\d)(?!\d|\s?x\s?\d)"
_FOLDER_PATTERNS = [
    # Each gives (year, month, day), with None for what the name doesn't say.
    (re.compile(_DAY + r"(?!\d)"), lambda m: (m[1], m[3], m[4])),
    (re.compile(r"(?<!\d)(\d\d?)[-_. ](\d\d?)[-_. ]" + _YEAR), lambda m: _month_and_day(m[3], m[1], m[2])),
    (re.compile(_MONTH + r"\.? (\d\d?)(?:st|nd|rd|th)?,? " + _YEAR, re.I), lambda m: (m[3], _month(m[1]), m[2])),
    (re.compile(r"(?<!\d)(\d\d?)(?:st|nd|rd|th)? " + _MONTH + r"\.?,? " + _YEAR, re.I),
     lambda m: (m[3], _month(m[2]), m[1])),
    (re.compile(_MONTH + r"[-_., ]*" + _YEAR, re.I), lambda m: (m[2], _month(m[1]), None)),
    (re.compile(r"(?<!\d)" + _YEAR + r"[-_., ]*" + _MONTH + r"\b", re.I), lambda m: (m[1], _month(m[2]), None)),
    (re.compile(r"(?<!\d)((?:19|20)\d\d)[-_.](0[1-9]|1[0-2])(?!\d)"), lambda m: (m[1], m[2], None)),
]
_DECADE = re.compile(r"(?<!\d)((?:19|20)\d0)'?s\b", re.I)
_JUST_YEAR = re.compile(r"(?<![\dx])" + _YEAR)


def _month(text):
    return _MONTHS[text[:3].lower()]


def _month_and_day(year, a, b):
    """06-07-2009 could be June or July, so only claim the year."""
    a, b = int(a), int(b)
    if a == b or b > 12:
        return year, a, b
    if a > 12:
        return year, b, a
    return year, None, None


_RANGE_END = r"((?:19|20)\d\d)(?:[-_.](0[1-9]|1[0-2]))?(?:[-_.](0[1-9]|[12]\d|3[01]))?(?!\d)"
_RANGE = re.compile(r"(?<!\d)" + _RANGE_END + r"\s*(?:-|–|to|thru|through)\s*" + _RANGE_END, re.I)


def _range_guess(m):
    """The narrowest single guess covering a range such as '2003-05 to 2003-07', or None if it's too wide."""
    first, last = m.groups()[:3], m.groups()[3:]
    if first[0] != last[0]:
        same_decade = first[0][:3] == last[0][:3]
        return _make("folder", DECADE, first[0][:3] + "0") if same_decade else None
    if first[1] and first[1] == last[1]:
        return _make("folder", MONTH, first[0], first[1])
    return _make("folder", YEAR, first[0])


def parse_folder(name):
    """(date guess or None, the name with its date removed)."""
    if m := _RANGE.search(name):
        return _range_guess(m), _tidy(name, m)
    if m := _DECADE.search(name):
        return _make("folder", DECADE, m[1]), _tidy(name, m)
    for pattern, read in _FOLDER_PATTERNS:
        if m := pattern.search(name):
            year, month, day = read(m)
            guess = _make("folder", DAY if day else MONTH if month else YEAR, year, month or 1, day or 1)
            if guess:
                return guess, _tidy(name, m)
    if m := _JUST_YEAR.search(name):
        return _make("folder", YEAR, m[1]), _tidy(name, m)
    return None, _tidy(name)


def _tidy(name, date_match=None):
    if date_match:
        name = name[:date_match.start()] + " " + name[date_match.end():]
    name = re.sub(r"^\s*(copy of\s+)+|(\s*-\s*copy)?\s*(\(\d+\))?\s*$", "", name, flags=re.I)
    name = re.sub(r"\(\s*\)|\[\s*\]", " ", name).replace("_", " ")
    return re.sub(r"\s+", " ", name).strip(" -_.,")


_GENERIC = set("""a all album albums and android apple archive backup backups bilder cam camera cameraroll cards
card copy dcim desktop digital documents download downloads drive export exported family fotos from galaxy
google hard icloud image images import imported iphone ipad laptop media memory misc miscellaneous mobile movies
my new files folder of old our phone phones photo photos pic pics picture pictures recent roll samsung saved scan
scanned scans screenshot screenshots sd sort sorted stuff takeout temp the to unknown unsorted untitled usb
various video videos whatsapp january february march april may june july august september october november
december jan feb mar apr jun jul aug sep sept oct nov dec""".split())


def folder_label(name):
    """'2003-12 Christmas' -> 'Christmas'. Empty for names that say nothing, like 'DCIM'."""
    label = parse_folder(name)[1]
    words = re.findall(r"[^\W\d_]+", label.lower())
    if all(word in _GENERIC or word == "x" for word in words) or re.fullmatch(r"\d{3}[A-Z_]{5}", name):
        return ""
    return label


# --- Decision --------------------------------------------------------------

def _is_scan(meta):
    """Made by a scanner, or by a printer with one built in."""
    text = " ".join(str(meta.get(k, "")) for k in ("Make", "Model", "Software")).lower()
    return bool(re.search(r"scan|perfection|\bm[xgpfb]\d{3,4}\b|\bt[srx]\d{3,4} series|officejet|laserjet|deskjet|"
                          r"photosmart.*(all-in-one|series)|workforce|\b(mfc|dcp)-", text))


def trusted_date(meta):
    """The date inside a photo, unless it's a scan's or from a camera whose clock was reset."""
    guess = from_metadata(meta)
    return guess if guess and not _is_scan(meta) and not _looks_reset(guess) else None


def _looks_reset(guess):
    w = guess.when
    return guess.source in ("metadata", "digitized") and (w.month, w.day) == (1, 1) \
        and w.year in CLOCK_RESET_YEARS and w.hour < 1


def resolve(name, folders, meta, mtime, takeout=None, clock_fixes=(), flag_conflicts=True):
    """Best date for one file, plus a plain-English problem if a person should check it.

    folders: the names of the folders it's in, closest first.
    clock_fixes: rows with camera, first, last (ISO text) and seconds.
    """
    inside = from_metadata(meta)
    fixed = False
    if inside:
        stamp = inside.when.isoformat()
        for fix in clock_fixes:
            if fix["camera"] == camera_name(meta) and fix["first"] <= stamp <= fix["last"]:
                inside = replace(inside, when=inside.when + timedelta(seconds=fix["seconds"]), source="clock fix")
                fixed = True
                break

    from_folders = [(guess, folder) for folder in folders
                    if (guess := parse_folder(folder)[0]) and _dates_photos(folder)]
    folder_guess, folder = from_folders[0] if from_folders else (None, None)
    folder_problem = None
    if folder_guess and flag_conflicts and _is_loose(folder_guess, folder):
        for outer_guess, outer in from_folders[1:]:
            if far_apart(folder_guess, outer_guess, FOLDER_SLACK):
                folder_problem = f"The folder “{folder}” says {folder_guess.describe()}, but it's inside “{outer}”."
                break
    google = from_timestamp(takeout["taken"], "takeout") if takeout else None
    clues = [
        inside,
        google,
        from_filename(name),
        folder_guess,
        from_timestamp(mtime, "modified"),
    ]

    scanned = _is_scan(meta)
    if inside and scanned:
        # The date inside a scan is the day it was scanned. A different date in Google Photos
        # means someone corrected it there. Otherwise only the folder can help.
        if google and far_apart(google, inside, timedelta(days=2)):
            return google, None
        if folder_guess:
            return folder_guess, folder_problem
        return inside, f"This looks like a scanned print. {inside.describe()} is when it was scanned, not taken."

    clues = [c for c in clues if c]
    if not clues:
        return None, "There's no date to go on."
    best, others = clues[0], [c for c in clues[1:] if c.source != "modified"]
    if best.source == "modified" and scanned:
        return best, f"This looks like a scanned print, last changed {best.describe()}. When was the photo taken?"
    if best.source == "modified":
        return best, f"No date found. The file was last changed {best.describe()}, which may not be when it was taken."
    if _looks_reset(best):
        return (others[0] if others else best), \
            f"The camera's clock looks like it was reset: it says {best.describe()}."

    if flag_conflicts and not fixed:
        for other in others:
            if other.source == "folder":
                if folder_problem and any(not far_apart(best, g, FOLDER_SLACK) for g, _ in from_folders[1:]):
                    continue  # an outer folder agrees with the photo
                tolerance = FOLDER_SLACK
            else:
                tolerance = timedelta(days=2)
            if far_apart(best, other, tolerance):
                where = {"takeout": "Google Photos", "filename": "the file name", "folder": f"the folder “{folder}”"}
                first = {"metadata": "The photo", "digitized": "The photo"}.get(
                    best.source, where.get(best.source, "")).replace("the ", "The ", 1)
                return best, f"{first} says {best.describe()}, but {where[other.source]} says {other.describe()}."
    return best, folder_problem if best.source == "folder" else None


# A year next to one of these says when files were moved around, not when photos were taken.
_COPYING_WORDS = set("""backup backups export exported import imported takeout download downloads desktop laptop
scan scans scanned phone phones iphone ipad android usb sd card""".split())


def _dates_photos(folder):
    """False for 'Backup 2015'. True for 'Christmas 2003', 'Photos from 2015' and '2015'."""
    words = set(re.findall(r"[^\W\d_]+", folder.lower()))
    return bool(folder_label(folder)) or not words & _COPYING_WORDS


def _is_loose(guess, folder):
    """A year among other words could be about something else, as in '1968 Mustang'."""
    return guess.precision in (YEAR, DECADE) and bool(folder_label(folder))


def without_misleading_years(folders, photo_dates):
    """Drop a year from a folder's name when it clearly isn't when the photos were taken.

    folders: names, closest first. photo_dates: for each folder, the dates inside its photos.
    Clearly means that most photos disagree, and either an outer folder sides with them or
    the year is from before digital cameras. Anything less certain is left for a person.
    """
    result = []
    for i, (folder, inside) in enumerate(zip(folders, photo_dates)):
        guess = parse_folder(folder)[0]
        if guess and _is_loose(guess, folder):
            against = [d for d in inside if far_apart(d, guess, FOLDER_SLACK)]
            if len(against) >= 3 and len(against) > len(inside) / 2:
                outer = [parse_folder(name)[0] for name in folders[i + 1:] if _dates_photos(name)]
                backed_up = any(g and not far_apart(g, d, FOLDER_SLACK) for g in outer for d in against)
                if backed_up or guess.span()[1].year < 1995:
                    folder = folder_label(folder)
        result.append(folder)
    return result


def camera_name(meta):
    make, model = (str(meta.get(k, "")).strip() for k in ("Make", "Model"))
    if make and model.lower().startswith(make.split()[0].lower()):
        return model
    return f"{make} {model}".strip()
