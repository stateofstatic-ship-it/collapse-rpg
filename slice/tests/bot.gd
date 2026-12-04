extends SceneTree
## Headless playthrough bots (tech.md pacing bots). They drive the same core
## commands as the interface: Act0.book, Dialogue.choose, Combat.attack,
## Act1.travel. Minutes come from a time model (hypothesis until fitted to
## Prime's real sessions): reading at 200 words a minute, 4 s per choice,
## 25 s per planner booking, 6 s per fight action, 15 s per trip or menu,
## and 0.16 s a tile plus 2 s a tap to walk the street hub (explore.gd's step).
## Since slice-5 the bot also walks the Act 0 street and plays each week's
## orange "!" task (Ruth's chain, Quan's card, Arlo's range, the dark search,
## Teo's bag, the night drill, Inez's radio) and the scene after each fight.
##
## Run: godot --headless --path . -s tests/bot.gd -- [--seeds=N] [--detail]

const WPM := 200.0
const SEC_CHOICE := 4.0
const SEC_BOOK := 25.0
const SEC_FIGHT_ACTION := 6.0
const SEC_MENU := 15.0
const SEC_TILE := 0.16
const SEC_TAP := 2.0
## Fridge-card order the "bedrock" persona follows (prep90.md, the careful planner).
const PERSONAS: Array[String] = ["talker", "fighter", "go_kit", "skeptic", "bedrock"]

var s: GameState
var persona := "talker"
var secs := {}
var seg := "family"
var log_lines: Array = []
var failures: Array = []
var words := 0
var here := Vector2i(13, 20)
var fights: Array = []
var shortfalls := {}
var act0_end := {}
var m1_day := -1
var knocks: Array = []
var profile_d2 := -1


func _init() -> void:
	var seeds := 6
	var detail := false
	for a in OS.get_cmdline_user_args():
		if a.begins_with("--seeds="):
			seeds = int(a.substr(8))
		if a == "--detail":
			detail = true
	var results: Array = []
	for p in PERSONAS:
		for k in seeds:
			results.append(run(p, 1000 + k * 17))
		# Replay determinism: the same seed and commands give the same state hash.
		var again := run(p, 1000)
		if str(again["hash"]) != str(results[results.size() - seeds]["hash"]):
			failures.append("%s: replay of seed 1000 gave a different state hash" % p)
	var by := {}
	for r in results:
		var key: String = r["persona"]
		if not by.has(key):
			by[key] = []
		by[key].append(r)
	var out := {"runs": results.size(), "failures": failures, "personas": {}}
	for key in by:
		var rs: Array = by[key]
		var mean := {}
		for segk in ["family", "act0", "dayzero", "act1", "total"]:
			var t := 0.0
			for r in rs:
				t += float(r["minutes"].get(segk, 0.0))
			mean[segk] = snappedf(t / rs.size(), 0.1)
		var ends := {}
		for r in rs:
			var e := "%s/%s" % [r["m1"], r["m2"]]
			ends[e] = int(ends.get(e, 0)) + 1
		var agg := {}
		for r in rs:
			for mk in r["metrics"]:
				agg[mk] = float(agg.get(mk, 0.0)) + float(r["metrics"][mk])
		for mk in agg:
			agg[mk] = snappedf(float(agg[mk]) / rs.size(), 0.01)
		var unmet := {}
		var fight_out := {}
		for r in rs:
			for u in r["bedrock_unmet"]:
				unmet[u] = int(unmet.get(u, 0)) + 1
			for f in r["fights"]:
				var fk := "%s:%s" % [f["enc"], f["outcome"]]
				fight_out[fk] = int(fight_out.get(fk, 0)) + 1
		var entry := {"mean_minutes": mean, "end_states": ends, "metrics": agg, "bedrock_unmet_at_day_zero": unmet, "fights": fight_out}
		if detail:
			entry["sample"] = rs[0]
		out["personas"][key] = entry
	var txt := JSON.stringify(out, "  ")
	print(txt)
	var f := FileAccess.open("res://tests/bot_report.json", FileAccess.WRITE)
	if f != null:
		f.store_string(txt)
	quit(1 if not failures.is_empty() else 0)


