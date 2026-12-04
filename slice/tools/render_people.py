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
_item; a look that walks and is not the hero has its walk in <look>_walk.png,
and someone you fight has their attack in <look>_strike.png):
  row f   = facing, screen angle f * 45 degrees clockwise from screen right
            (0 right, 2 toward the viewer, 4 left, 6 away);
  columns = poses. A neighbour or one of the family: their own standing pose,
            then five more frames to a second pose (a gesture), played out and
            back by the game. Someone you fight: their stance alone, and a
            strike sheet of six frames posed one by one (wind up, step in, the
            arm coming round, the blow, the carry through, the recovery),
            played once; people.json says which frame the blow lands on. The
            hero: standing, then one 11-frame walk cycle. People who move in a
            fight get the same walk with their hands kept as in their stance.
            The partner, the teen and the elder have a strike sheet as well.
The armed hero (looks hero_<n|f|m>-<pistol|rifle|tool>, listed in people.json
under the hero as "arms"): <hero>_item_<weapon>.png is the standing pose and
walk with the weapon in hand, drawn over the unarmed body and clothes (those
frames are posed exactly as the unarmed ones); a rifle takes both hands, so it
has all its layers (<hero>_<layer>_rifle.png); <hero>_<layer>_strike_<weapon>
is the attack. A shot's "aim" is the frame the game holds before it.
Cells are trimmed to the look's own bounding box (a strike has its own, wider
one). Each sheet has a normal map (<name>_n.png) and the ground shadow as its
own sheet (<name>_shadow.png), both at half size. assets/people/people.json
lists, per look, the layers and for each animation the file, columns, cell
size and foot point; game/person.gd reads it.

Hands. Whatever someone holds is built in the frame of their closed fist
(held_axes) and the fingers are wrapped to its radius (fist, wrap), so it sits
in the grip, not on the wrist; a second hand goes on with fist_on. Before a
frame is rendered clear_hands (class Clear) takes any hand, forearm or held
thing that has ended up inside the body, the clothes or a prop back out along
the surface. "check" runs that over every frame and reports what moved and
anything left in; "hands" renders close-ups of each hand from three sides,
which is where a badly held thing shows (a sprite hides it).
Something held in both hands (a rifle, a handgun with the other hand round the
first) cannot be cleared that way: moving one wrist turns it through the other
hand. Those poses move the whole thing out of the body themselves (placed) and
their columns are checked, not moved (poses["held"]). An empty hand that hits
is punch_fist, MakeHuman's own clenched fist: fist() on an empty hand is hollow.

Layered looks (the hero and the family) keep skin on its own sheet as grey
light that Gfx.skin_material maps onto the chosen skin ramp:
  _body   skin only (red channel = brightness);
  _outfit hair, eyes, clothes and shoes (rendered with the ground shadow,
          which pack() then lifts out), with the body as a holdout so arms in
          front of the shirt cut it;
  _item   pack and flashlight (or the weapon), with body and outfit as holdouts.
Lower layers are rendered whole, so the antialiased edges of an upper layer
always sit on opaque pixels and never leak.

Run: python3 -I tools/render_people.py [samples] [look ...]
     python3 -I tools/render_people.py pack                  re-pack from the cache
     python3 -I tools/render_people.py faces [look ...]      dialogue-box faces
     python3 -I tools/render_people.py lineup [look ...]     big preview strip
     python3 -I tools/render_people.py portraits [look ...]  close-ups to review
     python3 -I tools/render_people.py info [look ...]       heights and frame fit (INFO_COLS=1: by column)
     python3 -I tools/render_people.py check [look ...]      hands and props left inside bodies
     python3 -I tools/render_people.py hands [look ...]      close-ups of the hands (LINEUP_POSE=a,b,c4)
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
from mathutils.bvhtree import BVHTree  # noqa: E402
from bpy_extras.object_utils import world_to_camera_view  # noqa: E402
from PIL import Image, ImageFilter  # noqa: E402

import mh  # noqa: E402
import mhbuild as mb  # noqa: E402
import render_houses as rh  # noqa: E402

ROOT = rh.ROOT
CACHE = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".people_cache")
os.makedirs(CACHE, exist_ok=True)
OUT_DIR = os.environ.get("PEOPLE_OUT") or os.path.join(ROOT, "assets", "people")
MODE = "sheets"
_args = sys.argv[1:]
if _args and _args[0] in ("lineup", "portraits", "faces", "pack", "info", "hands", "check", "atlas"):
    MODE = _args.pop(0)
SAMPLES = int(_args.pop(0)) if _args and _args[0].isdigit() else 48
ONLY = _args
M = 0.73                    # tile units per metre
SS = 2                      # supersample: sheet pixels per screen pixel
CELL_W, CELL_H = 400, 384   # render frame at 2x: room for a lunge or a bar swung overhead; sheets are trimmed tighter
FOOT_X, FOOT_Y = 200, 328
GROUND_R = 0.75             # metres of ground round the feet that catch the shadow. The same in every pose, so a
                            # shadow does not grow when someone lunges; ground also costs far more to render than figure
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
    h.held = {}            # side -> radius of what the fist is closed round (see held_axes)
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


def fist_centre(h, side, r):
    """Rest-pose centre of something of radius r held in the closed fist (it runs along `out`)."""
    c, along, across, nrm = h.hand_axes(side)
    ix = mb.rig().index
    L = float(np.linalg.norm(h.h0[ix["finger3-1." + side]] - h.h0[ix["wrist." + side]]))
    return V(c + nrm * (r + 0.013) + along * (L / 2 - 0.022) - across * 0.006)


def wrap(h, side, r, thumb=None, ease=1.0):
    """Close the fingers round something of radius r held in the fist: each joint turns
    by the arc its finger bone covers on a circle of that radius."""
    ix = mb.rig().index
    R = r + 0.008
    j = [h.h0[ix["finger3-%d.%s" % (k, side)]] for k in (1, 2, 3)]
    seg = [float(np.linalg.norm(j[1] - j[0])), float(np.linalg.norm(j[2] - j[1])), 0.022]
    a = [min(lim, math.degrees(sg / R)) * ease for sg, lim in zip(seg, (86.0, 100.0, 70.0))]
    h.relax(side)
    h.curl(side, a[0], spread=(1.0, a[1] / a[0], a[2] / a[0]),
           thumb=(min(55.0, 8.0 + 0.9 / (R * 100.0) * 50.0) if thumb is None else thumb))


GHOSTS = ("ghost", "stand")


def hold(h, side, obj, layer="outfit"):
    """Put a thing in a hand. Layer "ghost": it is never drawn; it only keeps the hand as it
    was for the thing another sheet shows there (see build_hero). Layer "stand" is the same
    for an attack: the weapon whose attack sheets this one's are drawn over."""
    h.attach(obj, "wrist." + side, layer)
    obj.hide_render = layer in GHOSTS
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
    """Close a hand. Round whatever was put in it (held_axes, slab) it closes to fit that."""
    r = h.held.get(side)
    if isinstance(r, tuple):                 # a slab: the fingers hook its far edge
        h.relax(side)
        h.curl(side, 38.0, spread=(1.0, 1.5, 0.9), thumb=10.0)
    elif r is not None:
        wrap(h, side, r)
    else:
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
    g, out, along, nrm, _R = held_axes(h, side, 0.014)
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


# the game's weapon ids: a Micro 9, a scoped hunting rifle, a pry bar, a .357 revolver, a .22 pistol, an aluminum bat,
# a ZPAP M85, a pump shotgun, a crossbow, a compound bow
HERO_ARMS = ("pistol", "rifle", "tool", "revolver", "pistol22", "bat", "carbine", "shotgun", "crossbow", "bow")
HERO_BOTH = ("rifle", "carbine", "shotgun", "crossbow", "bow")     # carried in both hands: the whole figure is its own


HERO_ITEM = {"pistol": lambda h, s, layer: micro9(h, s, layer=layer),
             "tool": lambda h, s, layer: bar_in_fist(h, s, back=0.1, fwd=0.5, layer=layer, r=0.014),
             "revolver": lambda h, s, layer: revolver(h, s, layer=layer),
             "pistol22": lambda h, s, layer: pistol22(h, s, layer=layer),
             "bat": lambda h, s, layer: bat(h, s, layer=layer)}
HERO_OVER = {"pistol22": "pistol"}          # weapon: the weapon whose attack sheets its own are drawn over


def build_hero(variant="n", weapon=None):
    """The hero, one of three builds. With a weapon (HERO_ARMS) this is the hero as they
    fight: the same person in the same standing pose and walk with the weapon in the hand
    that held the flashlight, and their attack with it."""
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
    if weapon in HERO_BOTH:
        {"rifle": hunting_rifle, "carbine": carbine, "shotgun": shotgun, "crossbow": crossbow, "bow": lambda h, _s, layer: bow(h, layer=layer)}[weapon](h, "R", layer="item")
    elif weapon:
        # A handgun or a bar goes in the hand that held the flashlight. The flashlight is still
        # there, never drawn: it keeps that hand exactly where the unarmed sheets have it (see
        # clear_hands), so standing and walking armed is one more item layer over those sheets.
        flashlight(h, "R", layer="ghost")
        if weapon in HERO_OVER:
            # held and fired exactly as another weapon is: that weapon stands in for it (never drawn) wherever the
            # hands are placed, so its attack is this one drawn over that weapon's sheets
            HERO_ITEM[HERO_OVER[weapon]](h, "R", layer="stand")
        HERO_ITEM[weapon](h, "R", layer="item")
        h.clear_skip = {"carry": ("item", "stand"), None: ("ghost", "item") if weapon in HERO_OVER else ("ghost",)}
    else:
        flashlight(h, "R")

    def idle(h):
        stand(h, "standing02", mix=("standing04", 0.25))
        stance(h, narrow=5, arms_in=7)
        h.look(yaw=-6)
        fist(h, "R")

    def walk(h, ph):
        walk_pose(h, ph)
        fist(h, "R")
    def stood(h):           # the stance a rifle is raised from: no hands yet
        stand(h, "standing02", mix=("standing04", 0.25))
        stance(h, narrow=4)

    def ready(h):           # a rifle takes both hands
        port_arms(h, stood)

    def ready_walk(h, ph):  # and stays in them: the legs walk under it, and the hands find it again for each step
        ready(h)
        carry_walk(h, ph, h.get_pose(), "LR")
        port_hold(h)

    if weapon == "rifle":
        return h, {"idle": ready, "walk": ready_walk, "strike": [lambda h, k=k: aim_rifle(h, stood, k) for k in range(1, 7)], "hit": 4,
                   "aimed": True, "held": ("idle", "walk", "strike")}
    if weapon in HERO_BOTH:
        kit = LONG_KIT.get(weapon)
        shot = (lambda h, k: aim_long(h, stood, k, kit)) if kit else (lambda h, k: shoot_bow(h, stood, k))

        def hands(h):
            if kit:         # a long gun carried low in both hands; an elbow gives way before a forearm turns too far (as key() has it)
                rifle_to(h, kit["carry"][0], grip=kit["carry"][1], pole=kit["carry"][2], left=kit["carry"][3])
                for s_ in "LR":
                    h.solve()
                    if abs(turned(h, s_)) > TURN_MOST:
                        ease_elbow(h, s_)
            else:           # a bow in the left hand alone, the right arm as it hangs or swings, the release in that hand
                bow_side(h)
                wrap(h, "R", h.held["R"])
                clear_hands(h, only="R")

        def low(h):         # the body a little side on behind it
            stood(h)
            h.turn("root", mb.rot("z", -8.0))
            h.lean(yaw=-6)
            h.look(yaw=12)
            hands(h)

        def low_walk(h, ph):
            low(h)
            carry_walk(h, ph, h.get_pose(), "LR" if kit else "L")
            hands(h)
        return h, {"idle": low, "walk": low_walk, "strike": [lambda h, k=k: shot(h, k) for k in range(1, 7)], "hit": kit["hit"] if kit else 4,
                   "aimed": True, "held": ("idle", "walk", "strike")}
    poses = {"idle": idle, "walk": walk}
    if weapon:
        fn = {"pistol": aim_pistol, "tool": chop, "pistol22": aim_pistol, "bat": bat_swing,
              "revolver": lambda h, b, k: aim_pistol(h, b, k, thumb=32.0, kick=((-0.15, -0.46, 0.17), (0.0, -0.9, 0.44)))}[weapon]
        poses.update(carry=True, strike=[lambda h, k=k: fn(h, idle, k) for k in range(1, 7)], hit=3 if weapon == "bat" else 4)
        if weapon in ("pistol", "revolver", "pistol22"):
            poses.update(aimed=True, held=("strike",))
        if weapon == "bat":
            poses.update(held=("strike",))
    return h, poses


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
                             (0.085, yf + 0.004, zc - 0.26), (0.13, yf + 0.03, zc - 0.33)], 0.0022, clear, seg=6), "spine02")

    # her box of index cards sits on the left palm, the fingers up its far side, one end against her
    c0, along, across, nrm = h.hand_axes("L")
    R = Matrix((nrm, along, across)).transposed()
    wood = mat("cardbox", flat, (0.45, 0.3, 0.17), 0.5)
    bc = V(c0 + nrm * (0.014 + 0.04) + along * 0.012 - across * 0.02)
    hold(h, "L", box("cardbox", bc, 0.04, 0.046, 0.066, wood, rot=R, subsurf=0))
    hold(h, "L", box("cards", bc + V(nrm) * 0.043, 0.006, 0.039, 0.058, mat("card", flat, (0.95, 0.94, 0.88), 0.6), rot=R, subsurf=0))
    # and one card, by its lower corner, between her right thumb and forefinger
    c0, along, across, nrm = h.hand_axes("R")
    R = Matrix((nrm, along, across)).transposed()
    ix = mb.rig().index
    tip = h.t0[ix["finger1-3.R"]]
    cc = V(tip + across * 0.03 + along * 0.012 + nrm * 0.004)
    hold(h, "R", box("card", cc, 0.0012, 0.062, 0.038, mat("card", flat, (0.95, 0.94, 0.88), 0.6), rot=R, subsurf=0))

    def pose_a(h):
        stand(h, "standing02")
        h.lean(pitch=-2)
        stance(h, narrow=6)
        h.solve()
        w = h.J("spine04")
        h.arm_ik("L", (0.035, w[1] - 0.2, w[2] + 0.04), pole=(1.0, 0.5, -0.5))
        h.hand_to("L", palm=(-0.15, 0.2, 1.0), fingers=(-0.9, -0.45, 0.0))     # tipped a little toward her: a palm dead level here is past what the forearm turns
        h.arm_ik("R", (-0.17, w[1] - 0.25, w[2] + 0.16), pole=(-1.0, 0.5, -0.5))
        h.hand_to("R", palm=(0.25, 0.75, 0.6), axis=(0.0, -0.45, 0.9))
        h.look(yaw=6, pitch=-2)
        h.relax("L")
        h.curl("L", 62.0, spread=(1.0, 0.25, 0.15), thumb=6.0)
        pinch(h, "R")

    def pose_b(h):          # the card comes up and she reads it
        pose_a(h)
        w = h.J("spine01")
        h.arm_ik("R", (-0.11, w[1] - 0.27, w[2] - 0.02), pole=(-1.0, 0.5, -0.6))
        h.hand_to("R", palm=(0.2, 0.8, 0.55), axis=(0.0, -0.4, 0.92))
        h.look(yaw=-12, pitch=14)
        pinch(h, "R")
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

    mug(h, "R")

    def pose_a(h):
        stand(h, "standing04", mix=("standing02", 0.5))
        stance(h, narrow=3)
        h.lean(pitch=-5)
        h.solve()
        on_hip(h, "L")
        sh = h.J("upperarm01.R")
        h.arm_ik("R", (sh[0] + 0.02, sh[1] - 0.3, sh[2] - 0.25), pole=(-1.0, 0.4, -0.7))
        h.hand_to("R", axis=(0.0, 0.1, 1.0), palm=(1.0, -0.3, 0.0))
        h.look(yaw=8, pitch=-6, tilt=-4)
        fist(h, "R")
        fist(h, "L", 30.0)

    def pose_b(h):          # a pull from the mug
        pose_a(h)
        h.lean(pitch=-3)
        h.look(yaw=-6, pitch=-9, tilt=2)
        h.solve()
        bring(h, "R", h.rim, on_head(h, "mouth") + np.array((0.0, -0.022, -0.012)), (1.0, 0.25, -0.75),
              lambda: h.hand_to("R", axis=(0.0, 0.62, 0.78), palm=(1.0, -0.15, 0.1)))
        fist(h, "R")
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


def on_head(h, name):
    """Where a landmark of the head (h.lm) is in the pose solved now."""
    i = mb.rig().index["head"]
    return h.p[i] + h.D[i] @ (np.asarray(h.lm[name], float) - h.h0[i])


def carried(h, side, rest_pt):
    """Where a point that rides on the hand (given in the rest pose) is in the pose solved now."""
    i = mb.rig().index["wrist." + side]
    return h.p[i] + h.D[i] @ (np.asarray(rest_pt, float) - h.h0[i])


def bring(h, side, rest_pt, target, pole, turn=None, n=4):
    """Put a point that rides on the hand (the lip of a mug, the tip of a blade) at target:
    the wrist goes wherever leaves it there, with the hand turned by turn() each time."""
    sg = 1.0 if side == "L" else -1.0
    target = np.asarray(target, float)
    w = target.copy()
    for _ in range(n):
        h.arm_ik(side, w, pole=(sg * pole[0], pole[1], pole[2]))
        if turn:
            turn()
        w = w + (target - carried(h, side, rest_pt))
    return np.linalg.norm(target - carried(h, side, rest_pt))


def show(h, side, to, up=(0.0, -0.3, 0.95)):
    """Turn a hand so that what lies in it (a phone, a notebook, a card) faces the point `to`, its top along `up`."""
    c = carried(h, side, h.hand_axes(side)[0])
    h.hand_to(side, palm=np.asarray(to, float) - c, axis=up)


def eyes(h):
    return (on_head(h, "lidL") + on_head(h, "lidR")) / 2


def pinch(h, side, index=38.0, rest=62.0, thumb=18.0):
    """Thumb and forefinger closed on something thin, the other fingers curled out of the way."""
    h.relax(side)
    h.curl(side, index, fingers=(2,), spread=(1.0, 1.1, 0.6))
    h.curl(side, rest, fingers=(3, 4, 5), thumb=thumb)


def held_axes(h, side, r=0.012):
    """The rest-pose frame of a fist closed round something of radius r that runs out of
    its thumb side: (centre, out past the thumb, along the fingers, palm normal, a rotation
    whose x is the palm normal, y the fingers and z the way out). Notes r for fist()."""
    _c, along, across, nrm = h.hand_axes(side)
    h.held[side] = r
    return fist_centre(h, side, r), V(across), V(along), V(nrm), Matrix((nrm, along, across)).transposed()


def fist_now(h, side):
    """Where the middle of side's closed fist is in the pose solved now (character space)."""
    i = mb.rig().index["wrist." + side]
    r = h.held.get(side)
    h.solve()
    return h.p[i] + h.D[i] @ (np.array(fist_centre(h, side, r if isinstance(r, float) else 0.012)) - h.h0[i])


def fist_on(h, side, at, d, pole, bend=60.0, palm=None, skew=0.0):
    """Close side's hand on a bar that passes through `at` along d: the thumb side of the
    fist points along d (the palm facing `palm` if given) and the wrist goes wherever puts
    the middle of the fist on the bar (a wrist put on the bar leaves the fist a hand's
    width off it). With skew (and palm) the bar lies across the palm at that slant instead
    of square to the fingers: the hand is turned skew degrees about the way its palm faces,
    as a hand under a rifle's fore-end is, the fingers pointing on ahead."""
    at, d = np.asarray(at, float), _unit(d)
    ax = mb.rot_about(palm, skew) @ d if skew and palm is not None else d
    h.arm_ik(side, at, pole)
    for _ in range(8):
        h.hand_to(side, axis=ax, palm=palm, bend=bend)
        h.nudge_wrist(side, h.J("wrist." + side) + (at - fist_now(h, side)))


def clasp(h, hold, at, r=0.028, curl=24.0):
    """One wrist held in the other hand, in front of the body. `hold` is the hand that does
    the holding. The other wrist goes to `at` from the bottom of the spine (outward for its
    own arm, back (+), up) and its hand hangs from it, palm to the body; the holding hand
    then closes round that wrist from the front.

    Both elbows stay out at the sides and a little forward, so that each forearm lies
    across the front of a hip. An elbow left behind the body, where a hanging arm has it,
    puts the forearm through the belly on its way to the middle. The two hands are then
    taken out of the body as one (placed)."""
    o = "R" if hold == "L" else "L"
    sg = 1.0 if o == "L" else -1.0
    h.solve()
    c = h.J("spine05")

    def place(shift):
        h.arm_ik(o, c + np.array((sg * at[0], at[1], at[2])) + shift, pole=(sg, -0.4, -0.25))
        h.hand_to(o, fingers=(-sg * 0.5, -0.12, -0.86), palm=(-sg * 0.15, 1.0, 0.1))
        h.relax(o)
        h.curl(o, curl, spread=(1.0, 1.0, 0.7), thumb=10.0)
        wr, el = h.J("wrist." + o), h.J("lowerarm01." + o)
        d = _unit(wr - el)
        h.held[hold] = r
        fist_on(h, hold, wr - d * 0.035, -d, (-sg, -0.4, -0.25), palm=(sg * 0.1, 1.0, -0.15))
        wrap(h, hold, r, ease=0.9)
    placed(h, "RL", place)


def radio(h, side="R", layer="outfit"):
    g, out, along, nrm, R = held_axes(h, side, 0.019)
    blk = mat("radio", flat, (0.07, 0.07, 0.08), 0.5)
    hold(h, side, box("radio", g + out * 0.03, 0.015, 0.026, 0.06, mat("radio_body", flat, (0.9, 0.55, 0.08), 0.5), rot=R), layer)
    hold(h, side, tube("aerial", [g + out * 0.08 + along * 0.012, g + out * 0.21 + along * 0.012], 0.004, blk, seg=6), layer)
    hold(h, side, box("radio_face", g + out * 0.062 + nrm * 0.0155, 0.001, 0.016, 0.02,
                      mat("radio_lcd", emissive, (0.5, 0.9, 0.45), 0.6), rot=R, subsurf=0), layer)
    h.mic = np.array(g + out * 0.03 + nrm * 0.016)


def knife(h, side="R", layer="outfit"):
    """A fixed blade in a hammer grip: the blade leaves the fist past the thumb, its edge toward the knuckles."""
    g, out, along, nrm, R = held_axes(h, side, 0.011)
    blk = mat("grip_blk", flat, (0.06, 0.05, 0.05), 0.6)
    hold(h, side, tube("knife_grip", [g - out * 0.055, g + out * 0.05], 0.011, blk, seg=8), layer)
    hold(h, side, box("knife_guard", g + out * 0.053, 0.006, 0.02, 0.004, blk, rot=R, subsurf=0), layer)
    hold(h, side, box("blade", g + out * 0.14, 0.002, 0.014, 0.085, mat("steel", flat, (0.7, 0.72, 0.75), 0.25, 0.95), rot=R, subsurf=0), layer)
    h.blade = np.array(out)


def bar_in_fist(h, side="R", back=0.2, fwd=0.5, layer="outfit", r=0.012):
    """A pry bar through the fist. r over the bar's own 12 mm: the fist closes on a wrap of tape that thick."""
    g, out, along, nrm, R = held_axes(h, side, r)
    iron = mat("iron", flat, (0.2, 0.2, 0.22), 0.45, 0.8)
    if r > 0.0125:
        hold(h, side, tube("bar_tape", [g - out * 0.06, g - out * 0.03, g + out * 0.03, g + out * 0.06], [r - 0.001, r, r, r - 0.001],
                           mat("tape_blk", flat, (0.05, 0.05, 0.05), 0.8), seg=10), layer)
    # four points in a line keep the shaft straight under the smoothing (three bent the whole bar like a sabre);
    # only the last hand's width turns into the claw
    hold(h, side, tube("bar", [g - out * back, g + out * (fwd - 0.16), g + out * (fwd - 0.08), g + out * (fwd - 0.015),
                               g + out * (fwd + 0.035) + along * 0.022, g + out * (fwd + 0.05) + along * 0.05], 0.012, iron, seg=8), layer)
    h.blade = np.array(out)


def wrench(h, side="R", layer="outfit"):
    g, out, along, nrm, R = held_axes(h, side, 0.009)
    st = mat("steel", flat, (0.7, 0.72, 0.75), 0.25, 0.95)
    hold(h, side, box("wrench", g + out * 0.075, 0.004, 0.011, 0.125, st, rot=R), layer)
    hold(h, side, box("wrench_jaw", g + out * 0.21, 0.005, 0.024, 0.022, st, rot=R), layer)


def pistol(h, side="R", layer="outfit"):
    g, out, along, nrm, R = held_axes(h, side, 0.015)
    gun = mat("gun", flat, (0.08, 0.08, 0.09), 0.35, 0.7)
    hold(h, side, box("pistol_grip", g + out * 0.0, 0.011, 0.017, 0.05, gun, rot=R), layer)
    hold(h, side, box("pistol_slide", g + out * 0.055 + along * 0.05, 0.012, 0.075, 0.017, gun, rot=R), layer)


