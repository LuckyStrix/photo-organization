"""Suggests photos that could be set aside: damaged ones, near-copies, and pictures that aren't really photos.

Only suggests. What the user decides is kept by content in the decisions table. Photos set aside
are still copied, into the library's "Set Aside" folder, so nothing is ever lost.
"""

import itertools
import json
import os
import re
from collections import defaultdict
from datetime import timedelta
from pathlib import Path

from . import dates, files, scan
from .looks import SIDE, Image

ASIDE, NOT_DAMAGED, NOT_SIMILAR, NOT_JUNK = "aside", "not damaged", "not similar", "not junk"

# Measured on real photos: resaving or shrinking one changes its shades by up to 2.3, while the
# most alike of 110 scans of the same car differ by 4.2.
SAME_PICTURE = 2.5
SAME_SCENE = 16
MOMENT = timedelta(seconds=20)
AI_MARGIN = 2.5  # how much better a junk label must fit than any label for a real photo

_SCREENSHOT = re.compile(r"screen[ _-]?(shot|cap)|bildschirmfoto|captura de pantalla|capture d.?.cran|schermafbeelding|snipping", re.I)
_SCREENS = {(640, 960), (640, 1136), (750, 1334), (828, 1792), (1125, 2436), (1170, 2532), (1179, 2556), (1242, 2208), (1242, 2688),
            (1284, 2778), (1290, 2796), (720, 1280), (720, 1600), (1080, 1920), (1080, 2160), (1080, 2220), (1080, 2280), (1080, 2340),
            (1080, 2400), (1440, 2560), (1440, 2960), (1440, 3040), (1440, 3200), (1536, 2048), (768, 1366), (900, 1440), (900, 1600),
            (1050, 1680), (1200, 1920), (1440, 3440), (2160, 3840)}


def decide(library, ids, choice, yes=True):
    """Remember, or forget, a decision about these photos."""
    with library.db as db:
        db.executemany("INSERT OR IGNORE INTO decisions SELECT hash, ? FROM files WHERE id = ? AND hash IS NOT NULL" if yes else
                       "DELETE FROM decisions WHERE choice = ? AND hash = (SELECT hash FROM files WHERE id = ?)",
                       [(choice, id) for id in ids])


def bring_back(library, ids):
    """Out of Set Aside again, and not to be suggested a second time."""
    decide(library, ids, ASIDE, False)
    for choice in (NOT_DAMAGED, NOT_SIMILAR, NOT_JUNK):
        decide(library, ids, choice)


def keep_some(library, keep, aside):
    """The user's choice from a group of similar photos."""
    if not keep:
        raise ValueError("Something must be kept")
    decide(library, keep, NOT_SIMILAR)
    decide(library, aside, ASIDE)


def share_dates(library, groups):
    """For copies of one picture: if the ones to keep have no sure date but one set aside does, use that.

    groups: [(ids to keep, ids to set aside)]
    """
    answers = []
    for keep, aside in groups:
        rows = {id: library.db.execute("SELECT * FROM files WHERE id = ?", (id,)).fetchone() for id in [*keep, *aside]}
        known = next((rows[id] for id in aside if rows[id]["date"] and not rows[id]["date_problem"]
                      and rows[id]["date_source"] in ("user", "metadata", "clock fix")), None)
        if known:
            answers += [(rows[id]["hash"], known["date"], known["precision"]) for id in keep if rows[id]["date_problem"] or not rows[id]["date"]]
    if answers:
        with library.db as db:
            db.executemany("INSERT OR REPLACE INTO answers VALUES (?, ?, ?)", answers)
        scan.update_dates(library)