func t(sec: float) -> void:
	secs[seg] = float(secs.get(seg, 0.0)) + sec


func read(text: String) -> void:
	var w := text.split(" ", false).size()
	words += w
	t(w / WPM * 60.0)


# ------------------------------------------------------------------ one run
func run(p: String, seed_v: int) -> Dictionary:
	persona = p
	secs = {}
	words = 0
	here = Vector2i(13, 20)
	fights = []
	shortfalls = {}
	act0_end = {}
	m1_day = -1
	knocks = []
	profile_d2 = -1
	s = GameState.new(seed_v)
	seg = "family"
	t(150.0 if p != "skeptic" else 60.0)
	_family()
	seg = "act0"
	s.phase = "act0"
	for w in range(1, 9):
		_week()
	var unmet: Array = []
	var br := Act0.bedrock(s)
	for k in br:
		if not br[k]["met"]:
			unmet.append(k)
	var bblocks := 0
	for e in s.week_log:
		if String(e["id"]) in BEDROCK_ACTS:
			bblocks += int(Act0.activity(e["id"])["blocks"])
	var kit := 0
	for v in s.vehicles:
		if v["kind"] != "family_car":
			kit += Act0.kit_value(v)
	var owned_v := 0
	for id in Act0.catalog():
		owned_v += Act0.price(id) * Devices.owned(s, id)
	var missing: Array = []
	if persona == "go_kit":
		for pair in JEEP_KIT:
			if Devices.owned(s, pair[0]) < int(pair[1]):
				missing.append(pair[0])
	var kblocks := 0
	for e in s.week_log:
		if String(e["id"]) in KIT_ACTS:
			kblocks += int(Act0.activity(e["id"])["blocks"])
	act0_end = {"owned_value": owned_v, "kit_missing": missing, "kit_value": kit, "kit_blocks": kblocks, "gear_spent": int(s.activity_counts.get("gear_spent", 0)), "bedrock": Act0.bedrock_count(s), "unmet": unmet, "money": s.money, "card": s.card, "buyin": s.buyin_avg(),
		"profile": s.profile, "unused": unused_blocks, "bedrock_blocks": bblocks}
	seg = "dayzero"
	_dayzero()
	seg = "act1"
	_act1()
	var total := 0.0
	var mins := {}
	for k in secs:
		mins[k] = snappedf(float(secs[k]) / 60.0, 0.1)
		total += float(secs[k])
	mins["total"] = snappedf(total / 60.0, 0.1)
	var m1 := String(s.quests.get("m1", {}).get("end", "none"))
	var m2 := String(s.quests.get("m2", {}).get("end", "none"))
	if m1 == "none" or m2 == "none":
		failures.append("%s seed %d: m1 %s m2 %s day %d where %s" % [p, seed_v, m1, m2, s.day, str(Act1.m1_status(s))])
	# Replay determinism: same seed, same commands, same hash.
	for line in s.journal:
		var l := String(line)
		for pair in [["Short rations", "food"], ["No clean water", "water"], ["A cold night", "cold"], ["has no inhaler", "inhaler"]]:
			if l.find(pair[0]) >= 0:
				shortfalls[pair[1]] = int(shortfalls.get(pair[1], 0)) + 1
	var strain := 0.0
	for r in GameState.ROLES:
		strain += float(s.members[r]["strain"])
	var metrics := {
		"bedrock_day_zero": act0_end["bedrock"], "money_day_zero": act0_end["money"], "card_day_zero": act0_end["card"],
		"buyin_day_zero": act0_end["buyin"], "profile_day_zero": act0_end["profile"], "unused_blocks": act0_end["unused"],
		"bedrock_blocks": act0_end["bedrock_blocks"],
		"buyin_end": s.buyin_avg(), "profile_end": s.profile, "strain_end_mean": strain / GameState.ROLES.size(),
		"hero_strain_end": float(s.members["hero"]["strain"]), "m1_day": float(m1_day),
		"short_food_days": shortfalls.get("food", 0), "short_water_days": shortfalls.get("water", 0),
		"cold_days": shortfalls.get("cold", 0), "no_inhaler_days": shortfalls.get("inhaler", 0),
		"fights": fights.size(), "fight_rounds": _mean(fights, "rounds"), "fight_minutes": _mean(fights, "minutes"),
		"rounds_spent": _sum(fights, "ammo"), "kills": s.kills.size(), "words_read": words, "knocks": knocks.size(),
		"profile_act1_day2": profile_d2,
		"kit_value_day_zero": act0_end["kit_value"], "gear_owned_value": act0_end["owned_value"], "kit_missing": act0_end["kit_missing"].size(), "kit_blocks": act0_end["kit_blocks"], "gear_spent": act0_end["gear_spent"],
		"staples_left": s.led("staples"), "propane_left": s.led("propane"),
	}
	# Bedrock and Bets gates (bible section 6): the Bedrock-first planner meets all
	# seven items in 9 to 13 blocks and finishes Act 1; every persona, even below
	# the Bedrock, finishes M1 and M2 (hard, not hopeless).
	if p == "bedrock":
		if int(act0_end["bedrock"]) < 7:
			failures.append("bedrock seed %d: only %d of 7 Bedrock items by Day Zero (%s)" % [seed_v, act0_end["bedrock"], str(act0_end["unmet"])])
		if int(act0_end["bedrock_blocks"]) < 9 or int(act0_end["bedrock_blocks"]) > 13:
			failures.append("bedrock seed %d: the Bedrock took %d blocks, outside prep90's 9 to 13" % [seed_v, act0_end["bedrock_blocks"]])
	return {"persona": p, "seed": seed_v, "minutes": mins, "m1": m1, "m2": m2, "metrics": metrics,
		"bedrock_unmet": act0_end["unmet"], "fights": fights, "knocks": knocks,
		"vehicles": s.vehicles.map(func(v: Dictionary) -> String: return "%s:%s" % [v["kind"], v["state"]]),
		"last_pin": s.last_pin, "hash": s.state_hash()}


