class_name Person
extends Node2D
## One character, drawn from the sheets tools/render_people.py writes to
## assets/people. people.json says, per look, which layers it has (the family
## is body + outfit + item so skin can be tinted) and where its animations
## live: "idle" is the standing pose followed by a gesture (pose A to pose B),
## "walk" is one walk cycle, and a fighter has "strike" in place of a gesture: the
## frames of one attack, played once, with "hit" the frame the blow lands on.
## Rows are the 8 facings: 0 = screen right, then clockwise, so 2 looks at the
## viewer. Sheets are drawn at half size. The ground shadow is its own sheet
## (already half size), drawn first.
##
## A sheet is an atlas: its frames are cut to what is drawn in them and packed close
## (atlas.json: six numbers a frame, row by row: where it is in the sheet, then where its
## corner was in the frame's own cell). A sheet atlas.json does not list is a plain grid.
##
## The hero can be armed (arm): "arms" lists, per weapon, a "carry" sheet drawn in
## place of some layers while standing and walking (a handgun or a bar is one more
## item layer over the same body; a rifle takes both hands, so it replaces all of
## them) and the "strike" that weapon attacks with.

const FPS := 11.0
const STRIKE_FRAME := 0.075  ## seconds a strike frame shows; the wind-up and the blow are held longer
const STRIKE_WINDUP := 2.4
const STRIKE_HOLD := 2.4
const STRIKE_AIM := 3.0      ## a shot holds the frame before it: the sights settle
const FALLBACK := "driver"
const DEFAULT_TONE := [Color(0.3, 0.18, 0.11), Color(0.82, 0.62, 0.46)]

static var _index: Dictionary = {}
static var _atlas: Dictionary = {}
static var _atlas_read := false

var look := ""
var info: Dictionary = {}
var facing := 2
var fidgets := true          ## play the gesture now and then while standing
var walking := false: set = set_walking

var _sprites: Array = []
var _places: Array = []      # per sprite: its sheet's frame places (atlas.json), empty for a grid sheet
var _feet: Array = []        # per sprite: the foot point in its sheet's cells
var _shadow: Sprite2D
var _arm: Dictionary = {}    # the weapon in hand: its "carry" and "strike" sheets (see arm)
var _anim := ""
var _col := 0
var _wait := 0.0             # seconds until the next idle gesture
var _queue: Array = []       # frames still to show, each [animation, column, seconds]
var _step := 0.0
var _walk_t := 0.0


static func index() -> Dictionary:
	if _index.is_empty():
		var f := FileAccess.open("res://assets/people/people.json", FileAccess.READ)
		if f != null:
			var d: Variant = JSON.parse_string(f.get_as_text())
			if d is Dictionary:
				_index = d
	return _index


## Where each frame of a sheet is (by file name, without .png), or nothing for a grid sheet.
static func places(sheet: String) -> Array:
	if not _atlas_read:
		_atlas_read = true
		var f := FileAccess.open("res://assets/people/atlas.json", FileAccess.READ)
		if f != null:
			var d: Variant = JSON.parse_string(f.get_as_text())
			if d is Dictionary:
				_atlas = d
	return _atlas.get(sheet, [])


static func make(look_name: String, face: int = 2, tone: Array = []) -> Person:
	var p := Person.new()
	p.setup(look_name, face, tone)
	return p


## The hero's look follows the gender picked on the family screen.
static func hero_look(member: Dictionary) -> String:
	return {"she": "hero_f", "he": "hero_m"}.get(String(member.get("pronoun_key", "they")), "hero_n")


## Who has a face for the dialogue box (speaker as written in the content files).
const FACES := {"Ruth Pellow": "ruth", "Arlo Dunmore": "arlo", "Teo Lisk": "teo", "Inez Varga": "inez",
	"Hank Achterberg": "hank", "Dell Ranta": "dell", "Hollis": "hollis", "Rafael Ochoa": "driver",
	"{partner.name}": "partner", "{teen.name}": "teen", "{child.name}": "child", "{elder.name}": "elder"}