def micro9(h, side="R", layer="item", r=0.014, big=1.25):
    """A Micro 9: a small single-stack 9 mm of the 1911 pattern, all black. The grip runs
    through the fist; the bore runs the way the fingers point.

    It is drawn a quarter longer and taller than life (big): at true size, 15 cm, it is ten
    pixels of sprite and reads as a dark hand, not a handgun. It keeps its true width, and
    the grip its true thickness: the fist that closes on it is the fist of the unarmed
    sheets, and carried at the side a wider slide would sit in the clothes at the hip.
    The slide is a shade lighter and shinier than the frame and the grips so its long
    flat top still catches the light."""
    g, out, along, nrm, R = held_axes(h, side, r)
    k = big
    blk = mat("gun_frame", flat, (0.035, 0.035, 0.04), 0.5, 0.6)
    slide = mat("gun_slide_blk", flat, (0.06, 0.062, 0.07), 0.26, 0.95)
    grips = mat("gun_grips_blk", flat, (0.022, 0.022, 0.024), 0.8)

    def at(o=0.0, a=0.0):                       # a point o over the fist and a along the bore, on the gun's scale
        return g + out * (o * k) + along * (a * k)

    def part(name, c, hx, hy, hz, m, long=k, **kw):     # half sizes: across, along the bore, over the fist
        hold(h, side, box(name, c, hx, hy * long, hz * k, m, rot=R, **kw), layer)
    top = 0.062                                 # the bore's line: a finger's width over the fist
    part("m9_grip", at(-0.004), 0.0095, 0.0155, 0.047, blk, long=1.0)
    part("m9_panels", at(-0.008), 0.0125, 0.0115, 0.032, grips, long=1.0)
    part("m9_frame", at(0.046, 0.024), 0.0105, 0.05, 0.007, blk)
    part("m9_slide", at(top, 0.022), 0.0115, 0.074, 0.0115, slide, bevel=0.25)
    hold(h, side, tube("m9_barrel", [at(top, 0.09), at(top, 0.102)], 0.0055 * k, blk, seg=8), layer)
    part("m9_tang", at(0.05, -0.03), 0.007, 0.012, 0.005, blk)                  # the beavertail over the web of the hand
    part("m9_hammer", at(top + 0.004, -0.058), 0.004, 0.006, 0.008, blk)
    part("m9_rear", at(top + 0.0135, -0.04), 0.006, 0.004, 0.0025, blk, subsurf=0)
    part("m9_front", at(top + 0.0135, 0.086), 0.002, 0.004, 0.0025, blk, subsurf=0)
    # the trigger guard, round the first finger's place ahead of the grip
    hold(h, side, tube("m9_guard", [at(0.04, 0.02), at(0.022, 0.03), at(0.02, 0.048), at(0.04, 0.058)], 0.0028 * k, blk, seg=6), layer)
    h.muzzle = np.array(at(top, 0.102))


RIFLE_RAKE, RIFLE_ROLL = 50.0, 15.0     # how the wrist of a sporter stock lies in the hand (see hunting_rifle)
RIFLE_SLANT = 30.0
RIFLE_BEND = 58.0


def hunting_rifle(h, side="R", layer="item", r=0.019, rake=None, roll=None):
    """A bolt-action hunting rifle with a scope, in a one-piece walnut sporter stock.

    A sporter has no grip standing under it. Behind the action the stock narrows to its
    wrist (the small of the stock) and that is what the hand holds: the web of the thumb on
    top just behind the tang, the thumb over, the lower fingers round the front of the
    curve that runs down to the grip cap, the first finger forward to the trigger. So the
    wrist of the stock runs through the fist, raked `rake` degrees to the bore (a grip that
    stood under the stock would be 90), and the bore lies a little above the hand, not a
    hand's height over it. roll is how far the palm has come round under the stock.

    h.butt is the middle of the butt pad, h.fore where the other hand takes the fore-end
    (h.held["L"] its radius), h.eye where the eye belongs behind the scope, h.grip the
    middle of the hand on the wrist, h.bore and h.rifle_up the way it points and its top:
    all in the rest pose, riding on the hand (see carried, rifle_to)."""
    g, out, along, nrm, _R = held_axes(h, side, r)
    sl = math.radians(RIFLE_SLANT)
    out, along = out * math.cos(sl) + along * math.sin(sl), along * math.cos(sl) - out * math.sin(sl)
    th = math.radians(RIFLE_RAKE if rake is None else rake)
    ps = math.radians(RIFLE_ROLL if roll is None else roll)
    lat = nrm * math.cos(ps) + along * math.sin(ps)        # the rifle's left side
    sq = nrm * math.sin(ps) - along * math.cos(ps)         # square to the wrist of the stock, up and back
    fw = out * math.cos(th) - sq * math.sin(th)            # the way it points
    up = out * math.sin(th) + sq * math.cos(th)            # its top
    R = Matrix((lat, fw, up)).transposed()
    wood = mat("walnut", flat, (0.3, 0.15, 0.07), 0.42)
    steel = mat("blued", flat, (0.055, 0.06, 0.07), 0.32, 0.9)
    blk = mat("scope_blk", flat, (0.03, 0.03, 0.035), 0.5, 0.3)
    pad = mat("pad_blk", flat, (0.04, 0.04, 0.04), 0.9)
    top = 0.058                                 # the bore's line over the middle of the hand

    def at(a=0.0, u=0.0, s_=0.0):               # a point a along the bore from the hand, u over it, s_ to the left
        return g + fw * a + up * u + lat * s_

    def oval(a, mid, hh, hw):                   # a stock section across the bore: its middle, half height, half width
        return (at(a, mid), up, lat, hh, hw)
    bore = at(0.0, top)
    # the wrist, from the grip cap up to the tang: what the hand is closed round
    hold(h, side, sweep("rifle_wrist", [(g + out * s_, sq, lat, hh, hw) for s_, hh, hw in
                                        ((-0.058, 0.0215, 0.018), (-0.03, 0.02, 0.0172), (0.0, 0.0195, 0.017), (0.03, 0.0195, 0.017), (0.062, 0.02, 0.017))],
                        wood, seg=12), layer)
    hold(h, side, sweep("rifle_cap", [(g + out * s_, sq, lat, 0.022, 0.0185) for s_ in (-0.062, -0.058)], pad, seg=12), layer)
    # the butt: the comb runs back level from its nose behind the thumb, the belly drops from the grip cap to the toe
    hold(h, side, sweep("rifle_butt", [oval(-0.25, -0.024, 0.058, 0.0185), oval(-0.17, -0.015, 0.053, 0.0195), oval(-0.095, -0.007, 0.047, 0.0185),
                                       oval(-0.06, -0.007, 0.04, 0.0175), oval(-0.036, -0.013, 0.029, 0.0165)], wood, seg=12), layer)
    hold(h, side, sweep("rifle_pad", [oval(-0.265, -0.024, 0.058, 0.0185), oval(-0.25, -0.024, 0.059, 0.019)], pad, seg=12), layer)
    hold(h, side, sweep("rifle_fore", [oval(0.0, 0.037, 0.017, 0.0165), oval(0.03, 0.04, 0.021, 0.018), oval(0.16, 0.041, 0.02, 0.02),
                                       oval(0.34, 0.044, 0.017, 0.018), oval(0.4, 0.048, 0.013, 0.014)], wood, seg=12), layer)
    hold(h, side, tube("rifle_action", [bore + fw * 0.012, bore + fw * 0.18], 0.0155, steel, seg=10), layer)
    hold(h, side, tube("rifle_barrel", [bore + fw * 0.17, bore + fw * 0.4, bore + fw * 0.6], [0.0115, 0.0095, 0.008], steel, seg=8), layer)
    # the trigger guard, a bow under the stock just ahead of the hand, and the trigger in it
    hold(h, side, tube("rifle_guard", [at(0.04, 0.022), at(0.044, -0.004), at(0.072, -0.011), at(0.097, -0.001), at(0.103, 0.022)], 0.003, steel, seg=6), layer)
    hold(h, side, box("rifle_trigger", at(0.068, 0.009), 0.002, 0.003, 0.009, steel, rot=R, subsurf=0), layer)
    # the bolt handle, down the right side behind the action, over the first finger
    hold(h, side, tube("rifle_bolt", [bore + fw * 0.022 - lat * 0.012, bore + fw * 0.017 - lat * 0.034 - up * 0.016], 0.0045, steel, seg=6), layer)
    hold(h, side, ellipsoid("rifle_knob", bore + fw * 0.016 - lat * 0.038 - up * 0.02, 0.008, 0.008, 0.008, steel, seg=10, rings=6), layer)
    sc = bore + up * 0.052
    hold(h, side, tube("scope", [sc - fw * 0.02, sc + fw * 0.03, sc + fw * 0.045, sc + fw * 0.2, sc + fw * 0.22, sc + fw * 0.28],
                       [0.017, 0.017, 0.0125, 0.0125, 0.02, 0.02], blk, seg=12), layer)
    hold(h, side, box("scope_turret", sc + fw * 0.12 + up * 0.012, 0.008, 0.01, 0.008, blk, rot=R), layer)
    for a_ in (0.065, 0.175):
        hold(h, side, box("scope_ring%d" % int(a_ * 1000), bore + fw * a_ + up * 0.027, 0.012, 0.008, 0.017, blk, rot=R), layer)
    h.butt = np.array(at(-0.265, -0.024))       # 33 cm behind the trigger
    h.fore = np.array(at(0.2, 0.041))           # where the other hand takes the fore-end
    h.eye = np.array(at(-0.12, top + 0.052))    # where the eye sits behind the scope, a hand's breadth off its glass
    h.muzzle = np.array(bore + fw * 0.6)
    h.bore = np.array(fw)
    h.rifle_up = np.array(up)
    h.grip = np.array(g)
    h.held["L"] = 0.021
    h.soft = {"rifle_pad": 0.03, "rifle_butt": 0.03}       # the butt is pulled into the shoulder: it may sink that far into a coat


def mug(h, side="R", layer="outfit"):
    """A steel travel mug, the hand round its middle and its lid at the thumb side."""
    g, out, along, nrm, R = held_axes(h, side, 0.033)
    steel = mat("mug_steel", flat, (0.62, 0.64, 0.66), 0.3, 0.9)
    a, bb = frame_for(out, along)
    hold(h, side, sweep("mug", [(g - out * 0.075, a, bb, 0.029, 0.029), (g + out * 0.07, a, bb, 0.035, 0.035)], steel, seg=14, subsurf=1), layer)
    hold(h, side, sweep("mug_lid", [(g + out * 0.07, a, bb, 0.036, 0.036), (g + out * 0.085, a, bb, 0.033, 0.033)],
                        mat("mug_lid", flat, (0.06, 0.06, 0.06), 0.4), seg=14), layer)
    h.rim = np.array(g + out * 0.085 + nrm * 0.03)      # the lip of the lid on the palm's far side, where he drinks


def cane(h, side="R", length=0.86, layer="outfit"):
    """A walking stick: its handle through the fist, the shaft dropping between the fingers the way the arm points."""
    g, out, along, nrm, R = held_axes(h, side, 0.013)
    wood = mat("cane", flat, (0.5, 0.3, 0.14), 0.4)
    hold(h, side, tube("cane_handle", [g - out * 0.06, g, g + out * 0.055 + along * 0.008], 0.013, wood, seg=8), layer)
    hold(h, side, tube("cane", [g, g + along * length], [0.013, 0.01], wood, seg=8), layer)
    h.blade = np.array(along)
    return g


def slab(h, side, name, material, long=0.07, wide=0.036, thick=0.005, face=None, up=0.02, layer="outfit"):
    """A phone or notebook in the hand: its back on the fingers, which close round its far
    edge, its top at the thumb side and its face the way the palm looks."""
    c0, along, across, nrm = h.hand_axes(side)
    h.held[side] = ("slab", wide)
    R = Matrix((nrm, along, across)).transposed()
    c = V(c0 + nrm * (0.017 + thick) + along * (wide - 0.014) + across * up)
    hold(h, side, box(name, c, thick, wide, long, material, rot=R, subsurf=0), layer)
    if face is not None:
        hold(h, side, box(name + "_face", c + V(nrm) * (thick + 0.001), 0.001, wide * 0.88, long * 0.9, face, rot=R, subsurf=0), layer)


def jerrycan(h, side="L", col=(0.7, 0.1, 0.08), layer="outfit"):
    """A fuel can hanging from the fist by its handle."""
    g, out, along, nrm, R = held_axes(h, side, 0.011)
    red = mat("can_%.2f" % col[0], flat, col, 0.45)
    top = g + along * 0.075
    c = top + along * 0.14
    hold(h, side, box("can", c, 0.06, 0.14, 0.11, red, rot=R), layer)
    hold(h, side, tube("can_handle", [top - out * 0.07, g - out * 0.05 - along * 0.004, g + out * 0.05 - along * 0.004, top + out * 0.07],
                       0.011, red, seg=6), layer)
    hold(h, side, tube("can_spout", [top + out * 0.08, top + out * 0.13 - along * 0.06], 0.014,
                       mat("can_cap", flat, (0.08, 0.08, 0.08), 0.5), seg=6), layer)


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

    def loose(h, side, amount=24.0):
        h.relax(side)
        h.curl(side, amount, spread=(1.0, 1.0, 0.7), thumb=10.0)

    def pose_a(h):          # one wrist held in the other hand, low in front
        stand(h, "standing02", mix=("standing01", 0.3))
        stance(h, narrow=4, arms_in=6)
        h.look(yaw=10, tilt=5)
        clasp(h, "L", (0.055, -0.2, 0.085))

    def across(h):          # the left arm alone: its forearm across her middle, the hand open on the far side
        c = h.J("spine05")
        h.arm_ik("L", c + np.array((0.0, -0.215, 0.11)), pole=(1.0, -0.4, -0.3))
        h.hand_to("L", fingers=(-0.9, 0.1, -0.2), palm=(0.0, 1.0, 0.1))
        loose(h, "L", 18.0)

    def via(h):
        pose_a(h)
        across(h)
        hand_at(h, "R", "shoulder01", (0.1, -0.2, 0.0), (1.0, 0.4, -0.7))
        h.hand_to("R", fingers=(0.25, -0.2, 0.94), palm=(0.6, 0.75, 0.2))      # on its way up it reaches for the neck, it does not dangle
        h.look(yaw=4, pitch=4)
        loose(h, "R", 16.0)

    def pose_b(h):          # a hand to the back of a tired neck
        pose_a(h)
        across(h)
        hand_at(h, "R", "neck01", (0.105, 0.02, 0.06), (1.0, 0.25, 0.5))
        h.look(yaw=-4, pitch=10, tilt=-4)
        h.lean(pitch=3)
        fist(h, "R", 25.0)

    def base(h):
        stand(h, "standing02", mix=("standing01", 0.3))
        stance(h, narrow=4)
    return h, {"a": pose_a, "b": pose_b, "via": [(0.4, via)], "strike": [lambda h, k=k: jab(h, base, k, 0.9) for k in range(1, 7)], "hit": 4}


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
        h.look(yaw=-4, pitch=24)
        h.solve()
        c = h.J("spine02")
        h.arm_ik("R", (-0.1, c[1] - 0.27, c[2] + 0.07), pole=(-1.0, 0.5, -0.7))
        show(h, "R", eyes(h))
        hand_at(h, "L", "upperleg01", (0.11, -0.03, -0.12), (1.0, 0.7, -0.2))
        fist(h, "R")
        fist(h, "L", 25.0)

    def pose_b(h):          # something makes her look up
        pose_a(h)
        c = h.J("spine02")
        h.arm_ik("R", (-0.13, c[1] - 0.24, c[2] - 0.06), pole=(-1.0, 0.5, -0.7))
        h.hand_to("R", palm=(0.2, 0.3, 0.92), axis=(0.0, -0.9, 0.3))
        h.look(yaw=24, pitch=-22, tilt=6)
        fist(h, "R")

    def base(h):
        stand(h, "standing02", mix=("standing01", 0.45))
        stance(h, narrow=5)

    def phone(h, k, th=0.0):        # the phone goes to her chest and stays there, whichever way her chest turns
        hand_with(h, "R", [(0.0, -0.22, -0.14), (0.0, -0.23, -0.15), (-0.01, -0.22, -0.17), (-0.02, -0.2, -0.2),
                           (-0.02, -0.2, -0.2), (-0.01, -0.22, -0.16)][k - 1], (1.0, 0.5, -0.7), th)
        h.hand_to("R", palm=_rz((0.25, 0.5, 0.83), th), axis=_rz((0.6, -0.75, 0.25), th))
        fist(h, "R")

    slab(h, "R", "phone", mat("phone", flat, (0.05, 0.05, 0.06), 0.3), face=mat("screen", emissive, (0.55, 0.75, 1.0), 1.6))
    return h, {"a": pose_a, "b": pose_b, "strike": [lambda h, k=k: swing_fist(h, base, k, 0.85, "L", phone, tight=True) for k in range(1, 7)], "hit": 4}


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
        hand_at(h, "L", "spine01", (0.075, -0.16, -0.05), (1.0, 0.4, -0.6))
        hand_at(h, "R", "spine01", (0.075, -0.16, -0.05), (1.0, 0.4, -0.6))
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
        h.solve()
        hand_at(h, "R", "upperleg01", (0.13, -0.2, 0.02), (1.0, 0.5, -0.5))
        h.hand_to("R", fingers=(-0.04, -0.1, -1.0), axis=(0.1, -1.0, 0.0))        # leaning on it
        hand_at(h, "L", "upperleg01", (0.1, 0.0, -0.1), (1.0, 0.6, -0.3))
        h.look(yaw=6, pitch=-8)
        fist(h, "R")
        fist(h, "L", 25.0)

    def pose_b(h):          # and pointing with it
        pose_a(h)
        h.lean(pitch=-5)
        h.solve()
        hand_at(h, "R", "upperleg01", (0.14, -0.3, 0.2), (1.0, 0.5, -0.7))
        h.hand_to("R", fingers=(-0.1, -0.86, -0.5), axis=(0.0, -0.5, 0.86))
        h.look(yaw=-8, pitch=-8, tilt=-4)
        fist(h, "R")

    h.held["R"] = 0.013
    pose_a(h)
    h.apply()
    g = carried(h, "R", fist_centre(h, "R", 0.013))
    d = h.D[mb.rig().index["wrist.R"]] @ h.hand_axes("R")[1]
    cane(h, "R", length=float(g[2] / max(0.5, -d[2])))

    def base(h):
        stand(h, "standing02")
        stance(h, narrow=6)
        h.lean(pitch=7)
        h.solve()
    return h, {"a": pose_a, "b": pose_b, "strike": [lambda h, k=k: cane_blow(h, base, k) for k in range(1, 7)], "hit": 4}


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
    # the coil hangs a finger's depth off his chest, so the hand that steadies it can close round the front strand
    coil, ry, rz = np.array((sh[0] - 0.035, sh[1] - 0.02, sh[2] - 0.2)), 0.13, 0.22
    h.attach(ring("coax", tuple(coil), (0, 1, 0), (0, 0, 1), ry, rz, 0.016,
                  mat("coax", flat, (0.05, 0.05, 0.05), 0.45), seg=28), "spine01")
    t = math.radians(180.0 - 12.0)
    grab = coil + np.array((0.0, math.cos(t) * ry, math.sin(t) * rz))
    up = _unit((0.0, math.sin(t) * ry, -math.cos(t) * rz))
    h.held["L"] = 0.016
    h.grips = {"L": ("coax",)}

    def pose_a(h):
        stand(h, "standing02", mix=("standing04", 0.5))
        stance(h, narrow=4)
        on_hip(h, "R")
        h.look(yaw=-10, tilt=-5)
        h.solve()
        sp = ix["spine01"]
        # the hand lies over the strand and holds it to his chest: palm in, fingers round its far side
        fist_on(h, "L", h.p[sp] + h.D[sp] @ (grab - h.h0[sp]), h.D[sp] @ up, (1.0, 0.2, -0.5), palm=(-0.25, 1.0, 0.0))
        fist(h, "L")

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
        h.look(yaw=-14, pitch=4, tilt=-10)
        h.solve()
        hand_at(h, "R", "shoulder01", (0.05, -0.22, -0.02), (1.0, 0.4, -0.8))       # listening: the radio up by her shoulder
        h.hand_to("R", axis=(-0.1, 0.1, 1.0), palm=(0.7, 0.7, 0.0))
        hand_at(h, "L", "spine03", (0.12, -0.24, 0.04), (1.0, 0.5, -0.6))
        h.hand_to("L", palm=(-0.2, 0.35, 0.9), axis=(0.0, -0.85, 0.5))
        fist(h, "R")
        fist(h, "L")

    def pose_b(h):          # she keys it and reads a call sign off the notebook
        pose_a(h)
        h.look(yaw=8, pitch=12, tilt=0)
        h.solve()
        bring(h, "R", h.mic, on_head(h, "mouth") + np.array((-0.02, -0.07, -0.02)), (1.0, 0.3, -0.7),
              lambda: h.hand_to("R", axis=(-0.15, 0.2, 0.95), palm=(0.35, 0.9, 0.15)))
        hand_at(h, "L", "spine02", (0.1, -0.27, 0.07), (1.0, 0.5, -0.6))
        show(h, "L", eyes(h), up=(0.0, -0.6, 0.8))
        fist(h, "R")
        fist(h, "L")

    slab(h, "L", "notebook", mat("notebook", flat, (0.12, 0.25, 0.2), 0.6), long=0.075, wide=0.05, thick=0.008,
         face=mat("paper", flat, (0.93, 0.92, 0.85), 0.7), up=0.01)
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
        for s_, sg in (("L", 1.0), ("R", -1.0)):        # thumbs hooked in the bib's sides, fists on his chest
            hand_at(h, s_, "spine02", (0.1, -0.2, 0.03), (1.0, 0.45, -0.55))
            h.hand_to(s_, axis=(-sg * 0.35, 0.25, 0.9), palm=(-sg * 0.55, 0.8, -0.1))
        h.look(yaw=6, pitch=0)
        fist(h, "L", 62.0, thumb=-8.0)
        fist(h, "R", 62.0, thumb=-8.0)

    def via(h):             # the hand comes off his chest and out before it goes up
        pose_a(h)
        hand_at(h, "R", "shoulder01", (0.1, -0.3, 0.02), (1.0, 0.3, -0.7))
        h.look(yaw=4, pitch=4)
        fist(h, "R", 30.0)

    def pose_b(h):          # two fingers to the brim of his hat
        pose_a(h)
        e = on_head(h, "lidR")
        h.arm_ik("R", (e[0] - 0.075, e[1] - 0.085, e[2] + 0.03), pole=(-1.0, 0.1, -0.35))
        h.hand_to("R", fingers=(0.75, 0.1, 0.65), palm=(0.2, 0.6, -0.75))
        h.look(yaw=2, pitch=8)
        fist(h, "R", 22.0)
    return h, {"a": pose_a, "b": pose_b, "via": [(0.4, via)]}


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
        hand_at(h, "R", "upperleg01", (0.16, -0.07, -0.05), (1.0, 0.7, -0.3))
        h.hand_to("R", axis=(-0.15, -0.75, -0.6), palm=(1.0, 0.0, -0.2))
        h.look(yaw=10, tilt=-5)
        fist(h, "R")

    def via(h):             # the wrench swings out and round, clear of the apron
        pose_a(h)
        hand_at(h, "R", "upperleg01", (0.2, -0.26, 0.16), (1.0, 0.5, -0.5))
        h.hand_to("R", axis=(-0.2, -0.9, 0.3), palm=(1.0, 0.0, 0.0))
        h.look(yaw=8, tilt=-2)
        fist(h, "R")

    def pose_b(h):          # making a point with it
        pose_a(h)
        hand_at(h, "R", "shoulder01", (0.12, -0.34, -0.1), (1.0, 0.35, -0.8))
        h.hand_to("R", axis=(-0.15, -0.45, 0.88), palm=(1.0, 0.1, 0.0))
        h.look(yaw=4, pitch=-4, tilt=4)
        fist(h, "R")
    return h, {"a": pose_a, "b": pose_b, "via": [(0.45, via)]}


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

    def hurt(h, pitch):
        """He holds the hurt arm to him: its wrist in front of his middle, his good hand round it."""
        stand(h, "standing02", mix=("standing01", 0.3))
        stance(h, narrow=4)
        h.lean(pitch=pitch, roll=4)

    def pose_a(h):
        hurt(h, 9)
        h.look(yaw=8, pitch=10, tilt=6)
        clasp(h, "R", (0.05, -0.215, 0.13), curl=32.0)

    def pose_b(h):
        hurt(h, 5)
        h.look(yaw=8, pitch=10, tilt=6)
        h.look(yaw=-6, pitch=-6, tilt=2)
        clasp(h, "R", (0.05, -0.215, 0.13), curl=32.0)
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
        h.lean(pitch=-4)
        h.look(yaw=-14, pitch=-22)
        h.solve()
        hand_at(h, "R", "shoulder01", (0.1, -0.24, 0.4), (1.0, 0.2, -0.6))        # held up for a signal
        show(h, "R", eyes(h), up=(0.0, 0.0, 1.0))
        on_hip(h, "L")
        fist(h, "R")
        fist(h, "L", 30.0)

    def pose_b(h):          # and brought down to look: nothing
        pose_a(h)
        h.lean(pitch=5)
        h.look(yaw=-6, pitch=22)
        h.solve()
        hand_at(h, "R", "spine01", (0.1, -0.29, -0.05), (1.0, 0.5, -0.7))
        show(h, "R", eyes(h))
        fist(h, "R")

    slab(h, "R", "phone", mat("phone", flat, (0.05, 0.05, 0.06), 0.3), face=mat("screen", emissive, (0.55, 0.75, 1.0), 1.6))
    return h, {"a": pose_a, "b": pose_b}


# ---- the people you may have to fight: a stance, then a strike of six frames (see slash, chop, swing_fist)
ANGRY = {"eyebrows-left-down": 0.9, "eyebrows-right-down": 0.9, "mouth-compression": 0.5, "nose-left-elevation": 0.5,
         "nose-right-elevation": 0.5}


def guard(h, w=0.4):
    stand(h, "fight03", mix=("standing02", w))


def lunge(h, base, fwd=0.0, drop=0.0, step=0.0, lift=0.0, yaw=0.0, pitch=0.0, roll=0.0, lead="R", side=0.0, hips=0.0,
          plant=False, back=0.0, pivot=0.0):
    """One moment of a step in, from the fighting stance base(h) sets: the hips are fwd
    metres ahead of where they stood and drop lower, the leading foot step metres ahead
    of its place (lift off the ground while it travels) and the other foot where it was;
    the trunk is turned yaw to the left and bent pitch forward. hips turns the whole body
    to the left on its feet first (a bladed stance: the feet turn with it where they stand).

    plant keeps the feet pointing where they stood while the hips turn over them, which is
    how a blow is wound up and thrown: the pelvis turns, the knees give, and the shoulders
    turn further on top (yaw). back puts the rear foot that far behind its place (the
    weight goes back on it before the blow) and pivot turns it that share of the hips'
    turn (it comes round on its ball as the blow goes through)."""
    base(h)
    h.solve()
    ix = mb.rig().index
    feet = {s_: h.J("foot." + s_) for s_ in "LR"}
    flat = {s_: h.D[ix["foot." + s_]].copy() for s_ in "LR"}
    if hips:
        h.turn("root", mb.rot("z", hips))
        h.solve()
    h.lean(pitch=pitch, yaw=yaw, roll=roll)
    h.root_shift[:] = (side, -fwd, -drop)
    sg = 1.0 if lead == "L" else -1.0
    rear = "L" if lead == "R" else "R"
    h.leg_ik(lead, feet[lead] + np.array((0.0, -step, lift)), pole=(sg * 0.25, -1.0, 0.1), foot=flat[lead] if plant else None)
    h.leg_ik(rear, feet[rear] + np.array((0.0, back, 0.0)), pole=(-sg * 0.6, -1.0, 0.0),
             foot=mb.rot("z", pivot * hips) @ flat[rear] if plant else None)


