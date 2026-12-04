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
	ok(s.money == m0 + 12000 and s.flag("second"), "the Second pays $12,000")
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
	# Prime's additions (2026-12-04): Faraday bags, dry-fire trainers, night vision, drone and scope.
	var g := GameState.new(11)
	g.phase = "act0"
	g.money = 5000
	Act0.book(g, "gear_run")
	ok(Act0.price("night_vision") == 700, "night vision at Prime's $700")
	ok(Act0.buy_gear(g, "faraday_bags"), "buy Faraday bags")
	ok(Devices.seal_capacity(g) == 3, "Faraday bags seal three without Seal the Spares")
	g.items["phone"] = 1
	ok(Devices.seal(g, "phone"), "a phone goes in a Faraday bag")
	ok(Act0.blocker(g, Act0.activity("dry_fire")) != "", "dry fire needs the trainers")
	ok(Act0.buy_gear(g, "dry_fire"), "buy dry-fire trainers")
	Act0.end_gear_run(g)
	g.blocks_used = 0
	var fa := g.skill_base("hero", "firearms")
	var rounds := g.led("rounds")
	var prof := g.profile
	Act0.book(g, "dry_fire")
	ok(g.skill_base("hero", "firearms") == fa + 5 and g.led("rounds") == rounds and g.profile == prof, "dry fire: Firearms +5, no rounds, no Profile")
	var n := GameState.new(12)
	n.phase = "act1"
	n.day = 2
	n.watch = 3
	n.items = {"night_vision": 1, "drone": 1, "spotting_scope": 1, "solar_200": 1}
	ok(Act1.sight(n, false) == 6, "night vision sees 6 tiles at night with no light")
	n.members["hero"]["where"] = "home"
	n.members["teen"]["where"] = "school"
	var rep := Act1.scout(n, "school", "drone")
	ok(rep.find(n.members["teen"]["name"]) >= 0 and n.flag("accounted_teen"), "the drone finds the teen at school")
	ok(int(n.flags["drone_charge"]) == Act1.DRONE_CHARGES - 1 and n.profile >= 1, "a flight spends a battery and is seen")
	ok(Act1.scope_blocker(n, "school") != "", "no scope at night")
	Act1.daily_tick(n)
	ok(int(n.flags["drone_charge"]) == Act1.DRONE_CHARGES, "panels recharge the drone overnight")
	print("kit checks: %d failed" % fails.size())
	quit(1 if not fails.is_empty() else 0)