def review(library, plan, cache=None):
    """Everything to suggest. Pass the same cache dictionary again to skip comparing all the pictures again."""
    cache = {} if cache is None else cache
    settings, chosen = library.settings, defaultdict(set)
    for row in library.db.execute("SELECT hash, choice FROM decisions"):
        chosen[row["hash"]].add(row["choice"])
    looks = {row["hash"]: dict(row) for row in library.db.execute("SELECT * FROM looks")}
    photos = []
    for row in [item.file for item in plan.items if not item.converted] + plan.already_done + plan.waiting:
        if row["kind"] != "sidecar":
            photos.append({**row, "look": looks.get(row["hash"], {}), "chosen": chosen[row["hash"]], "details": json.loads(row["meta"])})
    photos.sort(key=lambda p: (p["date"] or "", p["path"]))
    result = {"aside": [p for p in photos if ASIDE in p["chosen"] and not p["lead_id"]], "damaged": [], "same": [], "moments": [], "junk": {}}
    left = [p for p in photos if ASIDE not in p["chosen"]]
    whole = [p for p in left if not p["look"].get("problem")]
    if settings.find_damaged:
        result["damaged"] = [(p, good_copy(p, whole)) for p in left if p["look"].get("problem") and NOT_DAMAGED not in p["chosen"]]
    extras = set()  # copies already suggested, so they aren't suggested twice
    leads = [p for p in whole if not p["lead_id"] and p["kind"] == "image"]
    if settings.find_similar:
        by_hash = {p["hash"]: p for p in leads}
        key = frozenset(p["hash"] for p in photos)
        if cache.get("key") != key:
            cache.update(key=key, pairs=same_pictures([p for p in photos if p["kind"] == "image" and not p["lead_id"]]))
        pairs = [(a, b, turned) for a, b, turned in cache["pairs"] if a in by_hash and b in by_hash]
        was_turned = {hash for a, b, turned in pairs if turned for hash in (a, b)}
        for group in _join(pairs):
            group = _best_first([by_hash[h] for h in group], bool(group & was_turned))
            extras.update(p["hash"] for p in group[1:])
            if any(NOT_SIMILAR not in p["chosen"] for p in group):
                result["same"].append(group)
        for group in moments([p for p in leads if p["hash"] not in extras]):
            if any(NOT_SIMILAR not in p["chosen"] for p in group):
                result["moments"].append(sorted(group, key=lambda p: -(p["look"]["sharpness"] or 0)))
        result["same"].sort(key=lambda group: (group[0]["date"] or "", group[0]["path"]))
    if settings.find_junk:
        for photo in leads:
            if photo["hash"] not in extras and NOT_JUNK not in photo["chosen"] and (reason := junk_reason(photo, settings.use_ai)):
                result["junk"].setdefault(reason, []).append(photo)
    return result


# --- Damaged photos ---------------------------------------------------------

def good_copy(damaged, photos):
    """An undamaged file that started out as the same photo, or None."""
    name, taken = Path(damaged["path"]).name.lower(), damaged["details"].get("DateTimeOriginal")
    for photo in photos:
        if photo["kind"] == damaged["kind"] and photo["look"] and (
                Path(photo["path"]).name.lower() == name or taken and photo["details"].get("DateTimeOriginal") == taken):
            same_size = photo["size"] == damaged["size"] and Path(photo["path"]).name.lower() == name
            if same_size or _same_start(damaged, photo):
                return photo
    return None