## A head-and-shoulders picture of the speaker for the dialogue box, or null if this
## speaker has none (a place, a date, a voice on the radio).
static func portrait(speaker: String, members: Dictionary, size: Vector2) -> Control:
	var key := speaker.split(",")[0].strip_edges()
	if not FACES.has(key):
		return null
	var who: String = FACES[key]
	return face_of(who, Heritage.tone(int(members.get(who, {}).get("heritage", 8))), size)


## The face of a family member as they are set up now (the hero's follows their gender).
static func member_face(role: String, member: Dictionary, size: Vector2) -> Control:
	return face_of(hero_look(member) if role == "hero" else role, Heritage.tone(int(member.get("heritage", 8))), size)


## The rendered face of a look. Family faces are layered and tinted like their sprites.
static func face_of(who: String, tone: Array, size: Vector2) -> Control:
	var layered: bool = index().get(who, {}).get("layers", [""]).size() > 1
	var box := Control.new()
	box.custom_minimum_size = size
	for suffix in (["_body", "_outfit"] if layered else [""]):
		var path := "res://assets/people/face_%s%s.png" % [who, suffix]
		if not ResourceLoader.exists(path):
			box.free()
			return null
		var tr := TextureRect.new()
		tr.texture = load(path)
		tr.expand_mode = TextureRect.EXPAND_IGNORE_SIZE
		tr.stretch_mode = TextureRect.STRETCH_KEEP_ASPECT_CENTERED
		tr.set_anchors_preset(Control.PRESET_FULL_RECT)
		tr.mouse_filter = Control.MOUSE_FILTER_IGNORE
		if suffix == "_body":
			tr.material = Gfx.skin_material(tone[0], tone[1])
		box.add_child(tr)
	return box


## A face on its card: a darker paper ground and a thin border, so shoulders that run off
## the picture's edge read as a portrait's crop.
static func framed(face: Control) -> PanelContainer:
	var card := PanelContainer.new()
	var sb := StyleBoxFlat.new()
	sb.bg_color = Color(0.78, 0.74, 0.65)
	sb.border_color = Color(0.42, 0.34, 0.24)
	sb.set_border_width_all(maxi(1, UI.dp(1.5)))
	sb.set_corner_radius_all(UI.dp(4))
	sb.set_content_margin_all(maxi(1, UI.dp(1.5)))
	card.add_theme_stylebox_override("panel", sb)
	card.clip_contents = true
	card.size_flags_vertical = Control.SIZE_SHRINK_BEGIN
	card.mouse_filter = Control.MOUSE_FILTER_IGNORE
	card.add_child(face)
	return card


func setup(look_name: String, face: int = 2, tone: Array = []) -> void:
	look = look_name
	if not index().has(look):
		push_warning("no people sheet for look '%s'" % look)
		look = FALLBACK
	info = index().get(look, {})
	_shadow = Sprite2D.new()
	_shadow.texture_filter = CanvasItem.TEXTURE_FILTER_LINEAR_WITH_MIPMAPS
	add_child(_shadow)
	for suffix in info.get("layers", []):
		var sp := Sprite2D.new()
		sp.scale = Vector2(0.5, 0.5)
		sp.texture_filter = CanvasItem.TEXTURE_FILTER_LINEAR_WITH_MIPMAPS
		if suffix == "_body":
			var t: Array = tone if tone.size() == 2 else DEFAULT_TONE
			sp.material = Gfx.skin_material(t[0], t[1])
		add_child(sp)
		_sprites.append(sp)
		_places.append([])
		_feet.append(Vector2.ZERO)
	facing = posmod(face, 8)
	fidgets = _count("idle") > 1
	_wait = randf_range(1.5, 7.0)
	_use("idle")
	_show(0)


## Where an animation's frames are: the weapon's own attack if one is in hand.
func _a(anim: String) -> Dictionary:
	if anim == "strike" and _arm.has("strike"):
		return _arm["strike"]
	return info.get(anim, {})


func _count(anim: String) -> int:
	return int(_a(anim).get("n", 0))


func has_walk() -> bool:
	return info.has("walk")


