#!/usr/bin/env python3
"""Render the street's yard and street props from 3D models into one sprite sheet.

Shares materials, camera and lighting with render_houses.py and render_cars.py
(Cycles on the CPU, the game's 2:1 tile angle, a 1.75 m person about 100 px).
Every prop stands on one tile whose centre is the Blender origin; grid x is
Blender +Y and grid y is Blender +X, as in the house and car scripts.

Turn t spins the model a quarter turn clockwise on screen, like the cars: turn 0
faces grid +x, 1 grid +y, 2 grid -x, 3 grid -y. Round things (trees, bushes)
get one image, fences two (along grid x, along grid y), and the rest four. The
game draws turn (facing + map turn) % 4.

Writes assets/props3d.png (frames cropped to their pixels and shelf-packed) and
assets/props3d.json: {kind: {"turns": n, "frames": [[x, y, w, h, ax, ay], ...]}}
where (ax, ay) is the tile centre inside the frame, and "shadows": {turn: frame}
holds each turn's ground shadow at half size (the game draws it at 2x, under
the sorted layer).

Run: python3 tools/render_props.py [samples] [kind ...]
A partial run re-renders only the named kinds and keeps the rest from the
cache in tools/.props_cache/ (not committed).

PROPS_TIER=0..3 weathers every material for that stage of the decline
(photo_mats; leaves and hedges only get grime) and caches in
tools/.props_cache_t<N>/; PROPS_NOPACK=1 skips packing the game sheet;
PROPS_SHEET=path packs somewhere other than assets/props3d.png.
"""
import json
import math
import os
import random
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import bpy  # noqa: E402
from mathutils import Euler, Vector  # noqa: E402
from bpy_extras.object_utils import world_to_camera_view  # noqa: E402
from PIL import Image  # noqa: E402

import render_houses as rh  # noqa: E402

TIER = os.environ.get("PROPS_TIER")
CACHE = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".props_cache" + ("_t" + TIER if TIER else ""))
# the game reads tier 0 from props3d.png and tier N from props3d_t<N>.png
SHEET = os.environ.get("PROPS_SHEET") or os.path.join(rh.ROOT, "assets", "props3d%s.png" % ("_t" + TIER if TIER and TIER != "0" else ""))
INDEX = os.path.splitext(SHEET)[0] + ".json"
os.makedirs(CACHE, exist_ok=True)
SAMPLES = int(sys.argv[1]) if len(sys.argv) > 1 else 32
ONLY = sys.argv[2:]
M = 0.73   # tile units per metre


# ------------------------------------------------------------------ materials
def foliage(name, c1, c2, scale=18.0, bump=0.6, rough=0.85):
    """Leafy clumps: Voronoi cells for leaf masses, a random tint per object."""
    m, nt, b = rh.nodes_mat(name)
    tc = nt.nodes.new("ShaderNodeTexCoord")
    vor = nt.nodes.new("ShaderNodeTexVoronoi")
    vor.inputs["Scale"].default_value = scale
    nt.links.new(tc.outputs["Object"], vor.inputs["Vector"])
    info = nt.nodes.new("ShaderNodeObjectInfo")
    mix = nt.nodes.new("ShaderNodeMix")
    mix.data_type = "RGBA"
    mix.inputs["A"].default_value = list(c1) + [1]
    mix.inputs["B"].default_value = list(c2) + [1]
    add = nt.nodes.new("ShaderNodeMath")
    add.operation = "MULTIPLY_ADD"
    add.inputs[1].default_value = 0.7
    nt.links.new(info.outputs["Random"], add.inputs[0])
    nt.links.new(vor.outputs["Distance"], add.inputs[2])
    clamp = nt.nodes.new("ShaderNodeClamp")
    nt.links.new(add.outputs[0], clamp.inputs[0])
    nt.links.new(clamp.outputs[0], mix.inputs["Factor"])
    # darker in the gaps between leaf masses
    dark = nt.nodes.new("ShaderNodeMix")
    dark.data_type = "RGBA"
    dark.blend_type = "MULTIPLY"
    ramp = nt.nodes.new("ShaderNodeValToRGB")
    ramp.color_ramp.elements[0].position = 0.0
    ramp.color_ramp.elements[0].color = (1, 1, 1, 1)
    ramp.color_ramp.elements[1].position = 0.75
    ramp.color_ramp.elements[1].color = (0.45, 0.45, 0.45, 1)
    nt.links.new(vor.outputs["Distance"], ramp.inputs[0])
    dark.inputs["Factor"].default_value = 1.0
    nt.links.new(mix.outputs["Result"], dark.inputs["A"])
    nt.links.new(ramp.outputs[0], dark.inputs["B"])
    nt.links.new(dark.outputs["Result"], b.inputs["Base Color"])
    bp = nt.nodes.new("ShaderNodeBump")
    bp.inputs["Strength"].default_value = bump
    nt.links.new(vor.outputs["Distance"], bp.inputs["Height"])
    nt.links.new(bp.outputs[0], b.inputs["Normal"])
    b.inputs["Roughness"].default_value = rough
    return m


