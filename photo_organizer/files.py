"""File types, safe names, hashing, and verified copying."""

import hashlib
import os
import re
import unicodedata
from pathlib import Path

JPEG = {".jpg", ".jpeg", ".jpe"}
HEIC = {".heic", ".heif"}
OTHER_IMAGES = {".png", ".gif", ".bmp", ".tif", ".tiff", ".webp", ".avif", ".jfif", ".jp2", ".psd"}
RAW = {".cr2", ".cr3", ".crw", ".nef", ".nrw", ".arw", ".srf", ".sr2", ".dng", ".orf", ".rw2",
       ".raf", ".pef", ".srw", ".raw", ".rwl", ".x3f", ".kdc", ".dcr", ".mrw", ".3fr", ".erf"}
VIDEO = {".mov", ".mp4", ".m4v", ".avi", ".3gp", ".3g2", ".mpg", ".mpeg", ".wmv", ".mts",
         ".m2ts", ".mkv", ".webm", ".flv", ".vob", ".dv", ".asf", ".mod", ".tod"}
SIDECAR = {".xmp", ".aae", ".json", ".thm"}

# When files share a name (IMG_1.JPG, IMG_1.CR2, IMG_1.MOV), the lowest rank leads
# and the others follow it. Ranks must differ for one file to follow another.
_RANKS = [JPEG, HEIC, OTHER_IMAGES, RAW, VIDEO, SIDECAR]

CHUNK = 1024 * 1024


def rank(path):
    """Position in the leading order, or None if this isn't a file we handle."""
    ext = Path(path).suffix.lower()
    return next((i for i, group in enumerate(_RANKS) if ext in group), None)


def kind(path):
    r = rank(path)
    if r is None:
        return None
    return ["image", "image", "image", "raw", "video", "sidecar"][r]


def os_path(path):
    """Path to hand to the operating system. Lifts the 260-character limit on Windows."""
    text = str(path)
    if os.name != "nt" or text.startswith("\\\\?\\"):
        return text
    text = os.path.abspath(text)
    if text.startswith("\\\\"):  # network share
        return "\\\\?\\UNC\\" + text[2:]
    return "\\\\?\\" + text


def hash_file(path):
    digest = hashlib.sha256()
    with open(os_path(path), "rb") as f:
        while chunk := f.read(CHUNK):
            digest.update(chunk)
    return digest.hexdigest()


def copy_verified(source, dest, expected_hash):
    """Copy, then read the copy back and check it. Raises OSError if anything is off."""
    digest = hashlib.sha256()
    with open(os_path(source), "rb") as src, open(os_path(dest), "wb") as out:
        while chunk := src.read(CHUNK):
            digest.update(chunk)
            out.write(chunk)
        out.flush()
        os.fsync(out.fileno())
    if digest.hexdigest() != expected_hash:
        raise OSError("This file changed after it was scanned. Scan again to pick up the new version.")
    if hash_file(dest) != expected_hash:
        raise OSError("The copy didn't match the original. The drive may be failing.")


_RESERVED = {"con", "prn", "aux", "nul", *(f"com{i}" for i in range(1, 10)), *(f"lpt{i}" for i in range(1, 10))}


def safe_name(text, max_length=80):
    """A folder or file name that works on Windows, Linux and Mac."""
    text = unicodedata.normalize("NFC", text)
    text = re.sub(r'[<>:"/\\|?*\x00-\x1f]', " ", text)
    text = re.sub(r"\s+", " ", text)[:max_length].strip(" .")
    if text.split(".")[0].lower() in _RESERVED:
        text = "_" + text
    return text or "Untitled"


def name_is_usable(path):
    """False for names holding line breaks or undecodable bytes, which can't be stored reliably."""
    try:
        text = str(path)
        text.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return not re.search(r"[\x00-\x1f]", text)