static func _mean(rows: Array, k: String) -> float:
	return _sum(rows, k) / rows.size() if not rows.is_empty() else 0.0


static func _sum(rows: Array, k: String) -> float:
	var t := 0.0
	for r in rows:
		t += float(r[k])
	return t


func _family() -> void:
	var a: Dictionary = s.members["hero"]["attrs"]
	match persona:
		"fighter":
			a.merge({"sinew": 6, "reflex": 7, "awareness": 7, "discipline": 5, "tenacity": 5, "wits": 4, "empathy": 4}, true)
			s.specialties = ["firearms", "fieldcraft"]
			s.job = "road_crew"
		"go_kit":
			a.merge({"sinew": 5, "wits": 7, "awareness": 5, "discipline": 5, "empathy": 5, "reflex": 5, "tenacity": 6}, true)
			s.specialties = ["mechanics", "electronics"]
			s.job = "fab_tech"
		_:
			a.merge({"empathy": 7, "wits": 6, "awareness": 6, "discipline": 5, "reflex": 5, "sinew": 4, "tenacity": 5}, true)
			s.specialties = ["negotiation", "medicine"]
			s.job = "mechanic"
	var hero: Dictionary = s.members["hero"]
	for sp in s.specialties:
		hero["bonus"][sp] = int(hero["bonus"].get(sp, 0)) + 25
	var j := Act0.job_info(s.job)
	hero["bonus"][j["skill"]] = int(hero["bonus"].get(j["skill"], 0)) + int(j["bonus"])
	for r in GameState.ROLES:
		if r != "hero":
			s.members[r]["buyin"] = 20 + 3 * s.attr("hero", "empathy") if r != "partner" else 18 + 3 * s.attr("hero", "empathy")