def bark(name, col=(0.2, 0.14, 0.1)):
    m, nt, b = rh.nodes_mat(name)
    tc = nt.nodes.new("ShaderNodeTexCoord")
    sep = nt.nodes.new("ShaderNodeSeparateXYZ")
    nt.links.new(tc.outputs["Object"], sep.inputs[0])
    comb = nt.nodes.new("ShaderNodeCombineXYZ")
    sx = nt.nodes.new("ShaderNodeMath"); sx.operation = "MULTIPLY"; sx.inputs[1].default_value = 40
    sy = nt.nodes.new("ShaderNodeMath"); sy.operation = "MULTIPLY"; sy.inputs[1].default_value = 40
    nt.links.new(sep.outputs[0], sx.inputs[0]); nt.links.new(sep.outputs[1], sy.inputs[0])
    nt.links.new(sx.outputs[0], comb.inputs[0]); nt.links.new(sy.outputs[0], comb.inputs[1])
    nt.links.new(sep.outputs[2], comb.inputs[2])
    noise = nt.nodes.new("ShaderNodeTexNoise")
    noise.inputs["Scale"].default_value = 3.0
    nt.links.new(comb.outputs[0], noise.inputs["Vector"])
    mix = nt.nodes.new("ShaderNodeMix"); mix.data_type = "RGBA"
    mix.inputs["A"].default_value = [c * 0.55 for c in col] + [1]
    mix.inputs["B"].default_value = list(col) + [1]
    nt.links.new(noise.outputs["Fac"], mix.inputs["Factor"])
    nt.links.new(mix.outputs["Result"], b.inputs["Base Color"])
    bp = nt.nodes.new("ShaderNodeBump"); bp.inputs["Strength"].default_value = 0.8
    nt.links.new(noise.outputs["Fac"], bp.inputs["Height"])
    nt.links.new(bp.outputs[0], b.inputs["Normal"])
    b.inputs["Roughness"].default_value = 0.9
    return m


def wood(name, col=(0.45, 0.32, 0.18), along="Z"):
    m, nt, b = rh.nodes_mat(name)
    tc = nt.nodes.new("ShaderNodeTexCoord")
    wave = nt.nodes.new("ShaderNodeTexWave")
    wave.wave_type = "BANDS"
    wave.bands_direction = along
    wave.inputs["Scale"].default_value = 6.0
    wave.inputs["Distortion"].default_value = 6.0
    nt.links.new(tc.outputs["Object"], wave.inputs["Vector"])
    mix = nt.nodes.new("ShaderNodeMix"); mix.data_type = "RGBA"
    mix.inputs["A"].default_value = [c * 0.75 for c in col] + [1]
    mix.inputs["B"].default_value = list(col) + [1]
    nt.links.new(wave.outputs["Fac"], mix.inputs["Factor"])
    nt.links.new(mix.outputs["Result"], b.inputs["Base Color"])
    b.inputs["Roughness"].default_value = 0.75
    return m


def plastic(name, col, rough=0.45):
    return rh.flat(name, col, rough)


# ------------------------------------------------------------------ geometry helpers
def rod(name, p0, p1, r, mat, verts=12):
    p0, p1 = Vector(p0), Vector(p1)
    d = p1 - p0
    bpy.ops.mesh.primitive_cylinder_add(radius=r, depth=d.length, vertices=verts, location=(p0 + p1) / 2)
    o = bpy.context.object
    o.name = name
    o.rotation_euler = d.to_track_quat("Z", "Y").to_euler()
    o.data.materials.append(mat)
    return o


def cyl(name, x, y, z0, z1, r, mat, verts=16):
    return rod(name, (x, y, z0), (x, y, z1), r, mat, verts)


def blob(name, loc, r, mat, sq=(1, 1, 1), sub=2, rough_amt=0.35, seed=0):
    bpy.ops.mesh.primitive_ico_sphere_add(subdivisions=sub, radius=r, location=loc)
    o = bpy.context.object
    o.name = name
    o.scale = sq
    tex = bpy.data.textures.new("n%d" % seed, "CLOUDS")
    tex.noise_scale = r * 0.6 + 0.05
    d = o.modifiers.new("d", "DISPLACE")
    d.texture = tex
    d.strength = r * rough_amt
    d.mid_level = 0.5
    o.data.materials.append(mat)
    bpy.ops.object.shade_smooth()
    return o


def cone(name, loc, r, h, mat, verts=20, rough_amt=0.0, sub=False):
    bpy.ops.mesh.primitive_cone_add(radius1=r, radius2=0.0, depth=h, vertices=verts, location=(loc[0], loc[1], loc[2] + h / 2))
    o = bpy.context.object
    o.name = name
    if rough_amt:
        if sub:
            s = o.modifiers.new("s", "SUBSURF")
            s.levels = 2
            s.render_levels = 2
        tex = bpy.data.textures.new("c" + name, "CLOUDS")
        tex.noise_scale = 0.25
        d = o.modifiers.new("d", "DISPLACE")
        d.texture = tex
        d.strength = rough_amt
    o.data.materials.append(mat)
    return o


def bevel(o, w=0.02, seg=2):
    mod = o.modifiers.new("b", "BEVEL")
    mod.width = w
    mod.segments = seg
    return o


def ground_disc(r):
    """Shrink the shadow catcher so tall props keep a contact shadow but do not
    smear a long one across whatever is drawn behind them."""
    g = bpy.data.objects["ground"]
    bpy.data.objects.remove(g, do_unlink=True)
    bpy.ops.mesh.primitive_cylinder_add(radius=r, depth=0.02, vertices=48, location=(0, 0, -0.01))
    o = bpy.context.object
    o.name = "ground"
    o.is_shadow_catcher = True
    o.data.materials.append(rh.flat("g", (0.3, 0.3, 0.3)))


# ------------------------------------------------------------------ models
def m(v):
    return v * M


def leaf_mat(name, c1, c2, c3=None):
    """Leaf cards: each card picks its own tint (Random Per Island), a little sheen."""
    m_, nt, b = rh.nodes_mat(name)
    geo = nt.nodes.new("ShaderNodeNewGeometry")
    ramp = nt.nodes.new("ShaderNodeValToRGB")
    ramp.color_ramp.elements[0].color = list(c1) + [1]
    ramp.color_ramp.elements[1].color = list(c3 or c2) + [1]
    e = ramp.color_ramp.elements.new(0.55)
    e.color = list(c2) + [1]
    nt.links.new(geo.outputs["Random Per Island"], ramp.inputs[0])
    nt.links.new(ramp.outputs[0], b.inputs["Base Color"])
    b.inputs["Roughness"].default_value = 0.6
    if "Subsurface Weight" in b.inputs:
        b.inputs["Subsurface Weight"].default_value = 0.0
    m_.use_backface_culling = False
    return m_


