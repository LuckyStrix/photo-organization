"""Makes photo_organizer/ai_labels.json: what the AI model understands by each description below.

Only needed after changing the descriptions. Needs: pip install onnxruntime numpy "tokenizers<1", and a folder with
tokenizer.json and onnx/text_model_quantized.onnx from https://huggingface.co/Xenova/siglip-base-patch16-224.
"""

import base64
import json
import sys
from pathlib import Path

import numpy
import onnxruntime
from tokenizers import Tokenizer

# "Accidental or blurry" was tried too, but it flagged good family photos.
DESCRIPTIONS = {  # anything but "keep" is suggested as not being a real photo
    "Receipts": ["a photo of a receipt", "a photo of a bill or invoice"],
    "Documents": ["a scanned page of text", "a photo of a printed document"],
    "Screenshots": ["a screenshot of a phone", "a screenshot of a computer screen", "a screenshot of a website"],
    "Memes and pictures with text": ["a meme with text on it", "an internet meme", "a picture of a quote"],
    "keep": ["a photo of people", "a family photo", "a photo of a child", "a photo of a pet", "a landscape photo", "a photo of mountains",
             "a photo of a building", "a photo of a car", "a photo of a car engine", "a photo of food", "a photo of a flower",
             "an old printed photograph", "a photo of a room", "a photo of an animal", "a photo of water", "a photo of a sign",
             "a postcard", "a photo of a painting", "a drawing by a child", "a photo of an object", "a photo of the sky",
             "a handwritten letter", "a birthday card", "a newspaper clipping", "a school certificate", "a photo of fireworks",
             "a photo at night"],
}

if __name__ == "__main__":
    folder = Path(sys.argv[1])
    tokenizer = Tokenizer.from_file(str(folder / "tokenizer.json"))
    model = onnxruntime.InferenceSession(str(next(folder.rglob("text_model_quantized.onnx"))))
    labels = [(label, text) for label, texts in DESCRIPTIONS.items() for text in texts]
    tokens = [(tokenizer.encode(text).ids + [1] * 64)[:64] for _, text in labels]
    names = [output.name for output in model.get_outputs()]
    meanings = model.run(None, {"input_ids": numpy.array(tokens, dtype=numpy.int64)})[names.index("pooler_output")]
    meanings /= numpy.linalg.norm(meanings, axis=1, keepdims=True)
    content = {"labels": labels, "meanings": base64.b64encode(meanings.astype("<f2").tobytes()).decode()}
    out = Path(__file__).resolve().parent.parent / "photo_organizer" / "ai_labels.json"
    out.write_text(json.dumps(content, indent=0), encoding="utf-8")
    print(len(labels), "descriptions,", out.stat().st_size, "bytes")
