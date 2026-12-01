#!/usr/bin/env python3
"""Render the people from 3D models into the 12 x 8 character sheets.

Same camera, sun and scale as render_houses.py, render_cars.py and
render_props.py (Cycles on the CPU, the game's 2:1 angle, 1.75 m is about
100 px on screen). People are rendered at twice that (2x) so they stay sharp
when the player zooms in; the game draws them at half scale with mipmaps.

Each sheet is 12 columns x 8 rows of CELL_W x CELL_H cells:
  row f    = facing, screen angle f * 45 degrees clockwise from screen right
             (0 right, 2 toward the viewer, 4 left, 6 away), as explore.gd's
             _face() picks it;
  column 0 = standing pose, columns 1-11 = one walk cycle.
The feet stand on (FOOT_X, FOOT_Y) of every cell.

The hero is drawn from three sheets so the family screen can tint skin:
  layer_body   skin only, rendered as grey light (red channel = brightness)
               that Gfx.skin_material maps onto the chosen skin ramp;
  layer_outfit hair, clothes, shoes and the ground shadow, rendered with the
               body as a holdout so arms in front of the shirt cut it;
  layer_item   pack and flashlight, with body and outfit as holdouts.
Lower layers are rendered whole (not cut by upper ones), so the antialiased
edges of an upper layer always sit on opaque pixels and never leak.

Every other look is one full-colour sheet (char_<look>.png). Each sheet gets a
matching _n.png normal map (OpenGL convention: red right, green up, blue
toward the viewer) for the 2D lights at night.

Models are built from swept elliptical tubes along a simple skeleton that is
posed by hand-written forward kinematics; nothing is downloaded.

Run: python3 tools/render_people.py [samples] [look ...]
Looks: body outfit item civilian elder medic raider survivor trader worker guard
Frames are cached in tools/.people_cache/ (not committed); a run with named
looks re-renders only those and re-packs every sheet that has a full cache.
"""
import math
import os
import random
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import bpy  # noqa: E402
import numpy as np  # noqa: E402
from mathutils import Matrix, Vector  # noqa: E402
from bpy_extras.object_utils import world_to_camera_view  # noqa: E402
from PIL import Image  # noqa: E402

import render_houses as rh  # noqa: E402

ROOT = rh.ROOT
CACHE = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".people_cache")
os.makedirs(CACHE, exist_ok=True)
SAMPLES = int(sys.argv[1]) if len(sys.argv) > 1 else 48
ONLY = sys.argv[2:]
M = 0.73                    # tile units per metre
SS = 2                      # supersample: sheet pixels per screen pixel
CELL_W, CELL_H = 224, 256   # at 2x (112 x 128 on screen)
FOOT_X, FOOT_Y = 112, 236
COLS, ROWS = 12, 8
WALK = COLS - 1
HEAD = 1.1   # heads a touch big so faces read at game size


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
    tc = nt.nodes.new("ShaderNodeTexCoord")
    return tc.outputs[kind]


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


def _wrinkles(nt, b, col_sock, strength=0.35, scale=9.0):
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


# ------------------------------------------------------------------ geometry
LAYER_OBJS = {}     # layer -> [objects]


def _obj(name, verts, faces, uvs, mtl, layer, subsurf=1, smooth=True):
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
    me.materials.append(mtl)
    o = bpy.data.objects.new(name, me)
    bpy.context.collection.objects.link(o)
    o.parent = ROOT_OBJ
    if subsurf:
        mod = o.modifiers.new("ss", "SUBSURF")
        mod.levels = subsurf
        mod.render_levels = subsurf
    LAYER_OBJS.setdefault(layer, []).append(o)
    return o


def frame_for(d, ref):
    """Orthonormal (a, b) across direction d; a leans toward ref."""
    d = d.normalized()
    a = ref - d * ref.dot(d)
    if a.length < 1e-4:
        a = Vector((0, 1, 0)) - d * d.y
    a.normalize()
    return a, d.cross(a)


def sweep(name, rings, mtl, layer, seg=16, caps=(True, True), subsurf=1, close_u=True):
    """rings: [(centre, a_axis, b_axis, ra, rb)], a tube through ellipses.
    UV: u around (0..1), v along in metres."""
    verts, uvs, faces = [], [], []
    vlen = 0.0
    prev = None
    for i, (c, a, b, ra, rb) in enumerate(rings):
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
        tip = c + d * min(ra, rb) * 0.55
        verts.append(tip)
        uvs.append((0.5, vlen if idx else 0))
        ti = len(verts) - 1
        for j in range(seg):
            j2 = (j + 1) % seg
            if idx == 0:
                faces.append((idx * seg + j2, idx * seg + j, ti))
            else:
                faces.append((idx * seg + j, idx * seg + j2, ti))
    return _obj(name, verts, faces, uvs, mtl, layer, subsurf)


def limb(name, p0, p1, r0, r1, mtl, layer, ref, flat_=1.0, mid=None, caps=(True, True), seg=14, rings=4):
    """A tapered tube from p0 to p1; mid bulges the middle (muscle)."""
    a, b = frame_for(p1 - p0, ref)
    rs = []
    for i in range(rings + 1):
        t = i / rings
        r = r0 + (r1 - r0) * t
        if mid:
            r += mid * math.sin(math.pi * t)
        rs.append((p0.lerp(p1, t), a, b, r * flat_, r))
    return sweep(name, rs, mtl, layer, seg, caps)


def ellipsoid(name, c, rx, ry, rz, mtl, layer, rot=None, keep=None, seg=20, rings=12, subsurf=1):
    """Lat-long ellipsoid; keep(x, y, z) on the unit sphere drops faces whose
    centre fails (for hair caps, hoods, hat crowns)."""
    rot = rot or Matrix.Identity(3)
    verts, uvs, faces = [], [], []
    unit = []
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
                [uvs[k] for k in used], mtl, layer, subsurf)


def box(name, c, sx, sy, sz, mtl, layer, rot=None, subsurf=1):
    rot = rot or Matrix.Identity(3)
    vs = [c + rot @ Vector((x * sx, y * sy, z * sz)) for x in (-1, 1) for y in (-1, 1) for z in (-1, 1)]
    fs = [(0, 1, 3, 2), (4, 6, 7, 5), (0, 4, 5, 1), (2, 3, 7, 6), (0, 2, 6, 4), (1, 5, 7, 3)]
    uv = [((i & 4) / 4 * 0.5 + (i & 1) * 0.5, (i & 2) / 2) for i in range(8)]
    o = _obj(name, vs, fs, uv, mtl, layer, subsurf, smooth=subsurf > 0)
    if subsurf:
        o.modifiers["ss"].levels = o.modifiers["ss"].render_levels = 2
        bev = o.modifiers.new("bev", "BEVEL")
        bev.width = min(sx, sy, sz) * 0.35
        bev.segments = 2
        o.modifiers.move(1, 0)
    return o


