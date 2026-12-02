#!/usr/bin/env python3
"""Render the people from 3D models into character sheets.

Same camera, sun and scale as render_houses.py, render_cars.py and
render_props.py (Cycles on the CPU, the game's 2:1 angle, 1.75 m is about
100 px on screen). People are rendered at twice that (2x) so they stay sharp
when the player zooms in; the game draws them at half scale with mipmaps.

The people are real human meshes: MakeHuman's CC0 base body, morphed per
character (age, build, face), dressed in MakeHuman clothes and hair, and posed
on its skeleton. mh.py reads those data files and mhbuild.py skins and poses
them; no MakeHuman code runs. This file adds the materials (the asset
repository ships meshes without their textures, so skin, cloth and hair are
procedural), the extras (vests, beards, caps, glasses, things in hands), the
cast, and the sheet renderer.

Sheets (assets/people/<look>.png; layered looks are <look>_body / _outfit /
_item; a look that walks and is not the hero has its walk in <look>_walk.png):
  row f   = facing, screen angle f * 45 degrees clockwise from screen right
            (0 right, 2 toward the viewer, 4 left, 6 away);
  columns = poses. Everyone but the hero: their own standing pose, then five
            more frames to a second pose (a gesture for a neighbour, the strike
            for someone you fight), played out and back by the game. The hero:
            standing, then one 11-frame walk cycle. People who move in a fight
            get the same walk with their hands kept as in the standing pose.
Cells are trimmed to the look's own bounding box. Each sheet has a normal map
(<name>_n.png) and the ground shadow as its own sheet (<look>_shadow.png), both
at half size. assets/people/people.json lists, per look, the layers and for
each animation the file, columns, cell size and foot point; game/person.gd
reads it.

Layered looks (the hero and the family) keep skin on its own sheet as grey
light that Gfx.skin_material maps onto the chosen skin ramp:
  _body   skin only (red channel = brightness);
  _outfit hair, eyes, clothes and shoes (rendered with the ground shadow,
          which pack() then lifts out), with the body as a holdout so arms in
          front of the shirt cut it;
  _item   pack and flashlight, with body and outfit as holdouts.
Lower layers are rendered whole, so the antialiased edges of an upper layer
always sit on opaque pixels and never leak.

Run: python3 -I tools/render_people.py [samples] [look ...]
     python3 -I tools/render_people.py pack                  re-pack from the cache
     python3 -I tools/render_people.py faces [look ...]      dialogue-box faces
     python3 -I tools/render_people.py lineup [look ...]     big preview strip
     python3 -I tools/render_people.py portraits [look ...]  close-ups to review
     python3 -I tools/render_people.py info [look ...]       heights and frame fit
Frames are cached in tools/.people_cache/ (not committed); a run with named
looks re-renders only those and re-packs every sheet that has a full cache.
PEOPLE_THREADS=1 and PEOPLE_RESUME=1 let several runs share the machine and
pick up where an interrupted one stopped; PEOPLE_COLS=0,1,2 (and PEOPLE_ROWS)
limit a run to those columns, so one look can be split between runs, and
PEOPLE_NOPACK=1 leaves the packing to one "pack" run at the end.
The MakeHuman checkouts are expected under $MH_ROOT (see mh.py).
"""
import json
import math
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import bpy  # noqa: E402
import numpy as np  # noqa: E402
from mathutils import Matrix, Vector  # noqa: E402
from bpy_extras.object_utils import world_to_camera_view  # noqa: E402
from PIL import Image, ImageFilter  # noqa: E402

import mh  # noqa: E402
import mhbuild as mb  # noqa: E402
import render_houses as rh  # noqa: E402

ROOT = rh.ROOT
CACHE = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".people_cache")
os.makedirs(CACHE, exist_ok=True)
OUT_DIR = os.path.join(ROOT, "assets", "people")
MODE = "sheets"
_args = sys.argv[1:]
if _args and _args[0] in ("lineup", "portraits", "faces", "pack", "info"):
    MODE = _args.pop(0)
SAMPLES = int(_args.pop(0)) if _args and _args[0].isdigit() else 48
ONLY = _args
M = 0.73                    # tile units per metre
SS = 2                      # supersample: sheet pixels per screen pixel
CELL_W, CELL_H = 320, 352   # render frame at 2x: room for a lunge or a raised arm; sheets are trimmed tighter
FOOT_X, FOOT_Y = 160, 296
ROWS = 8
WALK = 11
FIDGET = (0.0, 0.12, 0.35, 0.65, 0.88, 1.0)   # pose A to pose B, eased, one sheet column each
HEAD = float(os.environ.get("PEOPLE_HEAD", "1.08"))   # heads a touch big so faces read at game size
CHIN_UP = 9.0               # degrees every standing pose lifts the face toward the high camera
# ------------------------------------------------------------------ materials
MATS = {}


def lin(c):
    """Colours below are written as sRGB picks; Cycles wants linear."""
    return tuple(v ** 2.2 for v in c)


def mat(key, fn, *a, **k):
    if key not in MATS:
        MATS[key] = fn(key, *a, **k)
    return MATS[key]


def _tc(nt, kind="Object"):
    """Texture space: the UVs, or the rest-pose position every mesh carries as
    the "rest" attribute, so patterns stay put on the cloth while it moves."""
    if kind == "UV":
        return nt.nodes.new("ShaderNodeTexCoord").outputs["UV"]
    a = nt.nodes.new("ShaderNodeAttribute")
    a.attribute_name = "rest"
    return a.outputs["Vector"]


def _bump(nt, b, height_socket, strength, dist=0.02):
    bp = nt.nodes.new("ShaderNodeBump")
    bp.inputs["Strength"].default_value = strength
    bp.inputs["Distance"].default_value = dist
    nt.links.new(height_socket, bp.inputs["Height"])
    nt.links.new(bp.outputs[0], b.inputs["Normal"])
    return bp


def _mix(nt, fac, a, b):
    m = nt.nodes.new("ShaderNodeMix")
    m.data_type = "RGBA"
    if isinstance(fac, float):
        m.inputs["Factor"].default_value = fac
    else:
        nt.links.new(fac, m.inputs["Factor"])
    for sock, v in (("A", a), ("B", b)):
        if isinstance(v, (tuple, list)):
            m.inputs[sock].default_value = list(v) + [1]
        else:
            nt.links.new(v, m.inputs[sock])
    return m.outputs["Result"]


def _noise(nt, vec, scale, detail=4.0, rough=0.55):
    n = nt.nodes.new("ShaderNodeTexNoise")
    n.inputs["Scale"].default_value = scale
    n.inputs["Detail"].default_value = detail
    n.inputs["Roughness"].default_value = rough
    nt.links.new(vec, n.inputs["Vector"])
    return n.outputs["Fac"]


def _wrinkles(nt, b, col_sock, strength=0.35, scale=24.0):
    """Big soft folds plus fine weave: shading and a little colour drift."""
    v = _tc(nt)
    folds = _noise(nt, v, scale, 3.0, 0.5)
    fine = _noise(nt, v, 160.0, 2.0, 0.6)
    add = nt.nodes.new("ShaderNodeMath")
    add.operation = "MULTIPLY_ADD"
    add.inputs[1].default_value = 0.25
    nt.links.new(fine, add.inputs[0])
    nt.links.new(folds, add.inputs[2])
    _bump(nt, b, add.outputs[0], strength)
    shade = nt.nodes.new("ShaderNodeMapRange")
    shade.inputs["To Min"].default_value = 0.8
    shade.inputs["To Max"].default_value = 1.08
    nt.links.new(folds, shade.inputs["Value"])
    mul = nt.nodes.new("ShaderNodeMix")
    mul.data_type = "RGBA"
    mul.blend_type = "MULTIPLY"
    mul.inputs["Factor"].default_value = 1.0
    nt.links.new(col_sock, mul.inputs["A"])
    gray = nt.nodes.new("ShaderNodeCombineColor")
    for i in range(3):
        nt.links.new(shade.outputs[0], gray.inputs[i])
    nt.links.new(gray.outputs[0], mul.inputs["B"])
    nt.links.new(mul.outputs["Result"], b.inputs["Base Color"])


def cloth(name, col, rough=0.85, sheen=0.15, folds=0.35):
    col = lin(col)
    m, nt, b = rh.nodes_mat(name)
    rgb = nt.nodes.new("ShaderNodeRGB")
    rgb.outputs[0].default_value = list(col) + [1]
    _wrinkles(nt, b, rgb.outputs[0], folds)
    b.inputs["Roughness"].default_value = rough
    b.inputs["Sheen Weight"].default_value = sheen
    return m


def denim(name, col=(0.3, 0.4, 0.56), fade=(0.52, 0.6, 0.72)):
    """Twill: fine diagonal lines in UV space, worn lighter on the fronts."""
    col, fade = lin(col), lin(fade)
    m, nt, b = rh.nodes_mat(name)
    uv = _tc(nt, "UV")
    wave = nt.nodes.new("ShaderNodeTexWave")
    wave.bands_direction = "DIAGONAL"
    wave.inputs["Scale"].default_value = 90.0
    wave.inputs["Distortion"].default_value = 1.5
    nt.links.new(uv, wave.inputs["Vector"])
    wear = _noise(nt, _tc(nt), 5.0, 2.0)
    ramp = nt.nodes.new("ShaderNodeMapRange")
    ramp.inputs["From Min"].default_value = 0.45
    ramp.inputs["From Max"].default_value = 0.75
    nt.links.new(wear, ramp.inputs["Value"])
    base = _mix(nt, ramp.outputs[0], col, fade)
    tw = _mix(nt, wave.outputs["Fac"], (0.85, 0.85, 0.9), (1.0, 1.0, 1.0))
    mul = nt.nodes.new("ShaderNodeMix")
    mul.data_type = "RGBA"
    mul.blend_type = "MULTIPLY"
    mul.inputs["Factor"].default_value = 1.0
    nt.links.new(base, mul.inputs["A"])
    nt.links.new(tw, mul.inputs["B"])
    _wrinkles(nt, b, mul.outputs["Result"], 0.4)
    b.inputs["Roughness"].default_value = 0.9
    return m


def plaid(name, c1, c2, c3=(0.08, 0.08, 0.08), scale=6.0):
    """Flannel check from the UVs: two crossed band sets over a base."""
    c1, c2, c3 = lin(c1), lin(c2), lin(c3)
    m, nt, b = rh.nodes_mat(name)
    uv = _tc(nt, "UV")
    sep = nt.nodes.new("ShaderNodeSeparateXYZ")
    nt.links.new(uv, sep.inputs[0])
    bands = []
    for axis, sc in ((0, scale), (1, scale * 1.6)):
        mul = nt.nodes.new("ShaderNodeMath")
        mul.operation = "MULTIPLY"
        mul.inputs[1].default_value = sc * math.pi * 2
        nt.links.new(sep.outputs[axis], mul.inputs[0])
        s = nt.nodes.new("ShaderNodeMath")
        s.operation = "SINE"
        nt.links.new(mul.outputs[0], s.inputs[0])
        g = nt.nodes.new("ShaderNodeMath")
        g.operation = "GREATER_THAN"
        g.inputs[1].default_value = 0.35
        nt.links.new(s.outputs[0], g.inputs[0])
        bands.append(g.outputs[0])
        # thin pinstripe
        th = nt.nodes.new("ShaderNodeMath")
        th.operation = "GREATER_THAN"
        th.inputs[1].default_value = 0.97
        c = nt.nodes.new("ShaderNodeMath")
        c.operation = "COSINE"
        nt.links.new(mul.outputs[0], c.inputs[0])
        nt.links.new(c.outputs[0], th.inputs[0])
        bands.append(th.outputs[0])
    both = nt.nodes.new("ShaderNodeMath")
    both.operation = "MULTIPLY"
    nt.links.new(bands[0], both.inputs[0])
    nt.links.new(bands[2], both.inputs[1])
    one = nt.nodes.new("ShaderNodeMath")
    one.operation = "MAXIMUM"
    nt.links.new(bands[0], one.inputs[0])
    nt.links.new(bands[2], one.inputs[1])
    pin = nt.nodes.new("ShaderNodeMath")
    pin.operation = "MAXIMUM"
    nt.links.new(bands[1], pin.inputs[0])
    nt.links.new(bands[3], pin.inputs[1])
    col = _mix(nt, one.outputs[0], c1, [(a + b_) / 2 for a, b_ in zip(c1, c2)])
    col = _mix(nt, both.outputs[0], col, c2)
    col = _mix(nt, pin.outputs[0], col, lin((0.55, 0.5, 0.36)))
    hm = nt.nodes.new("ShaderNodeMath")
    hm.operation = "MULTIPLY"
    hm.inputs[1].default_value = 0.0
    nt.links.new(both.outputs[0], hm.inputs[0])
    darker = _mix(nt, hm.outputs[0], col, c3)
    _wrinkles(nt, b, darker, 0.35)
    b.inputs["Roughness"].default_value = 0.9
    b.inputs["Sheen Weight"].default_value = 0.5
    return m


def knit(name, col, rib=70.0):
    """Ribbed knit: vertical ribs in UV space plus fuzz."""
    col = lin(col)
    m, nt, b = rh.nodes_mat(name)
    uv = _tc(nt, "UV")
    wave = nt.nodes.new("ShaderNodeTexWave")
    wave.bands_direction = "X"
    wave.inputs["Scale"].default_value = rib
    wave.inputs["Distortion"].default_value = 0.5
    nt.links.new(uv, wave.inputs["Vector"])
    c = _mix(nt, wave.outputs["Fac"], [v * 0.78 for v in col], col)
    _wrinkles(nt, b, c, 0.3, 7.0)
    bp = nt.nodes.new("ShaderNodeBump")
    bp.inputs["Strength"].default_value = 0.5
    nt.links.new(wave.outputs["Fac"], bp.inputs["Height"])
    b.inputs["Roughness"].default_value = 0.95
    b.inputs["Sheen Weight"].default_value = 0.25
    return m


def leather(name, col, rough=0.45):
    col = lin(col)
    m, nt, b = rh.nodes_mat(name)
    v = _tc(nt)
    n = _noise(nt, v, 60.0, 6.0, 0.7)
    scuff = _noise(nt, v, 8.0, 3.0)
    c = _mix(nt, scuff, [x * 0.7 for x in col], [min(1, x * 1.35) for x in col])
    b_ = nt.nodes.new("ShaderNodeMix")
    nt.links.new(c, b.inputs["Base Color"])
    _bump(nt, b, n, 0.3)
    b.inputs["Roughness"].default_value = rough
    b.inputs["Coat Weight"].default_value = 0.2
    nt.nodes.remove(b_)
    return m


def hair(name, col, along="Z"):
    """Strands: stretched noise along the hair direction, anisotropic sheen."""
    col = lin(col)
    m, nt, b = rh.nodes_mat(name)
    v = _tc(nt)
    mp = nt.nodes.new("ShaderNodeMapping")
    mp.inputs["Scale"].default_value = (90, 90, 6) if along == "Z" else (6, 90, 90)
    nt.links.new(v, mp.inputs["Vector"])
    n = _noise(nt, mp.outputs[0], 3.0, 8.0, 0.7)
    c = _mix(nt, n, [x * 0.55 for x in col], [min(1, x * 1.4 + 0.02) for x in col])
    nt.links.new(c, b.inputs["Base Color"])
    _bump(nt, b, n, 0.6, 0.01)
    b.inputs["Roughness"].default_value = 0.42
    b.inputs["Anisotropic"].default_value = 0.6
    b.inputs["Coat Weight"].default_value = 0.1
    return m


def skin(name, col, sss=0.15):
    col = lin(col)
    m, nt, b = rh.nodes_mat(name)
    v = _tc(nt)
    n = _noise(nt, v, 120.0, 4.0)
    blot = _noise(nt, v, 14.0, 2.0)
    c = _mix(nt, blot, [x * 0.92 for x in col], [min(1, x * 1.06) for x in col])
    nt.links.new(c, b.inputs["Base Color"])
    _bump(nt, b, n, 0.08)
    b.inputs["Roughness"].default_value = 0.5
    b.inputs["Subsurface Weight"].default_value = sss
    b.inputs["Subsurface Radius"].default_value = (0.02, 0.008, 0.005)
    b.inputs["Subsurface Scale"].default_value = 0.05
    return m


def flat(name, col, rough=0.6, metal=0.0):
    return rh.flat(name, lin(col), rough, metal)


def emissive(name, col, strength=4.0):
    m, nt, b = rh.nodes_mat(name)
    b.inputs["Base Color"].default_value = list(col) + [1]
    b.inputs["Emission Color"].default_value = list(col) + [1]
    b.inputs["Emission Strength"].default_value = strength
    return m


def hivis(name):
    m, nt, b = rh.nodes_mat(name)
    rgb = nt.nodes.new("ShaderNodeRGB")
    rgb.outputs[0].default_value = (0.55, 0.9, 0.0, 1)
    _wrinkles(nt, b, rgb.outputs[0], 0.25)
    b.inputs["Emission Color"].default_value = (0.75, 0.95, 0.05, 1)
    b.inputs["Emission Strength"].default_value = 0.25
    b.inputs["Roughness"].default_value = 0.7
    return m


def normal_mat():
    """Camera-space normal as emitted colour, for the _n sheets."""
    m = bpy.data.materials.new("__normal")
    m.use_nodes = True
    nt = m.node_tree
    for n in list(nt.nodes):
        nt.nodes.remove(n)
    out = nt.nodes.new("ShaderNodeOutputMaterial")
    geo = nt.nodes.new("ShaderNodeNewGeometry")
    vt = nt.nodes.new("ShaderNodeVectorTransform")
    vt.vector_type = "NORMAL"
    vt.convert_from = "WORLD"
    vt.convert_to = "CAMERA"
    nt.links.new(geo.outputs["Normal"], vt.inputs[0])
    # camera space in Blender: +x right, +y up, -z forward; flip z to face us
    mul = nt.nodes.new("ShaderNodeVectorMath")
    mul.operation = "MULTIPLY_ADD"
    mul.inputs[1].default_value = (0.5, 0.5, -0.5)
    mul.inputs[2].default_value = (0.5, 0.5, 0.5)
    nt.links.new(vt.outputs[0], mul.inputs[0])
    em = nt.nodes.new("ShaderNodeEmission")
    nt.links.new(mul.outputs[0], em.inputs[0])
    nt.links.new(em.outputs[0], out.inputs[0])
    return m



# ------------------------------------------------------------------ materials for the real meshes
_IMAGES = {}


def _img(path, noncolor=False):
    key = (path, noncolor)
    im = _IMAGES.get(key)
    try:
        ok = im is not None and im.name is not None
    except ReferenceError:
        ok = False
    if not ok:
        im = bpy.data.images.load(path)
        im.alpha_mode = "NONE"
        if noncolor:
            im.colorspace_settings.name = "Non-Color"
        _IMAGES[key] = im
    return im


def _math(nt, op, a, b=None, c=None, clamp=False):
    n = nt.nodes.new("ShaderNodeMath")
    n.operation = op
    n.use_clamp = clamp
    for i, v in enumerate((a, b, c)):
        if v is None:
            continue
        if isinstance(v, (int, float)):
            n.inputs[i].default_value = v
        else:
            nt.links.new(v, n.inputs[i])
    return n.outputs[0]


def _attr(nt, name):
    a = nt.nodes.new("ShaderNodeAttribute")
    a.attribute_name = name
    return a.outputs["Fac"]


def _mask(nt, which):
    """One of MakeHuman's skin region masks (lips, ears, fingernails...) on the body UVs."""
    t = nt.nodes.new("ShaderNodeTexImage")
    t.image = _img(os.path.join(mh.MPFB, "textures", "mpfb_%s.jpg" % which), True)
    nt.links.new(_tc(nt, "UV"), t.inputs["Vector"])
    return t.outputs["Color"]


def skin_mh(name, col, age=0.0, stubble=None, gray=False, lips=None, freckles=0.0):
    """Skin on the MakeHuman body: lips, ears and nails from the region masks, soft
    mottling, pores, creases with age, and a beard shadow where the mesh says so."""
    col = lin(col)
    m, nt, b = rh.nodes_mat(name)
    v = _tc(nt)
    blot = _noise(nt, v, 11.0, 2.0)
    c = _mix(nt, blot, [x * 0.93 for x in col], [min(1, x * 1.05) for x in col])
    if gray:
        lipc = [x * 0.72 for x in col]
        earc = [x * 0.95 for x in col]
        nailc = [min(1, x * 1.1) for x in col]
    else:
        lipc = lin(lips) if lips else (col[0] * 0.85, col[1] * 0.52, col[2] * 0.52)
        earc = (min(1, col[0] * 1.06), col[1] * 0.84, col[2] * 0.8)
        nailc = (min(1, col[0] * 1.12), min(1, col[1] * 1.02), min(1, col[2] * 1.0))
    lm = _mask(nt, "lips")
    c = _mix(nt, lm, c, lipc)
    c = _mix(nt, _math(nt, "MULTIPLY", _mask(nt, "ears"), 0.55), c, earc)
    c = _mix(nt, _mask(nt, "fingernails"), c, nailc)
    if freckles and not gray:
        fr = nt.nodes.new("ShaderNodeTexVoronoi")
        fr.inputs["Scale"].default_value = 260.0
        nt.links.new(v, fr.inputs["Vector"])
        dots = _math(nt, "LESS_THAN", fr.outputs["Distance"], 0.16)
        c = _mix(nt, _math(nt, "MULTIPLY", dots, freckles), c, [x * 0.62 for x in col])
    if stubble is not None:
        sc = lin(stubble) if not gray else [x * 0.5 for x in col]
        grain = _noise(nt, v, 900.0, 2.0, 0.8)
        f = _math(nt, "MULTIPLY", _attr(nt, "beard"), _math(nt, "MULTIPLY_ADD", grain, 0.5, 0.45), clamp=True)
        c = _mix(nt, f, c, sc)
    nt.links.new(c, b.inputs["Base Color"])
    pores = _noise(nt, v, 520.0, 3.0)
    h = pores
    k = 0.035
    if age > 0.05:
        cre = nt.nodes.new("ShaderNodeTexWave")
        cre.wave_type = "BANDS"
        cre.bands_direction = "Z"
        cre.inputs["Scale"].default_value = 26.0
        cre.inputs["Distortion"].default_value = 9.0
        cre.inputs["Detail"].default_value = 3.0
        cre.inputs["Detail Scale"].default_value = 2.5
        nt.links.new(v, cre.inputs["Vector"])
        h = _math(nt, "MULTIPLY_ADD", cre.outputs["Fac"], age * 2.2, pores)
        k = 0.035 + 0.1 * age
    _bump(nt, b, h, k, 0.01)
    rough = _math(nt, "MULTIPLY_ADD", lm, -0.2, 0.52)
    nt.links.new(rough, b.inputs["Roughness"])
    b.inputs["Subsurface Weight"].default_value = 0.0 if gray else 0.22
    b.inputs["Subsurface Radius"].default_value = (0.012, 0.006, 0.004)
    b.inputs["Subsurface Scale"].default_value = 0.6
    return m


