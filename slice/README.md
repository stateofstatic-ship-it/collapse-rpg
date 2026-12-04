# Stopped Clocks vertical slice (gray box)

Phase 2 of the plan: Act 0 "The Long Autumn" (condensed to 8 weeks), Day Zero, and
Act 1 "Gather" of Stopped Clocks (F4), in Godot 4.7.2 with GL Compatibility, a 0.67
world render scale and a 30 fps cap. Art is the device-test gray box, not target art.

## Play it

- **Android:** install `stopped-clocks-slice.apk` (debug-signed, package
  `com.collapserpg.slice`, installs beside the device-test apps).
- **Linux:** `chmod +x stopped-clocks-slice.x86_64 && ./stopped-clocks-slice.x86_64`.
- Touch: tap once to preview a move or target, tap again to commit. Keyboard: arrows
  or WASD move, Enter confirms; in a fight Tab cycles foes, F/G quick or aimed shot,
  C Call Out, B Take a Breath, Enter ends the turn.
- Camera on the town map and in fights: pinch to zoom, drag one finger to look
  around, twist two fingers to turn the map a quarter turn. With a mouse: wheel
  zooms, drag pans, Q / R (or [ / ]) turn, + / - zoom, Home finds you. The buttons
  on the right do the same. Buildings, trees and cars fade when they hide you,
  a fighter or the tile you picked.
- The game saves after every dialogue and on **Save**. At the end, the summary screen
  shows a report with **Copy report**: paste it back so real play minutes per segment
  can be compared with the bot's estimate.

## What is in it

- Family setup: names, roll, gender, pronouns, heritage preset, the kids' word for
  each adult; hero attributes, two specialties, job and traits.
