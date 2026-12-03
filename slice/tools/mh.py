"""Read MakeHuman data files (CC0 assets) without running any MakeHuman code.

Everything here is plain parsing plus numpy: the hm08 base mesh, modelling
targets, clothes fitted through .mhclo files, the skeleton and its weights,
and BVH poses. Coordinates stay in MakeHuman's space until `to_blender()`:
decimetres, +Y up, the character facing +Z (its left side is +X).

Where the data comes from (see slice/README.md): three git checkouts under
$MH_ROOT (default /home/claude):
  makehumancommunity/mpfb2       base mesh, targets, rigs, weights, skin masks
  makehumancommunity/makehuman   eyes, the walk cycle
  dmaugis/makehuman-py3-assets   clothes, hair, brows, lashes, poses (meshes
                                 only: its textures are Git LFS stubs)
"""
import gzip
import json
import math
import os

import numpy as np

MH_ROOT = os.environ.get("MH_ROOT", "/home/claude")
MPFB = os.path.join(MH_ROOT, "makehumancommunity/mpfb2/src/mpfb/data")
MHMAIN = os.path.join(MH_ROOT, "makehumancommunity/makehuman/makehuman/data")
ASSETS = os.path.join(MH_ROOT, "dmaugis/makehuman-py3-assets/base")


# ------------------------------------------------------------------ obj
class Obj:
    """verts (n,3) float64, uvs (m,2), faces [(vi...)], face_uvs [(ti...)], groups {name: [face index]}"""

    def __init__(self, path):
        verts, uvs, faces, fuv = [], [], [], []
        groups, cur = {}, "default"
        with open(path, errors="replace") as f:
            for line in f:
                if line.startswith("v "):
                    p = line.split()
                    verts.append((float(p[1]), float(p[2]), float(p[3])))
                elif line.startswith("vt "):
                    p = line.split()
                    uvs.append((float(p[1]), float(p[2])))
                elif line.startswith("g "):
                    cur = line.split()[1]
                elif line.startswith("f "):
                    vi, ti = [], []
                    for tok in line.split()[1:]:
                        s = tok.split("/")
                        vi.append(int(s[0]) - 1)
                        ti.append(int(s[1]) - 1 if len(s) > 1 and s[1] else -1)
                    groups.setdefault(cur, []).append(len(faces))
                    faces.append(tuple(vi))
                    fuv.append(tuple(ti))
        self.verts = np.array(verts, np.float64)
        self.uvs = np.array(uvs, np.float64) if uvs else np.zeros((0, 2))
        self.faces = faces
        self.face_uvs = fuv
        self.groups = groups


_BASE = None


def base():
    global _BASE
    if _BASE is None:
        _BASE = Obj(os.path.join(MPFB, "3dobjs/base.obj"))
    return _BASE


# ------------------------------------------------------------------ targets
_TCACHE = {}


def load_target(name):
    """name like 'macrodetails/universal-male-young-averagemuscle-averageweight' or 'nose/nose-hump-incr'."""
    if name in _TCACHE:
        return _TCACHE[name]
    path = os.path.join(MPFB, "targets", name + ".target.gz")
    if not os.path.exists(path):
        _TCACHE[name] = None
        return None
    idx, d = [], []
    with gzip.open(path, "rt") as f:
        for line in f:
            if not line or line[0] in "#\n":
                continue
            p = line.split()
            if len(p) < 4:
                continue
            idx.append(int(p[0]))
            d.append((float(p[1]), float(p[2]), float(p[3])))
    _TCACHE[name] = (np.array(idx, np.int64), np.array(d, np.float64).reshape(-1, 3))
    return _TCACHE[name]


_MACRO = None


def _components(name, value):
    global _MACRO
    if _MACRO is None:
        _MACRO = json.load(open(os.path.join(MPFB, "targets/macrodetails/macro.json")))["macrotargets"]
    out = []
    for part in _MACRO[name]["parts"]:
        lo, hi = part["lowest"], part["highest"]
        if lo < value < hi:
            pos = (value - lo) / (hi - lo)
            if part["low"]:
                out.append((part["low"], 1 - pos))
            if part["high"]:
                out.append((part["high"], pos))
    return out


def macro_stack(m, cutoff=0.01):
    """The macro target list for gender/age/muscle/weight/height/proportions/race (MakeHuman's own scheme)."""
    c = {k: _components(k, m[k]) for k in ("gender", "age", "muscle", "weight", "proportions", "height", "cupsize", "firmness")}
    out = []
    for race, rv in m["race"].items():
        if rv > 0.0001:
            for a, aw in c["age"]:
                for g, gw in c["gender"]:
                    w = rv * gw * aw
                    if w > cutoff:
                        out.append(("macrodetails/%s-%s-%s" % (race, g, a), w))
    for g, gw in c["gender"]:
        for a, aw in c["age"]:
            for mu, mw in c["muscle"]:
                for we, ww in c["weight"]:
                    w = gw * aw * mw * ww
                    if w > cutoff:
                        out.append(("macrodetails/universal-%s-%s-%s-%s" % (g, a, mu, we), w))
                    for h, hw in c["height"]:
                        if w * hw > cutoff:
                            out.append(("macrodetails/height/%s-%s-%s-%s-%s" % (g, a, mu, we, h), w * hw))
                    for p, pw in c["proportions"]:
                        if w * pw > cutoff and a != "baby":
                            out.append(("macrodetails/proportions/%s-%s-%s-%s-%s" % (g, a, mu, we, p), w * pw))
                    if g == "female" and a != "baby":
                        for cu, cw in c["cupsize"]:
                            for fi, fw in c["firmness"]:
                                w2 = aw * mw * ww * cw * fw
                                if w2 > cutoff and not (cu == "averagecup" and fi == "averagefirmness"):
                                    out.append(("breast/female-%s-%s-%s-%s-%s" % (a, mu, we, cu, fi), w2 * gw))
    return out


