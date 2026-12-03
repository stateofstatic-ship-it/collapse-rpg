"""Review images made from the packed game sheets (what the game really draws).

    python3 tools/people_preview.py assets/people <out dir> [cast|family|arms]

"cast" writes the cast and face sheets and people-moving.gif (gestures, walks, strikes);
"family" writes people-hero-shots.gif, people-family-attacks.gif and people-armed-walk.gif;
"arms" the hero's other weapons (people-hero-handguns-bat.gif, people-hero-long-arms*.gif,
people-armed-walk-2.gif).
Sheets are picked the way game/person.gd picks them, so an armed hero is drawn from the
weapon's carry and strike sheets (people.json "arms")."""
import json
import os
import sys

import numpy as np
from PIL import Image, ImageDraw, ImageFont

ASSETS = sys.argv[1]
OUT = sys.argv[2]
os.makedirs(OUT, exist_ok=True)
idx = json.load(open(os.path.join(ASSETS, "people.json")))
_ap = os.path.join(ASSETS, "atlas.json")
ATLAS = json.load(open(_ap)) if os.path.exists(_ap) else {}       # frame places of the sheets that are atlases
TONES = {"hero_n": ((0.33, 0.2, 0.12), (0.85, 0.66, 0.48)), "hero_f": ((0.3, 0.17, 0.1), (0.78, 0.56, 0.4)),
         "hero_m": ((0.48, 0.32, 0.24), (0.99, 0.86, 0.76)), "partner": ((0.16, 0.09, 0.05), (0.48, 0.31, 0.2)),
         "teen": ((0.26, 0.15, 0.09), (0.72, 0.52, 0.36)), "child": ((0.3, 0.18, 0.11), (0.82, 0.62, 0.46)),
         "elder": ((0.35, 0.22, 0.14), (0.88, 0.7, 0.54))}
_cache = {}


def sheet(path):
    if path not in _cache:
        _cache[path] = Image.open(path).convert("RGBA")
    return _cache[path]


def tint(im, tone):
    a = np.asarray(im).astype(np.float32) / 255.0
    d, l = np.array(tone[0]), np.array(tone[1])
    rgb = d + (l - d) * a[..., :1]
    out = np.concatenate((rgb, a[..., 3:]), axis=2)
    return Image.fromarray((np.clip(out, 0, 1) * 255).astype(np.uint8), "RGBA")


def sheets_for(look, anim, arm=None):
    """(the animation's sheet, the weapon's sheet for the layers it replaces), as game/person.gd picks them: a carried
    weapon's layers over the unarmed stand and walk, and for an attack drawn "over" another weapon's (a .22 pistol
    held and fired as the 9 mm) that weapon's sheets with this one's own layers over them."""
    if arm:
        A = idx[look]["arms"][arm]
        if anim == "strike":
            st = A["strike"]
            return (idx[look]["arms"][st["over"]]["strike"], st) if "over" in st else (st, {})
        return idx[look][anim], A["carry"]
    return idx[look][anim], {}


def draw(canvas, look, anim, facing, col, x, y, arm=None):
    """Composite one frame with its foot point at (x, y), at sheet (2x) size."""
    a, carry = sheets_for(look, anim, arm)
    ss = carry if carry.get("shadow") else a
    c = ss.get("first", a["first"]) + col
    d = ss.get("shadow")
    if d:
        sh = sheet(os.path.join(ASSETS, "%s%s_shadow.png" % (look, ss["file"])))
        s = sh.crop((c * d["cw"], facing * d["ch"], (c + 1) * d["cw"], (facing + 1) * d["ch"])).resize((d["cw"] * 2, d["ch"] * 2), Image.BILINEAR)
        canvas.alpha_composite(s, (x - d["fx"] * 2, y - d["fy"] * 2))
    for suf in idx[look]["layers"]:
        g = carry if suf in carry.get("layers", []) else a
        c = g.get("first", a["first"]) + col
        name = "%s%s%s" % (look, suf, g["file"])
        t = sheet(os.path.join(ASSETS, name + ".png"))
        at = ATLAS.get(name)
        if at:          # an atlas: the frame's place in the sheet, and where its corner was in its cell
            ax, ay, w, h, ox, oy = at[(facing * g["cols"] + c) * 6:(facing * g["cols"] + c) * 6 + 6]
            if not w:
                continue
            k = Image.new("RGBA", (g["cw"], g["ch"]), (0, 0, 0, 0))
            k.paste(t.crop((ax, ay, ax + w, ay + h)), (ox, oy))
        else:
            k = t.crop((c * g["cw"], facing * g["ch"], (c + 1) * g["cw"], (facing + 1) * g["ch"]))
        if suf == "_body":
            k = tint(k, TONES.get(look, TONES["child"]))
        canvas.alpha_composite(k, (x - g["fx"], y - g["fy"]))


