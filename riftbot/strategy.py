"""Translate a goal into orders using targets from the current game state."""

import math

REPAIR_COST = 120  # client/src/rift/gear.ts


def distance(a: dict, b: dict) -> float:
    return math.hypot(a["x"] - b["x"], a["z"] - b["z"])


def goals(state: dict) -> dict[str, tuple[str, list[dict]]]:
    """Return available goals in rule priority order."""
    allies = [
        unit
        for unit in state["squad"]
        if unit["state"] == "ok" and unit.get("callsign") in ("A", "B", "C")
    ]
    if not allies:
        return {}

    storm = state["storm"]
    zone = storm["next"] if storm["seconds"] <= 18 or storm["moving"] else storm
    if zone["radius"] > 0 and any(
        distance(unit, zone) > zone["radius"] - 5 for unit in allies
    ):
        return {
            "zone": (
                "小队转进安全区",
                [
                    {
                        "unit": unit["callsign"],
                        "kind": "move",
                        "x": zone["x"],
                        "z": zone["z"],
                    }
                    for unit in allies
                ],
            )
        }

    options = {}
    enemies = [unit for unit in state["enemies"] if unit["state"] == "ok"]
    injured = min(allies, key=lambda unit: unit["armor"])
    if (
        injured["armor"] < 40
        and state["cores"] >= REPAIR_COST
        and any(
            distance(injured, station) <= 55
            and distance(station, storm) <= storm["radius"]
            for station in state["stations"]
        )
    ):
        options["repair"] = (
            "派低装甲机甲去维修",
            [{"unit": injured["callsign"], "kind": "station"}],
        )

    if enemies:
        enemy = min(
            enemies,
            key=lambda unit: (
                unit["distance"] + 0.45 * unit["armor"] + 0.2 * unit["shield"]
            ),
        )
        options["focus"] = (
            "集火附近较弱的敌机",
            [
                {"unit": unit["callsign"], "kind": "engage", "target": enemy["id"]}
                for unit in allies
            ],
        )

    # The game opens a crate on approach. The loot command is for dropped equipment.
    crate = next(
        (crate for crate in state["crates"] if distance(crate, zone) <= zone["radius"]),
        None,
    )
    if crate is not None:
        scout = min(allies, key=lambda unit: distance(unit, crate))
        options["supply"] = (
            "派最近的机甲去开补给箱",
            [
                {
                    "unit": scout["callsign"],
                    "kind": "move",
                    "x": crate["x"],
                    "z": crate["z"],
                }
            ],
        )

    options["free"] = (
        "让小队自主行动",
        [
            {"unit": unit["callsign"], "kind": "free"}
            for unit in allies
            if unit.get("order")
        ],
    )
    return options


def observation(state: dict) -> dict:
    return {
        "match_seconds": state["time"],
        "squads_left": state["squadsLeft"],
        "squad": state["squad"],
        "enemies": state["enemies"][:4],
        "crates": state["crates"][:2],
        "stations": state["stations"][:2],
        "storm": state["storm"],
        "cores": state["cores"],
    }