# ------------------------------------------------------------------ Act 0
const PLANS := {
	"talker": ["sunday_dinner", "water_order", "clinic_visit", "porch_rounds", "paper_day", "warm_room", "bulk_run", "porch_rounds", "family_drill", "pharmacy_run", "porch_rounds", "library_day", "night_class", "antenna_day", "shield_kit", "dig_beds", "sunday_dinner", "overtime", "bulk_run", "porch_rounds", "ruck", "sunday_dinner", "overtime", "sunday_dinner"],
	"fighter": ["counter_day", "water_order", "bulk_run", "warm_room", "porch_rounds", "clinic_visit", "paper_day", "family_drill", "counter_day", "sunday_dinner", "porch_rounds", "night_class", "pharmacy_run", "ruck", "porch_rounds", "sunday_dinner", "buy_truck", "wrench_day", "overtime", "ruck", "sunday_dinner", "overtime", "ruck", "sunday_dinner"],
	"go_kit": ["water_order", "clinic_visit", "sunday_dinner", "sunday_dinner", "warm_room", "porch_rounds", "sunday_dinner", "paper_day", "family_drill", "buy_rig", "porch_rounds", "power_kit", "seal_spares", "porch_rounds", "gear_run", "sick_day", "gear_run", "gear_run", "gear_run", "sick_day", "gear_run", "go_kit", "gear_run", "gear_run", "go_kit", "pharmacy_run"],
	"skeptic": ["overtime", "overtime", "bulk_run", "sunday_dinner", "overtime", "cash_out", "overtime", "sunday_dinner", "overtime", "overtime", "sunday_dinner", "overtime", "overtime", "sunday_dinner", "overtime", "overtime", "sunday_dinner", "overtime", "overtime", "sunday_dinner", "overtime", "overtime", "sunday_dinner", "overtime"],
	"bedrock": [],
}
## Activities that build the Go Kit, for prep90's "about 16 blocks and $9,000 to $11,000".
const KIT_ACTS := ["buy_rig", "buy_truck", "gear_run", "power_kit", "seal_spares", "go_kit", "counter_day", "antenna_day", "shield_kit"]
## The go_kit persona's shopping list: Prime's real loadout (collapse-rpg-prime-real-kit)
## in catalog items, bought in this order. The battery station and five panels come from Power Kit.
const JEEP_KIT := [["food_bucket", 10], ["water_filter", 1], ["med_bag", 1], ["staples_bucket", 5], ["camp_stove", 1], ["propane_tank", 1],
	["thermal_cooker", 1], ["tuna_case", 4], ["wool", 1], ["handheld_radio", 4], ["shortwave", 1], ["nimh_cells", 1],
	["body_armor", 1], ["carbine", 1], ["revolver", 1], ["pistol", 1], ["ammo_box", 4], ["spare_parts", 1], ["fuel_can", 2],
	["antiseptic_wipes", 1], ["alcohol_97", 1], ["prussian_blue", 1], ["multivitamins", 1], ["spices", 1], ["uv_wand", 1],
	["induction_plate", 1], ["rad_counter", 1], ["emf_meter", 1], ["tablet", 2], ["laptop", 1], ["phone", 2],
	# Added by Prime 2026-12-04: night vision ($700, Prime's price), Faraday bags, laser dry-fire trainers,
	# two drones, two battery packs, 200 W and 110 W panels, a spotting scope, about 2,000 rounds.
	["faraday_bags", 1], ["night_vision", 1], ["dry_fire", 1], ["drone", 2], ["battery_1024", 1], ["battery_860", 1],
	["solar_200", 1], ["solar_110", 1], ["spotting_scope", 1], ["ammo_case", 2]]
## Activities that buy a Bedrock item, for the block count against prep90's 9 to 13.
const BEDROCK_ACTS := ["water_order", "bulk_run", "warm_room", "clinic_visit", "pharmacy_run", "porch_rounds", "paper_day", "family_drill", "night_class"]
## Hub stations by planner category (hub.gd _station).
const STATION := {"Supply": "car", "Site": "garage", "Train": "bus", "Work": "bus", "Research": "bus", "Fitness": "bus", "Family": "home_door", "Neighbors": "home_door"}
var plan_i := 0
var unused_blocks := 0


func _spot(k: String) -> Vector2i:
	var v: Variant = Rules.db("maps/court")["spots"][k]
	return Vector2i(int(v[0]), int(v[1]))


## Walk the street to a spot: tiles at the explore step, plus a tap.
func walk(to: Vector2i, slow: float = 1.0) -> void:
	var d := maxi(absi(to.x - here.x), absi(to.y - here.y))
	t(SEC_TAP + d * SEC_TILE * slow)
	here = to


