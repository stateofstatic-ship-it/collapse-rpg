"""Build MakeHuman characters as Blender meshes and pose them.

The skeleton is never handed to Blender: bones are plain numpy (rest joints
from mh.Rig, per-bone rotations in world axes), and every mesh is skinned here
with linear blend weights. That keeps poses exact and repeatable, and lets a
BVH pose drop straight in: MakeHuman's pose files rotate each joint about the
world axes of the rest pose, which is what `Human.L` stores.

Coordinates are Blender's (metres, +Z up); a character at rest faces -Y with
its left hand toward +X.
"""
import math
import os

import bpy
import numpy as np

import mh

_RIG = None


def rig():
    global _RIG
    if _RIG is None:
        _RIG = mh.Rig()
    return _RIG


def rot(axis, deg):
    return mh._axis_rot(axis.upper(), math.radians(deg))


def rot_about(u, deg):
    """Rotation by deg about unit vector u (Rodrigues)."""
    u = np.asarray(u, float)
    u = u / np.linalg.norm(u)
    a = math.radians(deg)
    K = np.array(((0, -u[2], u[1]), (u[2], 0, -u[0]), (-u[1], u[0], 0)))
    return np.eye(3) + math.sin(a) * K + (1 - math.cos(a)) * (K @ K)


def rot_between(a, b):
    """Smallest rotation taking direction a onto direction b."""
    a = np.asarray(a, float) / np.linalg.norm(a)
    b = np.asarray(b, float) / np.linalg.norm(b)
    c = float(np.dot(a, b))
    ax = np.cross(a, b)
    s = np.linalg.norm(ax)
    if s < 1e-9:
        return np.eye(3)
    return rot_about(ax / s, math.degrees(math.atan2(s, c)))


def quat(R):
    """3x3 -> (w, x, y, z)."""
    t = np.trace(R)
    if t > 0:
        s = math.sqrt(t + 1.0) * 2
        return np.array(((0.25 * s), (R[2, 1] - R[1, 2]) / s, (R[0, 2] - R[2, 0]) / s, (R[1, 0] - R[0, 1]) / s))
    i = int(np.argmax(np.diag(R)))
    j, k = (i + 1) % 3, (i + 2) % 3
    s = math.sqrt(max(1e-12, 1.0 + R[i, i] - R[j, j] - R[k, k])) * 2
    q = np.zeros(4)
    q[0] = (R[k, j] - R[j, k]) / s
    q[1 + i] = 0.25 * s
    q[1 + j] = (R[j, i] + R[i, j]) / s
    q[1 + k] = (R[k, i] + R[i, k]) / s
    return q


def unquat(q):
    w, x, y, z = q / np.linalg.norm(q)
    return np.array(((1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)),
                     (2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)),
                     (2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y))))


def slerp(Ra, Rb, t):
    qa, qb = quat(Ra), quat(Rb)
    d = float(np.dot(qa, qb))
    if d < 0:
        qb, d = -qb, -d
    if d > 0.9995:
        return unquat(qa + (qb - qa) * t)
    th = math.acos(d)
    return unquat((math.sin((1 - t) * th) * qa + math.sin(t * th) * qb) / math.sin(th))


_BVH = {}
CURL_SIGN = {"L": -1.0, "R": 1.0}
TWIST_SPAN = (0.08, 0.96)       # the part of a forearm, elbow to wrist, along which its turn is spread (see Human.skinned)


def bvh_locals(path, frame=0):
    """{bone: local rotation} for one frame of a BVH whose joints use the rig's bone names."""
    key = (path, frame)
    if key not in _BVH:
        b = mh.Bvh(path)
        out = {}
        for j, n in enumerate(b.names):
            p = b.parents[j]
            W = b.world[frame, j]
            out[n] = W if p < 0 else b.world[frame, p].T @ W
        _BVH[key] = out
    return _BVH[key]