DEFAULT_MACRO = dict(gender=0.5, age=0.5, muscle=0.5, weight=0.5, proportions=0.5, height=0.5,
                     cupsize=0.5, firmness=0.5, race=dict(asian=0.33, caucasian=0.33, african=0.33))


def morph(macro=None, details=None):
    """Base mesh vertices (all 19158, helpers included) after macro and detail targets."""
    m = dict(DEFAULT_MACRO)
    if macro:
        m.update(macro)
    v = base().verts.copy()
    stack = macro_stack(m)
    for name, w in (details or {}).items():
        stack.append((name, w))
    missing = []
    for name, w in stack:
        t = load_target(name)
        if t is None:
            missing.append(name)
            continue
        if len(t[0]):
            v[t[0]] += t[1] * w
    return v, missing


# ------------------------------------------------------------------ clothes (.mhclo)
class Mhclo:
    def __init__(self, path):
        self.path = path
        self.folder = os.path.dirname(path)
        self.refs, self.wts, self.offs = [], [], []
        self.delete = set()
        self.scale = {}
        self.obj_file = None
        self.weights_file = None
        self.material = None
        status = ""
        v0 = 0
        with open(path, errors="replace") as f:
            for line in f:
                w = line.split()
                if not w or w[0].startswith("#"):
                    continue
                if status == "v":
                    # some files put material / weights lines between "verts 0" and the table
                    if w[0].lstrip("-").isdigit():
                        if len(w) == 1:
                            i = int(w[0])
                            self.refs.append((i, i, i))
                            self.wts.append((1.0, 0.0, 0.0))
                            self.offs.append((0.0, 0.0, 0.0))
                        else:
                            self.refs.append((int(w[0]), int(w[1]), int(w[2])))
                            self.wts.append((float(w[3]), float(w[4]), float(w[5])))
                            self.offs.append((float(w[6]), float(w[7]), float(w[8])))
                        continue
                if status == "d":
                    if not (w[0].isdigit() or w[0] == "-"):
                        status = ""
                    else:
                        seq = False
                        for tok in w:
                            if tok == "-":
                                seq = True
                            else:
                                v1 = int(tok)
                                if seq:
                                    self.delete.update(range(v0, v1 + 1))
                                    seq = False
                                else:
                                    self.delete.add(v1)
                                v0 = v1
                        continue
                k = w[0]
                if k == "verts":
                    status = "v"
                elif k == "delete_verts":
                    status = "d"
                elif k == "obj_file":
                    self.obj_file = os.path.join(self.folder, w[1])
                elif k in ("x_scale", "y_scale", "z_scale"):
                    self.scale[k[0]] = (int(w[1]), int(w[2]), float(w[3]))
                elif k == "vertexboneweights_file":
                    self.weights_file = os.path.join(self.folder, w[1])
                elif k == "material":
                    self.material = os.path.join(self.folder, w[1])
        self.refs = np.array(self.refs, np.int64)
        self.wts = np.array(self.wts, np.float64)
        self.offs = np.array(self.offs, np.float64)
        self.obj = Obj(self.obj_file)

    def fit(self, hv):
        """Clothes vertices on the morphed human hv (MakeHuman coords)."""
        s = np.ones(3)
        for ax, i in (("x", 0), ("y", 1), ("z", 2)):
            if ax in self.scale:
                a, b, ref = self.scale[ax]
                s[i] = abs(hv[a, i] - hv[b, i]) / ref
        p = (hv[self.refs[:, 0]] * self.wts[:, 0:1] + hv[self.refs[:, 1]] * self.wts[:, 1:2]
             + hv[self.refs[:, 2]] * self.wts[:, 2:3])
        return p + self.offs * s

    def skin(self, weights, nb):
        """Per-vertex bone weights interpolated from the base mesh: (n, nb) dense array."""
        return (weights[self.refs[:, 0]] * self.wts[:, 0:1] + weights[self.refs[:, 1]] * self.wts[:, 1:2]
                + weights[self.refs[:, 2]] * self.wts[:, 2:3])