def font(size):
    for p in ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf"):
        if os.path.exists(p):
            return ImageFont.truetype(p, size)
    return ImageFont.load_default()


GROUND = (104, 112, 96, 255)


def lineup(rows, name, cell=(190, 330), facing=2, col=0):
    W = cell[0] * max(len(r) for r in rows)
    H = cell[1] * len(rows)
    im = Image.new("RGBA", (W, H), GROUND)
    dr = ImageDraw.Draw(im)
    f = font(17)
    for j, r in enumerate(rows):
        for i, (look, label) in enumerate(r):
            if look not in idx:
                continue
            x, y = cell[0] * i + cell[0] // 2, cell[1] * j + cell[1] - 62
            draw(im, look, "idle", facing, col if idx[look]["idle"]["n"] > col else 0, x, y)
            tw = dr.textlength(label, font=f)
            dr.text((x - tw / 2, cell[1] * j + cell[1] - 34), label, fill=(240, 240, 232, 255), font=f)
    im.convert("RGB").save(os.path.join(OUT, name))
    print(name, im.size)


def gif(spec, name, cell=(210, 330), fps=11, seconds=4.0):
    """spec: list of (look, label, kind in gesture|strike|walk, facing)."""
    n = int(fps * seconds)
    frames = []
    f = font(17)
    for t in range(n):
        im = Image.new("RGBA", (cell[0] * len(spec), cell[1]), GROUND)
        dr = ImageDraw.Draw(im)
        for i, (look, label, kind, facing) in enumerate(spec):
            if look not in idx:
                continue
            x, y = cell[0] * i + cell[0] // 2, cell[1] - 62
            if kind == "walk":
                draw(im, look, "walk", facing, t % idx[look]["walk"]["n"], x, y)
            elif kind == "strike" and "strike" in idx[look]:
                # close to the game's timing at this frame rate: the wind-up and the blow are held
                a = idx[look]["strike"]
                seq = [-1] * 9
                for k in range(a["n"]):
                    seq += [k] * (2 if k in (0, a.get("hit", -1)) else 1)
                c = seq[t % len(seq)]
                draw(im, look, "idle" if c < 0 else "strike", facing, max(c, 0), x, y)
            else:
                m = idx[look]["idle"]["n"]
                hold = 3 if kind == "strike" else 12
                rest = 8 if kind == "strike" else 10
                seq = [0] * rest + list(range(1, m)) + [m - 1] * hold + list(range(m - 2, -1, -1))
                draw(im, look, "idle", facing, seq[t % len(seq)], x, y)
            tw = dr.textlength(label, font=f)
            dr.text((x - tw / 2, cell[1] - 34), label, fill=(240, 240, 232, 255), font=f)
        frames.append(im.convert("RGB").quantize(colors=200, method=Image.Quantize.MEDIANCUT, dither=Image.Dither.NONE))
    frames[0].save(os.path.join(OUT, name), save_all=True, append_images=frames[1:], duration=int(1000 / fps), loop=0, optimize=True)
    print(name, frames[0].size, len(frames))


