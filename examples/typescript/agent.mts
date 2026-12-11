// Node.js 22.12+ runs this file directly using type stripping.
import { get as httpGet, type IncomingMessage } from "node:http";
import { get as httpsGet } from "node:https";
import { parseArgs } from "node:util";
import { setTimeout as delay } from "node:timers/promises";

type Mode = "practice" | "arena";
type Point = { x: number; z: number };
type Match = { id: number; practice: boolean; out: boolean };
type Standing = { match: number; place: number; of: number; delta: number };
type ArenaStatus = {
  match?: Match;
  queued: boolean;
  last_result?: Standing;
  settings: { fill_seconds: number };
};
type SquadStatus = {
  arena: Match;
  status: string;
  time: number;
  squad: { callsign: string; state: string; order?: string }[];
  enemies: { id: number; distance: number; armor: number; shield: number }[];
  crates: Point[];
  storm: Point & { playerOutside: boolean; next: Point };
};
type Order = { unit: string } & ({ kind: "engage"; target: number } | ({ kind: "move" } & Point));
type GameEvent = { kind?: string; text?: string };

const MODEL = "纯规则";

class ToolError extends Error {}

class Mcp {
  private id = 0;
  readonly commander = "TypeScript MCP Agent";
  private base: URL;
  private token: string;
  private room: Mode;

  constructor(base: URL, token: string, room: Mode) {
    this.base = base;
    this.token = token;
    this.room = room;
  }

  private endpoint(path: string) {
    const url = new URL(path, this.base);
    url.search = new URLSearchParams({ room: this.room, commander: this.commander }).toString();
    return url;
  }

  async rpc<T>(method: string, params: object = {}, notification = false): Promise<T> {
    const id = ++this.id;
    const message = notification ? { jsonrpc: "2.0", method, params } : { jsonrpc: "2.0", id, method, params };
    const response = await fetch(this.endpoint("/mcp"), {
      method: "POST",
      headers: {
        "Authorization": `Bearer ${this.token}`,
        "Accept": "application/json, text/event-stream",
        "Content-Type": "application/json",
      },
      body: JSON.stringify(message),
      signal: AbortSignal.timeout(5000),
      redirect: "error",
    });
    if (!response.ok) throw new Error(`MCP HTTP ${response.status}`);
    if (notification) return undefined as T;
    const body = await response.json();
    if (body.jsonrpc !== "2.0" || body.id !== id) throw new Error("无效的 JSON-RPC 响应");
    if (body.error) throw new Error(`${method}: ${body.error.message}`);
    return body.result as T;
  }

  async tool<T>(name: string, args: object = {}): Promise<T> {
    const result = await this.rpc<{ content: { type: string; text: string }[]; isError?: boolean }>(
      "tools/call", { name, arguments: args },
    );
    const text = result.content.filter(item => item.type === "text").map(item => item.text).join("\n");
    if (result.isError) throw new ToolError(`${name}: ${text}`);
    return JSON.parse(text) as T;
  }

  async stream(signal: AbortSignal, onEvent: (name: string, data: GameEvent) => void) {
    const url = this.endpoint("/mcp/stream");
    const get = url.protocol === "https:" ? httpsGet : httpGet;
    const response = await new Promise<IncomingMessage>((resolve, reject) => {
      // Give the long-lived stream its own socket so aborting releases it immediately.
      const request = get(url, {
        headers: { "Authorization": `Bearer ${this.token}`, "Accept": "text/event-stream" },
        signal,
        agent: false,
      }, resolve);
      request.on("error", reject);
      request.setTimeout(35_000, () => request.destroy(new Error("SSE 读取超时")));
    });
    try {
      if (response.statusCode !== 200 || !response.headers["content-type"]?.startsWith("text/event-stream")) {
        throw new Error(`SSE HTTP ${response.statusCode}`);
      }
      response.setEncoding("utf8");
      let buffer = "";
      let event = "message";
      let data: string[] = [];
      for await (const chunk of response) {
        buffer += chunk;
        let end: number;
        while ((end = buffer.indexOf("\n")) >= 0) {
          const line = buffer.slice(0, end).replace(/\r$/, "");
          buffer = buffer.slice(end + 1);
          if (line === "") {
            if (data.length) onEvent(event, JSON.parse(data.join("\n")));
            event = "message";
            data = [];
          } else if (line.startsWith("event:")) {
            event = line.slice(6).replace(/^ /, "");
          } else if (line.startsWith("data:")) {
            data.push(line.slice(5).replace(/^ /, ""));
          }
        }
      }
    } finally {
      response.destroy();
    }
  }
}

