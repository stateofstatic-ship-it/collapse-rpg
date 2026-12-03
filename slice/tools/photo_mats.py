"""Photo-based PBR materials with decline weathering, for the Blender sprite renderers.

A material set is a folder under art_src/materials/<slot>/ holding
    color.jpg   base colour (sRGB)
    normal.jpg  OpenGL-style normal map (Poly Haven "nor_gl", ambientCG "NormalGL")
    rough.jpg   roughness (linear)
    source.json where it came from, its licence and its real size in metres
fetch_materials.py fills these from CC0 libraries; photo_to_material.py makes
them from your own photos.

`photo(slot, tier, tint=None)` returns a Blender material. Tier 0 is the street as
it is today. Tiers 1 to 3 add the decline in layers that a PNW house really
gets: crevice grime, a dirt splash band at the base, rain streaks, faded paint,
moss and lichen on surfaces that face the sky, and rougher, duller finishes.

Every mesh using a photo material needs `planar_uv(obj, metre)` so textures keep
their real size whatever the box.
"""
import json
import os

import bpy
from mathutils import Vector

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MAT_ROOT = os.environ.get("PHOTO_MAT_ROOT", os.path.join(ROOT, "art_src", "materials"))

# how far each decline layer has gone at tier 0..3
TIERS = {
    #     grime  splash  streak  fade   moss   rough+
    0: (0.15, 0.10, 0.00, 0.00, 0.00, 0.00),
    1: (0.35, 0.30, 0.25, 0.10, 0.15, 0.05),
    2: (0.55, 0.55, 0.50, 0.25, 0.45, 0.12),
    3: (0.80, 0.80, 0.80, 0.45, 0.80, 0.20),
}


def have(slot):
    d = os.path.join(MAT_ROOT, slot)
    return all(os.path.exists(os.path.join(d, f)) for f in ("color.jpg", "normal.jpg", "rough.jpg"))


def info(slot):
    p = os.path.join(MAT_ROOT, slot, "source.json")
    if os.path.exists(p):
        with open(p) as f:
            return json.load(f)
    return {}


# ------------------------------------------------------------------ UVs
def planar_uv(obj, metre):
    """Per-face planar UVs in metres: u runs level along the face, v up its slope."""
    me = obj.data
    if not me.uv_layers:
        me.uv_layers.new(name="UVMap")
    uv = me.uv_layers.active.data
    for poly in me.polygons:
        n = poly.normal
        if abs(n.z) > 0.95:
            U = Vector((1, 0, 0))
        else:
            U = Vector((0, 0, 1)).cross(n).normalized()
        V = n.cross(U).normalized()
        for li in poly.loop_indices:
            co = me.vertices[me.loops[li].vertex_index].co
            uv[li].uv = (co.dot(U) / metre, co.dot(V) / metre)


# ------------------------------------------------------------------ nodes
def _img(nt, path, colour):
    im = bpy.data.images.load(path, check_existing=True)
    im.colorspace_settings.name = "sRGB" if colour else "Non-Color"
    n = nt.nodes.new("ShaderNodeTexImage")
    n.image = im
    n.interpolation = "Cubic"
    return n


def _math(nt, op, a, b=None, clamp=False):
    m = nt.nodes.new("ShaderNodeMath")
    m.operation = op
    m.use_clamp = clamp
    for i, v in enumerate((a, b)):
        if v is None:
            continue
        if isinstance(v, (int, float)):
            m.inputs[i].default_value = v
        else:
            nt.links.new(v, m.inputs[i])
    return m.outputs[0]


def _mix(nt, fac, a, b, blend="MIX"):
    m = nt.nodes.new("ShaderNodeMix")
    m.data_type = "RGBA"
    m.blend_type = blend
    m.clamp_result = True
    for sock, v in ((m.inputs[0], fac), (m.inputs[6], a), (m.inputs[7], b)):
        if isinstance(v, (int, float)):
            sock.default_value = v
        elif isinstance(v, tuple):
            sock.default_value = v + (1,) if len(v) == 3 else v
        else:
            nt.links.new(v, sock)
    return m.outputs[2]


