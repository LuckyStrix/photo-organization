"""Works out when each photo was taken, and notices when the answer is doubtful.

Clues, most trusted first: the user's own answer, the date inside the file, Google Takeout
data, the file name, the folder name, and finally the file's modified date.

A wrong date nobody notices is the worst result, so the rule throughout is: if clues disagree,
or the only clue is weak, give a best guess and ask. A whole folder can be answered at once.
"""

import calendar
import re
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone

from .files import kind

SECOND, DAY, MONTH, YEAR, DECADE = "second", "day", "month", "year", "decade"
PRECISIONS = (SECOND, DAY, MONTH, YEAR, DECADE)

@dataclass(frozen=True)
class Guess:
    when: datetime
    precision: str
    source: str  # user, metadata, digitized, clock fix, takeout, filename, title, folder, uploaded, modified
    until: datetime | None = None  # set when a name covers a longer stretch, like "2003 to 2005"

    def span(self):
        """First and last moment this guess could mean."""
        w = self.when
        if self.until:
            return w, self.until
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
        if self.until:
            return f"{w.year} to {self.until.year}"
        return {SECOND: f"{w:%Y-%m-%d %H:%M}", DAY: f"{w:%Y-%m-%d}", MONTH: f"{calendar.month_name[w.month]} {w.year}",
                YEAR: str(w.year), DECADE: f"{w.year // 10 * 10}s"}[self.precision]


def far_apart(a, b, tolerance):
    a_first, a_last = a.span()
    b_first, b_last = b.span()
    return a_first - b_last > tolerance or b_first - a_last > tolerance


def is_possible(when):
    return 1826 <= when.year and when <= datetime.now() + timedelta(days=2)  # 1826: the first photograph


def _make(source, precision, year, month=1, day=1, hour=12, minute=0, second=0):
    try:
        when = datetime(int(year), int(month), int(day), int(hour), int(minute), int(second))
    except ValueError:
        return None
    return Guess(when, precision, source) if is_possible(when) else None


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
_DAY_12_HOUR = re.compile(_DAY + r"(?:[-_ ,.]|\s*at\s*){1,3}(1[0-2]|0?[1-9])[-_.:]([0-5]\d)[-_.:]([0-5]\d)\s*([ap])\.?m", re.I)
_DAY_ONLY = re.compile(_DAY + r"(?!\d)")
_MILLISECONDS = re.compile(r"(?:^|FB_IMG_|mmexport)(1\d{12})(?!\d)")


def from_filename(name):
    if m := _MILLISECONDS.search(name):
        return from_timestamp(int(m[1]) / 1000, "filename")
    if m := _DAY_12_HOUR.search(name):
        hour = int(m[5]) % 12 + (12 if m[8].lower() == "p" else 0)
        return _make("filename", SECOND, m[1], m[3], m[4], hour, m[6], m[7])
    if m := _DAY_TIME.search(name):
        return _make("filename", SECOND, m[1], m[3], m[4], m[5], m[6], m[7])
    if m := _DAY_ONLY.search(name):
        return _make("filename", DAY, m[1], m[3], m[4])
    return None


_MONTHS = {name[:3].lower(): i for i, name in enumerate(calendar.month_name) if name}
_MONTH = (r"\b(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|"
          r"sept?(?:ember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)")
_YEAR = r"((?:19|20)\d\d)(?!\d|[a-z]|\s?x\s?\d|\s(?:px|dpi)\b)"  # not 2000D, 1920x1080 or 1920px
_FOLDER_PATTERNS = [
    # Each gives (year, month, day), with None for what the name doesn't say.
    (_DAY_ONLY, lambda m: (m[1], m[3], m[4])),
    (re.compile(r"(?<!\d)((?:19|20)\d\d)([-_. ])(\d\d?)\2(\d\d?)(?!\d)"), lambda m: (m[1], m[3], m[4])),
    (re.compile(r"(?<!\d)(\d\d?)([-_. ])(\d\d?)\2" + _YEAR, re.I), lambda m: _month_and_day(m[4], m[1], m[3])),
    (re.compile(_MONTH + r"\.? (\d\d?)(?:st|nd|rd|th)?,? " + _YEAR, re.I), lambda m: (m[3], _month(m[1]), m[2])),
    (re.compile(r"(?<!\d)(\d\d?)(?:st|nd|rd|th)? " + _MONTH + r"\.?,? " + _YEAR, re.I),
     lambda m: (m[3], _month(m[2]), m[1])),
    (re.compile(_MONTH + r"[-_., ]*" + _YEAR, re.I), lambda m: (m[2], _month(m[1]), None)),
    (re.compile(r"(?<!\d)" + _YEAR + r"[-_., ]*" + _MONTH + r"\b", re.I), lambda m: (m[1], _month(m[2]), None)),
    (re.compile(r"(?<!\d)((?:19|20)\d\d)[-_.](0[1-9]|1[0-2])(?!\d)"), lambda m: (m[1], m[2], None)),
]
_DECADE = re.compile(r"(?<!\d)((?:19|20)\d0)['’]?s\b", re.I)
_JUST_YEAR = re.compile(r"(?<![\dx])" + _YEAR, re.I)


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