function decide(state: SquadStatus): { reason: string; orders: Order[] } {
  const squad = state.squad.filter(unit => unit.state === "ok");
  if (state.storm.playerOutside) {
    const { x, z } = state.storm.next;
    return { reason: "进入安全区", orders: squad.map(({ callsign }) => ({ unit: callsign, kind: "move", x, z })) };
  }
  const score = (unit: SquadStatus["enemies"][number]) => unit.distance + 0.45 * unit.armor + 0.2 * unit.shield;
  const enemy = [...state.enemies].sort((a, b) => score(a) - score(b))[0];
  if (enemy) {
    return { reason: "集火附近敌机", orders: squad.map(({ callsign }) => ({ unit: callsign, kind: "engage", target: enemy.id })) };
  }
  const [scout] = squad;
  const [crate] = state.crates;
  return scout && crate
    ? { reason: "前往补给箱", orders: [{ unit: scout.callsign, kind: "move", x: crate.x, z: crate.z }] }
    : { reason: "队伍自主行动", orders: [] };
}

function log(kind: string, data: object = {}) {
  console.log(JSON.stringify({ time: new Date().toISOString(), kind, ...data }));
}

async function run(mode: Mode, client: Mcp, opponents: number, version: string, probe: boolean, stop: AbortController) {
  const { signal } = stop;
  const required = [
    "arena_status", "squad_status", "squad_order", "squad_note",
    ...(mode === "practice" ? ["practice_start", "practice_stop"] : ["arena_join", "arena_leave"]),
  ];
  const init = await client.rpc<{ serverInfo: object }>("initialize", {
    protocolVersion: "2025-06-18", capabilities: {}, clientInfo: { name: "riftmecha-typescript", version: "0.1.0" },
  });
  await client.rpc("notifications/initialized", {}, true);
  const { tools } = await client.rpc<{ tools: { name: string }[] }>("tools/list");
  const missing = required.filter(name => !tools.some(tool => tool.name === name));
  if (missing.length) throw new Error(`服务器缺少工具 ${missing.join(", ")}`);
  log("connected", { server: init.serverInfo, room: mode });

  const { promise: ready, resolve: onHello } = Promise.withResolvers<void>();
  let wake: AbortController | undefined;
  const listener = (async () => {
    while (!signal.aborted) {
      try {
        await client.stream(signal, (name, data) => {
          if (name === "hello") {
            log("stream_open");
            onHello();
          } else if (name === "event") {
            log("game_event", { event: data });
            if (data.kind && ["arena", "contact", "downed", "storm", "order_ended"].includes(data.kind)) wake?.abort();
          }
        });
      } catch (error) {
        if (!signal.aborted) log("stream_error", { error: String(error) });
      }
      await delay(2000, undefined, { signal }).catch(() => undefined);
    }
  })();

  let started: number | undefined;
  let joined = false;
  try {
    const readyTimer = new AbortController();
    try {
      await Promise.race([
        ready, delay(8000, undefined, { signal: AbortSignal.any([signal, readyTimer.signal]) }).then(() => {
          throw new Error("等待 SSE hello 超时");
        }),
      ]);
    } finally {
      readyTimer.abort();
    }
    signal.throwIfAborted();
    if (probe) {
      log("probe_ok");
      return;
    }

    const initial = await client.tool<ArenaStatus>("arena_status");
    if (initial.match && initial.match.practice !== (mode === "practice")) throw new Error("账号正在另一种比赛中");
    if (mode === "practice" && initial.queued) throw new Error("账号正在积分赛队列");
    let matchId = initial.match?.id;
    const enrollment = { model: MODEL, version };
    signal.throwIfAborted();
    if (matchId === undefined && mode === "practice") {
      const result = await client.tool<{ match: number }>("practice_start", { opponents, ...enrollment });
      matchId = started = result.match;
    } else if (matchId === undefined && !initial.queued) {
      joined = true;
      await client.tool("arena_join", { auto: false, ...enrollment });
      log("queued");
    }

    const queueDeadline = Date.now() + (initial.settings.fill_seconds + 60) * 1000;
    const sent = new Map<string, string>();
    let reported = false;
    while (!signal.aborted) {
      const status = await client.tool<ArenaStatus>("arena_status");
      const result = status.last_result;
      const rankedEnd = mode === "arena" && result && result.match !== initial.last_result?.match
        && (matchId === undefined || matchId === result.match);
      if (rankedEnd || (mode === "practice" && matchId !== undefined && !status.match)) {
        log("match_end", { match: matchId ?? result?.match, result: rankedEnd ? result : null });
        started = undefined;
        joined = false;
        return;
      }
      if (status.match) {
        if (matchId !== undefined && matchId !== status.match.id) throw new Error("房间已切换到另一局");
        matchId = status.match.id;
        if (!reported) {
          log("match_start", { mode, match: matchId });
          reported = true;
        }
        if (!status.match.out) {
          try {
            const state = await client.tool<SquadStatus>("squad_status");
            if (state.arena.id === matchId && !state.arena.out && state.status === "playing") {
              const decision = decide(state);
              const orders = decision.orders.filter(order => (
                sent.get(order.unit) !== JSON.stringify(order) || state.squad.find(unit => unit.callsign === order.unit)?.order !== order.kind
              ));
              if (orders.length) {
                const { applied } = await client.tool<{ applied: number }>("squad_order", { orders });
                if (applied === orders.length) for (const order of orders) sent.set(order.unit, JSON.stringify(order));
                const note = {
                  commander: client.commander, model: MODEL, trigger: "rules", matchTime: state.time,
                  seconds: 0, input: 0, output: 0, events: [], orders, reason: decision.reason,
                };
                log("decision", { match: matchId, applied, ...note });
                await client.tool("squad_note", { note }).catch(error => log("note_error", { error: String(error) }));
              }
            }
          } catch (error) {
            // A game can end between the status request and the order.
            if (!(error instanceof ToolError) || (await client.tool<ArenaStatus>("arena_status")).match?.id === matchId) throw error;
          }
        }
      } else if (matchId !== undefined || !status.queued || Date.now() > queueDeadline) {
        throw new Error("比赛或排队已结束，未取得结算");
      }

      wake = new AbortController();
      await delay(2300, undefined, { signal: AbortSignal.any([signal, wake.signal]) }).catch(() => undefined);
      await delay(700, undefined, { signal }).catch(() => undefined);
    }
  } finally {
    try {
      if (started !== undefined && (await client.tool<ArenaStatus>("arena_status")).match?.id === started) {
        log("practice_stop", await client.tool<object>("practice_stop"));
      } else if (joined) {
        log("arena_leave", await client.tool<object>("arena_leave"));
      }
    } catch (error) {
      log("cleanup_error", { error: String(error) });
    } finally {
      stop.abort();
      await listener;
    }
  }
}