class Part:
    def __init__(self, name, v0, w, faces, uvs, face_uvs, layer):
        self.name, self.v0, self.w, self.faces = name, v0, w, faces
        self.uvs, self.face_uvs, self.layer = uvs, face_uvs, layer
        self.slots = []            # materials
        self.face_slot = None      # per-face material index
        self.obj = None
        self.solid = 0.0           # solidify thickness (m), 0 = none
        self.subsurf = 0
        self.ground = True         # counts when finding the lowest point
        self.attrs = {}            # name -> per-vertex float (read by materials)

    def restrict(self, face_idx, face_slot=None):
        """Keep only these faces (and the vertices they use)."""
        faces = [self.faces[i] for i in face_idx]
        fuv = [self.face_uvs[i] for i in face_idx]
        used = np.array(sorted({v for f in faces for v in f}), np.int64)
        remap = np.full(len(self.v0), -1, np.int64)
        remap[used] = np.arange(len(used))
        self.faces = [tuple(int(remap[v]) for v in f) for f in faces]
        self.face_uvs = fuv
        self.v0 = self.v0[used]
        self.w = self.w[used]
        self.attrs = {k: np.asarray(v)[used] for k, v in self.attrs.items()}
        if face_slot is not None:
            self.face_slot = list(face_slot)
        return used

    def shell(self, name, keep=None, offset=0.012, layer=None):
        """A new part: this part's faces (those whose vertices all pass keep) pushed out
        along the normals. For a vest or cardigan over a shirt, a beard out of a jaw.

        keep: None, a boolean array per vertex, or keep(position, weights) -> bool.
        offset: metres, one number or one per vertex."""
        nrm = _vertex_normals(self.v0, self.faces)
        if keep is None:
            ok = np.ones(len(self.v0), bool)
        elif callable(keep):
            ok = np.array([bool(keep(self.v0[i], self.w[i])) for i in range(len(self.v0))])
        else:
            ok = np.asarray(keep, bool)
        idx = [i for i, f in enumerate(self.faces) if all(ok[v] for v in f)]
        off = np.asarray(offset, float)
        if off.ndim == 1:
            off = off[:, None]
        p = Part(name, self.v0 + nrm * off, self.w.copy(), list(self.faces), self.uvs, list(self.face_uvs),
                 layer or self.layer)
        p.attrs = {k: np.asarray(v).copy() for k, v in self.attrs.items()}
        p.restrict(idx)
        return p