def cards(name, pts, size, mat, rng, stretch=1.0, droop=0.0):
    """One mesh of small quads, one per point, each turned at random."""
    verts, faces = [], []
    for (p, s) in pts:
        a = rng.uniform(0, 6.28)
        t = rng.uniform(-1.2, 1.2)
        u = Vector((math.cos(a), math.sin(a), 0)) * size * s * stretch
        w = Vector((-math.sin(a) * math.cos(t), math.cos(a) * math.cos(t), math.sin(t) - droop)).normalized() * size * s
        c = Vector(p)
        i = len(verts)
        verts += [tuple(c - u - w), tuple(c + u - w), tuple(c + u + w), tuple(c - u + w)]
        faces.append((i, i + 1, i + 2, i + 3))
    return rh.mesh(name, verts, faces, mat)


def build_fir(seed, tall):
    """A young Douglas fir: drooping whorls of needle sprays round a dark core."""
    rng = random.Random(seed)
    needles = leaf_mat("needles", (0.02, 0.055, 0.03), (0.04, 0.1, 0.05), (0.075, 0.16, 0.065))
    core = rh.flat("core", (0.015, 0.035, 0.02), 0.9)
    trunk = bark("bark", (0.24, 0.15, 0.1))
    h = m(tall)
    R = m(tall * 0.24)
    cyl("trunk", 0, 0, 0, h * 0.75, m(0.17), trunk)
    clear = h * 0.13
    cone("core", (0, 0, clear + 0.05), R * 0.62, (h - clear) * 0.97, core, 16)
    pts = []
    whorls = int(tall * 3)
    for i in range(whorls):
        t = i / whorls
        z0 = clear + (h - clear) * t
        L = R * (1 - t) ** 0.9 + m(0.12)
        nb = max(3, int(9 * (1 - t)) + 3)
        for j in range(nb):
            a = j / nb * 6.28 + rng.uniform(-0.3, 0.3) + i * 0.7
            L1 = L * rng.uniform(0.8, 1.05)
            for k in range(int(30 + 80 * L1)):
                f = rng.uniform(0.05, 1.0) ** 0.7
                r = L1 * f
                # branches rise a little, then the tips droop
                z = z0 + r * 0.25 - (f ** 2) * L1 * 0.45
                spread = 0.08 + 0.18 * f
                aa = a + rng.uniform(-spread, spread) / max(0.2, f)
                pts.append(((math.cos(aa) * r, math.sin(aa) * r, z + rng.uniform(-0.04, 0.04)), 0.7 + 0.5 * f))
    cards("needles", pts, 0.03, needles, rng, stretch=1.6, droop=0.4)
    tip = [((rng.uniform(-0.03, 0.03), rng.uniform(-0.03, 0.03), h + rng.uniform(-0.25, 0.05)), 0.8) for _ in range(30)]
    cards("tip", tip, 0.04, needles, rng)


def build_maple(seed, c1, c2, c3):
    """A street maple in October: limbs into a broad crown of leaf cards, litter below."""
    rng = random.Random(seed)
    leaves = leaf_mat("leaves", c1, c2, c3)
    trunk = bark("bark", (0.2, 0.15, 0.11))
    h = m(2.0)
    cyl("trunk", 0, 0, 0, h, m(0.14), trunk)
    crown_z = h + m(1.7)
    clumps = []
    for k in range(5):
        a = k * 1.26 + rng.uniform(-0.3, 0.3)
        p1 = Vector((math.cos(a) * m(0.85), math.sin(a) * m(0.85), crown_z + rng.uniform(-m(0.4), m(0.6))))
        rod("limb", (0, 0, h * 0.85), p1, m(0.07), trunk, 8)
        clumps.append((p1, m(0.72)))
    clumps.append((Vector((0, 0, crown_z + m(0.9))), m(0.9)))
    clumps.append((Vector((0, 0, crown_z)), m(0.8)))
    core = foliage("mcore", [c * 0.35 for c in c1], [c * 0.45 for c in c2], scale=10, bump=0.3)
    pts = []
    for (c, r) in clumps:
        blob("core", c, r * 0.75, core, sub=2, rough_amt=0.3, seed=rng.randint(0, 999))
        for _ in range(int(3600 * r)):
            d = Vector((rng.gauss(0, 1), rng.gauss(0, 1), rng.gauss(0, 1))).normalized()
            rr = r * rng.uniform(0.75, 1.08)
            pts.append((tuple(c + d * rr), rng.uniform(0.7, 1.2)))
    cards("leaves", pts, 0.024, leaves, rng)
    litter = []
    for _ in range(160):
        a = rng.uniform(0, 6.28)
        rr = m(1.4) * math.sqrt(rng.uniform(0.0, 1.0))
        x, y = math.cos(a) * rr, math.sin(a) * rr
        if abs(x) < 0.5 and abs(y) < 0.5:
            litter.append(((x, y, 0.004), 0.8))
    lm = cards("litter", litter, 0.03, leaves, rng)
    for v in lm.data.vertices:
        v.co.z = 0.004