STOOD = (0.0, 0.0, 0.0, 0.0, 0.0)


def footing(h, base, lead="L", hips=0.0, yaw=0.0, pitch=0.0, roll=0.0, fwd=0.0, drop=0.0, side=0.0, hinge=0.0,
            front=STOOD, rear=STOOD, knees=(0.0, 0.0), apart=0.1):
    """One moment of a blow thrown from the ground up, from the stance base(h) sets.

    The pelvis: its middle (between the hip joints) is fwd metres ahead of where it stood,
    side to the left and drop lower; it is turned hips degrees to the left and tipped hinge
    forward. The trunk over it is turned yaw further (the shoulders are hips + yaw round),
    bent pitch forward and roll to the left. A blow is thrown hips first: they lead and the
    shoulders are dragged round after them, so hips and yaw are given apart.

    A foot is (outward, ahead, up, toes out, heel): the ball of the foot that far from where
    it stood, the toes turned that many degrees outward, and the heel lifted that many
    degrees with the ball and the toes still on the ground: a foot that turns under a body
    turns on its ball, heel up. front is the foot on the side `lead`, rear the other. Each
    knee goes the way its toes point (knees: degrees further outward, front and rear).

    Distances are for a leg of 75 cm and scaled to this person's. Nobody throws anything
    off feet that are together: each foot starts at least `apart` out from under the middle
    of the pelvis, wherever the stance had it."""
    base(h)
    h.solve()
    ix = mb.rig().index
    was = {}
    for s_ in "LR":
        ft = ix["foot." + s_]
        toes = [i for n, i in ix.items() if n.startswith("toe") and n.endswith("-1." + s_)]
        was[s_] = (h.p[ft].copy(), h.D[ft].copy(), np.mean([h.p[i] for i in toes], axis=0), [(i, h.D[i].copy()) for i in toes])
    hip = lambda: (h.p[ix["upperleg01.L"]] + h.p[ix["upperleg01.R"]]) / 2
    mid = hip()
    j = [ix[n + ".L"] for n in ("upperleg01", "lowerleg01", "foot")]
    leg = float(np.linalg.norm(h.h0[j[1]] - h.h0[j[0]]) + np.linalg.norm(h.h0[j[2]] - h.h0[j[1]]))
    k = leg / 0.75
    if hips or hinge:
        h.turn("root", mb.rot("z", hips) @ mb.rot("x", hinge))
    h.lean(pitch=pitch, yaw=yaw, roll=roll)
    h.solve()
    h.root_shift[:] = h.root_shift + (mid - hip()) + np.array((side, -fwd, -drop)) * k      # the pelvis turns about its own middle
    h.reach = {}
    for s_, (out, ahead, up, toes_out, heel), kn in ((lead, front, knees[0]), ("R" if lead == "L" else "L", rear, knees[1])):
        o = 1.0 if s_ == "L" else -1.0
        A0, F0, B0, toes = was[s_]
        f = B0 - A0
        f[2] = 0.0
        f /= np.linalg.norm(f)
        Rz = mb.rot("z", o * toes_out)
        R = Rz @ mb.rot_about(np.cross((0.0, 0.0, 1.0), f), heel) if heel else Rz
        wide = max(0.0, apart * k - o * (B0[0] - mid[0]))
        A = B0 + np.array((o * (out * k + wide), -ahead * k, up * k)) + R @ (A0 - B0)
        h.solve()
        h.reach[s_] = float(np.linalg.norm(A - h.p[ix["upperleg01." + s_]]) / leg)
        h.leg_ik(s_, A, pole=mb.rot("z", o * (toes_out + kn)) @ f + np.array((0.0, 0.0, 0.15)), foot=R @ F0)
        if heel:
            ft = ix["foot." + s_]
            for i, D0 in toes:                  # the toes stay flat on the ground under a lifted heel
                h.L[i] = h.D[ft].T @ (Rz @ D0)
            h.solve()


def _rz(v, th):
    return mb.rot("z", th) @ np.asarray(v, float)


def hand_with(h, side, off, pole, th=0.0):
    """hand_at from that arm's shoulder, with the offset and the pole turned th degrees to
    the left: a hand that stays where it is on a trunk that has turned (a fist cocked by
    the jaw, a guard), where hand_at leaves it pointing the way the feet face."""
    sg = 1.0 if side == "L" else -1.0
    j = h.J("upperarm01." + side)
    h.arm_ik(side, j + _rz((sg * off[0], off[1], off[2]), th), pole=_rz((sg * pole[0], pole[1], pole[2]), th))


def eyes_on(h, th, pitch=0.0, most=62.0):
    """Keep the face to the front while the body under it has turned th degrees."""
    h.look(yaw=float(np.clip(-0.92 * th, -most, most)), pitch=pitch)


def slash(h, base, k, reach=1.0, left=None):
    """Frame k (1..6) of a forehand slash off a lunge, for a blade in the right fist. It is
    thrown from the ground up like the other blows (footing), but off the foot on the
    blade's side, as a lunge is: 1 the weight goes back onto the left foot, the hips and
    shoulders turn away and the arm cocks back, 2 the right foot starts its stride under a
    body still wound, 3 it lands, the hips come round first and the arm comes round wide
    after them with the blade trailing, 4 the cut lands across the front at full reach,
    the shoulders through and the rear foot up on its ball, 5 it carries through to the
    left hip, 6 the foot comes back.

    A blade in a hammer grip cuts like a hatchet: it swings in the plane of blade and
    forearm, palm up, the edge leading, so the blade lags the forearm all the way round."""
    r = reach
    #                  the leading (right) foot and the rear one: outward, ahead, up, toes out, heel
    body = [dict(hips=-20, yaw=-26, pitch=-2, roll=-4, fwd=-0.07, side=0.03, drop=0.03, front=(0.0, 0.05, 0.0, 6, 14), rear=(0.03, -0.14, 0.0, 44, 0)),
            dict(hips=-12, yaw=-28, pitch=3, roll=-3, fwd=0.03 * r, side=0.015, drop=0.045, front=(0.0, 0.2 * r, 0.06, 4, 0), rear=(0.03, -0.14, 0.0, 44, 0)),
            dict(hips=12, yaw=-14, pitch=9, fwd=0.17 * r, drop=0.09 * r, front=(0.0, 0.42 * r, 0.0, 6, 0), rear=(0.03, -0.14, 0.0, 40, 16)),
            dict(hips=26, yaw=14, pitch=14, roll=3, fwd=0.25 * r, side=-0.015, drop=0.12 * r, front=(0.0, 0.45 * r, 0.0, 8, 0), rear=(0.03, -0.12, 0.0, 34, 36)),
            dict(hips=30, yaw=28, pitch=19, roll=5, fwd=0.26 * r, side=-0.02, drop=0.13 * r, front=(0.0, 0.45 * r, 0.0, 8, 0), rear=(0.03, -0.1, 0.0, 30, 44)),
            dict(hips=8, yaw=6, pitch=6, fwd=0.1 * r, drop=0.05 * r, front=(0.0, 0.2 * r, 0.02, 4, 0), rear=(0.02, -0.06, 0.0, 30, 10))][k - 1]
    th = body["hips"] + body["yaw"]
    #        wrist from the right shoulder (to the right, forward, up), elbow, blade, palm, turned with the body or not
    arm = [((0.14, 0.04, 0.16), (1.0, 0.7, -0.4), (-0.35, 0.55, 0.75), (0.3, -0.8, 0.5), True),
           ((0.3, -0.12, 0.08), (1.0, 0.5, -0.5), (-0.85, 0.45, 0.3), (0.1, -0.3, 0.95), True),
           ((0.24, -0.4, 0.0), (0.6, 0.2, -1.0), (-0.95, -0.25, 0.15), (0.0, 0.0, 1.0), False),
           ((-0.12, -0.5, -0.1), (0.4, 0.2, -1.0), (-0.6, -0.8, 0.0), (0.0, 0.1, 1.0), False),
           ((-0.36, -0.26, -0.24), (0.6, 0.2, -1.0), (0.5, -0.82, -0.25), (-0.1, 0.3, 0.95), False),
           ((-0.16, -0.3, -0.28), (1.0, 0.4, -0.6), (0.3, -0.75, 0.6), (0.9, 0.2, 0.3), False)][k - 1]
    footing(h, base, lead="R", **body)
    ta = th if arm[4] else 0.0
    hand_with(h, "R", arm[0], arm[1], ta)
    h.hand_to("R", axis=_rz(arm[2], ta), palm=_rz(arm[3], ta))
    if left is None:
        # the empty hand: out in front to check while the blade is back, pulled in as the cut goes through
        lh = [((-0.1, -0.36, -0.1), (1.0, 0.3, -0.8)), ((-0.08, -0.34, -0.12), (1.0, 0.3, -0.8)),
              ((0.0, -0.24, -0.18), (1.0, 0.5, -0.6)), ((0.08, -0.1, -0.28), (1.0, 0.8, -0.3)),
              ((0.1, -0.06, -0.3), (1.0, 0.9, -0.2)), ((0.0, -0.22, -0.2), (1.0, 0.5, -0.6))][k - 1]
        hand_with(h, "L", lh[0], lh[1], th if k < 3 else 0.5 * th)
        fist(h, "L", 30.0)
    else:
        left(h)
    eyes_on(h, th, pitch=-0.5 * body["pitch"])
    fist(h, "R")


def chop(h, base, k, reach=1.0, left=None):
    """Frame k (1..6) of a downward blow with a bar in the right fist, swung with the body:
    1 the right side winds back (hips and shoulders turn away, the weight on the back foot,
    the bar back over the shoulder), 2 the left foot steps in under a body still wound and
    the elbow leads, 3 the hips come round and the bar comes over, 4 it lands out in front
    with the right shoulder through behind it, 5 it carries on down across the body,
    6 the feet come back."""
    r = reach
    #                  the leading (left) foot and the rear one: outward, ahead, up, toes out, heel
    body = [dict(hips=-32, yaw=-30, pitch=-4, roll=-3, fwd=-0.08, side=-0.035, drop=0.03, front=(0.0, 0.05, 0.0, 0, 12), rear=(0.03, -0.16, 0.0, 40, 0)),
            dict(hips=-18, yaw=-38, pitch=0, roll=-2, fwd=0.0, side=-0.02, drop=0.035, front=(0.0, 0.2 * r, 0.06, 0, 0), rear=(0.03, -0.16, 0.0, 40, 0)),
            dict(hips=14, yaw=-28, pitch=6, fwd=0.12 * r, drop=0.06, front=(0.0, 0.36 * r, 0.0, 5, 0), rear=(0.03, -0.16, 0.0, 20, 28)),
            dict(hips=36, yaw=16, pitch=18, roll=4, fwd=0.2 * r, side=0.02, drop=0.08, front=(0.0, 0.36 * r, 0.0, 5, 0), rear=(0.03, -0.16, 0.0, -8, 50)),
            dict(hips=40, yaw=32, pitch=26, roll=6, fwd=0.22 * r, side=0.03, drop=0.09, front=(0.0, 0.36 * r, 0.0, 5, 0), rear=(0.03, -0.14, 0.0, -14, 58)),
            dict(hips=10, yaw=6, pitch=8, fwd=0.07 * r, drop=0.035, front=(0.0, 0.16 * r, 0.02, 0, 0), rear=(0.02, -0.08, 0.0, 14, 12))][k - 1]
    th = body["hips"] + body["yaw"]
    #      right wrist from the right shoulder (outward, forward, up), elbow, where the bar points, turned with the body or not
    arm = [((0.1, 0.06, 0.22), (1.0, 0.5, -0.6), (-0.15, 0.85, 0.5), True),
           ((0.13, -0.04, 0.3), (1.0, 0.3, -0.7), (-0.2, 0.55, 0.8), True),
           ((0.1, -0.1, 0.33), (1.0, -0.5, -0.3), (-0.1, 0.5, 0.86), True),
           ((-0.06, -0.47, 0.0), (1.0, 0.2, -0.8), (0.0, -0.9, 0.44), False),
           ((-0.16, -0.36, -0.3), (1.0, 0.3, -0.7), (0.2, -0.88, -0.42), False),
           ((0.0, -0.28, -0.2), (1.0, 0.4, -0.7), (0.0, -0.55, 0.83), False)][k - 1]
    footing(h, base, lead="L", **body)
    ta = th if arm[3] else 0.0
    hand_with(h, "R", arm[0], arm[1], ta)
    h.hand_to("R", axis=_rz(arm[2], ta), palm=_rz((1.0, 0.0, 0.0), ta))
    if left is None:
        # the empty hand: out toward the front while the bar is back, pulled in to the hip as the blow goes through
        lh = [((-0.06, -0.34, -0.06), (1.0, 0.3, -0.8), False), ((-0.04, -0.3, -0.1), (1.0, 0.3, -0.8), False),
              ((0.04, -0.18, -0.2), (1.0, 0.5, -0.6), True), ((0.08, -0.08, -0.28), (1.0, 0.8, -0.3), True),
              ((0.1, -0.04, -0.3), (1.0, 0.9, -0.2), True), ((0.0, -0.22, -0.2), (1.0, 0.5, -0.6), False)][k - 1]
        hand_with(h, "L", lh[0], lh[1], th if lh[2] else 0.0)
        fist(h, "L", 30.0)
    else:
        left(h)
    eyes_on(h, th, pitch=-0.6 * body["pitch"])
    fist(h, "R")


_FIST = None


def punch_fist(h, side):
    """A fist that is going to hit something: the clenched hand of MakeHuman's own fighting
    pose, which was made for these fingers. (fist() turns every joint of every finger by one
    angle: right round a handle, but an empty hand closed that way is hollow, its fingers
    fanned as they are at rest and its thumb out to the side, and from the front it reads
    as a claw.)"""
    global _FIST
    if _FIST is None:
        _FIST = mb.bvh_locals(os.path.join(POSES, "fight03.bvh"))
    ix = mb.rig().index
    wr = ix["wrist." + side]
    for n, i in ix.items():
        if i != wr and i in _below("wrist." + side):
            h.L[i] = _FIST.get(n, I3)


def swing_fist(h, base, k, reach=1.0, side="R", other=None, tight=False):
    """Frame k (1..6) of a wild right hand (side "L": left) from someone who has never been
    taught, all body: 1 the whole side winds back and the fist with it, 2 the other foot
    steps in, 3 the hips come round and the arm is dragged wide after them, 4 it lands in
    front with the shoulder right through, 5 it carries on across and the body goes after
    it, 6 the feet catch up. other(h, k, th) poses the other hand if it has something to
    keep hold of (th: how far the body has turned to the left)."""
    r = reach
    o_ = "L" if side == "R" else "R"
    sg = 1.0 if side == "R" else -1.0
    body = [dict(hips=-32, yaw=-34, pitch=0, roll=-6, fwd=-0.09, side=-0.035, drop=0.03, front=(0.0, 0.04, 0.0, 0, 12), rear=(0.03, -0.2, 0.0, 42, 0)),
            dict(hips=-18, yaw=-40, pitch=5, roll=-4, fwd=0.0, side=-0.02, drop=0.035, front=(0.0, 0.18 * r, 0.05, 0, 0), rear=(0.03, -0.2, 0.0, 42, 0)),
            dict(hips=16, yaw=-22, pitch=10, roll=2, fwd=0.11 * r, drop=0.06, front=(0.0, 0.32 * r, 0.0, 6, 0), rear=(0.03, -0.2, 0.0, 18, 30)),
            dict(hips=40, yaw=24, pitch=16, roll=7, fwd=0.19 * r, side=0.025, drop=0.07, front=(0.0, 0.32 * r, 0.0, 6, 0), rear=(0.03, -0.2, 0.0, -10, 50)),
            dict(hips=48, yaw=44, pitch=22, roll=9, fwd=0.21 * r, side=0.035, drop=0.075, front=(0.0, 0.32 * r, 0.0, 6, 0), rear=(0.03, -0.17, 0.0, -18, 58)),
            dict(hips=12, yaw=8, pitch=10, fwd=0.07 * r, drop=0.035, front=(0.0, 0.14 * r, 0.02, 0, 0), rear=(0.02, -0.06, 0.0, 12, 12))][k - 1]
    body = dict(body, hips=sg * body["hips"], yaw=sg * body["yaw"], roll=sg * body.get("roll", 0.0), side=sg * body.get("side", 0.0))
    th = body["hips"] + body["yaw"]
    #      the wrist from its shoulder (outward, forward, up), elbow, turned with the body or not
    arm = [((0.16, 0.08, -0.02), (1.0, 0.8, -0.2), True), ((0.3, 0.0, 0.04), (1.0, 0.6, -0.3), True),
           ((0.3, -0.24, 0.06), (1.0, 0.3, -0.4), True), ((-0.02, -0.5, 0.04), (1.0, 0.2, -0.5), False),
           ((-0.3, -0.3, -0.06), (1.0, 0.2, -0.6), False), ((-0.05, -0.24, -0.16), (1.0, 0.4, -0.7), True)][k - 1]
    lh = [((-0.06, -0.3, -0.06), (1.0, 0.4, -0.8), False), ((-0.04, -0.28, -0.08), (1.0, 0.4, -0.8), False),
          ((0.04, -0.16, -0.16), (1.0, 0.6, -0.5), True), ((0.1, -0.04, -0.24), (1.0, 0.9, -0.2), True),
          ((0.1, -0.02, -0.26), (1.0, 0.9, -0.2), True), ((0.0, -0.2, -0.14), (1.0, 0.5, -0.7), False)][k - 1]
    footing(h, base, lead=o_, **body)
    hand_with(h, side, arm[0], arm[1], th if arm[2] else 0.0)
    if other is None:
        hand_with(h, o_, lh[0], lh[1], th if lh[2] else 0.0)
        if tight:
            punch_fist(h, o_)
        else:
            fist(h, o_, 70.0, thumb=30.0)
    else:
        other(h, k, th)
    eyes_on(h, th, pitch=-0.6 * body["pitch"])
    if tight:
        punch_fist(h, side)
    else:
        fist(h, side, 80.0, thumb=30.0)


def jab(h, base, k, reach=1.0):
    """Frame k (1..6) of a straight right from someone who means it, thrown the way one is:
    1 the right side winds back (hips and shoulders turn away, the weight goes onto the
    back foot, the fist draws back by the jaw), 2 the left foot steps in under a body
    still wound, 3 the hips come round and the fist starts, 4 it lands with the right
    shoulder through behind it and the other fist back at the jaw, 5 it starts home,
    6 the guard again."""
    r = reach
    body = [dict(hips=-28, yaw=-20, pitch=2, roll=-3, fwd=-0.06, side=-0.03, drop=0.025, front=(0.0, 0.04, 0.0, 0, 10), rear=(0.02, -0.13, 0.0, 38, 0)),
            dict(hips=-18, yaw=-26, pitch=4, roll=-2, fwd=0.0, side=-0.015, drop=0.03, front=(0.0, 0.14 * r, 0.04, 0, 0), rear=(0.02, -0.13, 0.0, 38, 0)),
            dict(hips=12, yaw=-14, pitch=6, fwd=0.08 * r, drop=0.05, front=(0.0, 0.24 * r, 0.0, 4, 0), rear=(0.02, -0.13, 0.0, 18, 28)),
            dict(hips=34, yaw=20, pitch=10, roll=4, fwd=0.15 * r, side=0.02, drop=0.06, front=(0.0, 0.24 * r, 0.0, 4, 0), rear=(0.02, -0.13, 0.0, -6, 46)),
            dict(hips=28, yaw=12, pitch=8, roll=3, fwd=0.14 * r, side=0.02, drop=0.055, front=(0.0, 0.24 * r, 0.0, 4, 0), rear=(0.02, -0.13, 0.0, -2, 40)),
            dict(hips=-4, yaw=-6, pitch=4, fwd=0.04 * r, drop=0.03, front=(0.0, 0.1 * r, 0.02, 0, 0), rear=(0.02, -0.08, 0.0, 20, 8))][k - 1]
    th = body["hips"] + body["yaw"]
    footing(h, base, lead="L", **body)
    #       right wrist from the right shoulder (outward, forward, up), turned with the body or not, where the knuckles point, the palm
    arm = [((-0.02, -0.15, 0.0), True, (0.1, -0.35, 0.93), (1.0, -0.2, 0.0)),
           ((-0.03, -0.17, 0.0), True, (0.1, -0.4, 0.9), (1.0, -0.2, 0.0)),
           ((-0.06, -0.34, 0.04), True, (0.05, -0.9, 0.42), (0.75, 0.0, -0.66)),
           ((-0.1, -0.57, 0.09), False, (0.0, -0.99, 0.12), (0.2, 0.0, -0.98)),
           ((-0.09, -0.4, 0.07), False, (0.03, -0.92, 0.38), (0.7, 0.0, -0.7)),
           ((-0.05, -0.22, 0.0), True, (0.1, -0.5, 0.86), (1.0, -0.2, 0.0))][k - 1]
    # the other hand: out in front of the leading shoulder while the right is back, home to the jaw as the right goes
    lh = [(-0.03, -0.27, 0.0), (-0.03, -0.27, 0.0), (-0.04, -0.23, 0.0), (-0.05, -0.17, 0.02), (-0.05, -0.18, 0.02), (-0.04, -0.23, 0.0)][k - 1]
    ta = th if arm[1] else 0.0
    hand_with(h, "R", arm[0], (1.0, 0.25, -0.85), ta)
    h.hand_to("R", fingers=_rz(arm[2], ta), palm=_rz(arm[3], ta), lead="fingers")
    hand_with(h, "L", lh, (1.0, 0.2, -0.9), th)
    h.hand_to("L", fingers=_rz((-0.1, -0.4, 0.9), th), palm=_rz((-1.0, -0.2, 0.0), th))
    eyes_on(h, th, pitch=-0.5 * body["pitch"])
    punch_fist(h, "R")
    punch_fist(h, "L")


def cane_blow(h, base, k, reach=0.5):
    """Frame k (1..6) of an old man bringing his stick down, with what turn his back still
    has: 1 he draws back, the right shoulder going round behind him and the stick up over
    it, 2 the left foot takes the one short step he trusts, 3 the shoulders come round and
    the stick comes over, 4 it lands like an axe, his arm long behind it and his shoulder
    through, 5 it carries on down, 6 he straightens. The stick runs the way the fingers
    point (cane), so the arm's line is the blow's."""
    r = reach / 0.5
    body = [dict(hips=-16, yaw=-22, pitch=-5, roll=-3, fwd=-0.045, side=-0.025, drop=0.012, front=(0.0, 0.03, 0.0, 0, 6), rear=(0.02, -0.08, 0.0, 26, 0)),
            dict(hips=-10, yaw=-24, pitch=-2, roll=-2, fwd=0.0, side=-0.015, drop=0.02, front=(0.0, 0.1 * r, 0.035, 0, 0), rear=(0.02, -0.08, 0.0, 26, 0)),
            dict(hips=6, yaw=-12, pitch=6, fwd=0.06 * r, drop=0.035, front=(0.0, 0.18 * r, 0.0, 3, 0), rear=(0.02, -0.08, 0.0, 16, 14)),
            dict(hips=18, yaw=14, pitch=14, roll=3, fwd=0.1 * r, side=0.015, drop=0.05, front=(0.0, 0.18 * r, 0.0, 3, 0), rear=(0.02, -0.08, 0.0, 6, 28)),
            dict(hips=20, yaw=22, pitch=20, roll=4, fwd=0.105 * r, side=0.02, drop=0.058, front=(0.0, 0.18 * r, 0.0, 3, 0), rear=(0.02, -0.07, 0.0, 2, 34)),
            dict(hips=2, yaw=4, pitch=6, fwd=0.035 * r, drop=0.02, front=(0.0, 0.07 * r, 0.015, 0, 0), rear=(0.02, -0.05, 0.0, 16, 6))][k - 1]
    th = body["hips"] + body["yaw"]
    #       right wrist from the right shoulder (outward, forward, up), where the stick points, elbow, turned with the body or not
    arm = [((0.1, 0.0, 0.2), (-0.1, 0.62, 0.78), (1.0, 0.6, -0.4), True),
           ((0.12, -0.08, 0.23), (-0.08, 0.42, 0.9), (1.0, 0.4, -0.6), True),
           ((0.1, -0.1, 0.3), (-0.06, 0.4, 0.92), (1.0, -0.4, -0.4), True),
           ((-0.03, -0.33, 0.04), (0.04, -0.91, 0.41), (1.0, 0.2, -0.8), False),
           ((-0.1, -0.3, -0.2), (0.12, -0.86, -0.5), (1.0, 0.3, -0.7), False),
           ((0.03, -0.26, -0.24), (0.06, -0.6, -0.8), (1.0, 0.4, -0.7), False)][k - 1]
    lh = [((0.1, -0.18, -0.2), (1.0, 0.4, -0.7)), ((0.12, -0.16, -0.2), (1.0, 0.4, -0.7)), ((0.14, -0.08, -0.22), (1.0, 0.6, -0.5)),
          ((0.14, -0.03, -0.24), (0.8, 0.7, -0.5)), ((0.14, -0.02, -0.24), (0.8, 0.7, -0.5)), ((0.12, -0.1, -0.22), (1.0, 0.5, -0.6))][k - 1]
    footing(h, base, lead="L", **body)
    ta = th if arm[3] else 0.0
    hand_with(h, "R", arm[0], arm[2], ta)
    h.hand_to("R", fingers=_rz(arm[1], ta), bend=40.0)
    hand_with(h, "L", lh[0], lh[1], th)
    eyes_on(h, th, pitch=-0.5 * body["pitch"])
    fist(h, "R")
    fist(h, "L", 35.0)


