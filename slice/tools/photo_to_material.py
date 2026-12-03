#!/usr/bin/env python3
"""Turn your own photo of a surface into a tiling material set for photo_mats.

  python3 tools/photo_to_material.py <photo> <slot> [--size 2.0] [--ml] [--res 1024]

Writes art_src/materials/<slot>/{color,normal,rough}.jpg + source.json.

Shoot for it: flat-on to the surface, overcast light (no hard shadows), fill
the frame, note roughly how many metres across the shot is (--size).

Steps:
 1. centre square crop, resized to --res
 2. flatten the lighting: divide out a heavily blurred copy, so a bright corner
    or a vignette does not repeat as a pattern when the texture tiles
 3. normal and roughness maps
      default: classic image filters (height from fine luminance detail,
               normal from its slope, roughness from local contrast); CPU,
               instant, fine for siding, concrete, asphalt, bark
      --ml:    Marigold (ETH Zurich, diffusers) predicts the normal map and the
               roughness from the photo; better on deep relief (stone, shingles,
               moss). Code Apache-2.0, weights CreativeML Open RAIL++-M: the maps
               it makes are ours to ship. Downloads ~4 GB of weights the first
               time; a GPU helps, CPU works (minutes per photo).
 4. make every map tile: the same half-offset blend is applied to all maps so
    they stay in register (seams move to the middle, where a soft mask hides
    them with the original)

Needs numpy and Pillow; --ml also needs torch and diffusers.
"""
import argparse
import json
import os

import numpy as np
from PIL import Image

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.environ.get("PHOTO_MAT_ROOT", os.path.join(ROOT, "art_src", "materials"))