- Thimbleberry Court is a cul-de-sac: one road in, a turnaround circle, nine
  one-story houses with driveways, cars, lawns, fenced back yards, Douglas firs and
  fall maples. Houses are 3D renders, one image per map turn, with the garage and
  front door facing the street: `pip install bpy`, then
  `python3 tools/render_houses.py [samples] [look ...]` (assets/houses/, Cycles on
  the CPU, about 6 s per image at 32 samples; run `godot --headless --import` after).
  Cars work the same way: `python3 tools/render_cars.py [samples] [kind ...]`
  (assets/cars/: sedan, the '90s rig, the 1968 pickup, a modern pickup), parked
  nose to the street along each driveway. Houses and cars are drawn in 64 px
  columns, each sorted by its own front edge, so a car beside a house and a person
  behind one both draw in the right order on every map turn.
  Yard and street props are 3D renders too: `python3 tools/render_props.py [samples] [kind ...]`
  (assets/props3d.png and props3d.json: firs, maples, hedges, shrubs, picket fences,
  mailboxes, bins, street lamps, the bus stop, a hoop, a bike, a yard-sale sign,
  pumpkins, and the story objects: the cookout table, the dead freezer, the radio
  shelf, Ruth's lantern, crates). Frames are cropped and packed into one sheet
  (2048 x 784, about 1.5 MB as ASTC). Mailboxes, bins, lamps and the like turn to
  face the nearest road. Each prop's ground shadow is baked separately at half size
  and drawn under people and buildings, so a tree never darkens a roof behind it.
  People are 3D renders of real human meshes: `python3 -I tools/render_people.py [samples] [look ...]`
  builds each of the 24 looks from MakeHuman's open base mesh (morphed per person for
  age, build and face), its clothes, hair and skeleton, then poses and renders it.
  The MakeHuman files are read as data only (`tools/mh.py` parses the .obj, .target,
  .mhclo, rig and .bvh files; `tools/mhbuild.py` skins and poses with numpy; none of
  their code runs) and are not in this repo: check out makehumancommunity/makehuman,
  makehumancommunity/mpfb2 and dmaugis/makehuman-py3-assets under one folder and
  point `MH_ROOT` at it. Only the renders ship. MakeHuman's licence releases its
  assets as CC0 and claims nothing over renders; the clothes, hair and poses here came
  from the dmaugis mirror, whose files still carry 2016 AGPL headers, so confirm they
  match the current CC0 packs before a store release. Skin, cloth and hair are
  procedural materials; lips, lids, nails and eyes use MakeHuman's own masks.
  Every named neighbour is their own person (Ruth's oxygen line and card box, Arlo's
  mug, Teo's coax and tool belt, Inez's handheld, Hank's straw hat, Dell's cap,
  Hollis's shop apron) and so is everyone you can end up fighting. A neighbour has a
  standing pose and a second one, six frames from the first to the second (a gesture).
  Someone you fight has a stance and their own six-frame attack, posed frame by frame
  and played once: a lunge and slash for the knives, an overhead bar, a two-handed pry
  bar, a wild punch, a pistol coming up. `people.json` names the frame the blow lands
  on, and the fight times the damage number to it. The hero (three builds, picked by the gender
  on the family screen) and anyone who moves in a fight also have an 11-frame walk
  from MakeHuman's motion-captured cycle. Sheets are 8 facings by those columns at
  twice screen size, trimmed per look (`assets/people/people.json` holds each
  look's cell size, foot point, layers and animations; `game/person.gd` draws them).
  Whatever someone holds is built in the frame of their closed fist with the fingers
  wrapped to its size, and before a frame renders any hand, forearm or held thing that
  ended up inside a body, clothes or a prop is moved back out along the surface.
  `render_people.py check` runs that over every frame and lists anything left in. It
  also follows the bone of each upper arm and forearm and lists an arm that passes
  through the body, through the other arm or through something carried (`CHECK_LIMBS=1`
  lists the lesser overlaps too). It measures how far each forearm is turned against
  its own elbow hinge as well (0 thumb up, -90 palm to the biceps, +90 palm away) and
  flags one turned past 100 degrees, which no forearm does; a posed key that asks for
  more is let off by swinging its elbow round (`ease_elbow`). It must end
  "0 left in, 0 arms through, 0 forearms over-turned".
  A forearm's turn is spread along its length when the mesh is skinned
  (`mhbuild.Human.skinned`): blended between two bones, a turned forearm collapsed to
  under half its width at the cuff.
  `hands` renders close-ups of each hand, which is where a badly held thing shows.
  The family are layered (skin, outfit, item) so the family screen can tint skin.
  The hero and the family fight too. The hero's attack follows the weapon the rules put
  in their hands (`Person.arm`): a Micro 9 fired two-handed, a scoped bolt-action
  hunting rifle carried at port arms and mounted with the eye behind the scope, or the
  pry bar brought over the shoulder. The rifle has a one-piece sporter stock, which has
  no grip standing under it: the hand closes round the wrist of the stock behind the
  bolt with the wood lying aslant across the palm, the left elbow hangs under the rifle
  with the fore-end in the cup of that hand, the right elbow sits about level when it is
  mounted, the butt is
  pulled into the shoulder (it may sink 3 cm into a coat, `h.soft`) and the neck leans
  until the eye is behind the scope with the cheek beside the comb (`cheek`). A handgun or a bar while standing and walking is
  one more item sheet over the unarmed hero (those frames are posed identically); the
  rifle takes both hands, so it has its own. The partner throws a straight right from
  a guard, the teen swings the hand that is not holding the phone, and the elder brings
  the cane down. A blow thrown by hand comes from the ground up (`footing`, in `jab`,
  `swing_fist`, `chop`, `cane_blow`, the foes' knife `slash` and the two-handed bar
  `smash`): it is wound up in a staggered stance with the
  weight on the rear foot and the hips and shoulders turned away; the foot opposite the
  striking hand strides in; the hips open first and the shoulders are dragged round
  after them; the rear foot turns on its ball with the heel up as the blow lands, and
  each knee points where its foot points. `footing` takes the pelvis (where its middle
  is, how far it has turned) and, for each foot, where its ball stands, how far the toes
  are turned out and how high the heel is; the game holds the wound-up frame a moment so
  it reads. The Micro 9 is black and drawn a
  quarter longer and taller than life, because at true size it is ten pixels of sprite.
  Something held in both hands is taken out of the body as a whole by
  its own pose, so the second hand never leaves it. `people.json` lists the hero's
  weapons under `arms`. `python3 tools/people_preview.py assets/people <out dir> family`
  draws the review GIFs in `docs/art-people/` from the packed sheets, picking sheets
  the way `Person` does.
  Ground shadows are split into their own half-size sheets and normal maps are half
  size too, which keeps the sheets small without touching the colour detail.
  Colour and normal sheets are atlases: a compressed texture costs the same per pixel
  empty or full, and most of a grid cell is empty, so `pack` cuts each frame to what is
  drawn in it and lays the pieces close (`atlas_pack`). `assets/people/atlas.json` lists,
  per sheet, six numbers a frame (x, y, w, h in the atlas, then where that corner was in
  its grid cell); `Person` draws a listed sheet by those regions and anything not listed
  as a plain grid. No pixel of a frame changes. `render_people.py atlas` converts grid
  sheets in place, and `PEOPLE_GRID=1` makes `pack` write plain grids.
  `render_people.py faces` renders the dialogue-box faces (512 x 600 close-ups), `lineup` and `portraits`
  make review images, `info` prints each look's height and frame fit, and `pack`
  re-packs from the cache (`tools/.people_cache`, not in git). A full render is about
  an hour at 48 samples as four single-threaded processes
  (`PEOPLE_THREADS=1 PEOPLE_RESUME=1 PEOPLE_NOPACK=1`, then one `pack`).
  `PEOPLE_COLS=17,18,...` renders only those columns (an attack that changed, say), and
  `pack` leaves alone any sheet whose frames are not all in the cache. After packing, set `mipmaps/generate=true` in
  `assets/people/*.png.import` and run `godot --headless --import --path .` again.
  The old gray-box sheet (`tools/make_suburb.py`, assets/suburb.png) is only a
  fallback for kinds with no render and is left out of exports. The
  layout and every door and task spot come from `tools/make_content.py`, which
  fails the build if any spot is blocked or unreachable.
- Act 0 street: each week starts on your street, not in a menu. Walk to places to
  do things: your car (shopping runs), garage (projects, Go Kit), mailbox (the
  news board), bus stop (classes, work, trips out), front door (family, the fridge
  card, end the week, or every activity as one list). An orange "!" marks this
  week's task, and each one teaches a system: week 2 Ruth's phone chain (skill
  checks) and Quan's card (Medicine), week 3 Arlo's practice range (the fight
  screen, cover, aimed shots), week 5 finding your child and the dog in the dark
  after the storm (sight radius), week 6 Teo's shielding bag (sealing gear in the
  garage), week 7 the blackout drill (rally cards), week 8 Inez's radio (the news
  board). Porch visits build trust with each household.
- Act 0 planner: weekly blocks, money and a card limit, lead-time orders, the
  fridge card (Bedrock 7), the Signal Board with checks and a posterior, four set
  scenes (cookout walk, Pump Four, the Blow, the Eve).
- Prep for vehicles: buy the Rig ('90s 4x4) or Old Iron (1968 truck), load it by
  weight, harden it (tarp, battery off, ferrite chokes, inline suppressors with an
  Electronics 50 gate that can backfire, a surge plug that does nothing), Seal the
  Spares in a shielded bag, Power Kit. A tarp gives nothing to small gear inside.
- Gear Run catalog (Act 0 kit): 47 items in eight aisles (food, water, warmth and
  cooking, power, medical, radio and electronics, vehicle and tools, defense), every
  piece of prep90's Go Kit table and the owner's real vehicle loadout under generic
  names. Each item has a price (rough 2020s US retail, hypothesis), a weight, a
  "Fridge card" or "A bet" label and a plain-words card on what really works
  (`works`: yes, catch or no; the UV wand, the induction plate and the EMF meter
  are the honest no's). Records with a `price` in `content/items.json` are the
  catalog; `_sources` holds the checks behind the cards. A Gear Run is one block for
  up to six kinds of item, any number of each. Jugs, buckets and bags count toward
  the fridge card wherever they sit, the Go Kit vehicle included.
- Paying for a kit: Take Out the Second ($12,000 home-equity loan; prep90 allows up to $15,000, set so a buyer of the owner's whole loadout ends Act 0 tight, signed by the
  partner at Buy-in 60, $150 a week back from week 6) and Call In Sick (a fourth
  block, twice at most, Job standing -15), both from prep90.
- Garage: Load everything that fits, Unload everything, the loaded kit's value
  against prep90's $9,000 to $11,000, and the Shield Test (free with a radio or
  phone, once a week, tarp only): "Blocks Wi-Fi, Leaks AM", Buy-in +2 and Strain -5,
  never a change to the loss roll.
- The owner's additions (2026-12-04): night vision (the one price the owner gave,
  $700; `price_source: "Prime"`), Faraday bags (three more sealed devices, no Seal
  the Spares needed), laser dry-fire trainers (unlock Dry-Fire Practice: Firearms +5,
  no rounds, no Profile, three times at most), camera drones, 1,024 Wh and 860 Wh
  battery packs, 200 W and 110 W panels, a spotting scope and a case of 1,000
  rounds. Every price but night vision is a guess.
- What the kit does in Act 1: sealed beans, rice and lentils are a separate
  "staples" ledger eaten only with a fire (the wood stove, or the camp stove and
  propane); a 20 lb cylinder is 40 cook-days, 120 with a thermal cooker; wool halves
  the Strain of a cold night; plates worn after the flash add Profile +3 (the fight
  rule for plates lives in `core/combat.gd`); working night vision gives 6 tiles of
  night sight with no light and a quiet way to see off the night break-in; on Walt's
  atlas a drone scouts a place within 5 miles (finds family there, spends one of three
  batteries, Profile +1, recharged overnight by any working station, pack or panel)
  and a spotting scope does the same within 1.5 miles by day for nothing.
- Day Zero: the flash rolls every device (post-2005 vehicles 95% Dead, all other
  unshielded electronics 75%, Old Iron 10%, panels and sealed gear 5%; survivors are
  Worn), then a dark walk off TV Highway at 2 tiles of sight.
- Act 1: six-hour watches, a world map with foot, bicycle and running-vehicle travel,
  M1 Gather (school, Sorrel House, the West Hills, the hospital), night knocks set by
  Profile, the daily household ledger, M2 the lantern meeting, Day 7.
- Fights: AP, cover, quick and aimed shots, Call Out, Take a Breath, morale, parley,
  and every downed foe resolved as treat or leave.

## Checks

```
godot --headless --path . -s tests/smoke.gd          # core rules
godot --headless --path . -s tests/kit.gd            # Act 0 kit: catalog, Gear Run, Second, garage, Act 1 kit rules
godot --headless --path . -s tests/bot.gd -- --seeds=4   # 5 personas x seeds, pacing model, Bedrock gates
# add --detail for one full run per persona; BOT_TRACE=<persona> prints Buy-in, Bedrock, money and Profile each week
python3 tools/make_content.py                         # rebuild content JSON and lint dialogue
```
Screenshots: `godot --path . -- --shot=<family|planner|court|tvhwy|worldmap|battle|garage|summary|hub|hub3|hub7|blow|drill|range|board>:<out.png>`.
Weekly task check: `HUB_TEST=1 godot --path . -- --bot --shot=hub:/tmp/h.png` prints `HUBTEST {...}` with every task true.
