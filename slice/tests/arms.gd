extends SceneTree
## Weapons in a fight (core/combat.gd): what the hero has to hand, changing it, a gun that
## runs dry, quiet weapons, plates. Prints ARMS OK, or one FAIL line per thing that is wrong.
##   godot --headless --path . -s tests/arms.gd

var fails := 0


func ok(cond: bool, what: String) -> void:
	if not cond:
		fails += 1
		print("FAIL ", what)


## Give the turn to one unit, with all the action points it could want.
func _turn(c: Combat, id: String) -> Dictionary:
	for i in c.order.size():
		if c.units[c.order[i]]["id"] == id:
			c.turn = i
	var u := c.active()
	u["ap"] = 99
	return u


func _state() -> GameState:
	var s := GameState.new(11)
	s.phase = "act1"
	return s


func _init() -> void:
	# every weapon the art has is in the rules, and every one the hero can pick has a rules entry
	for w in Combat.HERO_ORDER:
		ok(Combat.WEAPONS.has(w), "no rules entry for " + w)
	var people: Dictionary = JSON.parse_string(FileAccess.get_file_as_string("res://assets/people/people.json"))
	for look in ["hero_n", "hero_f", "hero_m"]:
		for w in people[look].get("arms", {}):
			ok(Combat.WEAPONS.has(w), "%s has art for %s, which the rules do not know" % [look, w])

	# as the slice had it: nothing owned is the pry bar, a rifle with rounds is the rifle
	var s := _state()
	var c := Combat.new(s, "pump_four")
	ok(c.hero_arms() == ["tool"], "empty-handed hero should have the pry bar only: %s" % [c.hero_arms()])
	ok(c.unit("hero")["weapon"] == "tool", "empty-handed hero starts with the pry bar")
	_turn(c, "hero")
	ok(not c.can_switch() and not c.switch_weapon(), "nothing to switch to with one weapon")
	s.items["rifle"] = 1
	s.items["pistol"] = 1
	c = Combat.new(s, "pump_four")
	ok(c.hero_arms() == ["tool"], "guns without rounds are not offered: %s" % [c.hero_arms()])
	s.ledger["rounds"] = 2
	c = Combat.new(s, "pump_four")
	ok(c.hero_arms() == ["rifle", "pistol", "tool"], "rifle, pistol, pry bar: %s" % [c.hero_arms()])
	ok(c.unit("hero")["weapon"] == "rifle", "the rifle comes first")

	# an item is a weapon by its id or by its "weapon" field; quiet ones need no rounds
	s.items["carbine"] = 1
	s.items["bow"] = 1
	c = Combat.new(s, "pump_four")
	ok(c.hero_arms() == ["rifle", "carbine", "pistol", "bow", "tool"], "owned weapons in reach order: %s" % [c.hero_arms()])

	# switching: the next one, for 1 AP, and the view is told
	var u := _turn(c, "hero")
	c.events.clear()
	ok(c.next_weapon() == "carbine", "next after the rifle is the carbine")
	ok(c.switch_weapon() and u["weapon"] == "carbine" and int(u["ap"]) == 98, "switch costs 1 AP: %s %s" % [u["weapon"], u["ap"]])
	var told := false
	for e in c.events:
		if e["type"] == "weapon" and e["unit"] == "hero" and e["weapon"] == "carbine":
			told = true
	ok(told, "a switch sends a weapon event")
	ok(c.switch_weapon("bow") and u["weapon"] == "bow", "switch to a named weapon")
	ok(not c.switch_weapon("shotgun"), "cannot switch to a weapon that is not owned")
	ok(not c.switch_weapon("bow"), "cannot switch to what is already in hand")
	u["ap"] = 0
	ok(not c.can_switch(), "no AP, no switch")

	# a bow spends no rounds and raises no Profile
	u = _turn(c, "hero")
	u["cell"] = Vector2i(8, 8)
	var p0 := s.profile
	var foe := "foe0"
	ok(c.can_attack(c.unit(foe), false), "the bow can be shot at a foe in reach")
	c.attack(foe, false)
	ok(s.led("rounds") == 2 and s.profile == p0, "a bow shot costs no rounds and no Profile: rounds %d" % s.led("rounds"))

	# a gun fires until the rounds are gone, then the best thing left is in hand
	c = Combat.new(s, "pump_four")
	u = _turn(c, "hero")
	u["cell"] = Vector2i(8, 8)
	for f in c.units:
		if f["team"] == "foe":
			f["hp"] = 9999
			f["strain"] = -9999
	ok(u["weapon"] == "rifle", "rifle again at the start of the next fight")
	c.attack(foe, false)
	ok(s.led("rounds") == 1 and u["weapon"] == "rifle", "one round spent, rifle still in hand")
	c.events.clear()
	c.attack(foe, false)
	ok(s.led("rounds") == 0 and u["weapon"] == "bow", "dry: the bow is next (%s)" % u["weapon"])
	ok("carbine" not in c.hero_arms() and "rifle" not in c.hero_arms(), "no guns offered at zero rounds")
	s.items.erase("bow")
	u["weapon"] = "rifle"
	ok(not c.can_attack(c.unit(foe), false), "a dry gun cannot be fired")

	# plates: the first solid shot at the hero in a fight lands as an ordinary hit, and only that one
	for armored in [false, true]:
		s = _state()
		if armored:
			s.items["body_armor"] = 1
		c = Combat.new(s, "pump_four")
		c.unit("hero")["cell"] = Vector2i(8, 5)
		var plates := 0
		var solids := 0
		var plate_first := true
		for i in 300:
			var h := c.unit("hero")
			h["hp"] = 9999
			h["state"] = "ok"
			_turn(c, "foe0")
			c.events.clear()
			c.outcome = ""
			c.attack("hero", false)
			for e in c.events:
				if e["type"] == "attack":
					if e["plate"]:
						plates += 1
						plate_first = solids == 0
						ok(not e["solid"] and e["hit"], "a hit the plate took is an ordinary hit")
					elif e["solid"]:
						solids += 1
		if armored:
			ok(plates == 1 and plate_first and solids > 0, "plates take the first solid shot only: plates %d, solids after %d" % [plates, solids])
		else:
			ok(plates == 0 and solids > 1, "no plates, no saves: plates %d, solids %d" % [plates, solids])

	# the range lends everything, and changing costs nothing there
	s = _state()
	c = Combat.new(s, "range")
	ok(c.hero_arms().size() == Combat.HERO_ORDER.size() and c.hero_arms()[0] == "rifle", "the range lends every weapon, the rifle first: %s" % [c.hero_arms()])
	u = _turn(c, "hero")
	u["ap"] = 0
	var seen := {}
	for i in Combat.HERO_ORDER.size():
		seen[u["weapon"]] = true
		ok(c.switch_weapon(), "free switch at the range (%d)" % i)
	ok(seen.size() == Combat.HERO_ORDER.size() and u["weapon"] == "rifle", "a full turn of the range's rack comes back to the rifle")
	u["ap"] = 99
	s.ledger["rounds"] = 0
	c.attack("foe0", false)
	ok(u["weapon"] == "rifle", "the range never runs dry")

	print("ARMS OK" if fails == 0 else "ARMS FAILED: %d" % fails)
	quit(1 if fails else 0)