def aim_pistol(h, base, k, thumb=4.0, kick=None):
    """Frame k (1..6) of a shot from a handgun in the right hand, the left closed over it:
    1 it comes up off the leg and the other hand meets it, 2 both push out, 3 arms long and
    the sights at the eye, 4 the shot (the muzzle kicks up, the elbows give), 5 back on,
    6 down to a low ready. The feet take a short brace: left foot forward, knees soft.

    thumb is how far the other hand's thumb is curled: on a pistol it lies forward along
    the frame; on a revolver it is curled down over the first thumb, behind the gap between
    cylinder and barrel. kick replaces frame 4's (wrist, bore) for a round that kicks harder."""
    body = [dict(fwd=0.0, drop=0.02, step=0.06, lift=0.03, yaw=-6, pitch=3),
            dict(fwd=0.03, drop=0.045, step=0.16, yaw=-10, pitch=6),
            dict(fwd=0.04, drop=0.05, step=0.16, yaw=-12, pitch=8),
            dict(fwd=0.025, drop=0.045, step=0.16, yaw=-12, pitch=5),
            dict(fwd=0.04, drop=0.05, step=0.16, yaw=-12, pitch=8),
            dict(fwd=0.02, drop=0.03, step=0.1, yaw=-6, pitch=5)][k - 1]
    #      the right wrist from the right shoulder (outward, forward, up), where the bore points
    arm = [((-0.12, -0.22, -0.2), (0.0, -0.8, -0.6)),
           ((-0.14, -0.38, -0.04), (0.0, -0.97, -0.24)),
           ((-0.15, -0.55, 0.08), (0.0, -1.0, 0.0)),
           ((-0.15, -0.5, 0.12), (0.0, -0.96, 0.28)),
           ((-0.15, -0.55, 0.08), (0.0, -1.0, 0.0)),
           ((-0.13, -0.36, -0.14), (0.0, -0.82, -0.57))][k - 1]
    if kick is not None and k == 4:
        arm = kick
    lunge(h, base, lead="L", **body)
    s = h.J("upperarm01.R")

    k_ = arm_scale(h)
    ix = mb.rig().index
    _c, along, across, nrm = h.hand_axes("R")
    h.held["L"] = 0.034                     # the other hand closes round the first hand's fingers, not round the grip

    def place(shift):
        h.arm_ik("R", np.array((s[0] - arm[0][0] * k_, s[1] + arm[0][1] * k_, s[2] + arm[0][2] * k_)) + shift, pole=(-1.0, 0.25, -0.85))
        h.hand_to("R", fingers=arm[1], axis=(0.0, 0.0, 1.0), lead="fingers")
        fist(h, "R")
        # the other hand closes round the first, on the same grip: its palm on the side the first hand's fingertips
        # reach, its fingers over theirs round the front, a finger's width lower and canted a little forward
        D = h.D[ix["wrist.R"]]
        at = fist_now(h, "R") - D @ np.array(across) * 0.008
        d = _unit(D @ (np.array(across) * 0.97 + np.array(along) * 0.26))
        fist_on(h, "L", at, d, (1.0, 0.25, -0.85), palm=-(D @ np.array(nrm)))
        wrap(h, "L", h.held["L"], thumb=thumb)      # its thumb lies forward along the frame, under the other (a pistol)
    placed(h, "RL", place)
    h.look(yaw=-0.9 * body["yaw"], pitch=-0.4 * body["pitch"] + (4.0 if k in (3, 4, 5) else 0.0))


def arm_scale(h):
    """How long this person's arm is against the one the two-handed holds were posed on."""
    ix = mb.rig().index
    return float(np.linalg.norm(h.h0[ix["lowerarm01.R"]] - h.h0[ix["upperarm01.R"]])
                 + np.linalg.norm(h.h0[ix["wrist.R"]] - h.h0[ix["lowerarm01.R"]])) / 0.443


def rifle_hand(h, bore, top=(0.0, 0.0, 1.0)):
    """Where the knuckles and the thumb side of the hand on the stock point when the rifle
    points along bore with its top as near `top` as that allows (hunting_rifle sets how the
    stock lies in the hand)."""
    _c, along, across, _n = h.hand_axes("R")
    b = _unit(bore)
    u = np.asarray(top, float)
    u = _unit(u - b * np.dot(u, b))
    F = lambda p, q: np.stack((p, q, np.cross(p, q)), axis=1)
    D = F(b, u) @ F(_unit(h.bore), _unit(h.rifle_up)).T
    return D @ along, D @ across


def rifle_to(h, bore, butt=None, grip=None, sight=None, pole=(1.0, 0.35, -0.75), left=((1.0, 0.1, -0.7), 30.0, 0.0), top=(0.0, 0.0, 1.0), bend=None):
    """Hold a rifle (hunting_rifle) in both hands, pointing along bore. Where it is: the
    middle of its butt at `butt`, or the right fist at `grip`, both from the right shoulder
    (outward, forward, up, for the smallest of the three and scaled to a longer arm); or with sight=(back, up) the scope in front of the right eye,
    where the head is now, moved that far for a recoil. The right hand has the wrist of the
    stock; if that leaves the hand or the rifle in the body the whole rifle moves out, still
    pointing the same way (its butt may press into a coat: h.soft). The left hand then closes on the fore-end where it is, from underneath: left
    is (where its elbow leans, how far the palm is turned to the near side so that the
    fingers come up the far side)."""
    b = _unit(bore)
    bend = RIFLE_BEND if bend is None else bend
    h.solve()
    s = h.J("upperarm01.R")
    if sight is not None:
        pt, T = h.eye, on_head(h, "lidR") + np.array((0.0, sight[0], sight[1]))
    else:
        pt, at = (h.butt, butt) if grip is None else (h.grip, grip)
        k = arm_scale(h)
        T = np.array((s[0] - at[0] * k, s[1] + at[1] * k, s[2] + at[2] * k))

    fingers, thumb = rifle_hand(h, b, top)

    def place(shift):
        bring(h, "R", pt, T + shift, pole,
              turn=lambda: h.hand_to("R", fingers=fingers, axis=thumb, bend=bend, lead="fingers"), n=6)
        fist(h, "R")
        D = h.D[mb.rig().index["wrist.R"]]
        d = _unit(D @ h.bore)                   # where it really points, the wrist having its limits
        up = _unit(D @ h.rifle_up)
        t = math.radians(left[1])
        skew = left[2] if len(left) > 2 else 0.0
        fist_on(h, "L", carried(h, "R", h.fore), d, left[0], palm=up * math.cos(t) + np.cross(up, d) * math.sin(t), skew=skew)
        # the fingertips stop on the side of the fore-end, short of the barrel; a fore-end that lies aslant in the palm is wider across the fingers
        wrap(h, "L", h.held["L"] * (1.0 + LEFT_WIDER * (1.0 / math.cos(math.radians(skew)) - 1.0)), ease=LEFT_EASE)
    placed(h, "RL", place)


def cheek(h, bore, eye=None, lean=(12.0, 8.0), cant=15.0, pitch=6.0, most=(34.0, 28.0), share=1.0):
    """Lay the head on a rifle at the shoulder. The neck leans `lean` degrees (forward,
    toward the right hand) and the face keeps to the target the rifle points at: down
    pitch, and canted cant toward the stock, so that the cheek lies beside the comb and
    not in it. With eye (where the rifle's scope wants the right eye, see hunting_rifle)
    the lean is found that carries the eye there, as far as most degrees each way. share
    below 1 is a head on its way down. Returns (how far short the eye is left, the lean)."""
    ix = mb.rig().index
    neck = [ix[b] for b in ("neck01", "neck02", "neck03")]
    hd = ix["head"]
    b = np.asarray(bore, float)
    Z = mb.rot("z", math.degrees(math.atan2(b[0], -b[1])))
    h.solve()
    D0 = h.D[h.par[neck[0]]].copy()

    def put(a, r):
        Q = Z @ mb.rot("y", -r * share / 3.0) @ mb.rot("x", a * share / 3.0) @ Z.T
        for i in neck:
            h.L[i] = D0.T @ Q @ D0
        h.L[hd] = (Q @ Q @ Q @ D0).T @ Z @ mb.rot("y", -cant * share) @ mb.rot("x", pitch * share)
        h.solve()
        return on_head(h, "lidR")
    x = np.array(lean, float)
    if eye is None:
        put(*x)
        return 0.0, tuple(x)
    eye = np.asarray(eye, float)
    lo = np.array((-8.0, -6.0))
    for _ in range(8):
        e = put(*x) - eye
        J = np.stack((put(x[0] + 1.0, x[1]) - eye - e, put(x[0], x[1] + 1.0) - eye - e), axis=1)
        x = np.clip(x + np.clip(np.linalg.lstsq(J, -e, rcond=None)[0], -10.0, 10.0), lo, most)
    return float(np.linalg.norm(put(*x) - eye)), tuple(x)


def port_arms(h, base):
    """A rifle carried in both hands across the front: the right hand round the wrist of
    the stock over the belt, the left under the fore-end, the muzzle up past the left
    shoulder, pointing at nobody."""
    base(h)
    h.turn("root", mb.rot("z", -8.0))
    h.lean(yaw=-6)
    h.look(yaw=12)
    port_hold(h)


def port_hold(h):
    """The hands of port_arms, for wherever the trunk is now (a walk moves it under them)."""
    rifle_to(h, (0.55, -0.62, 0.56), grip=(-0.13, -0.22, -0.17), pole=PORT_POLE, left=PORT_LEFT)


def aim_rifle(h, base, k):
    """Frame k (1..6) of a shot from a rifle carried at port arms (base stands the body):
    1 the muzzle starts down as the hand on the stock comes up, 2 the butt meets the
    shoulder, 3 mounted, the eye behind the scope, 4 the shot (the shoulder rocks back, the
    muzzle lifts), 5 back on, 6 down off the shoulder. The body stands bladed behind it:
    left foot forward, the right shoulder lifted and rolled into the butt, the head laid on
    the stock (cheek). Both forearms stay inside what a forearm turns (forearm_turn): the
    left elbow hangs under the rifle with the fore-end lying aslant across the palm
    (AIM_LEFT), and the wood lies aslant in the right fist as a hammer's handle does
    (RIFLE_SLANT), which lets that elbow sit about level instead of winged up."""
    body = [dict(fwd=0.0, drop=0.02, step=0.08, lift=0.03, hips=-16, yaw=-16, pitch=3),
            dict(fwd=0.03, drop=0.04, step=0.2, hips=-24, yaw=-22, pitch=6),
            dict(fwd=0.04, drop=0.05, step=0.2, hips=-26, yaw=-26, pitch=8),
            dict(fwd=0.015, drop=0.045, step=0.2, hips=-26, yaw=-26, pitch=3),
            dict(fwd=0.04, drop=0.05, step=0.2, hips=-26, yaw=-26, pitch=8),
            dict(fwd=0.02, drop=0.03, step=0.12, hips=-18, yaw=-20, pitch=5)][k - 1]
    lunge(h, base, lead="L", **body)
    turn = -(body["hips"] + body["yaw"])
    if k in (2, 3, 4, 5):
        m = 0.75 if k == 2 else 1.0
        h.turn("clavicle.R", mb.rot("z", INTO * m) @ mb.rot("y", SHRUG * m))
        bore = {2: (0.06, -0.98, 0.14), 4: (0.0, -0.99, 0.13)}.get(k, (0.0, -1.0, 0.0))
        cheek(h, bore, share=m)                 # the head goes down first: the rifle is brought to the eye
        rifle_to(h, bore, sight={2: (0.0, -0.025), 4: (0.012, 0.004)}.get(k, (0.0, 0.0)), pole=AIM_POLE, left=AIM_LEFT)
        if k != 2:                              # and the eye follows it where the body let it go, the cheek beside the stock and not in it
            eye = carried(h, "R", h.eye)
            for _ in range(5):
                h.cheek = cheek(h, bore, eye=eye)
                w = hand_depth(h, "R")
                if w is None or w[2] != "body":
                    break
                eye = eye - np.asarray(w[1], float) * (w[0] + 0.003)
    else:
        h.look(yaw=turn * 0.9, pitch=2.0)
        if k == 1:
            rifle_to(h, (0.36, -0.78, 0.5), grip=(-0.1, -0.25, -0.1), pole=PORT_POLE, left=PORT_LEFT)
        else:
            rifle_to(h, (0.25, -0.9, 0.35), grip=(-0.08, -0.26, -0.13), pole=PORT_POLE, left=PORT_LEFT)


SHRUG, INTO = 10.0, 8.0             # the right shoulder lifted, and brought forward into the butt
AIM_POLE = (1.0, 0.3, -0.6)                 # where the right elbow leans with the rifle at the shoulder
PORT_POLE = (1.0, 0.5, -0.6)        # and carrying it
# the left arm under the fore-end: (where its elbow leans, how far the palm is turned to the near side, how far aslant the fore-end lies in it)
AIM_LEFT = ((0.15, 0.1, -1.0), -15.0, 65.0)
PORT_LEFT = ((0.5, 0.3, -1.0), -10.0, 30.0)
LEFT_WIDER, LEFT_EASE = 0.6, 0.86


# ------------------------------------------------------------------ more of the hero's weapons
def revolver(h, side="R", layer="item", r=0.015, big=1.2):
    """A .357 revolver with a 4 inch barrel: stainless, a full lug under the barrel, black
    rubber grips. Held as micro9 is: the grip through the fist, the bore the way the fingers
    point, and drawn a fifth over life for the same reason (true width kept)."""
    g, out, along, nrm, R = held_axes(h, side, r)
    k = big
    steel = mat("stainless", flat, (0.5, 0.51, 0.53), 0.32, 1.0)
    rubber = mat("gun_grips_blk", flat, (0.022, 0.022, 0.024), 0.8)
    blk = mat("gun_frame", flat, (0.035, 0.035, 0.04), 0.5, 0.6)

    def at(o=0.0, a=0.0):
        return g + out * (o * k) + along * (a * k)

    def part(name, c, hx, hy, hz, m, long=k, **kw):
        hold(h, side, box(name, c, hx, hy * long, hz * k, m, rot=R, **kw), layer)
    top = 0.066                                 # the bore's line: a revolver's sits higher over the hand than a pistol's
    part("rv_grip", at(-0.006), 0.0125, 0.017, 0.046, rubber, long=1.0)
    part("rv_frame", at(0.046, 0.012), 0.0085, 0.043, 0.022, steel)             # behind and under the cylinder
    hold(h, side, tube("rv_cyl", [at(top - 0.004, 0.011), at(top - 0.004, 0.024), at(top - 0.004, 0.04), at(top - 0.004, 0.053)], 0.019 * k, steel, seg=12), layer)
    part("rv_strap", at(top + 0.018, 0.03), 0.006, 0.033, 0.003, steel)         # the top strap over it
    hold(h, side, tube("rv_barrel", [at(top, 0.053), at(top, 0.09), at(top, 0.125), at(top, 0.157)], 0.0085 * k, steel, seg=10), layer)
    hold(h, side, tube("rv_lug", [at(top - 0.017, 0.055), at(top - 0.017, 0.09), at(top - 0.017, 0.125), at(top - 0.017, 0.152)], 0.0065 * k, steel, seg=8), layer)
    part("rv_rib", at(top + 0.011, 0.105), 0.004, 0.05, 0.003, steel)
    part("rv_web", at(top - 0.004, 0.103), 0.0055, 0.048, 0.0155, steel)        # barrel, lug and rib are one piece of steel
    part("rv_front", at(top + 0.019, 0.147), 0.002, 0.007, 0.005, blk, subsurf=0)
    part("rv_rear", at(top + 0.023, -0.003), 0.006, 0.005, 0.003, blk, subsurf=0)
    part("rv_hammer", at(top + 0.002, -0.036), 0.004, 0.006, 0.011, steel)
    hold(h, side, tube("rv_guard", [at(0.03, 0.012), at(0.012, 0.022), at(0.008, 0.044), at(0.03, 0.058)], 0.003 * k, steel, seg=6), layer)
    h.muzzle = np.array(at(top, 0.157))


def pistol22(h, side="R", layer="item", r=0.014, big=1.25):
    """A .22 target pistol: a round receiver with a heavy 5.5 inch barrel on a grip at the
    1911's angle, all black. Held and drawn as micro9 is (the same fist: its attack is the
    Micro 9's with this in the hand)."""
    g, out, along, nrm, R = held_axes(h, side, r)
    k = big
    blk = mat("gun_frame", flat, (0.035, 0.035, 0.04), 0.5, 0.6)
    tube_m = mat("gun_slide_blk", flat, (0.06, 0.062, 0.07), 0.26, 0.95)
    grips = mat("gun_grips_blk", flat, (0.022, 0.022, 0.024), 0.8)

    def at(o=0.0, a=0.0):
        return g + out * (o * k) + along * (a * k)

    def part(name, c, hx, hy, hz, m, long=k, **kw):
        hold(h, side, box(name, c, hx, hy * long, hz * k, m, rot=R, **kw), layer)
    top = 0.061
    part("p22_grip", at(-0.004), 0.0095, 0.0155, 0.047, blk, long=1.0)
    part("p22_panels", at(-0.008), 0.0125, 0.0115, 0.032, grips, long=1.0)
    part("p22_frame", at(0.044, 0.02), 0.0095, 0.046, 0.0065, blk)
    hold(h, side, tube("p22_receiver", [at(top, -0.052), at(top, -0.02), at(top, 0.02), at(top, 0.05)], 0.0115 * k, tube_m, seg=10), layer)
    hold(h, side, tube("p22_barrel", [at(top, 0.05), at(top, 0.1), at(top, 0.15), at(top, 0.19)], 0.0095 * k, tube_m, seg=10), layer)
    part("p22_ears", at(top, -0.058), 0.014, 0.004, 0.006, blk)                 # the bolt's ears, pulled to load it
    part("p22_rear", at(top + 0.0165, -0.04), 0.006, 0.005, 0.003, blk, subsurf=0)
    part("p22_front", at(top + 0.015, 0.182), 0.002, 0.006, 0.005, blk, subsurf=0)
    hold(h, side, tube("p22_guard", [at(0.04, 0.02), at(0.022, 0.03), at(0.02, 0.048), at(0.04, 0.058)], 0.0028 * k, blk, seg=6), layer)
    h.muzzle = np.array(at(top, 0.19))


BAT_HAND = 0.165        # the top hand of a two-handed grip is this far up from the knob, the other hand under it


def bat(h, side="R", layer="item", r=0.0135, length=0.84):
    """An aluminum bat, 33 inches with a 2 5/8 inch barrel, through the fist where the top
    hand of a two-handed grip has it. So the hand that carries it need not move to swing it:
    the other hand comes in under it, against the knob."""
    g, out, along, nrm, R = held_axes(h, side, r)
    alu = mat("bat_alu", flat, (0.6, 0.62, 0.66), 0.3, 1.0)
    tape = mat("tape_blk", flat, (0.05, 0.05, 0.05), 0.8)
    cap = mat("bat_cap", flat, (0.08, 0.1, 0.3), 0.5)
    prof = [(0.0, 0.021), (0.01, 0.0245), (0.02, 0.0245), (0.03, 0.013), (0.06, 0.0125), (0.2, 0.0125), (0.3, 0.0135), (0.42, 0.0185),
            (0.52, 0.027), (0.6, 0.033), (0.7, 0.0335), (0.8, 0.0335), (0.83, 0.031)]
    at = lambda d: g + out * (d - BAT_HAND)
    hold(h, side, tube("bat", [at(d) for d, _r in prof], [r_ for _d, r_ in prof], alu, seg=14), layer)
    hold(h, side, tube("bat_tape", [at(0.032), at(0.1), at(0.2), at(0.27)], 0.0138, tape, seg=12), layer)
    hold(h, side, tube("bat_cap", [at(0.828), at(0.834), at(length)], [0.031, 0.031, 0.027], cap, seg=14), layer)
    h.blade = np.array(out)
    h.tip = np.array(at(length))


# a bat swing's arms, frame by frame: the top (right) fist from the right shoulder (outward, forward, up), where the bat
# points, where the right elbow leans, where the left elbow leans (x to its own side), and how far the lower hand's palm
# is turned round the handle from facing the top hand's. All of it is given on the trunk and turns with it: two hands
# on one handle stay in front of the chest, and it is the body coming round that carries the bat through
BAT_ARMS = [((0.04, -0.22, 0.06), (-0.2, 0.45, 0.87), (0.9, 0.5, -0.4), (1.0, -0.3, -0.5), -30.0),
            ((0.0, -0.26, 0.04), (-0.45, 0.7, 0.55), (0.8, 0.3, -0.6), (1.0, -0.3, -0.5), -30.0),
            ((-0.15, -0.44, -0.08), (-0.25, -0.95, -0.04), (0.7, 0.2, -0.8), (1.0, 0.4, -0.7), 30.0),
            ((-0.26, -0.44, 0.0), (0.75, -0.65, 0.05), (0.6, 0.2, -0.8), (1.0, -0.3, -0.5), 0.0),
            ((-0.34, -0.2, 0.16), (0.5, 0.75, 0.42), (0.8, -0.4, -0.5), (1.0, 0.4, -0.7), 0.0),
            ((-0.14, -0.26, -0.2), (0.25, -0.45, 0.86), (1.0, 0.4, -0.7), (1.0, 0.4, -0.7), -60.0)]


def bat_swing(h, base, k, arm=None):
    """Frame k (1..6) of a two-handed swing with a bat, thrown from the ground up as a
    batter's is: 1 the load (the hips and shoulders turned away, the weight on the back
    foot, the hands back by the rear shoulder and the bat up behind it), 2 the stride (the
    front foot steps in, the hips start round and the hands follow knob first, the bat
    still lagging behind them), 3 contact out in front (the hips open, the arms long), 4
    through it, 5 the follow-through (the hips round, the bat wrapped past the front
    shoulder, the rear foot up on its toe), 6 back to the stance. Both hands are on the one
    bat, so they are taken out of the body together (placed)."""
    #                  the leading (left) foot and the rear one: outward, ahead, up, toes out, heel
    body = [dict(hips=-34, yaw=-34, pitch=2, roll=-3, fwd=-0.07, side=-0.03, drop=0.05, front=(0.0, 0.04, 0.0, -10, 14), rear=(0.04, -0.14, 0.0, 44, 0)),
            dict(hips=-16, yaw=-44, pitch=4, roll=-2, fwd=0.02, side=-0.01, drop=0.06, front=(0.0, 0.26, 0.05, 0, 0), rear=(0.04, -0.14, 0.0, 40, 0)),
            dict(hips=22, yaw=-12, pitch=10, fwd=0.14, drop=0.08, front=(0.0, 0.36, 0.0, 6, 0), rear=(0.04, -0.14, 0.0, 6, 34)),
            dict(hips=36, yaw=10, pitch=10, roll=3, fwd=0.17, side=0.02, drop=0.08, front=(0.0, 0.36, 0.0, 8, 0), rear=(0.04, -0.13, 0.0, -10, 50)),
            dict(hips=42, yaw=20, pitch=4, roll=4, fwd=0.17, side=0.03, drop=0.06, front=(0.0, 0.36, 0.0, 10, 0), rear=(0.04, -0.11, 0.0, -20, 62)),
            dict(hips=12, yaw=6, pitch=5, fwd=0.07, drop=0.04, front=(0.0, 0.16, 0.02, 0, 0), rear=(0.03, -0.07, 0.0, 14, 12))][k - 1]
    th = body["hips"] + body["yaw"]
    at, aim, pole_r, pole_l, turn_l = arm or BAT_ARMS[k - 1]
    footing(h, base, lead="L", **body)
    ta = th
    d0 = _unit(_rz(aim, ta))
    s = h.J("upperarm01.R")
    k_ = arm_scale(h)
    ix = mb.rig().index

    def place(shift):
        h.arm_ik("R", s + _rz((-at[0], at[1], at[2]), ta) * k_ + shift, pole=_rz((-pole_r[0], pole_r[1], pole_r[2]), ta))
        h.hand_to("R", axis=d0, bend=60.0)
        D = h.D[ix["wrist.R"]]
        d = D @ h.blade                       # where it really points, the wrist having its limits
        # the other hand under it, its palm facing the first hand's across the handle (turned a little: BAT_PALM)
        palm = mb.rot_about(d, turn_l) @ -(D @ np.asarray(h.hand_axes("R")[3], float))
        fist_on(h, "L", fist_now(h, "R") - d * 0.095, d, _rz(pole_l, ta), palm=palm)
        fist(h, "R")
        fist(h, "L")
    placed(h, "RL", place)
    eyes_on(h, th, pitch=-0.5 * body["pitch"])


# ------------------------------------------------------------------ long guns, a crossbow and a bow
def gun_axes(h, side, r, slant=0.0, rake=90.0, roll=0.0):
    """The rest-pose frame of a gun whose grip is in side's fist: (the middle of the fist,
    the gun's left side, the way it points, its top, the grip's own line up out of the
    fist, square to that line: up and back). rake is the angle between the grip and the
    bore: about 76 for a grip that stands under the gun, 50 for the wrist of a sporter
    stock. slant is how far the wood lies aslant in the fist and roll how far the palm has
    come round under it (both for a sporter: see hunting_rifle, which this repeats)."""
    g, out, along, nrm, _R = held_axes(h, side, r)
    sl, th, ps = math.radians(slant), math.radians(rake), math.radians(roll)
    out, along = out * math.cos(sl) + along * math.sin(sl), along * math.cos(sl) - out * math.sin(sl)
    lat = nrm * math.cos(ps) + along * math.sin(ps)
    sq = nrm * math.sin(ps) - along * math.cos(ps)
    fw = out * math.cos(th) - sq * math.sin(th)
    up = out * math.sin(th) + sq * math.cos(th)
    return g, lat, fw, up, out, sq


GRIP_SLANT = 25.0       # how far a grip that stands under a gun lies aslant in the fist (a hammer's handle does the same)


def loose(h, obj):
    """obj is placed afresh in every column (a string, an arrow): where it lay in the rest
    pose says nothing, so the tests that keep hands out of the body leave it alone."""
    h.loose = getattr(h, "loose", set()) | {obj.name}
    return obj


def slides(h, obj, travel, key):
    """obj, held in a hand, lies travel (a rest-pose vector) times h.state[key] from its
    place in each column: a pump's fore-end."""
    bi = next(b for o, b, _r, _l in h.props if o is obj)
    travel = np.asarray(travel, float)

    def fn(h):
        t = float(h.state.get(key, 0.0))
        if t:
            M = np.array(obj.matrix_local)
            M[:3, 3] += h.D[bi] @ travel * t
            obj.matrix_local = Matrix(M.tolist())
    h.live.append(fn)
    return obj


def gone(h, obj, key, when=True):
    """obj is not there in the columns where h.state[key] is set (when=False: where it is
    not set): a bolt that has flown, a spent case that is in the air for one frame."""
    def fn(h):
        if bool(h.state.get(key)) == when:
            M = np.array(obj.matrix_local)
            M[:3, :3] *= 1e-6
            obj.matrix_local = Matrix(M.tolist())
    h.live.append(fn)
    return obj


