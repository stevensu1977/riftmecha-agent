use std::{
    collections::HashMap,
    env,
    process::ExitCode,
    sync::{
        Arc,
        atomic::{AtomicU64, Ordering},
    },
    time::{Duration, Instant},
};

use anyhow::{Context, Result, bail};
use clap::{Parser, ValueEnum};
use eventsource_stream::Eventsource;
use futures_util::StreamExt;
use reqwest::{Client, Url};
use serde::{Deserialize, Serialize, de::DeserializeOwned};
use serde_json::{Value, json};
use tokio::sync::{Notify, oneshot, watch};

const COMMANDER: &str = "Rust MCP Agent";
const MODEL: &str = "纯规则";

#[derive(Clone, Copy, PartialEq, ValueEnum)]
enum Mode {
    Practice,
    Arena,
}

impl Mode {
    fn room(self) -> &'static str {
        match self {
            Self::Practice => "practice",
            Self::Arena => "arena",
        }
    }
}

#[derive(Parser)]
#[command(about = "Rift Mecha MCP 小队指挥官")]
struct Args {
    #[arg(long, value_enum, default_value = "practice")]
    mode: Mode,
    #[arg(long, default_value_t = 3, value_parser = clap::value_parser!(u8).range(1..=7))]
    opponents: u8,
    /// Check the MCP handshake, tools and SSE without joining a game.
    #[arg(long)]
    probe: bool,
}

#[derive(Debug)]
struct ToolError(String);
impl std::fmt::Display for ToolError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str(&self.0)
    }
}
impl std::error::Error for ToolError {}

struct Mcp {
    client: Client,
    base: Url,
    token: String,
    mode: Mode,
    next_id: AtomicU64,
}

impl Mcp {
    fn endpoint(&self, path: &str) -> Url {
        let mut url = self.base.clone();
        url.set_path(path);
        url.set_query(None);
        url.query_pairs_mut()
            .append_pair("room", self.mode.room())
            .append_pair("commander", COMMANDER);
        url
    }

    async fn rpc(&self, method: &str, params: Value) -> Result<Value> {
        let id = self.next_id.fetch_add(1, Ordering::Relaxed);
        let notification = method.starts_with("notifications/");
        let mut message = json!({ "jsonrpc": "2.0", "method": method, "params": params });
        if !notification {
            message["id"] = json!(id);
        }
        let response = self
            .client
            .post(self.endpoint("/mcp"))
            .bearer_auth(&self.token)
            .header("Accept", "application/json, text/event-stream")
            .timeout(Duration::from_secs(5))
            .json(&message)
            .send()
            .await?
            .error_for_status()?;
        if notification {
            return Ok(Value::Null);
        }
        let reply: Value = response.json().await?;
        if reply["jsonrpc"] != "2.0" || reply["id"] != id {
            bail!("无效的 JSON-RPC 响应");
        }
        if let Some(error) = reply.get("error") {
            bail!("{method}: {}", error["message"]);
        }
        reply
            .get("result")
            .cloned()
            .context("JSON-RPC 响应缺少 result")
    }

    async fn tool<T: DeserializeOwned>(&self, name: &str, args: Value) -> Result<T> {
        #[derive(Deserialize)]
        struct Content {
            #[serde(rename = "type")]
            kind: String,
            text: Option<String>,
        }
        #[derive(Deserialize)]
        #[serde(rename_all = "camelCase")]
        struct ResultBody {
            content: Vec<Content>,
            #[serde(default)]
            is_error: bool,
        }
        let result: ResultBody = serde_json::from_value(
            self.rpc("tools/call", json!({ "name": name, "arguments": args }))
                .await?,
        )?;
        let text = result
            .content
            .into_iter()
            .filter(|part| part.kind == "text")
            .filter_map(|part| part.text)
            .collect::<Vec<_>>()
            .join("\n");
        if result.is_error {
            return Err(ToolError(format!("{name}: {text}")).into());
        }
        serde_json::from_str(&text).with_context(|| format!("解析 {name} 的工具结果"))
    }

    async fn listen(&self, mut ready: Option<oneshot::Sender<()>>, wake: Arc<Notify>) {
        loop {
            if let Err(error) = self.stream(&mut ready, &wake).await {
                log("stream_error", json!({ "error": error.to_string() }));
            }
            tokio::time::sleep(Duration::from_secs(2)).await;
        }
    }

