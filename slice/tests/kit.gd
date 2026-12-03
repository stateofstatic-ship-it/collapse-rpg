extends SceneTree
## Act 0 kit checks: the Gear Run catalog, fridge-card stock, the Second and
## sick days, the garage, the Shield Test and the Act 1 rules the kit feeds.
## Run: godot --headless --path . -s tests/kit.gd   (exit 1 on any failure)

var fails: Array = []


func ok(cond: bool, what: String) -> void:
	if not cond:
		fails.append(what)
		print("FAIL ", what)


func _init() -> void:
	var cat := Act0.catalog()
	# Every piece of the owner's loadout has a catalog item, and every item is complete.
	for id in ["food_bucket", "staples_bucket", "tuna_case", "thermal_cooker", "wool", "body_armor", "carbine", "revolver", "pistol",
			"water_filter", "multivitamins", "antiseptic_wipes", "alcohol_97", "prussian_blue", "spices", "med_bag", "induction_plate",
			"camp_stove", "propane_tank", "uv_wand", "shortwave", "handheld_radio", "rad_counter", "emf_meter", "nimh_cells", "tablet",
			"laptop", "phone", "spare_parts", "power_station", "solar_panel"]:
		ok(cat.has(id), "catalog has " + id)
	for id in cat:
		var r: Dictionary = cat[id]
		for f in ["name", "weight", "tier", "aisle", "works", "card"]:
			ok(r.has(f), "%s has %s" % [id, f])
		ok(String(r.get("aisle", "")) in Act0.AISLES, id + " aisle is listed")
		ok(String(r.get("works", "")) in ["yes", "catch", "no"], id + " works tag")
	# Gear Run: needs the block, six kinds a run, money.
	var s := GameState.new(5)
	s.phase = "act0"
	ok(not Act0.buy_gear(s, "water_jugs"), "no buying without a Gear Run")
	Act0.book(s, "gear_run")
	var kinds := ["water_jugs", "bleach", "spices", "tuna_case", "paper_maps", "multivitamins"]
	for id in kinds:
		ok(Act0.buy_gear(s, id), "buy " + id)
	ok(Act0.buy_gear(s, "water_jugs"), "more of a kind already in the cart")
	ok(not Act0.buy_gear(s, "uv_wand"), "a seventh kind is refused")
	ok(s.flag("bleach"), "bleach sets its flag")
	Act0.end_gear_run(s)
	# Fridge card counts jugs and buckets wherever they sit, the vehicle included.
	var before := Act0.stock(s, "water")
	ok(before == s.led("water") + 4, "two jugs count 4 water-days (got %d)" % before)
	s.vehicles.append({"kind": "rig_90s", "mods": ["tarp"], "load": {}, "state": "ok"})
	var v: Dictionary = s.vehicles[1]
	Devices.load_all(s, v)
	ok(Act0.stock(s, "water") == before, "loaded jugs still count")
	ok(Act0.kit_value(v) > 0, "kit value counts the load")
	# Shield Test: once a week, needs a radio, never changes the odds.
	for id in ["phone", "handheld_radio", "shortwave"]:
		s.items.erase(id)
		v["load"].erase(id)
	ok(Devices.shield_test_blocker(s) != "", "no radio, no Shield Test")
	s.items["handheld_radio"] = 1
	var odds := Devices.vehicle_chance(v)
	var card := Devices.shield_test(s, v)
	ok(card.find("Leaks AM") >= 0, "tarp card says it leaks AM")
	ok(Devices.vehicle_chance(v) == odds, "Shield Test leaves the odds alone")
	ok(Devices.shield_test_blocker(s) == "Done this week", "once a week")
	# Sick day gives a block, twice at most; the Second needs the partner at Buy-in 60.
	var used := s.blocks_used
	Act0.book(s, "sick_day")
	ok(s.blocks_used == used - 1, "sick day frees a block")
	ok(Act0.blocker(s, Act0.activity("sick_day")) == "Once a week", "sick day once a week")
	s.members["partner"]["buyin"] = 30
	ok(Act0.blocker(s, Act0.activity("take_second")).begins_with("Needs"), "the Second needs the partner")
	s.members["partner"]["buyin"] = 60
	s.blocks_used = 0
	var m0 := s.money
	Act0.book(s, "take_second")
	ok(s.money == m0 + 15000 and s.flag("second"), "the Second pays $15,000")
	# Act 1: staples need a fire; propane triples with the cooker; wool halves cold nights.
	var t := GameState.new(9)
	t.phase = "act1"
	t.items = {"staples_bucket": 2, "propane_tank": 1, "thermal_cooker": 1, "camp_stove": 1, "wool": 1, "body_armor": 1}
	Devices.flash(t)
	Act1.after_flash(t)
	ok(t.led("staples") == 10, "two buckets are 10 staples days")
	ok(t.led("propane") == 120, "cooker triples propane (got %d)" % t.led("propane"))
	ok(t.flag("plates_worn"), "plates worn after the flash")
	t.ledger["food"] = 0
	var st := t.led("staples")
	Act1.daily_tick(t)
	ok(t.led("staples") < st and t.led("propane") == 119, "a staples day cooked on propane")
	var u := GameState.new(9)
	u.phase = "act1"
	u.items = {"staples_bucket": 1}
	Devices.flash(u)
	Act1.after_flash(u)
	u.ledger["food"] = 0
	Act1.daily_tick(u)
	ok(u.led("staples") == 5, "no fire, no beans")
	print("kit checks: %d failed" % fails.size())
	quit(1 if not fails.is_empty() else 0)