def build_hedge():
    """A clipped laurel hedge run along grid x: a boxy core under leaf cards."""
    rng = random.Random(7)
    lv = leaf_mat("hedge", (0.04, 0.12, 0.04), (0.08, 0.2, 0.06), (0.14, 0.27, 0.08))
    core = rh.flat("hcore", (0.02, 0.06, 0.02), 0.9)
    hw, top = 0.28, m(1.05)
    bevel(rh.box("core", -hw + 0.04, hw - 0.04, -0.5, 0.5, 0.0, top - 0.04, core), 0.06, 3)
    pts = []
    for _ in range(2600):
        side = rng.random()
        y = rng.uniform(-0.5, 0.5)
        if side < 0.4:
            p = (rng.uniform(-hw, hw), y, top + rng.uniform(-0.03, 0.03))
        else:
            sx = hw if side < 0.7 else -hw
            p = (sx + rng.uniform(-0.03, 0.03), y, rng.uniform(0.02, top))
        pts.append((p, rng.uniform(0.7, 1.2)))
    cards("leaves", pts, 0.028, lv, rng)


def build_bush():
    """A rhododendron-ish shrub: leaf cards over a dark core, a few late berries."""
    rng = random.Random(11)
    lv = leaf_mat("bush", (0.05, 0.14, 0.05), (0.1, 0.23, 0.07), (0.18, 0.3, 0.1))
    core = rh.flat("bcore", (0.02, 0.06, 0.02), 0.9)
    pts = []
    for k in range(4):
        a = k * 1.57 + 0.4
        c = Vector((math.cos(a) * 0.14, math.sin(a) * 0.14, m(0.42) + rng.uniform(0, 0.08)))
        r = m(0.42)
        blob("core", c, r * 0.8, core, sub=2, rough_amt=0.2, seed=k)
        for _ in range(900):
            d = Vector((rng.gauss(0, 1), rng.gauss(0, 1), rng.gauss(0, 1))).normalized()
            q = c + d * r * rng.uniform(0.85, 1.05)
            if q.z > 0.01:
                pts.append((tuple(q), rng.uniform(0.7, 1.2)))
    cards("leaves", pts, 0.03, lv, rng)
    red = rh.flat("berry", (0.6, 0.05, 0.04), 0.4)
    for k in range(14):
        a = rng.uniform(0, 6.28)
        blob("berry", (math.cos(a) * 0.4, math.sin(a) * 0.4, m(0.4) + rng.uniform(0, 0.3)), 0.02, red, sub=1,
             rough_amt=0.0, seed=99)


def build_fence():
    """A white picket fence run along grid x (Blender Y), centred in the tile."""
    paint = rh.flat("paint", (0.86, 0.85, 0.8), 0.55)
    post = bevel(rh.box("post", -0.045, 0.045, -0.5, -0.41, 0, m(1.15), paint), 0.01)
    del post
    for z in (m(0.3), m(0.82)):
        rh.box("rail", -0.02, 0.02, -0.5, 0.5, z - 0.03, z + 0.03, paint)
    n = 9
    for k in range(n):
        y = -0.5 + (k + 0.5) / n
        rh.box("picket", 0.02, 0.045, y - 0.03, y + 0.03, m(0.06), m(1.0), paint)
        rh.mesh("tip", [(0.02, y - 0.03, m(1.0)), (0.02, y + 0.03, m(1.0)), (0.02, y, m(1.1)),
                        (0.045, y - 0.03, m(1.0)), (0.045, y + 0.03, m(1.0)), (0.045, y, m(1.1))],
                [(0, 1, 2), (3, 5, 4), (0, 3, 4, 1), (1, 4, 5, 2), (2, 5, 3, 0)], paint)


def build_mailbox(kind):
    black = rh.flat("mb", (0.06, 0.06, 0.07), 0.35, 0.6)
    flag = rh.flat("flag", (0.75, 0.08, 0.05), 0.4)
    if kind == 0:
        post = wood("post", (0.42, 0.34, 0.25))
        rh.box("post", -0.05, 0.05, -0.05, 0.05, 0, m(1.0), post)
        rh.box("arm", -0.05, 0.05, -0.05, 0.25, m(0.95), m(1.02), post)
        body_y0, z0 = -0.12, m(1.02)
    else:
        brick = rh.brick("brick")
        bevel(rh.box("column", -0.17, 0.17, -0.17, 0.17, 0, m(1.05), brick), 0.01)
        rh.box("cap", -0.2, 0.2, -0.2, 0.2, m(1.05), m(1.1), rh.flat("cap", (0.6, 0.58, 0.55), 0.8))
        body_y0, z0 = -0.15, m(1.1)
    # rounded-top mailbox, door toward +Y (the street)
    rh.box("box", -0.08, 0.08, body_y0, body_y0 + 0.4, z0, z0 + 0.1, black)
    rod("roof", (0, body_y0, z0 + 0.1), (0, body_y0 + 0.4, z0 + 0.1), 0.08, black, 20)
    rh.box("flagpole", 0.085, 0.1, body_y0 + 0.15, body_y0 + 0.18, z0 + 0.04, z0 + 0.25, flag)
    rh.box("flagplate", 0.085, 0.1, body_y0 + 0.18, body_y0 + 0.3, z0 + 0.17, z0 + 0.25, flag)
    if kind == 1:
        num = rh.flat("brass", (0.7, 0.55, 0.2), 0.3, 1.0)
        rh.box("num", -0.1, 0.1, 0.17, 0.18, m(0.6), m(0.72), num)


def build_bins():
    for (x, col) in ((-0.18, (0.12, 0.3, 0.16)), (0.18, (0.1, 0.22, 0.42))):
        body = plastic("bin", col)
        bevel(rh.box("bin", x - 0.15, x + 0.15, -0.22, 0.14, m(0.05), m(1.0), body), 0.02)
        bevel(rh.box("lid", x - 0.17, x + 0.17, -0.25, 0.17, m(1.0), m(1.06), body), 0.015)
        rh.box("handle", x - 0.12, x + 0.12, -0.27, -0.24, m(0.95), m(1.0), rh.flat("blk", (0.05, 0.05, 0.05)))
        for s in (-1, 1):
            rod("wheel", (x + s * 0.16, -0.18, 0.05), (x + s * 0.12, -0.18, 0.05), 0.05, rh.flat("tire", (0.03, 0.03, 0.03), 0.8))