_DATE_PART = r"((?:19|20)\d\d)(?:[-_.](0[1-9]|1[0-2]))?(?:[-_.](0[1-9]|[12]\d|3[01]))?(?!\d)"
_TO = r"\s*(?:-|–|—|&|\+|\b(?:to|thru|through|and)\b)\s*"
_RANGE = re.compile(r"(?<!\d)" + _DATE_PART + _TO + _DATE_PART, re.I)
_MORE_DAYS = re.compile(rf"\d{_TO}@|@{_TO}\d|@.*{_MONTH}\b|{_MONTH}\b.*@", re.I)  # @ stands for the date found
_OPEN_ENDED = re.compile(r"\b(before|after|pre|post|until|till|since)\b[\s-]*(?:19|20)\d\d", re.I)


def _years(first, last):
    """A name covering several years."""
    first, last = sorted((int(first), int(last)))
    guess = _make("folder", YEAR, first, hour=0)
    return guess and replace(guess, until=datetime(last, 12, 31, 23, 59, 59))


def parse_folder(name):
    """(date guess or None, the name with its date removed)."""
    if _OPEN_ENDED.search(name):
        return None, _tidy(name)
    if m := _RANGE.search(name):
        (year, month, _), (end_year, end_month, _) = m.groups()[:3], m.groups()[3:]
        if year != end_year:
            return _years(year, end_year), _tidy(name, m)
        if month and month == end_month:
            return _make("folder", MONTH, year, month), _tidy(name, m)
        return _make("folder", YEAR, year), _tidy(name, m)

    decades = [int(m[1]) for m in _DECADE.finditer(name)]
    years = [int(m[1]) for m in _JUST_YEAR.finditer(name)]
    if len(set(decades + years)) > 1:
        return _years(min(decades + years), max([d + 9 for d in decades] + years)), _tidy(name)
    if m := _DECADE.search(name):
        return _make("folder", DECADE, m[1]), _tidy(name, m)

    for pattern, read in _FOLDER_PATTERNS:
        if m := pattern.search(name):
            year, month, day = read(m)
            guess = _make("folder", DAY if day else MONTH if month else YEAR, year, month or 1, day or 1)
            if not guess:
                continue
            if month and not day and int(month) == (int(year) + 1) % 100:
                guess = _years(year, int(year) + 1)  # "2003-04" is April 2003, or a school year, or a winter
            elif _MORE_DAYS.search(name[:m.start()] + "@" + name[m.end():]):
                guess = _make("folder", YEAR, year)  # "June-August 2009", "14-20 June 2009"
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
december spring summer fall autumn winter circa about early late before after since until pre post s seagate dropbox facebook
instagram recovered restored jan feb mar apr jun jul aug sep sept oct nov dec""".split())


def folder_label(name):
    """'2003-12 Christmas' -> 'Christmas'. Empty for names that say nothing, like 'DCIM'."""
    label = parse_folder(name)[1]
    words = re.findall(r"[^\W\d_]+", label.lower())
    if all(word in _GENERIC or word == "x" for word in words) or re.fullmatch(r"\d{3}[A-Z_]{5}", name):
        return ""
    return label


# A date next to one of these says when files were moved around, not when photos were taken.
_COPYING = re.compile(r"\b(back ?ups?|export\w*|import\w*|takeout|downloads?|desktop|laptop|scan\w*|digiti[sz]ed|phones?|"
                      r"iphone|ipad|android|usb|sd|cds?|dvds?|burned|copied|transfer\w*|upload\w*|recover\w*|restor\w*|"
                      r"facebook|instagram|dropbox|seagate|sicherung|sauvegarde|respaldo|copia de seguridad)(?![a-z])", re.I)


def dates_photos(folder):
    """False for 'Backup 2015'. True for 'Christmas 2003', 'Photos from 2015' and '2015'."""
    return not _COPYING.search(folder.replace("_", " "))


def _from_title(name):
    """A date a person typed in a file name, like 'Christmas 1985.jpg'. Not the counter in 'IMG_1985.jpg'."""
    stem = name.rpartition(".")[0] or name
    guess = parse_folder(stem)[0]
    if not guess or re.match(r"[a-z]{0,5}[_-]?\d*[_-]?\d{4}\b", stem, re.I) and guess.precision == YEAR:
        return None
    typed = guess.precision != YEAR or re.search(r"(?:^|[\s(,])(?:19|20)\d\d", stem)
    return replace(guess, source="title") if typed and dates_photos(stem) else None


# --- Decision --------------------------------------------------------------

_DAYS = timedelta(days=2)          # time zones, and clocks a little off
FOLDER_SLACK = timedelta(days=31)  # New Year's photos in last year's folder are fine
_DIGITAL_ERA = 1995                # a camera that says earlier has a wrong clock

_SCANNERS = re.compile(
    r"scan|perfection|\bseries$|officejet|laserjet|deskjet|workforce|workcentre|all-in-one|opticfilm|silverfast|naps2|"
    r"photomyne|\b(epson|noritsu|plustek|lexmark|xerox|brother)\b|\bls-\d{2,4} ?ed|\bsp-?\d{3,4}\b.*frontier|frontier", re.I)


def has_camera_settings(meta):
    return any(meta.get(tag) for tag in ("ExposureTime", "FNumber", "ISO"))


def is_scan(meta, name=""):
    """Made by a scanner, or by a printer with one built in."""
    source = str(meta.get("FileSource", ""))
    if has_camera_settings(meta) or source == "3":
        return False
    return source in ("1", "2") or bool(re.match(r"scan|scn|escan", name, re.I)) or \
        any(_SCANNERS.search(str(meta.get(tag, "")).strip()) for tag in ("Make", "Model", "Software"))


def clock_was_reset(meta, video=False):
    """Cameras go back to the first of January when their battery dies."""
    guess = from_metadata(meta)
    if not guess or is_scan(meta):
        return False
    w = guess.when
    if video:  # stored in world time, so local time can be the day before or after
        return any(abs(w - datetime(year, 1, 1)) < timedelta(hours=14) for year in (w.year, w.year + 1))
    return (w.year < _DIGITAL_ERA and bool(camera_name(meta))) or (w.month, w.day, w.hour) == (1, 1, 0)


def resolve(name, folders, meta, mtime, takeout=None, clock_fixes=(), flag_conflicts=True, xmp_date=None, resets=()):
    """Best date for one file, plus a plain-English question if a person should check it.

    folders: the names of the folders it's in, closest first.
    clock_fixes: rows with camera, first, last (ISO text) and seconds.
    xmp_date: a Guess from its .xmp file, which a photo editor may have corrected.
    resets: times when the clock of the camera that took this went back to the start.
    """
    video = kind(name) == "video"
    inside, fixed = _inside(meta, clock_fixes)
    modified, named, titled = from_timestamp(mtime, "modified"), from_filename(name), _from_title(name)
    google = uploaded = None
    if takeout:
        google = from_timestamp(takeout["taken"], "takeout")
        if google and not inside and abs(takeout["taken"] - (takeout.get("uploaded") or 0)) < 86400:
            google, uploaded = None, replace(google, source="uploaded")  # Google had no date either

    from_folders = [(guess, folder) for folder in folders if dates_photos(folder) and (guess := parse_folder(folder)[0])
                    and not (takeout and re.fullmatch(r"photos from \d{4}", folder, re.I))]  # Google's own sorting
    folder_guess, folder = from_folders[0] if from_folders else (None, None)
    # "2003/2003-04 Town" could be April 2003 or 2003 to 2004, so a photo from 2004 is worth asking about.
    outer_year = next((g for g, _ in from_folders[1:] if folder_guess.until and g.precision == YEAR and not g.until
                       and g.when.year == folder_guess.when.year), None)
    folder_problem = None
    if folder_guess and folder_guess.until:
        folder_problem = f"The folder “{folder}” could mean anything from {folder_guess.describe()}."
    elif folder_guess and flag_conflicts:
        for outer_guess, outer in from_folders[1:]:
            if far_apart(folder_guess, outer_guess, FOLDER_SLACK) and folder_guess.precision in (YEAR, DECADE):
                folder_problem = f"The folder “{folder}” says {folder_guess.describe()}, but it's inside “{outer}”."
                break

    def answer(guess, problem=None):
        return guess and replace(guess, until=None), problem

    def disagreement(best, others):
        """What to ask if one of the other clues, given with how much slack to allow, says something else."""
        if not flag_conflicts:
            return None
        places = {"xmp": "its .xmp file", "takeout": "Google Photos", "filename": "the file name", "title": "the file name",
                  "folder": f"the folder “{folder}”"}
        for other, slack in others:
            if other and other is not best and far_apart(best, other, slack):
                first = places.get(best.source, "the photo")
                return f"{first[0].upper()}{first[1:]} says {best.describe()}, but {places[other.source]} says {other.describe()}."
        if outer_year and best is not folder_guess and far_apart(best, outer_year, FOLDER_SLACK):
            return (f"This says {best.describe()}. It's in the folder “{folder}”, inside a folder for {outer_year.describe()}. "
                    f"That name could mean one month, or {folder_guess.describe()}.")
        return None

    if "Unread" in meta:
        best = next((g for g in (google, named, folder_guess, modified) if g), None)
        return answer(best, "This file's details couldn't be read, so its real date is unknown.")

    # Dates that say when a file was made, not when the picture was taken.
    made = None
    if not video and not fixed and not (inside and inside.when.year < _DIGITAL_ERA):
        if is_scan(meta, name):
            made, why = inside or named or modified, "This looks like a scanned print. {} is when it was scanned, not taken."
        elif inside and inside.source == "digitized" and not camera_name(meta) and (not named or far_apart(named, inside, _DAYS)):
            made, why = inside, "The only date inside is {}, when the file was made. That may not be when it was taken."
    if made:
        # Another clue only helps if it disagrees. One that matches probably just repeats the same date.
        useful = [(guess, slack) for guess, slack in ((xmp_date, _DAYS), (google, _DAYS), (named, _DAYS), (titled, FOLDER_SLACK),
                                                      (folder_guess, FOLDER_SLACK)) if guess and far_apart(guess, made, slack)]
        if not useful:
            return answer(made, why.format(made.describe()))
        guess = useful[0][0]
        return answer(guess, disagreement(guess, useful[1:]) or (folder_problem if guess is folder_guess else None))

    best = next((g for g in (inside, xmp_date, google, named, folder_guess, titled, uploaded, modified) if g), None)
    if not best:
        return None, "There's no date to go on."
    if best.source == "modified":
        return answer(best, f"No date found. The file was last changed {best.describe()}, which may not be when it was taken.")
    if best.source == "uploaded":
        return answer(best, f"No date found. It was added to Google Photos {best.describe()}, which may not be when it was taken.")
    if best.source == "title":
        return answer(best, f"The only clue is the file name, which seems to say {best.describe()}.")

    if best is inside and not fixed and not (named and not far_apart(named, inside, _DAYS)):
        better = next((g for g in (google, named, folder_guess) if g and far_apart(g, inside, _DAYS)), best)
        if clock_was_reset(meta, video):
            return answer(better, f"The camera's clock looks wrong: it says {inside.describe()}.")
        if any(timedelta(0) <= inside.when - reset < timedelta(days=30) for reset in resets):
            return answer(better, f"This says {inside.describe()}, just after this camera's clock was reset, so it may be wrong.")

    if not fixed:
        problem = disagreement(best, ((xmp_date, _DAYS), (google, _DAYS), (named, _DAYS), (titled, FOLDER_SLACK),
                                      (folder_guess, FOLDER_SLACK)))
        if problem:
            return answer(best, problem)
    return answer(best, folder_problem if best is folder_guess else None)


def _inside(meta, clock_fixes):
    """The date inside the file, and whether the user's clock fix was applied to it."""
    inside = from_metadata(meta)
    if inside:
        stamp = inside.when.isoformat()
        for fix in clock_fixes:
            if fix["camera"] == camera_name(meta) and fix["first"] <= stamp <= fix["last"]:
                return replace(inside, when=inside.when + timedelta(seconds=fix["seconds"]), source="clock fix"), True
    return inside, False


def camera_name(meta):
    make, model = (str(meta.get(k, "")).strip() for k in ("Make", "Model"))
    if make and model.lower().startswith(make.split()[0].lower()):
        return model
    return f"{make} {model}".strip()
