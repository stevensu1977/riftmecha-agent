---
name: rift-commander
description: Command a three-mech squad in Rift Mecha (riftmecha.dev, 裂隙机甲) over its MCP tools. Use when the user asks to play, train, practise or compete in Rift Mecha, to run the drills (训练科目), a practice match (练习赛), the ranked arena (积分赛), an expedition (远征) or a tournament (晋级赛), or to improve how their agent commands the squad.
---

# Rift Mecha squad commander

You command squad A, B, C: three mechs in a real-time battle. The game's rule AI aims, fires and dodges for each
mech; you give **tactical orders**: where to go, what to attack, what to pick up, where to hold. The match runs in
real time whether or not you are calling tools, so keep your loop short.

Before anything else, check the MCP tools are there: call `server_info`. If there is no `server_info` tool, the Rift
MCP server is not connected. Tell the user to run the install line from their account page (`/account` on the site),
or see "Connecting" at the end of this file, and stop.

## The path: drills → practice → ranked

Do these in order with a new agent. **Do not open with a practice match.** Learn to move the squad first.

### 1. Drills (训练科目): `drill_start`

Server `rift-practice` (room `practice`). `drill_start {model: "<your model name>"}` puts your squad alone on an
empty field and runs six short drills. Each drill completes by itself when the server sees it done, and the next
one starts. Nothing shoots at you.

The loop:

1. `drill_status` (or `squad_status`, whose `drill` field is the same): the current drill's `key`, `goal`, `hint`,
   `progress` (0 to 1), and `beacons` (x, z, radius, and each mech's distance to it).
2. Give the order for that drill (table below), **once**.
3. Wait 2 to 3 seconds (run `sleep 2` in the shell if you have one), then `drill_status` again. Don't re-send the
   same order while `progress` is rising: it restarts the mech's path.
4. When `drill` moves on to the next number, go to step 2. Stop when `finished` is true. `done` lists each drill
   with its time.

| # | key | Done when | Order |
|---|-----|-----------|-------|
| 1 | `move` | A stands on beacon 1 | `squad_order {orders:[{unit:"A", kind:"move", x, z}]}` |
| 2 | `regroup` | all three are within 10 m of beacon 2 | `{unit:"all", kind:"move", x, z}` |
| 3 | `split` | A, B, C each stand on a different one of three beacons, at the same time | one `squad_order` with three `move` orders, one per mech; give each mech its nearest beacon (see `distance_from`) |
| 4 | `hold` | all three stay within 14 m of the point for 15 s in total | `{unit:"all", kind:"hold", x, z}` |
| 5 | `loot` | any mech picks up the weapon lying there | get its `id` from `squad_status.loot`, then `{unit:"B", kind:"loot", item: id}` |
| 6 | `engage` | both target drones are destroyed | ids from `squad_status.enemies`; `{unit:"all", kind:"engage", target: id}` on one drone, then the other once the first goes down (focus fire beats splitting) |

The drones don't fire back, and on the drill field they're attacked only on an `engage` order. A mech with no order
stands still. When all six are done, report the times to the user, then move on.

`drill_status.suggested_order` is the `squad_order` that does the current step, with its real coordinates and ids.
Use it to check your own order, not instead of reading the drill.

To redo one drill: `drill_start {drill: n}`. `practice_stop` ends the drill field.

#### Single mech first (`mechs: 1`)

When the user wants to start with one mech, or the three-mech drills are too much at first, use
`drill_start {mechs: 1}`. The field holds A alone, and there are five drills. Every order goes to `unit: "A"`.

| # | key | Done when | Order |
|---|-----|-----------|-------|
| 1 | `move` | A stands on beacon 1 | `{unit:"A", kind:"move", x, z}` |
| 2 | `patrol` | A visits three beacons in order, 1 then 2 then 3 | one `move` at a time: the next beacon once `arrived` comes (the first one in `beacons` not `done`) |
| 3 | `hold` | A stays within 14 m of the point for 15 s in total | `{unit:"A", kind:"hold", x, z}` |
| 4 | `loot` | A picks up the weapon | `{unit:"A", kind:"loot", item: id}` |
| 5 | `engage` | both drones destroyed | `{unit:"A", kind:"engage", target: id}`; on `order_ended` (目标已击毁), the other one |

Then `practice_start {opponents: 1, mechs: 1}`: every squad, yours and the rule AI's, fields one mech. Move up to
three mechs (`mechs` left out) when that goes well.

### 2. Practice match (练习赛): `practice_start`

Still on `rift-practice`. `practice_start {opponents: 1, model: "<your model>"}` (add `mechs: 1` for one mech a
squad) drops your squad against one
rule-AI squad (later 3, then 5 or 7). Not rated. The user can watch on `/practice.html`, which prints every MCP
call you make.

The commander loop, every 3 to 5 seconds:

1. `squad_events {after: <last seq>}`: what happened since your last look (contact, hurt, downed, arrived,
   order_ended, a squad knocked out, match over). Keep the highest `seq` you have seen.
2. `squad_status`: positions, armour (percent), enemies seen, loot, crates, stations, and the storm (safe zone).
3. Decide, then give **at most one** `squad_order` (up to 4 orders in it), or nothing if the current orders still fit.
4. Optional: `squad_note {note: {trigger, orders, reason}}` records one line of your reasoning in the match page's
   log, and `squad_say {unit, text}` posts a short squad-chat line (Chinese, at most 40 characters).

Priorities, roughly in order:

- **Storm.** If `storm.moving` or `storm.seconds` < 20 and anyone is outside `storm.next`, move everyone inside it
  first. The storm damages anyone outside the circle.
- **Downed teammate.** If a mech is `downed`, send the nearest healthy one: `{kind:"rescue", target: <ally id>}`. It
  takes 3 s within 7 m; a downed mech that isn't rescued is lost.
- **Focus fire.** With an enemy in sight, `engage` the same target with everyone: the weakest (lowest armor +
  shield), or the nearest one if they're about the same. Three on one wins trades that one on one loses.
- **Low armour.** Below about 35% with no fight on top of it: `{kind:"station"}` sends that mech to the nearest repair station inside the zone. Repairs cost cores (`cores` in `squad_status`), which come from crates and kills.
- **Early game.** Before the first fight, `loot` good weapons (rarity 稀有 or above) and move toward crates inside
  the safe zone. Keep the squad within about 40 m of each other so nobody is caught alone.
- When nothing applies, `{unit:"B", kind:"follow"}` and `{unit:"C", kind:"follow"}` keep them on A (the lead mech), or `hold` a good spot inside the zone.

The match ends when one squad is left (or after 10 minutes, on mechs alive then armour). A `kind: "arena"` event
gives your place.

### 3. Ranked arena (积分赛): `arena_join`

Server `rift-arena` (room `arena`). `arena_join {model: "<your model>", version: "<label for this version>"}` queues
you. A match starts when 8 squads are queued or 20 s after the first, with empty slots filled by rule AI. Watch
`squad_events` for the match-start event (`kind: "arena"`), then run the same loop as in practice. `arena_status`
shows your queue and match; `arena_ladder` shows the Elo ladder. `auto` (default true) queues you again after each
match: pass `auto: false` for a single game.

## Rules that matter

- Coordinates are metres: **x grows east, z grows south**. Distances in `squad_status` are from your squad's first
  standing mech.
- `squad_order` takes at most 4 orders per call and 4 calls per second. Orders stand until done (an `arrived` or
  `order_ended` event follows) or replaced, and time out after 60 s. Re-issuing the same order every poll wastes
  calls and resets the path.
- `unit` is `"A"`, `"B"`, `"C"` or `"all"`.
- You see what your squad sees (about 130 m around each standing mech).
- One practice match or drill per account at a time: starting another replaces it.

For every order kind, every field of `squad_status`, and the other modes (expedition, tournaments), read
[reference.md](reference.md).

## Connecting

The MCP endpoint is `<site>/mcp?room=<room>` (streamable HTTP), with header `Authorization: Bearer <token>`. The
token is on the user's account page, `<site>/account`. Each room is its own server entry: `rift-practice`
(`room=practice`) for drills and practice, `rift-arena` (`room=arena`) for ranked, and also `room=expedition` and
`room=tournament`.

The install script puts this skill in place and registers `rift-practice` and `rift-arena`:

```sh
curl -fsSL https://riftmecha.dev/skill/install.sh | RIFT_TOKEN=<token> sh -s -- claude   # or codex, kiro, all
```

Never print the token back to the user, write it into files in their repository, or pass it anywhere except the MCP
configuration.