# ------------------------------------------------------------------ skeleton
def rot_y(a):
    return Matrix.Rotation(a, 3, "Y")


def rot_x(a):
    return Matrix.Rotation(a, 3, "X")


def rot_z(a):
    return Matrix.Rotation(a, 3, "Z")


class Pose:
    """Joint positions in metres; model faces +X, left is +Y, up is +Z."""

    def __init__(self, body, phase, walking):
        h = body["height"]
        k = h / 1.75
        self.k = k
        self.body = body
        stoop = body.get("stoop", 0.0)
        p = phase
        if walking:
            thigh = {1: 24 * math.sin(p), -1: 24 * math.sin(p + math.pi)}
            knee = {s: 6 + 52 * max(0.0, math.cos(ph + 0.3)) ** 2 for s, ph in ((1, p), (-1, p + math.pi))}
            foot = {s: 10 * max(0.0, math.sin(ph)) - 28 * max(0.0, -math.sin(ph + 0.55)) ** 2 for s, ph in ((1, p), (-1, p + math.pi))}
            arm = {1: -20 * math.sin(p), -1: 20 * math.sin(p)}
            elbow = {s: 14 + 12 * max(0.0, math.radians(arm[s]) * 3) for s in (1, -1)}
            lean = 4.0 + stoop
            twist = 5 * math.sin(p)
            bob = 0.0
            spread = 0.0
        else:
            thigh = {1: 2.0, -1: -3.0}
            knee = {1: 6.0, -1: 3.0}
            foot = {1: 0.0, -1: 0.0}
            arm = {1: 3.0, -1: -2.0}
            elbow = {1: 12.0, -1: 10.0}
            lean = 1.0 + stoop
            twist = 0.0
            bob = 0.0
            spread = 5.0
        self.walking = walking
        # pelvis and spine
        pel = Vector((0, 0, 0.95 * k + bob))
        self.pelvis = pel
        lean_m = rot_y(math.radians(lean))
        tw = rot_z(math.radians(twist))
        up = lean_m @ Vector((0, 0, 1))
        self.spine_dir = up
        self.waist = pel + up * 0.14 * k
        self.chest = pel + (lean_m @ Vector((0.01, 0, 0.35))) * k
        self.neck0 = pel + (lean_m @ Vector((0.0, 0, 0.55))) * k
        hl = rot_y(math.radians(lean + stoop * 1.2))
        self.neck1 = self.neck0 + (hl @ Vector((0.02 + 0.01 * stoop / 8, 0, 0.06))) * k
        self.head = self.neck1 + (hl @ Vector((0.02, 0, 0.095))) * k
        self.head_rot = hl
        self.lean = lean_m
        self.twist = tw
        sh_w = body.get("shoulders", 0.19) * k
        hip_w = body.get("hips", 0.09) * k
        self.joints = {}
        for s in (1, -1):
            # leg
            hip = pel + Vector((0, s * hip_w, -0.05 * k))
            th = math.radians(thigh[s])
            ab = math.radians(spread * s)
            d1 = Vector((math.sin(th), math.sin(ab), -math.cos(th))).normalized()
            kn = hip + d1 * 0.44 * k
            ph = th - math.radians(knee[s])
            d2 = Vector((math.sin(ph), math.sin(ab) * 0.5, -math.cos(ph))).normalized()
            an = kn + d2 * 0.42 * k
            fp = math.radians(foot[s])
            heel = an + Vector((-0.045, 0, -0.065)) * k
            toe = an + Vector((0.17 * math.cos(fp), 0, -0.065 + 0.17 * math.sin(fp))) * k
            if fp < 0:   # heel lifts: pivot round the toe
                toe = an + Vector((0.17 * math.cos(-fp * 0.3), 0, -0.065)) * k
                heel = an + Vector((-0.045 * math.cos(fp), 0, -0.065 - 0.045 * math.sin(fp))) * k
            # arm (rides the chest twist)
            sh = self.neck0 + tw @ (lean_m @ Vector((-0.01, s * sh_w, -0.06)) * k)
            a = math.radians(arm[s])
            abd = math.radians(7)
            u1 = (tw @ Vector((math.sin(a), s * math.sin(abd), -math.cos(a)))).normalized()
            el = sh + u1 * 0.29 * k
            b_ = a + math.radians(elbow[s])
            u2 = (tw @ Vector((math.sin(b_), s * math.sin(abd) * 0.4, -math.cos(b_)))).normalized()
            wr = el + u2 * 0.26 * k
            hand = wr + u2 * 0.08 * k
            self.joints[s] = dict(hip=hip, knee=kn, ankle=an, heel=heel, toe=toe,
                                  shoulder=sh, elbow=el, wrist=wr, hand=hand, fdir=u2)
        # stand on the ground
        low = min(min(j["heel"].z, j["toe"].z) for j in self.joints.values())
        dz = Vector((0, 0, -low + 0.025 * k))
        for attr in ("pelvis", "waist", "chest", "neck0", "neck1", "head"):
            setattr(self, attr, getattr(self, attr) + dz)
        for j in self.joints.values():
            for key in list(j):
                if key != "fdir":
                    j[key] = j[key] + dz

    def fwd(self):
        return self.twist @ (self.lean @ Vector((1, 0, 0)))