EYES = {  # hue (0.5 = as painted), saturation, value
    "brown": (0.5, 1.0, 1.0), "dark": (0.5, 0.9, 0.55), "hazel": (0.545, 0.85, 1.05),
    "green": (0.72, 0.7, 1.0), "blue": (0.06, 0.75, 1.05), "gray": (0.06, 0.3, 1.0),
}


def eye_mat(name, kind="brown"):
    m, nt, b = rh.nodes_mat(name)
    t = nt.nodes.new("ShaderNodeTexImage")
    t.image = _img(os.path.join(mh.MHMAIN, "eyes/materials/brown_eye.png"))
    hsv = nt.nodes.new("ShaderNodeHueSaturation")
    hu, sa, va = EYES[kind]
    hsv.inputs["Hue"].default_value = hu
    hsv.inputs["Saturation"].default_value = sa
    hsv.inputs["Value"].default_value = va
    nt.links.new(t.outputs["Color"], hsv.inputs["Color"])
    nt.links.new(hsv.outputs["Color"], b.inputs["Base Color"])
    b.inputs["Roughness"].default_value = 0.12
    b.inputs["Coat Weight"].default_value = 0.6
    return m


def hair_mh(name, col, gray=0.0, scale=(70.0, 3.0), rough=0.5):
    """Strands along the hair cards' UVs, with salt-and-pepper if gray > 0."""
    col = lin(col)
    m, nt, b = rh.nodes_mat(name)
    uv = _tc(nt, "UV")
    mp = nt.nodes.new("ShaderNodeMapping")
    mp.inputs["Scale"].default_value = (scale[0], scale[1], 1.0)
    nt.links.new(uv, mp.inputs["Vector"])
    n = _noise(nt, mp.outputs[0], 1.0, 6.0, 0.7)
    c = _mix(nt, n, [x * 0.5 for x in col], [min(1, x * 1.45 + 0.015) for x in col])
    if gray > 0:
        mp2 = nt.nodes.new("ShaderNodeMapping")
        mp2.inputs["Scale"].default_value = (scale[0] * 1.7, scale[1] * 0.6, 1.0)
        nt.links.new(uv, mp2.inputs["Vector"])
        g = _noise(nt, mp2.outputs[0], 1.0, 3.0, 0.8)
        sel = _math(nt, "GREATER_THAN", g, 0.75 - 0.5 * gray)
        c = _mix(nt, _math(nt, "MULTIPLY", sel, min(1.0, gray * 1.2 + 0.3)), c, lin((0.8, 0.8, 0.78)))
    nt.links.new(c, b.inputs["Base Color"])
    _bump(nt, b, n, 0.55, 0.008)
    b.inputs["Roughness"].default_value = rough
    b.inputs["Anisotropic"].default_value = 0.5
    return m


def fuzz(name, col, gray=0.0):
    """Short hair grown from the skin itself (beards, buzz cuts): fine grain in rest space."""
    col = lin(col)
    m, nt, b = rh.nodes_mat(name)
    v = _tc(nt)
    mp = nt.nodes.new("ShaderNodeMapping")
    mp.inputs["Scale"].default_value = (1.0, 1.0, 0.16)       # strands run down the face
    nt.links.new(v, mp.inputs["Vector"])
    n = _noise(nt, mp.outputs[0], 520.0, 3.0, 0.8)
    c = _mix(nt, n, [x * 0.55 for x in col], [min(1, x * 1.5 + 0.02) for x in col])
    if gray > 0:
        g = _noise(nt, mp.outputs[0], 260.0, 2.0, 0.8)
        sel = _math(nt, "GREATER_THAN", g, 0.75 - 0.5 * gray)
        c = _mix(nt, _math(nt, "MULTIPLY", sel, min(1.0, gray * 1.2 + 0.3)), c, lin((0.82, 0.82, 0.8)))
    nt.links.new(c, b.inputs["Base Color"])
    _bump(nt, b, n, 0.8, 0.005)
    b.inputs["Roughness"].default_value = 0.75
    b.inputs["Sheen Weight"].default_value = 0.4 * min(1.0, max(col) * 4.0)     # no grey bloom on black hair
    return m


def faded(m):
    """A copy of a hair material that thins to nothing at the edge of the shell it is on (the
    mesh's "hairw" attribute, 0 at the edge to 1 inside), in strand-shaped wisps: a hairline,
    not polygon teeth."""
    key = m.name + "__fade"
    if key not in MATS:
        f = m.copy()
        f.name = key
        nt = f.node_tree
        out = next(n for n in nt.nodes if n.type == "OUTPUT_MATERIAL")
        src = out.inputs["Surface"].links[0].from_socket
        mp = nt.nodes.new("ShaderNodeMapping")
        mp.inputs["Scale"].default_value = (1.0, 1.0, 0.2)
        nt.links.new(_tc(nt), mp.inputs["Vector"])
        n = _noise(nt, mp.outputs[0], 420.0, 2.0, 0.7)
        w = _attr(nt, "hairw")
        a = _math(nt, "ADD", _math(nt, "MULTIPLY", w, _math(nt, "MULTIPLY_ADD", n, 2.4, 0.1)),
                  _math(nt, "MULTIPLY_ADD", w, 4.0, -3.0, clamp=True), clamp=True)      # solid well inside
        mix = nt.nodes.new("ShaderNodeMixShader")
        nt.links.new(a, mix.inputs["Fac"])
        nt.links.new(nt.nodes.new("ShaderNodeBsdfTransparent").outputs[0], mix.inputs[1])
        nt.links.new(src, mix.inputs[2])
        nt.links.new(mix.outputs[0], out.inputs["Surface"])
        MATS[key] = f
    return MATS[key]


def curls(name, col):
    """Tight curls (an afro): clumped grain in rest space, deep bump."""
    col = lin(col)
    m, nt, b = rh.nodes_mat(name)
    n = _noise(nt, _tc(nt), 210.0, 3.0, 0.7)
    nt.links.new(_mix(nt, n, [x * 0.5 for x in col], [min(1, x * 1.6 + 0.012) for x in col]), b.inputs["Base Color"])
    _bump(nt, b, n, 1.0, 0.012)
    b.inputs["Roughness"].default_value = 0.8
    return m


def puffer(name, col, band=0.07):
    """Quilted down: soft horizontal rolls."""
    col = lin(col)
    m, nt, b = rh.nodes_mat(name)
    v = _tc(nt)
    sep = nt.nodes.new("ShaderNodeSeparateXYZ")
    nt.links.new(v, sep.inputs[0])
    ph = _math(nt, "MULTIPLY", sep.outputs["Z"], 2 * math.pi / band)
    roll = _math(nt, "ABSOLUTE", _math(nt, "SINE", ph))
    wr = _noise(nt, v, 30.0, 3.0)
    hgt = _math(nt, "MULTIPLY_ADD", wr, 0.25, roll)
    shade = _math(nt, "MULTIPLY_ADD", roll, 0.35, 0.68)
    cc = nt.nodes.new("ShaderNodeCombineColor")
    for i in range(3):
        nt.links.new(_math(nt, "MULTIPLY", shade, col[i]), cc.inputs[i])
    nt.links.new(cc.outputs[0], b.inputs["Base Color"])
    _bump(nt, b, hgt, 0.9, 0.02)
    b.inputs["Roughness"].default_value = 0.5
    b.inputs["Sheen Weight"].default_value = 0.3
    return m


def hivis_vest(name, z0, z1):
    """Lime mesh vest with two grey reflective hoops between rest heights z0 and z1."""
    m, nt, b = rh.nodes_mat(name)
    v = _tc(nt)
    sep = nt.nodes.new("ShaderNodeSeparateXYZ")
    nt.links.new(v, sep.inputs[0])
    bands = None
    for zc in (z0 + (z1 - z0) * 0.28, z0 + (z1 - z0) * 0.55):
        d = _math(nt, "ABSOLUTE", _math(nt, "SUBTRACT", sep.outputs["Z"], zc))
        s = _math(nt, "LESS_THAN", d, 0.022)
        bands = s if bands is None else _math(nt, "MAXIMUM", bands, s)
    c = _mix(nt, bands, (0.5, 0.85, 0.0), (0.62, 0.62, 0.62))
    wr = _noise(nt, v, 25.0, 3.0)
    _bump(nt, b, wr, 0.3)
    nt.links.new(c, b.inputs["Base Color"])
    em = _mix(nt, bands, (0.7, 0.95, 0.05), (0.0, 0.0, 0.0))
    nt.links.new(em, b.inputs["Emission Color"])
    b.inputs["Emission Strength"].default_value = 0.22
    rg = _math(nt, "MULTIPLY_ADD", bands, -0.45, 0.75)
    nt.links.new(rg, b.inputs["Roughness"])
    nt.links.new(_math(nt, "MULTIPLY", bands, 0.7), b.inputs["Metallic"])
    return m


def glass_mat(name):
    """Spectacle lenses: nearly clear with a faint sheen, so the eyes stay visible behind them."""
    m, nt, b = rh.nodes_mat(name)
    out = [n for n in nt.nodes if n.type == "OUTPUT_MATERIAL"][0]
    tr = nt.nodes.new("ShaderNodeBsdfTransparent")
    gl = nt.nodes.new("ShaderNodeBsdfGlossy")
    gl.inputs["Roughness"].default_value = 0.08
    gl.inputs["Color"].default_value = (0.9, 0.95, 1.0, 1)
    mx = nt.nodes.new("ShaderNodeMixShader")
    mx.inputs[0].default_value = 0.1
    nt.links.new(tr.outputs[0], mx.inputs[1])
    nt.links.new(gl.outputs[0], mx.inputs[2])
    nt.links.new(mx.outputs[0], out.inputs["Surface"])
    return m


# ------------------------------------------------------------------ small rigid shapes (hats, glasses, things in hands)
def V(p):
    return Vector((float(p[0]), float(p[1]), float(p[2])))


def _obj(name, verts, faces, uvs, mtl, subsurf=1, smooth=True):
    me = bpy.data.meshes.new(name)
    me.from_pydata([tuple(v) for v in verts], [], faces)
    if uvs is not None:
        ul = me.uv_layers.new()
        k = 0
        for f in faces:
            for vi in f:
                ul.data[k].uv = uvs[vi]
                k += 1
    if smooth:
        me.shade_smooth()
    at = me.attributes.new("rest", "FLOAT_VECTOR", "POINT")
    at.data.foreach_set("vector", np.asarray([tuple(v) for v in verts], np.float32).ravel())
    me.materials.append(mtl)
    o = bpy.data.objects.new(name, me)
    bpy.context.collection.objects.link(o)
    if subsurf:
        mod = o.modifiers.new("ss", "SUBSURF")
        mod.levels = subsurf
        mod.render_levels = subsurf
    return o


def frame_for(d, ref):
    """Orthonormal (a, b) across direction d; a leans toward ref."""
    d = d.normalized()
    a = ref - d * ref.dot(d)
    if a.length < 1e-4:
        a = Vector((0, 1, 0)) - d * d.y
        if a.length < 1e-4:
            a = Vector((1, 0, 0))
    a.normalize()
    return a, d.cross(a)


def sweep(name, rings, mtl, seg=16, caps=(True, True), subsurf=1):
    """rings: [(centre, a_axis, b_axis, ra, rb)], a tube through ellipses. UV: u around, v along (m)."""
    verts, uvs, faces = [], [], []
    vlen = 0.0
    prev = None
    for c, a, b, ra, rb in rings:
        if prev is not None:
            vlen += (c - prev).length
        prev = c
        for j in range(seg):
            t = 2 * math.pi * j / seg
            verts.append(c + a * (math.cos(t) * ra) + b * (math.sin(t) * rb))
            uvs.append((j / seg, vlen))
    n = len(rings)
    for i in range(n - 1):
        for j in range(seg):
            j2 = (j + 1) % seg
            faces.append((i * seg + j, i * seg + j2, (i + 1) * seg + j2, (i + 1) * seg + j))
    for end, idx in ((0, 0), (1, n - 1)):
        if not caps[end]:
            continue
        c, a, b, ra, rb = rings[idx]
        other = rings[1][0] if idx == 0 else rings[-2][0]
        d = (c - other).normalized()
        tip = c + d * min(ra, rb) * 0.4
        verts.append(tip)
        uvs.append((0.5, vlen if idx else 0))
        ti = len(verts) - 1
        for j in range(seg):
            j2 = (j + 1) % seg
            faces.append((idx * seg + j2, idx * seg + j, ti) if idx == 0 else (idx * seg + j, idx * seg + j2, ti))
    return _obj(name, verts, faces, uvs, mtl, subsurf)


def tube(name, pts, r, mtl, seg=8, subsurf=1, ref=(0, 0, 1)):
    """A round tube through points (radius r, or one radius per point)."""
    pts = [V(p) for p in pts]
    rs = r if isinstance(r, (list, tuple)) else [r] * len(pts)
    rings = []
    a = None
    for i, p in enumerate(pts):
        d = (pts[min(i + 1, len(pts) - 1)] - pts[max(i - 1, 0)])
        if a is None:
            a, bb = frame_for(d, V(ref))
        else:
            a, bb = frame_for(d, a)
        rings.append((p, a, bb, rs[i], rs[i]))
    return sweep(name, rings, mtl, seg, subsurf=subsurf)


def ellipsoid(name, c, rx, ry, rz, mtl, rot=None, keep=None, seg=20, rings=12, subsurf=1):
    """Lat-long ellipsoid; keep(x, y, z) on the unit sphere drops faces whose centre fails."""
    rot = rot or Matrix.Identity(3)
    c = V(c)
    verts, uvs, faces, unit = [], [], [], []
    for i in range(rings + 1):
        th = math.pi * i / rings
        for j in range(seg + 1):
            ph = 2 * math.pi * j / seg
            u = Vector((math.sin(th) * math.cos(ph), math.sin(th) * math.sin(ph), math.cos(th)))
            unit.append(u)
            verts.append(c + rot @ Vector((u.x * rx, u.y * ry, u.z * rz)))
            uvs.append((j / seg, 1 - i / rings))
    for i in range(rings):
        for j in range(seg):
            q = (i * (seg + 1) + j, i * (seg + 1) + j + 1, (i + 1) * (seg + 1) + j + 1, (i + 1) * (seg + 1) + j)
            if keep is not None:
                cu = sum((unit[k] for k in q), Vector()) / 4
                if not keep(cu.x, cu.y, cu.z):
                    continue
            faces.append(q)
    used = sorted({k for f in faces for k in f})
    remap = {k: i for i, k in enumerate(used)}
    return _obj(name, [verts[k] for k in used], [tuple(remap[k] for k in f) for f in faces],
                [uvs[k] for k in used], mtl, subsurf)


def box(name, c, sx, sy, sz, mtl, rot=None, subsurf=1, bevel=0.35):
    """Box of half sizes sx, sy, sz, rounded a little."""
    rot = rot or Matrix.Identity(3)
    c = V(c)
    vs = [c + rot @ Vector((x * sx, y * sy, z * sz)) for x in (-1, 1) for y in (-1, 1) for z in (-1, 1)]
    fs = [(0, 1, 3, 2), (4, 6, 7, 5), (0, 4, 5, 1), (2, 3, 7, 6), (0, 2, 6, 4), (1, 5, 7, 3)]
    uv = [((i & 4) / 4 * 0.5 + (i & 1) * 0.5, (i & 2) / 2) for i in range(8)]
    o = _obj(name, vs, fs, uv, mtl, subsurf, smooth=subsurf > 0)
    if subsurf:
        o.modifiers["ss"].levels = o.modifiers["ss"].render_levels = 2
        bev = o.modifiers.new("bev", "BEVEL")
        bev.width = min(sx, sy, sz) * bevel
        bev.segments = 2
        o.modifiers.move(1, 0)
    return o


def ring(name, c, a, b, ra, rb, r, mtl, seg=20, tseg=6):
    """A torus around centre c in the plane of axes a, b (an elliptical glasses rim)."""
    c, a, b = V(c), V(a).normalized(), V(b).normalized()
    n = a.cross(b)
    verts, faces = [], []
    for i in range(seg):
        t = 2 * math.pi * i / seg
        p = c + a * (math.cos(t) * ra) + b * (math.sin(t) * rb)
        out = (a * (math.cos(t) * rb) + b * (math.sin(t) * ra)).normalized()
        for j in range(tseg):
            u = 2 * math.pi * j / tseg
            verts.append(p + out * (math.cos(u) * r) + n * (math.sin(u) * r))
    for i in range(seg):
        for j in range(tseg):
            i2, j2 = (i + 1) % seg, (j + 1) % tseg
            faces.append((i * tseg + j, i2 * tseg + j, i2 * tseg + j2, i * tseg + j2))
    return _obj(name, verts, faces, None, mtl, 0)


def rot_to(d, up=(0, 0, 1)):
    """Matrix whose z axis points along d (for laying a box or ellipsoid along a direction)."""
    z = V(d).normalized()
    x, y = frame_for(z, V(up))
    return Matrix((x, y, z)).transposed()


# ------------------------------------------------------------------ building a person
A = mh.ASSETS
ROOT_OBJ = None

# connected pieces of each MakeHuman outfit, biggest first (see mhbuild.split_components)
SUITS = {
    "female_casualsuit01": {"top": [0], "pants": [1]},                 # tee, jeans
    "female_casualsuit02": {"shorts": [0], "top": [1], "trim": [2]},   # tee, shorts
    "female_elegantsuit01": {"top": [0], "skirt": [1]},                # long-sleeved blouse, skirt
    "female_sportsuit01": {"top": [0], "pants": [1]},                  # crop top, leggings
    "male_casualsuit02": {"top": [0], "pants": [1]},                   # long-sleeved tee, jeans
    "male_casualsuit03": {"top": [0], "pants": [1]},                   # collared shirt, jeans
    "male_casualsuit04": {"pants": [0], "top": [1]},                   # tee, jeans
    "male_casualsuit05": {"jacket": [0], "pants": [1], "top": [2], "collar": [3]},
    "male_casualsuit06": {"top": [0], "pants": [1]},                   # loose tee, jeans
    "male_elegantsuit01": {"jacket": [0], "pants": [1]},               # suit
    "male_worksuit01": {"overalls": [0], "top": [1], "buttons": [2, 3, 4, 5]},
}


def LR(pattern, v):
    """Both sides of a left/right target: LR('cheek/{}-cheek-volume-incr', 0.5)."""
    return {pattern.format("l"): v, pattern.format("r"): v}


def person(name, macro, details=None, expr=None, scale=1.0):
    d = {}
    for k, v in (details or {}).items():
        d[k] = v
    for k, v in (expr or {}).items():
        d["expression/units/caucasian/" + k] = v
    h = mb.Human(macro, d, name)
    h.root.parent = ROOT_OBJ
    h.root.rotation_euler = (0, 0, math.pi / 2)      # MakeHuman faces -Y; the sheets want +X at angle 0
    h.root.scale = (scale, scale, scale)
    h.bone_scale[mb.rig().index["head"]] = HEAD
    h.lm = landmarks(h)
    return h


_MASKV = {}


def mask_verts(which):
    """Base-mesh vertex indices inside one of the skin region masks."""
    if which not in _MASKV:
        b = mh.base()
        vuv = np.full((len(b.verts), 2), -1.0)
        for fi in b.groups["body"]:
            for v, t in zip(b.faces[fi], b.face_uvs[fi]):
                vuv[v] = b.uvs[t]
        im = np.asarray(Image.open(os.path.join(mh.MPFB, "textures", "mpfb_%s.jpg" % which)).convert("L"), np.float32) / 255
        H, W = im.shape
        ok = vuv[:, 0] >= 0
        x = np.clip((vuv[:, 0] * W).astype(int), 0, W - 1)
        y = np.clip(((1 - vuv[:, 1]) * H).astype(int), 0, H - 1)
        _MASKV[which] = np.nonzero((im[y, x] > 0.5) & ok)[0]
    return _MASKV[which]


def landmarks(h):
    """Where things are on this person's head at rest (metres, character space)."""
    vb = mh.to_blender(h.hv)
    ix = mb.rig().index
    lips, ears, face, lids = (vb[mask_verts(k)] for k in ("lips", "ears", "face", "eyelids"))
    L = {"mouth": lips.mean(0), "mouth_w": float(lips[:, 0].max()),
         "chin": face[np.argmin(face[:, 2])], "nose": face[np.argmin(face[:, 1])]}
    for s, sg in (("L", 1), ("R", -1)):
        e = ears[ears[:, 0] * sg > 0]
        L["ear" + s] = e.mean(0)
        L["ear_top" + s] = e[np.argmax(e[:, 2])]
        L["ear_lobe" + s] = e[np.argmin(e[:, 2])]
        L["lid" + s] = lids[lids[:, 0] * sg > 0].mean(0)
        L["eye" + s] = h.h0[ix["eye." + s]]
    body = vb[mb.Human.body_verts()]
    L["crown"] = body[np.argmax(body[:, 2])]
    bv = mb.Human.body_verts()
    hv = vb[bv][mb.rig().weights[bv, ix["head"]] > 0.5]
    L["back"] = float(hv[:, 1].max())
    L["brow"] = float(L["lidL"][2] + 0.016)
    L["skull"] = np.array((0.0, (hv[:, 1].min() + hv[:, 1].max()) / 2 + 0.01, L["earL"][2] + 0.035))
    return L