    async fn stream(&self, ready: &mut Option<oneshot::Sender<()>>, wake: &Notify) -> Result<()> {
        let response = self
            .client
            .get(self.endpoint("/mcp/stream"))
            .bearer_auth(&self.token)
            .header("Accept", "text/event-stream")
            .send()
            .await?
            .error_for_status()?;
        let content_type = response
            .headers()
            .get("content-type")
            .and_then(|value| value.to_str().ok());
        if !content_type.is_some_and(|value| value.starts_with("text/event-stream")) {
            bail!("服务器未返回 SSE");
        }
        let mut events = response.bytes_stream().eventsource();
        while let Some(event) = events.next().await {
            let event = event?;
            if event.event == "hello" {
                log("stream_open", json!({}));
                if let Some(sender) = ready.take() {
                    let _ = sender.send(());
                }
            } else if event.event == "event" {
                let data: Value = serde_json::from_str(&event.data)?;
                log("game_event", json!({ "event": data }));
                if matches!(
                    data["kind"].as_str(),
                    Some("arena" | "contact" | "downed" | "storm" | "order_ended")
                ) {
                    wake.notify_one();
                }
            }
        }
        Ok(())
    }
}

#[derive(Clone, Copy, Deserialize)]
struct Match {
    id: u64,
    practice: bool,
    out: bool,
}

#[derive(Deserialize)]
struct Settings {
    fill_seconds: u64,
}

#[derive(Deserialize)]
struct ArenaStatus {
    #[serde(rename = "match")]
    game: Option<Match>,
    queued: bool,
    settings: Settings,
    last_result: Option<Value>,
}

#[derive(Clone, Copy, Deserialize, Serialize, PartialEq)]
struct Point {
    x: f64,
    z: f64,
}

#[derive(Deserialize)]
#[serde(rename_all = "camelCase")]
struct Storm {
    player_outside: bool,
    next: Point,
}

#[derive(Deserialize)]
struct Unit {
    callsign: String,
    state: String,
    order: Option<String>,
}

#[derive(Deserialize)]
struct Enemy {
    id: u64,
    distance: f64,
    armor: f64,
    shield: f64,
}

impl Enemy {
    fn score(&self) -> f64 {
        self.distance + 0.45 * self.armor + 0.2 * self.shield
    }
}

#[derive(Deserialize)]
struct SquadStatus {
    arena: Match,
    status: String,
    time: u64,
    squad: Vec<Unit>,
    enemies: Vec<Enemy>,
    crates: Vec<Point>,
    storm: Storm,
}

#[derive(Clone, Serialize, PartialEq)]
#[serde(tag = "kind", rename_all = "snake_case")]
enum Action {
    Move(Point),
    Engage { target: u64 },
}

impl Action {
    fn kind(&self) -> &'static str {
        match self {
            Self::Move(_) => "move",
            Self::Engage { .. } => "engage",
        }
    }
}

#[derive(Serialize)]
struct Order {
    unit: String,
    #[serde(flatten)]
    action: Action,
}

// Game coordinates and enemy IDs always come from the latest squad_status.
fn decide(state: &SquadStatus) -> (&'static str, Vec<Order>) {
    let mut squad = state.squad.iter().filter(|unit| unit.state == "ok");
    let (reason, action) = if state.storm.player_outside {
        ("进入安全区", Action::Move(state.storm.next))
    } else if let Some(enemy) = state
        .enemies
        .iter()
        .min_by(|a, b| a.score().total_cmp(&b.score()))
    {
        ("集火附近敌机", Action::Engage { target: enemy.id })
    } else if let (Some(unit), Some(crate_point)) = (squad.next(), state.crates.first()) {
        return (
            "前往补给箱",
            vec![Order {
                unit: unit.callsign.clone(),
                action: Action::Move(*crate_point),
            }],
        );
    } else {
        return ("队伍自主行动", Vec::new());
    };
    (
        reason,
        squad
            .map(|unit| Order {
                unit: unit.callsign.clone(),
                action: action.clone(),
            })
            .collect(),
    )
}

enum Enrollment {
    None,
    Practice(u64),
    Arena,
}

struct Game<'a> {
    mcp: &'a Mcp,
    enrollment: Enrollment,
    sent: HashMap<String, Action>,
}