# ------------------------------------------------------------------ body parts
def build_body(P, mt, layer, look):
    """Skin: head, neck, torso, arms, hands, legs and bare feet."""
    k = P.k
    X = Vector((1, 0, 0))
    up = P.spine_dir
    girth = look.get("girth", 1.0)
    # torso rings from crotch to neck
    sp = []
    for c, ra, rb in ((P.pelvis + Vector((0, 0, -0.07 * k)), 0.075, 0.11),
                      (P.pelvis, 0.105, 0.16),
                      (P.waist, 0.095 * girth, 0.14 * girth),
                      (P.chest, 0.115 * girth, 0.165),
                      (P.neck0 + up * -0.05 * k, 0.095, 0.185),
                      (P.neck0, 0.06, 0.08)):
        a = P.twist @ (P.lean @ X) if c.z > P.waist.z else P.lean @ X
        b = up.cross(a).normalized() * -1
        sp.append((c, a, b, ra * k, rb * k))
    sweep("torso", sp, mt, layer, 18, (True, False))
    limb("neck", P.neck0 - up * 0.02 * k, P.neck1 + up * 0.02 * k, 0.05 * k, 0.045 * k, mt, layer, X, caps=(False, True))
    head(P, mt, layer, look)
    for s, j in P.joints.items():
        F = P.fwd()
        ellipsoid("shoulder%d" % s, j["shoulder"] - Vector((0, s * 0.01, 0)) * k, 0.047 * k, 0.047 * k, 0.047 * k, mt, layer, seg=12, rings=8)
        limb("uarm%d" % s, j["shoulder"], j["elbow"], 0.048 * k, 0.037 * k, mt, layer, F, 0.95, 0.006 * k)
        limb("farm%d" % s, j["elbow"], j["wrist"], 0.037 * k, 0.026 * k, mt, layer, F, 0.85, 0.005 * k)
        hand(P, j, s, mt, layer)
        limb("thigh%d" % s, j["hip"] + Vector((0, 0, 0.03 * k)), j["knee"], 0.085 * k, 0.055 * k, mt, layer, X, 1.0, 0.008 * k)
        limb("shin%d" % s, j["knee"], j["ankle"], 0.054 * k, 0.036 * k, mt, layer, X, 1.0, 0.012 * k)
        limb("foot%d" % s, j["heel"] + Vector((0, 0, 0.03 * k)), j["toe"] + Vector((0, 0, 0.025 * k)), 0.035 * k, 0.03 * k, mt, layer, Vector((0, 0, 1)), 1.0)


def hand(P, j, s, mt, layer):
    k = P.k
    d = j["fdir"]
    a, b = frame_for(d, P.fwd())
    c = j["wrist"] + d * 0.045 * k
    rot = Matrix((a, -b * s, d)).transposed()
    ellipsoid("palm%d" % s, c, 0.028 * k, 0.014 * k, 0.05 * k, mt, layer, rot, seg=12, rings=8)
    limb("thumb%d" % s, j["wrist"] + d * 0.02 * k + a * 0.02 * k, j["wrist"] + d * 0.06 * k + a * 0.035 * k, 0.01 * k, 0.008 * k, mt, layer, d, seg=8, rings=2)


def head(P, mt, layer, look):
    k = P.k * HEAD
    R = P.head_rot
    c = P.head
    ellipsoid("skull", c + R @ Vector((-0.005, 0, 0.01)) * k, 0.1 * k, 0.078 * k, 0.11 * k, mt, layer, R, seg=24, rings=14)
    # jaw and cheeks
    ellipsoid("jaw", c + R @ Vector((0.03, 0, -0.055)) * k, 0.065 * k, 0.062 * k, 0.06 * k, mt, layer, R, seg=18, rings=10)
    # nose
    limb("nose", c + R @ Vector((0.085, 0, 0.0)) * k, c + R @ Vector((0.108, 0, -0.03)) * k, 0.012 * k, 0.014 * k, mt, layer, Vector((0, 0, 1)), seg=8, rings=2)
    for s in (1, -1):
        ellipsoid("ear%d" % s, c + R @ Vector((-0.005, s * 0.078, -0.005)) * k, 0.022 * k, 0.01 * k, 0.03 * k, mt, layer, R, seg=10, rings=6)
        brow = c + R @ Vector((0.088, s * 0.032, 0.03)) * k
        ellipsoid("browridge%d" % s, brow, 0.012 * k, 0.026 * k, 0.01 * k, mt, layer, R, seg=10, rings=6)
        eye = c + R @ Vector((0.083, s * 0.032, 0.012)) * k
        ellipsoid("eye%d" % s, eye, 0.008 * k, 0.012 * k, 0.008 * k,
                  mat("eye", flat, (0.03, 0.025, 0.02), 0.25), layer, R, seg=10, rings=6, subsurf=0)
    ellipsoid("lips", c + R @ Vector((0.088, 0, -0.06)) * k, 0.008 * k, 0.022 * k, 0.007 * k,
              mat("lips_" + layer, flat, look.get("lips", (0.45, 0.25, 0.22)), 0.4), layer, R, seg=10, rings=6, subsurf=0)


# ------------------------------------------------------------------ clothes
def shirt(P, mt, layer, sleeve="long", loose=0.018, length=0.0, open_front=False, collar=None, hood=None):
    """Torso shell plus sleeves; sleeve is long, short or none."""
    k = P.k
    X = Vector((1, 0, 0))
    up = P.spine_dir
    rings = []
    for c, ra, rb in ((P.pelvis + Vector((0, 0, -0.04 - length)) * k, 0.112, 0.17),
                      (P.pelvis + Vector((0, 0, 0.02)) * k, 0.112, 0.168),
                      (P.waist, 0.105, 0.155),
                      (P.chest, 0.125, 0.175),
                      (P.neck0 + up * -0.05 * k, 0.105, 0.195),
                      (P.neck0 + up * 0.005 * k, 0.07, 0.085)):
        a = P.twist @ (P.lean @ X) if c.z > P.waist.z else P.lean @ X
        b = up.cross(a).normalized() * -1
        rings.append((c, a, b, (ra + loose) * k, (rb + loose) * k))
    sweep("shirt", rings, mt, layer, 20, (False, False))
    if collar:
        c = P.neck0 + up * 0.0 * k
        a = P.twist @ (P.lean @ X)
        b = up.cross(a).normalized() * -1
        sweep("collar", [(c - up * 0.005 * k, a, b, 0.078 * k, 0.092 * k), (c + up * 0.04 * k, a, b, 0.07 * k, 0.082 * k)], collar, layer, 16, (False, False))
    if hood:
        hb = P.neck0 + P.head_rot @ Vector((-0.08, 0, 0.0)) * k
        ellipsoid("hood", hb, 0.08 * k, 0.12 * k, 0.07 * k, hood, layer, P.head_rot, seg=16, rings=8)
    if sleeve == "none":
        return
    for s, j in P.joints.items():
        F = P.fwd()
        ellipsoid("sshoulder%d" % s, j["shoulder"] - Vector((0, s * 0.01, 0)) * k, (0.05 + loose) * k, (0.05 + loose) * k, (0.05 + loose) * k, mt, layer, seg=14, rings=8)
        if sleeve == "short":
            e = j["shoulder"].lerp(j["elbow"], 0.55)
            limb("sleeve%d" % s, j["shoulder"], e, (0.05 + loose) * k, (0.046 + loose) * k, mt, layer, F, caps=(True, False))
        else:
            limb("sleeve%d" % s, j["shoulder"], j["elbow"], (0.047 + loose) * k, (0.04 + loose) * k, mt, layer, F, 0.95, 0.004 * k)
            ellipsoid("selbow%d" % s, j["elbow"], (0.04 + loose) * k, (0.04 + loose) * k, (0.04 + loose) * k, mt, layer, seg=12, rings=8)
            limb("fsleeve%d" % s, j["elbow"], j["wrist"] + j["fdir"] * 0.005, (0.04 + loose) * k, (0.032 + loose) * k, mt, layer, F, 0.9, caps=(True, False))