def build_hoop():
    metal = rh.flat("pole", (0.15, 0.15, 0.17), 0.4, 0.7)
    cyl("pole", 0, -0.3, 0, m(3.0), 0.05, metal)
    rh.box("arm", -0.03, 0.03, -0.3, 0.05, m(2.85), m(2.9), metal)
    white = rh.flat("board", (0.92, 0.92, 0.9), 0.3)
    rh.box("board", -0.45, 0.45, 0.05, 0.08, m(2.6), m(3.25), white)
    red = rh.flat("rim", (0.85, 0.25, 0.05), 0.3, 0.6)
    rh.box("square", -0.12, 0.12, 0.08, 0.09, m(2.82), m(2.98), red)
    bpy.ops.mesh.primitive_torus_add(major_radius=0.17, minor_radius=0.012, location=(0, 0.26, m(2.75)))
    bpy.context.object.data.materials.append(red)
    net = rh.flat("net", (0.9, 0.9, 0.9), 0.8)
    bpy.ops.mesh.primitive_cone_add(radius1=0.11, radius2=0.17, depth=0.22, vertices=12, end_fill_type="NOTHING",
                                    location=(0, 0.26, m(2.75) - 0.11))
    o = bpy.context.object
    o.data.materials.append(net)
    w = o.modifiers.new("w", "WIREFRAME")
    w.thickness = 0.008
    rh.box("base", -0.25, 0.25, -0.5, -0.1, 0, 0.12, rh.flat("base", (0.1, 0.1, 0.1), 0.6))


def build_bike():
    frame = rh.flat("frame", (0.55, 0.08, 0.06), 0.3, 0.5)
    tire = rh.flat("tire", (0.03, 0.03, 0.03), 0.8)
    chrome = rh.flat("chrome", (0.75, 0.75, 0.78), 0.2, 1.0)
    r = m(0.34)
    # lying on its kickstand, leaning a little, along Blender Y
    rear, front = Vector((0, -0.38, r)), Vector((0, 0.38, r))
    for c in (rear, front):
        bpy.ops.mesh.primitive_torus_add(major_radius=r, minor_radius=0.022, location=c, rotation=(0, math.pi / 2, 0))
        bpy.context.object.data.materials.append(tire)
        for k in range(6):
            a = k * math.pi / 6
            rod("spoke", c + Vector((0, math.cos(a) * r, math.sin(a) * r)), c - Vector((0, math.cos(a) * r, math.sin(a) * r)), 0.004, chrome, 4)
    crank = Vector((0, -0.05, r * 0.9))
    seat = Vector((0, -0.16, r + m(0.55)))
    head = Vector((0, 0.27, r + m(0.55)))
    for a, b in ((rear, crank), (rear, seat), (crank, seat), (crank, head), (seat, head), (head, front)):
        rod("tube", a, b, 0.018, frame, 8)
    rh.box("saddle", -0.04, 0.04, -0.24, -0.08, seat.z + 0.03, seat.z + 0.07, rh.flat("blk", (0.05, 0.05, 0.05)))
    rod("stem", head, head + Vector((0, -0.02, 0.1)), 0.015, chrome)
    rod("bars", head + Vector((-0.2, -0.04, 0.1)), head + Vector((0.2, -0.04, 0.1)), 0.012, chrome)
    for o in [o for o in bpy.data.objects if o.type == "MESH" and o.name != "ground"]:
        o.rotation_euler.y += 0.0
    bpy.ops.object.select_all(action="DESELECT")


def build_sale():
    stake = wood("stake", (0.55, 0.44, 0.3))
    for x in (-0.18, 0.18):
        rh.box("stake", x - 0.02, x + 0.02, -0.01, 0.01, 0, m(1.0), stake)
    board = rh.flat("board", (0.95, 0.9, 0.55), 0.6)
    rh.box("board", -0.3, 0.3, 0.01, 0.025, m(0.55), m(0.98), board)
    ink = rh.flat("ink", (0.75, 0.1, 0.06), 0.6)
    # block letters suggested by bars: big enough to read as a hand-lettered sign
    for i in range(4):
        rh.box("word", -0.25 + i * 0.13, -0.16 + i * 0.13, 0.026, 0.03, m(0.82), m(0.92), ink)
    rh.box("line2", -0.22, 0.22, 0.026, 0.03, m(0.64), m(0.7), ink)


def build_busstop():
    metal = rh.flat("pole", (0.45, 0.47, 0.5), 0.35, 0.8)
    cyl("pole", 0.25, 0.3, 0, m(2.6), 0.035, metal)
    sign = rh.flat("sign", (0.1, 0.32, 0.62), 0.4)
    rh.box("sign", 0.22, 0.24, 0.12, 0.48, m(2.0), m(2.5), sign)
    white = rh.flat("white", (0.9, 0.9, 0.9), 0.4)
    rh.box("stripe", 0.212, 0.252, 0.14, 0.46, m(2.3), m(2.36), white)
    # bench, facing the street (+Y)
    slat = wood("slat", (0.45, 0.33, 0.2), "X")
    iron = rh.flat("iron", (0.08, 0.08, 0.09), 0.5, 0.6)
    for x in (-0.4, 0.15):
        rh.box("leg", x - 0.02, x + 0.02, -0.15, 0.1, 0, m(0.45), iron)
    for k in range(3):
        y = -0.12 + k * 0.08
        rh.box("seat", -0.45, 0.2, y - 0.03, y + 0.03, m(0.45), m(0.48), slat)
    for k in range(2):
        z = m(0.6) + k * 0.12
        rh.box("back", -0.45, 0.2, -0.18, -0.15, z, z + 0.07, slat)