def strikes(spec, name, cols=4, cell=(400, 370), facing=1, slow=4):
    """Every fighter's attack, in step: three times at the game's speed, then once slowed down.
    spec: list of (look, label) or (look, label, weapon, facing). Each is timed as
    game/person.gd times it (the wind-up, the aim and the blow are held), so attacks whose
    blow lands on different frames can share a picture: one that is done sooner waits on
    its last frame."""
    FRAME, WINDUP, HOLD, AIM = 0.075, 2.4, 2.4, 3.0
    spec = [(tuple(sp) + (None, facing))[:4] for sp in spec]
    spec = [sp for sp in spec if sp[0] in idx and sheets_for(sp[0], "strike", sp[2])[0]]
    rows = (len(spec) + cols - 1) // cols
    f, big = font(17), font(22)

    def frame(shown, tag):
        im = Image.new("RGBA", (cell[0] * cols, cell[1] * rows + 40), GROUND)
        dr = ImageDraw.Draw(im)
        dr.text((14, 8), tag, fill=(255, 236, 170, 255), font=big)
        for i, (look, label, arm, fc) in enumerate(spec):
            x, y = cell[0] * (i % cols) + cell[0] // 2 - 30, 40 + cell[1] * (i // cols) + cell[1] - 62
            draw(im, look, "idle" if shown[i] < 0 else "strike", fc, max(shown[i], 0), x, y, arm)
            tw = dr.textlength(label, font=f)
            dr.text((x + 30 - tw / 2, 40 + cell[1] * (i // cols) + cell[1] - 34), label, fill=(240, 240, 232, 255), font=f)
        return im.convert("RGB").quantize(colors=220, method=Image.Quantize.MEDIANCUT, dither=Image.Dither.NONE)

    def schedule(sp, speed):        # [(when it starts, ms; which column)], and when it is over
        a, own = sheets_for(sp[0], "strike", sp[2])
        a = own or a                # an attack drawn over another's has its own timing in its own entry
        t, out = 650, [(0, -1)]
        for k in range(a["n"]):
            out.append((t, k))
            dt = FRAME * (WINDUP if k == 0 else AIM if k == a.get("aim", -1) else HOLD if k == a.get("hit", -1) else 1.0)
            t += int(round(dt * speed * 100)) * 10
        return out, t

    frames, times = [], []
    for speed, tag, reps in ((1, "Game speed", 3), (slow, "Slowed %d times" % slow, 1)):
        sch = [schedule(sp, speed) for sp in spec]
        end = max(e for _s, e in sch)
        cuts = sorted({t for s_, _e in sch for t, _k in s_} | {end})
        for _ in range(reps):
            for t0, t1 in zip(cuts, cuts[1:]):
                frames.append(frame([[k for t, k in s_ if t <= t0][-1] for s_, _e in sch], tag))
                times.append(t1 - t0)
    frames[0].save(os.path.join(OUT, name), save_all=True, append_images=frames[1:], duration=times, loop=0, optimize=False)
    print(name, frames[0].size, len(frames), sum(times) / 1000.0, "s")


def carried(spec, name, cell=(300, 350), fps=11, seconds=3.0):
    """The armed hero standing, then walking: spec is a list of (look, label, weapon, facing)."""
    f = font(17)
    frames = []
    for t in range(int(fps * seconds)):
        im = Image.new("RGBA", (cell[0] * len(spec), cell[1]), GROUND)
        dr = ImageDraw.Draw(im)
        for i, (look, label, arm, fc) in enumerate(spec):
            x, y = cell[0] * i + cell[0] // 2, cell[1] - 62
            if t < fps:
                draw(im, look, "idle", fc, 0, x, y, arm)
            else:
                draw(im, look, "walk", fc, (t - fps) % idx[look]["walk"]["n"], x, y, arm)
            tw = dr.textlength(label, font=f)
            dr.text((x - tw / 2, cell[1] - 34), label, fill=(240, 240, 232, 255), font=f)
        frames.append(im.convert("RGB").quantize(colors=220, method=Image.Quantize.MEDIANCUT, dither=Image.Dither.NONE))
    frames[0].save(os.path.join(OUT, name), save_all=True, append_images=frames[1:], duration=int(1000 / fps), loop=0, optimize=True)
    print(name, frames[0].size, len(frames))


def faces(rows, name, size=(256, 300)):
    """rows: lists of (look, label); the faces as the dialogue box shows them, on its card colour."""
    pad, lab = 10, 30
    cols = max(len(r) for r in rows)
    im = Image.new("RGBA", (pad + (size[0] + pad) * cols, pad + (size[1] + lab + pad) * len(rows)), (46, 50, 46, 255))
    dr = ImageDraw.Draw(im)
    f = font(16)
    for j, r in enumerate(rows):
        for i, (look, label) in enumerate(r):
            x, y = pad + (size[0] + pad) * i, pad + (size[1] + lab + pad) * j
            dr.rectangle((x, y, x + size[0] - 1, y + size[1] - 1), fill=(199, 189, 166, 255))
            layers = ["_body", "_outfit"] if len(idx.get(look, {}).get("layers", [""])) > 1 else [""]
            for suf in layers:
                p = os.path.join(ASSETS, "face_%s%s.png" % (look, suf))
                if not os.path.exists(p):
                    continue
                k = Image.open(p).convert("RGBA")
                if suf == "_body":
                    k = tint(k, TONES.get(look, TONES["child"]))
                im.alpha_composite(k.resize(size, Image.LANCZOS), (x, y))
            tw = dr.textlength(label, font=f)
            dr.text((x + size[0] / 2 - tw / 2, y + size[1] + 6), label, fill=(240, 240, 232, 255), font=f)
    im.convert("RGB").save(os.path.join(OUT, name))
    print(name, im.size)


if __name__ == "__main__":
    only = sys.argv[3:]
    if not only or "cast" in only:
        lineup([[("ruth", "Ruth"), ("arlo", "Arlo"), ("teo", "Teo"), ("inez", "Inez"), ("hank", "Hank"), ("dell", "Dell"), ("hollis", "Hollis"), ("driver", "Trapped driver"), ("phone", "Woman with a phone")],
                [("hero_f", "You (woman)"), ("hero_m", "You (man)"), ("hero_n", "You (nonbinary)"), ("partner", "Partner"), ("teen", "Teen"), ("child", "Child"), ("elder", "Elder"), ("target", "Range target")],
                [("siphon", "Siphon man"), ("cans", "Can carrier"), ("knife", "Man with a knife"), ("prybar", "Man with a pry bar"), ("kid", "Hungry kid"), ("thief", "Thief with a bar"), ("lookout", "Lookout")]],
               "people-cast.png")
        gif([("ruth", "Ruth", "gesture", 2), ("arlo", "Arlo", "gesture", 2), ("teo", "Teo", "gesture", 3), ("hank", "Hank", "gesture", 2),
             ("hollis", "Hollis", "gesture", 1), ("hero_f", "You, walking", "walk", 1), ("knife", "Knife, striking", "strike", 3), ("thief", "Thief, walking", "walk", 3)],
            "people-moving.gif")
        strikes([("knife", "Knife: lunge and slash"), ("lookout", "Lookout: slash"), ("cans", "Can carrier: slash"), ("thief", "Thief: overhead bar"),
                 ("prybar", "Pry bar: two-handed smash"), ("kid", "Hungry kid: wild punch"), ("siphon", "Siphon man: pistol")],
                "people-strikes.gif")
        faces([[("ruth", "Ruth"), ("arlo", "Arlo"), ("teo", "Teo"), ("inez", "Inez"), ("hank", "Hank"), ("dell", "Dell"), ("hollis", "Hollis"), ("driver", "Rafael")],
               [("hero_f", "You (woman)"), ("hero_m", "You (man)"), ("hero_n", "You (nonbinary)"), ("partner", "Partner"), ("teen", "Teen"), ("child", "Child"), ("elder", "Elder")]],
              "people-faces.png")
    if not only or "family" in only:
        # the hero's and the family's own attacks
        strikes([("hero_f", "You: Micro 9", "pistol", 1), ("hero_m", "You: hunting rifle", "rifle", 1),
                 ("hero_n", "You: Micro 9, from behind", "pistol", 7), ("hero_f", "You: hunting rifle, from behind", "rifle", 7)],
                "people-hero-shots.gif", cols=2)
        strikes([("hero_n", "You: pry bar", "tool", 1), ("partner", "Partner: straight right"),
                 ("teen", "Teen: left swing, phone kept"), ("elder", "Elder: cane")],
                "people-family-attacks.gif", cols=2)
        carried([("hero_f", "Hunting rifle", "rifle", 1), ("hero_m", "Hunting rifle", "rifle", 3), ("hero_n", "Micro 9", "pistol", 1),
                 ("hero_f", "Pry bar", "tool", 3), ("hero_m", "Hunting rifle, from behind", "rifle", 6)],
                "people-armed-walk.gif")
    if not only or "arms" in only:
        # the rest of the hero's weapons
        strikes([("hero_n", "You: .357 revolver", "revolver", 1), ("hero_f", "You: .22 pistol", "pistol22", 1),
                 ("hero_m", "You: aluminum bat", "bat", 1), ("hero_n", "You: aluminum bat, from behind", "bat", 7)],
                "people-hero-handguns-bat.gif", cols=2)
        strikes([("hero_n", "You: ZPAP85", "carbine", 1), ("hero_f", "You: pump shotgun", "shotgun", 1),
                 ("hero_m", "You: crossbow", "crossbow", 1), ("hero_n", "You: compound bow", "bow", 1)],
                "people-hero-long-arms.gif", cols=2)
        strikes([("hero_f", "You: ZPAP85, from behind", "carbine", 7), ("hero_m", "You: pump shotgun, from the side", "shotgun", 3),
                 ("hero_n", "You: crossbow, from behind", "crossbow", 7), ("hero_f", "You: compound bow, from the side", "bow", 3)],
                "people-hero-long-arms-2.gif", cols=2)
        carried([("hero_n", "ZPAP85", "carbine", 1), ("hero_f", "Pump shotgun", "shotgun", 1), ("hero_m", "Crossbow", "crossbow", 3),
                 ("hero_n", "Compound bow", "bow", 1), ("hero_f", "Aluminum bat", "bat", 3), ("hero_m", ".357 revolver", "revolver", 1)],
                "people-armed-walk-2.gif")