def vest(P, mt, layer, loose=0.035, stripes=None, length=0.0):
    """Sleeveless open-front over-layer (puffer, hi-vis or fishing vest)."""
    k = P.k
    X = Vector((1, 0, 0))
    up = P.spine_dir
    rings = []
    for c, ra, rb in ((P.pelvis + Vector((0, 0, 0.04 - length)) * k, 0.118, 0.175),
                      (P.waist, 0.112, 0.162),
                      (P.chest, 0.132, 0.182),
                      (P.neck0 + up * -0.05 * k, 0.11, 0.2),
                      (P.neck0 + up * 0.005 * k, 0.075, 0.09)):
        a = P.twist @ (P.lean @ X) if c.z > P.waist.z else P.lean @ X
        b = up.cross(a).normalized() * -1
        rings.append((c, a, b, (ra + loose) * k, (rb + loose) * k))
    o = sweep("vest", rings, mt, layer, 22, (False, False))
    if stripes:
        for i, h in enumerate((0.25, 0.5)):
            c = rings[0][0].lerp(rings[2][0], h)
            a = rings[1][1]
            b = rings[1][2]
            ra = (0.122 + h * 0.015 + loose + 0.004) * k
            rb = (0.172 + loose + 0.004) * k
            sweep("stripe%d" % i, [(c - up * 0.016 * k, a, b, ra, rb), (c + up * 0.016 * k, a, b, ra, rb)], stripes, layer, 22, (False, False))
    return o


def pants(P, mt, layer, short=False, loose=0.014, cuff=None, belt=None):
    k = P.k
    X = Vector((1, 0, 0))
    up = P.spine_dir
    rings = []
    for c, ra, rb in ((P.pelvis + Vector((0, 0, -0.085)) * k, 0.085, 0.125),
                      (P.pelvis, 0.112, 0.168),
                      (P.waist + up * 0.01 * k, 0.104, 0.15)):
        a = P.lean @ X
        b = up.cross(a).normalized() * -1
        rings.append((c, a, b, (ra + loose * 0.6) * k, (rb + loose * 0.6) * k))
    sweep("hips", rings, mt, layer, 18, (True, False))
    if belt:
        c = P.waist + up * 0.0 * k
        a = P.lean @ X
        b = up.cross(a).normalized() * -1
        sweep("belt", [(c - up * 0.018 * k, a, b, 0.117 * k, 0.163 * k), (c + up * 0.018 * k, a, b, 0.117 * k, 0.163 * k)], belt, layer, 18, (False, False))
        box("buckle", c + a * 0.118 * k, 0.006 * k, 0.022 * k, 0.016 * k, mat("buckle", flat, (0.6, 0.55, 0.4), 0.3, 1.0), layer)
    for s, j in P.joints.items():
        end = j["knee"].lerp(j["ankle"], -0.15) if short else j["ankle"] + Vector((0, 0, 0.01 * k))
        limb("pleg%d" % s, j["hip"] + Vector((0, 0, 0.04 * k)), j["knee"], (0.092 + loose) * k, (0.062 + loose) * k, mt, layer, X, 1.0, 0.01 * k, caps=(True, False))
        ellipsoid("pknee%d" % s, j["knee"], (0.062 + loose) * k, (0.062 + loose) * k, (0.062 + loose) * k, mt, layer, seg=12, rings=8)
        if not short:
            limb("pshin%d" % s, j["knee"], end, (0.06 + loose) * k, (0.05 + loose) * k, mt, layer, X, 1.0, caps=(False, False))
            if cuff:
                limb("pcuff%d" % s, end + Vector((0, 0, 0.03 * k)), end, (0.051 + loose) * k, (0.052 + loose) * k, cuff, layer, X, caps=(False, False), rings=1)


def shoes(P, upper, sole, layer, boot=0.0, laces=None):
    k = P.k
    for s, j in P.joints.items():
        heel, toe = j["heel"], j["toe"]
        d = (toe - heel).normalized()
        a, b = frame_for(d, Vector((0, 0, 1)))
        rs = []
        for t, ra, rb in ((0.0, 0.05, 0.042), (0.25, 0.06, 0.05), (0.6, 0.05, 0.052), (0.92, 0.038, 0.045), (1.04, 0.02, 0.03)):
            c = heel.lerp(toe, t) + Vector((0, 0, 0.035 * k))
            rs.append((c, a, b, ra * k, rb * k))
        sweep("shoe%d" % s, rs, upper, layer, 16, (True, True))
        sweep("sole%d" % s, [(heel.lerp(toe, -0.06) + Vector((0, 0, 0.008 * k)), a, b, 0.012 * k, 0.048 * k),
                             (heel.lerp(toe, 1.06) + Vector((0, 0, 0.008 * k)), a, b, 0.012 * k, 0.045 * k)], sole, layer, 12, (True, True))
        if boot:
            limb("bootleg%d" % s, j["ankle"] - Vector((0, 0, 0.03 * k)), j["ankle"].lerp(j["knee"], boot), 0.05 * k, 0.052 * k, upper, layer, Vector((1, 0, 0)), caps=(True, False))
        if laces:
            c = heel.lerp(toe, 0.5) + Vector((0, 0, 0.082 * k))
            box("laces%d" % s, c, 0.04 * k, 0.012 * k, 0.004 * k, laces, layer, Matrix((d, a.cross(d) if False else b, d.cross(b))).transposed() if False else None, subsurf=0)