def load_square(path, res):
    im = Image.open(path).convert("RGB")
    w, h = im.size
    s = min(w, h)
    im = im.crop(((w - s) // 2, (h - s) // 2, (w - s) // 2 + s, (h - s) // 2 + s))
    return np.asarray(im.resize((res, res), Image.LANCZOS), dtype=np.float32) / 255.0


def blur(a, radius):
    """Gaussian blur of a float image (H, W) or (H, W, C), wrapping at the edges (FFT)."""
    h, w = a.shape[:2]
    fy = np.fft.fftfreq(h)[:, None]
    fx = np.fft.fftfreq(w)[None, :]
    g = np.exp(-2 * (np.pi * radius) ** 2 * (fx * fx + fy * fy))
    if a.ndim == 3:
        g = g[..., None]
    return np.real(np.fft.ifft2(np.fft.fft2(a, axes=(0, 1)) * g, axes=(0, 1))).astype(np.float32)


def flatten(rgb):
    luma = rgb @ np.array([0.2126, 0.7152, 0.0722], np.float32)
    low = blur(luma, rgb.shape[0] / 8) + 1e-3
    gain = luma.mean() / low
    return np.clip(rgb * gain[..., None], 0, 1)


def seam_mask(n, edge=0.22):
    """1 in the middle, 0 at the border, smooth ramp `edge` of the width wide."""
    x = np.linspace(0, 1, n, dtype=np.float32)
    d = np.minimum(x, 1 - x) / edge
    r = np.clip(d, 0, 1)
    r = r * r * (3 - 2 * r)
    return np.minimum.outer(r, r)


def make_tile(a, mask):
    n = a.shape[0]
    shifted = np.roll(np.roll(a, n // 2, 0), n // 2, 1)
    m = mask if a.ndim == 2 else mask[..., None]
    return a * m + shifted * (1 - m)


def classic_maps(rgb, size_m):
    luma = rgb @ np.array([0.2126, 0.7152, 0.0722], np.float32)
    n = luma.shape[0]
    # height: fine detail only (big blobs are lighting, not relief)
    height = luma - blur(luma, n / 64)
    height = height / (np.abs(height).max() + 1e-6)
    px_m = size_m / n
    k = 0.004 / px_m                    # relief depth ~4 mm per full swing
    gy, gx = np.gradient(blur(height, 1.0))
    nx, ny, nz = -gx * k, gy * k, np.ones_like(gx)   # OpenGL: green = up
    ln = np.sqrt(nx * nx + ny * ny + nz * nz)
    normal = np.stack([nx / ln, ny / ln, nz / ln], -1) * 0.5 + 0.5
    contrast = np.sqrt(np.maximum(blur(height * height, 4.0), 0))
    contrast = contrast / (contrast.max() + 1e-6)
    rough = np.clip(0.62 + 0.3 * contrast - 0.15 * (luma - luma.mean()), 0.3, 1.0)
    return normal, rough


def ml_maps(rgb):
    import torch
    from diffusers import MarigoldIntrinsicsPipeline, MarigoldNormalsPipeline
    dev = "cuda" if torch.cuda.is_available() else "cpu"
    dt = torch.float16 if dev == "cuda" else torch.float32
    img = Image.fromarray((rgb * 255).astype(np.uint8))
    npipe = MarigoldNormalsPipeline.from_pretrained("prs-eth/marigold-normals-v1-1", torch_dtype=dt).to(dev)
    nrm = npipe(img, num_inference_steps=4, ensemble_size=3 if dev == "cuda" else 1).prediction[0]
    normal = np.clip(np.asarray(nrm, np.float32) * 0.5 + 0.5, 0, 1)
    del npipe
    ipipe = MarigoldIntrinsicsPipeline.from_pretrained("prs-eth/marigold-iid-appearance-v1-1", torch_dtype=dt).to(dev)
    pred = ipipe(img, num_inference_steps=4).prediction
    # appearance model: targets albedo (3 ch) and material (roughness, metallicity, ...)
    mat = np.asarray(pred[1], np.float32)
    rough = np.clip(mat[..., 0], 0, 1)
    if normal.shape[:2] != rgb.shape[:2]:
        normal = np.asarray(Image.fromarray((normal * 255).astype(np.uint8)).resize(rgb.shape[:2][::-1]), np.float32) / 255
    if rough.shape != rgb.shape[:2]:
        rough = np.asarray(Image.fromarray((rough * 255).astype(np.uint8)).resize(rgb.shape[:2][::-1]), np.float32) / 255
    return normal, rough


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("photo")
    ap.add_argument("slot")
    ap.add_argument("--size", type=float, default=2.0, help="metres across the cropped square")
    ap.add_argument("--res", type=int, default=1024)
    ap.add_argument("--ml", action="store_true")
    a = ap.parse_args()

    rgb = flatten(load_square(a.photo, a.res))
    normal, rough = ml_maps(rgb) if a.ml else classic_maps(rgb, a.size)
    mask = seam_mask(a.res)
    rgb, normal, rough = (make_tile(x, mask) for x in (rgb, normal, rough))
    # renormalise the blended normals
    v = normal * 2 - 1
    v /= np.linalg.norm(v, axis=-1, keepdims=True) + 1e-6
    normal = v * 0.5 + 0.5

    d = os.path.join(OUT, a.slot)
    os.makedirs(d, exist_ok=True)
    Image.fromarray((rgb * 255).astype(np.uint8)).save(os.path.join(d, "color.jpg"), quality=92)
    Image.fromarray((normal * 255).astype(np.uint8)).save(os.path.join(d, "normal.jpg"), quality=95)
    Image.fromarray((rough * 255).astype(np.uint8), "L").save(os.path.join(d, "rough.jpg"), quality=92)
    luma = float((rgb @ np.array([0.2126, 0.7152, 0.0722], np.float32)).mean())
    meta = {"source": "own photo", "photo": os.path.basename(a.photo), "licence": "own work",
            "size_m": a.size, "mean_luma": round(luma, 4), "maps": "marigold" if a.ml else "classic",
            "slot": a.slot}
    with open(os.path.join(d, "source.json"), "w") as f:
        json.dump(meta, f, indent=1)
    print("wrote", d)


if __name__ == "__main__":
    main()