func _week() -> void:
	if s.week == 1:
		plan_i = 0
		unused_blocks = 0
	Act0.start_week(s)
	t(SEC_MENU * 2)
	here = _spot("hub_spawn")
	if s.week >= 2:
		# The week card: dates and this week's headlines.
		for h in Act0.threads()["headlines"].get(str(s.week), []):
			read(String(h))
		_weekly_task()
	match s.week:
		1:
			_dialogue("cookout_intro")
			for d in ["cookout_arlo", "cookout_ruth", "cookout_teo"]:
				t(20.0)
				_dialogue(d)
			_dialogue("cookout_dog")
			_dialogue("cookout_end")
		4:
			_dialogue("pump_four")
		5:
			_dialogue("the_blow")
	# Signal Board: spend this week's checks on starred threads first.
	var order: Array = ["sky", "missiles", "machines", "ledgers", "fevers", "faultline", "ballots"]
	for th in order:
		var pins: Array = s.board.get(th, [])
		for i in pins.size():
			if Act0.checks_left(s) <= 0:
				break
			if Act0.check_pin(s, th, i):
				t(5.0)
	var plan: Array = PLANS[persona]
	# The kit builder signs the Second as soon as the partner will (prep90: the kit takes the Second and a sick day).
	if persona == "go_kit" and Act0.blocker(s, Act0.activity("take_second")) == "":
		walk(_spot("bus"))
		t(SEC_BOOK)
		Act0.book(s, "take_second")
	var guard := 0
	while Act0.blocks_left(s) > 0 and guard < 24:
		guard += 1
		var id: String
		if persona == "bedrock":
			id = _fridge_pick()
		else:
			# Past the end of a plan, an empty block takes the fridge card's pick (prep90.md).
			id = plan[plan_i] if plan_i < plan.size() else _fridge_pick()
			plan_i += 1
		var a := Act0.activity(id)
		if a.is_empty() or Act0.blocker(s, a) != "":
			continue
		walk(_spot(STATION.get(String(a["cat"]), "home_door")))
		var pick := ""
		if a.get("pick_skill", false):
			pick = "leadership" if persona in ["talker", "bedrock"] else ("mechanics" if persona == "go_kit" else "homestead")
			if id == "teach_teen":
				var ts := Act0.teachable_skills(s)
				if ts.is_empty():
					continue
				pick = ts[0]
		t(SEC_BOOK)
		read(a["text"])
		for ev in Act0.book(s, id, pick):
			_act0_event(ev)
	unused_blocks += Act0.blocks_left(s)
	if OS.get_environment("BOT_TRACE") == persona:
		print("TRACE wk%d buyin %s avg %d bedrock %d money %d card %d profile %d trust %s" % [s.week, str(GameState.ROLES.map(func(r: String) -> int: return int(s.members[r]["buyin"]))), s.buyin_avg(), Act0.bedrock_count(s), s.money, s.card, s.profile, str(s.neighbors.values())])
	walk(_spot("home_door"))
	if s.week == 8:
		_dialogue("eve")
		s.last_pin = Act0.hunch(s)["thread"]
		t(20.0)
	Act0.end_week(s)


