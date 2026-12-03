#!/usr/bin/env python3
"""Download CC0 photo-scanned materials into art_src/materials/<slot>/.

Sources (both CC0, no attribution needed, commercial use fine):
  Poly Haven  https://polyhaven.com/license   (API: api.polyhaven.com)
  ambientCG   https://docs.ambientcg.com/license/

Each slot gets color.jpg, normal.jpg (OpenGL), rough.jpg and source.json with
the asset id, page URL, licence, real size in metres and the mean luminance
(photo_mats uses it to recolour siding to each house's paint).

Run:
  python3 tools/fetch_materials.py list <slot>       # show the best candidates
  python3 tools/fetch_materials.py [slot ...]        # fetch (default: every slot)
  python3 tools/fetch_materials.py siding=ph:wood_planks_grey roof=acg:RoofingTiles006
Resolution: MAT_RES=1k (default) or 2k. Needs Pillow (pip install pillow).
"""
import io
import json
import os
import sys
import urllib.request
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.environ.get("PHOTO_MAT_ROOT", os.path.join(ROOT, "art_src", "materials"))
RES = os.environ.get("MAT_RES", "1k")
UA = {"User-Agent": "collapse-rpg-material-fetch/1.0"}

# slot -> (default pick, search words, fallback size in metres)
SLOTS = {
    "siding":   ("", ["siding", "weatherboard", "clapboard", "plank", "painted"], 2.0),
    "roof":     ("", ["shingle", "roof", "asphalt"], 2.0),
    "brick":    ("", ["brick", "red"], 2.0),
    "concrete": ("", ["concrete", "pavement", "cement"], 2.0),
    "asphalt":  ("", ["asphalt", "road", "tarmac"], 4.0),
    "wood":     ("", ["wood", "plank", "weathered", "fence"], 2.0),
    "rust":     ("", ["rust", "metal", "corrugated"], 2.0),
}


def get(url):
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=60) as r:
        return r.read()


def get_json(url):
    return json.loads(get(url))


# ------------------------------------------------------------------ Poly Haven
_PH = None


def ph_catalogue():
    global _PH
    if _PH is None:
        _PH = get_json("https://api.polyhaven.com/assets?t=textures")
    return _PH


def ph_rank(words):
    res = []
    for aid, a in ph_catalogue().items():
        hay = " ".join([aid, a.get("name", "")] + a.get("tags", []) + a.get("categories", [])).lower()
        score = sum(3 if w in aid else 1 for w in words if w in hay)
        if score:
            res.append((score, a.get("download_count", 0), "ph:" + aid, a.get("name", aid)))
    return sorted(res, reverse=True)


def ph_fetch(aid):
    a = ph_catalogue()[aid]
    files = get_json("https://api.polyhaven.com/files/" + aid)

    def pick(*keys):
        for k in keys:
            if k in files and RES in files[k] and "jpg" in files[k][RES]:
                return files[k][RES]["jpg"]["url"]
        raise KeyError("%s: none of %s at %s" % (aid, keys, RES))
    urls = {"color": pick("Diffuse", "diff"), "normal": pick("nor_gl", "Normal_GL"), "rough": pick("Rough", "rough")}
    dims = a.get("dimensions") or []
    size = (max(dims) / 1000.0) if dims else None
    return {k: get(u) for k, u in urls.items()}, {
        "source": "Poly Haven", "id": aid, "name": a.get("name", aid),
        "url": "https://polyhaven.com/a/" + aid, "licence": "CC0 1.0",
        "authors": list((a.get("authors") or {}).keys()), "size_m": size,
    }


# ------------------------------------------------------------------ ambientCG
def acg_rank(words):
    res = []
    for w in words:
        try:
            js = get_json("https://ambientcg.com/api/v2/full_json?type=Material&limit=30&sort=Popular&q=" + w)
        except Exception as e:  # noqa: BLE001 - search is best effort
            print("ambientCG search failed:", e)
            return res
        for a in js.get("foundAssets", []):
            res.append((1, a.get("downloadCount", 0), "acg:" + a["assetId"], a.get("displayName", a["assetId"])))
    seen, out = set(), []
    for r in sorted(res, reverse=True):
        if r[2] not in seen:
            seen.add(r[2]); out.append(r)
    return out


def acg_fetch(aid):
    js = get_json("https://ambientcg.com/api/v2/full_json?include=downloadData,dimensionsData&id=" + aid)
    a = js["foundAssets"][0]
    want = RES.upper() + "-JPG"
    link = None
    for cat in a["downloadFolders"]["default"]["downloadFiletypeCategories"].values():
        for dl in cat.get("downloads", []):
            if dl.get("attribute") == want:
                link = dl["downloadLink"]
    if not link:
        raise KeyError("%s has no %s download" % (aid, want))
    zf = zipfile.ZipFile(io.BytesIO(get(link)))
    names = zf.namelist()

    def member(tag):
        for n in names:
            if n.endswith("_%s.jpg" % tag):
                return zf.read(n)
        raise KeyError("%s: no %s map in %s" % (aid, tag, names))
    size = None
    for k in ("dimensionX", "dimensionY"):
        if a.get(k):
            size = max(size or 0, float(a[k]) / 100.0)   # centimetres
    return {"color": member("Color"), "normal": member("NormalGL"), "rough": member("Roughness")}, {
        "source": "ambientCG", "id": aid, "name": a.get("displayName", aid),
        "url": "https://ambientcg.com/view?id=" + aid, "licence": "CC0 1.0", "size_m": size,
    }


# ------------------------------------------------------------------ main
def candidates(slot):
    words = SLOTS[slot][1]
    out = []
    try:
        out += ph_rank(words)[:8]
    except Exception as e:  # noqa: BLE001
        print("Poly Haven search failed:", e)
    out += acg_rank(words[:2])[:8]
    return out


def save(slot, pick):
    from PIL import Image
    src, aid = pick.split(":", 1)
    maps, meta = (ph_fetch if src == "ph" else acg_fetch)(aid)
    d = os.path.join(OUT, slot)
    os.makedirs(d, exist_ok=True)
    for k, data in maps.items():
        im = Image.open(io.BytesIO(data))
        im = im.convert("RGB") if k != "rough" else im.convert("L")
        im.save(os.path.join(d, k + ".jpg"), quality=92)
    col = Image.open(os.path.join(d, "color.jpg")).convert("L").resize((64, 64))
    meta["mean_luma"] = round(sum(col.getdata()) / (64 * 64 * 255.0), 4)
    if not meta.get("size_m"):
        meta["size_m"] = SLOTS[slot][2]
    meta["slot"] = slot
    meta["resolution"] = RES
    with open(os.path.join(d, "source.json"), "w") as f:
        json.dump(meta, f, indent=1)
    print("%-9s <- %s %s (%s, %.2f m)" % (slot, meta["source"], meta["id"], meta["licence"], meta["size_m"]))


def main(argv):
    if argv[:1] == ["list"]:
        for slot in argv[1:] or list(SLOTS):
            print("== " + slot)
            for c in candidates(slot):
                print("   %-40s %s" % (c[2], c[3]))
        return
    picks = {}
    for a in argv:
        if "=" in a:
            s, p = a.split("=", 1); picks[s] = p
        else:
            picks[a] = ""
    if not picks:
        picks = {s: "" for s in SLOTS}
    for slot, pick in picks.items():
        pick = pick or SLOTS[slot][0]
        if not pick:
            c = candidates(slot)
            if not c:
                print("no candidate for", slot); continue
            pick = c[0][2]
        save(slot, pick)


if __name__ == "__main__":
    main(sys.argv[1:])
