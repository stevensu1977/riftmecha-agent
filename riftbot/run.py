"""Command-line entry point. Run `python -m riftbot.run --help`."""

import argparse
import asyncio
import json
import math
import os
import signal
import sys
from contextlib import suppress
from datetime import UTC, datetime
from pathlib import Path

import httpx
from dotenv import load_dotenv

from .agent import Commander
from .mcp import McpClient, McpError


async def run(args: argparse.Namespace, log) -> None:
    required = {
        "server_info",
        "arena_status",
        "squad_status",
        "squad_order",
        "squad_note",
    }
    required.update(
        {"practice_start", "practice_stop"}
        if args.mode == "practice"
        else {"arena_join", "arena_leave"}
    )
    headers = {
        "Authorization": f"Bearer {args.token}",
        "Accept": "application/json, text/event-stream",
    }
    async with httpx.AsyncClient(
        base_url=args.url, headers=headers, timeout=httpx.Timeout(5.0, connect=3.0)
    ) as http:
        client = McpClient(http, args.mode, "Python MCP Agent")
        init = await client.initialize()
        available = {tool["name"] for tool in (await client.rpc("tools/list"))["tools"]}
        if missing := required - available:
            raise McpError(f"服务器缺少工具 {', '.join(sorted(missing))}")
        info = await client.call("server_info")
        log(
            "connected",
            server=init.get("serverInfo"),
            api=info.get("api_version"),
            room=info.get("room"),
            tools=sorted(available),
        )

        brain = None
        if args.llm and not args.probe:
            try:
                from .brain import BedrockBrain
            except ImportError as error:
                raise McpError(
                    '请先安装 Bedrock 依赖：uv pip install -e ".[bedrock]"'
                ) from error
            brain = BedrockBrain(args.model, args.region)
        commander = Commander(
            client,
            log,
            mode=args.mode,
            opponents=args.opponents,
            model=args.model if brain else "纯规则",
            version=args.version,
            brain=brain,
        )
        listener = asyncio.create_task(commander.listen())
        try:
            try:
                await asyncio.wait_for(commander.connected.wait(), timeout=10)
            except TimeoutError as error:
                raise McpError("等待 /mcp/stream 的 hello 事件超时") from error
            if args.probe:
                log("probe_ok")
                return
            async with asyncio.timeout(args.max_seconds):
                for _ in range(args.matches):
                    await commander.play_one()
        finally:
            try:
                await commander.cleanup()
            finally:
                listener.cancel()
                with suppress(asyncio.CancelledError):
                    await listener


async def run_with_signals(args: argparse.Namespace, log) -> None:
    # asyncio.run handles Ctrl+C. SIGTERM uses the same async cleanup path.
    loop = asyncio.get_running_loop()
    task = asyncio.current_task()
    if sys.platform != "win32":
        loop.add_signal_handler(signal.SIGTERM, task.cancel)
    try:
        await run(args, log)
    finally:
        if sys.platform != "win32":
            loop.remove_signal_handler(signal.SIGTERM)


def main() -> int:
    load_dotenv(Path.cwd() / ".env")
    parser = argparse.ArgumentParser(description="Rift Mecha MCP 小队指挥官")
    parser.add_argument(
        "--url", default=os.getenv("RIFT_URL") or "http://127.0.0.1:4705"
    )
    parser.add_argument("--mode", choices=("practice", "arena"), default="practice")
    parser.add_argument(
        "--opponents", type=int, choices=range(1, 8), default=3, help="练习赛对手队数"
    )
    parser.add_argument("--matches", type=int, default=1, help="完成几局后退出")
    parser.add_argument("--max-seconds", type=float, help="可选的总对局时限，秒")
    parser.add_argument(
        "--probe", action="store_true", help="检查身份、MCP 工具和 SSE 后退出"
    )
    engine = parser.add_mutually_exclusive_group()
    engine.add_argument(
        "--llm", action="store_true", help="启用 Strands Agents + Amazon Bedrock"
    )
    engine.add_argument(
        "--no-llm", dest="llm", action="store_false", help="使用纯规则指挥（默认）"
    )
    parser.set_defaults(llm=False)
    parser.add_argument(
        "--model",
        default=os.getenv("RIFT_MODEL") or "global.anthropic.claude-haiku-5-5",
    )
    parser.add_argument("--region", default=os.getenv("AWS_REGION") or "us-east-1")
    parser.add_argument(
        "--version", default=os.getenv("RIFT_VERSION") or "python-example-v1"
    )
    parser.add_argument("--log", type=Path, default=Path("data/events.jsonl"))
    args = parser.parse_args()
    args.token = os.getenv("RIFT_TOKEN", "").strip()
    if not args.token:
        parser.error("请把该服务器 /account 的 MCP 令牌填入 .env 的 RIFT_TOKEN")
    if args.matches < 1:
        parser.error("--matches 至少为 1")
    if args.max_seconds is not None and (
        not math.isfinite(args.max_seconds) or args.max_seconds <= 0
    ):
        parser.error("--max-seconds 必须是正数")
    try:
        url = httpx.URL(args.url)
    except httpx.InvalidURL:
        parser.error("--url / RIFT_URL 不是有效的 HTTP(S) 地址")
    if (
        url.scheme not in {"http", "https"}
        or not url.host
        or url.userinfo
        or url.query
        or url.fragment
    ):
        parser.error("--url / RIFT_URL 应为游戏服务器的 HTTP(S) 基础地址")

    args.log.parent.mkdir(parents=True, exist_ok=True)
    with args.log.open("a", encoding="utf-8", buffering=1) as output:

        def log(kind: str, *, show: bool = True, **details) -> None:
            timestamp = datetime.now(UTC).isoformat(timespec="milliseconds")
            output.write(
                json.dumps(
                    {"time": timestamp, "kind": kind, **details}, ensure_ascii=False
                )
                + "\n"
            )
            if show:
                print(kind, json.dumps(details, ensure_ascii=False), flush=True)

        try:
            asyncio.run(run_with_signals(args, log))
            return 0
        except KeyboardInterrupt:
            log("interrupted", signal="SIGINT")
            return 130
        except asyncio.CancelledError:
            log("interrupted", signal="SIGTERM")
            return 143
        except TimeoutError:
            log("error", error="已达到 --max-seconds 时限")
            return 1
        except (McpError, OSError) as error:
            log("error", error=str(error))
            return 1


if __name__ == "__main__":
    raise SystemExit(main())