def lay(obj, a, b, stretch=True):
    """Lay obj, made along +z from its origin, from a toward b (character space): stretched
    to reach b (a strand made one metre long) or at its own length (an arrow)."""
    a, b = np.asarray(a, float), np.asarray(b, float)
    z = b - a
    n = float(np.linalg.norm(z))
    z = z / n
    x = np.cross((0.0, 0.0, 1.0), z) if abs(z[2]) < 0.9 else np.cross((1.0, 0.0, 0.0), z)
    x /= np.linalg.norm(x)
    M = np.eye(4)
    M[:3, 0], M[:3, 1], M[:3, 2], M[:3, 3] = x, np.cross(z, x), z * (n if stretch else 1.0), a
    obj.matrix_local = Matrix(M.tolist())


def strand(h, name, r, mtl, bone, layer="item"):
    """A length of string: a thin rod one metre long that lay() stretches between two points in each column."""
    o = tube(name, [(0.0, 0.0, 0.0), (0.0, 0.0, 0.5), (0.0, 0.0, 1.0)], r, mtl, seg=6, subsurf=0)
    h.attach(o, bone, layer)
    return loose(h, o)


def _grip(h, side, layer, g, out, sq, lat, mtl, name):
    """A grip that stands under a gun, through the fist."""
    hold(h, side, sweep(name, [(g + out * s_, sq, lat, hh, hw) for s_, hh, hw in
                               ((-0.06, 0.0195, 0.0135), (-0.03, 0.0205, 0.0145), (0.0, 0.0205, 0.015), (0.04, 0.02, 0.0145))], mtl, seg=12), layer)


def carbine(h, side="R", layer="item", r=0.019):
    """A ZPAP M85: an AK-pattern pistol in 5.56 with a 10 inch barrel, here with the folding
    triangle brace it is sold with and fired from the shoulder. Black furniture, the short
    handguard and the cone on the muzzle of the Krinkov pattern, the rear sight on the top
    cover, a 30 round magazine. The grip stands under the receiver and runs through the
    fist; the bore lies a hand's height over it. Sets what rifle_to needs (h.butt, h.fore,
    h.eye, h.grip, h.bore, h.rifle_up, h.held["L"]): see hunting_rifle."""
    g, lat, fw, up, out, sq = gun_axes(h, side, r, slant=GRIP_SLANT, rake=76.0)
    R = Matrix((lat, fw, up)).transposed()
    steel = mat("ak_steel", flat, (0.05, 0.052, 0.058), 0.4, 0.85)
    poly = mat("ak_poly", flat, (0.028, 0.028, 0.03), 0.62)
    magm = mat("ak_mag", flat, (0.075, 0.075, 0.08), 0.5, 0.6)
    pad = mat("pad_blk", flat, (0.04, 0.04, 0.04), 0.9)
    bore = 0.092

    def at(a=0.0, u=0.0, s_=0.0):               # a point a along the bore from the hand, u over it, s_ to the left
        return g + fw * a + up * u + lat * s_

    def oval(a, mid, hh, hw):
        return (at(a, mid), up, lat, hh, hw)

    def part(name, a, u, hx, hy, hz, m, s_=0.0, **kw):      # a box: its middle, then half sizes across, along the bore, up
        hold(h, side, box(name, at(a, u, s_), hx, hy, hz, m, rot=R, **kw), layer)
    _grip(h, side, layer, g, out, sq, lat, poly, "ak_grip")
    part("ak_receiver", 0.06, 0.076, 0.0165, 0.13, 0.03, steel, bevel=0.2)
    hold(h, side, sweep("ak_cover", [oval(-0.064, 0.105, 0.011, 0.0155), oval(0.03, 0.107, 0.0125, 0.016), oval(0.128, 0.105, 0.011, 0.0155)], steel, seg=10), layer)
    part("ak_rear", 0.05, 0.1215, 0.006, 0.011, 0.0045, steel, subsurf=0)
    hold(h, side, tube("ak_guard", [at(0.03, 0.046), at(0.035, 0.012), at(0.07, 0.005), at(0.096, 0.018), at(0.1, 0.046)], 0.003, steel, seg=6), layer)
    part("ak_trigger", 0.06, 0.03, 0.002, 0.003, 0.011, steel, subsurf=0)
    mag = [(0.13, 0.052), (0.134, 0.0), (0.147, -0.05), (0.167, -0.098), (0.193, -0.14)]
    rings = []
    for i, (a_, u_) in enumerate(mag):
        (a0, u0), (a1, u1) = mag[max(i - 1, 0)], mag[min(i + 1, len(mag) - 1)]
        ln = math.hypot(a1 - a0, u1 - u0)
        rings.append((at(a_, u_), fw * (-(u1 - u0) / ln) + up * ((a1 - a0) / ln), lat, 0.031, 0.0125))
    hold(h, side, sweep("ak_mag", rings, magm, seg=12), layer)
    hold(h, side, sweep("ak_handguard", [oval(0.188, 0.074, 0.021, 0.018), oval(0.2, 0.072, 0.025, 0.0215), oval(0.32, 0.073, 0.0245, 0.0215), oval(0.336, 0.076, 0.02, 0.018)], poly, seg=12), layer)
    hold(h, side, sweep("ak_gastube", [oval(0.188, 0.113, 0.012, 0.014), oval(0.2, 0.113, 0.0135, 0.0155), oval(0.325, 0.113, 0.0135, 0.0155), oval(0.336, 0.113, 0.012, 0.014)], poly, seg=10), layer)
    hold(h, side, tube("ak_barrel", [at(0.18, bore), at(0.3, bore), at(0.4, bore)], 0.0085, steel, seg=8), layer)
    part("ak_gasblock", 0.356, 0.101, 0.0105, 0.017, 0.02, steel)
    part("ak_front", 0.36, 0.131, 0.0035, 0.006, 0.013, steel, subsurf=0)
    hold(h, side, tube("ak_booster", [at(0.39, bore), at(0.402, bore), at(0.432, bore), at(0.447, bore)], [0.0095, 0.0125, 0.0155, 0.014], steel, seg=10), layer)
    hold(h, side, tube("ak_handle", [at(0.1, 0.099, -0.016), at(0.1, 0.099, -0.036)], 0.0045, steel, seg=6), layer)
    # the brace: a hinge on the back of the receiver, two struts to a rubber cuff, a triangle from the side
    part("ak_hinge", -0.083, 0.078, 0.012, 0.014, 0.024, steel)
    hold(h, side, tube("ak_strut", [at(-0.09, 0.094), at(-0.17, 0.093), at(-0.246, 0.092)], 0.008, steel, seg=8), layer)
    hold(h, side, tube("ak_strut_lo", [at(-0.09, 0.062), at(-0.17, 0.038), at(-0.246, 0.012)], 0.006, steel, seg=8), layer)
    part("ak_cuff", -0.251, 0.052, 0.0145, 0.009, 0.056, pad)
    h.butt = np.array(at(-0.26, 0.052))
    h.fore = np.array(at(0.228, 0.072))         # the back of the handguard, just ahead of the magazine
    h.eye = np.array(at(-0.165, 0.143))         # behind the sights, the cheek on the top strut
    h.muzzle = np.array(at(0.447, bore))
    h.bore, h.rifle_up, h.grip = np.array(fw), np.array(up), np.array(g)
    h.held["L"] = 0.0235
    h.soft = {"ak_cuff": 0.03, "ak_strut": 0.02, "ak_strut_lo": 0.02}


def shotgun(h, side="R", layer="item", r=0.019):
    """A 12 gauge pump shotgun: an 18.5 inch barrel over its magazine tube, a black
    synthetic stock and fore-end, a bead at the muzzle. The stock is a sporter's, held by
    its wrist as the hunting rifle's is. It is the compact pattern: a 12 inch pull and the
    fore-end set back toward the receiver, so that a short arm reaches it. The fore-end slides (h.state["pump"]: 0 forward, 1
    back, h.pump metres) and the hand on it goes with it; h.state["eject"] puts a spent
    hull in the air beside the port."""
    g, lat, fw, up, out, sq = gun_axes(h, side, r, slant=RIFLE_SLANT, rake=RIFLE_RAKE, roll=RIFLE_ROLL)
    R = Matrix((lat, fw, up)).transposed()
    steel = mat("blued", flat, (0.055, 0.06, 0.07), 0.32, 0.9)
    poly = mat("sg_poly", flat, (0.03, 0.03, 0.032), 0.65)
    pad = mat("pad_blk", flat, (0.04, 0.04, 0.04), 0.9)
    bright = mat("sg_bolt", flat, (0.55, 0.56, 0.58), 0.25, 1.0)
    top = 0.058

    def at(a=0.0, u=0.0, s_=0.0):
        return g + fw * a + up * u + lat * s_

    def oval(a, mid, hh, hw):
        return (at(a, mid), up, lat, hh, hw)

    def part(name, a, u, hx, hy, hz, m, s_=0.0, **kw):
        return hold(h, side, box(name, at(a, u, s_), hx, hy, hz, m, rot=R, **kw), layer)
    hold(h, side, sweep("sg_wrist", [(g + out * s_, sq, lat, hh, hw) for s_, hh, hw in
                                     ((-0.058, 0.0215, 0.018), (-0.03, 0.02, 0.0172), (0.0, 0.0195, 0.017), (0.03, 0.0195, 0.017), (0.062, 0.02, 0.017))],
                        poly, seg=12), layer)
    hold(h, side, sweep("sg_butt", [oval(-0.225, -0.024, 0.058, 0.0185), oval(-0.155, -0.015, 0.053, 0.0195), oval(-0.095, -0.007, 0.047, 0.0185),
                                    oval(-0.06, -0.007, 0.04, 0.0175), oval(-0.036, -0.013, 0.029, 0.0165)], poly, seg=12), layer)
    hold(h, side, sweep("sg_pad", [oval(-0.24, -0.024, 0.058, 0.0185), oval(-0.225, -0.024, 0.059, 0.019)], pad, seg=12), layer)
    hold(h, side, sweep("sg_receiver", [oval(0.0, 0.042, 0.021, 0.0165), oval(0.02, 0.043, 0.03, 0.019), oval(0.14, 0.043, 0.03, 0.019), oval(0.156, 0.045, 0.027, 0.018)],
                        steel, seg=12), layer)
    part("sg_bolt", 0.082, 0.054, 0.001, 0.028, 0.0105, bright, s_=-0.0186, subsurf=0)        # the port on the right, the bolt bright in it
    hold(h, side, tube("sg_guard", [at(0.04, 0.02), at(0.044, -0.006), at(0.072, -0.013), at(0.097, -0.003), at(0.103, 0.02)], 0.003, steel, seg=6), layer)
    part("sg_trigger", 0.068, 0.006, 0.002, 0.003, 0.009, steel, subsurf=0)
    hold(h, side, tube("sg_barrel", [at(0.15, top), at(0.4, top), at(0.62, top)], 0.0115, steel, seg=10), layer)
    hold(h, side, tube("sg_tube", [at(0.15, 0.033), at(0.33, 0.033), at(0.48, 0.033), at(0.495, 0.033)], [0.0125, 0.0125, 0.0125, 0.0135], steel, seg=10), layer)
    part("sg_clamp", 0.468, 0.046, 0.006, 0.007, 0.026, steel)
    part("sg_bead", 0.612, top + 0.0135, 0.002, 0.002, 0.002, bright, subsurf=0)
    stroke = 0.07
    pump = [hold(h, side, sweep("sg_pump", [oval(0.205, 0.03, 0.021, 0.02), oval(0.22, 0.028, 0.026, 0.0235), oval(0.335, 0.028, 0.026, 0.0235),
                                            oval(0.35, 0.03, 0.021, 0.02)], poly, seg=12), layer)]
    for sg in (-1.0, 1.0):                      # the action bars, from the fore-end back into the receiver
        pump.append(part("sg_bar%d" % (sg > 0), 0.175, 0.036, 0.0015, 0.045, 0.0045, steel, s_=sg * 0.0145, subsurf=0))
    for o in pump:
        slides(h, o, -np.array(fw) * stroke, "pump")
    # a spent hull, out of the port and spinning away to the right
    sp = at(0.075, 0.075, -0.07)
    d = _unit(np.array(fw) * 0.5 + np.array(up) * 0.6 - np.array(lat) * 0.6)
    hull = mat("hull_red", flat, (0.6, 0.06, 0.05), 0.55)
    brass = mat("brass", flat, (0.75, 0.6, 0.3), 0.3, 0.9)
    for o in (hold(h, side, tube("sg_hull", [sp, sp + V(d * 0.025), sp + V(d * 0.046)], 0.0105, hull, seg=8), layer),
              hold(h, side, tube("sg_hull_base", [sp - V(d * 0.012), sp - V(d * 0.004), sp], 0.011, brass, seg=8), layer)):
        gone(h, o, "eject", when=False)
        loose(h, o)
    h.butt = np.array(at(-0.24, -0.024))
    h.fore = np.array(at(0.25, 0.028))
    h.pump = stroke
    h.eye = np.array(at(-0.105, 0.098))         # over the receiver, looking down the barrel to the bead
    h.muzzle = np.array(at(0.62, top))
    h.bore, h.rifle_up, h.grip = np.array(fw), np.array(up), np.array(g)
    h.held["L"] = 0.027
    h.soft = {"sg_pad": 0.03, "sg_butt": 0.03}


def crossbow(h, side="R", layer="item", r=0.019):
    """A compound hunting crossbow: a black stock with a grip under it and a skeleton butt,
    an aluminium rail, short limbs swept back from the nose to a cam each side, a stirrup, a
    scope. It is carried cocked with a bolt on the rail: the string runs from the cams back
    to the latch under the scope. h.state["shot"]: the string is forward, straight between
    the cams, and the bolt has gone. Held as a rifle is (rifle_to), the other hand under
    the fore-grip with its fingers below the rail and out of the string's way."""
    g, lat, fw, up, out, sq = gun_axes(h, side, r, slant=GRIP_SLANT, rake=76.0)
    R = Matrix((lat, fw, up)).transposed()
    poly = mat("xb_poly", flat, (0.03, 0.032, 0.03), 0.65)
    alu = mat("xb_alu", flat, (0.2, 0.21, 0.22), 0.4, 0.9)
    blk = mat("scope_blk", flat, (0.03, 0.03, 0.035), 0.5, 0.3)
    pad = mat("pad_blk", flat, (0.04, 0.04, 0.04), 0.9)
    cord = mat("bowstring", flat, (0.62, 0.55, 0.3), 0.8)
    carbon = mat("arrow_carbon", flat, (0.05, 0.05, 0.055), 0.45)
    vane = mat("vane_orange", flat, (0.95, 0.35, 0.05), 0.6)
    pt_m = mat("steel", flat, (0.7, 0.72, 0.75), 0.25, 0.95)
    ub = 0.098                                  # the bolt's line over the hand, on top of the rail

    def at(a=0.0, u=0.0, s_=0.0):
        return g + fw * a + up * u + lat * s_

    def oval(a, mid, hh, hw):
        return (at(a, mid), up, lat, hh, hw)

    def part(name, a, u, hx, hy, hz, m, s_=0.0, **kw):
        return hold(h, side, box(name, at(a, u, s_), hx, hy, hz, m, rot=R, **kw), layer)
    _grip(h, side, layer, g, out, sq, lat, poly, "xb_grip")
    part("xb_body", 0.2, 0.066, 0.015, 0.29, 0.022, poly, bevel=0.25)
    part("xb_rail", 0.255, 0.0895, 0.011, 0.245, 0.0035, alu, subsurf=0)
    hold(h, side, sweep("xb_fore", [oval(0.14, 0.036, 0.012, 0.016), oval(0.16, 0.026, 0.024, 0.02), oval(0.29, 0.026, 0.024, 0.02), oval(0.31, 0.036, 0.012, 0.016)], poly, seg=12), layer)
    for sg in (-1.0, 1.0):                      # the wings that keep the fingers under the rail
        part("xb_wing%d" % (sg > 0), 0.225, 0.054, 0.007, 0.07, 0.002, poly, s_=sg * 0.024, subsurf=0)
    hold(h, side, tube("xb_guard", [at(0.03, 0.046), at(0.035, 0.012), at(0.07, 0.005), at(0.096, 0.018), at(0.1, 0.046)], 0.003, poly, seg=6), layer)
    part("xb_trigger", 0.06, 0.03, 0.002, 0.003, 0.011, alu, subsurf=0)
    hold(h, side, tube("xb_strut", [at(-0.09, 0.076), at(-0.17, 0.076), at(-0.247, 0.076)], 0.0095, poly, seg=8), layer)
    hold(h, side, tube("xb_strut_lo", [at(-0.09, 0.052), at(-0.17, 0.024), at(-0.247, -0.004)], 0.007, poly, seg=8), layer)
    part("xb_cheek", -0.16, 0.09, 0.0125, 0.05, 0.007, poly)
    part("xb_pad", -0.253, 0.04, 0.015, 0.008, 0.055, pad)
    part("xb_latch", 0.02, 0.106, 0.014, 0.04, 0.012, poly)
    us = 0.15
    hold(h, side, tube("xb_scope", [at(-0.06, us), at(-0.02, us), at(-0.005, us), at(0.12, us), at(0.135, us), at(0.18, us)],
                       [0.017, 0.017, 0.0125, 0.0125, 0.019, 0.019], blk, seg=12), layer)
    for a_ in (0.01, 0.1):
        part("xb_ring%d" % int(a_ * 100), a_, us - 0.02, 0.011, 0.007, 0.017, blk)
    # the nose: riser, limbs back to the cams, the cables between them, the stirrup
    part("xb_riser", 0.5, 0.078, 0.052, 0.012, 0.02, alu)
    cam_a, cam_s = 0.4, 0.18
    for sg in (-1.0, 1.0):
        d = _unit(np.array(fw) * (cam_a - 0.505) + np.array(lat) * sg * (cam_s - 0.05))
        n = V(np.cross(d, np.array(up)))
        hold(h, side, sweep("xb_limb%d" % (sg > 0), [(at(0.505, 0.078, sg * 0.05), up, n, 0.017, 0.0055), (at(0.452, 0.078, sg * 0.118), up, n, 0.016, 0.005),
                                                      (at(cam_a, 0.078, sg * cam_s), up, n, 0.014, 0.0045)], poly, seg=10), layer)
        hold(h, side, tube("xb_cam%d" % (sg > 0), [at(cam_a, 0.066, sg * cam_s), at(cam_a, 0.07, sg * cam_s), at(cam_a, 0.09, sg * cam_s), at(cam_a, 0.094, sg * cam_s)],
                           [0.016, 0.027, 0.027, 0.016], alu, seg=14, subsurf=0), layer)
    hold(h, side, tube("xb_cable", [at(cam_a, 0.071, -cam_s), at(cam_a, 0.071, 0.0), at(cam_a, 0.071, cam_s)], 0.0025, cord, seg=6, subsurf=0), layer)
    hold(h, side, tube("xb_stirrup", [at(0.505, 0.07, -0.046), at(0.565, 0.07, -0.042), at(0.585, 0.07, 0.0), at(0.565, 0.07, 0.042), at(0.505, 0.07, 0.046)], 0.005, alu, seg=8), layer)
    # cocked: the string from each cam back to the latch, and a bolt on the rail
    cocked = [hold(h, side, tube("xb_string%d" % (sg > 0), [at(cam_a - 0.02, ub, sg * (cam_s - 0.012)), at(0.23, ub, sg * 0.085), at(0.06, ub, 0.0)], 0.003, cord, seg=6, subsurf=0), layer)
              for sg in (-1.0, 1.0)]
    cocked.append(hold(h, side, tube("xb_bolt", [at(0.062, ub), at(0.3, ub), at(0.55, ub)], 0.0045, carbon, seg=8, subsurf=0), layer))
    cocked.append(hold(h, side, tube("xb_point", [at(0.55, ub), at(0.565, ub), at(0.59, ub)], [0.0048, 0.0055, 0.0012], pt_m, seg=8, subsurf=0), layer))
    for i, ang in enumerate((-55.0, 55.0)):     # two vanes up off the rail (the third runs in its groove)
        Rv = R @ Matrix.Rotation(math.radians(ang), 3, "Y")
        cocked.append(hold(h, side, box("xb_vane%d" % i, at(0.11, ub) + Rv @ Vector((0.0, 0.0, 0.012)), 0.001, 0.03, 0.008, vane, rot=Rv, subsurf=0), layer))
    for o in cocked:
        gone(h, o, "shot")
    gone(h, hold(h, side, tube("xb_string_shot", [at(cam_a + 0.012, ub, -cam_s + 0.01), at(cam_a + 0.012, ub, 0.0), at(cam_a + 0.012, ub, cam_s - 0.01)], 0.003, cord, seg=6, subsurf=0), layer),
         "shot", when=False)
    h.butt = np.array(at(-0.262, 0.04))
    h.fore = np.array(at(0.22, 0.026))
    h.eye = np.array(at(-0.14, us))
    h.muzzle = np.array(at(0.59, ub))
    h.bore, h.rifle_up, h.grip = np.array(fw), np.array(up), np.array(g)
    h.held["L"] = 0.024
    h.soft = {"xb_pad": 0.03, "xb_strut": 0.02, "xb_strut_lo": 0.02}


BOW_BRACE = 0.172       # from the grip back to the string at rest
BOW_NOCK = 0.055        # the arrow's line over the middle of the fist
HOOK = 0.055            # the release's jaw ahead of the middle of the fist that holds it


def bow(h, layer="item", r=0.017):
    """A compound bow in the left hand and a release aid in the right.

    The bow: a reflexed riser with its grip through the fist, limbs back to a cam at each
    end (78 cm axle to axle), the string 17 cm behind the grip, cables and their guard, a
    pin sight, a short stabiliser. It points the way the fingers of the fist do and stands
    along the fist, as a pistol does (h.bow_fw, h.bow_up, rest pose).

    The string and the arrow are laid afresh in every column (lay): the string from each
    cam to its nocking point, the arrow from there over the rest. h.state["string"] =
    "hand" puts the nocking point in the jaw of the release in the right hand (h.hook), so
    a string is drawn by moving that hand; otherwise it is at rest. h.state["arrow"] =
    "gone": it has been shot."""
    g, up, fw, lat, _R = held_axes(h, "L", r)   # out past the thumb: its top. along the fingers: where it points. the palm: its right side
    blk = mat("bow_riser", flat, (0.045, 0.05, 0.045), 0.5, 0.5)
    limb = mat("bow_limb", flat, (0.03, 0.03, 0.03), 0.55)
    alu = mat("xb_alu", flat, (0.2, 0.21, 0.22), 0.4, 0.9)
    cord = mat("bowstring", flat, (0.62, 0.55, 0.3), 0.8)
    carbon = mat("arrow_carbon", flat, (0.05, 0.05, 0.055), 0.45)
    vane = mat("vane_orange", flat, (0.95, 0.35, 0.05), 0.6)
    pt_m = mat("steel", flat, (0.7, 0.72, 0.75), 0.25, 0.95)
    rubber = mat("pad_blk", flat, (0.04, 0.04, 0.04), 0.9)

    def pt(f=0.0, u=0.0, s_=0.0):               # a point f ahead of the grip, u up the bow, s_ to its right
        return g + fw * f + up * u + lat * s_

    def keep(o):
        return hold(h, "L", o, layer)
    keep(sweep("bow_grip", [(pt(0.0, s_), fw, lat, hh, hw) for s_, hh, hw in ((-0.055, 0.015, 0.011), (-0.02, 0.0165, 0.012), (0.02, 0.016, 0.012), (0.045, 0.014, 0.011))], rubber, seg=10))
    keep(tube("bow_riser_up", [pt(0.008, 0.04), pt(0.03, 0.075, 0.016), pt(0.058, 0.15, 0.016), pt(0.07, 0.22, 0.008), pt(0.066, 0.268)], [0.012, 0.011, 0.011, 0.012, 0.014], blk, seg=8))
    keep(tube("bow_riser_lo", [pt(0.008, -0.05), pt(0.042, -0.12), pt(0.068, -0.2), pt(0.066, -0.268)], [0.012, 0.011, 0.012, 0.014], blk, seg=8))
    keep(box("bow_shelf", pt(0.03, 0.046, 0.006), 0.012, 0.014, 0.004, blk, rot=Matrix((lat, fw, up)).transposed()))
    ax_f, ax_u, cam_r = -0.13, 0.385, 0.042
    for sg, nm in ((1.0, "t"), (-1.0, "b")):
        d = _unit(np.array(fw) * (ax_f - 0.07) + np.array(up) * sg * (ax_u - 0.262))
        n = V(np.cross(np.array(lat), d))
        keep(sweep("bow_limb_" + nm, [(pt(0.07, sg * 0.262), lat, n, 0.022, 0.007), (pt(-0.03, sg * 0.335), lat, n, 0.02, 0.006), (pt(ax_f, sg * ax_u), lat, n, 0.018, 0.005)], limb, seg=10))
        keep(tube("bow_cam_" + nm, [pt(ax_f, sg * ax_u, -0.008), pt(ax_f, sg * ax_u, -0.005), pt(ax_f, sg * ax_u, 0.005), pt(ax_f, sg * ax_u, 0.008)],
                  [0.025, cam_r, cam_r, 0.025], alu, seg=16, subsurf=0))
    for i, s_ in enumerate((0.012, 0.019)):     # the cables, held to one side by their guard
        keep(tube("bow_cable%d" % i, [pt(ax_f + 0.03, ax_u - 0.01, 0.004), pt(-0.105, 0.1, s_), pt(-0.105, -0.1, s_), pt(ax_f + 0.03, -ax_u + 0.01, 0.004)], 0.0022, cord, seg=6, subsurf=0))
    keep(tube("bow_guard", [pt(0.05, 0.1, 0.018), pt(-0.03, 0.1, 0.021), pt(-0.11, 0.1, 0.023)], 0.004, alu, seg=6, subsurf=0))
    keep(tube("bow_sight_arm", [pt(0.058, 0.135, 0.016), pt(0.1, 0.135, 0.01), pt(0.135, 0.135, 0.0)], 0.0045, blk, seg=6, subsurf=0))
    keep(ring("bow_sight", pt(0.135, 0.112), lat, up, 0.022, 0.022, 0.003, blk))
    keep(tube("bow_stab", [pt(0.066, -0.075), pt(0.15, -0.078), pt(0.185, -0.079), pt(0.21, -0.08)], [0.008, 0.008, 0.013, 0.013], rubber, seg=8))
    h.bow_fw, h.bow_up = np.array(fw), np.array(up)
    h.nock0 = np.array(pt(-BOW_BRACE, BOW_NOCK))
    h.rest_pt = np.array(pt(0.03, BOW_NOCK))
    cams = h.bow_cams = [np.array(pt(-BOW_BRACE, sg * ax_u)) for sg in (1.0, -1.0)]
    strings = [strand(h, "bow_string_" + nm, 0.0032, cord, "wrist.L", layer) for nm in "tb"]
    # the arrow, made along +z from its nock: 72 cm of carbon, three vanes, a field point
    shaft = [tube("arrow", [(0.0, 0.0, 0.0), (0.0, 0.0, 0.36), (0.0, 0.0, 0.72)], 0.0042, carbon, seg=8, subsurf=0),
             tube("arrow_point", [(0.0, 0.0, 0.72), (0.0, 0.0, 0.74), (0.0, 0.0, 0.765)], [0.0046, 0.0052, 0.001], pt_m, seg=8, subsurf=0)]
    for i in range(3):
        Rv = Matrix.Rotation(math.radians(120.0 * i + 30.0), 3, "Z")
        shaft.append(box("arrow_vane%d" % i, Rv @ Vector((0.0, 0.0115, 0.065)), 0.001, 0.008, 0.032, vane, rot=Rv, subsurf=0))
    for o in shaft:
        h.attach(o, "wrist.L", layer)
        loose(h, o)
    # the release: a handle across the fingers of the right hand, its neck out between them to a jaw
    gR, outR, alongR, _nR, _RR = held_axes(h, "R", 0.011)
    red = mat("release_red", flat, (0.5, 0.05, 0.05), 0.4, 0.8)
    hold(h, "R", tube("release", [gR - outR * 0.034, gR - outR * 0.012, gR + outR * 0.012, gR + outR * 0.034], 0.0095, red, seg=8), layer)
    hold(h, "R", tube("release_neck", [gR + alongR * 0.012, gR + alongR * 0.04, gR + alongR * (HOOK - 0.004), gR + alongR * HOOK], [0.0045, 0.004, 0.006, 0.0035], alu, seg=6, subsurf=0), layer)
    h.hook = np.array(gR + alongR * HOOK)
    ix = mb.rig().index
    wl, wr = ix["wrist.L"], ix["wrist.R"]

    def live(h):
        on = lambda bi, x: h.p[bi] + h.D[bi] @ (x - h.h0[bi])
        n = on(wr, h.hook) if h.state.get("string") == "hand" else on(wl, h.nock0)
        for o, c in zip(strings, cams):
            lay(o, on(wl, c), n)
        for o in shaft:
            if h.state.get("arrow") == "gone":
                o.matrix_local = Matrix.Diagonal((1e-6, 1e-6, 1e-6, 1.0))
            else:
                lay(o, n, on(wl, h.rest_pt), stretch=False)
    h.live.append(live)