impl Game<'_> {
    async fn status(&self) -> Result<ArenaStatus> {
        self.mcp.tool("arena_status", json!({})).await
    }

    async fn play(
        &mut self,
        args: &Args,
        wake: &Notify,
        stop: &mut watch::Receiver<u8>,
    ) -> Result<()> {
        let initial = self.status().await?;
        let practice = args.mode == Mode::Practice;
        if initial.game.is_some_and(|game| game.practice != practice) {
            bail!("账号正在另一种比赛中");
        }
        if practice && initial.queued {
            bail!("账号正在积分赛队列");
        }
        if *stop.borrow() != 0 {
            return Ok(());
        }
        let mut match_id = initial.game.map(|game| game.id);
        let version = env::var("RIFT_VERSION").unwrap_or_else(|_| "rust-example-v1".into());
        if match_id.is_none() && practice {
            let result: Value = self
                .mcp
                .tool(
                    "practice_start",
                    json!({
                        "opponents": args.opponents, "model": MODEL, "version": version
                    }),
                )
                .await?;
            let started = result["match"]
                .as_u64()
                .context("practice_start 缺少比赛编号")?;
            match_id = Some(started);
            self.enrollment = Enrollment::Practice(started);
        } else if match_id.is_none() && !initial.queued {
            self.enrollment = Enrollment::Arena;
            let _: Value = self
                .mcp
                .tool(
                    "arena_join",
                    json!({
                        "auto": false, "model": MODEL, "version": version
                    }),
                )
                .await?;
            log("queued", json!({}));
        }

        let queue_deadline =
            Instant::now() + Duration::from_secs(initial.settings.fill_seconds + 60);
        let prior_match = initial
            .last_result
            .as_ref()
            .and_then(|result| result["match"].as_u64());
        let mut reported = false;
        while *stop.borrow() == 0 {
            let status = self.status().await?;
            let last_match = status
                .last_result
                .as_ref()
                .and_then(|result| result["match"].as_u64());
            let ranked_end = !practice
                && last_match.is_some()
                && last_match != prior_match
                && (match_id.is_none() || match_id == last_match);
            if ranked_end || (practice && match_id.is_some() && status.game.is_none()) {
                log(
                    "match_end",
                    json!({
                        "match": match_id.or(last_match),
                        "result": if ranked_end { status.last_result } else { None }
                    }),
                );
                self.enrollment = Enrollment::None;
                return Ok(());
            }
            if let Some(game) = status.game {
                if match_id.is_some_and(|id| id != game.id) {
                    bail!("房间已切换到另一局");
                }
                match_id = Some(game.id);
                if !reported {
                    log(
                        "match_start",
                        json!({ "mode": args.mode.room(), "match": game.id }),
                    );
                    reported = true;
                }
                let can_command = !game.out && *stop.borrow() == 0;
                if can_command && let Err(error) = self.command(game.id).await {
                    // A match can settle between arena_status and squad_order.
                    if !error.is::<ToolError>()
                        || self
                            .status()
                            .await?
                            .game
                            .is_some_and(|live| live.id == game.id)
                    {
                        return Err(error);
                    }
                }
            } else if match_id.is_some() || !status.queued || Instant::now() > queue_deadline {
                bail!("比赛或排队已结束，未取得结算");
            }

            tokio::select! {
                _ = stop.changed() => return Ok(()),
                _ = tokio::time::sleep(Duration::from_millis(2300)) => {},
                _ = wake.notified() => {},
            }
            tokio::select! {
                _ = stop.changed() => return Ok(()),
                _ = tokio::time::sleep(Duration::from_millis(700)) => {},
            }
        }
        Ok(())
    }

    async fn command(&mut self, match_id: u64) -> Result<()> {
        let state: SquadStatus = self.mcp.tool("squad_status", json!({})).await?;
        if state.arena.id != match_id || state.arena.out || state.status != "playing" {
            return Ok(());
        }
        let (reason, mut orders) = decide(&state);
        orders.retain(|order| {
            let current = state.squad.iter().find(|unit| unit.callsign == order.unit);
            self.sent.get(&order.unit) != Some(&order.action)
                || current.and_then(|unit| unit.order.as_deref()) != Some(order.action.kind())
        });
        if orders.is_empty() {
            return Ok(());
        }
        let result: Value = self
            .mcp
            .tool("squad_order", json!({ "orders": orders }))
            .await?;
        let applied = result["applied"]
            .as_u64()
            .context("squad_order 缺少 applied")?;
        if applied == orders.len() as u64 {
            self.sent.extend(
                orders
                    .iter()
                    .map(|order| (order.unit.clone(), order.action.clone())),
            );
        }
        let note = json!({
            "commander": COMMANDER, "model": MODEL, "trigger": "rules",
            "matchTime": state.time, "seconds": 0, "input": 0, "output": 0,
            "events": [], "orders": orders, "reason": reason
        });
        log(
            "decision",
            json!({ "match": match_id, "applied": applied, "note": note }),
        );
        if let Err(error) = self
            .mcp
            .tool::<Value>("squad_note", json!({ "note": note }))
            .await
        {
            log("note_error", json!({ "error": error.to_string() }));
        }
        Ok(())
    }

    async fn cleanup(&self) -> Result<()> {
        match self.enrollment {
            Enrollment::Practice(id) => {
                if self.status().await?.game.is_some_and(|game| game.id == id) {
                    log(
                        "practice_stop",
                        self.mcp.tool("practice_stop", json!({})).await?,
                    );
                }
            }
            Enrollment::Arena => log(
                "arena_leave",
                self.mcp.tool("arena_leave", json!({})).await?,
            ),
            Enrollment::None => {}
        }
        Ok(())
    }
}