def build_pumpkin():
    rng = random.Random(5)
    hay = rh.flat("hay", (0.72, 0.6, 0.3), 0.95)
    hb = bevel(rh.box("bale", -0.32, 0.32, -0.22, 0.22, 0, m(0.45), hay), 0.03)
    tex = bpy.data.textures.new("hay", "STUCCI")
    tex.noise_scale = 0.05
    d = hb.modifiers.new("d", "DISPLACE")
    d.texture = tex
    d.strength = 0.01
    orange = rh.flat("pumpkin", (0.85, 0.36, 0.04), 0.5)
    stem = rh.flat("stem", (0.3, 0.35, 0.15), 0.7)
    for (x, y, z, r) in ((-0.12, 0.02, m(0.45), 0.15), (0.16, -0.05, m(0.45), 0.11), (0.25, 0.3, 0, 0.13)):
        bpy.ops.mesh.primitive_uv_sphere_add(segments=24, ring_count=12, radius=r, location=(x, y, z + r * 0.8))
        o = bpy.context.object
        o.scale = (1, 1, 0.78)
        o.data.materials.append(orange)
        # ribs
        bpy.ops.object.shade_smooth()
        tx = bpy.data.textures.new("rib", "WOOD")
        tx.wood_type = "BANDNOISE"
        tx.noise_scale = 0.02
        dd = o.modifiers.new("d", "DISPLACE")
        dd.texture = tx
        dd.strength = 0.012
        cyl("stem", x, y, z + r * 1.4, z + r * 1.4 + 0.05, 0.015, stem, 6)
    del rng


def build_lamp():
    """A cobra-head street light on a grey pole; the arm reaches toward +Y."""
    metal = rh.flat("pole", (0.4, 0.41, 0.43), 0.4, 0.8)
    cyl("base", 0, 0, 0, 0.12, 0.1, rh.flat("conc", (0.55, 0.54, 0.51), 0.9))
    cyl("pole", 0, 0, 0.1, m(4.2), 0.045, metal, 12)
    p0 = Vector((0, 0, m(4.1)))
    p1 = Vector((0, 0.45, m(4.35)))
    rod("arm", p0, p1, 0.03, metal, 10)
    head = bevel(rh.box("head", -0.08, 0.08, 0.4, 0.68, m(4.28), m(4.4), metal), 0.03, 3)
    del head
    glow = rh.nodes_mat("lens")
    m_, nt, b = glow
    b.inputs["Base Color"].default_value = (1.0, 0.92, 0.7, 1)
    b.inputs["Emission Color"].default_value = (1.0, 0.85, 0.6, 1)
    b.inputs["Emission Strength"].default_value = 0.0  # off: day scenes, and dead after the flash
    rh.box("lens", -0.06, 0.06, 0.43, 0.65, m(4.27), m(4.29), m_)


def build_crate():
    w = wood("crate", (0.55, 0.4, 0.22), "X")
    rh.box("crate", -0.22, 0.22, -0.22, 0.22, 0, 0.42, w)
    dark = wood("slat", (0.42, 0.3, 0.16), "X")
    for z in (0.04, 0.36):
        rh.box("band", -0.225, 0.225, -0.225, 0.225, z, z + 0.05, dark)
    card = rh.flat("card", (0.62, 0.48, 0.3), 0.85)
    bevel(rh.box("box", 0.0, 0.3, -0.05, 0.25, 0.42, 0.66, card), 0.01)
    rh.box("tape", 0.13, 0.17, -0.06, 0.26, 0.66, 0.665, rh.flat("tape", (0.75, 0.65, 0.45), 0.3))


def build_table():
    """The cookout's folding table with food and a cooler; long side along Blender Y."""
    top = rh.flat("cloth", (0.85, 0.2, 0.2), 0.8)
    white = rh.flat("white", (0.92, 0.92, 0.9), 0.5)
    leg = rh.flat("leg", (0.2, 0.2, 0.2), 0.4, 0.6)
    rh.box("top", -0.32, 0.32, -0.55, 0.55, m(0.72), m(0.76), top)
    for x in (-0.28, 0.28):
        for y in (-0.5, 0.5):
            rh.box("leg", x - 0.015, x + 0.015, y - 0.015, y + 0.015, 0, m(0.72), leg)
    z = m(0.76)
    rng = random.Random(3)
    cols = [(0.95, 0.9, 0.6), (0.9, 0.55, 0.2), (0.4, 0.6, 0.25), (0.6, 0.3, 0.15), (0.85, 0.8, 0.7)]
    for k, y in enumerate((-0.4, -0.18, 0.05, 0.28)):
        cyl("bowl", rng.uniform(-0.12, 0.12), y, z, z + 0.06, 0.09, white, 20)
        blob("food", (0, y, z + 0.06), 0.075, rh.flat("f%d" % k, cols[k % 5], 0.7), sq=(1, 1, 0.45), sub=1, rough_amt=0.3, seed=k)
    cooler = rh.flat("cooler", (0.15, 0.35, 0.6), 0.4)
    bevel(rh.box("cooler", -0.2, 0.2, 0.62, 0.92, 0, 0.3, cooler), 0.02)
    bevel(rh.box("clid", -0.21, 0.21, 0.61, 0.93, 0.3, 0.35, white), 0.02)