## The weekly orange "!" task on the street (hub.gd variant). The skeptic plays
## only the forced dark search; everyone else follows the marker.
func _weekly_task() -> void:
	var w := s.week
	if w == 5:
		# The Blow: find the child and the dog at 2 tiles of sight, then the door.
		walk(_spot("home_door"))
		walk(_spot("lost_child"), 1.6)
		walk(_spot("lost_dog"), 1.6)
		walk(_spot("home_back"), 1.6)
		s.add_buyin(3)
		s.add_led("inhalers", -1)
		read("Everyone is in the kitchen. Eli uses an extra inhaler-day. How it works: in the dark you see only 2 tiles around you. A working lantern lights 6. After Day Zero most nights are like this one, and lanterns that weren't shielded may be dead.")
		_dialogue("the_blow_after")
		walk(_spot("hub_spawn"))
	if persona == "skeptic":
		return
	if w >= 2 and not s.flag("ruth_chain_done"):
		walk(_spot("ruth"))
		_dialogue("ruth_chain")
		s.set_flag("ruth_chain_done")
	if w >= 2 and s.flag("quan_card") and not s.flag("quan_done"):
		var qd: Variant = Rules.db("maps/court")["spots"]["doors"]["quan"]
		walk(Vector2i(int(qd[0]), int(qd[1])))
		_dialogue("quan_card")
	if w >= 3 and not s.flag("range_done"):
		walk(_spot("arlo"))
		_dialogue("arlo_range")
	if w >= 6 and not s.flag("teo_bag_given"):
		walk(_spot("teo"))
		_dialogue("teo_bag")
	if w >= 7 and not s.flag("drill_done"):
		walk(_spot("partner"))
		walk(_spot("home_door"))
		for r in ["drill_partner", "drill_teen", "drill_child", "drill_elder"]:
			walk(_spot(r), 1.6)
		walk(_spot("home_back"), 1.6)
		s.set_flag("drill_done")
		s.add_buyin(3)
		if s.flag("rally_cards"):
			s.set_flag("rally_rehearsed")
		read("You walked to gather everyone. Buy-in +3. The rally cards were on the fridge, so everyone knew the plan. The rally plan is rehearsed: on Day Zero, family who are away head home on their own.")
	if w >= 8 and not s.flag("inez_radio"):
		walk(_spot("inez"))
		_dialogue("inez_radio")


## The careful planner: book the fridge card's next gap, then family and work.
func _fridge_pick() -> String:
	var br := Act0.bedrock(s)
	var want: Array = []
	if not br["water"]["met"]:
		want.append("water_order")
	if not br["pantry"]["met"]:
		want.append("bulk_run")
	if not br["medicine"]["met"]:
		if s.led("inhalers") + _incoming("inhalers") < 90 or s.led("kits") + _incoming("kits") < 2:
			want.append_array(["clinic_visit", "pharmacy_run"])
		if int(s.members["partner"]["buyin"]) < 40:
			want.append("sunday_dinner")
	if not br["warmth"]["met"]:
		want.append("warm_room")
	if not br["plan"]["met"]:
		want.append("paper_day" if not s.flag("rally_cards") else "family_drill")
	if not br["circle"]["met"]:
		want.append("porch_rounds")
	if not br["skills"]["met"]:
		want.append("night_class")
	want.append_array(["sunday_dinner", "overtime"])
	for id in want:
		var a := Act0.activity(id)
		if id == "water_order" and _ordered("water_order"):
			continue
		if id == "clinic_visit" and _ordered("clinic_visit"):
			continue
		if not a.is_empty() and Act0.blocker(s, a) == "":
			return id
	return "overtime"


func _ordered(id: String) -> bool:
	for o in s.orders:
		if o["activity"] == id:
			return true
	return int(s.activity_counts.get(id, 0)) > 0


func _incoming(k: String) -> int:
	var n := 0
	for o in s.orders:
		for e in Act0.activity(o["activity"])["effects"]:
			if String(e[0]) == k:
				n += int(e[1])
	return n


func _act0_event(ev: Array) -> void:
	match String(ev[0]):
		"gear":
			if persona == "go_kit":
				for pair in JEEP_KIT:
					while Devices.owned(s, pair[0]) < int(pair[1]) and Act0.buy_gear(s, pair[0]):
						t(4.0)
			else:
				for id in ["food_bucket", "food_bucket", "med_bag", "fuel_can"]:
					Act0.buy_gear(s, id)
					t(6.0)
			Act0.end_gear_run(s)
		"garage":
			t(60.0)
			for v in s.vehicles:
				if v["kind"] == "family_car":
					continue
				if s.flag("seal_bag"):
					for id in ["night_vision", "drone", "shortwave", "handheld_radio", "phone", "rad_counter", "tablet", "laptop"]:
						Devices.seal(s, id)
				if s.flag("go_kit"):
					Devices.load_all(s, v)
					for opt in ["tarp", "battery_off", "ferrites"]:
						if not (opt in v.get("mods", [])):
							Devices.toggle_mod(s, v, opt)
			if s.flag("seal_bag"):
				for id in ["handheld_radio", "phone", "laptop", "shortwave"]:
					Devices.seal(s, id)


