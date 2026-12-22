"""Optional: recognizes receipts, documents, screenshots and memes with a small AI model.

The model (SigLIP by Google, Apache 2.0 licence) is downloaded once if the user switches this on, and runs on this
computer. Photos are never sent anywhere. packaging/make_labels.py explains how ai_labels.json is made.
"""

import base64
import hashlib
import importlib.util
import json
import os
import sqlite3
import ssl
import urllib.request
from pathlib import Path

from . import files
from .library import UserError

ADDRESS = ("https://huggingface.co/Xenova/siglip-base-patch16-224/resolve/4649052661e53c7000355844105f8a1792088239/"
           "onnx/vision_model_quantized.onnx")
SHA256 = "ef14a954f3d57e1806666432bd9785004c1dc27100aa260eee0cb0f10a5de058"
SIZE = 99_499_129
SCALE, OFFSET = 117.33, -12.93  # from the model, turning likeness into a score. Above 0 means a sure match
BATCH = 16


def possible():
    """Whether the parts needed to run it came with this copy of the app."""
    return all(importlib.util.find_spec(name) for name in ("onnxruntime", "numpy", "PIL"))


def download(folder, progress=lambda done, total, message: None):
    """The model file, downloading it if it isn't there yet."""
    path = Path(folder) / "siglip-vision.onnx"
    if path.exists() and path.stat().st_size == SIZE:
        return path
    unfinished = path.with_suffix(".part")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        digest, done = hashlib.sha256(), 0
        request = urllib.request.Request(ADDRESS, headers={"User-Agent": "photo-organizer"})
        with urllib.request.urlopen(request, timeout=30, context=ssl.create_default_context()) as reply, open(unfinished, "wb") as out:
            while chunk := reply.read(files.CHUNK):
                progress(done // 1_000_000, SIZE // 1_000_000, "Downloading the AI model (MB)")
                out.write(chunk)
                digest.update(chunk)
                done += len(chunk)
        if digest.hexdigest() != SHA256:
            raise OSError("wrong content")
        os.replace(unfinished, path)
        return path
    except OSError as e:
        raise UserError("The AI model couldn't be downloaded. Everything else still works. Check your internet "
                        "connection, then look for new photos to try again.") from e
    finally:
        unfinished.unlink(missing_ok=True)


def run(library, folder, progress):
    """Use the model if the user wants that. Returns what went wrong, if anything, as the scan itself is already done."""
    if library.settings.use_ai and possible():
        try:
            model = download(folder, progress)
            try:
                label_all(library, model, progress)
            except sqlite3.Error:
                raise
            except Exception as e:  # whatever is wrong with it, a fresh copy is the best chance
                model.unlink(missing_ok=True)
                raise UserError("The AI model didn't work, so receipts and memes weren't looked for. Everything else is "
                                "done. Look for new photos to download it again.") from e
        except UserError as e:
            return str(e)
    return None


def label_all(library, model, progress):
    """Score every picture not scored before. It can be stopped, and carries on from there next time."""
    import numpy
    import onnxruntime
    from PIL import Image, ImageOps
    rows = library.db.execute("""SELECT looks.hash, min(path) path FROM looks JOIN files ON files.hash = looks.hash AND present
        WHERE kind = 'image' AND problem IS NULL AND shades IS NOT NULL AND labels IS NULL GROUP BY looks.hash ORDER BY path""").fetchall()
    if not rows:
        return
    options = onnxruntime.SessionOptions()
    options.intra_op_num_threads = min(4, os.cpu_count() or 1)  # leaves the computer usable
    session = onnxruntime.InferenceSession(str(model), options, providers=["CPUExecutionProvider"])
    output = [o.name for o in session.get_outputs()].index("pooler_output")
    names, meanings = _labels(numpy)
    for start in range(0, len(rows), BATCH):
        progress(start, len(rows), "Recognizing receipts, screenshots and memes")
        found = []
        for row in rows[start:start + BATCH]:
            try:
                with Image.open(files.os_path(row["path"])) as image:
                    image.draft("RGB", (512, 512))
                    small = ImageOps.exif_transpose(image).convert("RGB").resize((224, 224), Image.Resampling.BICUBIC)
            except Exception:  # it was fine when looked at, so it's probably just out of reach now
                continue
            pixels = numpy.asarray(small, dtype=numpy.float32).transpose(2, 0, 1)[None] / 127.5 - 1
            picture = session.run(None, {"pixel_values": pixels})[output][0]
            fits = meanings @ (picture / numpy.linalg.norm(picture)) * SCALE + OFFSET
            scores = {}
            for name, fit in zip(names, fits):
                scores[name] = round(max(float(fit), scores.get(name, -99.0)), 2)
            found.append((json.dumps(scores), row["hash"]))
        with library.db as db:
            db.executemany("UPDATE looks SET labels = ? WHERE hash = ?", found)
    progress(len(rows), len(rows), "Recognizing receipts, screenshots and memes")


def _labels(numpy):
    """(what each description stands for, the model's meaning of each description)"""
    data = json.loads(Path(__file__).with_name("ai_labels.json").read_text("utf-8"))
    meanings = numpy.frombuffer(base64.b64decode(data["meanings"]), dtype="<f2").reshape(len(data["labels"]), -1).astype(numpy.float32)
    return [label for label, _ in data["labels"]], meanings
