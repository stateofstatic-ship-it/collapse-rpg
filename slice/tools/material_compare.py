#!/usr/bin/env python3
"""Before/after sheet: procedural houses next to photo-material houses at tiers 0-3.

  python3 tools/material_compare.py <render_dir> <out.png> [look ...] [--turn N]

<render_dir> holds t0..t3/ from
  HOUSE_MATS=photo HOUSE_TIER=<t> HOUSE_OUT=<render_dir>/t<t> python3 tools/render_houses.py 32 <look>
The "before" column comes from assets/houses. Sprites are shown 1:1, which is
about what a Pixel 10 Pro XL in landscape shows at the default zoom (x1.1).
A second, 2x crop of each house's front door sits under the sheet.
"""
import os
import sys

from PIL import Image, ImageDraw

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BG = (86, 104, 74, 255)


def main(argv):
    turn = 0
    if "--turn" in argv:
        i = argv.index("--turn"); turn = int(argv[i + 1]); del argv[i:i + 2]
    src, out = argv[0], argv[1]
    looks = [int(a) for a in argv[2:]] or [0]
    cols = [("before (procedural)", lambda lk: os.path.join(ROOT, "assets", "houses", "h%d_%d.png" % (lk, turn)))]
    for t in range(4):
        cols.append(("photo, tier %d" % t, lambda lk, t=t: os.path.join(src, "t%d" % t, "h%d_%d.png" % (lk, turn))))
    W, H, top = 640, 512, 28
    sheet = Image.new("RGBA", (W * len(cols), (H + top) * len(looks) + (top + 2 * 200) * len(looks)), BG)
    d = ImageDraw.Draw(sheet)
    for r, lk in enumerate(looks):
        y = r * (H + top)
        for c, (label, path) in enumerate(cols):
            d.text((c * W + 10, y + 8), "%s  (house %d)" % (label, lk), fill=(255, 255, 255, 255))
            p = path(lk)
            if os.path.exists(p):
                sheet.alpha_composite(Image.open(p).convert("RGBA"), (c * W, y + top))
    y0 = len(looks) * (H + top)
    for r, lk in enumerate(looks):
        y = y0 + r * (top + 400)
        d.text((10, y + 8), "2x close-up, house %d" % lk, fill=(255, 255, 255, 255))
        for c, (label, path) in enumerate(cols):
            p = path(lk)
            if os.path.exists(p):
                crop = Image.open(p).convert("RGBA").crop((220, 200, 540, 400)).resize((640, 400), Image.NEAREST)
                bg = Image.new("RGBA", crop.size, BG); bg.alpha_composite(crop)
                sheet.alpha_composite(bg, (c * W, y + top))
    sheet.convert("RGB").save(out)
    print("wrote", out)


if __name__ == "__main__":
    main(sys.argv[1:])