# ------------------------------------------------------------------ dialogue
const PREFER := {
	"talker": ["talk", "know", "trade", "fix", "sneak", "fight"],
	"fighter": ["fight", "fix", "know", "talk", "trade", "sneak"],
	"go_kit": ["fix", "know", "talk", "trade", "sneak", "fight"],
	"skeptic": ["sneak", "talk", "trade", "fix", "know", "fight"],
	"bedrock": ["talk", "know", "fix", "trade", "sneak", "fight"],
}


func _dialogue(id: String, extra: Dictionary = {}) -> Array:
	var d := Dialogue.new(s, id)
	d.extra = extra
	var events: Array = d._flush()
	var guard := 0
	while not d.done() and guard < 40:
		guard += 1
		read(d.text())
		var opts := d.options()
		var pick := -1
		var best := 99
		for o in opts:
			if not o["enabled"]:
				continue
			var fam: String = o["family"]
			var rank: int = PREFER[persona].find(fam) if fam != "" else 3
			if rank < 0:
				rank = 5
			if rank < best:
				best = rank
				pick = int(o["index"])
		if pick == -1 and not opts.is_empty():
			pick = int(opts[0]["index"])
		t(SEC_CHOICE)
		events.append_array(d.choose(pick))
	for ev in events:
		_event(ev)
	return events


func _event(ev: Array) -> void:
	match String(ev[0]):
		"battle":
			_battle(String(ev[1]))
		"garage", "gear":
			_act0_event(ev)
		"flash_report":
			Devices.flash(s)
			Act1.after_flash(s)
			s.flags["vehicle_at"] = "home"
			t(40.0)


func _battle(enc: String) -> void:
	var c := Combat.new(s, enc)
	var t0 := float(secs.get(seg, 0.0))
	var ammo0 := s.led("rounds")
	var guard := 0
	while c.outcome == "" and guard < 200:
		guard += 1
		if not c.is_player_turn():
			c.end_turn()
			continue
		var a := c.active()
		var acted := false
		var best := ""
		var bh := 0
		for u in c.units:
			if u["team"] == "foe" and u["state"] == "ok" and c.can_attack(u, false) and c.hit_chance(a, u, false) > bh:
				bh = c.hit_chance(a, u, false)
				best = u["id"]
		if persona != "fighter" and a["role"] == "hero" and int(s.flags.get("callouts_this_fight", 0)) == 0 and int(a["ap"]) >= 2 and s.strain_band("hero") < 2:
			c.call_out()
			acted = true
		elif best != "":
			c.attack(best, false)
			acted = true
		else:
			var r := c.reach(a)
			var goal := Vector2i(-1, -1)
			for u in c.units:
				if u["team"] == "foe" and u["state"] == "ok":
					goal = u["cell"]
			var bc := Vector2i(-1, -1)
			var bd := Combat.dist(a["cell"], goal) if goal.x >= 0 else 0
			for cell in r:
				var dd := Combat.dist(cell, goal)
				if dd < bd:
					bd = dd
					bc = cell
			if bc.x >= 0:
				c.move(bc)
				acted = true
		t(SEC_FIGHT_ACTION)
		if not acted:
			c.end_turn()
		if c.parley_offered and c.outcome == "" and persona != "fighter":
			c.accept_parley()
	for f in c.downed_foes():
		c.resolve_down(f["id"], persona == "talker" and s.led("kits") > 0)
	var effects: Array = c.enc.get(c.outcome if c.outcome != "" else "win", [])
	Rules.apply(s, effects)
	c.write_back()
	t(30.0)
	if not c.is_practice():
		fights.append({"enc": enc, "outcome": c.outcome, "rounds": c.round_no, "minutes": (float(secs.get(seg, 0.0)) - t0) / 60.0, "ammo": maxi(0, ammo0 - s.led("rounds"))})
	if c.enc.has("after") and c.outcome != "lose":
		_dialogue(String(c.enc["after"]))