def hair_cap(P, mt, layer, style="short", volume=1.0):
    """Hair over the skull. style: short, crop, long, bun, bald, ponytail."""
    k = P.k * HEAD
    R = P.head_rot
    c = P.head + R @ Vector((-0.01, 0, 0.018)) * k
    v = volume
    if style == "bald":
        keep = lambda x, y, z: z < 0.2 and x < 0.1 and z > -0.35   # noqa: E731  fringe round the back
        ellipsoid("hair", c, 0.108 * k, 0.088 * k, 0.11 * k, mt, layer, R, keep)
        return
    hairline = {"crop": 0.45, "short": 0.3, "long": 0.25, "bun": 0.35, "ponytail": 0.35}[style]
    nape = {"crop": -0.35, "short": -0.5, "long": -0.95, "bun": -0.45, "ponytail": -0.45}[style]

    def keep(x, y, z):
        if x > 0.35 and z < hairline:      # face
            return False
        if x > -0.2 and z < -0.1 and abs(y) > 0.5 and style != "long":   # ears show
            return False
        return z > nape or x < -0.6 and style == "long"
    ellipsoid("hair", c, (0.108 + 0.01 * v) * k, (0.088 + 0.008 * v) * k, (0.118 + 0.01 * v) * k, mt, layer, R, keep, seg=24, rings=14)
    if style == "long":
        ellipsoid("hairback", P.head + R @ Vector((-0.06, 0, -0.1)) * k, 0.05 * k, 0.085 * k, 0.12 * k, mt, layer, R)
    if style == "bun":
        ellipsoid("bun", P.head + R @ Vector((-0.085, 0, 0.07)) * k, 0.045 * k, 0.045 * k, 0.04 * k, mt, layer, R)
    if style == "ponytail":
        base = P.head + R @ Vector((-0.1, 0, 0.0)) * k
        sway = 0.02 * math.sin(len(P.body.get("_", "")))
        limb("tail", base, base + R @ Vector((-0.06, sway, -0.16)) * k, 0.03 * k, 0.012 * k, mt, layer, Vector((1, 0, 0)))


def beard(P, mt, layer, full=True):
    k = P.k * HEAD
    R = P.head_rot
    keep = (lambda x, y, z: x > -0.2 and z < 0.05) if full else (lambda x, y, z: x > 0.5 and z < -0.2)
    ellipsoid("beard", P.head + R @ Vector((0.03, 0, -0.06)) * k, 0.072 * k, 0.07 * k, 0.07 * k, mt, layer, R, keep)
    ellipsoid("moustache", P.head + R @ Vector((0.095, 0, -0.045)) * k, 0.012 * k, 0.03 * k, 0.01 * k, mt, layer, R, seg=10, rings=6)


def brows(P, mt, layer):
    k = P.k * HEAD
    R = P.head_rot
    for s in (1, -1):
        box("brow%d" % s, P.head + R @ Vector((0.096, s * 0.032, 0.038)) * k, 0.004 * k, 0.018 * k, 0.004 * k, mt, layer, R, subsurf=0)


def cap(P, mt, layer, brim=True, beanie=False):
    k = P.k * HEAD
    R = P.head_rot
    c = P.head + R @ Vector((-0.005, 0, 0.03)) * k
    if beanie:
        ellipsoid("beanie", c, 0.112 * k, 0.092 * k, 0.12 * k, mt, layer, R, lambda x, y, z: z > -0.05, seg=24, rings=14)
        sweep("beaniecuff", [(c + R @ Vector((0, 0, -0.01)) * k, R @ Vector((1, 0, 0)), R @ Vector((0, 1, 0)), 0.116 * k, 0.096 * k),
                             (c + R @ Vector((0, 0, 0.035)) * k, R @ Vector((1, 0, 0)), R @ Vector((0, 1, 0)), 0.112 * k, 0.093 * k)], mt, layer, 20, (False, False))
        return
    ellipsoid("crown", c, 0.112 * k, 0.094 * k, 0.108 * k, mt, layer, R, lambda x, y, z: z > -0.12, seg=24, rings=14)
    if brim:
        box("brim", c + R @ Vector((0.125, 0, 0.012)) * k, 0.05 * k, 0.07 * k, 0.005 * k, mt, layer, R @ rot_y(math.radians(8)))


def glasses(P, mt, layer):
    k = P.k * HEAD
    R = P.head_rot
    for s in (1, -1):
        c = P.head + R @ Vector((0.096, s * 0.033, 0.014)) * k
        sweep("lens%d" % s, [(c, R @ Vector((0, 1, 0)), R @ Vector((0, 0, 1)), 0.018 * k, 0.014 * k),
                             (c + R @ Vector((0.004, 0, 0)) * k, R @ Vector((0, 1, 0)), R @ Vector((0, 0, 1)), 0.018 * k, 0.014 * k)], mt, layer, 12, (False, False), subsurf=0)
        limb("temple%d" % s, c + R @ Vector((-0.005, s * 0.016, 0)) * k, c + R @ Vector((-0.1, s * 0.012, 0.0)) * k, 0.003 * k, 0.003 * k, mt, layer, Vector((0, 0, 1)), seg=6, rings=1)


def lanyard(P, mt, card, layer):
    k = P.k
    F = P.fwd()
    up = P.spine_dir
    c = P.chest + F * 0.14 * k - up * 0.02 * k
    box("badge", c, 0.004 * k, 0.025 * k, 0.035 * k, card, layer, P.twist @ P.lean, subsurf=0)
    for s in (1, -1):
        limb("cord%d" % s, P.neck0 + Vector((0.06 * k, s * 0.06 * k, 0)), c + up * 0.035 * k, 0.004 * k, 0.004 * k, mt, layer, Vector((0, 0, 1)), seg=6, rings=1)


def backpack(P, mt, strap, layer, size=1.0):
    k = P.k
    R = P.twist @ P.lean
    c = P.chest + R @ Vector((-0.2, 0, -0.06)) * k
    box("pack", c, 0.07 * k * size, 0.15 * k * size, 0.2 * k * size, mt, layer, R)
    box("packpocket", c + R @ Vector((-0.08 * size, 0, -0.08 * size)) * k, 0.03 * k, 0.11 * k, 0.08 * k, mt, layer, R)
    box("packlid", c + R @ Vector((-0.01, 0, 0.19 * size)) * k, 0.075 * k * size, 0.14 * k * size, 0.03 * k, strap, layer, R)
    for s in (1, -1):
        top = P.neck0 + R @ Vector((0.0, s * 0.11, -0.02)) * k
        front = P.chest + R @ Vector((0.14, s * 0.12, -0.05)) * k
        bot = P.waist + R @ Vector((0.05, s * 0.15, 0.0)) * k
        limb("strap%d" % s, top, front, 0.012 * k, 0.012 * k, strap, layer, Vector((0, 0, 1)), 0.4, seg=8, rings=2)
        limb("strapb%d" % s, front, bot, 0.012 * k, 0.012 * k, strap, layer, Vector((0, 0, 1)), 0.4, seg=8, rings=2)


def in_hand(P, s=-1):
    """Matrix for a held object: z along the forearm, x forward."""
    j = P.joints[s]
    d = j["fdir"]
    a, b = frame_for(d, P.fwd())
    return j["wrist"] + d * 0.05 * P.k, Matrix((a, b, d)).transposed()