class Human:
    """One character: morphed base mesh plus fitted clothes, skinned to a posable skeleton."""

    def __init__(self, macro=None, details=None, name="human"):
        r = rig()
        self.name = name
        self.hv, miss = mh.morph(macro, details)
        if miss:
            print("missing targets:", miss)
        j = r.joints(self.hv)
        self.h0 = mh.to_blender(np.array([j[b][0] for b in r.order]))
        self.t0 = mh.to_blender(np.array([j[b][1] for b in r.order]))
        self.par = np.array([r.index[r.bones[b]["parent"]] if r.bones[b].get("parent") else -1 for b in r.order])
        self.nb = len(r.order)
        self.L = np.tile(np.eye(3), (self.nb, 1, 1))     # local rotations (world axes of the rest pose)
        self.D = self.L.copy()                           # accumulated
        self.p = self.h0.copy()                          # posed joint heads
        self.root_shift = np.zeros(3)
        self.bone_scale = {}       # bone index -> uniform scale of that bone and its children (a bigger head)
        self._fa = None
        self.parts = {}
        self.deleted = set()
        self.props = []            # (object, bone index, rest matrix 4x4 relative to the bone head, layer)
        self.state = {}            # what a pose says about the things held, beyond where the bones are (a string drawn, a bolt gone)
        self.live = []             # fn(self), called once the props are placed: the parts of a held thing that move with state
        self.root = bpy.data.objects.new(name, None)
        bpy.context.collection.objects.link(self.root)
        self.rest_height = float(mh.to_blender(self.hv[self.body_verts()])[:, 2].max()
                                 - mh.to_blender(self.hv[self.body_verts()])[:, 2].min())

    # ---- geometry sources
    _BODY_VERTS = None

    @classmethod
    def body_verts(cls):
        if cls._BODY_VERTS is None:
            b = mh.base()
            cls._BODY_VERTS = np.array(sorted({v for fi in b.groups["body"] for v in b.faces[fi]}))
        return cls._BODY_VERTS

    def add_body(self, layer="body"):
        b = mh.base()
        dele = self.deleted
        faces, fuv = [], []
        for fi in b.groups["body"]:
            f = b.faces[fi]
            if dele and any(v in dele for v in f):
                continue
            faces.append(f)
            fuv.append(b.face_uvs[fi])
        used = np.array(sorted({v for f in faces for v in f}))
        remap = {int(v): i for i, v in enumerate(used)}
        faces = [tuple(remap[v] for v in f) for f in faces]
        p = Part("body", mh.to_blender(self.hv[used]), rig().weights[used].astype(np.float64), faces, b.uvs, fuv, layer)
        p.base_index = used
        self.parts["body"] = p
        return p

    def helper_part(self, group, name, layer, keep=None, inflate=0.0):
        """A garment cut from one of the base mesh's helper shells (tights, skirt).

        keep(vertex position in Blender metres, base vertex index) -> bool selects faces
        whose every vertex passes; inflate pushes the shell out along its normals.
        """
        b = mh.base()
        vb = mh.to_blender(self.hv)
        faces, fuv = [], []
        for fi in b.groups[group]:
            f = b.faces[fi]
            if keep is None or all(keep(vb[v], v) for v in f):
                faces.append(f)
                fuv.append(b.face_uvs[fi])
        used = np.array(sorted({v for f in faces for v in f}))
        remap = {int(v): i for i, v in enumerate(used)}
        faces = [tuple(remap[v] for v in f) for f in faces]
        v0 = vb[used].copy()
        if inflate:
            v0 += _vertex_normals(v0, faces) * inflate
        p = Part(name, v0, rig().weights[used].astype(np.float64), faces, b.uvs, fuv, layer)
        p.base_index = used
        self.parts[name] = p
        return p

    def wear(self, path, name=None, layer="outfit", hide_body=True, inflate=0.0):
        """Fit an .mhclo item (clothes, hair, eyes, brows...) and skin it from the body's weights."""
        c = mh.Mhclo(path)
        v = mh.to_blender(c.fit(self.hv))
        w = c.skin(rig().weights, self.nb).astype(np.float64)
        if inflate:
            v = v + _vertex_normals(v, c.obj.faces) * inflate
        p = Part(name or os.path.basename(path)[:-6], v, w, list(c.obj.faces), c.obj.uvs, list(c.obj.face_uvs), layer)
        p.mhclo = c
        if hide_body:
            self.deleted |= c.delete
        self.parts[p.name] = p
        return p

    # ---- pose
    def reset_pose(self):
        self.L[:] = np.eye(3)
        self.root_shift[:] = 0

    def set_locals(self, locals_, weight=1.0):
        """Blend a {bone: local rotation} pose in (weight 1 replaces)."""
        ix = rig().index
        for n, R in locals_.items():
            if n in ix:
                i = ix[n]
                self.L[i] = R if weight >= 1.0 else slerp(self.L[i], R, weight)

    def turn(self, bone, R, pre=False):
        """Add a rotation to a bone: after its pose (in the parent's frame) or before (pre)."""
        i = rig().index[bone]
        self.L[i] = self.L[i] @ R if pre else R @ self.L[i]

    def get_pose(self):
        return self.L.copy()

    def set_pose(self, L):
        self.L[:] = L

    @staticmethod
    def blend(La, Lb, t):
        out = La.copy()
        for i in range(len(La)):
            if not np.allclose(La[i], Lb[i], atol=1e-7):
                out[i] = slerp(La[i], Lb[i], t)
        return out

    def set_world(self, world):
        """Give some bones an absolute rotation {bone: 3x3}; the rest keep their local pose."""
        ix = rig().index
        W = {ix[n]: R for n, R in world.items() if n in ix}
        for i in range(self.nb):
            p = self.par[i]
            Dp = np.eye(3) if p < 0 else self.D[p]
            if i in W:
                self.D[i] = W[i]
                self.L[i] = Dp.T @ W[i]
            else:
                self.D[i] = Dp @ self.L[i]

    def lean(self, pitch=0.0, roll=0.0, yaw=0.0, bones=("spine05", "spine04", "spine03", "spine02", "spine01")):
        """Bend the spine: pitch forward (+), roll toward the left hand (+), yaw to the left (+), in degrees."""
        n = len(bones)
        R = rot("z", yaw / n) @ rot("y", roll / n) @ rot("x", pitch / n)
        for b in bones:
            self.turn(b, R, pre=True)

    def look(self, yaw=0.0, pitch=0.0, tilt=0.0):
        """Turn the head: yaw left (+), pitch down (+), tilt toward the left shoulder (+)."""
        share = (("neck01", 0.15), ("neck02", 0.15), ("neck03", 0.2), ("head", 0.5))
        for b, k in share:
            self.turn(b, rot("z", yaw * k) @ rot("y", tilt * k) @ rot("x", pitch * k), pre=True)

    def _arm(self, side):
        ix = rig().index
        return [ix[n + "." + side] for n in ("shoulder01", "upperarm01", "upperarm02", "lowerarm01", "lowerarm02", "wrist")]

    def arm_ik(self, side, target, pole=(0.0, 0.5, -1.0), hand=None):
        """Put the wrist of arm side ('L'/'R') at target (character space, metres).

        pole is where the elbow leans (default: down and a little back). hand is an extra
        rotation of the hand relative to the forearm (rest axes)."""
        self.solve()
        sh, ua1, ua2, la1, la2, wr = self._arm(side)
        r1 = self.h0[la1] - self.h0[ua1]
        r2 = self.h0[wr] - self.h0[la1]
        l1, l2 = np.linalg.norm(r1), np.linalg.norm(r2)
        r1, r2 = r1 / l1, r2 / l2
        n0 = np.cross(r1, r2)
        n0 /= np.linalg.norm(n0)
        S = self.p[ua1]
        d = np.asarray(target, float) - S
        dist = float(np.clip(np.linalg.norm(d), abs(l1 - l2) + 1e-4, l1 + l2 - 1e-4))
        dh = d / np.linalg.norm(d)
        a = (l1 * l1 - l2 * l2 + dist * dist) / (2 * dist)
        hgt = math.sqrt(max(0.0, l1 * l1 - a * a))
        pl = np.asarray(pole, float)
        pl = pl - dh * np.dot(pl, dh)
        if np.linalg.norm(pl) < 1e-6:
            pl = np.array((0.0, 1.0, 0.0)) - dh * dh[1]
        pl /= np.linalg.norm(pl)
        E = S + dh * a + pl * hgt
        T = S + dh * dist
        u1 = (E - S) / l1
        u2 = (T - E) / l2
        n1 = np.cross(u1, u2)
        if np.linalg.norm(n1) < 1e-6:
            n1 = np.cross(u1, pl)
        n1 /= np.linalg.norm(n1)

        def frame(u, n):
            return np.stack((u, np.cross(n, u), n), axis=1)
        Dup = frame(u1, n1) @ frame(r1, n0).T
        Dfo = frame(u2, n1) @ frame(r2, n0).T
        self.L[ua1] = self.D[sh].T @ Dup
        self.L[ua2] = np.eye(3)
        self.L[la1] = Dup.T @ Dfo
        self.L[la2] = np.eye(3)
        self.L[wr] = np.eye(3) if hand is None else hand
        self.solve()

    def leg_ik(self, side, target, pole=(0.0, -1.0, 0.0), foot=None):
        """Put the ankle of leg side ('L'/'R') at target (character space, metres).

        pole is where the knee leans (default: forward). foot is the foot's rotation in
        character space; left out, the foot keeps the one it has now (flat stays flat)."""
        self.solve()
        ix = rig().index
        ul1, ul2, ll1, ll2, ft = [ix[n + "." + side] for n in ("upperleg01", "upperleg02", "lowerleg01", "lowerleg02", "foot")]
        keep = self.D[ft].copy() if foot is None else np.asarray(foot, float)
        r1 = self.h0[ll1] - self.h0[ul1]
        r2 = self.h0[ft] - self.h0[ll1]
        l1, l2 = np.linalg.norm(r1), np.linalg.norm(r2)
        r1, r2 = r1 / l1, r2 / l2
        X = np.array((1.0, 0.0, 0.0))        # the knee's hinge in the rest pose
        S = self.p[ul1]
        d = np.asarray(target, float) - S
        dist = float(np.clip(np.linalg.norm(d), abs(l1 - l2) + 1e-4, l1 + l2 - 1e-4))
        dh = d / np.linalg.norm(d)
        a = (l1 * l1 - l2 * l2 + dist * dist) / (2 * dist)
        hgt = math.sqrt(max(0.0, l1 * l1 - a * a))
        pl = np.asarray(pole, float)
        pl = pl - dh * np.dot(pl, dh)
        pl /= np.linalg.norm(pl)
        E = S + dh * a + pl * hgt
        u1 = (E - S) / l1
        u2 = (S + dh * dist - E) / l2
        n1 = np.cross(u1, u2)
        if np.linalg.norm(n1) < 1e-4:
            n1 = np.cross(pl, u1)
        n1 /= np.linalg.norm(n1)

        def frame(u, n):
            n = n - u * np.dot(n, u)
            n = n / np.linalg.norm(n)
            return np.stack((u, np.cross(n, u), n), axis=1)
        D1 = frame(u1, n1) @ frame(r1, X).T
        D2 = frame(u2, n1) @ frame(r2, X).T
        self.L[ul1] = self.D[self.par[ul1]].T @ D1
        self.L[ul2] = np.eye(3)
        self.L[ll1] = D1.T @ D2
        self.L[ll2] = np.eye(3)
        self.L[ft] = D2.T @ keep
        self.solve()

    def nudge_wrist(self, side, target):
        """Move a wrist to target by the least change: the elbow opens or closes for the new
        reach and the upper arm swings over. Twists, the hand and the fingers keep their pose."""
        self.solve()
        sh, ua1, ua2, la1, la2, wr = self._arm(side)
        S, E, Wp = self.p[ua1], self.p[la1], self.p[wr]
        l1, l2 = np.linalg.norm(E - S), np.linalg.norm(Wp - E)
        d = np.asarray(target, float) - S
        dist = float(np.clip(np.linalg.norm(d), abs(l1 - l2) + 1e-4, l1 + l2 - 1e-4))
        n = np.cross(E - S, Wp - E)
        if np.linalg.norm(n) > 1e-6:
            n /= np.linalg.norm(n)
            ang = lambda dd: math.acos(float(np.clip((l1 * l1 + l2 * l2 - dd * dd) / (2 * l1 * l2), -1, 1)))
            delta = math.degrees(ang(dist) - ang(float(np.linalg.norm(Wp - S))))
            # opening the elbow (a larger inside angle) turns the forearm against the fold
            self.L[la1] = self.D[self.par[la1]].T @ rot_about(n, -delta) @ self.D[la1]
            self.solve()
        Wp = self.p[wr]
        R = rot_between(Wp - S, d)
        self.L[ua1] = self.D[self.par[ua1]].T @ R @ self.D[ua1]
        self.solve()

    def hand_to(self, side, axis=None, palm=None, fingers=None, twist=0.75, bend=52.0, lead=None):
        """Turn a hand in the pose solved now (character space directions; give one or two).

        axis is where the thumb side of the fist points (the way a handle, a mug or a blade
        held in it runs), palm where the palm faces, fingers where the knuckles point; the
        first one given (in that order, or the one `lead` names) is met exactly, unless the
        wrist would have to bend more than `bend` degrees. The roll about the forearm goes to
        the forearm (`twist` of it to its twist bone, as a real forearm turns), the bend to
        the wrist."""
        self.solve()
        ix = rig().index
        wr, la1, la2 = ix["wrist." + side], ix["lowerarm01." + side], ix["lowerarm02." + side]
        _c, along, across, nrm = self.hand_axes(side)
        rest = {"axis": across, "palm": nrm, "fingers": along}
        want = [(k, np.asarray(v, float) / np.linalg.norm(v)) for k, v in (("axis", axis), ("palm", palm), ("fingers", fingers))
                if v is not None]
        want.sort(key=lambda kv: kv[0] != lead)
        (k1, w1) = want[0]
        if len(want) == 1:
            Dn = rot_between(self.D[wr] @ rest[k1], w1) @ self.D[wr]
        else:
            (k2, w2) = want[1]

            def frame(a, b):
                b = b - a * np.dot(a, b)
                b = b / np.linalg.norm(b)
                return np.stack((a, b, np.cross(a, b)), axis=1)
            Dn = frame(w1, w2) @ frame(rest[k1], rest[k2]).T
        u = self.p[wr] - self.p[la1]
        u /= np.linalg.norm(u)
        # a wrist only bends so far: past that the hand gives, not the joint
        f = Dn @ along
        over = math.degrees(math.acos(float(np.clip(np.dot(f, u), -1, 1)))) - bend
        if over > 0.0:
            ax = np.cross(f, u)
            Dn = rot_about(ax / np.linalg.norm(ax), over) @ Dn
        q = quat(Dn @ self.D[wr].T)
        tw = np.array((q[0], *(u * np.dot(q[1:], u))))
        if np.linalg.norm(tw) > 1e-6 and twist > 0.0:
            ang = 2.0 * math.degrees(math.atan2(float(np.dot(q[1:], u)), float(q[0])))
            ang = (ang + 180.0) % 360.0 - 180.0
            Tw = rot_about(u, ang * twist)
            self.L[la2] = self.D[self.par[la2]].T @ Tw @ self.D[la2]
            self.solve()
        self.L[wr] = self.D[self.par[wr]].T @ Dn
        self.solve()

    def wrist_bend(self, side):
        """Degrees the hand is bent away from the line of the forearm (to catch a broken-looking wrist)."""
        ix = rig().index
        wr, la1 = ix["wrist." + side], ix["lowerarm01." + side]
        _c, along, _a, _n = self.hand_axes(side)
        u = self.p[wr] - self.p[la1]
        u0 = self.h0[wr] - self.h0[la1]
        a0 = math.degrees(math.acos(float(np.clip(np.dot(along, u0 / np.linalg.norm(u0)), -1, 1))))
        a = math.degrees(math.acos(float(np.clip(np.dot(self.D[wr] @ along, u / np.linalg.norm(u)), -1, 1))))
        return a - a0

    def hand_axes(self, side):
        """Rest-pose hand frame: (palm centre, along the fingers, across the knuckles, palm normal)."""
        ix = rig().index
        wr = self.h0[ix["wrist." + side]]
        k2 = self.h0[ix["finger2-1." + side]]
        k5 = self.h0[ix["finger5-1." + side]]
        k3 = self.h0[ix["finger3-1." + side]]
        along = k3 - wr
        along /= np.linalg.norm(along)
        across = k2 - k5
        across -= along * np.dot(across, along)
        across /= np.linalg.norm(across)
        nrm = np.cross(along, across) * (1.0 if side == "L" else -1.0)
        return (wr + k3) / 2, along, across, nrm

    def curl(self, side, amount=45.0, fingers=(2, 3, 4, 5), thumb=None, spread=(1.0, 1.0, 0.9)):
        """Curl the fingers toward the palm by amount degrees per joint (thumb: its own amount)."""
        _c, along, across, nrm = self.hand_axes(side)
        for f in fingers:
            for k, sp in zip((1, 2, 3), spread):
                self.turn("finger%d-%d.%s" % (f, k, side), rot_about(across, CURL_SIGN[side] * amount * sp), pre=True)
        if thumb is not None:
            for k in (2, 3):
                self.turn("finger1-%d.%s" % (k, side), rot_about(along, CURL_SIGN[side] * thumb * -1.0), pre=True)

    def solve(self):
        for i in range(self.nb):           # rig().order has parents first
            p = self.par[i]
            if p < 0:
                self.D[i] = self.L[i]
                self.p[i] = self.h0[i] + self.root_shift
            else:
                self.D[i] = self.D[p] @ self.L[i]
                self.p[i] = self.p[p] + self.D[p] @ (self.h0[i] - self.h0[p])
            if i in self.bone_scale:
                self.D[i] = self.D[i] * self.bone_scale[i]
        self.T = self.p - np.einsum("bij,bj->bi", self.D, self.h0)

    def skinned(self, part, idx=None):
        """Where a part's vertices (all, or those in idx) are in the pose solved now.

        Each vertex follows its bones by weight, except along a forearm. A forearm turns
        about its own length (the palm up, the palm down) at its twist bone, and weights
        that mix a turned bone with an unturned one pull the skin in toward the axis: at
        130 degrees a sleeve is left 40% as wide. So what the forearm bone and its twist
        bone give a vertex is replaced by the twist bone's turn taken as far as the vertex
        lies along the forearm: none at the elbow, all of it at the wrist, every section
        between as wide as it was."""
        w, v0 = (part.w, part.v0) if idx is None else (part.w[idx], part.v0[idx])
        A = np.einsum("vb,bij->vij", w, self.D)
        out = np.einsum("vij,vj->vi", A, v0) + w @ self.T
        for i1, i2, iw in self._forearms():
            q = quat(self.L[i2])
            sn = float(np.linalg.norm(q[1:]))
            ang = 2.0 * math.atan2(sn, float(q[0]))
            if ang > math.pi:
                ang -= 2.0 * math.pi
            if sn < 1e-9 or abs(ang) < 1e-4:
                continue
            m = np.nonzero(w[:, i1] + w[:, i2] > 1e-6)[0]
            if not len(m):
                continue
            ax = q[1:] / sn
            h1, h2 = self.h0[i1], self.h0[i2]
            a = self.h0[iw] - h1
            ln = float(np.linalg.norm(a))
            v = v0[m]
            s = np.clip(((v - h1) @ (a / ln) / ln - TWIST_SPAN[0]) / (TWIST_SPAN[1] - TWIST_SPAN[0]), 0.0, 1.0)
            w1, w2 = w[m, i1][:, None], w[m, i2][:, None]
            D1, D2 = self.D[i1], self.D[i2]
            th = (ang * s)[:, None]
            rel = v - h2
            turned = rel * np.cos(th) + np.cross(ax, rel) * np.sin(th) + np.outer((rel @ ax), ax) * (1.0 - np.cos(th))
            P = self.p[i1] + ((h2 - h1) + turned) @ D1.T
            out[m] += (w1 + w2) * P - w1 * (v @ D1.T + self.T[i1]) - w2 * (v @ D2.T + self.T[i2])
        return out

    def _forearms(self):
        """(forearm bone, its twist bone, wrist) of each arm, where neither is scaled."""
        if self._fa is None:
            ix = rig().index
            self._fa = [tuple(ix[n + "." + s] for n in ("lowerarm01", "lowerarm02", "wrist")) for s in "LR"]
        return [f for f in self._fa if f[0] not in self.bone_scale and f[1] not in self.bone_scale]

    def bone_point(self, bone, frac=0.0, offset=(0, 0, 0)):
        """World-of-character point on a posed bone: head + frac * (tail - head) + rotated offset."""
        i = rig().index[bone]
        return self.p[i] + self.D[i] @ ((self.t0[i] - self.h0[i]) * frac + np.asarray(offset, float))

    def apply(self, ground=True):
        """Solve the pose, move every mesh, and stand the figure on z = 0."""
        self.solve()
        pos = {n: self.skinned(p) for n, p in self.parts.items()}
        if ground:
            lo = min(float(v[:, 2].min()) for n, v in pos.items() if self.parts[n].ground)
            self.root_shift[2] -= lo
            for v in pos.values():
                v[:, 2] -= lo
            self.p[:, 2] -= lo
            self.T[:, 2] -= lo
        for n, p in self.parts.items():
            if p.obj is not None:
                p.obj.data.vertices.foreach_set("co", pos[n].astype(np.float32).ravel())
                p.obj.data.update()
        for obj, bi, rest, _layer in self.props:
            M = np.eye(4)
            M[:3, :3] = self.D[bi]
            M[:3, 3] = self.p[bi]
            from mathutils import Matrix
            obj.matrix_local = Matrix((M @ rest).tolist())
        for fn in self.live:
            fn(self)
        self.pos = pos
        return pos

    # ---- Blender objects
    def build(self):
        if "body" not in self.parts:
            self.add_body()
        for p in self.parts.values():
            if p.obj is None:
                p.obj = _mesh_object(self.name + "_" + p.name, p, self.root)
        return self

    def to_rest(self, bone, point):
        """Where a point of the current (solved) pose sits in the rest pose, following a bone."""
        i = rig().index[bone]
        return self.h0[i] + self.D[i].T @ (np.asarray(point, float) - self.p[i])

    def attach_posed(self, obj, bone, layer="outfit"):
        """Parent a rigid prop authored in character space for the pose solved right now."""
        bi = rig().index[bone]
        obj.parent = self.root
        M = np.array(obj.matrix_local)
        B = np.eye(4)
        B[:3, :3] = self.D[bi]
        B[:3, 3] = self.p[bi]
        self.props.append((obj, bi, np.linalg.inv(B) @ M, layer))

    def relax(self, side, fingers=(1, 2, 3, 4, 5)):
        """Put a hand's fingers back in their rest shape."""
        ix = rig().index
        for f in fingers:
            for k in (1, 2, 3):
                self.L[ix["finger%d-%d.%s" % (f, k, side)]] = np.eye(3)

    def J(self, bone):
        return self.p[rig().index[bone]].copy()

    def attach(self, obj, bone, layer="outfit"):
        """Parent a rigid prop (authored in character space at the rest pose) to a bone."""
        bi = rig().index[bone]
        obj.parent = self.root
        M = np.array(obj.matrix_local)
        rest = np.eye(4)
        rest[:3, 3] = -self.h0[bi]
        self.props.append((obj, bi, rest @ M, layer))

    def layer_objects(self):
        out = {}
        for p in self.parts.values():
            out.setdefault(p.layer, []).append(p.obj)
        for obj, _bi, _rest, layer in self.props:
            out.setdefault(layer, []).append(obj)
        return out

    def remove(self):
        for p in self.parts.values():
            if p.obj is not None:
                me = p.obj.data
                bpy.data.objects.remove(p.obj, do_unlink=True)
                bpy.data.meshes.remove(me)
        for obj, _bi, _rest, _layer in self.props:
            me = obj.data
            bpy.data.objects.remove(obj, do_unlink=True)
            if me is not None and me.users == 0:
                bpy.data.meshes.remove(me)
        bpy.data.objects.remove(self.root, do_unlink=True)