def _noise(nt, vec, scale, detail=6.0, rough=0.6):
    n = nt.nodes.new("ShaderNodeTexNoise")
    n.inputs["Scale"].default_value = scale
    n.inputs["Detail"].default_value = detail
    n.inputs["Roughness"].default_value = rough
    if vec is not None:
        nt.links.new(vec, n.inputs["Vector"])
    return n.outputs["Fac"]


def _ramp(nt, fac, lo, hi):
    """0 below lo, 1 above hi (a soft threshold)."""
    r = nt.nodes.new("ShaderNodeMapRange")
    r.inputs["From Min"].default_value = lo
    r.inputs["From Max"].default_value = hi
    r.clamp = True
    nt.links.new(fac, r.inputs["Value"])
    return r.outputs["Result"]


def weather(nt, b, col, rough, tier, sky_moss=True, moss_k=1.0, keep=None, rust_k=0.0):
    """Layer the decline for `tier` over a colour and roughness and wire them into BSDF b.

    col and rough are node sockets or plain values."""
    grime, splash, streak, fade, moss, rough_up = TIERS[tier]
    moss *= moss_k
    rust = (0.0, 0.0, 0.3, 0.6)[tier] * rust_k
    if keep:
        # e.g. keep={"fade": 0} for leaves, glass and lamps
        grime = keep.get("grime", grime); splash = keep.get("splash", splash)
        streak = keep.get("streak", streak); fade = keep.get("fade", fade)
        moss = keep.get("moss", moss); rough_up = keep.get("rough", rough_up)
    if isinstance(col, tuple):
        rgb = nt.nodes.new("ShaderNodeRGB"); rgb.outputs[0].default_value = tuple(col) + (1,)
        col = rgb.outputs[0]
    if isinstance(rough, (int, float)):
        v = nt.nodes.new("ShaderNodeValue"); v.outputs[0].default_value = rough
        rough = v.outputs[0]
    tc = nt.nodes.new("ShaderNodeTexCoord")
    geo = nt.nodes.new("ShaderNodeNewGeometry")
    sep = nt.nodes.new("ShaderNodeSeparateXYZ")
    nt.links.new(geo.outputs["Position"], sep.inputs[0])
    nsep = nt.nodes.new("ShaderNodeSeparateXYZ")
    nt.links.new(geo.outputs["Normal"], nsep.inputs[0])
    obj = tc.outputs["Object"]

    # faded paint: less colour, a touch lighter and chalky
    if fade > 0:
        hsv = nt.nodes.new("ShaderNodeHueSaturation")
        hsv.inputs["Saturation"].default_value = 1 - fade
        hsv.inputs["Value"].default_value = 1 + fade * 0.25
        nt.links.new(col, hsv.inputs["Color"])
        col = hsv.outputs[0]

    # grime in crevices (ambient occlusion) and blotches
    ao = nt.nodes.new("ShaderNodeAmbientOcclusion")
    ao.inputs["Distance"].default_value = 0.25
    blot = _ramp(nt, _noise(nt, obj, 3.0, 8, 0.7), 0.45, 0.75)
    crev = _math(nt, "SUBTRACT", 1.0, ao.outputs["AO"], clamp=True)
    gmask = _math(nt, "MULTIPLY", _math(nt, "ADD", _math(nt, "MULTIPLY", crev, 1.5), _math(nt, "MULTIPLY", blot, 0.4), clamp=True), grime)
    col = _mix(nt, gmask, col, (0.09, 0.08, 0.06))

    # dirt splash band: rain kicks soil up the bottom of every wall
    if splash > 0:
        h = 0.05 + 0.35 * splash
        band = _math(nt, "SUBTRACT", 1.0, _ramp(nt, sep.outputs["Z"], 0.0, h), clamp=True)
        band = _math(nt, "MULTIPLY", band, _ramp(nt, _noise(nt, obj, 12.0, 4, 0.6), 0.3, 0.6))
        col = _mix(nt, _math(nt, "MULTIPLY", band, splash), col, (0.17, 0.13, 0.09))

    # rain streaks running down vertical faces
    if streak > 0:
        sv = nt.nodes.new("ShaderNodeMapping")
        sv.inputs["Scale"].default_value = (3.0, 3.0, 0.25)
        nt.links.new(obj, sv.inputs["Vector"])
        st = _ramp(nt, _noise(nt, sv.outputs[0], 2.5, 3, 0.5), 0.58 - 0.12 * streak, 0.7)
        vert = _math(nt, "SUBTRACT", 1.0, _math(nt, "ABSOLUTE", nsep.outputs["Z"]), clamp=True)
        st = _math(nt, "MULTIPLY", _math(nt, "MULTIPLY", st, vert), 0.6 * streak)
        col = _mix(nt, st, col, (0.16, 0.14, 0.1))

    # rust on painted and bare metal: blotches, worst low down where water sits
    rmask = None
    if rust > 0:
        blot = _ramp(nt, _noise(nt, obj, 6.0, 8, 0.7), 0.66 - 0.18 * rust, 0.74 - 0.18 * rust)
        low = _math(nt, "ADD", 0.35, _math(nt, "SUBTRACT", 1.0, _ramp(nt, sep.outputs["Z"], 0.1, 1.2), clamp=True), clamp=True)
        rmask = _math(nt, "MULTIPLY", _math(nt, "MULTIPLY", blot, low), min(1.0, rust * 1.4))
        rc = _mix(nt, _noise(nt, obj, 40.0, 3, 0.6), (0.2, 0.08, 0.03), (0.36, 0.16, 0.06))
        col = _mix(nt, rmask, col, rc)

    # moss and lichen where the sky (and the rain) hits
    mmask = None
    if moss > 0 and sky_moss:
        up = _ramp(nt, nsep.outputs["Z"], 0.25, 0.6)
        clumps = _ramp(nt, _noise(nt, obj, 2.5, 10, 0.7), 0.68 - 0.16 * moss, 0.74 - 0.14 * moss)
        fine = _noise(nt, obj, 60.0, 4, 0.6)
        mmask = _math(nt, "MULTIPLY", _math(nt, "MULTIPLY", up, clumps), moss)
        mcol = _mix(nt, fine, (0.06, 0.09, 0.025), (0.17, 0.21, 0.07))
        lichen = _mix(nt, _ramp(nt, _noise(nt, obj, 25.0, 2, 0.5), 0.66, 0.72), mcol, (0.3, 0.31, 0.22))
        col = _mix(nt, mmask, col, lichen)

    nt.links.new(col, b.inputs["Base Color"])

    rough = _math(nt, "ADD", rough, rough_up, clamp=True)
    if mmask is not None:
        rough = _math(nt, "MAXIMUM", rough, _math(nt, "MULTIPLY", mmask, 0.95))
    if rmask is not None:
        rough = _math(nt, "MAXIMUM", rough, _math(nt, "MULTIPLY", rmask, 0.95))
    nt.links.new(rough, b.inputs["Roughness"])



