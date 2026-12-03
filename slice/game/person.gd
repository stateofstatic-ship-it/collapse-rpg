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

const FPS := 11.0
const STRIKE_FRAME := 0.075  ## seconds a strike frame shows; the wind-up and the blow are held longer
const STRIKE_WINDUP := 1.7
const STRIKE_HOLD := 2.4
const FALLBACK := "driver"
const DEFAULT_TONE := [Color(0.3, 0.18, 0.11), Color(0.82, 0.62, 0.46)]

static var _index: Dictionary = {}

var look := ""
var info: Dictionary = {}
var facing := 2
var fidgets := true          ## play the gesture now and then while standing
var walking := false: set = set_walking

var _sprites: Array = []
var _shadow: Sprite2D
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
	facing = posmod(face, 8)
	fidgets = _count("idle") > 1
	_wait = randf_range(1.5, 7.0)
	_use("idle")
	_show(0)


func _count(anim: String) -> int:
	return int(info.get(anim, {}).get("n", 0))


func has_walk() -> bool:
	return info.has("walk")


func _use(anim: String) -> void:
	if _anim == anim or not info.has(anim):
		return
	_anim = anim
	var a: Dictionary = info[anim]
	var layers: Array = info["layers"]
	for i in _sprites.size():
		var sp: Sprite2D = _sprites[i]
		sp.texture = Gfx.canvas_tex("people/%s%s%s" % [look, layers[i], a["file"]])
		sp.hframes = int(a["cols"])
		sp.vframes = int(info["rows"])
		sp.offset = Vector2(a["cw"], a["ch"]) / 2.0 - Vector2(a["fx"], a["fy"])
	var d: Dictionary = a.get("shadow", {})
	_shadow.visible = not d.is_empty()
	if not d.is_empty():
		_shadow.texture = load("res://assets/people/%s%s_shadow.png" % [look, a["file"]])
		_shadow.hframes = int(a["cols"])
		_shadow.vframes = int(info["rows"])
		_shadow.offset = Vector2(d["cw"], d["ch"]) / 2.0 - Vector2(d["fx"], d["fy"])


func _show(col: int) -> void:
	if not info.has(_anim):
		return
	var a: Dictionary = info[_anim]
	_col = clampi(col, 0, int(a["n"]) - 1)
	var fr := facing * int(a["cols"]) + int(a["first"]) + _col
	for sp in _sprites:
		sp.frame = fr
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
		if not info.has(anim):
			continue
		var a: Dictionary = info[anim]
		for suffix in info.get("layers", []):
			Gfx.canvas_tex("people/%s%s%s" % [look, suffix, a["file"]])
		if not a.get("shadow", {}).is_empty():
			load("res://assets/people/%s%s_shadow.png" % [look, a["file"]])


## Play the attack once (wind up, step in, the blow, recover, back to the stance) and
## return how many seconds from now the blow lands. A look with no strike (the hero and
## the family, so far) stays as it is and returns -1: a neighbourly gesture is not a blow.
func strike(speed: float = 1.0) -> float:
	var n := _count("strike")
	if n < 1 or walking:
		return -1.0
	var hit := clampi(int(info["strike"].get("hit", n - 1)), 0, n - 1)
	var lands := 0.0
	var t := 0.0
	_queue.clear()
	for i in n:
		var dt := STRIKE_FRAME / speed
		if i == 0:
			dt *= STRIKE_WINDUP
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
	_show(int(info["strike"].get("hit", 0)) if frame < 0 else frame)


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