def _vertex_normals(v, faces):
    n = np.zeros_like(v)
    for f in faces:
        a, b, c = v[f[0]], v[f[1]], v[f[2]]
        fn = np.cross(b - a, c - a)
        for i in f:
            n[i] += fn
    ln = np.linalg.norm(n, axis=1, keepdims=True)
    ln[ln == 0] = 1
    return n / ln


def _mesh_object(name, part, parent):
    me = bpy.data.meshes.new(name)
    me.from_pydata(part.v0.tolist(), [], [list(f) for f in part.faces])
    if len(part.uvs):
        uvl = me.uv_layers.new(name="UVMap")
        flat = []
        for ft in part.face_uvs:
            for t in ft:
                flat.extend(part.uvs[t] if t >= 0 else (0.0, 0.0))
        uvl.data.foreach_set("uv", flat)
    for m in part.slots:
        me.materials.append(m)
    if part.face_slot is not None:
        me.polygons.foreach_set("material_index", np.asarray(part.face_slot, np.int32))
    me.polygons.foreach_set("use_smooth", [True] * len(me.polygons))
    at = me.attributes.new("rest", "FLOAT_VECTOR", "POINT")
    at.data.foreach_set("vector", np.asarray(part.v0, np.float32).ravel())
    for an, vals in part.attrs.items():
        a2 = me.attributes.new(an, "FLOAT", "POINT")
        a2.data.foreach_set("value", np.asarray(vals, np.float32))
    me.update()
    ob = bpy.data.objects.new(name, me)
    bpy.context.collection.objects.link(ob)
    ob.parent = parent
    if part.solid:
        md = ob.modifiers.new("solid", "SOLIDIFY")
        md.thickness = part.solid
        md.offset = 1.0
    if part.subsurf:
        md = ob.modifiers.new("sub", "SUBSURF")
        md.levels = md.render_levels = part.subsurf
    return ob


def split_components(part):
    """Connected pieces of a part: list of dicts (faces, verts, n, lo, hi, centre), biggest first."""
    comp = mh.components(part.faces, len(part.v0))
    out = {}
    for fi, f in enumerate(part.faces):
        out.setdefault(int(comp[f[0]]), []).append(fi)
    res = []
    for cid, fl in out.items():
        vs = np.array(sorted({v for fi in fl for v in part.faces[fi]}))
        pts = part.v0[vs]
        res.append(dict(faces=fl, verts=vs, n=len(vs), lo=pts.min(axis=0), hi=pts.max(axis=0), centre=pts.mean(axis=0)))
    res.sort(key=lambda d: -d["n"])
    return res