def flat(name, col, rough=0.6, tier=0, metal=0.0, sky_moss=True):
    """A plain painted or plastic finish that still weathers with the tier."""
    m = bpy.data.materials.new(name)
    m.use_nodes = True
    nt = m.node_tree
    for n in list(nt.nodes):
        nt.nodes.remove(n)
    out = nt.nodes.new("ShaderNodeOutputMaterial")
    b = nt.nodes.new("ShaderNodeBsdfPrincipled")
    nt.links.new(b.outputs[0], out.inputs[0])
    b.inputs["Metallic"].default_value = metal
    weather(nt, b, tuple(col), rough, tier, sky_moss)
    return m


def photo(slot, tier=0, tint=None, name=None, sky_moss=True, metal=0.0):
    """Material from art_src/materials/<slot>, weathered to the given tier.

    tint: optional (r, g, b). The photo's own colour is kept as light and shade
    and recoloured to the tint, so one siding scan can paint every house.
    """
    d = os.path.join(MAT_ROOT, slot)
    meta = info(slot)
    size_m = float(meta.get("size_m", 2.0))

    m = bpy.data.materials.new(name or "%s_t%d" % (slot, tier))
    m.use_nodes = True
    nt = m.node_tree
    for n in list(nt.nodes):
        nt.nodes.remove(n)
    out = nt.nodes.new("ShaderNodeOutputMaterial")
    b = nt.nodes.new("ShaderNodeBsdfPrincipled")
    nt.links.new(b.outputs[0], out.inputs[0])

    # UV in metres -> texture repeats
    uvn = nt.nodes.new("ShaderNodeUVMap")
    mp = nt.nodes.new("ShaderNodeMapping")
    mp.inputs["Scale"].default_value = (1 / size_m, 1 / size_m, 1)
    nt.links.new(uvn.outputs[0], mp.inputs["Vector"])
    uv = mp.outputs[0]

    col_n = _img(nt, os.path.join(d, "color.jpg"), True)
    nor_n = _img(nt, os.path.join(d, "normal.jpg"), False)
    rgh_n = _img(nt, os.path.join(d, "rough.jpg"), False)
    for n in (col_n, nor_n, rgh_n):
        nt.links.new(uv, n.inputs[0])
    col = col_n.outputs["Color"]

    if tint is not None:
        # keep the scan's light and shade, take the hue from the tint
        bw = nt.nodes.new("ShaderNodeRGBToBW")
        nt.links.new(col, bw.inputs[0])
        mean = float(meta.get("mean_luma", 0.5)) or 0.5
        rel = _math(nt, "DIVIDE", bw.outputs[0], mean)
        tm = nt.nodes.new("ShaderNodeMix"); tm.data_type = "RGBA"; tm.blend_type = "MULTIPLY"
        tm.inputs[0].default_value = 1.0
        tm.inputs[6].default_value = tuple(tint) + (1,)
        nt.links.new(rel, tm.inputs[7])
        col = _mix(nt, 0.85, col, tm.outputs[2])

    rough = rgh_n.outputs["Color"]
    weather(nt, b, col, rough, tier, sky_moss)
    b.inputs["Metallic"].default_value = metal

    nm = nt.nodes.new("ShaderNodeNormalMap")
    nm.inputs["Strength"].default_value = 1.0
    nt.links.new(nor_n.outputs["Color"], nm.inputs["Color"])
    nt.links.new(nm.outputs[0], b.inputs["Normal"])
    return m