## Put a weapon in this person's hands ("" for none). Standing and walking then show it
## carried, and strike() attacks with it. A look with no sheets for that weapon (everyone
## but the hero, so far) stays as it is.
func arm(weapon: String) -> void:
	var a: Dictionary = info.get("arms", {}).get(weapon, {})
	if a == _arm:
		return
	var before := _sheets_in_use()
	_arm = a
	var was := _anim
	_anim = ""
	_queue.clear()
	_use("idle" if was == "strike" or was == "" else was)
	_show(_col if was != "strike" else 0)
	# The sheets only the weapon put down drew from are let go: someone who tries every weapon
	# on the rack would otherwise leave all of their sheets in memory.
	var now := _sheets_in_use()
	for k in before:
		if not now.has(k):
			Gfx.forget(k)


## The sheets this person draws from with what is in hand now, as Gfx.canvas_tex names them.
func _sheets_in_use() -> Dictionary:
	var out := {}
	for anim in ["idle", "walk", "strike"]:
		if _a(anim).is_empty():
			continue
		for suffix in info.get("layers", []):
			out["people/%s%s%s" % [look, suffix, _sheet(anim, suffix)["file"]]] = true
	return out


## The sheet a layer is drawn from in this animation: the carried weapon's, for the layers it
## replaces. An attack can be drawn the same way: a weapon held and fired exactly as another
## ("over": a .22 pistol as the 9 mm) has only its own layers, over that weapon's figure.
func _sheet(anim: String, layer: String) -> Dictionary:
	var c: Dictionary = _arm.get("carry", {})
	if anim != "strike" and not c.is_empty() and layer in c.get("layers", []):
		return c
	var st: Dictionary = _arm.get("strike", {})
	if anim == "strike" and st.has("over") and not (layer in st.get("layers", [])):
		return info.get("arms", {}).get(st["over"], {}).get("strike", st)
	return _a(anim)


func _use(anim: String) -> void:
	if _anim == anim or _a(anim).is_empty():
		return
	_anim = anim
	var a: Dictionary = _a(anim)
	var layers: Array = info["layers"]
	for i in _sprites.size():
		var sp: Sprite2D = _sprites[i]
		var sh: Dictionary = _sheet(anim, layers[i])
		var sheet := "%s%s%s" % [look, layers[i], sh["file"]]
		sp.texture = Gfx.canvas_tex("people/" + sheet)
		_places[i] = places(sheet)
		_feet[i] = Vector2(sh["fx"], sh["fy"])
		if _places[i].is_empty():
			sp.region_enabled = false
			sp.visible = true
			sp.hframes = int(sh["cols"])
			sp.vframes = int(info["rows"])
			sp.offset = Vector2(sh["cw"], sh["ch"]) / 2.0 - _feet[i]
		else:
			sp.hframes = 1
			sp.vframes = 1
			sp.region_enabled = true
			sp.region_filter_clip_enabled = true
	# the shadow follows the clothes: a rifle held across the body throws its own
	var ss: Dictionary = _sheet(anim, "_outfit" if "_outfit" in layers else "")
	if ss.get("shadow", {}).is_empty():
		ss = a
	var d: Dictionary = ss.get("shadow", {})
	_shadow.visible = not d.is_empty()
	if not d.is_empty():
		_shadow.texture = load("res://assets/people/%s%s_shadow.png" % [look, ss["file"]])
		_shadow.hframes = int(ss["cols"])
		_shadow.vframes = int(info["rows"])
		_shadow.offset = Vector2(d["cw"], d["ch"]) / 2.0 - Vector2(d["fx"], d["fy"])


func _show(col: int) -> void:
	if _a(_anim).is_empty():
		return
	var a: Dictionary = _a(_anim)
	_col = clampi(col, 0, int(a["n"]) - 1)
	var fr := facing * int(a["cols"]) + int(a["first"]) + _col
	for i in _sprites.size():
		var sp: Sprite2D = _sprites[i]
		var at: Array = _places[i]
		if at.is_empty():
			sp.frame = fr
			continue
		var k := fr * 6
		var w := float(at[k + 2])
		var h := float(at[k + 3])
		sp.visible = w > 0.0
		if w > 0.0:
			sp.region_rect = Rect2(float(at[k]), float(at[k + 1]), w, h)
			sp.offset = Vector2(float(at[k + 4]) + w / 2.0, float(at[k + 5]) + h / 2.0) - _feet[i]
	if _shadow.visible:
		_shadow.frame = fr