def shouldered(h, bore, sight=(0.0, 0.0), m=1.0, pole=None, left=None, settle=True):
    """A long gun at the shoulder, pointing along bore, as aim_rifle has the rifle: the
    right shoulder lifted and rolled into the butt, the head laid on the stock, the sights
    (h.eye) brought to the right eye and moved sight=(back, up) for a recoil. m below 1 is
    a gun on its way up. With settle the eye then follows the gun to where the body let it
    go, the cheek beside the stock and not in it."""
    h.turn("clavicle.R", mb.rot("z", INTO * m) @ mb.rot("y", SHRUG * m))
    cheek(h, bore, share=m)
    rifle_to(h, bore, sight=sight, pole=pole or AIM_POLE, left=left or AIM_LEFT)
    if settle:
        eye = carried(h, "R", h.eye)
        for _ in range(5):
            h.cheek = cheek(h, bore, eye=eye)
            w = hand_depth(h, "R")
            if w is None or w[2] != "body":
                break
            eye = eye - np.asarray(w[1], float) * (w[0] + 0.003)


def aim_long(h, base, k, kit):
    """Frame k (1..6) of a shot from a long gun held in both hands (carbine, shotgun,
    crossbow), from kit: "body" is the step and the turn of each frame (lunge), "frames"
    what the gun does in it. A frame with "sight" is at the shoulder (shouldered); one with
    "grip" or "butt" has the gun low, its grip or its butt that far from the right shoulder
    (rifle_to). "state" is what its moving parts are doing (h.state): a pump back takes the
    hand on the fore-end with it."""
    b, f = kit["body"][k - 1], kit["frames"][k - 1]
    lunge(h, base, lead="L", **b)
    h.state.update(f.get("state", {}))
    fore = h.fore
    if h.state.get("pump"):
        h.fore = fore - h.bore * (h.pump * float(h.state["pump"]))
    try:
        if "sight" in f:
            m = f.get("m", 1.0)
            shouldered(h, f["bore"], f["sight"], m, kit.get("pole"), kit.get("left"), settle=m >= 1.0)
        else:
            h.look(yaw=-(b.get("hips", 0.0) + b.get("yaw", 0.0)) * 0.9, pitch=2.0)
            rifle_to(h, f["bore"], grip=f.get("grip"), butt=f.get("butt"), pole=kit["carry"][2], left=kit["carry"][3])
    finally:
        h.fore = fore


# the right elbow hangs lower behind a grip that stands under the gun than behind the wrist of a sporter stock
GRIP_POLE = (0.8, 0.3, -0.9)
# the left arm on a gun carried low, muzzle down: the hand on the near side of the fore-end, the elbow out from the ribs
LOW_LEFT = ((1.0, -0.1, -0.6), -55.0, 20.0)
CARBINE = dict(
    hit=4,
    # carried muzzle down across the front, the hand on the grip at the bottom of the ribs: (where it points, the
    # grip from the right shoulder, the right elbow, the left arm: see rifle_to)
    carry=((0.5, -0.68, -0.53), (-0.04, -0.24, -0.16), PORT_POLE, LOW_LEFT),
    body=[dict(fwd=0.0, drop=0.02, step=0.08, lift=0.03, hips=-12, yaw=-12, pitch=3),
          dict(fwd=0.03, drop=0.04, step=0.18, hips=-18, yaw=-16, pitch=6),
          dict(fwd=0.04, drop=0.05, step=0.18, hips=-20, yaw=-18, pitch=9),
          dict(fwd=0.03, drop=0.05, step=0.18, hips=-20, yaw=-18, pitch=7),
          dict(fwd=0.04, drop=0.05, step=0.18, hips=-20, yaw=-18, pitch=9),
          dict(fwd=0.02, drop=0.03, step=0.1, hips=-14, yaw=-14, pitch=5)],
    frames=[dict(bore=(0.42, -0.74, -0.52), grip=(-0.08, -0.22, -0.12)),
            dict(bore=(0.05, -0.98, -0.14), sight=(0.0, -0.02), m=0.75),
            dict(bore=(0.0, -1.0, 0.0), sight=(0.0, 0.0)),
            dict(bore=(0.0, -0.998, 0.055), sight=(0.012, 0.004)),      # a light kick: back into the shoulder, the muzzle up a little
            dict(bore=(0.0, -1.0, 0.0), sight=(0.0, 0.0)),
            dict(bore=(0.36, -0.8, -0.48), grip=(-0.08, -0.24, -0.1))],
    pole=GRIP_POLE)
SHOTGUN = dict(
    hit=3,
    # carried low across the front: the stock under the forearm, the muzzle down past the left foot
    carry=((0.58, -0.6, -0.55), (-0.02, -0.2, -0.1), PORT_POLE, ((1.0, -0.4, -0.3), -80.0, 0.0)),
    # a squarer stance than the rifle's, leaning into it: 1 up from the low ready, 2 on, 3 the shot (it kicks: the
    # muzzle climbs and the shoulders rock back), 4 the fore-end hauled back as the gun comes down out of the recoil
    # and the spent hull thrown clear, 5 forward again and back on, 6 down
    body=[dict(fwd=0.02, drop=0.03, step=0.12, hips=-16, yaw=-14, pitch=8),
          dict(fwd=0.04, drop=0.05, step=0.16, hips=-19, yaw=-17, pitch=11),
          dict(fwd=0.015, drop=0.05, step=0.16, hips=-19, yaw=-17, pitch=4),
          dict(fwd=0.03, drop=0.05, step=0.16, hips=-19, yaw=-17, pitch=8),
          dict(fwd=0.04, drop=0.05, step=0.16, hips=-19, yaw=-17, pitch=11),
          dict(fwd=0.02, drop=0.03, step=0.1, hips=-16, yaw=-14, pitch=6)],
    frames=[dict(bore=(0.04, -0.96, -0.26), sight=(0.0, -0.02), m=0.8),
            dict(bore=(0.0, -1.0, 0.0), sight=(0.0, 0.0)),
            dict(bore=(0.0, -0.975, 0.22), sight=(0.02, 0.008)),
            dict(bore=(0.0, -0.99, 0.13), sight=(0.008, 0.003), state=dict(pump=1.0, eject=True)),
            dict(bore=(0.0, -1.0, 0.02), sight=(0.0, 0.0)),
            dict(bore=(0.48, -0.7, -0.52), grip=(-0.02, -0.2, -0.1))])
CROSSBOW = dict(
    hit=4,
    carry=((0.5, -0.68, -0.53), (-0.08, -0.2, -0.14), PORT_POLE, LOW_LEFT),
    # as the carbine; after the shot the head stays down on the stock and the bow stays up until the bolt is there
    body=[dict(fwd=0.0, drop=0.02, step=0.08, lift=0.03, hips=-12, yaw=-12, pitch=3),
          dict(fwd=0.03, drop=0.04, step=0.18, hips=-18, yaw=-16, pitch=6),
          dict(fwd=0.04, drop=0.05, step=0.18, hips=-20, yaw=-18, pitch=8),
          dict(fwd=0.04, drop=0.05, step=0.18, hips=-20, yaw=-18, pitch=8),
          dict(fwd=0.04, drop=0.05, step=0.18, hips=-20, yaw=-18, pitch=8),
          dict(fwd=0.02, drop=0.03, step=0.1, hips=-14, yaw=-14, pitch=5)],
    frames=[dict(bore=(0.42, -0.74, -0.52), grip=(-0.08, -0.23, -0.12)),
            dict(bore=(0.05, -0.98, -0.14), sight=(0.0, -0.02), m=0.75),
            dict(bore=(0.0, -1.0, 0.0), sight=(0.0, 0.0)),
            dict(bore=(0.0, -0.999, 0.035), sight=(0.004, 0.001), state=dict(shot=True)),
            dict(bore=(0.0, -1.0, 0.0), sight=(0.0, 0.0), state=dict(shot=True)),
            dict(bore=(0.36, -0.8, -0.48), grip=(-0.08, -0.24, -0.1), state=dict(shot=True))],
    pole=GRIP_POLE)
LONG_KIT = {"carbine": CARBINE, "shotgun": SHOTGUN, "crossbow": CROSSBOW}

# the fist that holds the release at full draw, from the chin: to the right of it, behind it, above it (on the head)
BOW_ANCHOR = (0.075, 0.07, -0.03)
BOW_POLE_L, BOW_POLE_R = (0.7, 0.4, -0.4), (0.5, 0.9, 0.12)


def bow_hands(h, grip, fw, up, to=None, free=None, pole_l=None, pole_r=None):
    """Both hands on a bow (bow). The left fist goes to grip with the bow pointing along fw
    and standing along up (character space). The release in the right hand is on the
    string: at rest, or with to=(point, share) drawn that share of the way back to the
    point (taken on the bow's own line). With free (a point) the right hand has let go and
    its release is there instead, the string back at rest."""
    fw = _unit(fw)
    up = np.asarray(up, float)
    up = _unit(up - fw * np.dot(up, fw))
    fist_on(h, "L", grip, up, BOW_POLE_L if pole_l is None else pole_l, palm=np.cross(fw, up))
    wrap(h, "L", h.held["L"], ease=0.8)
    f = h.D[mb.rig().index["wrist.L"]] @ h.bow_fw       # where it really points
    n0, rest = carried(h, "L", h.nock0), carried(h, "L", h.rest_pt)
    if free is not None:
        T = np.asarray(free, float)
    else:
        T = n0 if to is None else n0 - f * (float(np.dot(n0 - np.asarray(to[0], float), f)) * to[1])
        h.state["string"] = "hand"
    pull = _unit(rest - T)
    thumb = _unit(np.array((0.0, 0.0, 1.0)) + np.cross((0.0, 0.0, 1.0), pull) * 0.3)     # the thumb up and in toward the face
    bring(h, "R", h.hook, T, BOW_POLE_R if pole_r is None else pole_r,
          turn=lambda: h.hand_to("R", fingers=pull, axis=thumb, lead="fingers", bend=40.0), n=6)
    wrap(h, "R", h.held["R"])


def bow_low(h, at=(-0.12, -0.36, -0.16), fw=(0.06, -0.96, -0.26), up=(-0.08, 0.0, 1.0)):
    """A bow carried low in front, an arrow on the string and the release clipped on behind
    it: the bow hand `at` from the left shoulder (to its left, back (+), up)."""
    g = h.J("upperarm01.L") + np.asarray(at, float) * arm_scale(h)
    placed(h, "RL", lambda shift: bow_hands(h, g + shift, fw, up))


BOW_SIDE_POLE = (0.7, 0.6, -0.8)       # the elbow down by the ribs and out just far enough that the string passes inside the forearm


def bow_side(h, at=(0.03, -0.3, -0.3), fw=(0.12, -0.84, -0.52), up=(-0.34, -0.42, 0.84), pole=None):
    """A bow carried in the left hand alone, low in front of that hip, an arrow on the
    string: the hand `at` from the left shoulder (to its left, back (+), up), the top limb
    tipped forward and in across the body, so that the bottom cam hangs outside the thigh
    and the string passes inside the forearm. The other hand keeps the release."""
    fw = _unit(fw)
    up = np.asarray(up, float)
    up = _unit(up - fw * np.dot(up, fw))
    fist_on(h, "L", h.J("upperarm01.L") + np.asarray(at, float) * arm_scale(h), up, BOW_SIDE_POLE if pole is None else pole, palm=np.cross(fw, up))
    wrap(h, "L", h.held["L"], ease=0.8)


def string_gap(h):
    """How far (m) the bow's string at rest passes from the middle of the forearm that holds the bow."""
    ix = mb.rig().index
    wl = ix["wrist.L"]
    on = lambda x: h.p[wl] + h.D[wl] @ (np.asarray(x, float) - h.h0[wl])
    a0, a1 = h.p[ix["lowerarm01.L"]], h.p[wl]
    best = 9.0
    for c in h.bow_cams:
        p0, p1 = on(c), on(h.nock0)
        for t in np.linspace(0.0, 1.0, 40):
            q = p0 + (p1 - p0) * t
            u = np.clip(np.dot(q - a0, a1 - a0) / np.dot(a1 - a0, a1 - a0), 0.0, 1.0)
            best = min(best, float(np.linalg.norm(q - (a0 + (a1 - a0) * u))))
    return best


def shoot_bow(h, base, k):
    """Frame k (1..6) of a shot from a compound bow. The body stands side on, the left
    shoulder to the target and the face turned over it. 1 the bow comes up, 2 the bow arm
    pushes out toward the target as the other hand draws, its elbow coming round behind, 3
    full draw: the release anchored under the jaw, the bow arm out and the arrow's line
    from that hand through the bow to the target, 4 loosed (the string is back at rest, the
    arrow gone, the release hand let back along the jaw), 5 the follow-through (the bow arm
    still up, the bow tipping forward in a loose hand), 6 down."""
    body = [dict(step=0.06, lift=0.02, hips=-30, yaw=-14, pitch=2, drop=0.01),
            dict(step=0.12, hips=-42, yaw=-22, drop=0.02),
            dict(step=0.12, hips=-46, yaw=-24, drop=0.02),
            dict(step=0.12, hips=-46, yaw=-24, drop=0.02),
            dict(step=0.12, hips=-46, yaw=-22, drop=0.02),
            dict(step=0.06, hips=-30, yaw=-14, drop=0.01)][k - 1]
    lunge(h, base, lead="L", **body)
    th = body["hips"] + body["yaw"]
    eyes_on(h, th)
    if k in (1, 6):
        if k == 6:
            h.state["arrow"] = "gone"
        bow_low(h, at=(-0.1, -0.38, -0.1), fw=(0.03, -0.99, -0.14))
        return
    h.solve()
    aim = _unit((0.0, -1.0, 0.03))
    up = np.array((0.0, 0.0, 1.0)) + (aim * 0.2 if k == 5 else 0.0)
    upv = _unit(up - aim * np.dot(up, aim))
    Dh = h.D[mb.rig().index["head"]]
    A0 = on_head(h, "chin") + Dh @ np.array((-BOW_ANCHOR[0], BOW_ANCHOR[1], BOW_ANCHOR[2])) + aim * HOOK    # the release's jaw at full draw
    s = h.J("upperarm01.L")
    reach = 0.443 * arm_scale(h) * (0.86 if k == 2 else 0.965)
    if k not in (2, 3):
        h.state["arrow"] = "gone"

    def place(shift):                           # the hand at the jaw rests on it, not in it: the whole line moves out with it
        A = A0 + shift
        lo, hi = 0.15, 1.1                      # the grip is on the arrow's line, as far out as the bow arm goes
        for _ in range(24):
            x = (lo + hi) / 2
            if np.linalg.norm(A + aim * x - upv * BOW_NOCK - aim * 0.075 - s) < reach:
                lo = x
            else:
                hi = x
        grip = A + aim * lo - upv * BOW_NOCK
        if k in (2, 3):
            bow_hands(h, grip, aim, up, to=(A, 0.5 if k == 2 else 1.0))
        else:
            bow_hands(h, grip, aim, up, free=A - aim * (0.06 if k == 4 else 0.12) - np.array((0.0, 0.0, 0.0 if k == 4 else 0.025)))
    placed(h, "R", place)


def blends(pose_a, pose_b, ts):
    """Pose functions for the moments ts on the way from pose_a to pose_b."""
    def at(t):
        def fn(h):
            ka, kb = key(h, pose_a), key(h, pose_b)
            h.set_pose(h.blend(ka[0], kb[0], t))
            h.root_shift[:] = 0
            h.solve()
        return fn
    return [at(t) for t in ts]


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

    def fire(h):            # the kick: muzzle up, elbows giving
        pose_b(h)
        s_ = h.J("upperarm01.R")
        h.arm_ik("R", (s_[0] + 0.1, s_[1] - 0.53, s_[2] + 0.07), pole=(-1.0, 0.2, -0.8))
        h.arm_ik("L", (s_[0] + 0.14, s_[1] - 0.44, s_[2] + 0.02), pole=(1.0, 0.3, -0.8))
        h.turn("wrist.R", mb.rot("x", -16.0))
        h.look(yaw=-4, pitch=0)
        fist(h, "R", 55.0)
    up = blends(pose_a, pose_b, (0.4, 0.8))
    return h, {"a": pose_a, "strike": up + [pose_b, fire, pose_b] + blends(pose_a, pose_b, (0.45,)), "hit": 4}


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
    jerrycan(h, "L")

    def base(h):
        guard(h, 0.7)

    def can(h):
        """The can hangs at his side whatever the other hand does: a weight hangs under the shoulder
        that carries it, and the arm goes out only as far as it takes to keep the can off the leg."""
        h.solve()
        sl, sr = h.J("upperarm01.L"), h.J("upperarm01.R")
        out = sl - sr
        out[2] = 0.0
        out = _unit(out)
        front = np.cross(out, (0.0, 0.0, 1.0))
        ix = mb.rig().index
        ln = 0.97 * sum(float(np.linalg.norm(h.h0[ix[b + ".L"]] - h.h0[ix[a + ".L"]]))
                        for a, b in (("upperarm01", "lowerarm01"), ("lowerarm01", "wrist")))
        leg = [h.J(n + ".L") for n in ("upperleg01", "lowerleg01", "foot")]

        def leg_at(z):                          # where the leg's own line is at that height
            if z >= leg[0][2]:
                return leg[0]
            for p0, p1 in zip(leg, leg[1:]):
                if p1[2] <= z <= p0[2] and p0[2] - p1[2] > 1e-6:
                    return p0 + (p1 - p0) * ((p0[2] - z) / (p0[2] - p1[2]))
            return None

        side = 0.1
        for _ in range(4):
            at = sl + out * side + front * 0.02 - np.array((0.0, 0.0, math.sqrt(max(ln * ln - side * side, 1e-4))))
            short = 0.0
            for dz, gap in ((0.0, 0.2), (-0.21, 0.17)):         # the fist, and the middle of the can under it
                q = leg_at(at[2] + dz)
                if q is not None and abs(float(np.dot(at - q, front))) < 0.2:
                    short = max(short, gap - float(np.dot(at - q, out)))
            if short <= 0.002:
                break
            side += short
        h.arm_ik("L", at, pole=out - front * 0.7 - np.array((0.0, 0.0, 0.2)))
        h.hand_to("L", fingers=out * 0.1 - np.array((0.0, 0.0, 1.0)), axis=front)
        fist(h, "L")

    def pose_a(h):
        base(h)
        h.lean(roll=-4)
        h.solve()
        hand_at(h, "R", "upperleg01", (0.2, -0.22, 0.12), (1.0, 0.5, -0.5))
        h.hand_to("R", axis=(0.25, -0.8, 0.5), palm=(1.0, 0.1, 0.2))
        can(h)
        fist(h, "R")
    return h, {"a": pose_a, "strike": [lambda h, k=k: slash(h, base, k, 0.8, can) for k in range(1, 7)], "hit": 4}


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

    def base(h):
        guard(h, 0.35)

    def pose_a(h):          # blade low and forward, the empty hand up
        base(h)
        hand_at(h, "R", "spine03", (0.2, -0.3, -0.04), (1.0, 0.5, -0.6))
        h.hand_to("R", axis=(0.25, -0.8, 0.5), palm=(1.0, 0.1, 0.2))
        hand_at(h, "L", "spine01", (0.15, -0.26, -0.04), (1.0, 0.4, -0.8))
        fist(h, "R")
        fist(h, "L", 30.0)
    return h, {"a": pose_a, "strike": [lambda h, k=k: slash(h, base, k, 0.86) for k in range(1, 7)], "hit": 4}      # a tall man: a full stride of his leaves the frame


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

    bar_in_fist(h, "R", back=0.18, fwd=0.56)
    h.held["L"] = 0.012

    def base(h):
        guard(h, 0.6)

    def both(h, at, d, span, pole=(1.0, 0.5, -0.5), th=0.0):
        """The right fist at a spot from the right shoulder with the bar pointing along d, the left fist span up the
        bar; th turns the spot, the elbows and the bar with a trunk that has turned that far to the left."""
        d = _unit(_rz(d, th))
        hand_with(h, "R", at, pole, th)
        h.hand_to("R", axis=d, bend=60.0)
        d = h.D[mb.rig().index["wrist.R"]] @ h.blade      # where it really points, the wrist having its limits
        fist_on(h, "L", fist_now(h, "R") + d * span, d, _rz((1.0, 0.4, -0.7), th))
        fist(h, "R")
        fist(h, "L")

    def pose_a(h):          # the bar across him like a gate
        base(h)
        both(h, (0.02, -0.2, -0.34), (0.62, -0.1, 0.78), 0.42)

    def smash(h, k):
        """Both hands slide to the end of the bar and bring it over and down, the way a sledge is swung: 1 the bar
        goes back over the right shoulder, the weight onto the back foot and the back arched, 2 the left foot steps
        in under it, 3 the hips drive in and the bar comes over, 4 it lands, the trunk folding down behind it and
        the rear heel up, 5 it carries on down, 6 he comes back up. Two hands on one bar hold the shoulders nearly
        square, so the turn is small and the fold of the trunk does the work."""
        #                  the leading (left) foot and the rear one: outward, ahead, up, toes out, heel
        body = [dict(hips=-16, yaw=-16, pitch=-8, roll=-2, fwd=-0.07, side=-0.03, drop=0.02, front=(0.0, 0.05, 0.0, 0, 12), rear=(0.03, -0.14, 0.0, 34, 0)),
                dict(hips=-10, yaw=-20, pitch=-6, roll=-2, fwd=0.0, side=-0.02, drop=0.03, front=(0.0, 0.2, 0.06, 0, 0), rear=(0.03, -0.14, 0.0, 34, 0)),
                dict(hips=6, yaw=-10, pitch=6, fwd=0.11, drop=0.07, front=(0.0, 0.36, 0.0, 4, 0), rear=(0.03, -0.14, 0.0, 18, 24)),
                dict(hips=14, yaw=4, pitch=20, fwd=0.17, drop=0.11, front=(0.0, 0.36, 0.0, 4, 0), rear=(0.03, -0.14, 0.0, 2, 44)),
                dict(hips=16, yaw=8, pitch=30, fwd=0.17, drop=0.13, front=(0.0, 0.36, 0.0, 4, 0), rear=(0.03, -0.12, 0.0, -4, 52)),
                dict(hips=4, yaw=2, pitch=8, fwd=0.07, drop=0.04, front=(0.0, 0.16, 0.02, 0, 0), rear=(0.02, -0.07, 0.0, 12, 10))][k - 1]
        th = body["hips"] + body["yaw"]
        # the left hand drops to the butt of the bar, under the right; (right fist from the right shoulder, where the bar points, left fist along it, turned with the body or not)
        arm = [((-0.15, -0.22, 0.3), (0.0, 0.35, 0.94), -0.105, True), ((-0.16, -0.14, 0.5), (0.0, 0.8, 0.6), -0.105, True),
               ((-0.16, -0.36, 0.34), (0.0, -0.2, 0.98), -0.105, True), ((-0.16, -0.48, 0.02), (0.0, -0.85, 0.5), -0.105, False),
               ((-0.17, -0.33, -0.26), (0.05, -0.9, -0.44), -0.105, False), ((-0.08, -0.26, -0.26), (0.4, -0.4, 0.82), 0.3, False)][k - 1]
        footing(h, base, lead="L", **body)
        both(h, arm[0], arm[1], arm[2], (1.0, 0.3, -0.7), th if arm[3] else 0.0)
        eyes_on(h, th, pitch=-0.6 * body["pitch"])
    return h, {"a": pose_a, "strike": [lambda h, k=k: smash(h, k) for k in range(1, 7)], "hit": 4}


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

    def base(h):
        stand(h, "standing02", mix=("standing01", 0.3))
        stance(h, narrow=7)
        h.lean(pitch=12)
        h.solve()

    def pose_a(h):
        base(h)
        c = h.J("spine04")
        # arms hugged across his front: the elbows forward of his sides so that the forearms lie on the hoodie, one over the other
        h.arm_ik("R", (0.045, c[1] - 0.205, c[2] + 0.095), pole=(-1.0, -0.35, -0.5))
        h.arm_ik("L", (-0.04, c[1] - 0.225, c[2] + 0.02), pole=(1.0, -0.35, -0.5))
        h.look(yaw=6, pitch=2)
        fist(h, "R", 45.0)
        fist(h, "L", 45.0)

    return h, {"a": pose_a, "strike": [lambda h, k=k: swing_fist(h, base, k, 0.8, tight=True) for k in range(1, 7)], "hit": 4}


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

    bar_in_fist(h, "R", back=0.12, fwd=0.46)

    def base(h):
        guard(h, 0.65)

    def pose_a(h):          # the bar rides his shoulder
        base(h)
        hand_at(h, "R", "shoulder01", (0.02, -0.2, -0.1), (1.0, 0.3, -0.9))
        h.hand_to("R", axis=(-0.1, 0.62, 0.78), palm=(1.0, 0.0, 0.0))
        on_hip(h, "L")
        h.look(yaw=6, tilt=-4)
        fist(h, "R")
        fist(h, "L", 30.0)
    return h, {"a": pose_a, "strike": [lambda h, k=k: chop(h, base, k) for k in range(1, 7)], "hit": 4}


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

    def base(h):
        guard(h, 0.7)

    def pose_a(h):          # a hand shading her eyes, the knife down by her leg
        base(h)
        hand_at(h, "L", "head", (0.095, -0.13, 0.075), (1.0, 0.1, -0.3))
        hand_at(h, "R", "upperleg01", (0.17, -0.12, 0.06), (1.0, 0.6, -0.4))
        h.hand_to("R", axis=(0.1, -0.85, -0.5), palm=(1.0, 0.0, 0.1))
        h.relax("L")
        h.look(yaw=-8, pitch=-4)
        fist(h, "R")
    return h, {"a": pose_a, "strike": [lambda h, k=k: slash(h, base, k, 0.9) for k in range(1, 7)], "hit": 4}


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
    "partner": dict(build=build_partner, layered=True, walk="-"),
    "teen": dict(build=build_teen, layered=True, walk="R"),
    "child": dict(build=build_child, layered=True),
    "elder": dict(build=build_elder, layered=True, walk="R"),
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