def near_ears(h, vb, r=0.016):
    """1 on and right around the ears, fading to 0 by r metres away."""
    ears = vb[mask_verts("ears")]
    out = np.zeros(len(vb))
    cand = np.nonzero((vb[:, 2] > ears[:, 2].min() - r) & (vb[:, 2] < ears[:, 2].max() + r) & (np.abs(vb[:, 0]) > 0.03))[0]
    for s0 in range(0, len(cand), 1024):
        idx = cand[s0:s0 + 1024]
        d = np.sqrt(((vb[idx, None, :] - ears[None, :, :]) ** 2).sum(-1)).min(1)
        out[idx] = 1 - smooth(d / r)
    return out


def smooth(x):
    x = np.clip(x, 0.0, 1.0)
    return x * x * (3 - 2 * x)


def field_beard(h, style="full"):
    """Per-vertex 0..1 over the whole base mesh: where this person's beard grows."""
    L = h.lm
    vb = mh.to_blender(h.hv)
    x, y, z = np.abs(vb[:, 0]), vb[:, 1], vb[:, 2]
    m, ch = L["mouth"], L["chin"]
    ear_y = L["earL"][1]
    lobe_z = L["ear_lobeL"][2]
    t = np.clip((y - m[1]) / (ear_y - m[1]), 0, 1)
    top = (m[2] + 0.002) * (1 - t) + (lobe_z + 0.022) * t
    jaw = smooth((top - z) / 0.012) * smooth((z - (ch[2] - 0.045)) / 0.03) * (y < ear_y + 0.004) * (x < L["earL"][0] + 0.004)
    # keep the beard off the neck's sides and back: only skin near the jaw line
    under = smooth(((ch[2] + 0.004) - z) / 0.01)
    jaw = jaw * (1 - under * smooth((y - (m[1] + 0.055)) / 0.03))
    jaw = jaw * smooth((ear_y - 0.014 - y) / 0.012)
    nose_base = m[2] + (L["nose"][2] - m[2]) * 0.8
    mo = (smooth((z - (m[2] + 0.002)) / 0.004) * smooth((nose_base - z) / 0.005)
          * smooth((L["mouth_w"] * 1.7 - x) / 0.01) * (y < m[1] + 0.03))
    if style == "moustache":
        w = mo
    elif style == "goatee":
        w = np.maximum(jaw * smooth((L["mouth_w"] * 1.5 - x) / 0.01), mo)
    elif style == "jaw":
        w = jaw
    else:
        w = np.maximum(jaw, mo)
    ix = mb.rig().index
    hw = mb.rig().weights[:, ix["head"]] + mb.rig().weights[:, ix["jaw"]]
    for k in ("neck03", "neck02"):
        hw = hw + mb.rig().weights[:, ix[k]] * 0.6
    w = w * smooth(hw / 0.5) * (1 - near_ears(h, vb))
    w[mask_verts("lips")] = 0
    w[mask_verts("inside-mouth")] = 0
    return w


def field_scalp(h, front=38.0, side=6.0, back=-32.0, bald=None, soft=7.0):
    """Per-vertex 0..1 over the base mesh: the scalp inside a hairline.

    front / side / back are the hairline's elevation (degrees above the ears' level) at
    the forehead, the temples and the nape; bald=(elevation) clears a crown patch."""
    L = h.lm
    vb = mh.to_blender(h.hv)
    c = L["skull"] - np.array((0, 0, 0.035))
    d = vb - c
    hor = np.hypot(d[:, 0], d[:, 1]) + 1e-9
    el = np.degrees(np.arctan2(d[:, 2], hor))
    hy = -d[:, 1] / hor
    thr = np.where(hy >= 0, side + (front - side) * np.abs(hy) ** 1.6, side + (back - side) * np.abs(hy) ** 1.3)
    w = smooth((el - thr) / soft)
    if bald is not None:
        w = w * (1 - smooth((el - bald) / soft))
    ix = mb.rig().index
    w = w * (mb.rig().weights[:, ix["head"]] > 0.5)
    return w * (1 - near_ears(h, vb))


def finish_body(h, skin, layer="body", beard=None, stubble=None, scalp=None):
    """Create the body mesh once every garment is on.

    beard = (style, length m, material): a shell of fuzz grown out of the jaw.
    stubble = style: only a shadow in the skin material (which must be made with stubble=).
    scalp = (field, length m, material): close-cropped hair grown out of the head."""
    body = h.add_body(layer)
    body.slots = [skin]
    bi = body.base_index
    if stubble or beard:
        body.attrs["beard"] = field_beard(h, stubble or beard[0])[bi] * (1.0 if stubble else 0.6)
    else:
        body.attrs["beard"] = np.zeros(len(bi))
    for nm, spec in (("beard", beard), ("scalp", scalp)):
        if not spec:
            continue
        w = (field_beard(h, spec[0]) if nm == "beard" else spec[0])[bi]
        length = spec[1]
        if len(spec) > 3:       # a grown-out shape (an afro): uneven length, fixed in rest space
            length = length + spec[3] * lumps(body.v0)
        # full length and solid in the middle, down to nothing over the last two rings of
        # faces, so the border melts into the skin wherever the field cuts off sharply too
        keep = w > 0.3
        fade = smooth(np.clip(edge_rings(body.faces, keep) / 2.0, 0, 1)) * smooth((w - 0.3) / 0.45)
        body.attrs["hairw"] = fade
        sh = body.shell(nm, keep=keep, offset=np.maximum(0.0008, length * fade), layer="outfit")
        del body.attrs["hairw"]
        sh.slots = [faded(spec[2])]
        if len(spec) > 3:
            sh.subsurf = 2
        h.parts[nm] = sh
    return body


def edge_rings(faces, keep):
    """Per vertex: how many edges in from the border of the faces whose vertices all pass keep."""
    cnt, adj = {}, {}
    for f in faces:
        if all(keep[v] for v in f):
            for a, b in zip(f, tuple(f[1:]) + tuple(f[:1])):
                e = (min(a, b), max(a, b))
                cnt[e] = cnt.get(e, 0) + 1
    d = np.full(len(keep), 99.0)
    for (a, b), c in cnt.items():
        adj.setdefault(a, []).append(b)
        adj.setdefault(b, []).append(a)
        if c == 1:
            d[a] = d[b] = 0.0
    front = [i for i in adj if d[i] == 0.0]
    while front:
        nxt = []
        for a in front:
            for b in adj[a]:
                if d[b] > d[a] + 1:
                    d[b] = d[a] + 1
                    nxt.append(b)
        front = nxt
    return d


def lumps(p, size=0.021, seed=7):
    """Smooth -1..1 unevenness over rest positions (a few crossed waves), for hair that is not a helmet."""
    rng = np.random.default_rng(seed)
    out = np.zeros(len(p))
    for k in range(7):
        d = rng.normal(size=3)
        d /= np.linalg.norm(d)
        out += np.sin(p @ d * (2 * math.pi / (size * rng.uniform(0.7, 1.5))) + rng.uniform(0, 6.28))
    return np.clip(out / 2.6, -1.0, 1.0)


def clumps(h, name, material, field, length=0.032, r=0.013, density=0.5, layer="outfit", seed=3):
    """Hair as clumps: balls of it over the skin wherever field says, tapering out at the
    edge. Tight curls, or a bushy beard (the MakeHuman afro is cards that need its alpha
    texture, and a plain shell has a ragged polygon edge). Something under them hides the
    skin: a scalp shell from finish_body, or the beard shadow in the skin."""
    b = mh.base()
    vb = mh.to_blender(h.hv)
    ok = field > 0.3
    faces = [b.faces[fi] for fi in b.groups["body"] if all(ok[v] for v in b.faces[fi])]
    used = np.array(sorted({v for f in faces for v in f}))
    remap = {int(v): i for i, v in enumerate(used)}
    v0 = vb[used]
    nrm = mb._vertex_normals(v0, [tuple(remap[v] for v in f) for f in faces])
    rng = np.random.default_rng(seed)
    seg, rings = 7, 5
    unit = np.array([(math.sin(math.pi * i / rings) * math.cos(2 * math.pi * j / seg),
                      math.sin(math.pi * i / rings) * math.sin(2 * math.pi * j / seg),
                      math.cos(math.pi * i / rings)) for i in range(rings + 1) for j in range(seg)])
    quads = [(i * seg + j, i * seg + (j + 1) % seg, (i + 1) * seg + (j + 1) % seg, (i + 1) * seg + j)
             for i in range(rings) for j in range(seg)]
    verts, fcs = [], []
    for k, vi in enumerate(used):
        t = float(smooth((field[vi] - 0.3) / 0.45))
        if t < 0.3 or rng.uniform() > density + 0.3 * (1 - t):      # thicker along the edge, where they are small
            continue
        rr = r * (0.45 + 0.55 * t) * rng.uniform(0.75, 1.25)
        c = v0[k] + nrm[k] * max(0.0, length * t - rr * 0.75 + rng.uniform(-0.3, 0.3) * r * t) + rng.normal(size=3) * r * 0.15
        base = len(verts)
        verts.extend(unit * rr * rng.uniform(0.85, 1.15, 3) + c)
        fcs.extend(tuple(base + q for q in f) for f in quads)
    o = _obj(name, verts, fcs, None, material, subsurf=1)
    h.attach(o, "head", layer)
    return o


def moustache(h, material, width=1.25, thick=0.0075, droop=16.0, layer="outfit"):
    """Two combed halves under the nose (a shell of fuzz is too ragged for something this small)."""
    L = h.lm
    vb = mh.to_blender(h.hv)[mask_verts("face")]
    m = L["mouth"]
    z = m[2] + (L["nose"][2] - m[2]) * 0.45
    hw = L["mouth_w"] * width
    for sg in (1, -1):
        pts = []
        for t in (0.0, 0.5, 1.0):
            x = sg * hw * t
            zz = z - t * t * hw * math.tan(math.radians(droop))
            sel = (np.abs(vb[:, 0] - x) < 0.007) & (np.abs(vb[:, 2] - zz) < 0.007)
            y = float(vb[sel][:, 1].min()) if sel.any() else float(m[1])
            pts.append((x, y - 0.0015, zz))
        h.attach(tube("tache%d" % sg, pts, [thick, thick * 0.9, thick * 0.4], material, seg=8), "head", layer)


def add_face(h, eyes="brown", brows=("eyebrow001", (0.12, 0.08, 0.05)), lashes=True, layer="outfit"):
    e = h.wear(os.path.join(mh.MHMAIN, "eyes/low-poly/low-poly.mhclo"), "eyes", layer, hide_body=False)
    e.slots = [mat("eye_" + eyes, eye_mat, eyes)]
    e.ground = False
    if brows:
        b = h.wear(os.path.join(A, "eyebrows", brows[0], brows[0] + ".mhclo"), "brows", layer, hide_body=False)
        b.slots = [mat("brow_%.2f_%.2f_%.2f" % tuple(brows[1]), flat, brows[1], 0.75)]
        b.ground = False
    if lashes:
        la = h.wear(os.path.join(A, "eyelashes/eyelashes01/eyelashes01.mhclo"), "lashes", layer, hide_body=False)
        cs = mb.split_components(la)
        # keep the upper lash rows only (the two higher pieces)
        cs.sort(key=lambda c: -c["centre"][2])
        la.restrict([fi for c in cs[:2] for fi in c["faces"]])
        la.slots = [mat("lash", flat, (0.03, 0.025, 0.02), 0.8)]
        la.ground = False


def add_hair(h, style, material, layer="outfit", keep=None):
    p = h.wear(os.path.join(A, "hair", style, style + ".mhclo"), "hair", layer, hide_body=False)
    p.slots = [material]
    p.ground = False
    if keep is not None:
        p.restrict([i for i, f in enumerate(p.faces) if all(keep(p.v0[v]) for v in f)])
    return p


def wear_suit(h, suit, mats, layer="outfit", inflate=0.0, name=None):
    """Put on the named pieces of a MakeHuman outfit: mats = {piece: material}."""
    p = h.wear(os.path.join(A, "clothes", suit, suit + ".mhclo"), name or suit, layer, hide_body=False, inflate=inflate)
    comps = mb.split_components(p)
    slots, faces, fslot = [], [], []
    piece = np.full(len(p.v0), -1)
    for pc, idxs in SUITS[suit].items():
        if pc not in mats:
            continue
        slots.append(mats[pc])
        for ci in idxs:
            if ci < len(comps):
                faces.extend(comps[ci]["faces"])
                fslot.extend([len(slots) - 1] * len(comps[ci]["faces"]))
                piece[comps[ci]["verts"]] = len(slots) - 1
    # hide only the skin under the pieces actually worn: each hidden body vertex
    # belongs to the garment vertex nearest to it
    dele = np.array(sorted(p.mhclo.delete), np.int64)
    if len(dele):
        bp = mh.to_blender(h.hv[dele])
        near = np.empty(len(dele), np.int64)
        for s in range(0, len(dele), 512):
            d = ((bp[s:s + 512, None, :] - p.v0[None, :, :]) ** 2).sum(-1)
            near[s:s + 512] = d.argmin(1)
        hide = piece[near] >= 0
        ix = mb.rig().index
        nk = h.h0[ix["neck01"]]
        hide &= ~((bp[:, 2] > nk[2] - 0.085) & (np.abs(bp[:, 0]) < 0.07) & (bp[:, 1] < nk[1] + 0.01))
        h.deleted |= {int(v) for v in dele[hide]}
    used = p.restrict(faces, fslot)
    p.slots = slots
    p.piece = piece[used]
    p.piece_names = [pc for pc in SUITS[suit] if pc in mats]
    return p


def piece_mask(p, name):
    """Boolean per vertex: does it belong to that piece of a suit part."""
    return p.piece == p.piece_names.index(name)


def add_shoes(h, kind, upper, sock=None, layer="outfit"):
    """Shoes; the small ankle pieces (socks) are kept only if sock is given, since they
    poke through long trousers."""
    p = h.wear(os.path.join(A, "clothes", kind, kind + ".mhclo"), "shoes", layer)
    cs = mb.split_components(p)
    faces, fs = [], []
    for c in cs:
        small = c["n"] < 400
        if small and sock is None:
            continue
        faces.extend(c["faces"])
        fs.extend([1 if small else 0] * len(c["faces"]))
    p.restrict(faces, fs)
    p.slots = [upper, sock or upper]
    return p


def arm_weight(w):
    """How much a vertex follows the arms (from its skin weights)."""
    ix = mb.rig().index
    tot = 0.0
    for s in ("L", "R"):
        for b in ("upperarm01", "upperarm02", "lowerarm01", "lowerarm02", "wrist"):
            tot = tot + w[ix[b + "." + s]]
    return tot


def vest_over(h, src, name, material, offset=0.014, piece=None, open_front=0.0, hem=None, top=None, sleeves=False,
              layer=None, solid=0.0, front_only=None, half=None, armhole=None):
    """A second layer cut from a garment already on: its torso (and sleeves if asked)
    pushed out along the normals, so it can never dip under the shirt it covers.
    open_front (half width), hem and top (heights) cut it; faces crossing a cut are
    trimmed to the line so edges come out straight."""
    v = src.v0
    pm = piece_mask(src, piece) if piece else np.ones(len(v), bool)
    ok = pm.copy()
    aw = np.array([arm_weight(w) for w in src.w])
    cut_arm = np.zeros(len(v), bool)
    if armhole:
        # a clean armhole: everything past a plane at the shoulder joint goes
        xs = abs(h.h0[mb.rig().index["upperarm01.L"]][0]) + (0.0 if armhole is True else armhole)
        cut_arm = (np.abs(v[:, 0]) > xs) & (aw > 0.2)
    elif not sleeves:
        ok &= aw < 0.42
    if front_only is not None:       # an apron: only what faces forward of this y
        ok &= v[:, 1] < front_only
    if half is not None:             # and no wider than this
        ok &= np.abs(v[:, 0]) < half
    front = v[:, 1] < h.h0[mb.rig().index["spine02"]][1]
    cut_x = (np.abs(v[:, 0]) < open_front) & front if open_front else np.zeros(len(v), bool)
    cut_lo = v[:, 2] < hem if hem is not None else np.zeros(len(v), bool)
    cut_hi = v[:, 2] > top if top is not None else np.zeros(len(v), bool)
    cut = cut_x | cut_lo | cut_hi | cut_arm
    keep_f = [i for i, f in enumerate(src.faces) if all(ok[k] for k in f) and not all(cut[k] for k in f)]
    used = np.zeros(len(v), bool)
    for i in keep_f:
        used[list(src.faces[i])] = True
    p = src.shell(name, keep=used, offset=offset, layer=layer)
    # p's vertices are src's used vertices in order
    idx = np.nonzero(used)[0]
    faces_ok = set()
    remap = {int(k): j for j, k in enumerate(idx)}
    want = {tuple(remap[k] for k in src.faces[i]) for i in keep_f}
    p.restrict([i for i, f in enumerate(p.faces) if f in want])
    idx2 = idx[np.array(sorted({k for f in want for k in f}))] if want else idx
    pv = p.v0
    sv = v[idx2]
    if open_front:
        m = cut_x[idx2]
        pv[m, 0] = np.where(sv[m, 0] >= 0, 1.0, -1.0) * (open_front + offset * 0.3)
    if hem is not None:
        m = cut_lo[idx2]
        pv[m, 2] = hem
    if top is not None:
        m = cut_hi[idx2]
        pv[m, 2] = top
    if armhole:
        m = cut_arm[idx2]
        pv[m, 0] = np.where(sv[m, 0] >= 0, xs, -xs)
    p.slots = [material]
    p.solid = solid
    h.parts[name] = p
    return p


def _shell_faces(src, name, face_idx, offset, layer):
    """Shell made of exactly these faces of src; also returns, per new vertex, its src vertex."""
    used = np.zeros(len(src.v0), bool)
    for i in face_idx:
        used[list(src.faces[i])] = True
    p = src.shell(name, keep=used, offset=offset, layer=layer)
    idx = np.nonzero(used)[0]
    remap = {int(k): j for j, k in enumerate(idx)}
    want = {tuple(remap[k] for k in src.faces[i]) for i in face_idx}
    sub = p.restrict([i for i, f in enumerate(p.faces) if f in want])
    return p, idx[sub]


def strip_over(h, src, name, material, test=None, offset=0.008, layer=None, solid=0.004, band=None, shift=None):
    """A strap, belt or tie cut from a garment already on.

    band = (axis, centre, half width, mirrored): every face crossing the band is kept and
    trimmed to it, so the strip has straight edges however coarse the garment is.
    test(positions) -> bool array limits where it runs."""
    v = src.v0
    extra = test(v) if test is not None else np.ones(len(v), bool)
    if band is None:
        p = src.shell(name, keep=extra, offset=offset, layer=layer)
    else:
        axis, c, hw, mirror = band
        coord = np.abs(v[:, axis]) if mirror else v[:, axis]
        sh = shift(v) if shift is not None else 0.0     # the band's centre may wander (a strap curving outward)
        coord = coord - sh
        faces = []
        for i, f in enumerate(src.faces):
            k = list(f)
            cs = coord[k]
            if cs.min() < c + hw and cs.max() > c - hw and cs.max() - cs.min() < 0.12 and extra[k].all():
                faces.append(i)
        p, back = _shell_faces(src, name, faces, offset, layer)
        cc = np.clip(coord[back], c - hw, c + hw) + (sh[back] if shift is not None else 0.0)
        p.v0[:, axis] = np.where(v[back, axis] >= 0, cc, -cc) if mirror else cc
    p.slots = [material]
    p.solid = solid
    h.parts[name] = p
    return p


def head_shell(h, name, material, field, offset, layer="outfit", solid=0.0, src=None):
    """A hat crown, beanie or hood grown out of the scalp (field from field_scalp), or out
    of the hair if src is the hair part (so hair never pokes through)."""
    if src is None:
        b = mh.base()
        vb = mh.to_blender(h.hv)
        faces, fuv = [], []
        ok = field > 0.5
        for fi in b.groups["body"]:
            f = b.faces[fi]
            if all(ok[v] for v in f):
                faces.append(f)
                fuv.append(b.face_uvs[fi])
        used = np.array(sorted({v for f in faces for v in f}))
        remap = {int(v): i for i, v in enumerate(used)}
        v0 = vb[used]
        fc = [tuple(remap[v] for v in f) for f in faces]
        v0 = v0 + mb._vertex_normals(v0, fc) * offset
        p = mb.Part(name, v0, mb.rig().weights[used].astype(np.float64), fc, b.uvs, fuv, layer)
    else:
        p = src.shell(name, keep=field, offset=offset, layer=layer)
    p.slots = [material]
    p.solid = solid
    p.ground = False
    h.parts[name] = p
    return p


def glasses(h, material, lens=None, size=(0.024, 0.019), layer="outfit"):
    L = h.lm
    objs = []
    yf = min(L["lidL"][1], L["lidR"][1]) - 0.014
    for s, sg in (("L", 1), ("R", -1)):
        c = (L["eye" + s][0] * 1.06, yf, L["eye" + s][2] + 0.001)
        objs.append(ring("rim" + s, c, (1, 0, 0), (0, 0, 1), size[0], size[1], 0.0022, material))
        if lens is not None:
            objs.append(ellipsoid("lens" + s, c, size[0], 0.0012, size[1], lens, subsurf=0, seg=14, rings=8))
        e = L["ear_top" + s]
        objs.append(tube("temple" + s, [(c[0] + sg * size[0], yf, c[2] + 0.004), (e[0] + sg * 0.006, e[1] - 0.01, e[2] + 0.004),
                                        (e[0] + sg * 0.004, e[1] + 0.012, e[2] - 0.012)], 0.0018, material, seg=6))
    x0 = L["eyeL"][0] * 1.06 - size[0]
    objs.append(tube("bridge", [(x0, yf, L["eyeL"][2] + 0.004), (0, yf - 0.003, L["eyeL"][2] + 0.007), (-x0, yf, L["eyeL"][2] + 0.004)],
                     0.002, material, seg=6))
    for o in objs:
        h.attach(o, "head", layer)


def cap_brim(h, material, length=0.065, width=0.085, drop=6.0, z=None, layer="outfit"):
    """The bill of a ball cap, out from the forehead."""
    L = h.lm
    z = L["brow"] + 0.03 if z is None else z
    y0 = L["nose"][1] + 0.03
    o = ellipsoid("brim", (0, y0 - length * 0.55, z - 0.006), width, length, 0.006, material,
                  rot=Matrix.Rotation(math.radians(drop), 3, "X"), seg=20, rings=8)
    h.attach(o, "head", layer)
    return o