fn log(kind: &str, details: Value) {
    println!("{}", json!({ "kind": kind, "details": details }));
}

async fn run(args: &Args, mut stop: watch::Receiver<u8>) -> Result<()> {
    let token = env::var("RIFT_TOKEN").unwrap_or_default();
    if token.trim().is_empty() {
        bail!("请在 .env 的 RIFT_TOKEN 填入 /account 的 MCP 令牌");
    }
    let base = Url::parse(&env::var("RIFT_URL").unwrap_or_else(|_| "http://127.0.0.1:4705".into()))
        .context("RIFT_URL 无效")?;
    let mcp = Arc::new(Mcp {
        client: Client::builder()
            .connect_timeout(Duration::from_secs(3))
            .read_timeout(Duration::from_secs(35))
            .redirect(reqwest::redirect::Policy::none())
            .build()?,
        base,
        token: token.trim().to_owned(),
        mode: args.mode,
        next_id: AtomicU64::new(1),
    });
    let init = mcp
        .rpc(
            "initialize",
            json!({
                "protocolVersion": "2025-06-18", "capabilities": {},
                "clientInfo": { "name": "riftmecha-rust", "version": "0.1.0" }
            }),
        )
        .await?;
    mcp.rpc("notifications/initialized", json!({})).await?;
    let tools = mcp.rpc("tools/list", json!({})).await?;
    let mut required = vec!["arena_status", "squad_status", "squad_order", "squad_note"];
    required.extend(match args.mode {
        Mode::Practice => ["practice_start", "practice_stop"],
        Mode::Arena => ["arena_join", "arena_leave"],
    });
    let available = tools["tools"]
        .as_array()
        .context("tools/list 缺少工具列表")?;
    for name in required {
        if !available.iter().any(|tool| tool["name"] == name) {
            bail!("服务器缺少工具 {name}");
        }
    }
    log(
        "connected",
        json!({ "server": init["serverInfo"], "room": args.mode.room() }),
    );

    let wake = Arc::new(Notify::new());
    let (sender, ready) = oneshot::channel();
    let listener = tokio::spawn({
        let mcp = Arc::clone(&mcp);
        let wake = Arc::clone(&wake);
        async move { mcp.listen(Some(sender), wake).await }
    });
    let mut game = Game {
        mcp: &mcp,
        enrollment: Enrollment::None,
        sent: HashMap::new(),
    };
    let result = async {
        tokio::select! {
            ready = tokio::time::timeout(Duration::from_secs(8), ready) => {
                ready.context("等待 SSE hello 超时")??;
            }
            _ = stop.changed() => return Ok(()),
        }
        if args.probe {
            log("probe_ok", json!({}));
            Ok(())
        } else {
            game.play(args, &wake, &mut stop).await
        }
    }
    .await;
    if let Err(error) = game.cleanup().await {
        log("cleanup_error", json!({ "error": error.to_string() }));
    }
    listener.abort();
    result
}

async fn shutdown() -> u8 {
    #[cfg(unix)]
    {
        let mut terminate =
            tokio::signal::unix::signal(tokio::signal::unix::SignalKind::terminate())
                .expect("注册 SIGTERM");
        tokio::select! {
            _ = tokio::signal::ctrl_c() => 130,
            _ = terminate.recv() => 143,
        }
    }
    #[cfg(not(unix))]
    {
        let _ = tokio::signal::ctrl_c().await;
        130
    }
}

#[tokio::main]
async fn main() -> ExitCode {
    let args = Args::parse();
    if let Err(error) = dotenvy::from_path(".env")
        && !error.not_found()
    {
        eprintln!("读取 .env 失败，请检查文件格式和权限");
        return ExitCode::FAILURE;
    }
    let (sender, stop) = watch::channel(0);
    tokio::spawn(async move {
        let _ = sender.send(shutdown().await);
    });
    let result = run(&args, stop.clone()).await;
    let code = *stop.borrow();
    if code != 0 {
        ExitCode::from(code)
    } else if let Err(error) = result {
        log("error", json!({ "error": format!("{error:#}") }));
        ExitCode::FAILURE
    } else {
        ExitCode::SUCCESS
    }
}