# ------------------------------------------------------------------ retrofit
NO_WEATHER = ("glass", "head", "tail", "lamp", "light", "bulb", "flame", "glow", "screen", "lens", "water", "ink")
RUSTY = ("paint", "enamel", "iron", "pole", "rim", "can", "hub", "mb", "lmetal", "shelf", "frame")
LIVING = ("leaf", "leaves", "needles", "core", "berry", "stem", "hay", "foliage", "grass", "hedge", "bush", "moss", "pumpkin")


def weather_material(m, tier, moss_k=1.0):
    """Re-route an existing material's colour and roughness through weather().

    Works on any of the procedural materials the render scripts make: whatever
    feeds the Principled BSDF's Base Color and Roughness (a node or a plain value)
    becomes the input of the decline layers. Glass and lights are left alone;
    living things (leaves, hedges) only get grime, never faded paint or moss.
    """
    if not m or not m.use_nodes or m.get("weathered"):
        return
    name = m.name.lower()
    if any(k in name for k in NO_WEATHER):
        return
    nt = m.node_tree
    bs = [n for n in nt.nodes if n.type == "BSDF_PRINCIPLED"]
    if not bs:
        return
    b = bs[0]

    def take(sock_name):
        sock = b.inputs[sock_name]
        if sock.is_linked:
            src = sock.links[0].from_socket
            nt.links.remove(sock.links[0])
            return src
        v = sock.default_value
        return tuple(v)[:3] if hasattr(v, "__len__") else float(v)
    col = take("Base Color")
    rough = take("Roughness")
    keep = None
    if any(k in name for k in LIVING):
        # plants stay alive and coloured: only a little dust
        keep = {"fade": 0.0, "moss": 0.0, "streak": 0.0, "rough": 0.0, "grime": 0.08, "splash": 0.0}
    rust_k = 1.0 if any(k in name for k in RUSTY) else 0.0
    weather(nt, b, col, rough, tier, True, moss_k, keep, rust_k)
    m["weathered"] = tier


def weather_scene(tier, moss_k=1.0, skip=()):
    for m in list(bpy.data.materials):
        if m.name not in skip:
            weather_material(m, tier, moss_k)