def grip(h, side):
    """Rest-pose frame for something held in a fist: (centre, out past the thumb, along the fingers, palm normal)."""
    c, along, across, nrm = h.hand_axes(side)
    return V(c + nrm * 0.022 + along * 0.012), V(across), V(along), V(nrm)


def hold(h, side, obj, layer="outfit"):
    h.attach(obj, "wrist." + side, layer)
    return obj


# ------------------------------------------------------------------ poses
POSES = os.path.join(A, "poses")
I3 = np.eye(3)


def stand(h, base="standing02", mix=None, head=False):
    """Start a pose from one of MakeHuman's standing poses; mix=(other, weight) blends a second in.
    The neck and head start level unless head=True."""
    h.reset_pose()
    h.set_locals(mb.bvh_locals(os.path.join(POSES, base + ".bvh")))
    if mix:
        h.set_locals(mb.bvh_locals(os.path.join(POSES, mix[0] + ".bvh")), mix[1])
    if not head:
        ix = mb.rig().index
        for b in ("neck01", "neck02", "neck03", "head"):
            h.L[ix[b]] = I3
        h.look(pitch=-CHIN_UP)
    h.solve()


def stance(h, narrow=0.0, arms_in=0.0):
    """Bring the feet (and the hanging arms) in toward the body by some degrees."""
    for s, sg in (("L", 1.0), ("R", -1.0)):
        if narrow:
            h.turn("upperleg01." + s, mb.rot("y", sg * narrow))
            h.turn("foot." + s, mb.rot("y", -sg * narrow))
        if arms_in:
            h.turn("upperarm01." + s, mb.rot("y", sg * arms_in))
    h.solve()


def undershirt(h, material, depth=0.24, layer="outfit"):
    """A crew-neck tee showing at an open collar: the chest of the body's tights shell."""
    ix = mb.rig().index
    nk = h.h0[ix["neck01"]]
    sp = h.h0[ix["spine02"]]

    def keep(p, _i):
        return nk[2] - depth < p[2] < nk[2] - 0.045 and abs(p[0]) < 0.13 and p[1] < sp[1] - 0.01
    p = h.helper_part("helper-tights", "undershirt", layer, keep=keep, inflate=0.001)
    p.slots = [material]
    return p


def _unit(v):
    v = np.asarray(v, float)
    return v / np.linalg.norm(v)


def _frame(u, n):
    n = n - u * np.dot(n, u)
    n = n / np.linalg.norm(n)
    return np.stack((u, np.cross(n, u), n), axis=1)


_WALK = None


def walk_pose(h, phase, arm_swing=1.0):
    """Pose h at phase 0..1 of MakeHuman's walk cycle (motion capture on an older skeleton).

    Only limb directions are taken from the capture: each thigh, shin, upper arm and
    forearm is aimed where the captured one points and the joint hinges are rebuilt, so
    the different rest pose of our skeleton does not matter."""
    global _WALK
    if _WALK is None:
        _WALK = mh.Bvh(os.path.join(mh.MHMAIN, "animations/walks/walk1.bvh"))
    b = _WALK
    n = b.nframes - 1 if np.allclose(b.world[0], b.world[-1], atol=2e-2) else b.nframes
    f = (phase % 1.0) * n
    i0 = int(f) % n
    i1 = (i0 + 1) % n
    t = f - int(f)

    def W(name):
        j = b.names.index(name)
        return mb.slerp(b.world[i0, j], b.world[i1, j], t)

    def off(name):
        return _unit(b.offsets[b.names.index(name)])

    ix = mb.rig().index
    h0 = h.h0
    X = np.array((1.0, 0.0, 0.0))
    world = {"root": W("Root")}
    s1, s2, s3 = W("Spine1"), W("Spine2"), W("Spine3")
    world.update(spine05=s1, spine04=s1, spine03=s2, spine02=mb.slerp(s2, s3, 0.5), spine01=s3)
    nk, hd = W("Neck"), W("Head")
    world.update(neck01=nk, neck02=nk, neck03=mb.slerp(nk, hd, 0.5), head=hd)
    hips = W("Hips")
    for s in "LR":
        world["pelvis." + s] = hips
        u1 = W("UpLeg_" + s) @ off("LoLeg_" + s)
        u2 = W("LoLeg_" + s) @ off("Foot_" + s)
        r1 = _unit(h0[ix["lowerleg01." + s]] - h0[ix["upperleg01." + s]])
        r2 = _unit(h0[ix["foot." + s]] - h0[ix["lowerleg01." + s]])
        n1 = _unit(np.cross(u1, u2) + 0.25 * (W("UpLeg_" + s) @ X))
        D1 = _frame(u1, n1) @ _frame(r1, X).T
        D2 = _frame(u2, n1) @ _frame(r2, X).T
        world["upperleg01." + s] = world["upperleg02." + s] = D1
        world["lowerleg01." + s] = world["lowerleg02." + s] = D2
        world["foot." + s] = W("Foot_" + s)
        cdef = _unit(h0[ix["upperarm01." + s]] - h0[ix["clavicle." + s]])
        cl = W("Clavicle_" + s) @ mb.rot_between(cdef, off("UpArm_" + s))
        world["clavicle." + s] = world["shoulder01." + s] = cl
        Wu, Wl = W("UpArm_" + s), W("LoArm_" + s)
        if arm_swing != 1.0:
            # damp the swing toward the cycle's mean arm direction
            pass
        u1 = Wu @ off("LoArm_" + s)
        u2 = Wl @ off("Hand_" + s)
        r1 = _unit(h0[ix["lowerarm01." + s]] - h0[ix["upperarm01." + s]])
        r2 = _unit(h0[ix["wrist." + s]] - h0[ix["lowerarm01." + s]])
        n0 = _unit(np.cross(r1, r2))
        n1 = _unit(np.cross(u1, u2) + 0.25 * (mb.rot_between(r1, u1) @ n0))
        D1 = _frame(u1, n1) @ _frame(r1, n0).T
        D2 = _frame(u2, n1) @ _frame(r2, n0).T
        world["upperarm01." + s] = world["upperarm02." + s] = D1
        world["lowerarm01." + s] = world["lowerarm02." + s] = world["wrist." + s] = D2
    h.reset_pose()
    h.set_world(world)
    h.solve()


def fist(h, side, amount=55.0, thumb=25.0):
    h.relax(side)
    h.curl(side, amount, thumb=thumb)


def torso_front(h, part, z, half=0.06):
    """y of the front of a garment near height z (rest pose), for hanging things on a chest."""
    v = part.v0
    sel = (np.abs(v[:, 2] - z) < 0.03) & (np.abs(v[:, 0]) < half)
    return float(v[sel][:, 1].min()) if sel.any() else float(v[:, 1].min())


def torso_back(h, part, z, half=0.08):
    v = part.v0
    sel = (np.abs(v[:, 2] - z) < 0.04) & (np.abs(v[:, 0]) < half)
    return float(v[sel][:, 1].max()) if sel.any() else float(v[:, 1].max())


def backpack(h, top, material, strap, size=(0.13, 0.07, 0.19), layer="item", pocket=None):
    """A pack on the back (rigid, riding the upper spine) with straps cut from the shirt or vest under it."""
    ix = mb.rig().index
    zc = h.h0[ix["spine02"]][2] + 0.03
    yb = torso_back(h, top, zc)
    sx, sy, sz = size
    o = box("pack", (0, yb + sy + 0.004, zc), sx, sy, sz, material)
    h.attach(o, "spine02", layer)
    o2 = box("pack_pocket", (0, yb + sy * 2 + 0.012, zc - sz * 0.35), sx * 0.72, 0.022, sz * 0.42, pocket or material)
    h.attach(o2, "spine02", layer)
    o3 = box("pack_lid", (0, yb + sy + 0.008, zc + sz * 0.92), sx * 1.02, sy * 1.05, sz * 0.16, pocket or material)
    h.attach(o3, "spine02", layer)
    zlow = zc - sz * 0.75
    sh = h.h0[ix["shoulder01.L"]][0] * 0.78
    zs = h.h0[ix["upperarm01.L"]][2]
    ymid = h.h0[ix["spine02"]][1] - 0.02
    # down the chest and out toward the armpit, where a real strap turns back to the pack
    strip_over(h, top, "straps", strap, lambda v: (v[:, 2] > zlow) & ((v[:, 1] > ymid) | (v[:, 2] > zs - 0.25)),
               offset=0.007, layer=layer, solid=0.003, band=(0, sh, 0.012, True),
               shift=lambda v: 0.06 * smooth((zs - 0.05 - v[:, 2]) / 0.2) * (v[:, 1] < ymid))
    return o


def flashlight(h, side="R", layer="item"):
    g, out, along, nrm = grip(h, side)
    blk = mat("torch_body", flat, (0.07, 0.07, 0.08), 0.35, 0.6)
    a, bb = frame_for(out, along)
    rings = [(g - out * 0.06, a, bb, 0.014, 0.014), (g + out * 0.045, a, bb, 0.014, 0.014),
             (g + out * 0.06, a, bb, 0.022, 0.022), (g + out * 0.085, a, bb, 0.023, 0.023)]
    hold(h, side, sweep("torch", rings, blk, seg=12), layer)
    lens = mat("torch_lens", emissive, (1.0, 0.93, 0.7), 3.0)
    hold(h, side, ellipsoid("torch_lens", g + out * 0.088, 0.019, 0.019, 0.004, lens, rot=rot_to(out), seg=12, rings=6), layer)


# ------------------------------------------------------------------ the cast
SOLE = (0.05, 0.05, 0.05)
DARK = (0.12, 0.08, 0.05)


def build_hero(variant="n"):
    macro = {"f": dict(gender=0.0, age=0.52, weight=0.5, muscle=0.55, height=0.5),
             "m": dict(gender=1.0, age=0.55, weight=0.55, muscle=0.62, height=0.55),
             "n": dict(gender=0.5, age=0.5, weight=0.48, muscle=0.55, height=0.52)}[variant]
    h = person("hero_" + variant, macro, expr={"mouth-corner-puller": 0.2})
    fl = mat("flannel_hero", plaid, (0.5, 0.1, 0.07), (0.1, 0.1, 0.12), scale=24.0)
    s = wear_suit(h, "male_casualsuit03", {"top": fl, "pants": mat("denim", denim)})
    ix = mb.rig().index
    vest = vest_over(h, s, "vest", mat("puffer_hero", puffer, (0.17, 0.23, 0.19), 0.15), offset=0.02, piece="top",
                     open_front=0.016, hem=h.h0[ix["spine05"]][2] - 0.02, top=h.h0[ix["neck01"]][2] - 0.035)
    undershirt(h, mat("tee_white", cloth, (0.8, 0.8, 0.77), 0.9, 0.1, 0.1))
    add_shoes(h, "shoes04", mat("boot_hero", leather, (0.32, 0.19, 0.1), 0.6))
    add_face(h, "brown", ("eyebrow001", DARK), lashes=variant == "f")
    add_hair(h, {"f": "ponytail01", "m": "short04", "n": "short03"}[variant], mat("hair_hero", hair_mh, (0.16, 0.1, 0.06)))
    finish_body(h, mat("skin_gray", skin_mh, (0.62, 0.62, 0.62), gray=True))
    backpack(h, vest, mat("pack", cloth, (0.36, 0.38, 0.2), 0.7, 0.2, 0.3), mat("strap", flat, (0.08, 0.08, 0.08), 0.7),
             pocket=mat("pack_dk", cloth, (0.27, 0.29, 0.16), 0.7, 0.2, 0.3))
    flashlight(h, "R")

    def idle(h):
        stand(h, "standing02", mix=("standing04", 0.25))
        stance(h, narrow=5, arms_in=7)
        h.look(yaw=-6)
        fist(h, "R")

    def walk(h, ph):
        walk_pose(h, ph)
        fist(h, "R")
    return h, {"idle": idle, "walk": walk}


def build_ruth():
    """Ruth Pellow: 31 years a 911 dispatcher. Upright, exact, an oxygen line and her box of index cards."""
    d = {"head/head-oval": 0.5, "nose/nose-scale-vert-incr": 0.4, "nose/nose-point-down": 0.3,
         "chin/chin-prominent-incr": 0.3, "mouth/mouth-scale-horiz-decr": 0.3}
    d.update(LR("cheek/{}-cheek-bones-incr", 0.5))
    d.update(LR("cheek/{}-cheek-volume-decr", 0.4))
    h = person("ruth", dict(gender=0.0, age=0.93, weight=0.42, muscle=0.3, height=0.32,
                            race=dict(caucasian=1.0, asian=0.0, african=0.0)), d,
               expr={"mouth-corner-puller": 0.25, "mouth-compression": 0.3, "eyebrows-left-up": 0.3, "eyebrows-right-up": 0.2})
    blouse = wear_suit(h, "female_elegantsuit01", {"top": mat("blouse", cloth, (0.86, 0.82, 0.74), 0.8)}, name="blouse")
    wear_suit(h, "female_casualsuit01", {"pants": mat("slacks_ruth", cloth, (0.32, 0.29, 0.31), 0.8, 0.25, 0.3)}, name="slacks")
    vest_over(h, blouse, "cardigan", mat("cardigan_ruth", knit, (0.33, 0.43, 0.6), 90.0), offset=0.011, piece="top",
              sleeves=True, open_front=0.03)
    add_shoes(h, "shoes02", mat("loafer", leather, (0.42, 0.27, 0.16), 0.4))
    add_face(h, "blue", ("eyebrow003", (0.62, 0.6, 0.58)))
    add_hair(h, "short01", mat("hair_white", hair_mh, (0.88, 0.88, 0.86), rough=0.6))
    finish_body(h, mat("skin_ruth", skin_mh, (0.86, 0.68, 0.6), age=0.9))
    glasses(h, mat("frames_gold", flat, (0.75, 0.6, 0.3), 0.3, 0.9), lens=mat("lens", glass_mat))
    # oxygen: a clear line under the nose, over the ears, down to the chest
    L = h.lm
    clear = mat("cannula", flat, (0.8, 0.9, 0.85), 0.2)
    n = L["nose"] + np.array((0, 0.012, -0.011))
    for s, sg in (("L", 1), ("R", -1)):
        e, lobe = L["ear_top" + s], L["ear_lobe" + s]
        pts = [n, (sg * 0.034, n[1] + 0.022, n[2] - 0.003), (e[0] + sg * 0.004, e[1] - 0.012, e[2] + 0.004),
               (e[0] + sg * 0.004, e[1] + 0.014, e[2] - 0.004), (lobe[0] * 0.9, lobe[1] + 0.008, lobe[2] - 0.02),
               (sg * 0.02, L["chin"][1] + 0.03, L["chin"][2] - 0.035), (0, L["chin"][1] + 0.022, L["chin"][2] - 0.05)]
        h.attach(tube("cannula" + s, pts, 0.0022, clear, seg=6), "head")
    ix = mb.rig().index
    zc = h.h0[ix["spine01"]][2]
    yf = torso_front(h, blouse, zc) - 0.016
    h.attach(tube("o2line", [(0, L["chin"][1] + 0.022, L["chin"][2] - 0.05), (0.01, yf, zc + 0.05), (0.03, yf - 0.012, zc - 0.12),
                             (0.07, yf, zc - 0.3)], 0.0022, clear, seg=6), "spine02")

    def pose_a(h):
        stand(h, "standing02")
        h.lean(pitch=-2)
        w = h.J("spine04")
        h.arm_ik("L", (0.13, w[1] - 0.2, w[2] + 0.04), pole=(1.0, 0.4, -0.6))
        h.arm_ik("R", (-0.05, w[1] - 0.25, w[2] + 0.13), pole=(-1.0, 0.5, -0.5))
        stance(h, narrow=6)
        h.look(yaw=6, pitch=-2)
        fist(h, "L", 35.0)
        fist(h, "R", 40.0)

    def pose_b(h):
        pose_a(h)
        w = h.J("spine04")
        h.arm_ik("R", (-0.1, w[1] - 0.27, w[2] + 0.3), pole=(-1.0, 0.5, -0.6))
        h.look(yaw=-12, pitch=8)
        fist(h, "R", 40.0)

    pose_a(h)
    w = h.J("spine04")
    wood = mat("cardbox", flat, (0.45, 0.3, 0.17), 0.5)
    bx = box("cardbox", (0.06, w[1] - 0.2, w[2] + 0.1), 0.075, 0.05, 0.05, wood, subsurf=0)
    h.attach_posed(bx, "lowerarm02.L")
    cards = box("cards", (0.06, w[1] - 0.2, w[2] + 0.155), 0.065, 0.04, 0.012, mat("card", flat, (0.95, 0.94, 0.88), 0.6), subsurf=0)
    h.attach_posed(cards, "lowerarm02.L")
    hp = h.J("wrist.R")
    card = box("card", (hp[0] + 0.02, hp[1] - 0.05, hp[2] + 0.05), 0.045, 0.002, 0.03, mat("card", flat, (0.95, 0.94, 0.88), 0.6), subsurf=0)
    h.attach_posed(card, "wrist.R")
    return h, {"a": pose_a, "b": pose_b}


def build_arlo():
    """Arlo Dunmore: the affable neighbour. Big, bearded, a mug always in hand."""
    d = {"head/head-round": 0.6, "nose/nose-scale-horiz-incr": 0.4, "nose/nose-volume-incr": 0.5, "neck/neck-double-incr": 0.5}
    d.update(LR("cheek/{}-cheek-volume-incr", 0.7))
    h = person("arlo", dict(gender=1.0, age=0.7, weight=0.93, muscle=0.55, height=0.57,
                            race=dict(caucasian=1.0, asian=0.0, african=0.0)), d,
               expr={"mouth-corner-puller": 0.7, "mouth-elevation": 0.3, "eye-left-slit": 0.35, "eye-right-slit": 0.35,
                     "eyebrows-left-up": 0.3, "eyebrows-right-up": 0.3})
    fl = mat("flannel_arlo", plaid, (0.12, 0.25, 0.5), (0.05, 0.05, 0.07), scale=24.0)
    s = wear_suit(h, "male_casualsuit03", {"top": fl, "pants": mat("denim", denim)})
    vest_over(h, s, "vest", mat("canvas_arlo", cloth, (0.55, 0.43, 0.24), 0.9, 0.2, 0.5), offset=0.016, piece="top",
              open_front=0.035, hem=h.h0[mb.rig().index["spine05"]][2] - 0.03, solid=0.004)
    undershirt(h, mat("tee_white", cloth, (0.8, 0.8, 0.77), 0.9, 0.1, 0.1))
    add_shoes(h, "shoes04", mat("boot_brn", leather, (0.27, 0.16, 0.09), 0.55))
    ginger = (0.5, 0.24, 0.1)
    add_face(h, "blue", ("eyebrow001", ginger), lashes=False)
    fz = mat("fuzz_ginger", fuzz, ginger, 0.25)
    finish_body(h, mat("skin_arlo", skin_mh, (0.9, 0.66, 0.56), age=0.5, stubble=[x * 0.7 for x in ginger]),
                beard=("full", 0.016, fz), scalp=(field_scalp(h, front=34), 0.004, fz))
    moustache(h, fz, width=1.3, thick=0.008, droop=20.0)
    brimmed(h, mat("cap_red", cloth, (0.6, 0.13, 0.1), 0.8, 0.2, 0.2), crown=(20, 12, -6), off=0.012)

    def pose_a(h):
        stand(h, "standing04", mix=("standing02", 0.5))
        hp = h.J("upperleg01.L")
        c = h.J("spine03")
        h.arm_ik("L", (hp[0] + 0.09, hp[1] - 0.07, hp[2] + 0.07), pole=(1.0, 0.8, -0.2))
        h.arm_ik("R", (-0.17, c[1] - 0.24, c[2] - 0.02), pole=(-1.0, 0.4, -0.7))
        stance(h, narrow=3)
        h.lean(pitch=-5)
        h.look(yaw=8, pitch=-6, tilt=-4)
        fist(h, "R", 50.0)
        fist(h, "L", 30.0)

    def pose_b(h):
        pose_a(h)
        c = h.J("spine01")
        h.arm_ik("R", (-0.24, c[1] - 0.27, c[2] + 0.12), pole=(-1.0, 0.3, -0.8))
        h.look(yaw=4, pitch=-8, tilt=-6)
        h.lean(pitch=-3)
        fist(h, "R", 50.0)

    pose_a(h)
    hp = h.J("wrist.R")
    steel = mat("mug_steel", flat, (0.62, 0.64, 0.66), 0.3, 0.9)
    g = V(h.bone_point("wrist.R", 0.0)) + V((0.0, -0.075, 0.035))
    up = Vector((0, 0, 1))
    a, bb = frame_for(up, Vector((1, 0, 0)))
    mug = sweep("mug", [(g - up * 0.06, a, bb, 0.03, 0.03), (g + up * 0.06, a, bb, 0.036, 0.036)], steel, seg=14, subsurf=1)
    h.attach_posed(mug, "wrist.R")
    lid = sweep("mug_lid", [(g + up * 0.06, a, bb, 0.037, 0.037), (g + up * 0.075, a, bb, 0.034, 0.034)],
                mat("mug_lid", flat, (0.06, 0.06, 0.06), 0.4), seg=14)
    h.attach_posed(lid, "wrist.R")
    return h, {"a": pose_a, "b": pose_b}


# ---- shared bits
def races(c=0.0, a=0.0, f=0.0):
    return dict(caucasian=c, asian=a, african=f)


def tee_white():
    return mat("tee_white", cloth, (0.8, 0.8, 0.77), 0.9, 0.1, 0.1)


def gray_skin():
    return mat("skin_gray", skin_mh, (0.62, 0.62, 0.62), gray=True)


def hand_at(h, side, bone, off, pole=(1.0, 0.5, -0.6)):
    """Wrist to a spot given from a posed joint; x of the offset and of the pole point outward."""
    sg = 1.0 if side == "L" else -1.0
    central = bone.startswith(("spine", "neck", "head", "root"))
    j = h.J(bone if central or "." in bone else bone + "." + side)
    h.arm_ik(side, (j[0] + sg * off[0], j[1] + off[1], j[2] + off[2]), pole=(sg * pole[0], pole[1], pole[2]))


def on_hip(h, side):
    hand_at(h, side, "upperleg01", (0.085, -0.03, 0.085), (1.0, 0.9, -0.1))