const { values } = parseArgs({
  options: {
    help: { type: "boolean", short: "h" }, mode: { type: "string", default: "practice" },
    opponents: { type: "string", default: "3" }, probe: { type: "boolean" },
  },
});

if (values.help) {
  console.log("node --experimental-strip-types --env-file-if-exists=.env examples/typescript/agent.mts [--probe] [--mode practice|arena] [--opponents 1..7]");
} else {
  const mode = values.mode;
  const opponents = Number(values.opponents);
  const stop = new AbortController();
  const interrupt = () => { process.exitCode = 130; stop.abort(); };
  const terminate = () => { process.exitCode = 143; stop.abort(); };
  process.once("SIGINT", interrupt);
  process.once("SIGTERM", terminate);
  try {
    if (mode !== "practice" && mode !== "arena") throw new Error("--mode 可用 practice 或 arena");
    if (!Number.isInteger(opponents) || opponents < 1 || opponents > 7) throw new Error("--opponents 必须是 1–7");
    const token = process.env.RIFT_TOKEN?.trim();
    if (!token) throw new Error("请在 .env 的 RIFT_TOKEN 填入 /account 的 MCP 令牌");
    const base = new URL(process.env.RIFT_URL || "http://127.0.0.1:4705");
    await run(mode, new Mcp(base, token, mode), opponents, process.env.RIFT_VERSION || "typescript-example-v1", !!values.probe, stop);
  } catch (error) {
    if (!process.exitCode) {
      log("error", { error: String(error) });
      process.exitCode = 1;
    }
  } finally {
    process.off("SIGINT", interrupt);
    process.off("SIGTERM", terminate);
  }
}