def flashlight(P, layer):
    k = P.k
    c, R = in_hand(P)
    body_ = mat("flash", flat, (0.08, 0.08, 0.09), 0.35, 0.8)
    p0 = c + R @ Vector((-0.06, 0, 0.0)) * k
    p1 = c + R @ Vector((0.13, 0, 0.0)) * k
    limb("torch", p0, p1, 0.017 * k, 0.017 * k, body_, layer, R @ Vector((0, 0, 1)), seg=12, rings=2)
    limb("torchhead", p1, p1 + R @ Vector((0.04, 0, 0)) * k, 0.02 * k, 0.026 * k, body_, layer, R @ Vector((0, 0, 1)), seg=12, rings=1)
    ellipsoid("torchlens", p1 + R @ Vector((0.042, 0, 0)) * k, 0.004 * k, 0.022 * k, 0.022 * k, mat("lens", emissive, (1.0, 0.92, 0.7), 2.0), layer, R, seg=12, rings=6, subsurf=0)


def bar(P, layer, kind="pry"):
    k = P.k
    c, R = in_hand(P)
    steel = mat("steel", flat, (0.25, 0.26, 0.28), 0.35, 1.0)
    if kind == "pry":
        p0 = c + R @ Vector((0, 0, -0.06)) * k
        p1 = c + R @ Vector((0, 0, 0.45)) * k
        limb("bar", p0, p1, 0.012 * k, 0.011 * k, mat("red", flat, (0.45, 0.06, 0.05), 0.4, 0.4), layer, R @ Vector((1, 0, 0)), seg=8, rings=2)
        limb("barhook", p1, p1 + R @ Vector((0.06, 0, 0.03)) * k, 0.011 * k, 0.008 * k, steel, layer, R @ Vector((0, 0, 1)), seg=8, rings=2)
    elif kind == "pipe":
        p0 = c + R @ Vector((0, 0, -0.1)) * k
        p1 = c + R @ Vector((0, 0, 0.5)) * k
        limb("pipe", p0, p1, 0.016 * k, 0.016 * k, steel, layer, R @ Vector((1, 0, 0)), seg=10, rings=2)
        limb("tape", p0, p0 + R @ Vector((0, 0, 0.14)) * k, 0.019 * k, 0.019 * k, mat("tape", flat, (0.05, 0.05, 0.05), 0.6), layer, R @ Vector((1, 0, 0)), seg=10, rings=1)


def gascan(P, layer):
    k = P.k
    c, R = in_hand(P)
    red = mat("canred", flat, (0.55, 0.05, 0.03), 0.35)
    box("can", c + R @ Vector((0, 0, 0.17)) * k, 0.07 * k, 0.12 * k, 0.15 * k, red, layer, R)
    limb("spout", c + R @ Vector((0.0, 0.08, 0.04)) * k, c + R @ Vector((0.0, 0.16, -0.03)) * k, 0.012 * k, 0.01 * k, mat("canblk", flat, (0.05, 0.05, 0.05), 0.5), layer, R @ Vector((1, 0, 0)), seg=8, rings=1)


def clipboard(P, layer):
    k = P.k
    c, R = in_hand(P, 1)
    box("board", c + R @ Vector((0.05, 0, 0.08)) * k, 0.004 * k, 0.09 * k, 0.12 * k, mat("mason", flat, (0.5, 0.36, 0.2), 0.6), layer, R, subsurf=0)
    box("paper", c + R @ Vector((0.056, 0, 0.07)) * k, 0.002 * k, 0.08 * k, 0.1 * k, mat("paper", flat, (0.92, 0.9, 0.84), 0.8), layer, R, subsurf=0)


def radio(P, layer):
    k = P.k
    c, R = in_hand(P)
    blk = mat("radio", flat, (0.06, 0.06, 0.07), 0.4)
    box("walkie", c + R @ Vector((0.02, 0, 0.02)) * k, 0.02 * k, 0.03 * k, 0.07 * k, blk, layer, R)
    limb("aerial", c + R @ Vector((0.02, 0.015, -0.05)) * k, c + R @ Vector((0.02, 0.015, -0.14)) * k, 0.005 * k, 0.004 * k, blk, layer, R @ Vector((1, 0, 0)), seg=6, rings=1)


# ------------------------------------------------------------------ looks
def C(rgb):
    return tuple(rgb)


LOOKS = {
    # the hero: three layers sharing one build
    "hero": dict(height=1.76, layers=("body", "outfit", "item")),
    "civilian": dict(height=1.7, skin=(0.62, 0.42, 0.3), girth=0.95),
    "elder": dict(height=1.64, skin=(0.78, 0.6, 0.5), stoop=7.0, girth=1.05, shoulders=0.175),
    "medic": dict(height=1.7, skin=(0.36, 0.22, 0.14), shoulders=0.18),
    "raider": dict(height=1.8, skin=(0.68, 0.5, 0.4), shoulders=0.2, girth=1.05),
    "survivor": dict(height=1.74, skin=(0.5, 0.33, 0.22)),
    "trader": dict(height=1.78, skin=(0.74, 0.55, 0.44), girth=1.15, shoulders=0.2),
    "worker": dict(height=1.77, skin=(0.42, 0.27, 0.18), shoulders=0.2),
    "guard": dict(height=1.8, skin=(0.55, 0.38, 0.27), shoulders=0.205),
}
SHEETS = {"body": "layer_body", "outfit": "layer_outfit", "item": "layer_item"}
for _k in LOOKS:
    if _k != "hero":
        SHEETS[_k] = "char_" + _k