def in_pocket(h, side, up=0.0):
    hand_at(h, side, "upperleg01", (0.065, -0.075, -0.02 + up), (1.0, 0.6, -0.4))


def held_axes(h, side):
    g, out, along, nrm = grip(h, side)
    return g, out, along, nrm, Matrix((nrm, along, out)).transposed()


def radio(h, side="R", layer="outfit"):
    g, out, along, nrm, R = held_axes(h, side)
    blk = mat("radio", flat, (0.07, 0.07, 0.08), 0.5)
    hold(h, side, box("radio", g + out * 0.04, 0.015, 0.027, 0.06, mat("radio_body", flat, (0.9, 0.55, 0.08), 0.5), rot=R), layer)
    hold(h, side, tube("aerial", [g + out * 0.09 + along * 0.012, g + out * 0.22 + along * 0.012], 0.004, blk, seg=6), layer)
    hold(h, side, box("radio_face", g + out * 0.055 + nrm * 0.013, 0.002, 0.016, 0.022,
                      mat("radio_lcd", emissive, (0.5, 0.9, 0.45), 0.6), rot=R, subsurf=0), layer)


def knife(h, side="R", layer="outfit"):
    g, out, along, nrm, R = held_axes(h, side)
    hold(h, side, tube("knife_grip", [g - out * 0.05, g + out * 0.045], 0.012, mat("grip_blk", flat, (0.06, 0.05, 0.05), 0.6), seg=8), layer)
    hold(h, side, box("blade", g + out * 0.13, 0.002, 0.014, 0.085, mat("steel", flat, (0.7, 0.72, 0.75), 0.25, 0.95), rot=R, subsurf=0), layer)


def bar_in_fist(h, side="R", back=0.2, fwd=0.5, layer="outfit"):
    g, out, along, nrm, R = held_axes(h, side)
    iron = mat("iron", flat, (0.2, 0.2, 0.22), 0.45, 0.8)
    hold(h, side, tube("bar", [g - out * back, g + out * fwd, g + out * (fwd + 0.05) + along * 0.045], 0.011, iron, seg=8), layer)


def wrench(h, side="R", layer="outfit"):
    g, out, along, nrm, R = held_axes(h, side)
    st = mat("steel", flat, (0.7, 0.72, 0.75), 0.25, 0.95)
    hold(h, side, box("wrench", g + out * 0.07, 0.004, 0.011, 0.12, st, rot=R), layer)
    hold(h, side, box("wrench_jaw", g + out * 0.2, 0.005, 0.024, 0.022, st, rot=R), layer)


def pistol(h, side="R", layer="outfit"):
    g, out, along, nrm, R = held_axes(h, side)
    gun = mat("gun", flat, (0.08, 0.08, 0.09), 0.35, 0.7)
    hold(h, side, box("pistol_grip", g + out * 0.0, 0.011, 0.017, 0.05, gun, rot=R), layer)
    hold(h, side, box("pistol_slide", g + out * 0.055 + along * 0.05, 0.012, 0.075, 0.017, gun, rot=R), layer)


def cane(h, side="R", layer="outfit"):
    """Planted in front of the hand: call after the standing pose is set and grounded (h.apply())."""
    w = h.J("wrist." + side)
    wood = mat("cane", flat, (0.5, 0.3, 0.14), 0.4)
    top = V((w[0], w[1] - 0.03, w[2] - 0.03))
    tip = V((w[0] * 1.05, w[1] - 0.1, 0.0))
    h.attach_posed(tube("cane", [tip, top], [0.012, 0.015], wood, seg=8), "wrist." + side, layer)
    h.attach_posed(tube("cane_handle", [top + V((0, 0.06, 0.0)), top, top + V((0, -0.05, -0.012))], 0.013, wood, seg=8), "wrist." + side, layer)


def slab(h, side, name, material, to, long=0.07, wide=0.036, thick=0.005, face=None, off=(0, 0, 0), layer="outfit"):
    """A phone or notebook in the hand for the pose solved now, its face turned toward the point `to`."""
    w = h.J("wrist." + side)
    c = V(w) + V(off)
    d = (V(to) - c).normalized()
    R = rot_to(d)
    h.attach_posed(box(name, c, long, wide, thick, material, rot=R, subsurf=0), "wrist." + side, layer)
    if face is not None:
        h.attach_posed(box(name + "_face", c + d * (thick + 0.001), long * 0.9, wide * 0.88, 0.001, face, rot=R, subsurf=0),
                       "wrist." + side, layer)


def jerrycan(h, side="L", col=(0.7, 0.1, 0.08), layer="outfit"):
    """Hanging from the fist for the pose solved now."""
    w = h.J("wrist." + side)
    red = mat("can_%.2f" % col[0], flat, col, 0.45)
    c = V((w[0], w[1] - 0.02, w[2] - 0.23))
    h.attach_posed(box("can", c, 0.06, 0.11, 0.14, red), "wrist." + side, layer)
    h.attach_posed(tube("can_handle", [c + V((0, -0.07, 0.14)), c + V((0, -0.05, 0.19)), c + V((0, 0.05, 0.19)), c + V((0, 0.07, 0.14))],
                        0.011, red, seg=6), "wrist." + side, layer)
    h.attach_posed(tube("can_spout", [c + V((0, -0.08, 0.14)), c + V((0, -0.13, 0.2))], 0.014,
                        mat("can_cap", flat, (0.08, 0.08, 0.08), 0.5), seg=6), "wrist." + side, layer)


def brimmed(h, material, crown=(22, 14, -2), off=0.013, brim=(0.065, 0.085, 6.0), layer="outfit", ring_w=None):
    """A cap: crown grown from the scalp plus a bill (or, with ring_w, a full brim all round).

    The crown's rim is a clean line: the shell is taken a little lower than the rim and
    whatever hangs below it is pulled up to it (faces picked by a threshold alone leave teeth)."""
    L = h.lm
    c = (0, L["skull"][1], L["brow"] + 0.034)
    vb = mh.to_blender(h.hv)
    fa = field_scalp(h, front=crown[0], side=crown[1], back=crown[2], soft=2.0)
    if ring_w:       # the rim is under the brim
        y0, z0, slope = c[1], c[2] - 0.003, -math.tan(math.radians(6))
    else:            # the rim runs straight from the forehead line to the nape line
        mid = (fa > 0.5) & (np.abs(vb[:, 0]) < 0.02)
        fr, bk = vb[mid & (vb[:, 1] < c[1])], vb[mid & (vb[:, 1] >= c[1])]
        pf, pb = fr[np.argmin(fr[:, 2])], bk[np.argmin(bk[:, 2])]
        y0, z0, slope = pf[1], pf[2], (pb[2] - pf[2]) / (pb[1] - pf[1])
        fa = field_scalp(h, front=crown[0] - 10, side=crown[1] - 10, back=crown[2] - 10, soft=2.0)
    cap = head_shell(h, "cap", material, fa, off, layer, solid=0.003)
    v = cap.v0
    v[:, 2] = np.maximum(v[:, 2], z0 + slope * (v[:, 1] - y0))
    if ring_w:
        o = ellipsoid("hat_brim", c, ring_w, ring_w * 1.08, 0.007, material, rot=Matrix.Rotation(math.radians(-6), 3, "X"), seg=28, rings=8)
        h.attach(o, "head", layer)
    else:
        cap_brim(h, material, brim[0], brim[1], brim[2], layer=layer)


def beanie(h, material, line=(16, 10, -16), cuff=None, off=0.014, layer="outfit"):
    """A knit cap: crown grown from the scalp plus a turned-up cuff, so it does not read as a helmet."""
    fa = field_scalp(h, front=line[0], side=line[1], back=line[2], soft=2.0)
    head_shell(h, "beanie", material, fa, off, layer, solid=0.004)
    fb = field_scalp(h, front=line[0] + 13, side=line[1] + 13, back=line[2] + 13, soft=2.0)
    head_shell(h, "beanie_cuff", cuff or material, fa * (1 - fb), off + 0.008, layer, solid=0.004)
    L = h.lm
    h.attach(ellipsoid("beanie_top", (0, L["skull"][1] + 0.004, L["crown"][2] + off - 0.012), 0.062, 0.07, 0.03, material, seg=16, rings=8),
             "head", layer)


def aim_wrist(h, side, cur, want):
    """Turn the hand so a direction it carries (cur, in the pose solved now) points along want."""
    i = mb.rig().index["wrist." + side]
    Rw = mb.rot_between(_unit(cur), _unit(want))
    h.L[i] = h.D[h.par[i]].T @ Rw @ h.D[i]
    h.solve()


def apron(h, top, pants, material, z_top, z_waist, z_hem, half=(0.085, 0.14, 0.17), offset=0.014, layer="outfit"):
    """A shop apron: one sheet from chest to knee that follows the shirt above the waist tie
    and hangs straight below it, with a strap round the neck."""
    ix = mb.rig().index
    ys = h.h0[ix["spine03"]][1]
    src_v = np.concatenate((top.v0, pants.v0))
    src_w = np.concatenate((top.w, pants.w))
    fr = src_v[:, 1] < ys
    fv, fw = src_v[fr], src_w[fr]

    def front(x, z, r=0.03):
        sel = (np.abs(fv[:, 0] - x) < r) & (np.abs(fv[:, 2] - z) < r)
        if sel.any():
            k = np.nonzero(sel)[0][np.argmin(fv[sel][:, 1])]
        else:
            k = np.argmin((fv[:, 0] - x) ** 2 + (fv[:, 2] - z) ** 2)
        return fv[k, 1], k

    nx = 13
    zs = list(np.linspace(z_top, z_waist, 9)) + list(np.linspace(z_waist, z_hem, 13))[1:]
    yw = min(front(x, z_waist)[0] for x in np.linspace(-half[1], half[1], nx))
    verts, wts = [], []
    waist_k = []
    for z in zs:
        bib = z >= z_waist - 1e-9
        t = (z_top - z) / (z_top - z_waist) if bib else (z_waist - z) / (z_waist - z_hem)
        hw = half[0] + (half[1] - half[0]) * t if bib else half[1] + (half[2] - half[1]) * t
        row = min(front(x, z)[0] for x in np.linspace(-hw, hw, nx)) if not bib else None
        for c, x in enumerate(np.linspace(-hw, hw, nx)):
            if bib:
                y, k = front(x, z)
                if abs(z - z_waist) < 1e-9:
                    waist_k.append(k)
            else:
                y, k = min(yw, row) + 0.03 * (x / hw) ** 2, waist_k[c]
            verts.append((x, y - offset, z))
            wts.append(fw[k])
    faces = []
    for r in range(len(zs) - 1):
        for c in range(nx - 1):
            a = r * nx + c
            faces.append((a, a + nx, a + nx + 1, a + 1))
    p = mb.Part("apron", np.array(verts), np.array(wts), faces, [], [], layer)
    p.slots = [material]
    p.solid = 0.004
    p.subsurf = 1
    p.ground = False
    h.parts["apron"] = p
    nk = h.h0[ix["neck01"]]
    y0 = front(half[0], z_top)[0] - offset
    for sg in (1, -1):
        y1 = torso_front(h, top, nk[2] - 0.05, 0.08) - 0.006
        h.attach(tube("apron_strap%d" % sg, [(sg * (half[0] - 0.01), y0, z_top), (sg * 0.05, y1, nk[2] - 0.06), (sg * 0.055, nk[1] + 0.012, nk[2] - 0.004)],
                      0.006, material, seg=6), "spine01", layer)
    return p


def hood_up(h, material, layer="outfit"):
    L = h.lm
    c = (0, L["skull"][1] + 0.012, L["skull"][2] - 0.02)
    hw = L["earL"][0] + 0.03
    depth = (L["back"] - L["nose"][1]) / 2 + 0.02

    def keep(x, y, z):      # the face opening: from the hairline down
        return not (y < -0.3 and -0.75 < z < 0.42 - 0.5 * x * x) and z > -0.82
    o = ellipsoid("hood", c, hw, depth, 0.15, material, keep=keep, seg=24, rings=16)
    o.modifiers.new("solid", "SOLIDIFY").thickness = 0.012
    h.attach(o, "head", layer)
    return o


def hood_down(h, top, material, layer="outfit"):
    ix = mb.rig().index
    nk = h.h0[ix["neck01"]]
    yb = torso_back(h, top, nk[2] - 0.06)
    o = ellipsoid("hood", (0, yb + 0.02, nk[2] - 0.03), 0.105, 0.05, 0.085, material, seg=18, rings=10)
    h.attach(o, "spine01", layer)


def lanyard(h, top, cord, card, layer="outfit"):
    ix = mb.rig().index
    nk = h.h0[ix["neck01"]]
    zc = h.h0[ix["spine02"]][2] + 0.07
    yf = torso_front(h, top, zc) - 0.008
    for sg in (1, -1):
        y1 = torso_front(h, top, nk[2] - 0.05, 0.08) - 0.006
        h.attach(tube("lanyard%d" % sg, [(sg * 0.055, nk[1] + 0.01, nk[2] - 0.005), (sg * 0.04, y1, nk[2] - 0.06), (0, yf, zc)],
                      0.0035, cord, seg=6), "spine01", layer)
    h.attach(box("badge", (0, yf - 0.004, zc - 0.035), 0.027, 0.003, 0.038, card, subsurf=0), "spine01", layer)


def belt(h, part, material, z=None, width=0.022, offset=0.01, name="belt", layer=None):
    ix = mb.rig().index
    z = h.h0[ix["root"]][2] + 0.035 if z is None else z
    return strip_over(h, part, name, material, offset=offset, layer=layer, band=(2, z, width, False))


def fam_hair():
    return mat("hair_fam", hair_mh, (0.15, 0.095, 0.055))


def build_partner():
    """The hero's partner, just off a hospital shift: scrubs, badge, hair tied back."""
    h = person("partner", dict(gender=0.0, age=0.57, weight=0.52, muscle=0.45, height=0.45),
               LR("eyes/{}-eye-bag-incr", 0.4),
               expr={"mouth-corner-puller": 0.35, "eyebrows-left-inner-up": 0.25, "eyebrows-right-inner-up": 0.25})
    top = wear_suit(h, "male_casualsuit06", {"top": mat("scrubs", cloth, (0.15, 0.52, 0.54), 0.8, 0.2, 0.3)}, name="scrub_top")
    wear_suit(h, "male_casualsuit04", {"pants": mat("scrubs_dk", cloth, (0.12, 0.44, 0.47), 0.8, 0.2, 0.35)}, name="scrub_pants")
    add_shoes(h, "shoes05", mat("sneaker_w", cloth, (0.9, 0.9, 0.88), 0.6, 0.1, 0.1))
    add_face(h, "brown", ("eyebrow002", DARK))
    add_hair(h, "ponytail01", fam_hair())
    finish_body(h, gray_skin())
    lanyard(h, top, mat("lanyard", flat, (0.1, 0.16, 0.5), 0.6), mat("card", flat, (0.95, 0.94, 0.88), 0.6))

    def pose_a(h):
        stand(h, "standing02", mix=("standing01", 0.3))
        stance(h, narrow=4)
        in_pocket(h, "L")
        in_pocket(h, "R")
        h.look(yaw=10, tilt=5)

    def pose_b(h):
        pose_a(h)
        hand_at(h, "R", "neck01", (0.035, 0.085, 0.045), (1.0, 0.25, 0.5))
        h.look(yaw=-4, pitch=10, tilt=-4)
        h.lean(pitch=3)
    return h, {"a": pose_a, "b": pose_b}


def build_teen():
    """The teenager: hoodie, headphones round the neck, eyes on a phone."""
    h = person("teen", dict(gender=0.0, age=0.36, weight=0.42, muscle=0.4, height=0.6),
               expr={"mouth-compression": 0.15, "eyebrows-left-down": 0.15, "eyebrows-right-down": 0.15})
    hd = mat("hoodie_teen", knit, (0.83, 0.62, 0.16), 60.0)
    top = wear_suit(h, "male_casualsuit02", {"top": hd}, inflate=0.006, name="hoodie")
    wear_suit(h, "female_sportsuit01", {"pants": mat("leggings", cloth, (0.1, 0.1, 0.13), 0.6, 0.3, 0.1)}, name="leggings")
    hood_down(h, top, hd)
    add_shoes(h, "shoes06", mat("sneaker_w", cloth, (0.9, 0.9, 0.88), 0.6, 0.1, 0.1))
    add_face(h, "brown", ("eyebrow002", DARK))
    add_hair(h, "long01", fam_hair())
    finish_body(h, gray_skin())
    ix = mb.rig().index
    nk = h.h0[ix["neck01"]]
    blk = mat("phones", flat, (0.08, 0.08, 0.09), 0.4)
    h.attach(ring("phones", (0, nk[1] + 0.005, nk[2] - 0.012), (1, 0, 0), (0, 1, 0), 0.072, 0.075, 0.007, blk), "spine01")
    for sg in (1, -1):
        h.attach(ellipsoid("cup%d" % sg, (sg * 0.06, nk[1] - 0.05, nk[2] - 0.03), 0.02, 0.03, 0.036,
                           mat("phones_red", flat, (0.75, 0.15, 0.2), 0.4), seg=12, rings=8), "spine01")

    def pose_a(h):
        stand(h, "standing02", mix=("standing01", 0.45))
        stance(h, narrow=5)
        c = h.J("spine02")
        h.arm_ik("R", (-0.045, c[1] - 0.25, c[2] + 0.04), pole=(-1.0, 0.5, -0.7))
        h.arm_ik("L", (0.05, c[1] - 0.24, c[2] + 0.02), pole=(1.0, 0.5, -0.7))
        h.look(yaw=2, pitch=24)
        fist(h, "R", 35.0)
        fist(h, "L", 35.0)

    def pose_b(h):
        pose_a(h)
        c = h.J("spine02")
        h.arm_ik("L", (0.14, c[1] - 0.12, c[2] - 0.2), pole=(1.0, 0.6, -0.4))
        h.look(yaw=24, pitch=-22, tilt=6)
        fist(h, "L", 20.0)

    pose_a(h)
    w = h.J("wrist.R")
    slab(h, "R", "phone", mat("phone", flat, (0.05, 0.05, 0.06), 0.3), to=h.J("head") + np.array((0, -0.05, 0.06)),
         face=mat("screen", emissive, (0.55, 0.75, 1.0), 1.6), off=(0.03, -0.045, 0.05))
    return h, {"a": pose_a, "b": pose_b}


def build_child():
    """The youngest: eight, bowl cut, backpack, cannot stand still."""
    h = person("child", dict(gender=1.0, age=0.19, weight=0.45, muscle=0.4, height=0.4),
               expr={"mouth-corner-puller": 0.8, "mouth-elevation": 0.3, "eyebrows-left-up": 0.4, "eyebrows-right-up": 0.4})
    top = wear_suit(h, "male_casualsuit04", {"top": mat("tee_kid", cloth, (0.93, 0.5, 0.1), 0.85)}, name="tee")
    wear_suit(h, "female_casualsuit02", {"shorts": mat("shorts_kid", cloth, (0.18, 0.27, 0.5), 0.85, 0.2, 0.4)}, name="shorts")
    add_shoes(h, "shoes06", mat("sneaker_red", cloth, (0.8, 0.12, 0.1), 0.6, 0.1, 0.1), mat("sock_w", cloth, (0.9, 0.9, 0.9)))
    add_face(h, "brown", ("eyebrow001", DARK), lashes=False)
    add_hair(h, "short02", fam_hair())
    finish_body(h, gray_skin())
    backpack(h, top, mat("pack_kid", cloth, (0.1, 0.45, 0.75), 0.6, 0.2, 0.2), mat("strap", flat, (0.08, 0.08, 0.08), 0.7),
             size=(0.095, 0.05, 0.12), layer="outfit", pocket=mat("pack_kid2", cloth, (0.95, 0.8, 0.1), 0.6, 0.2, 0.2))

    def pose_a(h):
        stand(h, "standing02", mix=("standing04", 0.3))
        stance(h, narrow=6)
        hand_at(h, "L", "spine01", (0.075, -0.1, -0.04), (1.0, 0.4, -0.6))
        hand_at(h, "R", "spine01", (0.075, -0.1, -0.04), (1.0, 0.4, -0.6))
        h.look(yaw=-8, pitch=-8, tilt=6)
        fist(h, "L", 50.0)
        fist(h, "R", 50.0)

    def pose_b(h):
        pose_a(h)
        hand_at(h, "R", "shoulder01", (0.16, -0.06, 0.3), (1.0, 0.2, -0.5))
        h.relax("R")
        h.lean(roll=5)
        h.look(yaw=-4, pitch=-6, tilt=-6)
    return h, {"a": pose_a, "b": pose_b}


def build_elder():
    """The hero's father: seventies, flat cap, cardigan, a cane he mostly uses to point."""
    d = {"nose/nose-scale-vert-incr": 0.3, "nose/nose-volume-incr": 0.4, "chin/chin-width-incr": 0.3}
    d.update(LR("ears/{}-ear-scale-incr", 0.5))
    h = person("elder", dict(gender=1.0, age=0.96, weight=0.52, muscle=0.35, height=0.45), d,
               expr={"mouth-corner-puller": 0.35, "eyebrows-left-up": 0.3, "eyebrows-right-up": 0.3})
    s = wear_suit(h, "male_casualsuit03", {"top": mat("shirt_cream", cloth, (0.85, 0.83, 0.75), 0.8),
                                           "pants": mat("slacks_brown", cloth, (0.36, 0.3, 0.24), 0.8, 0.25, 0.3)})
    vest_over(h, s, "cardigan", mat("cardigan_walt", knit, (0.5, 0.2, 0.18), 90.0), offset=0.012, piece="top",
              sleeves=True, open_front=0.03, top=h.h0[mb.rig().index["neck01"]][2] - 0.03)
    undershirt(h, tee_white())
    add_shoes(h, "shoes02", mat("loafer", leather, (0.42, 0.27, 0.16), 0.4))
    white = (0.85, 0.85, 0.83)
    add_face(h, "gray", ("eyebrow010", (0.7, 0.7, 0.68)), lashes=False)
    fz = mat("fuzz_white", fuzz, white, 0.0)
    finish_body(h, gray_skin(), scalp=(field_scalp(h, front=40), 0.004, fz))
    moustache(h, fz, width=1.1, droop=10.0)
    brimmed(h, mat("cap_tweed", knit, (0.42, 0.4, 0.34), 140.0), crown=(24, 12, -6), brim=(0.045, 0.08, 14.0))
    glasses(h, mat("frames_dark", flat, (0.1, 0.08, 0.07), 0.3, 0.3), lens=mat("lens", glass_mat))

    def pose_a(h):
        stand(h, "standing02")
        stance(h, narrow=6)
        h.lean(pitch=7)
        hand_at(h, "R", "upperleg01", (0.1, -0.2, 0.06), (1.0, 0.5, -0.5))
        hand_at(h, "L", "upperleg01", (0.07, 0.02, -0.05), (1.0, 0.6, -0.3))
        h.look(yaw=6, pitch=-8)
        fist(h, "R", 55.0)

    def pose_b(h):
        pose_a(h)
        hand_at(h, "R", "upperleg01", (0.13, -0.3, 0.3), (1.0, 0.5, -0.7))
        h.lean(pitch=-5)
        h.look(yaw=-8, pitch=-8, tilt=-4)
        fist(h, "R", 55.0)

    pose_a(h)
    h.apply()
    cane(h, "R")
    return h, {"a": pose_a, "b": pose_b}


