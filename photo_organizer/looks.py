"""Looks at the pictures themselves: is each one whole, and what does it look like?

Needs Pillow, and pi-heif for iPhone photos. Without them this step is skipped.
"""

import os
import warnings
from concurrent.futures import ThreadPoolExecutor

from . import files

try:
    from PIL import Image, ImageFilter, ImageOps, ImageStat, UnidentifiedImageError
    warnings.simplefilter("ignore", Image.DecompressionBombWarning)
    Image.MAX_IMAGE_PIXELS = 100_000_000  # twice this is refused, as it could fill the memory
except ImportError:
    Image = None
try:
    import pi_heif
    pi_heif.register_heif_opener()
    HEIC_WORKS = Image is not None
except ImportError:
    HEIC_WORKS = False

SIDE = 24  # a picture is compared as SIDE x SIDE shades of grey
MOVIES = {".mp4", ".mov", ".m4v", ".3gp", ".3g2"}
COMMON = files.JPEG | {".jfif", ".png", ".gif", ".bmp", ".webp"}  # Pillow opens any healthy one
CUT_SHORT = "The end of this file is missing or damaged, so part of the picture may be cut off."
NOT_A_PICTURE = "This doesn't open as a picture."
BATCH = 64


def look_at_all(library, progress):
    """Look at every picture not seen before. It can be stopped, and carries on from there next time."""
    if not Image:
        return
    rows = library.db.execute("""SELECT hash, min(path) path, kind FROM files WHERE present AND hash IS NOT NULL
                                 AND kind IN ('image', 'video') AND hash NOT IN (SELECT hash FROM looks)
                                 GROUP BY hash ORDER BY path""").fetchall()
    rows = [row for row in rows if can_judge(row["path"])]
    with ThreadPoolExecutor(min(4, os.cpu_count() or 1)) as pool:
        for start in range(0, len(rows), BATCH):
            progress(start, len(rows), "Looking at each picture")
            batch = rows[start:start + BATCH]
            seen = zip(batch, pool.map(_look_safely, [row["path"] for row in batch]))
            with library.db as db:
                db.executemany("INSERT OR REPLACE INTO looks (hash, problem, width, height, shades, contrast, sharpness) "
                               "VALUES (?, ?, ?, ?, ?, ?, ?)", [(row["hash"], *result) for row, result in seen if result])
    progress(len(rows), len(rows), "Looking at each picture")


def can_judge(path):
    ending = os.path.splitext(path)[1].lower()
    return ending in MOVIES or files.kind(path) == "image" and (HEIC_WORKS or ending not in files.HEIC)


def _look_safely(path):
    try:
        return look(path)
    except (OSError, MemoryError):
        return None  # couldn't be read just now, so try again next time


def look(path):
    """(problem, width, height, shades, contrast, sharpness). All None if there's no way to tell."""
    ending = os.path.splitext(path)[1].lower()
    with open(files.os_path(path), "rb") as f:
        start = f.read(4096)
    if not any(start):
        return "The file has no content, only zeros.", None, None, None, None, None
    if ending in MOVIES:
        return movie_problem(path), None, None, None, None, None
    try:
        image = Image.open(files.os_path(path))
    except UnidentifiedImageError:
        if start[4:8] == b"ftyp":  # an iPhone photo, which are often misnamed .jpg
            problem = CUT_SHORT if _parts(path)[1] else None
        else:
            problem = NOT_A_PICTURE if ending in COMMON else None
        return problem, None, None, None, None, None
    except Exception as e:  # too big, or a type of file only partly supported
        if isinstance(e, OSError) and e.errno:
            raise
        return None, None, None, None, None, None
    with image:
        width, height = image.size
        try:
            image.draft("RGB", (512, 512))  # still reads all of a JPEG, but several times faster
            image.load()
        except Exception as e:
            if isinstance(e, OSError) and e.errno:
                raise
            broken = any(word in str(e).lower() for word in ("truncated", "broken", "unrecognized data", "bad huffman"))
            return (CUT_SHORT if broken else None), width, height, None, None, None
        try:
            if ending in files.JPEG and _ends_in_zeros(path):
                return CUT_SHORT, width, height, None, None, None
            upright = ImageOps.exif_transpose(image)
            if (upright.width > upright.height) != (image.width > image.height):
                width, height = height, width
            grey = upright.convert("RGB").convert("L")
            shades = grey.resize((SIDE, SIDE), Image.Resampling.BOX).tobytes()
            grey.thumbnail((512, 512))
            return None, width, height, shades, ImageStat.Stat(grey).stddev[0], _sharpness(grey)
        except (OSError, ValueError):
            return None, width, height, None, None, None


def _sharpness(grey):
    """How crisp the crispest parts are, so that a soft background doesn't count against a photo."""
    edges = grey.filter(ImageFilter.Kernel((3, 3), (0, 1, 0, 1, -4, 1, 0, 1, 0), scale=1, offset=128))
    width, height = (side // 6 for side in edges.size)
    if min(width, height) < 6:
        return 0.0
    parts = [edges.crop((x * width + 2, y * height + 2, (x + 1) * width - 2, (y + 1) * height - 2)) for x in range(6) for y in range(6)]
    return sorted(ImageStat.Stat(part).stddev[0] for part in parts)[-3]


def _ends_in_zeros(path):
    """Failed copies and recovered files often have the right length, but turn to zeros part way."""
    with open(files.os_path(path), "rb") as f:
        f.seek(-min(65536, os.path.getsize(files.os_path(path))), os.SEEK_END)
        end = f.read()
    content = end.rstrip(b"\0")
    return len(end) - len(content) >= 1024 and not content.endswith(b"\xff\xd9")


def movie_problem(path):
    """Checks that all the parts of an MP4 or MOV are there, without playing it."""
    found, cut_short = _parts(path)
    if cut_short:
        return "The end of this video is missing."
    return None if b"moov" in found else "This video is missing the part that lets it play."


def _parts(path):
    """(names of the parts in an MP4, MOV or HEIC file, whether it ends too soon)"""
    size, position, found = os.path.getsize(files.os_path(path)), 0, set()
    with open(files.os_path(path), "rb") as f:
        while position < size and len(found) < 100:
            f.seek(position)
            header = f.read(16)
            length, name = int.from_bytes(header[:4], "big"), header[4:8]
            if length == 1:
                length = int.from_bytes(header[8:16], "big")
            elif length == 0:
                length = size - position
            if length < 8 or not name.isascii() or not name.strip(b"\0"):
                break  # leftover bytes at the end do no harm
            if position + length > size and name in (b"mdat", b"moov", b"meta"):
                return found, True
            found.add(name)
            position += length
    return found, False


def small_picture(path, side):
    """A JPEG no bigger than side x side, for showing on screen."""
    import io
    with Image.open(files.os_path(path)) as image:
        image.draft("RGB", (side * 2, side * 2))
        image = ImageOps.exif_transpose(image).convert("RGB")
        image.thumbnail((side, side))
        out = io.BytesIO()
        image.save(out, "JPEG", quality=80)
        return out.getvalue()


def save_as_jpeg(source, dest):
    """Make a JPEG of an iPhone photo, keeping its details and colors."""
    with Image.open(files.os_path(source)) as image:
        upright = ImageOps.exif_transpose(image)
        extras = {name: value for name in ("exif", "icc_profile") if (value := upright.info.get(name))}
        upright.convert("RGB").save(files.os_path(dest), "JPEG", quality=93, **extras)
