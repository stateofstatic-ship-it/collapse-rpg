#!/usr/bin/env python3
"""Grid of sprites: one row per file name, one column per folder, shown 1:1.

  python3 tools/tier_sheet.py out.png "before=assets/cars" "tier 0=/tmp/c/t0" ... -- sedan_0.png rig_0.png

Used for the decline before/after sheets of cars and props (render_cars.py with
CARS_TIER/CARS_OUT, render_props.py with PROPS_TIER and its .props_cache_t<N>).
"""
import os
import sys

from PIL import Image, ImageDraw

BG = (86, 104, 74, 255)


def main(argv):
    out = argv[0]
    i = argv.index("--")
    cols = [a.split("=", 1) for a in argv[1:i]]
    files = argv[i + 1:]
    ims = {}
    cw = ch = 0
    for f in files:
        for _, d in cols:
            p = os.path.join(d, f)
            if os.path.exists(p):
                im = Image.open(p).convert("RGBA")
                ims[(d, f)] = im
                cw, ch = max(cw, im.width), max(ch, im.height)
    top = 22
    sheet = Image.new("RGBA", (cw * len(cols), top + ch * len(files)), BG)
    d = ImageDraw.Draw(sheet)
    for c, (label, _) in enumerate(cols):
        d.text((c * cw + 8, 6), label, fill=(255, 255, 255, 255))
    for r, f in enumerate(files):
        for c, (_, dd) in enumerate(cols):
            im = ims.get((dd, f))
            if im:
                sheet.alpha_composite(im, (c * cw + (cw - im.width) // 2, top + r * ch + (ch - im.height)))
        d.text((4, top + r * ch + 4), f, fill=(230, 230, 230, 255))
    sheet.convert("RGB").save(out)
    print("wrote", out)


if __name__ == "__main__":
    main(sys.argv[1:])