def build_teo():
    """Teo Lisk: teaches the ham radio night class, usually found up a ladder. Lean, quick, amused."""
    d = {"nose/nose-scale-horiz-incr": 0.2, "chin/chin-triangle": 0.3}
    d.update(LR("cheek/{}-cheek-bones-incr", 0.4))
    h = person("teo", dict(gender=1.0, age=0.6, weight=0.33, muscle=0.5, height=0.48, race=races(0.3, 0.7, 0.0)), d,
               expr={"mouth-corner-puller": 0.55, "eyebrows-left-up": 0.6, "eye-right-slit": 0.3})
    s = wear_suit(h, "male_casualsuit02", {"top": mat("tee_teo", cloth, (0.2, 0.42, 0.47), 0.85),
                                           "pants": mat("denim_dk", denim, (0.16, 0.2, 0.3), (0.3, 0.36, 0.46))})
    belt(h, s, mat("toolbelt", leather, (0.33, 0.2, 0.1), 0.6), width=0.03, offset=0.012)
    add_shoes(h, "shoes04", mat("boot_brn", leather, (0.27, 0.16, 0.09), 0.55))
    blk = (0.05, 0.045, 0.04)
    add_face(h, "dark", ("eyebrow001", blk), lashes=False)
    add_hair(h, "short01", mat("hair_blk", hair_mh, blk, 0.25))
    finish_body(h, mat("skin_teo", skin_mh, (0.83, 0.64, 0.47), age=0.35))
    glasses(h, mat("frames_blk", flat, (0.04, 0.04, 0.04), 0.3, 0.2), lens=mat("lens", glass_mat), size=(0.026, 0.02))
    ix = mb.rig().index
    rt = h.h0[ix["root"]]
    lea = mat("toolbelt", leather, (0.33, 0.2, 0.1), 0.6)
    hipx = h.h0[ix["upperleg01.R"]][0]
    h.attach(box("pouch", (hipx - 0.07, rt[1] - 0.03, rt[2] - 0.05), 0.03, 0.06, 0.07, lea), "root")
    h.attach(tube("driver", [(hipx - 0.085, rt[1] - 0.05, rt[2] + 0.01), (hipx - 0.085, rt[1] - 0.05, rt[2] + 0.1)], 0.009,
                  mat("tool_red", flat, (0.75, 0.12, 0.1), 0.4), seg=6), "root")
    sh = h.h0[ix["upperarm01.L"]]
    h.attach(ring("coax", (sh[0] - 0.035, sh[1] + 0.005, sh[2] - 0.2), (0, 1, 0), (0, 0, 1), 0.1, 0.22, 0.016,
                  mat("coax", flat, (0.05, 0.05, 0.05), 0.45), seg=28), "spine01")

    def pose_a(h):
        stand(h, "standing02", mix=("standing04", 0.5))
        stance(h, narrow=4)
        hand_at(h, "L", "shoulder01", (0.045, -0.12, -0.1), (1.0, 0.3, -0.9))
        on_hip(h, "R")
        h.look(yaw=-10, tilt=-5)
        fist(h, "L", 50.0)

    def pose_b(h):
        pose_a(h)
        hand_at(h, "R", "shoulder01", (0.15, -0.2, 0.2), (1.0, 0.3, -0.8))
        h.relax("R")
        h.look(yaw=-4, pitch=-4, tilt=-8)
    return h, {"a": pose_a, "b": pose_b}


def build_inez():
    """Inez Varga: the street's radio operator. Handheld always on, call signs in a notebook."""
    d = {"nose/nose-hump-incr": 0.3, "mouth/mouth-scale-horiz-incr": 0.2}
    d.update(LR("cheek/{}-cheek-bones-incr", 0.5))
    h = person("inez", dict(gender=0.0, age=0.6, weight=0.55, muscle=0.55, height=0.42, race=races(0.65, 0.2, 0.15)), d,
               expr={"eyebrows-left-down": 0.3, "eyebrows-right-down": 0.3, "mouth-compression": 0.25, "mouth-corner-puller": 0.15})
    olive = mat("field_jacket", cloth, (0.36, 0.4, 0.24), 0.85, 0.2, 0.5)
    wear_suit(h, "male_casualsuit05", {"jacket": olive, "collar": mat("field_collar", cloth, (0.29, 0.32, 0.19), 0.85, 0.2, 0.5),
                                       "top": mat("tee_rust", cloth, (0.7, 0.33, 0.18), 0.85),
                                       "pants": mat("denim_dk", denim, (0.16, 0.2, 0.3), (0.3, 0.36, 0.46))})
    add_shoes(h, "shoes03", mat("boot_brn", leather, (0.27, 0.16, 0.09), 0.55))
    blk = (0.05, 0.04, 0.035)
    add_face(h, "dark", ("eyebrow002", blk))
    add_hair(h, "braid01", mat("hair_inez", hair_mh, blk, 0.12))
    finish_body(h, mat("skin_inez", skin_mh, (0.74, 0.52, 0.38), age=0.3))
    radio(h, "R")

    def pose_a(h):
        stand(h, "standing02", mix=("standing04", 0.35))
        stance(h, narrow=5)
        hand_at(h, "R", "shoulder01", (0.03, -0.17, 0.0), (1.0, 0.4, -0.8))
        hand_at(h, "L", "spine03", (0.09, -0.22, 0.02), (1.0, 0.5, -0.6))
        h.look(yaw=-14, pitch=4, tilt=-10)
        fist(h, "R", 55.0)
        fist(h, "L", 30.0)

    def pose_b(h):
        pose_a(h)
        hand_at(h, "R", "head", (0.03, -0.17, -0.045), (1.0, 0.3, -0.7))
        hand_at(h, "L", "spine02", (0.07, -0.25, 0.06), (1.0, 0.5, -0.6))
        h.look(yaw=8, pitch=10, tilt=0)
        fist(h, "R", 55.0)
        fist(h, "L", 30.0)

    pose_a(h)
    slab(h, "L", "notebook", mat("notebook", flat, (0.12, 0.25, 0.2), 0.6), to=h.J("head"), long=0.075, wide=0.055, thick=0.008,
         face=mat("paper", flat, (0.93, 0.92, 0.85), 0.7), off=(-0.01, -0.05, 0.05))
    return h, {"a": pose_a, "b": pose_b}


def build_hank():
    """Hank Achterberg: the farm behind the court, a hand pump from 1952. Weathered, slow to talk."""
    d = {"chin/chin-width-incr": 0.5, "head/head-square": 0.5, "nose/nose-volume-incr": 0.4}
    d.update(LR("eyes/{}-eye-bag-incr", 0.5))
    h = person("hank", dict(gender=1.0, age=0.87, weight=0.68, muscle=0.7, height=0.55, race=races(1.0)), d,
               expr={"eye-left-slit": 0.45, "eye-right-slit": 0.45, "mouth-compression": 0.35, "eyebrows-left-down": 0.3,
                     "eyebrows-right-down": 0.3})
    wear_suit(h, "male_worksuit01", {"overalls": mat("denim_faded", denim, (0.3, 0.38, 0.52), (0.55, 0.62, 0.72)),
                                     "top": mat("henley", knit, (0.78, 0.72, 0.6), 110.0),
                                     "buttons": mat("brass", flat, (0.75, 0.6, 0.3), 0.3, 0.9)})
    add_shoes(h, "shoes04", mat("boot_mud", leather, (0.25, 0.19, 0.13), 0.7))
    white = (0.85, 0.85, 0.83)
    add_face(h, "blue", ("eyebrow010", (0.75, 0.75, 0.72)), lashes=False)
    fz = mat("fuzz_white", fuzz, white, 0.0)
    finish_body(h, mat("skin_hank", skin_mh, (0.78, 0.53, 0.42), age=1.0, stubble=(0.8, 0.8, 0.78)),
                stubble="full", scalp=(field_scalp(h, front=44), 0.004, fz))
    moustache(h, fz, width=1.4, thick=0.009, droop=22.0)
    brimmed(h, mat("straw", knit, (0.82, 0.7, 0.42), 160.0), crown=(24, 14, 0), off=0.016, ring_w=0.17)

    def pose_a(h):
        stand(h, "standing02", mix=("standing04", 0.3))
        stance(h, narrow=3)
        hand_at(h, "L", "spine01", (0.085, -0.17, -0.09), (1.0, 0.3, -0.6))
        hand_at(h, "R", "spine01", (0.085, -0.17, -0.09), (1.0, 0.3, -0.6))
        h.look(yaw=6, pitch=0)
        fist(h, "L", 50.0)
        fist(h, "R", 50.0)

    def pose_b(h):
        pose_a(h)
        hand_at(h, "R", "head", (0.1, -0.15, 0.085), (1.0, 0.1, -0.3))
        h.look(yaw=2, pitch=8)
        fist(h, "R", 30.0)
    return h, {"a": pose_a, "b": pose_b}


def build_dell():
    """Dell Ranta: retired, keeps a 1968 pickup running. Tall, spare, dry."""
    d = {"head/head-rectangular": 0.6, "nose/nose-scale-vert-incr": 0.5, "nose/nose-hump-incr": 0.4, "chin/chin-height-incr": 0.3}
    d.update(LR("cheek/{}-cheek-volume-decr", 0.6))
    h = person("dell", dict(gender=1.0, age=0.93, weight=0.27, muscle=0.35, height=0.59, race=races(1.0)), d,
               expr={"eyebrows-left-up": 0.5, "mouth-compression": 0.3, "mouth-corner-puller": 0.15})
    navy = mat("windbreaker", cloth, (0.13, 0.2, 0.34), 0.55, 0.3, 0.5)
    wear_suit(h, "male_casualsuit05", {"jacket": navy, "collar": navy,
                                       "top": mat("shirt_check", plaid, (0.8, 0.78, 0.7), (0.5, 0.56, 0.62), scale=40.0),
                                       "pants": mat("khaki", cloth, (0.62, 0.55, 0.4), 0.85, 0.2, 0.35)})
    add_shoes(h, "shoes02", mat("loafer", leather, (0.42, 0.27, 0.16), 0.4))
    white = (0.85, 0.85, 0.83)
    add_face(h, "gray", ("eyebrow010", (0.75, 0.75, 0.72)), lashes=False)
    fz = mat("fuzz_white", fuzz, white, 0.0)
    finish_body(h, mat("skin_dell", skin_mh, (0.88, 0.7, 0.62), age=1.0), scalp=(field_scalp(h, front=40), 0.004, fz))
    moustache(h, fz)
    brimmed(h, mat("cap_green", cloth, (0.16, 0.3, 0.2), 0.8, 0.2, 0.2), crown=(20, 12, -6))
    glasses(h, mat("frames_steel", flat, (0.6, 0.62, 0.65), 0.3, 0.9), lens=mat("lens", glass_mat), size=(0.025, 0.018))

    def pose_a(h):
        stand(h, "standing02", mix=("standing01", 0.35))
        stance(h, narrow=5)
        hand_at(h, "L", "upperleg01", (0.035, -0.1, 0.1), (1.0, 0.7, -0.3))
        hand_at(h, "R", "upperleg01", (0.035, -0.1, 0.1), (1.0, 0.7, -0.3))
        h.lean(pitch=3)
        h.look(yaw=-8, tilt=4)

    def pose_b(h):
        pose_a(h)
        hand_at(h, "R", "shoulder01", (0.07, 0.0, 0.1), (1.0, -0.3, -0.6))
        fist(h, "R", 60.0, thumb=-20.0)
        h.look(yaw=-22, tilt=-4)
    return h, {"a": pose_a, "b": pose_b}


def build_hollis():
    """Hollis, Spoke & Sprocket: young, tall, shop apron, a wrench he talks with."""
    d = {"nose/nose-scale-horiz-incr": 0.3}
    h = person("hollis", dict(gender=1.0, age=0.47, weight=0.3, muscle=0.62, height=0.64, race=races(0.0, 0.0, 1.0)), d,
               expr={"mouth-corner-puller": 0.6, "mouth-elevation": 0.2, "eyebrows-left-up": 0.3, "eyebrows-right-up": 0.3})
    s = wear_suit(h, "male_casualsuit04", {"top": mat("tee_cream", cloth, (0.86, 0.82, 0.72), 0.85),
                                           "pants": mat("denim_blk", denim, (0.13, 0.14, 0.18), (0.25, 0.27, 0.32))})
    ix = mb.rig().index
    canvas = mat("apron", cloth, (0.2, 0.33, 0.25), 0.9, 0.15, 0.5)
    rt = h.h0[ix["root"]]
    zw = rt[2] + 0.06
    apron(h, s, s, canvas, h.h0[ix["spine01"]][2] - 0.01, zw, h.h0[ix["lowerleg01.L"]][2] + 0.06)
    belt(h, s, mat("apron_tie", cloth, (0.15, 0.25, 0.19), 0.9), z=zw, width=0.012, offset=0.011, name="apron_tie")
    add_shoes(h, "shoes05", mat("sneaker_blk", cloth, (0.1, 0.1, 0.11), 0.6, 0.1, 0.1))
    blk = (0.035, 0.03, 0.03)
    add_face(h, "dark", ("eyebrow001", blk), lashes=False)
    # the afro is grown from the scalp: the MakeHuman one is cards that need its (missing) alpha texture
    finish_body(h, mat("skin_hollis", skin_mh, (0.42, 0.28, 0.2), age=0.1, lips=(0.4, 0.2, 0.18), stubble=(0.05, 0.04, 0.04)),
                stubble="full",      # a close-cropped beard, in the skin: a shell this short has a ragged edge
                scalp=(field_scalp(h, front=36, side=2, back=-34, soft=12.0), 0.024, mat("hair_afro", curls, blk), 0.004))
    clumps(h, "afro", mat("hair_afro", curls, blk), field_scalp(h, front=36, side=2, back=-34, soft=12.0))
    wrench(h, "R")
    h.attach(box("rag", (h.h0[ix["upperleg01.L"]][0] + 0.03, rt[1] - 0.11, rt[2] - 0.08), 0.03, 0.012, 0.07,
                 mat("rag", cloth, (0.75, 0.15, 0.12), 0.9)), "root")

    def pose_a(h):
        stand(h, "standing04", mix=("standing02", 0.45))
        stance(h, narrow=3)
        on_hip(h, "L")
        hand_at(h, "R", "upperleg01", (0.14, -0.1, 0.02), (1.0, 0.6, -0.4))
        h.look(yaw=10, tilt=-5)
        fist(h, "R", 55.0)

    def pose_b(h):
        pose_a(h)
        hand_at(h, "R", "shoulder01", (0.1, -0.24, -0.1), (1.0, 0.4, -0.8))
        h.look(yaw=4, pitch=-4, tilt=4)
        fist(h, "R", 55.0)
    return h, {"a": pose_a, "b": pose_b}


def build_driver():
    """The trapped driver on TV Highway: office clothes, tie pulled loose, holding a hurt arm."""
    h = person("driver", dict(gender=1.0, age=0.6, weight=0.62, muscle=0.45, height=0.5, race=races(0.6, 0.25, 0.15)),
               LR("eyes/{}-eye-bag-incr", 0.4),
               expr={"eyebrows-left-inner-up": 0.9, "eyebrows-right-inner-up": 0.9, "mouth-depression": 0.5, "eye-left-slit": 0.3,
                     "eye-right-slit": 0.3, "mouth-retraction": 0.3})
    s = wear_suit(h, "male_casualsuit03", {"top": mat("shirt_white", cloth, (0.9, 0.9, 0.92), 0.8),
                                           "pants": mat("slacks_gray", cloth, (0.27, 0.28, 0.31), 0.8, 0.25, 0.3)})
    ix = mb.rig().index
    nk = h.h0[ix["neck01"]]
    sp = h.h0[ix["spine02"]]
    strip_over(h, s, "tie", mat("tie", cloth, (0.6, 0.1, 0.12), 0.6, 0.4, 0.2),
               lambda v: (v[:, 1] < sp[1] - 0.02) & (v[:, 2] < nk[2] - 0.07) & (v[:, 2] > h.h0[ix["spine05"]][2] + 0.02),
               offset=0.007, band=(0, 0.008, 0.024, False))
    undershirt(h, tee_white())
    add_shoes(h, "shoes02", mat("shoe_blk", leather, (0.07, 0.06, 0.06), 0.35))
    blk = (0.06, 0.05, 0.04)
    add_face(h, "brown", ("eyebrow001", blk), lashes=False)
    add_hair(h, "short04", mat("hair_blk2", hair_mh, blk, 0.2))
    finish_body(h, mat("skin_driver", skin_mh, (0.7, 0.5, 0.37), age=0.4, stubble=(0.12, 0.1, 0.09)), stubble="full")

    def pose_a(h):
        stand(h, "standing02", mix=("standing01", 0.3))
        stance(h, narrow=4)
        h.lean(pitch=9, roll=4)
        hand_at(h, "L", "upperleg01", (0.04, -0.14, 0.14), (1.0, 0.5, -0.5))
        j = h.J("upperarm02.L")
        h.arm_ik("R", (j[0] - 0.035, j[1] - 0.05, j[2] - 0.04), pole=(-1.0, 0.3, -0.9))
        h.look(yaw=8, pitch=10, tilt=6)
        fist(h, "R", 35.0)

    def pose_b(h):
        pose_a(h)
        h.look(yaw=-6, pitch=-6, tilt=2)
        h.lean(pitch=-4)
    return h, {"a": pose_a, "b": pose_b}


def build_phone():
    """A woman on TV Highway holding her phone up for a signal that is not coming back."""
    h = person("phone", dict(gender=0.0, age=0.5, weight=0.45, muscle=0.4, height=0.55, race=races(0.45, 0.4, 0.15)),
               expr={"eyebrows-left-inner-up": 0.7, "eyebrows-right-inner-up": 0.7, "mouth-depression": 0.3, "mouth-parling": 0.3})
    wear_suit(h, "female_elegantsuit01", {"top": mat("blouse_plum", cloth, (0.5, 0.2, 0.38), 0.7, 0.3, 0.3),
                                          "skirt": mat("skirt_char", cloth, (0.2, 0.2, 0.23), 0.8, 0.25, 0.3)})
    add_shoes(h, "shoes02", mat("shoe_blk", leather, (0.07, 0.06, 0.06), 0.35))
    blk = (0.05, 0.04, 0.035)
    add_face(h, "dark", ("eyebrow002", blk))
    add_hair(h, "long01", mat("hair_blk3", hair_mh, blk, 0.0))
    finish_body(h, mat("skin_phone", skin_mh, (0.66, 0.46, 0.33)))

    def pose_a(h):
        stand(h, "standing02", mix=("standing01", 0.4))
        stance(h, narrow=6)
        hand_at(h, "R", "shoulder01", (0.1, -0.22, 0.42), (1.0, 0.2, -0.6))
        on_hip(h, "L")
        h.look(yaw=-14, pitch=-22)
        h.lean(pitch=-4)
        fist(h, "R", 30.0)

    def pose_b(h):
        pose_a(h)
        hand_at(h, "R", "spine01", (0.05, -0.27, -0.03), (1.0, 0.5, -0.7))
        hand_at(h, "L", "spine01", (0.02, -0.26, -0.07), (1.0, 0.5, -0.7))
        h.look(yaw=-4, pitch=20)
        h.lean(pitch=5)
        fist(h, "R", 30.0)

    pose_a(h)
    slab(h, "R", "phone", mat("phone", flat, (0.05, 0.05, 0.06), 0.3), to=h.J("head") + np.array((0, 0.0, 0.08)),
         face=mat("screen", emissive, (0.55, 0.75, 1.0), 1.6), off=(-0.01, -0.02, 0.075))
    return h, {"a": pose_a, "b": pose_b}


# ---- the people you may have to fight (column 3 is the strike)
ANGRY = {"eyebrows-left-down": 0.9, "eyebrows-right-down": 0.9, "mouth-compression": 0.5, "nose-left-elevation": 0.5,
         "nose-right-elevation": 0.5}


def guard(h, w=0.4):
    stand(h, "fight03", mix=("standing02", w))