def _same_start(a, b):
    length = min(a["size"] // 2, b["size"] // 2, 65536)
    if length < 1024:
        return False
    try:
        starts = []
        for row in (a, b):
            with open(files.os_path(row["path"]), "rb") as f:
                starts.append(f.read(length))
        return starts[0] == starts[1]
    except OSError:
        return False


# --- Similar photos ---------------------------------------------------------

def same_pictures(photos):
    """[(hash, hash, turned)] for pictures that are the same apart from size, quality, or being turned."""
    if not Image:
        return []
    cells, result = defaultdict(list), []
    for photo in photos:
        look = photo["look"]
        if not look.get("shades") or look["contrast"] < 8:  # a plain dark or foggy picture looks like any other
            continue
        # These numbers stay the same when a picture is turned, and hardly change when it's resaved. So only
        # pictures in the same or the nearest cell need comparing, which keeps this quick for big collections.
        measures = [*_averages(look["shades"]), look["contrast"]]
        near = [(int(m // 6), int(m // 6) + (1 if m % 6 >= 3 else -1)) for m in measures]
        picture = Image.frombytes("L", (SIDE, SIDE), look["shades"])
        for cell in itertools.product(*near):
            for other, other_measures, other_picture in cells.get(cell, ()):
                if all(abs(x - y) <= 3 for x, y in zip(measures, other_measures)) and _may_be_same(photo, other):
                    turned = _match(photo["look"], picture, other["look"], other_picture)
                    if turned is not None:
                        result.append((photo["hash"], other["hash"], turned))
        cells[tuple(n[0] for n in near)].append((photo, measures, picture))
    return result


def _averages(shades):
    """Average shade of the middle, and of the four quarters, darkest first."""
    half = SIDE // 2
    left = [sum(shades[y * SIDE:y * SIDE + half]) for y in range(SIDE)]
    right = [sum(shades[y * SIDE + half:(y + 1) * SIDE]) for y in range(SIDE)]
    quarters = sorted(sum(part) / half ** 2 for part in (left[:half], left[half:], right[:half], right[half:]))
    middle = sum(sum(shades[y * SIDE + 8:y * SIDE + 16]) for y in range(8, 16)) / 64
    return middle, *quarters


def _may_be_same(a, b):
    """Two photos a camera took on different days aren't copies, however alike they look."""
    first, second = (dates.from_metadata(p["details"]) for p in (a, b))
    if first and second and not dates.is_scan(a["details"]) and not dates.is_scan(b["details"]):
        return not dates.far_apart(first, second, timedelta(days=1))
    return True


def _match(a, picture, b, other):
    """None if they differ, otherwise whether one is turned."""
    limit = min(SAME_PICTURE, 0.12 * a["contrast"])
    shape, other_shape = a["width"] / a["height"], b["width"] / b["height"]
    turn = Image.Transpose
    ways = []
    if abs(shape / other_shape - 1) < 0.03:
        ways += [None, turn.ROTATE_180]
    if abs(shape * other_shape - 1) < 0.03:
        ways += [turn.ROTATE_90, turn.ROTATE_270]
    for way in ways:
        if _difference(picture, other if way is None else other.transpose(way)) <= limit:
            return way is not None
    return None


def _difference(a, b):
    from PIL import ImageChops, ImageStat
    return ImageStat.Stat(ImageChops.difference(a, b)).mean[0]


def _join(pairs):
    """Groups of everything connected by the pairs."""
    group_of = {}
    for a, b, *_ in pairs:
        first, second = group_of.setdefault(a, {a}), group_of.setdefault(b, {b})
        if first is not second:
            first |= second
            for member in second:
                group_of[member] = first
    return list({id(group): group for group in group_of.values()}.values())


def _pixels(photo):
    return (photo["look"].get("width") or 0) * (photo["look"].get("height") or 0)


def _best_first(group, turned):
    """The biggest copy, or one somebody turned upright. Then the one with the most details and best quality."""
    most = max(map(_pixels, group))
    stems = [Path(p["path"]).stem.lower() for p in group]

    def order(photo):
        stem = Path(photo["path"]).stem.lower()
        edited = turned and any(stem != other and stem.startswith(other) for other in stems)  # IMG_1_r1 was made from IMG_1
        return (_pixels(photo) < most * 0.95, not edited, not dates.from_metadata(photo["details"]), -_pixels(photo),
                -photo["size"], len(photo["path"]), photo["path"])
    return sorted(group, key=order)


def moments(photos):
    """Groups of photos of the same scene, taken seconds apart with the same camera."""
    by_camera = defaultdict(list)
    for photo in photos:
        taken, camera = dates.from_metadata(photo["details"]), dates.camera_name(photo["details"])
        if taken and camera and taken.precision == dates.SECOND and photo["look"].get("shades") and not dates.is_scan(photo["details"]):
            by_camera[camera].append((taken.when, photo["path"], photo))
    result = []
    for shots in by_camera.values():
        shots.sort(key=lambda shot: shot[:2])
        group = [shots[0]]
        for shot in shots[1:]:
            pictures = [Image.frombytes("L", (SIDE, SIDE), s[2]["look"]["shades"]) for s in (group[-1], shot)]
            if shot[0] - group[-1][0] <= MOMENT and _difference(*pictures) <= SAME_SCENE:
                group.append(shot)
            else:
                result.append(group)
                group = [shot]
        result.append(group)
    return [[shot[2] for shot in group] for group in result if len(group) > 1]


# --- Pictures that aren't really photos --------------------------------------

def junk_reason(photo, use_ai=False):
    look, name = photo["look"], Path(photo["path"]).name
    from_camera = dates.camera_name(photo["details"]) or dates.has_camera_settings(photo["details"])
    if not from_camera:
        size = tuple(sorted((look.get("width") or 0, look.get("height") or 0)))
        if _SCREENSHOT.search(name) or size in _SCREENS and name.lower().endswith(".png"):
            return "Screenshots"
        if 0 < size[1] <= 320:
            return "Very small pictures, often from websites"
    if look.get("contrast") is not None and look["contrast"] < 4:
        return "Blank or almost completely dark"
    if use_ai and look.get("labels"):
        scores = json.loads(look["labels"])
        best = max((label for label in scores if label != "keep"), key=scores.get)
        if scores[best] - scores["keep"] >= AI_MARGIN:
            return best
    return None