# ------------------------------------------------------------------ skeleton
class Rig:
    """rig.default.json: bone -> head/tail strategies, parent, roll."""

    def __init__(self, name="default"):
        self.bones = json.load(open(os.path.join(MPFB, "rigs/standard/rig.%s.json" % name)))
        self.order = []
        seen = set()

        def add(b):
            if b in seen:
                return
            p = self.bones[b].get("parent")
            if p:
                add(p)
            seen.add(b)
            self.order.append(b)
        for b in self.bones:
            add(b)
        w = json.load(open(os.path.join(MPFB, "rigs/standard/weights.%s.json" % name)))["weights"]
        self.index = {b: i for i, b in enumerate(self.order)}
        n = len(base().verts)
        self.weights = np.zeros((n, len(self.order)), np.float32)
        for b, pairs in w.items():
            if b in self.index and len(pairs):
                a = np.array(pairs, np.float64).reshape(-1, 2)
                self.weights[a[:, 0].astype(np.int64), self.index[b]] = a[:, 1]
        self._cubes = None

    def _cube(self, name, hv):
        if self._cubes is None:
            b = base()
            self._cubes = {}
            for g, fl in b.groups.items():
                if g.startswith("joint-"):
                    self._cubes[g] = sorted({vi for fi in fl for vi in b.faces[fi]})
        return hv[self._cubes[name]].mean(axis=0)

    def _pos(self, info, hv):
        s = info["strategy"]
        if s == "CUBE":
            return self._cube(info["cube_name"], hv)
        if s == "VERTEX":
            return hv[info["vertex_index"]]
        if s == "MEAN":
            return hv[info["vertex_indices"]].mean(axis=0)
        d = info["default_position"]           # Blender metres -> MakeHuman decimetres
        return np.array((d[0], d[2], -d[1])) * 10.0

    def joints(self, hv):
        """{bone: (head, tail)} in MakeHuman coords for the morphed human."""
        return {b: (self._pos(self.bones[b]["head"], hv), self._pos(self.bones[b]["tail"], hv)) for b in self.order}


def to_blender(v):
    """MakeHuman (x, y up, z front, dm) -> Blender (x, -z, y) in metres."""
    v = np.asarray(v, np.float64)
    out = np.empty_like(v)
    out[..., 0] = v[..., 0] * 0.1
    out[..., 1] = -v[..., 2] * 0.1
    out[..., 2] = v[..., 1] * 0.1
    return out


# ------------------------------------------------------------------ BVH
class Bvh:
    """names, parents, offsets, and per-frame world rotations (3x3) plus root position."""

    def __init__(self, path):
        toks = open(path, errors="replace").read().split()
        i = 0
        self.names, self.parents, self.offsets, self.channels = [], [], [], []
        stack = []
        while toks[i] != "MOTION":
            t = toks[i]
            if t in ("ROOT", "JOINT"):
                self.names.append(toks[i + 1])
                self.parents.append(stack[-1] if stack else -1)
                self.offsets.append(None)
                self.channels.append([])
                stack.append(len(self.names) - 1)
                i += 2
            elif t == "End":
                # End Site { OFFSET x y z }
                stack.append(-2)
                i += 2
            elif t == "OFFSET":
                if stack[-1] >= 0:
                    self.offsets[stack[-1]] = (float(toks[i + 1]), float(toks[i + 2]), float(toks[i + 3]))
                i += 4
            elif t == "CHANNELS":
                n = int(toks[i + 1])
                self.channels[stack[-1]] = toks[i + 2:i + 2 + n]
                i += 2 + n
            elif t == "}":
                stack.pop()
                i += 1
            else:
                i += 1
        i += 1
        assert toks[i] == "Frames:"
        self.nframes = int(toks[i + 1])
        i += 2
        assert toks[i] == "Frame" and toks[i + 1] == "Time:"
        self.dt = float(toks[i + 2])
        i += 3
        nch = sum(len(c) for c in self.channels)
        data = np.array([float(x) for x in toks[i:i + nch * self.nframes]]).reshape(self.nframes, nch)
        self.data = data
        self.world = np.zeros((self.nframes, len(self.names), 3, 3))
        self.root_pos = np.zeros((self.nframes, 3))
        for f in range(self.nframes):
            k = 0
            for j, ch in enumerate(self.channels):
                R = np.eye(3)
                for c in ch:
                    val = data[f, k]
                    k += 1
                    if c.endswith("position"):
                        if j == 0:
                            self.root_pos[f]["XYZ".index(c[0])] = val
                    else:
                        R = R @ _axis_rot(c[0], math.radians(val))
                p = self.parents[j]
                self.world[f, j] = R if p < 0 else self.world[f, p] @ R


def _axis_rot(axis, a):
    c, s = math.cos(a), math.sin(a)
    if axis == "X":
        return np.array(((1, 0, 0), (0, c, -s), (0, s, c)))
    if axis == "Y":
        return np.array(((c, 0, s), (0, 1, 0), (-s, 0, c)))
    return np.array(((c, -s, 0), (s, c, 0), (0, 0, 1)))


def components(faces, nverts):
    """Connected components of a face list: array of component id per vertex."""
    parent = list(range(nverts))

    def find(a):
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a
    for f in faces:
        r = find(f[0])
        for v in f[1:]:
            q = find(v)
            if q != r:
                parent[q] = r
    return np.array([find(i) for i in range(nverts)])