def build_siphon():
    """Siphon man: hood up, a hose over his shoulder and a pistol he hopes not to use."""
    h = person("siphon", dict(gender=1.0, age=0.48, weight=0.36, muscle=0.5, height=0.55, race=races(0.75, 0.25)),
               LR("cheek/{}-cheek-volume-decr", 0.5), expr=ANGRY)
    hd = mat("hoodie_wine", knit, (0.36, 0.1, 0.12), 60.0)
    s = wear_suit(h, "male_casualsuit02", {"top": hd, "pants": mat("jeans_gray", denim, (0.25, 0.26, 0.28), (0.45, 0.46, 0.5))},
                  inflate=0.004)
    hood_up(h, hd)
    add_shoes(h, "shoes05", mat("sneaker_gry", cloth, (0.45, 0.45, 0.45), 0.6, 0.1, 0.1))
    add_face(h, "hazel", ("eyebrow001", DARK), lashes=False)
    finish_body(h, mat("skin_siphon", skin_mh, (0.84, 0.64, 0.54), age=0.3, stubble=(0.15, 0.11, 0.08)), stubble="full",
                scalp=(field_scalp(h, front=36), 0.005, mat("fuzz_dk", fuzz, (0.13, 0.09, 0.06), 0.0)))
    # the siphon hose, coiled and worn across the body from the left shoulder to the right hip
    ix = mb.rig().index
    sh = h.h0[ix["upperarm01.L"]]
    zc = h.h0[ix["spine02"]][2] - 0.03
    yf, yb = torso_front(h, s, zc, 0.1), torso_back(h, s, zc, 0.1)
    c = np.array((0.0, (yf + yb) / 2, zc))
    up = np.array((sh[0] - 0.07, c[1], sh[2] + 0.03)) - c
    rb = float(np.linalg.norm(up))
    up = up / rb
    nrm = np.cross((0.0, 1.0, 0.0), up)
    hose = mat("hose", flat, (0.2, 0.55, 0.22), 0.4)
    for k, dr in ((-1, 0.0), (0, 0.012), (1, 0.0)):
        h.attach(ring("hose%d" % k, c + nrm * 0.024 * k, (0, 1, 0), up, (yb - yf) / 2 + 0.026 + dr, rb + 0.012 + dr, 0.013, hose, seg=32),
                 "spine02")
    pistol(h, "R")

    def pose_a(h):
        guard(h, 0.55)
        c = h.J("spine04")
        h.arm_ik("R", (-0.1, c[1] - 0.3, c[2] + 0.06), pole=(-1.0, 0.5, -0.6))
        h.arm_ik("L", (-0.02, c[1] - 0.29, c[2] + 0.03), pole=(1.0, 0.5, -0.6))
        h.look(yaw=4)
        fist(h, "R", 55.0)

    def pose_b(h):
        guard(h, 0.4)
        s_ = h.J("upperarm01.R")
        h.arm_ik("R", (s_[0] + 0.1, s_[1] - 0.6, s_[2] + 0.0), pole=(-1.0, 0.2, -0.8))
        h.arm_ik("L", (s_[0] + 0.14, s_[1] - 0.5, s_[2] - 0.04), pole=(1.0, 0.3, -0.8))
        h.look(yaw=-4, pitch=2)
        fist(h, "R", 55.0)
    return h, {"a": pose_a, "b": pose_b}


def build_cans():
    """Can carrier: hi-vis vest from some job that stopped, a fuel can in one hand, a knife in the other."""
    h = person("cans", dict(gender=1.0, age=0.68, weight=0.72, muscle=0.6, height=0.5, race=races(0.5, 0.0, 0.5)),
               expr={"eyebrows-left-down": 0.6, "eyebrows-right-down": 0.6, "mouth-depression": 0.4})
    s = wear_suit(h, "male_casualsuit04", {"top": mat("tee_char", cloth, (0.22, 0.22, 0.24), 0.85),
                                           "pants": mat("canvas_work", cloth, (0.38, 0.28, 0.17), 0.85, 0.2, 0.45)})
    ix = mb.rig().index
    z0, z1 = h.h0[ix["spine05"]][2] - 0.03, h.h0[ix["neck01"]][2]
    vest_over(h, s, "hivis", mat("hivis_vest", hivis_vest, z0, z1), offset=0.013, piece="top", open_front=0.02, hem=z0, solid=0.003,
              armhole=True, top=z1 - 0.03)
    add_shoes(h, "shoes04", mat("boot_brn", leather, (0.27, 0.16, 0.09), 0.55))
    gry = (0.4, 0.38, 0.36)
    add_face(h, "dark", ("eyebrow001", (0.1, 0.09, 0.08)), lashes=False)
    finish_body(h, mat("skin_cans", skin_mh, (0.55, 0.38, 0.28), age=0.6, stubble=gry), stubble="full",
                beard=("goatee", 0.01, mat("fuzz_gry", fuzz, gry, 0.5)))
    beanie(h, mat("beanie_org", knit, (0.72, 0.3, 0.07), 150.0), cuff=mat("beanie_org2", knit, (0.6, 0.24, 0.06), 150.0))
    knife(h, "R")

    def pose_a(h):
        guard(h, 0.7)
        hand_at(h, "L", "upperleg01", (0.1, -0.02, 0.0), (1.0, 0.6, -0.2))
        hand_at(h, "R", "upperleg01", (0.17, -0.2, 0.12), (1.0, 0.5, -0.5))
        h.lean(roll=-4)
        fist(h, "L", 60.0)
        fist(h, "R", 55.0)

    def pose_b(h):
        guard(h, 0.45)
        hand_at(h, "L", "upperleg01", (0.12, 0.0, 0.02), (1.0, 0.6, -0.2))
        hand_at(h, "R", "shoulder01", (-0.1, -0.5, -0.12), (1.0, 0.3, -0.7))
        h.lean(pitch=8, yaw=14)
        fist(h, "L", 60.0)
        fist(h, "R", 55.0)

    pose_a(h)
    jerrycan(h, "L")
    return h, {"a": pose_a, "b": pose_b}


def build_knife():
    """Man with a knife: leather jacket, watch cap, a blade held low. He has done this before."""
    d = {"head/head-square": 0.5, "chin/chin-width-incr": 0.5, "forehead/forehead-nubian-incr": 0.3}
    h = person("knife", dict(gender=1.0, age=0.55, weight=0.55, muscle=0.8, height=0.56, race=races(1.0)), d, expr=ANGRY)
    lea = mat("jacket_blk", leather, (0.09, 0.08, 0.08), 0.45)
    wear_suit(h, "male_casualsuit05", {"jacket": lea, "collar": lea, "top": mat("hood_gray", knit, (0.4, 0.4, 0.42), 70.0),
                                       "pants": mat("cargo", cloth, (0.26, 0.26, 0.2), 0.85, 0.2, 0.45)})
    add_shoes(h, "shoes03", mat("boot_blk", leather, (0.07, 0.06, 0.06), 0.5))
    add_face(h, "gray", ("eyebrow001", DARK), lashes=False)
    finish_body(h, mat("skin_knife", skin_mh, (0.82, 0.62, 0.52), age=0.45, stubble=(0.14, 0.1, 0.08)), stubble="full")
    beanie(h, mat("beanie_blk", knit, (0.1, 0.1, 0.12), 150.0), line=(20, 10, -16), cuff=mat("beanie_blk2", knit, (0.16, 0.16, 0.19), 150.0))
    knife(h, "R")

    def pose_a(h):
        guard(h, 0.35)
        hand_at(h, "R", "spine03", (0.2, -0.3, -0.04), (1.0, 0.5, -0.6))
        hand_at(h, "L", "spine01", (0.15, -0.26, -0.04), (1.0, 0.4, -0.8))
        fist(h, "R", 55.0)

    def pose_b(h):
        stand(h, "fight01", mix=("fight03", 0.45))
        hand_at(h, "R", "shoulder01", (-0.06, -0.58, -0.08), (1.0, 0.2, -0.8))
        fist(h, "R", 55.0)
    return h, {"a": pose_a, "b": pose_b}


def build_prybar():
    """Man with a pry bar: coveralls, big shoulders, the bar held across him like a gate."""
    h = person("prybar", dict(gender=1.0, age=0.6, weight=0.78, muscle=0.85, height=0.6, race=races(0.8, 0.2)),
               {"head/head-round": 0.4, "neck/neck-scale-horiz-incr": 0.5}, expr=ANGRY)
    wear_suit(h, "male_worksuit01", {"overalls": mat("coverall", cloth, (0.16, 0.22, 0.34), 0.85, 0.2, 0.5),
                                     "top": mat("tee_char", cloth, (0.22, 0.22, 0.24), 0.85),
                                     "buttons": mat("brass", flat, (0.75, 0.6, 0.3), 0.3, 0.9)})
    add_shoes(h, "shoes04", mat("boot_blk", leather, (0.07, 0.06, 0.06), 0.5))
    brn = (0.2, 0.13, 0.08)
    add_face(h, "brown", ("eyebrow001", brn), lashes=False)
    fz = mat("fuzz_brn", fuzz, brn, 0.1)
    finish_body(h, mat("skin_prybar", skin_mh, (0.86, 0.65, 0.55), age=0.4, stubble=brn),
                beard=("full", 0.012, fz), scalp=(field_scalp(h, front=40), 0.004, fz))

    def pose_a(h):
        guard(h, 0.6)
        hand_at(h, "R", "upperleg01", (0.1, -0.2, 0.14), (1.0, 0.5, -0.5))
        hand_at(h, "L", "spine01", (0.14, -0.27, -0.06), (1.0, 0.4, -0.7))
        fist(h, "R", 55.0)
        fist(h, "L", 55.0)

    def pose_b(h):
        guard(h, 0.35)
        h.lean(pitch=8, yaw=-14)
        h.solve()
        hand_at(h, "R", "spine03", (0.12, -0.26, 0.08), (1.0, 0.5, -0.5))
        hand_at(h, "L", "spine01", (0.02, -0.5, -0.04), (1.0, 0.3, -0.7))
        aim_wrist(h, "R", h.D[mb.rig().index["wrist.R"]] @ h.bar_dir, h.J("wrist.L") - h.J("wrist.R"))
        h.look(yaw=8, pitch=-6)
        fist(h, "R", 55.0)
        fist(h, "L", 55.0)

    pose_a(h)
    a, b = V(h.J("wrist.R")), V(h.J("wrist.L"))
    d = (b - a).normalized()
    h.bar_dir = h.D[mb.rig().index["wrist.R"]].T @ np.array(d)
    iron = mat("iron", flat, (0.2, 0.2, 0.22), 0.45, 0.8)
    off = V((0, -0.035, 0.0))
    h.attach_posed(tube("bar", [a - d * 0.2 + off, b + d * 0.22 + off, b + d * 0.27 + off + V((0, -0.04, 0.02))], 0.012, iron, seg=8), "wrist.R")
    return h, {"a": pose_a, "b": pose_b}


def build_kid():
    """Hungry kid: thirteen, a hoodie two sizes too big, no business being here."""
    h = person("kid", dict(gender=1.0, age=0.3, weight=0.2, muscle=0.3, height=0.5, race=races(0.5, 0.2, 0.3)),
               LR("cheek/{}-cheek-volume-decr", 0.6),
               expr={"eyebrows-left-inner-up": 1.0, "eyebrows-right-inner-up": 1.0, "mouth-depression": 0.5, "eye-left-opened-up": 0.5,
                     "eye-right-opened-up": 0.5})
    hd = mat("hoodie_green", knit, (0.25, 0.36, 0.27), 60.0)
    s = wear_suit(h, "male_casualsuit02", {"top": hd, "pants": mat("jeans_dirty", denim, (0.3, 0.32, 0.36), (0.5, 0.5, 0.48))},
                  inflate=0.012)
    hood_down(h, s, hd)
    add_shoes(h, "shoes06", mat("sneaker_gry", cloth, (0.45, 0.45, 0.45), 0.6, 0.1, 0.1))
    add_face(h, "brown", ("eyebrow001", DARK), lashes=False)
    add_hair(h, "short03", mat("hair_kid", hair_mh, (0.1, 0.07, 0.05)))
    finish_body(h, mat("skin_kid", skin_mh, (0.72, 0.52, 0.4)))

    def pose_a(h):
        stand(h, "standing02", mix=("standing01", 0.3))
        stance(h, narrow=7)
        h.lean(pitch=12)
        h.solve()
        c = h.J("spine04")
        h.arm_ik("R", (0.035, c[1] - 0.15, c[2] + 0.07), pole=(-1.0, 0.3, -0.9))
        h.arm_ik("L", (-0.03, c[1] - 0.18, c[2] + 0.02), pole=(1.0, 0.3, -0.9))
        h.look(yaw=6, pitch=2)
        fist(h, "R", 45.0)
        fist(h, "L", 45.0)

    def pose_b(h):
        guard(h, 0.5)
        h.lean(pitch=6)
        hand_at(h, "R", "spine01", (0.14, -0.26, -0.02), (1.0, 0.4, -0.8))
        hand_at(h, "L", "spine01", (0.12, -0.3, 0.02), (1.0, 0.4, -0.8))
        fist(h, "R", 70.0)
        fist(h, "L", 70.0)
    return h, {"a": pose_a, "b": pose_b}


def build_thief():
    """Thief with a bar: denim jacket, loot on his back, the bar riding his shoulder."""
    h = person("thief", dict(gender=1.0, age=0.42, weight=0.45, muscle=0.6, height=0.58, race=races(0.3, 0.6, 0.1)),
               expr={"eyebrows-left-down": 0.7, "eyebrows-right-down": 0.5, "mouth-corner-puller": 0.2, "mouth-compression": 0.3})
    dn = mat("denim_jkt", denim, (0.28, 0.36, 0.5), (0.5, 0.57, 0.68))
    s = wear_suit(h, "male_casualsuit05", {"jacket": dn, "collar": dn, "top": mat("tee_blk", cloth, (0.09, 0.09, 0.1), 0.85),
                                           "pants": mat("pants_blk", cloth, (0.12, 0.12, 0.14), 0.85, 0.2, 0.4)})
    add_shoes(h, "shoes03", mat("boot_blk", leather, (0.07, 0.06, 0.06), 0.5))
    blk = (0.05, 0.045, 0.04)
    add_face(h, "dark", ("eyebrow001", blk), lashes=False)
    add_hair(h, "short03", mat("hair_blk", hair_mh, blk, 0.25))
    finish_body(h, mat("skin_thief", skin_mh, (0.8, 0.62, 0.46), age=0.2))
    backpack(h, s, mat("pack_blk", cloth, (0.12, 0.12, 0.13), 0.7, 0.2, 0.3), mat("strap", flat, (0.08, 0.08, 0.08), 0.7),
             size=(0.14, 0.085, 0.2), layer="outfit")

    def pose_a(h):
        guard(h, 0.65)
        hand_at(h, "R", "shoulder01", (0.0, -0.17, -0.07), (1.0, 0.3, -0.9))
        on_hip(h, "L")
        h.look(yaw=6, tilt=-4)
        fist(h, "R", 55.0)

    def pose_b(h):
        stand(h, "fight01", mix=("fight03", 0.5))
        hand_at(h, "R", "spine01", (0.12, -0.5, 0.08), (1.0, 0.2, -0.8))
        fist(h, "R", 55.0)

    pose_a(h)
    a = V(h.J("wrist.R")) + V((0, -0.03, 0.0))
    iron = mat("iron", flat, (0.2, 0.2, 0.22), 0.45, 0.8)
    h.attach_posed(tube("bar", [a + V((0.01, -0.06, -0.14)), a, a + V((-0.02, 0.26, 0.3)), a + V((-0.02, 0.3, 0.36)) + V((0, 0.04, -0.03))],
                        0.012, iron, seg=8), "wrist.R")
    return h, {"a": pose_a, "b": pose_b}


def build_lookout():
    """Lookout: the one watching the road. Cap, binoculars, a hand shading her eyes."""
    h = person("lookout", dict(gender=0.0, age=0.5, weight=0.38, muscle=0.6, height=0.6, race=races(0.8, 0.1, 0.1)),
               LR("cheek/{}-cheek-bones-incr", 0.4),
               expr={"eye-left-slit": 0.4, "eye-right-slit": 0.4, "eyebrows-left-down": 0.5, "eyebrows-right-down": 0.5, "mouth-compression": 0.3})
    wb = mat("shell_teal", cloth, (0.12, 0.36, 0.38), 0.5, 0.3, 0.5)
    s = wear_suit(h, "male_casualsuit05", {"jacket": wb, "collar": wb, "top": mat("tee_blk", cloth, (0.09, 0.09, 0.1), 0.85),
                                           "pants": mat("cargo_tan", cloth, (0.45, 0.39, 0.28), 0.85, 0.2, 0.45)})
    add_shoes(h, "shoes03", mat("boot_brn", leather, (0.27, 0.16, 0.09), 0.55))
    brn = (0.32, 0.2, 0.1)
    add_face(h, "green", ("eyebrow002", brn))
    L = h.lm
    add_hair(h, "ponytail01", mat("hair_lookout", hair_mh, brn), keep=lambda p: p[2] < L["brow"] + 0.05 or p[1] > L["skull"][1] + 0.05)
    finish_body(h, mat("skin_lookout", skin_mh, (0.88, 0.68, 0.56), age=0.3, freckles=0.5))
    brimmed(h, mat("cap_gray", cloth, (0.3, 0.31, 0.33), 0.8, 0.2, 0.2), crown=(20, 12, 2), off=0.016)
    ix = mb.rig().index
    zc = h.h0[ix["spine02"]][2] + 0.05
    yf = torso_front(h, s, zc)
    blk = mat("binoc", flat, (0.06, 0.06, 0.07), 0.4)
    for sg in (1, -1):
        h.attach(tube("binoc%d" % sg, [(sg * 0.022, yf - 0.012, zc + 0.03), (sg * 0.026, yf - 0.02, zc - 0.05)], [0.016, 0.022], blk, seg=10), "spine01")
    knife(h, "R")

    def pose_a(h):
        guard(h, 0.7)
        hand_at(h, "L", "head", (0.095, -0.13, 0.075), (1.0, 0.1, -0.3))
        hand_at(h, "R", "upperleg01", (0.15, -0.12, 0.08), (1.0, 0.6, -0.4))
        h.relax("L")
        h.look(yaw=-8, pitch=-4)
        fist(h, "R", 55.0)

    def pose_b(h):
        guard(h, 0.4)
        h.lean(pitch=2, yaw=12)
        h.solve()
        hand_at(h, "R", "shoulder01", (-0.08, -0.52, -0.1), (1.0, 0.2, -0.8))
        hand_at(h, "L", "spine01", (0.16, -0.24, -0.04), (1.0, 0.4, -0.8))
        h.look(yaw=-8, pitch=-12)
        fist(h, "R", 55.0)
    return h, {"a": pose_a, "b": pose_b}


class Static:
    """Something that is not a person but uses a person's sheet (the range targets)."""

    def __init__(self, objs):
        self.objs = objs
        self.root_shift = np.zeros(3)

    def build(self):
        return self

    def layer_objects(self):
        return {"outfit": self.objs}

    def get_pose(self):
        return None

    def set_pose(self, L):
        pass

    def apply(self):
        pass


def build_target():
    """Arlo's range: a paper silhouette stapled to scrap plywood on two stakes."""
    ply = mat("ply", flat, (0.62, 0.5, 0.33), 0.8)
    paper = mat("target_paper", flat, (0.88, 0.85, 0.74), 0.8)
    ink = mat("target_ink", flat, (0.06, 0.06, 0.07), 0.8)
    red = mat("target_red", flat, (0.75, 0.1, 0.08), 0.7)
    objs = [box("board", (0, 0, 1.0), 0.012, 0.27, 0.4, ply, subsurf=0),
            box("paper", (0.014, 0, 1.02), 0.002, 0.23, 0.35, paper, subsurf=0)]
    for sg in (1, -1):
        objs.append(box("stake%d" % sg, (-0.03, sg * 0.2, 0.55), 0.015, 0.022, 0.55, ply, subsurf=0))
    objs.append(ellipsoid("sil_body", (0.017, 0, 0.9), 0.002, 0.17, 0.22, ink, subsurf=0))
    objs.append(ellipsoid("sil_head", (0.017, 0, 1.21), 0.002, 0.075, 0.09, ink, subsurf=0))
    objs.append(ring("ring1", (0.02, 0, 0.95), (0, 1, 0), (0, 0, 1), 0.07, 0.07, 0.006, red, seg=20, tseg=4))
    objs.append(ellipsoid("bull", (0.02, 0, 0.95), 0.002, 0.022, 0.022, red, subsurf=0))
    for o in objs:
        o.parent = ROOT_OBJ
    return Static(objs), {"static": None}


CAST = {
    "hero_n": dict(build=lambda: build_hero("n"), layered=True),
    "hero_f": dict(build=lambda: build_hero("f"), layered=True),
    "hero_m": dict(build=lambda: build_hero("m"), layered=True),
    "partner": dict(build=build_partner, layered=True, walk="LR"),
    "teen": dict(build=build_teen, layered=True, walk="LR"),
    "child": dict(build=build_child, layered=True),
    "elder": dict(build=build_elder, layered=True, walk="LR"),
    "ruth": dict(build=build_ruth),
    "arlo": dict(build=build_arlo),
    "teo": dict(build=build_teo),
    "inez": dict(build=build_inez),
    "hank": dict(build=build_hank),
    "dell": dict(build=build_dell),
    "hollis": dict(build=build_hollis),
    "driver": dict(build=build_driver),
    "phone": dict(build=build_phone),
    "siphon": dict(build=build_siphon, walk="LR"),
    "cans": dict(build=build_cans, walk="LR"),
    "knife": dict(build=build_knife, walk="LR"),
    "prybar": dict(build=build_prybar, walk="LR"),
    "kid": dict(build=build_kid, walk="LR"),
    "thief": dict(build=build_thief, walk="LR"),
    "lookout": dict(build=build_lookout, walk="R"),
    "target": dict(build=build_target),
}


FACES = ["ruth", "arlo", "teo", "inez", "hank", "dell", "hollis", "driver", "partner", "teen", "child", "elder",
         "hero_f", "hero_m", "hero_n"]


# ------------------------------------------------------------------ scene and render
def facing_angle(f):
    """World yaw (radians, about +Z from +X) for screen facing row f."""
    a = math.radians(45 * f)
    R = Vector((-1, 1, 0)) / math.sqrt(2)    # screen right on the ground
    D = Vector((1, 1, 0)) / math.sqrt(2)     # screen down (toward the viewer)
    d = R * math.cos(a) + D * math.sin(a)
    return math.atan2(d.y, d.x)