def build_freezer():
    """A dead chest freezer dragged out of the garage, lid propped open."""
    white = rh.flat("enamel", (0.88, 0.88, 0.85), 0.35)
    bevel(rh.box("chest", -0.3, 0.3, -0.45, 0.45, 0.04, m(0.85), white), 0.02)
    rh.box("inner", -0.26, 0.26, -0.41, 0.41, m(0.85) - 0.01, m(0.85) + 0.001, rh.flat("dark", (0.15, 0.17, 0.18), 0.6))
    lid = bevel(rh.box("lid", -0.3, 0.3, -0.45, 0.45, 0.0, 0.06, white), 0.02)
    lid.location = (-0.3, 0, m(0.85))
    lid.rotation_euler.y = -1.2
    bpy.context.view_layer.update()
    lid.location = (-0.3 - 0.02, 0, m(0.85) + 0.3)
    water = rh.flat("water", (0.25, 0.3, 0.32), 0.05)
    rh.box("puddle", 0.3, 0.5, -0.3, 0.35, 0.0, 0.004, water)


def build_radio():
    """A metal garage shelf with a radio, batteries and jugs."""
    metal = rh.flat("shelf", (0.5, 0.52, 0.55), 0.4, 0.7)
    for x in (-0.18, 0.18):
        for y in (-0.42, 0.42):
            rh.box("upright", x - 0.015, x + 0.015, y - 0.015, y + 0.015, 0, m(1.6), metal)
    for z in (0.15, m(0.6), m(1.05), m(1.55)):
        rh.box("deck", -0.2, 0.2, -0.44, 0.44, z, z + 0.02, metal)
    radio = rh.flat("radio", (0.12, 0.12, 0.13), 0.4)
    z = m(1.05) + 0.02
    bevel(rh.box("radio", -0.12, 0.1, -0.3, 0.05, z, z + 0.16, radio), 0.01)
    rh.box("dial", 0.1, 0.105, -0.25, -0.1, z + 0.04, z + 0.12, rh.flat("dial", (0.8, 0.7, 0.4), 0.3))
    rod("antenna", (0, -0.25, z + 0.16), (0.02, -0.2, z + 0.45), 0.005, rh.flat("chrome", (0.8, 0.8, 0.82), 0.2, 1.0))
    jug = rh.flat("jug", (0.7, 0.8, 0.85), 0.15)
    for k, y in enumerate((-0.32, -0.08, 0.16)):
        bevel(rh.box("jug", -0.1, 0.1, y - 0.1, y + 0.1, 0.17, 0.48, jug), 0.03)
    can = rh.flat("can", (0.55, 0.12, 0.1), 0.4, 0.5)
    z = m(0.6) + 0.02
    for k in range(5):
        cyl("can", -0.05, -0.35 + k * 0.12, z, z + 0.11, 0.045, can, 12)


def build_lantern():
    """Ruth's lantern on an upturned bucket: the meeting spot."""
    bucket = rh.flat("bucket", (0.85, 0.5, 0.1), 0.5)
    cyl("bucket", 0, 0, 0, m(0.45), 0.16, bucket, 20)
    metal = rh.flat("lmetal", (0.15, 0.25, 0.2), 0.4, 0.5)
    z = m(0.45)
    cyl("lbase", 0, 0, z, z + 0.06, 0.08, metal, 16)
    glass = rh.nodes_mat("lglass")
    gm, nt, b = glass
    b.inputs["Base Color"].default_value = (1.0, 0.85, 0.5, 1)
    b.inputs["Emission Color"].default_value = (1.0, 0.75, 0.4, 1)
    b.inputs["Emission Strength"].default_value = 3.0
    cyl("lglass", 0, 0, z + 0.06, z + 0.2, 0.06, gm, 16)
    cyl("ltop", 0, 0, z + 0.2, z + 0.24, 0.075, metal, 16)
    bpy.ops.mesh.primitive_torus_add(major_radius=0.05, minor_radius=0.006, location=(0, 0, z + 0.28), rotation=(math.pi / 2, 0, 0))
    bpy.context.object.data.materials.append(metal)


# kind: (builder, turns, render w, h, anchor x, y, shadow disc radius)
KINDS = {
    "fir": (lambda: build_fir(1, 4.6), 1, 384, 384, 160, 340, 2.4),
    "fir2": (lambda: build_fir(2, 5.6), 1, 416, 448, 176, 400, 2.6),
    "maple": (lambda: build_maple(3, (0.55, 0.1, 0.03), (0.8, 0.28, 0.04), (0.88, 0.5, 0.08)), 1, 448, 448, 192, 410, 2.6),
    "maple2": (lambda: build_maple(4, (0.7, 0.42, 0.03), (0.85, 0.62, 0.08), (0.9, 0.78, 0.25)), 1, 448, 448, 192, 410, 2.6),
    "hedge": (build_hedge, 2, 256, 192, 128, 160, 1.2),
    "bush": (build_bush, 1, 256, 192, 128, 160, 1.2),
    "fence": (build_fence, 2, 256, 192, 128, 160, 1.0),
    "mailbox": (lambda: build_mailbox(0), 4, 192, 192, 96, 160, 0.9),
    "mailbox2": (lambda: build_mailbox(1), 4, 192, 192, 96, 160, 0.9),
    "bins": (build_bins, 4, 192, 192, 96, 150, 0.9),
    "hoop": (build_hoop, 4, 256, 320, 128, 280, 1.4),
    "bike": (build_bike, 4, 192, 160, 96, 120, 0.9),
    "sale": (build_sale, 4, 192, 160, 96, 120, 0.9),
    "busstop": (build_busstop, 4, 256, 256, 128, 210, 1.2),
    "pumpkin": (build_pumpkin, 4, 192, 160, 96, 120, 0.9),
    "lamp": (build_lamp, 4, 256, 384, 128, 340, 1.0),
    "crate": (build_crate, 4, 192, 192, 96, 150, 0.9),
    "table": (build_table, 4, 256, 192, 128, 140, 1.0),
    "freezer": (build_freezer, 4, 256, 192, 128, 140, 1.0),
    "radio": (build_radio, 4, 192, 256, 96, 210, 0.9),
    "lantern": (build_lantern, 4, 160, 160, 80, 120, 0.8),
}


