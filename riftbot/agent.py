"""Run a game from queue or practice start through settlement."""

import asyncio
from collections import deque
from time import monotonic

import httpx

from .mcp import McpClient, McpError, ToolError, TransientError
from .strategy import goals, observation

URGENT = {"arena", "contact", "downed", "destroyed", "storm", "order_ended", "arrived"}


class Commander:
    def __init__(
        self,
        mcp: McpClient,
        log,
        *,
        mode: str,
        opponents: int,
        model: str,
        version: str,
        brain=None,
    ):
        self.mcp, self.log, self.brain = mcp, log, brain
        self.mode, self.opponents = mode, opponents
        self.model, self.version = model, version
        self.connected, self.wake = asyncio.Event(), asyncio.Event()
        self.recent = deque(maxlen=8)
        self.practice_started = None
        self.joined = False
        self.last_orders: dict[str, dict] = {}
        self.next_model = 0.0
        self.model_choice: tuple[str, str] | None = None

    async def listen(self) -> None:
        while True:
            try:
                async for name, data in self.mcp.events("/mcp/stream"):
                    if name == "hello":
                        self.connected.set()
                        self.wake.set()
                        self.log("stream_open", api_version=data.get("api_version"))
                    elif name == "event":
                        kind = data.get("kind")
                        self.log(
                            "game_event", show=kind in ("arena", "match"), event=data
                        )
                        if isinstance(kind, str):
                            self.recent.append(kind)
                        if kind in URGENT:
                            self.wake.set()
            except (McpError, httpx.TransportError) as error:
                self.log("stream_error", error=str(error))
            finally:
                self.connected.clear()
            await asyncio.sleep(2)

    async def live_state(self, match_id: int) -> dict | None:
        try:
            state = await self.mcp.call("squad_status")
        except ToolError:
            # Settlement can happen between arena_status and squad_status.
            if not await self.same_match(match_id):
                return None
            raise
        arena = state.get("arena") or {}
        return (
            state
            if arena.get("id") == match_id
            and not arena.get("out")
            and state.get("status") == "playing"
            else None
        )

    async def same_match(self, match_id: int) -> bool:
        status = await self.mcp.call("arena_status")
        return (status.get("match") or {}).get("id") == match_id

    async def decide(self, match_id: int) -> None:
        state = await self.live_state(match_id)
        if state is None:
            return
        options = goals(state)
        if not options:
            return
        kinds = list(self.recent)
        metrics = {"input": 0, "output": 0}
        error_text = None
        started = monotonic()
        asked_model = (
            self.brain is not None and len(options) > 1 and started >= self.next_model
        )
        if asked_model:
            self.next_model = started + 12
            self.model_choice = None
            picture = observation(state)
            try:
                async with asyncio.timeout(7):
                    goal, reason, metrics = await self.brain.choose(
                        picture, options, kinds
                    )
                self.model_choice = (goal, reason)
            except Exception as error:  # noqa: BLE001 - keep the match running on provider or model failure
                error_text = type(error).__name__
            state = await self.live_state(match_id)
            if state is None:
                return
            options = goals(state)
            if not options:
                return

        if self.model_choice and self.model_choice[0] in options:
            goal, reason = self.model_choice
            source = "bedrock"
        else:
            goal = next(iter(options))
            source, reason = "rules", options[goal][0]

        active_orders = {
            unit["callsign"]: unit.get("order")
            for unit in state["squad"]
            if "callsign" in unit
        }
        orders = [
            order
            for order in options[goal][1]
            if (
                self.last_orders.get(order["unit"]) != order
                or active_orders.get(order["unit"]) != order["kind"]
            )
        ]
        if not orders and not asked_model:
            return

        applied = 0
        if orders:
            try:
                result = await self.mcp.call("squad_order", {"orders": orders})
            except ToolError:
                if not await self.same_match(match_id):
                    return
                raise
            applied = result["applied"]
            if applied == len(orders):
                self.last_orders.update((order["unit"], order) for order in orders)

        note = {
            "commander": self.mcp.params["commander"],
            "model": self.model,
            "trigger": source,
            "matchTime": state["time"],
            "seconds": round(monotonic() - started, 3),
            **metrics,
            "events": kinds,
            "orders": orders,
            "reason": reason,
        }
        if error_text:
            note["error"] = error_text
        self.log("decision", match=match_id, goal=goal, applied=applied, **note)
        try:
            await self.mcp.call("squad_note", {"note": note})
        except McpError as error:
            self.log("note_error", error=str(error))

    async def play_one(self) -> None:
        self.last_orders.clear()
        self.recent.clear()
        self.next_model = 0.0
        self.model_choice = None
        status = await self.mcp.call("arena_status")
        match = status.get("match")
        before = status.get("last_result")
        match_id = match["id"] if match else None
        reported_match = False
        if match and bool(match.get("practice")) != (self.mode == "practice"):
            raise McpError("账号正在另一种比赛中，请等该局结束后再运行")
        if self.mode == "practice":
            if status.get("queued"):
                raise McpError("账号已在积分赛队列，请先退出该队列")
            if match_id is None:
                started = await self.mcp.call(
                    "practice_start",
                    {
                        "opponents": self.opponents,
                        "model": self.model,
                        "version": self.version,
                    },
                )
                self.practice_started = match_id = started["match"]
        elif match_id is None and not status.get("queued"):
            self.joined = True
            await self.mcp.call(
                "arena_join",
                {"model": self.model, "version": self.version, "auto": False},
            )
            self.log("queued")

        queue_deadline = (
            monotonic() + status.get("settings", {}).get("fill_seconds", 20) + 60
        )
        while True:
            self.wake.clear()
            try:
                status = await self.mcp.call("arena_status")
                match = status.get("match")
                result = status.get("last_result")
                ranked_end = (
                    self.mode == "arena"
                    and result is not None
                    and result != before
                    and (match_id is None or result.get("match") == match_id)
                )
                practice_end = (
                    self.mode == "practice" and match_id is not None and not match
                )
                if ranked_end or practice_end:
                    self.practice_started = None
                    self.joined = False
                    self.log(
                        "match_end",
                        match=match_id or result["match"],
                        result=result if ranked_end else None,
                    )
                    return
                if match and (match_id is None or match["id"] == match_id):
                    match_id = match["id"]
                    if not reported_match:
                        self.log("match_start", match=match_id, mode=self.mode)
                        reported_match = True
                    if not match.get("out"):
                        await self.decide(match_id)
                elif match:
                    raise McpError(f"房间已切换到另一局（{match['id']}）")
                elif match_id is not None:
                    raise McpError(
                        f"积分赛第 {match_id} 局已离开房间，服务器没有返回结算"
                    )
                elif not status.get("queued") or monotonic() > queue_deadline:
                    raise McpError("积分赛排队已结束或超时，请检查事件流和服务器状态")
            except TransientError as error:
                self.log("connection_error", error=str(error))

            try:
                await asyncio.wait_for(self.wake.wait(), timeout=3)
                await asyncio.sleep(
                    0.8
                )  # Coalesce event bursts and stay below the order rate limit.
            except TimeoutError:
                pass

    async def cleanup(self) -> None:
        try:
            if self.practice_started is not None:
                if await self.same_match(self.practice_started):
                    self.log("practice_stop", **await self.mcp.call("practice_stop"))
            elif self.joined:
                self.log("arena_leave", **await self.mcp.call("arena_leave"))
        except McpError as error:
            self.log("cleanup_error", error=str(error))