def build_look(name, P):
    """Build every object for one look in pose P. Returns the layer names."""
    lk = LOOKS[name]
    if name == "hero":
        build_body(P, mat("skin_gray", skin, (0.62, 0.62, 0.62), 0.05), "body", lk)
        L = "outfit"
        hair_cap(P, mat("hair_hero", hair, (0.12, 0.08, 0.05)), L, "short")
        brows(P, mat("hair_hero", hair, (0.12, 0.08, 0.05)), L)
        shirt(P, mat("flannel_hero", plaid, (0.42, 0.08, 0.06), (0.1, 0.1, 0.12), scale=5.0), L, "long", 0.02,
              collar=mat("flannel_hero", plaid, (0.42, 0.08, 0.06), (0.1, 0.1, 0.12), scale=5.0))
        vest(P, mat("puffer", cloth, (0.16, 0.2, 0.17), 0.55, 0.3, 0.6), L, 0.04)
        pants(P, mat("denim", denim), L, belt=mat("belt", leather, (0.2, 0.12, 0.06)))
        shoes(P, mat("boot_hero", leather, (0.3, 0.18, 0.09), 0.6), mat("sole", flat, (0.05, 0.05, 0.05), 0.8), L, boot=0.18)
        backpack(P, mat("pack", cloth, (0.3, 0.32, 0.18), 0.7, 0.2, 0.3), mat("strap", flat, (0.08, 0.08, 0.08), 0.7), "item")
        flashlight(P, "item")
        return ("body", "outfit", "item")
    L = name
    sk = mat("skin_" + name, skin, lk["skin"])
    build_body(P, sk, L, lk)
    sole = mat("sole", flat, (0.05, 0.05, 0.05), 0.8)
    if name == "civilian":
        h = mat("hair_civ", hair, (0.05, 0.035, 0.03))
        hair_cap(P, h, L, "ponytail", 1.2)
        brows(P, h, L)
        hoodie = mat("hoodie", knit, (0.55, 0.12, 0.1), 50.0)
        shirt(P, hoodie, L, "long", 0.03, 0.02, hood=hoodie)
        pants(P, mat("denim_lt", denim, (0.22, 0.3, 0.45), (0.5, 0.58, 0.7)), L, cuff=mat("denim_lt", denim))
        shoes(P, mat("sneaker", cloth, (0.85, 0.85, 0.82), 0.6, 0.1, 0.1), mat("sole_w", flat, (0.9, 0.9, 0.88), 0.6), L)
    elif name == "elder":
        h = mat("hair_gray", hair, (0.72, 0.7, 0.68))
        hair_cap(P, h, L, "bun", 0.8)
        brows(P, h, L)
        glasses(P, mat("frames", flat, (0.25, 0.15, 0.08), 0.3, 0.2), L)
        shirt(P, mat("blouse", cloth, (0.78, 0.74, 0.66), 0.8), L, "long", 0.015, collar=mat("blouse", cloth, (0.78, 0.74, 0.66)))
        vest(P, mat("cardigan", knit, (0.32, 0.4, 0.52), 80.0), L, 0.035, length=0.12)
        pants(P, mat("slacks", cloth, (0.3, 0.27, 0.24), 0.8, 0.3, 0.3), L, loose=0.02)
        shoes(P, mat("loafer", leather, (0.15, 0.1, 0.07), 0.35), sole, L)
    elif name == "medic":
        h = mat("hair_blk", hair, (0.03, 0.025, 0.02))
        hair_cap(P, h, L, "bun", 1.3)
        brows(P, h, L)
        scrub = mat("scrubs", cloth, (0.15, 0.42, 0.45), 0.75, 0.2, 0.25)
        shirt(P, scrub, L, "short", 0.024, 0.05)
        pants(P, scrub, L, loose=0.022)
        lanyard(P, mat("lanyard", flat, (0.1, 0.15, 0.4), 0.6), mat("card", flat, (0.92, 0.92, 0.9), 0.4), L)
        shoes(P, mat("clog", flat, (0.2, 0.2, 0.25), 0.4), sole, L)
    elif name == "raider":
        cap(P, mat("beanie", knit, (0.08, 0.08, 0.09), 90.0), L, beanie=True)
        brows(P, mat("hair_brn", hair, (0.15, 0.1, 0.06)), L)
        beard(P, mat("hair_brn", hair, (0.15, 0.1, 0.06)), L, True)
        shirt(P, mat("hoodie_blk", knit, (0.1, 0.1, 0.11), 50.0), L, "long", 0.032, 0.03, hood=mat("hoodie_blk", knit, (0.1, 0.1, 0.11)))
        shirt(P, mat("leather_jkt", leather, (0.16, 0.11, 0.08), 0.5), L, "long", 0.05, -0.03,
              collar=mat("leather_jkt", leather, (0.16, 0.11, 0.08), 0.5))
        pants(P, mat("cargo", cloth, (0.24, 0.24, 0.18), 0.85, 0.2, 0.45), L, loose=0.022, belt=mat("belt", leather, (0.2, 0.12, 0.06)))
        shoes(P, mat("boot_blk", leather, (0.06, 0.05, 0.05), 0.5), sole, L, boot=0.25)
        bar(P, L, "pipe")
    elif name == "survivor":
        h = mat("hair_dk", hair, (0.08, 0.05, 0.03))
        hair_cap(P, h, L, "crop")
        brows(P, h, L)
        cap(P, mat("cap_olive", cloth, (0.3, 0.3, 0.18), 0.8), L)
        shirt(P, mat("tee_gray", cloth, (0.45, 0.45, 0.43)), L, "long", 0.018)
        vest(P, mat("field", cloth, (0.28, 0.3, 0.2), 0.8, 0.2, 0.5), L, 0.045, length=0.1)
        pants(P, mat("cargo_tan", cloth, (0.42, 0.36, 0.26), 0.85, 0.2, 0.45), L, loose=0.02, belt=mat("belt", leather, (0.2, 0.12, 0.06)))
        shoes(P, mat("boot_brn", leather, (0.25, 0.15, 0.08), 0.55), sole, L, boot=0.2)
        backpack(P, mat("pack_gray", cloth, (0.25, 0.27, 0.28), 0.7, 0.2, 0.3), mat("strap", flat, (0.08, 0.08, 0.08), 0.7), L, 0.85)
        radio(P, L)
    elif name == "trader":
        h = mat("hair_ginger", hair, (0.35, 0.16, 0.06))
        hair_cap(P, h, L, "short", 0.8)
        brows(P, h, L)
        beard(P, h, L, True)
        cap(P, mat("cap_red", cloth, (0.5, 0.12, 0.08), 0.8), L)
        fl = mat("flannel_blue", plaid, (0.1, 0.2, 0.42), (0.05, 0.05, 0.06), scale=5.0)
        shirt(P, fl, L, "long", 0.025, collar=fl)
        vest(P, mat("canvas", cloth, (0.5, 0.4, 0.22), 0.85, 0.2, 0.5), L, 0.05)
        pants(P, mat("denim", denim), L, belt=mat("belt", leather, (0.2, 0.12, 0.06)))
        shoes(P, mat("boot_brn", leather, (0.25, 0.15, 0.08), 0.55), sole, L, boot=0.2)
        clipboard(P, L)
    elif name == "worker":
        h = mat("hair_blk", hair, (0.03, 0.025, 0.02))
        hair_cap(P, h, L, "crop")
        brows(P, h, L)
        cap(P, mat("beanie_org", knit, (0.75, 0.3, 0.05), 90.0), L, beanie=True)
        shirt(P, mat("tee_char", cloth, (0.2, 0.2, 0.22)), L, "long", 0.02)
        vest(P, mat("hivis", hivis), L, 0.035, stripes=mat("reflect", flat, (0.8, 0.8, 0.8), 0.25, 0.8))
        pants(P, mat("canvas_work", cloth, (0.36, 0.26, 0.16), 0.85, 0.2, 0.45), L, loose=0.022)
        shoes(P, mat("boot_brn", leather, (0.25, 0.15, 0.08), 0.55), sole, L, boot=0.22)
        gascan(P, L)
    elif name == "guard":
        h = mat("hair_dk", hair, (0.08, 0.05, 0.03))
        hair_cap(P, h, L, "crop")
        brows(P, h, L)
        cap(P, mat("cap_navy", cloth, (0.08, 0.1, 0.18), 0.8), L)
        shirt(P, mat("uniform", cloth, (0.12, 0.15, 0.25), 0.8), L, "long", 0.02, collar=mat("uniform", cloth, (0.12, 0.15, 0.25)))
        vest(P, mat("plate", cloth, (0.1, 0.1, 0.1), 0.6, 0.1, 0.4), L, 0.05)
        pants(P, mat("uniform", cloth, (0.12, 0.15, 0.25)), L, belt=mat("duty", leather, (0.05, 0.05, 0.05), 0.4))
        shoes(P, mat("boot_blk", leather, (0.06, 0.05, 0.05), 0.5), sole, L, boot=0.25)
        radio(P, L)
    return (L,)


