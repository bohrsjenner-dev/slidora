# -*- coding: utf-8 -*-
"""Auto background removal for slideshow images (runs on this machine, no paid API).

Model: IS-Net (general use), downloaded once (about 170 MB) on first use.
For a small server set  SLIDORA_BG_MODEL=u2netp  (4 MB, faster, less accurate).
"""
import os
import threading
import urllib.request
from pathlib import Path

MODEL = os.environ.get("SLIDORA_BG_MODEL", "isnet-general-use")
URL = f"https://github.com/danielgatis/rembg/releases/download/v0.0.0/{MODEL}.onnx"
FOLDER = Path(os.environ.get("SLIDORA_DATA", Path(__file__).resolve().parent / "data")) / "models"
# (input size, mean, std)
SPECS = {"isnet-general-use": (1024, (0.5, 0.5, 0.5), (1.0, 1.0, 1.0)),
         "u2netp": (320, (0.485, 0.456, 0.406), (0.229, 0.224, 0.225)),
         "u2net": (320, (0.485, 0.456, 0.406), (0.229, 0.224, 0.225))}
_LOCK = threading.Lock()
_SESSION = None


def _session(status):
    global _SESSION
    if _SESSION is not None:
        return _SESSION
    try:
        import onnxruntime as ort
    except ImportError:
        raise RuntimeError("Background remove needs extra packages. Run:  pip install onnxruntime numpy pillow")
    path = FOLDER / f"{MODEL}.onnx"
    if not path.exists():
        status("Downloading background-remove model (first time only)…")
        FOLDER.mkdir(parents=True, exist_ok=True)
        part = path.with_suffix(".part")
        try:
            urllib.request.urlretrieve(URL, part)
        except Exception as e:
            part.unlink(missing_ok=True)
            raise RuntimeError(f"Could not download the background-remove model (internet needed): {e}")
        os.replace(part, path)
    _SESSION = ort.InferenceSession(str(path), providers=["CPUExecutionProvider"])
    return _SESSION


def remove_background(src, dst, status=lambda msg: None):
    """Read image `src`, write a transparent PNG `dst` with the background removed."""
    try:
        import numpy as np
        from PIL import Image, ImageChops, ImageOps
    except ImportError:
        raise RuntimeError("Background remove needs extra packages. Run:  pip install onnxruntime numpy pillow")
    with Image.open(src) as im:
        rgba = ImageOps.exif_transpose(im).convert("RGBA")
    rgba.thumbnail((2400, 2400))
    size, mean, std = SPECS.get(MODEL, SPECS["isnet-general-use"])
    arr = np.asarray(rgba.convert("RGB").resize((size, size), Image.LANCZOS), dtype=np.float32)
    arr = (arr / max(float(arr.max()), 1.0) - mean) / std
    arr = arr.transpose(2, 0, 1)[None].astype(np.float32)
    with _LOCK:                       # one image at a time keeps memory low
        sess = _session(status)
        out = sess.run(None, {sess.get_inputs()[0].name: arr})[0][0, 0]
    out = (out - out.min()) / max(float(out.max() - out.min()), 1e-6)
    mask = Image.fromarray((out * 255).astype(np.uint8)).resize(rgba.size, Image.LANCZOS)
    rgba.putalpha(ImageChops.multiply(rgba.getchannel("A"), mask))
    rgba.save(dst, "PNG")
