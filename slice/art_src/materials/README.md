# Photo material sets

One folder per slot (siding, roof, brick, concrete, asphalt, wood, rust), each with
`color.jpg`, `normal.jpg` (OpenGL), `rough.jpg` and `source.json`.

- `python3 tools/fetch_materials.py list <slot>` shows CC0 candidates from Poly Haven and ambientCG;
  `python3 tools/fetch_materials.py <slot>=ph:<id>` or `=acg:<id>` fetches one.
- `python3 tools/photo_to_material.py <photo> <slot> --size <metres> [--ml]` makes a set from your own photo.
- `tools/photo_mats.py` turns a set into a Blender material and weathers it for tiers 0 to 3.
- `HOUSE_MATS=photo HOUSE_TIER=<t> python3 tools/render_houses.py` renders houses with them.

Licences: only CC0 sets (Poly Haven, ambientCG) or our own photos go in here. `source.json`
records the source, asset id and page URL for each set so the store-release credits list can be
built from these files. Do not add sets from sites with "free for personal use" or
attribution-required terms without checking with Prime.