# ------------------------------------------------------------------ hybrid roof
def shingle_roof(tint, tier, name="roof_hybrid", row_m=0.2, tab_m=0.62, grit_slot="roof"):
    """Asphalt 3-tab roof: procedural rows you can read at sprite size, with the
    photo scan's grit, colour noise and fine normal detail laid over them, then
    weathered like everything else.

    row_m / tab_m are exaggerated (real 3-tab is ~0.14 m x 0.31 m) so the rows
    still show at the game's ~45 px per metre. Needs planar_uv on the roof mesh.
    """
    m = bpy.data.materials.new(name)
    m.use_nodes = True
    nt = m.node_tree
    for n in list(nt.nodes):
        nt.nodes.remove(n)
    out = nt.nodes.new("ShaderNodeOutputMaterial")
    b = nt.nodes.new("ShaderNodeBsdfPrincipled")
    nt.links.new(b.outputs[0], out.inputs[0])
    uvn = nt.nodes.new("ShaderNodeUVMap")

    # rows: Brick texture in metre UVs (u along the eave, v up the slope)
    br = nt.nodes.new("ShaderNodeTexBrick")
    br.inputs["Scale"].default_value = 1.0
    br.inputs["Brick Width"].default_value = tab_m
    br.inputs["Row Height"].default_value = row_m
    br.inputs["Mortar Size"].default_value = 0.012
    br.inputs["Mortar Smooth"].default_value = 0.3
    br.offset = 0.5
    c = tuple(tint)
    br.inputs["Color1"].default_value = c + (1,)
    br.inputs["Color2"].default_value = tuple(x * 0.82 for x in c) + (1,)
    br.inputs["Mortar"].default_value = tuple(x * 0.35 for x in c) + (1,)
    nt.links.new(uvn.outputs[0], br.inputs["Vector"])
    col = br.outputs["Color"]
    # each row's lower edge casts a little shadow line: a sawtooth up the slope
    sep = nt.nodes.new("ShaderNodeSeparateXYZ")
    nt.links.new(uvn.outputs[0], sep.inputs[0])
    saw = _math(nt, "FRACT", _math(nt, "DIVIDE", sep.outputs["Y"], row_m))
    col = _mix(nt, _math(nt, "MULTIPLY", _math(nt, "SUBTRACT", 1.0, saw), 0.25), col, (0.0, 0.0, 0.0))

    nmap = None
    rough = 0.88
    if have(grit_slot):
        d = os.path.join(MAT_ROOT, grit_slot)
        size_m = float(info(grit_slot).get("size_m", 2.0))
        mp = nt.nodes.new("ShaderNodeMapping")
        mp.inputs["Scale"].default_value = (1 / size_m, 1 / size_m, 1)
        nt.links.new(uvn.outputs[0], mp.inputs["Vector"])
        gc = _img(nt, os.path.join(d, "color.jpg"), True)
        gn = _img(nt, os.path.join(d, "normal.jpg"), False)
        gr = _img(nt, os.path.join(d, "rough.jpg"), False)
        for n in (gc, gn, gr):
            nt.links.new(mp.outputs[0], n.inputs[0])
        # grit: the scan's light and shade, centred on 0.5, as an overlay
        bw = nt.nodes.new("ShaderNodeRGBToBW")
        nt.links.new(gc.outputs["Color"], bw.inputs[0])
        mean = float(info(grit_slot).get("mean_luma", 0.5)) or 0.5
        g = _math(nt, "ADD", _math(nt, "MULTIPLY", _math(nt, "SUBTRACT", bw.outputs[0], mean), 1.2), 0.5, clamp=True)
        col = _mix(nt, 0.55, col, g, "OVERLAY")
        rough = gr.outputs["Color"]
        nm = nt.nodes.new("ShaderNodeNormalMap")
        nm.inputs["Strength"].default_value = 0.6
        nt.links.new(gn.outputs["Color"], nm.inputs["Color"])
        nmap = nm.outputs[0]
    bump = nt.nodes.new("ShaderNodeBump")
    bump.inputs["Strength"].default_value = 0.7
    bump.inputs["Distance"].default_value = 0.02
    nt.links.new(saw, bump.inputs["Height"])
    if nmap is not None:
        nt.links.new(nmap, bump.inputs["Normal"])
    nt.links.new(bump.outputs[0], b.inputs["Normal"])
    weather(nt, b, col, rough, tier, moss_k=1.6)   # roofs are where PNW moss lives
    m["weathered"] = tier
    return m