func face(f: int) -> void:
	facing = posmod(f, 8)
	_show(_col)


## Turn to look along a screen-space direction.
func face_toward(v: Vector2) -> void:
	if v.length_squared() > 1.0:
		face(int(round(atan2(v.y * 2.0, v.x) / (PI / 4.0))))


func set_walking(on: bool) -> void:
	if on == walking:
		return
	walking = on
	_queue.clear()
	if on and has_walk():
		_use("walk")
		_show(int(_walk_t))
	else:
		_use("idle")
		_show(0)


## Play the gesture once: pose A to pose B, hold, and back.
func gesture(hold: float = 1.0, speed: float = 1.0) -> void:
	var n := _count("idle")
	if n < 2 or walking:
		return
	var dt := 1.0 / (FPS * speed)
	_queue.clear()
	for i in range(1, n):
		_queue.append(["idle", i, dt + (hold if i == n - 1 else 0.0)])
	for i in range(n - 2, -1, -1):
		_queue.append(["idle", i, dt])
	_step = 0.0


func has_strike() -> bool:
	return _count("strike") > 0


## Load the walk and strike sheets now, so the first step or blow of a fight does not wait on the disk.
func warm() -> void:
	for anim in ["walk", "strike"]:
		if _a(anim).is_empty():
			continue
		for suffix in info.get("layers", []):
			var sh: Dictionary = _sheet(anim, suffix)
			Gfx.canvas_tex("people/%s%s%s" % [look, suffix, sh["file"]])
			if not sh.get("shadow", {}).is_empty():
				load("res://assets/people/%s%s_shadow.png" % [look, sh["file"]])


## Play the attack once (wind up, step in, the blow, recover, back to the stance) and
## return how many seconds from now the blow lands. A look with no strike (a neighbour, a
## child) stays as it is and returns -1: a neighbourly gesture is not a blow.
func strike(speed: float = 1.0) -> float:
	var n := _count("strike")
	if n < 1 or walking:
		return -1.0
	var hit := clampi(int(_a("strike").get("hit", n - 1)), 0, n - 1)
	var aim := int(_a("strike").get("aim", -1))
	var lands := 0.0
	var t := 0.0
	_queue.clear()
	for i in n:
		var dt := STRIKE_FRAME / speed
		if i == 0:
			dt *= STRIKE_WINDUP
		elif i == aim:
			dt *= STRIKE_AIM
		elif i == hit:
			lands = t
			dt *= STRIKE_HOLD
		_queue.append(["strike", i, dt])
		t += dt
	_queue.append(["idle", 0, 0.0])
	_step = 0.0
	return lands


## Hold one frame of the strike (for screenshots and the art test): -1 is the blow.
func hold_strike(frame: int = -1) -> void:
	if not has_strike():
		return
	_queue.clear()
	_use("strike")
	_show(int(_a("strike").get("hit", 0)) if frame < 0 else frame)


func _process(delta: float) -> void:
	if info.is_empty():
		return
	if walking:
		if has_walk():
			# one cycle (two steps) per two tiles, a tile taking 0.16 s in explore
			_walk_t = fmod(_walk_t + delta * float(_count("walk")) / 0.32, float(_count("walk")))
			_show(int(_walk_t))
		return
	if _queue.is_empty():
		if fidgets and _anim == "idle":
			_wait -= delta
			if _wait <= 0.0:
				_wait = randf_range(5.0, 11.0)
				gesture(randf_range(0.9, 2.0))
		return
	_step -= delta
	if _step > 0.0:
		return
	var q: Array = _queue.pop_front()
	_use(q[0])
	_show(q[1])
	_step = maxf(_step, -0.05) + float(q[2])