def setup(W=CELL_W, H=CELL_H, ss=SS, foot=(FOOT_X, FOOT_Y), samples=None):
    global ROOT_OBJ
    MATS.clear()
    _IMAGES.clear()
    scene = rh.new_scene(W, H)
    if os.environ.get("PEOPLE_THREADS"):      # several renders side by side: one thread each beats sharing
        scene.render.threads_mode = "FIXED"
        scene.render.threads = int(os.environ["PEOPLE_THREADS"])
    scene.cycles.samples = samples or SAMPLES
    scene.render.filter_size = 1.2
    sun, cam = rh.lights_and_camera(scene, W)
    # frames are taller than wide: fit the ortho width, not the larger side
    cam.data.sensor_fit = "HORIZONTAL"
    cam.data.ortho_scale = W / (rh.PX_PER_UNIT * ss)
    g = bpy.data.objects["ground"]
    bpy.data.objects.remove(g, do_unlink=True)
    bpy.ops.mesh.primitive_cylinder_add(radius=0.75 * M, depth=0.02, vertices=48, location=(0, 0, -0.01))
    g = bpy.context.object
    g.name = "ground"
    g.is_shadow_catcher = True
    g.data.materials.append(rh.flat("g", (0.3, 0.3, 0.3)))
    # a soft rim from behind so dark clothes keep their silhouette
    rim = bpy.data.objects.new("rim", bpy.data.lights.new("rim", "SUN"))
    rim.data.energy = 0.45
    rim.data.angle = math.radians(20)
    bpy.context.collection.objects.link(rim)
    anchor = Vector((0, 0, 0))
    el = math.radians(30)
    d = 40
    pos = anchor + Vector((math.cos(el) * d / math.sqrt(2), math.cos(el) * d / math.sqrt(2), math.sin(el) * d))
    rh.aim(cam, pos, anchor)
    rh.aim(sun, anchor + Vector((10, 4, 14)), anchor)
    rh.aim(rim, anchor + Vector((-12, -6, 9)), anchor)
    cam.data.shift_x = cam.data.shift_y = 0.0
    bpy.context.view_layer.update()
    v = world_to_camera_view(scene, cam, anchor)
    cam.data.shift_x = v.x - foot[0] / W
    cam.data.shift_y = (v.y - (1 - foot[1] / H)) * H / W
    ROOT_OBJ = bpy.data.objects.new("root", None)
    bpy.context.collection.objects.link(ROOT_OBJ)
    ROOT_OBJ.scale = (M, M, M)
    return scene, g


def _below(bone):
    """A bone and everything hanging off it (indices)."""
    r = mb.rig()
    root = r.index[bone]
    par = [r.index[r.bones[b]["parent"]] if r.bones[b].get("parent") else -1 for b in r.order]
    out = {root}
    for i in range(len(par)):          # parents come first in the order
        if par[i] in out:
            out.add(i)
    return sorted(out)


def carry_walk(h, phase, La, sides):
    """A walk for someone with their hands full: legs, hips and spine from the walk cycle,
    the arms on `sides` and the head as they are in the standing pose La."""
    walk_pose(h, phase)
    keep = _below("neck01")
    for s_ in "LR":
        if s_ in sides:
            keep += _below("clavicle." + s_)
    for i in keep:
        h.L[i] = La[i]
    h.solve()


def frames_for(h, poses, walk=None):
    """The sheet's columns as poses (arrays of bone rotations): the standing pose and its
    gesture, then (walk = which arms keep their standing pose) one walk cycle."""
    out = []
    if "static" in poses:
        return [None]
    if "walk" in poses:
        poses["idle"](h)
        out.append(h.get_pose())
        for k in range(WALK):
            poses["walk"](h, k / WALK)
            out.append(h.get_pose())
    else:
        poses["a"](h)
        La = h.get_pose()
        poses["b"](h)
        Lb = h.get_pose()
        out = [La if t == 0.0 else Lb if t == 1.0 else h.blend(La, Lb, t) for t in FIDGET]
        if walk:
            for k in range(WALK):
                carry_walk(h, k / WALK, La, walk)
                out.append(h.get_pose())
    return out


def suffixes(name, lo=None):
    if not CAST[name].get("layered"):
        return [""]
    return ["_body", "_outfit", "_item"] if (lo is None or "item" in lo) else ["_body", "_outfit"]


def passes_for(name, lo):
    """[(sheet suffix, visible layers, holdout layers, with the ground shadow)]"""
    if not CAST[name].get("layered"):
        return [("", set(lo), set(), True)]
    out = [("_body", {"body"}, set(), False), ("_outfit", {"body", "outfit"}, {"body"}, True)]
    if "item" in lo:
        out.append(("_item", {"body", "outfit", "item"}, {"body", "outfit"}, False))
    return out


def _whole(path):
    """Is this a complete image file (a render that was not cut short)?"""
    try:
        Image.open(path).load()
        return True
    except Exception:
        return False


def render_look(name):
    scene, ground = setup()
    nmat = normal_mat()
    h, poses = CAST[name]["build"]()
    h.build()
    frames = frames_for(h, poses, CAST[name].get("walk"))
    lo = h.layer_objects()
    cols = [int(c) for c in os.environ.get("PEOPLE_COLS", "").split(",") if c] or range(len(frames))
    cols = [c for c in cols if c < len(frames)]
    rows = [int(c) for c in os.environ.get("PEOPLE_ROWS", "").split(",") if c] or range(ROWS)
    for col in cols:
        h.set_pose(frames[col])
        h.root_shift[:] = 0
        h.apply()
        for f in rows:
            ROOT_OBJ.rotation_euler = (0, 0, facing_angle(f))
            for suffix, vis, holdout, shadow in passes_for(name, lo):
                for LL, objs in lo.items():
                    for o in objs:
                        o.hide_render = LL not in vis
                        o.is_holdout = LL in holdout
                ground.hide_render = not shadow
                base = os.path.join(CACHE, "%s%s_%d_%d" % (name, suffix, f, col))
                if os.environ.get("PEOPLE_RESUME") and _whole(base + ".png") and _whole(base + "_n.png"):
                    continue
                scene.render.filepath = base + ".png"
                scene.cycles.samples = SAMPLES
                scene.cycles.use_denoising = True
                scene.view_settings.view_transform = "Standard"
                scene.view_layers[0].material_override = None
                bpy.ops.render.render(write_still=True)
                ground.hide_render = True
                scene.render.filepath = base + "_n.png"
                scene.cycles.samples = 8
                scene.cycles.use_denoising = False
                scene.view_settings.view_transform = "Raw"
                scene.view_layers[0].material_override = nmat
                bpy.ops.render.render(write_still=True)
        print("rendered", name, "col", col, flush=True)
    kind = "walk" if "walk" in poses else ("static" if "static" in poses else "fidget")
    json.dump({"layers": [p[0] for p in passes_for(name, lo)], "kind": kind}, open(os.path.join(CACHE, name + ".json"), "w"))


def anims_for(name, kind):
    """name -> (first column, count). The hero's sheet is the standing pose then the walk."""
    if kind == "walk":
        return {"idle": (0, 1), "walk": (1, WALK)}
    anims = {"idle": (0, 1 if kind == "static" else len(FIDGET))}
    if kind == "fidget" and CAST[name].get("walk"):
        anims["walk"] = (len(FIDGET), WALK)
    return anims


def _load_cells(name, suf, cols):
    out = {}
    for f in range(ROWS):
        for col in cols:
            base = os.path.join(CACHE, "%s%s_%d_%d" % (name, suf, f, col))
            if not os.path.exists(base + ".png") or not os.path.exists(base + "_n.png"):
                return None
            a = np.asarray(Image.open(base + ".png").convert("RGBA")).copy()
            # the denoiser leaves a faint haze of alpha far from the figure: cut it, or nothing trims
            a[..., 3] = np.clip((a[..., 3].astype(np.float32) - 12.0) * (255.0 / 243.0), 0, 255).astype(np.uint8)
            out[(f, col)] = (a, np.asarray(Image.open(base + "_n.png").convert("RGBA")))
    return out


def _half(n):
    """Halve a normal sheet, averaging only the covered pixels so edges do not darken."""
    a = n[..., 3:4].astype(np.float32)
    rgb = n[..., :3].astype(np.float32) * a
    H, W = n.shape[0] // 2, n.shape[1] // 2
    sa = a.reshape(H, 2, W, 2, 1).sum((1, 3))
    srgb = rgb.reshape(H, 2, W, 2, 3).sum((1, 3))
    out = np.zeros((H, W, 4), np.float32)
    out[..., :3] = np.where(sa > 0, srgb / np.maximum(sa, 1e-6), (128.0, 128.0, 255.0))
    out[..., 3] = sa[..., 0] / 4.0
    return np.clip(out + 0.5, 0, 255).astype(np.uint8)


# where the shadow-catching disc of ground is in the render frame
_yy, _xx = np.mgrid[0:CELL_H, 0:CELL_W]
DISC = ((_xx - FOOT_X) / (0.75 * M * rh.PX_PER_UNIT * SS + 3)) ** 2 + ((_yy - FOOT_Y) / (0.375 * M * rh.PX_PER_UNIT * SS + 3)) ** 2 <= 1.0


def pack(name):
    """Trim the look's cached frames to their shared bounding box and write the sheets:
    one for the standing pose and its gesture, one for the walk if it has a walk of its
    own (each trimmed to what it needs). Normal maps are written at half size."""
    meta_p = os.path.join(CACHE, name + ".json")
    if not os.path.exists(meta_p):
        return None
    meta = json.load(open(meta_p))
    anims = anims_for(name, meta["kind"])
    # group the columns into sheets: the hero's walk shares the standing sheet
    if meta["kind"] == "walk":
        sheets = {"": list(range(1 + WALK))}
    else:
        sheets = {"": list(range(*[anims["idle"][0], anims["idle"][0] + anims["idle"][1]]))}
        if "walk" in anims:
            sheets["_walk"] = list(range(anims["walk"][0], anims["walk"][0] + anims["walk"][1]))
    info = dict(rows=ROWS, layers=meta["layers"], kind=meta["kind"])
    os.makedirs(OUT_DIR, exist_ok=True)
    for file, cols in sheets.items():
        layers = {}
        for suf in meta["layers"]:
            layers[suf] = _load_cells(name, suf, cols)
            if layers[suf] is None:
                return None
        # The ground shadow comes out of the figure's sheet: it is soft, so it goes in its own
        # sheet at half size, and the figure's cells no longer have to be wide enough to hold it.
        # The normal pass has no ground in it, so its alpha is the figure alone.
        shadow = {}
        for suf, cells in layers.items():
            for key, (a, n) in cells.items():
                ca, na = a[..., 3].astype(np.int32), n[..., 3].astype(np.int32)
                if suf in ("", "_outfit"):
                    # one pixel wider than the figure, so its soft outline is not taken for shadow
                    wide = np.asarray(Image.fromarray(na.astype(np.uint8)).filter(ImageFilter.MaxFilter(3))).astype(np.int32)
                    sh = np.clip(ca - wide, 0, 255).astype(np.uint8)
                    sh[~DISC] = 0
                    grown = sh
                    for _ in range(2):      # run the shadow in under the feet so no gap shows at the shoes
                        grown = np.asarray(Image.fromarray(grown).filter(ImageFilter.MaxFilter(7)))
                    shadow[key] = np.where(wide > 0, grown, sh) * DISC
                a[..., 3] = np.minimum(ca, na).astype(np.uint8)

        def box(alphas):
            x0, y0, x1, y1 = CELL_W, CELL_H, 0, 0
            for al in alphas:
                ys, xs = np.nonzero(al > 3)
                if len(xs):
                    x0, y0, x1, y1 = min(x0, xs.min()), min(y0, ys.min()), max(x1, xs.max() + 1), max(y1, ys.max() + 1)
            pad = 5
            x0, y0 = max(0, x0 - pad), max(0, y0 - pad)
            x1, y1 = min(CELL_W, x1 + pad), min(CELL_H, y1 + pad)
            cw, ch = (x1 - x0 + 3) // 4 * 4, (y1 - y0 + 3) // 4 * 4
            return int(x0), int(y0), int(cw), int(ch)

        def clear_edge(c, m=3):     # so mipmaps and linear filtering never pull in the next cell
            c[:m] = 0
            c[-m:] = 0
            c[:, :m] = 0
            c[:, -m:] = 0
            return c

        def cut(src, x0, y0, cw, ch):
            out = np.zeros((ch, cw) + src.shape[2:], src.dtype)
            part = src[y0:y0 + ch, x0:x0 + cw]
            out[:part.shape[0], :part.shape[1]] = part
            return out

        x0, y0, cw, ch = box(a[..., 3] for cells in layers.values() for a, _n in cells.values())
        nc = len(cols)
        for suf, cells in layers.items():
            img = np.zeros((ch * ROWS, cw * nc, 4), np.float32)
            nrm = np.zeros((ch * ROWS, cw * nc, 4), np.uint8)
            for f in range(ROWS):
                for k, col in enumerate(cols):
                    a, n = cells[(f, col)]
                    aa = cut(a, x0, y0, cw, ch).astype(np.float32)
                    aa[..., 3] = clear_edge(aa[..., 3])
                    nn = cut(n, x0, y0, cw, ch)
                    nn[..., 3] = aa[..., 3].astype(np.uint8)
                    img[f * ch:(f + 1) * ch, k * cw:(k + 1) * cw] = aa
                    nrm[f * ch:(f + 1) * ch, k * cw:(k + 1) * cw] = nn
            if suf == "_body":
                # grey light -> red channel brightness for Gfx.skin_material
                lum = img[..., 0] * 0.3 + img[..., 1] * 0.59 + img[..., 2] * 0.11
                solid = img[..., 3] > 200
                ref = np.percentile(lum[solid], 99) if solid.any() else 255.0
                v = np.clip(lum / ref * 255.0, 0, 255)
                img[..., 0] = img[..., 1] = img[..., 2] = v
            Image.fromarray(img.astype(np.uint8), "RGBA").save(os.path.join(OUT_DIR, name + suf + file + ".png"), optimize=True)
            Image.fromarray(_half(nrm), "RGBA").save(os.path.join(OUT_DIR, name + suf + file + "_n.png"), optimize=True)
        dims = dict(file=file, cols=nc, cw=cw, ch=ch, fx=int(FOOT_X - x0), fy=int(FOOT_Y - y0))
        # the shadow sheet: same columns and rows, its own trim, half size
        sx0, sy0, scw, sch = box(shadow.values())
        sh_img = np.zeros((sch * ROWS, scw * nc), np.float32)
        for f in range(ROWS):
            for k, col in enumerate(cols):
                sh_img[f * sch:(f + 1) * sch, k * scw:(k + 1) * scw] = clear_edge(cut(shadow[(f, col)], sx0, sy0, scw, sch).astype(np.float32), 4)
        hh = sh_img.reshape(sch * ROWS // 2, 2, scw * nc // 2, 2).mean((1, 3))
        out = np.zeros(hh.shape + (4,), np.uint8)
        out[..., 3] = np.clip(hh + 0.5, 0, 255).astype(np.uint8)
        Image.fromarray(out, "RGBA").save(os.path.join(OUT_DIR, name + file + "_shadow.png"), optimize=True)
        dims["shadow"] = dict(cw=scw // 2, ch=sch // 2, fx=(FOOT_X - sx0) // 2, fy=(FOOT_Y - sy0) // 2)
        for an, (first, n) in anims.items():
            if first in cols:
                info[an] = dict(dims, first=cols.index(first), n=n)
    print("packed", name, {k: v for k, v in info.items() if k in ("idle", "walk")}, flush=True)
    return info


def write_index(infos):
    os.makedirs(OUT_DIR, exist_ok=True)
    p = os.path.join(OUT_DIR, "people.json")
    idx = json.load(open(p)) if os.path.exists(p) else {}
    idx.update(infos)
    json.dump(idx, open(p, "w"), indent=1, sort_keys=True)


def lineup(names):
    """Big previews for looking at the art: each look in its poses, from a few sides."""
    global SAMPLES
    out = os.environ.get("LINEUP_OUT", CACHE)
    ss = float(os.environ.get("LINEUP_SS", "4"))
    fs = [int(c) for c in os.environ.get("LINEUP_F", "2,1").split(",")]
    which = os.environ.get("LINEUP_POSE", "a").split(",")
    W, H = int(CELL_W * ss / 2), int(CELL_H * ss / 2)
    for name in names:
        scene, ground = setup(W, H, ss, (int(FOOT_X * ss / 2), int(FOOT_Y * ss / 2)), samples=SAMPLES)
        h, poses = CAST[name]["build"]()
        h.build()
        tiles = []
        for pk in which:
            if "static" in poses:
                if pk != which[0]:
                    continue
            elif pk.startswith("w"):
                poses["walk"](h, float(pk[1:]) / WALK)
            elif pk in poses:
                poses[pk](h)
            elif pk == "a" and "idle" in poses:
                poses["idle"](h)
            else:
                continue
            h.root_shift[:] = 0
            h.apply()
            for f in fs:
                ROOT_OBJ.rotation_euler = (0, 0, facing_angle(f))
                scene.render.filepath = os.path.join(out, "lineup_tmp.png")
                bpy.ops.render.render(write_still=True)
                tiles.append(Image.open(scene.render.filepath).convert("RGBA"))
        sheet = Image.new("RGBA", (W * len(tiles), H), (58, 62, 58, 255))
        for i, t in enumerate(tiles):
            sheet.alpha_composite(t, (W * i, 0))
        sheet.save(os.path.join(out, "lineup_%s.png" % name))
        print("lineup", name, flush=True)


def portraits(names, size=(512, 600), out=None, final=False):
    """Head-and-shoulders renders for the dialogue box."""
    out = out or os.environ.get("LINEUP_OUT", CACHE)
    W, H = size
    for name in names:
        scene, ground = setup(W, H, 2, (W // 2, H - 10), samples=max(SAMPLES, 64))
        h, poses = CAST[name]["build"]()
        h.build()
        (poses.get("portrait") or poses.get("a") or poses["idle"])(h)
        ix = mb.rig().index
        for b in ("neck01", "neck02", "neck03", "head"):
            h.L[ix[b]] = I3
        h.look(yaw=float(os.environ.get("PORTRAIT_YAW", "0")), pitch=-3)
        h.root_shift[:] = 0
        h.apply()
        ground.hide_render = True
        ROOT_OBJ.rotation_euler = (0, 0, -math.pi / 2)     # the character now faces world -Y
        bpy.context.view_layer.update()
        hd = h.bone_point("head", 0.42)
        head = Vector((ROOT_OBJ.matrix_world @ h.root.matrix_local) @ Vector(hd.tolist()))
        cam, sun, rim = scene.camera, bpy.data.objects["sun"], bpy.data.objects["rim"]
        a = math.radians(-90 + 18)
        e = math.radians(6)
        rh.aim(cam, head + Vector((math.cos(e) * math.cos(a), math.cos(e) * math.sin(a), math.sin(e))) * 10, head)
        cam.data.shift_x = 0.0
        cam.data.shift_y = float(os.environ.get("PORTRAIT_SHIFT", "-0.09"))
        cam.data.ortho_scale = float(os.environ.get("PORTRAIT_SCALE", "0.38")) * M * HEAD
        rh.aim(sun, head + Vector((-6, -9, 8)), head)
        sun.data.energy = 2.6
        sun.data.angle = math.radians(12)
        rh.aim(rim, head + Vector((7, 6, 5)), head)
        rim.data.energy = 1.2
        lo = h.layer_objects()
        for suffix, vis, holdout, _shadow in passes_for(name, lo):
            if suffix == "_item":
                continue
            for LL, objs in lo.items():
                for o in objs:
                    o.hide_render = LL not in vis and not (suffix == "_outfit" and LL == "item")
                    o.is_holdout = LL in holdout
            scene.render.filepath = os.path.join(out, "%s_%s%s.png" % ("face" if final else "portrait", name, suffix))
            bpy.ops.render.render(write_still=True)
            if final and suffix == "_body":
                # grey light -> red channel brightness for Gfx.skin_material, as in the sheets
                img = np.asarray(Image.open(scene.render.filepath).convert("RGBA")).astype(np.float32)
                lum = img[..., 0] * 0.3 + img[..., 1] * 0.59 + img[..., 2] * 0.11
                solid = img[..., 3] > 200
                ref = np.percentile(lum[solid], 99) if solid.any() else 255.0
                img[..., 0] = img[..., 1] = img[..., 2] = np.clip(lum / ref * 255.0, 0, 255)
                Image.fromarray(img.astype(np.uint8), "RGBA").save(scene.render.filepath, optimize=True)
        print("portrait", name, flush=True)


def info(names):
    """Heights and how each look sits in the render frame (sheet pixels over every column and facing)."""
    el = math.radians(30)
    R = np.array((-1, 1, 0)) / math.sqrt(2)
    U = np.array((-math.sin(el) / math.sqrt(2), -math.sin(el) / math.sqrt(2), math.cos(el)))
    k = rh.PX_PER_UNIT * SS
    for name in names:
        setup()
        h, poses = CAST[name]["build"]()
        h.build()
        lo, hi = np.array((1e9, 1e9)), np.array((-1e9, -1e9))
        for L in frames_for(h, poses, CAST[name].get("walk")):
            if L is None:
                continue
            h.set_pose(L)
            h.root_shift[:] = 0
            h.apply()
            for f in range(ROWS):
                ROOT_OBJ.rotation_euler = (0, 0, facing_angle(f))
                bpy.context.view_layer.update()
                for objs in h.layer_objects().values():
                    for o in objs:
                        me = o.data
                        co = np.empty(len(me.vertices) * 3, np.float32)
                        me.vertices.foreach_get("co", co)
                        w = np.c_[co.reshape(-1, 3), np.ones(len(me.vertices))] @ np.array(o.matrix_world).T
                        px = np.c_[FOOT_X + w[:, :3] @ R * k, FOOT_Y - w[:, :3] @ U * k]
                        lo, hi = np.minimum(lo, px.min(0)), np.maximum(hi, px.max(0))
        print("%-8s height %.2f m  x %4.0f..%4.0f of %d  y %4.0f..%4.0f of %d%s" % (
            name, getattr(h, "rest_height", 0.0), lo[0], hi[0], CELL_W, lo[1], hi[1], CELL_H,
            "   OUT OF FRAME" if lo[0] < 4 or lo[1] < 4 or hi[0] > CELL_W - 4 or hi[1] > CELL_H - 4 else ""), flush=True)


if __name__ == "__main__":
    todo = ONLY or list(CAST)
    if MODE == "info":
        info(todo)
    elif MODE == "lineup":
        lineup(todo)
    elif MODE == "portraits":
        portraits(todo)
    elif MODE == "faces":       # the dialogue box pictures, into assets/people
        os.makedirs(OUT_DIR, exist_ok=True)
        portraits(ONLY or FACES, size=(512, 600), out=OUT_DIR, final=True)
    elif MODE == "sheets":
        for name in todo:
            render_look(name)
    if MODE in ("sheets", "pack") and not os.environ.get("PEOPLE_NOPACK"):
        infos = {}
        for name in CAST:
            info = pack(name)
            if info:
                infos[name] = info
        write_index(infos)