# ------------------------------------------------------------------ Day Zero and Act 1
func _dayzero() -> void:
	s.phase = "act1"
	s.day = 0
	s.watch = 2
	s.members["hero"]["where"] = "tvhwy"
	s.members["partner"]["where"] = "hospital"
	s.members["teen"]["where"] = "home" if s.flag("rally_rehearsed") else "school"
	s.members["child"]["where"] = "home"
	s.members["elder"]["where"] = "sorrel"
	if s.buyin_avg() >= 75:
		s.set_flag("partner_walking")
	if s.last_pin == "sky":
		s.add_buyin(5)
	_dialogue("breakfast")
	_dialogue("dz_flash")
	for d in ["dz_phone", "dz_sky", "dz_pickup", "dz_driver", "dz_bikeshop"]:
		t(25.0)
		_dialogue(d)
	_dialogue("dz_diagnosis", {"clue_list": ", ".join(s.clues)})
	if not s.flag("diagnosed"):
		failures.append("%s: diagnosis not reached" % persona)
		s.set_flag("diagnosed")
		_event(["flash_report"])
	var w := 1 if s.flag("dell_ride") or s.flag("took_bike") else 2
	for i in w:
		Act1.advance_watch(s)
	s.members["hero"]["where"] = "home"
	_dialogue("home_day0", {"garage_report": "", "home_report": ""})


func _go(to: String) -> void:
	var modes := Act1.travel_modes(s)
	var mode: String = "vehicle" if "vehicle" in modes else ("bicycle" if "bicycle" in modes else "foot")
	var party: Array = []
	for r in ["partner", "teen", "elder"]:
		if s.members[r]["where"] == s.members["hero"]["where"] and s.members["hero"]["where"] != "home":
			party.append(r)
	var n: Dictionary = Act1.nodes()[to]
	if n.has("approach") and not s.flag("crossed_" + to):
		s.set_flag("crossed_" + to)
		_dialogue(n["approach"])
	Act1.travel(s, to, mode, party)
	_auto_moves()
	t(SEC_MENU)
	if n.has("dialogue"):
		_dialogue(n["dialogue"])
	if to == "home":
		_m1()
		_nights()


func _auto_moves() -> void:
	if s.flag("partner_walking") and s.day >= 2 and s.members["partner"]["where"] == "hospital" and not s.flag("partner_stays"):
		s.members["partner"]["where"] = "home"
	if s.members["teen"]["where"] == "school" and s.day >= 2:
		s.members["teen"]["where"] = "home"
		s.add_strain("teen", 15)
	if s.members["partner"]["where"] == "hospital" and not s.flag("partner_stays") and s.day >= 4:
		s.members["partner"]["where"] = "home"


func _m1() -> void:
	if Act1.check_m1(s) != "":
		m1_day = s.day


func _nights() -> void:
	if s.day == 2 and profile_d2 < 0:
		profile_d2 = s.profile
	for k in Act1.knocks_for_night(s):
		if not s.flag("knock_%s_%d" % [k, s.day]):
			s.set_flag("knock_%s_%d" % [k, s.day])
			if k == "knock_ruth":
				if s.flag("ruth_knock_done"):
					continue
				s.set_flag("ruth_knock_done")
			knocks.append(k)
			_dialogue(k)


func _act1() -> void:
	# Order: school, care home, hospital, home; then the week at home.
	if s.members["teen"]["where"] == "school":
		_go("school")
	_go("sorrel")
	_go("home")
	_go("hospital")
	_go("home")
	_dialogue("relay_radio", {"radio_state": ""})
	var guard := 0
	while s.day < Act1.LAST_DAY and guard < 40:
		guard += 1
		if s.day >= 1 and not s.flag("thaw_done"):
			t(20.0)
			_dialogue("thaw")
		if s.day >= 2 and String(s.quests.get("m2", {}).get("state", "")) != "done":
			t(20.0)
			_dialogue("lantern_meeting", {"day": str(s.day), "tap_state": "are dry" if s.day >= 3 else "still trickle"})
		Act1.wait_until(s, 3)
		_nights()
		Act1.wait_until(s, 0)
		_auto_moves()
		_m1()
		t(SEC_MENU)
	Act1.check_m1(s)
	_dialogue("day7")
	if s.flag("partner_stays"):
		s.members["partner"]["where"] = "home"
	Act1.check_m1(s)