def render_kind(kind):
    build_fn, turns, W, H, AX, AY, SH = KINDS[kind]
    scene = rh.new_scene(W, H)
    scene.cycles.samples = SAMPLES
    build_fn()
    if TIER is not None:
        import photo_mats as pm
        pm.weather_scene(int(TIER), moss_k=0.7)
    sun, cam = rh.lights_and_camera(scene, W)
    cam.data.sensor_fit = "HORIZONTAL"  # ortho_scale is the width, also for tall frames
    ground_disc(SH)
    objs = [o for o in bpy.data.objects if o.type == "MESH" and o.name != "ground"]
    for o in objs:
        o["bl"] = list(o.location)
        o["br"] = list(o.rotation_euler)
    out = []
    anchor = Vector((0, 0, 0))
    for turn in range(turns):
        rz = Euler((0, 0, -math.pi / 2 * turn))
        for o in objs:
            p = Vector(o["bl"])
            p.rotate(rz)
            o.location = p
            o.rotation_euler = (rz.to_matrix() @ Euler(o["br"]).to_matrix()).to_euler()
        el = math.radians(30)
        d = 40
        pos = anchor + Vector((math.cos(el) * d / math.sqrt(2), math.cos(el) * d / math.sqrt(2), math.sin(el) * d))
        rh.aim(cam, pos, anchor)
        rh.aim(sun, anchor + Vector((10, 4, 14)), anchor)
        cam.data.shift_x = cam.data.shift_y = 0.0
        bpy.context.view_layer.update()
        v = world_to_camera_view(scene, cam, anchor)
        cam.data.shift_x = v.x - AX / W
        cam.data.shift_y = (v.y - (1 - AY / H)) * H / W
        # Pass 1: the prop alone. Pass 2: only its shadow on the ground, which the
        # game draws under everything so it never darkens a roof behind the prop.
        g = bpy.data.objects["ground"]
        path = os.path.join(CACHE, "%s_%d.png" % (kind, turn))
        g.hide_render = True
        for o in objs:
            o.visible_camera = True
        scene.render.filepath = path
        bpy.ops.render.render(write_still=True)
        g.hide_render = False
        for o in objs:
            o.visible_camera = False
        scene.render.filepath = os.path.join(CACHE, "%s_%d_s.png" % (kind, turn))
        bpy.ops.render.render(write_still=True)
        print("rendered", path, flush=True)
        out.append(path)
    with open(os.path.join(CACHE, kind + ".json"), "w") as f:
        json.dump({"turns": turns, "anchor": [AX, AY]}, f)


def pack():
    """Crop every cached frame to its pixels and shelf-pack them 2048 wide."""
    frames = []
    for kind in KINDS:
        meta = json.load(open(os.path.join(CACHE, kind + ".json")))
        for t in range(meta["turns"]):
            im = Image.open(os.path.join(CACHE, "%s_%d.png" % (kind, t))).convert("RGBA")
            # drop near-invisible shadow fringe so the crop stays tight
            a = im.getchannel("A").point(lambda v: 255 if v > 24 else 0)
            x0, y0, x1, y1 = a.getbbox()
            x0, y0 = max(0, x0 - 1), max(0, y0 - 1)
            x1, y1 = min(im.width, x1 + 1), min(im.height, y1 + 1)
            frames.append((kind, t, im.crop((x0, y0, x1, y1)), meta["anchor"][0] - x0, meta["anchor"][1] - y0))
            # the shadow at half size (it is soft; the game draws it at 2x)
            sh = Image.open(os.path.join(CACHE, "%s_%d_s.png" % (kind, t))).convert("RGBA")
            sh = sh.resize((sh.width // 2, sh.height // 2), Image.LANCZOS)
            a = sh.getchannel("A").point(lambda v: 255 if v > 8 else 0)
            bb = a.getbbox()
            if bb:
                x0, y0, x1, y1 = bb
                frames.append((kind, "s%d" % t, sh.crop((x0, y0, x1, y1)), meta["anchor"][0] / 2 - x0, meta["anchor"][1] / 2 - y0))
    order = sorted(range(len(frames)), key=lambda i: -frames[i][2].height)
    W = 2048
    x = y = row_h = 0
    pos = {}
    for i in order:
        im = frames[i][2]
        w4, h4 = (im.width + 3) // 4 * 4 + 4, (im.height + 3) // 4 * 4 + 4
        if x + w4 > W:
            x, y, row_h = 0, y + row_h, 0
        pos[i] = (x, y)
        x += w4
        row_h = max(row_h, h4)
    H = (y + row_h + 3) // 4 * 4
    sheet = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    index = {}
    for i, (kind, t, im, ax, ay) in enumerate(frames):
        px, py = pos[i]
        sheet.paste(im, (px, py))
        e = index.setdefault(kind, {"turns": 0, "frames": [], "shadows": {}})
        if isinstance(t, str):
            e["shadows"][t[1:]] = [px, py, im.width, im.height, ax, ay]
            continue
        e["turns"] += 1
        e["frames"].append([px, py, im.width, im.height, ax, ay])
    sheet.save(SHEET, optimize=True)
    with open(INDEX, "w") as f:
        json.dump(index, f, indent=1)
    print("packed %d frames into %dx%d (%.1f MB RGBA, %.1f MB ASTC 4x4)" %
          (len(frames), W, H, W * H * 4 / 2 ** 20, W * H / 2 ** 20))


if __name__ == "__main__":
    for k in (ONLY or list(KINDS)):
        render_kind(k)
    if not os.environ.get("PROPS_NOPACK"):
        pack()