for _v in "nfm":           # the hero as they fight, one per weapon: listed in people.json under the hero ("arms")
    for _w in HERO_ARMS:
        # carry: what is drawn over the unarmed hero while they stand and walk armed. "item": only the weapon
        # in the hand; "all": the whole figure (a rifle takes both hands, so the pose is its own)
        CAST["hero_%s-%s" % (_v, _w)] = dict(build=lambda v=_v, w=_w: build_hero(v, w), layered=True, of="hero_" + _v, arm=_w,
                                             carry="all" if _w in HERO_BOTH else "item", over=HERO_OVER.get(_w))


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
    bpy.ops.mesh.primitive_cylinder_add(radius=GROUND_R * M, depth=0.02, vertices=64, location=(0, 0, -0.01))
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


# ---- keeping hands (and what they hold) out of the body
def _ray_dirs():
    d = [(1, 0, 0), (-1, 0, 0), (0, 1, 0), (0, -1, 0), (0, 0, 1), (0, 0, -1)]
    d += [(x, y, z) for x in (1, -1) for y in (1, -1) for z in (1, -1)]
    d += [(x, y, 0) for x in (1, -1) for y in (1, -1)] + [(x, 0, z) for x in (1, -1) for z in (1, -1)]
    R = mb.rot("z", 11.0) @ mb.rot("x", 7.0) @ mb.rot("y", 5.0)     # off the mesh's own grid
    return [Vector((R @ _unit(v)).tolist()) for v in d]


RAYS = None
CLEAR_SKIP = ("eyes", "brows", "lashes", "teeth", "tongue")