# ------------------------------------------------------------------ scene and render
ROOT_OBJ = None


def facing_angle(f):
    """World yaw (radians, about +Z from +X) for screen facing row f."""
    a = math.radians(45 * f)
    R = Vector((-1, 1, 0)) / math.sqrt(2)    # screen right on the ground
    D = Vector((1, 1, 0)) / math.sqrt(2)     # screen down (toward the viewer)
    d = R * math.cos(a) + D * math.sin(a)
    return math.atan2(d.y, d.x)


def setup():
    global ROOT_OBJ
    LAYER_OBJS.clear()
    MATS.clear()
    W, H = CELL_W, CELL_H
    scene = rh.new_scene(W, H)
    scene.cycles.samples = SAMPLES
    scene.render.filter_size = 1.2
    sun, cam = rh.lights_and_camera(scene, W)
    # cells are taller than wide: fit the ortho width, not the larger side
    cam.data.sensor_fit = "HORIZONTAL"
    cam.data.ortho_scale = W / (rh.PX_PER_UNIT * SS)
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
    cam.data.shift_x = v.x - FOOT_X / W
    cam.data.shift_y = (v.y - (1 - FOOT_Y / H)) * H / W
    ROOT_OBJ = bpy.data.objects.new("root", None)
    bpy.context.collection.objects.link(ROOT_OBJ)
    ROOT_OBJ.scale = (M, M, M)
    return scene, g


def clear_people():
    for objs in LAYER_OBJS.values():
        for o in objs:
            me = o.data
            bpy.data.objects.remove(o, do_unlink=True)
            bpy.data.meshes.remove(me)
    LAYER_OBJS.clear()


def render_look(name):
    scene, ground = setup()
    nmat = normal_mat()
    lk = LOOKS[name]
    cols = [int(c) for c in os.environ.get("PEOPLE_COLS", "").split(",") if c] or range(COLS)
    rows = [int(c) for c in os.environ.get("PEOPLE_ROWS", "").split(",") if c] or range(ROWS)
    for col in cols:
        walking = col > 0
        phase = 2 * math.pi * (col - 1) / WALK if walking else 0.0
        clear_people()
        P = Pose(lk, phase, walking)
        layers = build_look(name, P)
        for f in rows:
            ROOT_OBJ.rotation_euler = (0, 0, facing_angle(f))
            for i, L in enumerate(layers):
                key = SHEETS[L] if name == "hero" else SHEETS[name]
                below = layers[:i]
                for LL, objs in LAYER_OBJS.items():
                    for o in objs:
                        o.hide_render = LL not in layers[:i + 1]
                        o.is_holdout = LL in below
                # the ground shadow rides the outfit (hero) or the whole look
                ground.hide_render = not (L == "outfit" or name != "hero")
                base = os.path.join(CACHE, "%s_%d_%d" % (key, f, col))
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
            print("rendered", name, "col", col, "row", f, flush=True)


def pack(sheet):
    out = os.path.join(ROOT, "assets", sheet + ".png")
    outn = os.path.join(ROOT, "assets", sheet + "_n.png")
    W, H = CELL_W * COLS, CELL_H * ROWS
    img = np.zeros((H, W, 4), np.float32)
    nrm = np.zeros((H, W, 4), np.uint8)
    for f in range(ROWS):
        for col in range(COLS):
            base = os.path.join(CACHE, "%s_%d_%d" % (sheet, f, col))
            if not os.path.exists(base + ".png"):
                return False
            a = np.asarray(Image.open(base + ".png").convert("RGBA"), np.float32)
            n = np.asarray(Image.open(base + "_n.png").convert("RGBA"))
            y, x = f * CELL_H, col * CELL_W
            # clear a margin so mipmaps and linear filtering never pull in a
            # neighbouring cell (the ground shadow can reach the cell edge)
            a = a.copy()
            m = 4
            a[:m] = 0
            a[-m:] = 0
            a[:, :m] = 0
            a[:, -m:] = 0
            img[y:y + CELL_H, x:x + CELL_W] = a
            nn = n.copy()
            nn[..., 3] = a[..., 3].astype(np.uint8)
            nrm[y:y + CELL_H, x:x + CELL_W] = nn
    if sheet == "layer_body":
        # grey light -> red channel brightness for Gfx.skin_material
        lum = img[..., 0] * 0.3 + img[..., 1] * 0.59 + img[..., 2] * 0.11
        solid = img[..., 3] > 200
        ref = np.percentile(lum[solid], 99) if solid.any() else 255.0
        v = np.clip(lum / ref * 255.0, 0, 255)
        img[..., 0] = img[..., 1] = img[..., 2] = v
    Image.fromarray(img.astype(np.uint8), "RGBA").save(out, optimize=True)
    Image.fromarray(nrm, "RGBA").save(outn, optimize=True)
    print("packed", out, flush=True)
    return True


if __name__ == "__main__":
    todo = ONLY or list(LOOKS)
    for name in todo:
        if name in ("body", "outfit", "item"):
            name = "hero"
        render_look(name)
    for sheet in sorted(set(SHEETS.values())):
        pack(sheet)