class Clear:
    """Finds a hand, a wrist or something held that has sunk into the torso, the legs, the
    head or what is worn on them, and moves the wrist until it is out.

    A garment that encloses space (a shirt, trousers, a hat's crown) is tested by rays from
    the point: each surface crossed outward counts +1, inward -1, so the mean over all
    directions is how many layers enclose the point, whatever is nested or open at the
    neck. A sheet (an apron, a brim, a strap) encloses nothing: there the test is whether
    the hand straddles it."""

    def __init__(self, h, skip=()):
        """skip: layers whose held things are left out of the test (see clear_hands)."""
        global RAYS
        RAYS = RAYS or _ray_dirs()
        self.h = h
        ix = mb.rig().index
        arm = np.zeros(h.nb, bool)
        for s_ in "LR":
            arm[_below("upperarm01." + s_)] = True
        self.obst = []
        for name, p in h.parts.items():
            if name in CLEAR_SKIP:
                continue
            wa = p.w[:, arm].sum(1)
            faces = [f for f in p.faces if max(wa[v] for v in f) < 0.5]
            if len(faces) >= 8:
                self.obst.append(dict(name=name, part=p, faces=faces, thin=None))
        for obj, bi, rest, _layer in h.props:
            if arm[bi] or len(obj.data.polygons) < 4 or obj.name in getattr(h, "loose", ()):
                continue
            v = np.array([x.co[:] for x in obj.data.vertices], float)
            self.obst.append(dict(name=obj.name, prop=(bi, rest), v=v, faces=[tuple(pl.vertices) for pl in obj.data.polygons], thin=None))
        self.test = {}
        for s_ in "LR":
            hb = np.zeros(h.nb, bool)
            hb[_below("wrist." + s_)] = True
            hb[ix["lowerarm02." + s_]] = True
            sa = np.zeros(h.nb, bool)
            sa[_below("upperarm01." + s_)] = True
            pts = []
            for p in h.parts.values():
                idx = np.nonzero(p.w[:, hb].sum(1) > 0.5)[0]
                if len(idx):
                    pts.append((p, idx[::max(1, len(idx) // 240)]))
            props = []
            for obj, bi, rest, layer in h.props:
                if not sa[bi] or layer in skip or obj.name in getattr(h, "loose", ()):
                    continue
                me = obj.data
                v = np.array([x.co[:] for x in me.vertices], float)
                out = [v]
                for e in me.edges:
                    a, b = v[e.vertices[0]], v[e.vertices[1]]
                    n = int(np.linalg.norm(b - a) / 0.012)
                    if n > 1:
                        t = np.linspace(0, 1, n + 1)[1:-1, None]
                        out.append(a * (1 - t) + b * t)
                out.append(np.array([v[list(pl.vertices)].mean(0) for pl in me.polygons]))
                loc = np.concatenate(out)
                props.append((bi, rest, loc[::max(1, len(loc) // 160)], float(getattr(h, "soft", {}).get(obj.name, 0.0))))
            self.test[s_] = (pts, props)

    # -- geometry in the pose solved now
    def _prop_pts(self, bi, rest, loc):
        h = self.h
        B = np.eye(4)
        B[:3, :3] = h.D[bi]
        B[:3, 3] = h.p[bi]
        Mx = B @ rest
        return loc @ Mx[:3, :3].T + Mx[:3, 3]

    def _skin(self, p, idx):
        h = self.h
        return h.skinned(p, idx)

    def points(self, side):
        pts, props = self.test[side]
        out = [self._skin(p, idx) for p, idx in pts] + [self._prop_pts(*pr[:3]) for pr in props]
        return np.concatenate(out) if out else np.zeros((0, 3))

    def give(self, side):
        """How far each of points(side) may press into what is worn (h.soft: a rifle's butt is pulled into the shoulder of a coat)."""
        pts, props = self.test[side]
        out = [np.zeros(len(idx)) for _p, idx in pts] + [np.full(len(pr[2]), pr[3]) for pr in props]
        return np.concatenate(out) if out else np.zeros(0)

    def build(self):
        """The obstacles for the pose solved now (the arms may move after this; these do not)."""
        h = self.h
        for o in self.obst:
            v = h.skinned(o["part"]) if "part" in o else self._prop_pts(o["prop"][0], o["prop"][1], o["v"])
            o["lo"], o["hi"] = v.min(0) - 0.02, v.max(0) + 0.02
            o["bvh"] = BVHTree.FromPolygons(v.tolist(), o["faces"])
            if o["thin"] is None:
                o["thin"] = self._is_thin(o, v)

    def _wind(self, bvh, p):
        """(layers enclosing p, shortest way out as (distance along the surface normal, that normal))."""
        tot = 0
        best = None
        o0 = Vector(p)
        for d in RAYS:
            o = o0
            cnt = 0
            last = None
            for _ in range(10):
                loc, nor, _i, _dist = bvh.ray_cast(o, d)
                if loc is None:
                    break
                cnt += 1 if nor.dot(d) > 0 else -1
                last = (loc, nor)
                o = loc + d * 2e-4
            tot += cnt
            if last is not None:
                n = last[1] if last[1].dot(d) > 0 else -last[1]
                dep = (last[0] - o0).dot(n)
                if best is None or dep < best[0]:
                    best = (dep, np.array(n))
        return tot / len(RAYS), best

    def _is_thin(self, o, v):
        fs = o["faces"]
        hits = n = 0
        for f in fs[::max(1, len(fs) // 24)]:
            q = v[list(f)]
            c = q.mean(0)
            nr = np.cross(q[1] - q[0], q[2] - q[0])
            ln = np.linalg.norm(nr)
            if ln < 1e-12:
                continue
            nr /= ln
            n += 1
            if max(abs(self._wind(o["bvh"], c - nr * 0.012)[0]), abs(self._wind(o["bvh"], c + nr * 0.012)[0])) >= 0.6:
                hits += 1
        return n == 0 or hits < 0.5 * n

    def worst(self, side):
        """(depth, way out, what) for the point of this hand that is deepest in something, or None."""
        P = self.points(side)
        if not len(P):
            return None
        wr = self.h.p[mb.rig().index["wrist." + side]]
        centre = self.h.bone_point("wrist." + side, 0.5)
        best = None
        mine = getattr(self.h, "grips", {}).get(side, ())
        G = self.give(side)
        for o in self.obst:
            if o["name"] in mine:       # what this hand is closed round is not in its way
                continue
            sel = np.all((P > o["lo"]) & (P < o["hi"]), axis=1)
            for p, soft in zip(P[sel], G[sel] if o["name"] != "body" else np.zeros(int(sel.sum()))):
                near = o["bvh"].find_nearest(Vector(p), 0.09)
                if near[0] is None:
                    continue
                if o["thin"]:
                    if near[3] > 0.005:
                        continue
                    n = np.array(near[1])
                    side_c = 1.0 if float(np.dot(centre - np.array(near[0]), n)) >= 0 else -1.0
                    if soft:                # a strap gives way under what is pressed into the coat
                        continue
                    dep = 0.005 - side_c * float(np.dot(p - np.array(near[0]), n))
                    cand = (dep, n * side_c, o["name"])
                else:
                    w, way = self._wind(o["bvh"], p)
                    if abs(w) < 0.6 or way is None:
                        continue
                    cand = (way[0] - soft, way[1], o["name"])
                if best is None or cand[0] > best[0]:
                    best = cand
        return best

    def resolve(self, sides="LR", tol=0.003, margin=0.005, reach=0.2):
        """Move each wrist until its hand is clear. Returns {side: (depth found, depth left, in what)}."""
        h = self.h
        h.solve()
        self.build()
        ix = mb.rig().index
        rep = {}
        for s_ in sides:
            first = None
            start = h.p[ix["wrist." + s_]].copy()
            keep = (1e9, h.get_pose())
            for _ in range(14):
                w = self.worst(s_)
                d = 0.0 if w is None else w[0]
                if first is None:
                    first = (d, w[2] if w else "")
                if d < keep[0]:
                    keep = (d, h.get_pose())
                if d < tol:
                    break
                tgt = h.p[ix["wrist." + s_]] + w[1] * (d + margin)
                if np.linalg.norm(tgt - start) > reach:
                    break
                h.nudge_wrist(s_, tgt)
            h.set_pose(keep[1])
            h.solve()
            rep[s_] = (first[0], keep[0], first[1])
        return rep


def clear_hands(h, mode=None, only=None):
    """Take the hands of the pose solved now out of the body (see Clear). Looks whose hands
    belong in something say so with h.buried = "LR".

    mode picks what counts as held: h.clear_skip = {mode: layers left out}. An armed hero
    standing or walking ("carry") is tested with the flashlight of the unarmed sheets, not
    the weapon, so the hands come out exactly where those sheets have them and the weapon's
    layer can be drawn over them; the weapon itself is then checked without moving anything
    (carry_depth). Mode "set" moves nothing and reports what is left in (see frames_for)."""
    if not hasattr(h, "parts"):
        return {}
    cache = h.__dict__.setdefault("_clears", {})
    if mode == "set":       # both hands are on one thing and the pose has cleared it (placed): look, do not move
        rep = {}
        for s_ in "LR":
            w = hand_depth(h, s_)
            if w is not None:
                rep[s_] = (w[0], w[0], w[2])
        return rep
    if mode not in cache:
        cache[mode] = Clear(h, tuple(getattr(h, "clear_skip", {}).get(mode, ())))
    h._clear = cache[mode]
    sides = "".join(s_ for s_ in (only or "LR") if s_ not in getattr(h, "buried", ""))
    return h._clear.resolve(sides) if sides else {}


def hand_depth(h, side):
    """(depth, the way out, in what) for the deepest point of side's hand, or of what it
    holds, in the body in the pose solved now; None if it is clear (or nothing is built)."""
    if os.environ.get("PEOPLE_NOCLEAR") or not all(p.obj is not None for p in getattr(h, "parts", {"": h}).values()):
        return None
    cache = h.__dict__.setdefault("_clears", {})
    if None not in cache:
        cache[None] = Clear(h, tuple(getattr(h, "clear_skip", {}).get(None, ())))
    h.solve()
    cache[None].build()
    w = cache[None].worst(side)
    return None if w is None or w[0] < 0.003 else w


def placed(h, side, place, tries=10):
    """Run place(shift), which puts side's hand somewhere and turns it, until the hand and
    what it holds are out of the body: each try is moved by the way out the last one found.
    side "RL": both hands are on one thing, which place() moves as a whole.
    For a pose where the hand's direction matters (a rifle, a pistol with the other hand
    closed over it): the pass put() makes on every column moves the wrist and lets the hand
    swing with the forearm, which would turn a rifle through the left hand's grip."""
    shift = np.zeros(3)
    best = last = None
    for i in range(tries):
        place(shift)
        ws = [w for w in (hand_depth(h, s_) for s_ in side) if w is not None]
        if not ws:
            return shift
        w = max(ws, key=lambda w_: w_[0])
        if best is None or w[0] < best[0]:
            best = (w[0], shift.copy())
        way = np.asarray(w[1], float)
        if last is not None and float(np.dot(way, last)) < -0.3:
            way = np.array((0.0, -1.0, 0.0))    # caught between two things that push it back and forth (a strap, the vest under it): out in front clears both
        last = np.asarray(w[1], float)
        shift = shift + way * (w[0] + 0.006)
    place(best[1])
    return best[1]


def key(h, fn):
    """One key pose: bone rotations and where the root sits (a lunge moves it). A forearm
    the pose turned past what a forearm can do is let off by its elbow (ease_elbow)."""
    h.state = {}
    fn(h)
    for s_ in "LR":
        if s_ not in getattr(h, "buried", "") and s_ not in getattr(h, "both_hands", ""):
            h.solve()
            if abs(turned(h, s_)) > TURN_MOST:
                h.eased = getattr(h, "eased", [])
                h.eased.append((s_, ease_elbow(h, s_)))
    return (h.get_pose(), h.root_shift.copy())


def put(h, fr):
    """Pose h as one sheet column and stand it on the ground. A column is a pose, or
    (pose, where the root sits), (pose, root, clearance mode) or (pose, root, mode, state):
    state is what the pose says of the things held (h.state: a string drawn, a bolt gone)."""
    L, shift, mode, state = (tuple(fr) + (None, None, None))[:4] if isinstance(fr, tuple) else (fr, None, None, None)
    h.state = dict(state or {})
    h.set_pose(L)
    h.root_shift[:] = 0
    if shift is not None:
        h.root_shift[:] = shift
    rep = {} if os.environ.get("PEOPLE_NOCLEAR") else clear_hands(h, mode)
    h.apply()
    return rep


def carry_depth(h):
    """How deep (m) the weapon an armed hero carries sits in the body in the pose applied
    now, and in what. Nothing is moved: the hands stay where the unarmed sheets have them."""
    cache = h.__dict__.setdefault("_clears", {})
    if None not in cache:
        cache[None] = Clear(h, tuple(getattr(h, "clear_skip", {}).get(None, ())))
    c = cache[None]
    h.solve()
    c.build()
    w = c.worst("R")
    return (0.0, "") if w is None else (float(w[0]), w[2])


def along(h, keys, t):
    """The pose at t on a path of keys [(time, key)], eased only by where the times sit."""
    for (t0, k0), (t1, k1) in zip(keys, keys[1:]):
        if t <= t1:
            u = (t - t0) / (t1 - t0)
            if u <= 0.0:
                return k0
            if u >= 1.0:
                return k1
            return (h.blend(k0[0], k1[0], u), k0[1] * (1 - u) + k1[1] * u)
    return keys[-1][1]


def layout(poses, walk=None):
    """{animation: (first column, count)} in the order the columns are rendered.

    The hero: the standing pose, the walk, and for an armed hero the attack. Someone you
    fight: the stance, the attack, the walk. A neighbour or one of the family: the gesture
    (pose "a" to pose "b"), then the walk and the attack if they have them (the attack
    last, so adding one leaves the columns already rendered where they were)."""
    if "static" in poses:
        return {"idle": (0, 1)}
    ns = len(poses.get("strike", ()))
    if "walk" in poses:
        a = {"idle": (0, 1), "walk": (1, WALK)}
        if ns:
            a["strike"] = (1 + WALK, ns)
        return a
    if "b" not in poses:
        a = {"idle": (0, 1), "strike": (1, ns)}
        if walk:
            a["walk"] = (1 + ns, WALK)
        return a
    a = {"idle": (0, len(FIDGET))}
    n = len(FIDGET)
    if walk:
        a["walk"] = (n, WALK)
        n += WALK
    if ns:
        a["strike"] = (n, ns)
    return a


def frames_for(h, poses, walk=None):
    """The sheet's columns as poses, in the order layout() gives: the standing pose and
    what follows it, one walk cycle (walk = which arms keep their standing pose), an attack.

    A neighbour's columns run from pose "a" to pose "b" at the FIDGET times, through any
    "via" keys [(time, pose)] that steer a hand round the body; the game plays them out
    and back. A "strike" is one pose per column (wind-up, swing, hit, follow-through,
    recovery), which the game plays once, forward. An armed hero's standing pose and walk
    are cleared as the unarmed sheets were ("carry", see clear_hands). poses["held"] names
    the animations whose poses keep both hands on one thing and take it out of the body
    themselves (placed): their columns are checked but not moved ("set")."""
    if "static" in poses:
        return [None]
    out = {}
    held = poses.get("held", ())
    if "walk" in poses:
        mode = "carry" if poses.get("carry") else "set" if "walk" in held else None
        h.state = {}
        poses["idle"](h)
        out["idle"] = [(h.get_pose(), None, mode, dict(h.state))]
        out["walk"] = []
        for k in range(WALK):
            h.state = {}
            poses["walk"](h, k / WALK)
            out["walk"].append((h.get_pose(), None, mode, dict(h.state)))
    else:
        ka = key(h, poses["a"])
        if "b" in poses:
            keys = [(0.0, ka)] + [(t, key(h, fn)) for t, fn in poses.get("via", [])] + [(1.0, key(h, poses["b"]))]
            out["idle"] = [along(h, keys, t) for t in FIDGET]
        else:
            out["idle"] = [ka]
        if walk:
            out["walk"] = []
            for k in range(WALK):
                carry_walk(h, k / WALK, ka[0], walk)
                out["walk"].append(h.get_pose())
    if "strike" in poses:
        out["strike"] = []
        for fn in poses["strike"]:
            kf = key(h, fn)
            out["strike"].append(kf + ("set" if "strike" in held else None, dict(h.state)))
    order = sorted(layout(poses, walk).items(), key=lambda kv: kv[1][0])
    return [fr for an, _span in order for fr in out[an]]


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
    # the albedo and normal passes of these frames are clean, so the denoiser can take them as
    # they are: that saves a quarter of every frame and changes it by under one grey level
    scene.cycles.denoising_prefilter = "FAST"
    nmat = normal_mat()
    h, poses = CAST[name]["build"]()
    h.build()
    frames = frames_for(h, poses, CAST[name].get("walk"))
    lo = h.layer_objects()
    cols = [int(c) for c in os.environ.get("PEOPLE_COLS", "").split(",") if c] or range(len(frames))
    cols = [c for c in cols if c < len(frames)]
    rows = [int(c) for c in os.environ.get("PEOPLE_ROWS", "").split(",") if c] or range(ROWS)
    anims = layout(poses, CAST[name].get("walk"))
    armed = bool(CAST[name].get("of"))
    carry = set(range(anims["strike"][0])) if armed and poses.get("carry") else set()
    if armed and CAST[name].get("over"):        # the attack is another weapon's, this one in the hand: only it is drawn
        carry |= set(range(anims["strike"][0], sum(anims["strike"])))
    for col in cols:
        put(h, frames[col])
        for f in rows:
            ROOT_OBJ.rotation_euler = (0, 0, facing_angle(f))
            for suffix, vis, holdout, shadow in passes_for(name, lo):
                if col in carry and suffix != "_item":
                    continue        # body and clothes are the unarmed sheets': only what is carried differs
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
    kind = "armed" if armed else ("walk" if "walk" in poses else ("static" if "static" in poses else ("fidget" if "b" in poses else "strike")))
    meta = {"layers": [p[0] for p in passes_for(name, lo)], "kind": kind, "cell": [CELL_W, CELL_H],
            "anims": {k: list(v) for k, v in anims.items()}}
    if "strike" in poses:
        meta.update(strike=len(poses["strike"]), hit=int(poses.get("hit", len(poses["strike"]) // 2 + 1)), aimed=bool(poses.get("aimed")))
    json.dump(meta, open(os.path.join(CACHE, name + ".json"), "w"))


def anims_for(name, meta):
    """name -> (first column, count). The hero's sheet is the standing pose then the walk;
    someone you fight has their stance, then the strike, then the walk."""
    if "anims" in meta:
        return {k: tuple(v) for k, v in sorted(meta["anims"].items(), key=lambda kv: kv[1][0])}
    kind = meta["kind"]
    if kind == "walk":
        return {"idle": (0, 1), "walk": (1, WALK)}
    if kind == "strike":
        anims = {"idle": (0, 1), "strike": (1, meta["strike"])}
    else:
        anims = {"idle": (0, 1 if kind == "static" else len(FIDGET))}
    if kind in ("fidget", "strike") and CAST[name].get("walk"):
        anims["walk"] = (sum(anims[list(anims)[-1]]), WALK)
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
DISC = ((_xx - FOOT_X) / (GROUND_R * M * rh.PX_PER_UNIT * SS + 3)) ** 2 + ((_yy - FOOT_Y) / (GROUND_R / 2 * M * rh.PX_PER_UNIT * SS + 3)) ** 2 <= 1.0


# A frame's box in an atlas is a multiple of ATLAS_STEP each way, has at least ATLAS_PAD clear
# pixels round what is drawn, and starts ATLAS_PAD past a multiple of ATLAS_STEP. So texture
# blocks (4 pixels) and the half-size normal sheet (2) never straddle two frames, and neither
# do the pixels of the mipmaps the game reaches: the second (4) ends on every box edge, and a
# pixel of the third (8, the smallest in use, at the furthest zoom out) that lies across an
# edge holds only the two frames' clear pads.
ATLAS_PAD = 4
ATLAS_STEP = 8
ATLAS_FILE = "atlas.json"


def atlas_pack(img, nrm, cols, rows, cw, ch):
    """Pack a sheet's frames close. A sheet is a grid (rows of ch, cols of cw) in which most
    of every cell is empty, and a compressed texture costs the same per pixel empty or
    full: here each frame is cut to what is drawn in it and the pieces are laid in rows.

    img is the grid sheet, nrm its normal sheet at half size. Returns (atlas, its normal
    atlas at half size, places): six numbers a frame, row by row: x, y, w, h of the frame
    in the atlas, then where its top left corner was in its cell (it can be a few pixels
    before the cell's edge). An empty frame is six zeros."""
    boxes = []
    for r in range(rows):
        for c in range(cols):
            ys, xs = np.nonzero(img[r * ch:(r + 1) * ch, c * cw:(c + 1) * cw, 3] > 3)
            if not len(xs):
                boxes.append(None)
                continue
            x0 = (int(xs.min()) - ATLAS_PAD) // 2 * 2       # may start before its cell: the pad is kept
            y0 = (int(ys.min()) - ATLAS_PAD) // 2 * 2
            w = -(-(int(xs.max()) + 1 + ATLAS_PAD - x0) // ATLAS_STEP) * ATLAS_STEP
            h = -(-(int(ys.max()) + 1 + ATLAS_PAD - y0) // ATLAS_STEP) * ATLAS_STEP
            boxes.append((r, c, x0, y0, w, h))
    live = sorted((b for b in boxes if b), key=lambda b: (-b[5], -b[4]))
    W = max([b[4] for b in live] + [64, int(math.ceil(math.sqrt(sum(b[4] * b[5] for b in live) * 1.08) / ATLAS_STEP)) * ATLAS_STEP])
    while True:
        place, x, y, shelf = {}, 0, 0, 0
        for b in live:
            if x + b[4] > W:
                x, y, shelf = 0, y + shelf, 0
            place[b[:2]] = (x, y)
            x += b[4]
            shelf = max(shelf, b[5])
        H = max(y + shelf, ATLAS_STEP)
        if H <= 4088 or W >= 4088:
            break
        W += 256
    place = {k: (x + ATLAS_PAD, y + ATLAS_PAD) for k, (x, y) in place.items()}
    W, H = W + ATLAS_STEP, H + ATLAS_STEP
    out = np.zeros((H, W, 4), np.uint8)
    nout = np.zeros((H // 2, W // 2, 4), np.uint8)
    nout[..., :3] = (128, 128, 255)
    places = []
    for b in boxes:
        if b is None:
            places += [0, 0, 0, 0, 0, 0]
            continue
        r, c, x0, y0, w, h = b
        ax, ay = place[(r, c)]
        # only what is inside its own cell is copied: sx.. are the cell's pixels, dx.. where they go
        sx0, sy0, sx1, sy1 = max(x0, 0), max(y0, 0), min(x0 + w, cw), min(y0 + h, ch)
        dx, dy = ax + sx0 - x0, ay + sy0 - y0
        out[dy:dy + sy1 - sy0, dx:dx + sx1 - sx0] = img[r * ch + sy0:r * ch + sy1, c * cw + sx0:c * cw + sx1]
        nout[dy // 2:(dy + sy1 - sy0) // 2, dx // 2:(dx + sx1 - sx0) // 2] = nrm[(r * ch + sy0) // 2:(r * ch + sy1) // 2,
                                                                               (c * cw + sx0) // 2:(c * cw + sx1) // 2]
        places += [ax, ay, w, h, x0, y0]
    return out, nout, places


def _atlas_index():
    p = os.path.join(OUT_DIR, ATLAS_FILE)
    return json.load(open(p)) if os.path.exists(p) else {}


def _atlas_write(at):
    json.dump(at, open(os.path.join(OUT_DIR, ATLAS_FILE), "w"), separators=(",", ":"), sort_keys=True)


def _index_sheets(idx):
    """Every (file name without .png, sheet) in people.json: a look's layers in each of its sheets."""
    for look, info in idx.items():
        found = [info[an] for an in ("idle", "walk", "strike") if an in info]
        for arm in info.get("arms", {}).values():
            found += [arm[k] for k in ("carry", "strike") if k in arm]
        for sh in found:
            for suf in sh.get("layers", info["layers"]):
                yield look + suf + sh["file"], sh


def to_atlas(names=None):
    """Repack the grid sheets already in assets/people as atlases, in place (mode `atlas`).
    A sheet atlas.json lists is one already; a look's sheets are redone by `pack`."""
    idx = json.load(open(os.path.join(OUT_DIR, "people.json")))
    at = _atlas_index()
    was = now = 0
    for name, sh in sorted(_index_sheets(idx), key=lambda kv: kv[0]):
        p = os.path.join(OUT_DIR, name + ".png")
        if name in at or not os.path.exists(p) or (names and not any(name == n or name.startswith(n + "_") for n in names)):
            continue
        img = np.asarray(Image.open(p).convert("RGBA"))
        nrm = np.asarray(Image.open(p[:-4] + "_n.png").convert("RGBA"))
        cols, cw, ch = int(sh["cols"]), int(sh["cw"]), int(sh["ch"])
        if img.shape[:2] != (ch * ROWS, cw * cols) or nrm.shape[:2] != (ch * ROWS // 2, cw * cols // 2):
            print("  %s is not the grid people.json describes, left alone" % name, flush=True)
            continue
        a, n, places = atlas_pack(img, nrm, cols, ROWS, cw, ch)
        Image.fromarray(a, "RGBA").save(p, optimize=True)
        Image.fromarray(n, "RGBA").save(p[:-4] + "_n.png", optimize=True)
        at[name] = places
        was += img.shape[0] * img.shape[1]
        now += a.shape[0] * a.shape[1]
    _atlas_write(at)
    print("atlas: %.1f megapixels of sheet are now %.1f" % (was / 1e6, now / 1e6), flush=True)


def pack(name):
    """Trim the look's cached frames to their shared bounding box and write the sheets:
    one for the standing pose and its gesture, one for the walk if it has a walk of its
    own (each trimmed to what it needs). Normal maps are written at half size."""
    meta_p = os.path.join(CACHE, name + ".json")
    if not os.path.exists(meta_p):
        return None
    meta = json.load(open(meta_p))
    if meta.get("cell") != [CELL_W, CELL_H]:
        print("stale cache (frame size) for", name, flush=True)
        return None
    anims = anims_for(name, meta)
    # group the columns into sheets: the hero's walk shares the standing sheet; a strike and
    # a walk of one's own get their own, each trimmed to what it needs
    out_name, arm = name, CAST[name].get("arm")
    only = {}
    if arm:
        # an armed hero: what they carry while standing and walking is one more item sheet over the
        # unarmed hero's body and clothes; the attack is whole (all layers), named for the weapon
        out_name = CAST[name]["of"]
        sheets = {"_" + arm: list(range(1 + WALK)), "_strike_" + arm: list(range(anims["strike"][0], sum(anims["strike"])))}
        only = {"_" + arm: ["_item"] if CAST[name]["carry"] == "item" else meta["layers"]}
        if CAST[name].get("over"):
            only["_strike_" + arm] = ["_item"]
    elif meta["kind"] == "walk":
        sheets = {"": list(range(1 + WALK))}
    else:
        sheets = {"": list(range(*[anims["idle"][0], anims["idle"][0] + anims["idle"][1]]))}
        for an in ("strike", "walk"):
            if an in anims:
                sheets["_" + an] = list(range(anims[an][0], anims[an][0] + anims[an][1]))
    info = dict(rows=ROWS, layers=meta["layers"], kind=meta["kind"])
    os.makedirs(OUT_DIR, exist_ok=True)
    left_out = []
    atlas = {}
    for file, cols in sheets.items():
        layers = {}
        for suf in only.get(file, meta["layers"]):
            layers[suf] = _load_cells(name, suf, cols)
            if layers[suf] is None:
                break
        if None in layers.values():
            # only some columns were rendered (PEOPLE_COLS, say the attack alone): that sheet
            # stays as it is on disk and in people.json, and the ones that are whole are packed
            left_out.append(file or "(standing)")
            continue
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
            if os.environ.get("PEOPLE_GRID"):       # the plain grid, as the sheets were before atlases
                a_img, a_nrm = img.astype(np.uint8), _half(nrm)
                atlas[out_name + suf + file] = None
            else:
                a_img, a_nrm, atlas[out_name + suf + file] = atlas_pack(img.astype(np.uint8), _half(nrm), nc, ROWS, cw, ch)
            Image.fromarray(a_img, "RGBA").save(os.path.join(OUT_DIR, out_name + suf + file + ".png"), optimize=True)
            Image.fromarray(a_nrm, "RGBA").save(os.path.join(OUT_DIR, out_name + suf + file + "_n.png"), optimize=True)
        dims = dict(file=file, cols=nc, cw=cw, ch=ch, fx=int(FOOT_X - x0), fy=int(FOOT_Y - y0))
        if shadow:
            # the shadow sheet: same columns and rows, its own trim, half size
            sx0, sy0, scw, sch = box(shadow.values())
            sh_img = np.zeros((sch * ROWS, scw * nc), np.float32)
            for f in range(ROWS):
                for k, col in enumerate(cols):
                    sh_img[f * sch:(f + 1) * sch, k * scw:(k + 1) * scw] = clear_edge(cut(shadow[(f, col)], sx0, sy0, scw, sch).astype(np.float32), 4)
            hh = sh_img.reshape(sch * ROWS // 2, 2, scw * nc // 2, 2).mean((1, 3))
            out = np.zeros(hh.shape + (4,), np.uint8)
            out[..., 3] = np.clip(hh + 0.5, 0, 255).astype(np.uint8)
            Image.fromarray(out, "RGBA").save(os.path.join(OUT_DIR, out_name + file + "_shadow.png"), optimize=True)
            dims["shadow"] = dict(cw=scw // 2, ch=sch // 2, fx=(FOOT_X - sx0) // 2, fy=(FOOT_Y - sy0) // 2)
        if arm and file == "_" + arm:
            # drawn in place of these layers of "idle" and "walk": same columns, its own trim
            info["carry"] = dict(dims, layers=only[file])
            continue
        for an, (first, n) in anims.items():
            if first in cols:
                info[an] = dict(dims, first=cols.index(first), n=n)
                if file in only:    # an attack drawn over another weapon's: these layers are its own, the rest that weapon's
                    info[an].update(layers=only[file], over=CAST[name]["over"])
                if an == "strike":
                    info[an]["hit"] = meta["hit"] - 1      # the frame the blow lands on, counted from 0
                    if meta.get("aimed"):
                        info[an]["aim"] = meta["hit"] - 2  # a shot: the frame before it is held while the sights settle
    if len(left_out) == len(sheets):
        return None
    if arm:
        info = dict({"of": out_name, "arm": arm}, **{k: info[k] for k in ("carry", "strike") if k in info})
    info["atlas"] = atlas
    if left_out:
        info["partial"] = True
        print("  %s: no frames in the cache for %s, left as packed before" % (name, ", ".join(left_out)), flush=True)
    print("packed", name, {k: v for k, v in info.items() if k in ("idle", "strike", "walk", "carry")}, flush=True)
    return info


def write_index(infos):
    os.makedirs(OUT_DIR, exist_ok=True)
    p = os.path.join(OUT_DIR, "people.json")
    idx = json.load(open(p)) if os.path.exists(p) else {}
    at = _atlas_index()
    for info in infos.values():
        for sheet_name, places in info.pop("atlas", {}).items():
            if places is None:
                at.pop(sheet_name, None)
            else:
                at[sheet_name] = places
    _atlas_write(at)
    for name, info in infos.items():
        if "of" in info:        # an armed hero: listed under the hero, by weapon
            continue
        info = dict(info)
        if info.pop("partial", False):      # some sheets were not repacked: their entries stay
            info = dict(idx.get(name, {}), **info)
        elif "arms" in idx.get(name, {}):
            info = dict(info, arms=idx[name]["arms"])
        idx[name] = info
    for name, info in infos.items():
        if "of" in info and info["of"] in idx:
            idx[info["of"]].setdefault("arms", {}).setdefault(info["arm"], {}).update({k: info[k] for k in ("carry", "strike") if k in info})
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
        frames = None
        for pk in which:
            if "static" in poses:
                if pk != which[0]:
                    continue
            elif pk[0] == "c" and pk[1:].isdigit():      # a sheet column, as the game will show it
                frames = frames or frames_for(h, poses, CAST[name].get("walk"))
                if int(pk[1:]) >= len(frames):
                    continue
                put(h, frames[int(pk[1:])])
            elif pk.startswith("w"):
                poses["walk"](h, float(pk[1:]) / WALK)
            elif pk in poses:
                poses[pk](h)
            elif pk == "a" and "idle" in poses:
                poses["idle"](h)
            else:
                continue
            if not (pk[0] == "c" and pk[1:].isdigit()):
                h.root_shift[:] = 0
                h.apply()
            for f in fs:
                ROOT_OBJ.rotation_euler = (0, 0, facing_angle(f))
                scene.render.filepath = os.path.join(out, "lineup_tmp.png")
                bpy.ops.render.render(write_still=True)
                tiles.append(Image.open(scene.render.filepath).convert("RGBA"))
        if os.environ.get("LINEUP_GRID"):      # one row per facing, one column per pose
            nf = len(fs)
            sheet = Image.new("RGBA", (W * (len(tiles) // nf), H * nf), (58, 62, 58, 255))
            for i, t in enumerate(tiles):
                sheet.alpha_composite(t, (W * (i // nf), H * (i % nf)))
        else:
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
        if not os.environ.get("PEOPLE_NOCLEAR"):
            clear_hands(h)      # the same hands as the sprite: nothing left in the chest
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


def hands(names):
    """Close-ups of each hand in the chosen poses (LINEUP_POSE, default a,b), from three sides:
    is the thing held in the grip, do the fingers close round it, does anything cut into the body?"""
    out = os.environ.get("LINEUP_OUT", CACHE)
    which = os.environ.get("LINEUP_POSE", "a,b").split(",")
    sides = os.environ.get("HANDS_SIDE", "R,L").split(",")
    S = int(os.environ.get("HANDS_PX", "360"))
    span = float(os.environ.get("HANDS_SPAN", "0.42"))
    for name in names:
        scene, ground = setup(S, S, 2, (S // 2, S // 2), samples=SAMPLES)
        h, poses = CAST[name]["build"]()
        if "static" in poses:
            continue
        h.build()
        frames = None
        cam = scene.camera
        ROOT_OBJ.rotation_euler = (0, 0, facing_angle(2))
        tiles = []
        for pk in which:
            if pk[0] == "c" and pk[1:].isdigit():
                frames = frames or frames_for(h, poses, CAST[name].get("walk"))
                if int(pk[1:]) >= len(frames):
                    continue
                put(h, frames[int(pk[1:])])
            else:
                fn = poses.get(pk) or (poses.get("idle") if pk == "a" else None)
                if fn is None:
                    continue
                put(h, key(h, fn))
            bpy.context.view_layer.update()
            for sd in sides:
                c = h.bone_point("wrist." + sd, 0.6)
                at = Vector((ROOT_OBJ.matrix_world @ h.root.matrix_local) @ Vector(c.tolist()))
                for az, el in ((45, 30), (45 + 100, 15), (45 - 100, 15)):
                    a, e = math.radians(az), math.radians(el)
                    rh.aim(cam, at + Vector((math.cos(e) * math.cos(a), math.cos(e) * math.sin(a), math.sin(e))) * 12, at)
                    cam.data.shift_x = cam.data.shift_y = 0.0
                    cam.data.ortho_scale = span * M
                    scene.render.filepath = os.path.join(out, "hands_tmp_%s.png" % name)      # per look: several run side by side
                    bpy.ops.render.render(write_still=True)
                    tiles.append(Image.open(scene.render.filepath).convert("RGBA"))
        if not tiles:
            continue
        per = 3 * len(sides)
        sheet = Image.new("RGBA", (S * per, S * (len(tiles) // per)), (58, 62, 58, 255))
        for i, t in enumerate(tiles):
            sheet.alpha_composite(t, (S * (i % per), S * (i // per)))
        sheet.convert("RGB").save(os.path.join(out, "hands_%s.jpg" % name), quality=90)
        print("hands", name, flush=True)


def _seg_gap(a0, a1, b0, b1, n=9):
    """The least distance between two segments, by sampling (they are a forearm long)."""
    t = np.linspace(0.0, 1.0, n)[:, None]
    A = a0 * (1 - t) + a1 * t
    B = b0 * (1 - t) + b1 * t
    d = np.linalg.norm(A[:, None, :] - B[None, :, :], axis=2)
    i = np.unravel_index(np.argmin(d), d.shape)
    return float(d[i]), float(t[i[0], 0]), float(t[i[1], 0])


def limbs(h):
    """Arms that pass through the body, through each other or through what they carry, in
    the pose applied now: [(metres, what)]. Clear keeps hands out of the body and moves
    them; this looks at the arm behind the hand and moves nothing. It follows the line of
    the bones. For the body and for a carried thing the figure is how far that line is
    inside (negative: how far outside): an arm at rest presses into a thick coat, but its
    bone stays outside it, and a forearm whose bone is inside the trunk has gone through
    it. For the other arm it is how far the two overlap, each taken as thick as an arm."""
    cache = h.__dict__.setdefault("_clears", {})
    if None not in cache:
        cache[None] = Clear(h, tuple(getattr(h, "clear_skip", {}).get(None, ())))
    c = cache[None]
    h.solve()
    c.build()
    ix = mb.rig().index
    arm = np.zeros(h.nb, bool)
    for s_ in "LR":
        arm[_below("upperarm01." + s_)] = True
    things = [(o["name"], o["bvh"], o["lo"] - 0.05, o["hi"] + 0.05, False) for o in c.obst if not o["thin"]]
    for obj, bi, rest, layer in h.props:
        if arm[bi] and layer not in GHOSTS and len(obj.data.polygons) >= 4 and obj.name not in getattr(h, "loose", ()):
            v = c._prop_pts(bi, rest, np.array([x.co[:] for x in obj.data.vertices], float))
            things.append((obj.name, BVHTree.FromPolygons(v.tolist(), [tuple(pl.vertices) for pl in obj.data.polygons]), v.min(0) - 0.06, v.max(0) + 0.06, True))
    sides = [s_ for s_ in "LR" if s_ not in getattr(h, "buried", "")]
    segs = {}
    for s_ in sides:
        sh, el, wr, kn = (h.p[ix[n + "." + s_]] for n in ("upperarm01", "lowerarm01", "wrist", "finger3-1"))
        segs[s_] = [("upper arm", sh * 0.5 + el * 0.5, el, 0.043, 0.04), ("forearm", el, wr, 0.04, 0.027), ("hand", wr, kn, 0.016, 0.014)]
    out = []
    for s_ in sides:
        mine = getattr(h, "grips", {}).get(s_, ())
        for part, a, b, _ra, _rb in segs[s_][:2]:        # the hand is Clear's business
            worst = None
            for t in np.linspace(0.0, 0.85 if part == "forearm" else 1.0, 9):
                pt = a * (1 - t) + b * t
                for name, bvh, lo, hi, carried_ in things:
                    if name in mine or not np.all((pt > lo) & (pt < hi)):
                        continue
                    w, way = c._wind(bvh, pt)
                    if abs(w) >= 0.6 and way is not None:
                        dep = float(way[0])
                    else:
                        near = bvh.find_nearest(Vector(pt), 0.05)
                        dep = -0.05 if near[0] is None else -float(near[3])
                    dep += LIMB_DEEP[0] - LIMB_DEEP[1] if carried_ else 0.0       # a rigid thing gives nothing: nearer than this is in the arm
                    if worst is None or dep > worst[0]:
                        worst = (dep, name)
            if worst is not None and worst[0] > -0.01:
                out.append((worst[0], "%s %s bone in %s" % (s_, part, worst[1])))
    if len(sides) == 2:
        for pa, a0, a1, ra0, ra1 in segs["L"]:
            for pb, b0, b1, rb0, rb1 in segs["R"]:
                d, ta, tb = _seg_gap(a0, a1, b0, b1)
                dep = ra0 * (1 - ta) + ra1 * ta + rb0 * (1 - tb) + rb1 * tb - d - (LIMB_DEEP[2] - LIMB_DEEP[0])
                if dep > -0.01:
                    out.append((dep, "L %s over R %s" % (pa, pb)))
    return sorted(out, reverse=True)


def forearm_turn(h, side):
    """How far a forearm is turned about its own length in the pose solved now: degrees
    from the middle of its range. 0 is the thumb up, as for a handshake; -90 the palm
    turned to face the upper arm (palm up, with the elbow down), which is as far as an arm
    goes that way; +90 the palm turned away from it. It is measured against the elbow's
    hinge, which the upper arm carries: put the elbow somewhere else and the same hand
    asks a different turn of the forearm."""
    ix = mb.rig().index
    ua1, ua2, la1, wr = (ix[n + "." + side] for n in ("upperarm01", "upperarm02", "lowerarm01", "wrist"))
    r1, r2 = _unit(h.h0[la1] - h.h0[ua1]), _unit(h.h0[wr] - h.h0[la1])
    n0 = _unit(np.cross(r1, r2))                                # the hinge, in the rest pose
    fold = 1.0 if np.dot(-r1 + r2 * np.dot(r1, r2), np.cross(n0, r2)) > 0 else -1.0
    u = _unit(h.p[wr] - h.p[la1])
    n = h.D[ua2] @ n0
    n = _unit(n - u * np.dot(n, u))
    f = fold * np.cross(n, u)                                   # the side the forearm folds to
    pn = h.D[wr] @ h.hand_axes(side)[3]
    pn = pn - u * np.dot(pn, u)
    sg = 1.0 if side == "L" else -1.0
    return sg * math.degrees(math.atan2(float(np.dot(np.cross(f, pn), u)), float(np.dot(f, pn)))) - 90.0


TURN_MOST = 100.0       # a forearm turns about 85 degrees each way; the hand's own give adds a little
TURN_EASY = 86.0        # where an elbow that had to move for it (ease_elbow) leaves the forearm


def turned(h, side):
    """forearm_turn brought into -180..180."""
    return (forearm_turn(h, side) + 180.0) % 360.0 - 180.0


def ease_elbow(h, side, most=None, step=8.0, far=160.0):
    """A forearm asked to turn past its range does not: the elbow swings instead. Swing
    side's elbow round the line from shoulder to wrist, the hand staying exactly where it
    is and facing as it does (so anything in it stays put), by the least that leaves the
    forearm turned no more than `most` degrees from its middle. Returns the degrees swung
    (0: it was in range, or the arm is straight and has no elbow to swing)."""
    most = TURN_EASY if most is None else most
    h.solve()
    if abs(turned(h, side)) <= most:
        return 0.0
    ix = mb.rig().index
    ua1, la1, wr = (ix[n + "." + side] for n in ("upperarm01", "lowerarm01", "wrist"))
    S, E, W = h.p[ua1].copy(), h.p[la1].copy(), h.p[wr].copy()
    ax = _unit(W - S)
    off = E - S - ax * np.dot(E - S, ax)
    if np.linalg.norm(off) < 0.02:
        # an arm out nearly straight: its elbow is hardly off the line, so go by the way its hinge faces.
        # Turning that is the upper arm rolling in the shoulder, which a straight arm does freely
        ua2 = ix["upperarm02." + side]
        r1, r2 = _unit(h.h0[la1] - h.h0[ua1]), _unit(h.h0[wr] - h.h0[la1])
        n0 = _unit(np.cross(r1, r2))
        fold = 1.0 if np.dot(-r1 + r2 * np.dot(r1, r2), np.cross(n0, r2)) > 0 else -1.0
        off = -fold * np.cross(h.D[ua2] @ n0, ax)
        off = off - ax * np.dot(off, ax)
    off = _unit(off)
    Dh = h.D[wr].copy()
    _c, _along, across, nrm = h.hand_axes(side)
    keep = h.get_pose()

    def at(phi):
        h.arm_ik(side, W, pole=mb.rot_about(ax, phi) @ off)
        h.hand_to(side, axis=Dh @ across, palm=Dh @ nrm, bend=180.0)
        return abs(turned(h, side))
    best = None
    for d in (1.0, -1.0):
        phi = 0.0
        while phi < far:
            phi += step
            if at(d * phi) <= most:
                lo, hi = phi - step, phi
                for _ in range(5):
                    mid = (lo + hi) / 2
                    if at(d * mid) <= most:
                        hi = mid
                    else:
                        lo = mid
                if best is None or hi < abs(best):
                    best = d * hi
                break
    if best is None:
        h.set_pose(keep)
        h.solve()
        return 0.0
    at(best)
    return best


# an arm's bone this far inside the body has gone through it; inside something carried, it is this (negative: this far
# outside it is already in the arm's flesh); two arms may overlap this much where one lies on the other
LIMB_DEEP = (0.012, -0.012, 0.03)


def check(names):
    """Every column of every look: how deep a hand or a held thing sat in the body as posed,
    and what is left after clear_hands moved it. Anything left over 4 mm is flagged. Then
    the arms behind the hands (limbs): one that has gone through the body, the other arm or
    what it carries is flagged THROUGH; CHECK_LIMBS=1 lists the lesser overlaps too."""
    bad = through = over = 0
    for name in names:
        setup()
        h, poses = CAST[name]["build"]()
        if "static" in poses:
            continue
        h.build()
        frames = frames_for(h, poses, CAST[name].get("walk"))
        line = []
        for col, fr in enumerate(frames):
            rep = put(h, fr)
            for s_ in "LR":
                if s_ in getattr(h, "buried", ""):
                    continue
                h.solve()
                t = turned(h, s_)
                if abs(t) > TURN_MOST:
                    over += 1
                    line.append("  col %2d %s forearm turned %+4.0f  OVER-TURNED" % (col, s_, t))
                elif os.environ.get("CHECK_LIMBS"):
                    line.append("  col %2d %s forearm turned %+4.0f" % (col, s_, t))
            for s_, (d0, d1, what) in sorted(rep.items()):
                if d0 >= 0.003:
                    flag = "  LEFT IN" if d1 > 0.004 else ""
                    bad += bool(flag)
                    line.append("  col %2d %s: %4.1f cm in %s -> %.1f cm%s" % (col, s_, d0 * 100, what, d1 * 100, flag))
            if isinstance(fr, tuple) and len(fr) > 2 and fr[2] == "carry":
                d, what = carry_depth(h)
                if d > 0.004:
                    bad += 1
                    line.append("  col %2d carried: %4.1f cm in %s  LEFT IN" % (col, d * 100, what))
            for d, what in limbs(h):
                if d > LIMB_DEEP[0]:
                    through += 1
                    line.append("  col %2d %s: %4.1f cm  THROUGH" % (col, what, d * 100))
                elif os.environ.get("CHECK_LIMBS"):
                    line.append("  col %2d %s: %4.1f cm" % (col, what, d * 100))
        print("%-8s %d columns, %d moved" % (name, len(frames), len(line)), flush=True)
        for ln in line:
            print(ln, flush=True)
        print("  thin: " + ", ".join(o["name"] for o in h._clear.obst if o["thin"]) if getattr(h, "_clear", None) else "", flush=True)
    print("check done, %d left in, %d arms through, %d forearms over-turned" % (bad, through, over), flush=True)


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
        for col, L in enumerate(frames_for(h, poses, CAST[name].get("walk"))):
            if L is None:
                continue
            put(h, L)
            was = (lo.copy(), hi.copy())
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
            if os.environ.get("INFO_COLS") and (np.any(lo < was[0] - 0.5) or np.any(hi > was[1] + 0.5)):
                print("  col %2d widens it to x %4.0f..%4.0f  y %4.0f..%4.0f" % (col, lo[0], hi[0], lo[1], hi[1]), flush=True)
        print("%-8s height %.2f m  x %4.0f..%4.0f of %d  y %4.0f..%4.0f of %d%s" % (
            name, getattr(h, "rest_height", 0.0), lo[0], hi[0], CELL_W, lo[1], hi[1], CELL_H,
            "   OUT OF FRAME" if lo[0] < 4 or lo[1] < 4 or hi[0] > CELL_W - 4 or hi[1] > CELL_H - 4 else ""), flush=True)


if __name__ == "__main__":
    todo = ONLY or list(CAST)
    if MODE == "info":
        info(todo)
    elif MODE == "lineup":
        lineup(todo)
    elif MODE == "hands":
        hands(todo)
    elif MODE == "check":
        check(todo)
    elif MODE == "portraits":
        portraits(todo)
    elif MODE == "faces":       # the dialogue box pictures, into assets/people
        os.makedirs(OUT_DIR, exist_ok=True)
        portraits(ONLY or FACES, size=(512, 600), out=OUT_DIR, final=True)
    elif MODE == "atlas":
        to_atlas(ONLY)
    elif MODE == "sheets":
        for name in todo:
            render_look(name)
    if MODE in ("sheets", "pack") and not os.environ.get("PEOPLE_NOPACK"):
        infos = {}
        for name in (ONLY if MODE == "pack" and ONLY else CAST):
            info = pack(name)
            if info:
                infos[name] = info
        write_index(infos)
