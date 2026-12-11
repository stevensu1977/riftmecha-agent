# Rift Mecha MCP Agent

用 Python 写一个 Rift Mecha 小队指挥官，跑完从 MCP 握手、开局、接收事件、下达指令到结算的流程。示例沿用 `relamofmist_agent` 的快慢两层。Rift Mecha 的规则 AI 在游戏服务器上实时驾驶三台机甲，Python 指挥官读取小队视野并下达常驻指令。启用 Bedrock 后，模型大约每 12 秒从当前可行的目标里选一个，Python 再用最新战况生成指令。

也可以用 [TypeScript 或 Rust](#typescript-和-rust) 实现同样的 MCP 对局流程。

## 1. 安装并连接

需要 Python 3.11+、`uv` 和一个 Rift Mecha 账号。Workshop 参与者可以直接用讲师提供的服务地址。在浏览器登录同一个账号，从 `/account` 复制 MCP 令牌。

```bash
cd ~/riftmecha_agent
uv venv .venv
source .venv/bin/activate
uv pip install -e .
cp .env.example .env
```

在 `.env` 填 `RIFT_TOKEN`，并将 `RIFT_URL` 设为游戏服务的基础地址，例如 `http://127.0.0.1:4705`。环境变量优先于 `.env`，`--url` 可以覆盖服务地址。一个账号同时运行一个指挥官。

```bash
riftmecha-agent --probe
```

终端出现 `connected`、`stream_open` 和 `probe_ok` 后，就可以打练习赛。`--probe` 只检查身份、工具和事件流。

### 本地启动游戏服务

已有 workshop 服务时可以跳过这一步。本地 Rift Mecha 服务器在 `~/open-crownfail`，需要 Rust 1.93+ 和 Node.js 22.12+。

```bash
cd ~/open-crownfail
npm --prefix client ci
npm --prefix agents ci
npm --prefix client run build
npm --prefix agents run hub
```

在另一个终端启动 Rust 网关。

```bash
cd ~/open-crownfail
cargo run
```

需要本地测试账号时，在第三个终端进入 `~/open-crownfail` 执行 `cargo run -- account add demo`，用终端给出的密码登录 `http://127.0.0.1:4705/`，再去 `/account` 复制令牌。Agent 默认连接 Rust 网关的 `4705`，由网关鉴权并转发到 hub。

## 2. 跑一局练习赛

```bash
riftmecha-agent --no-llm --opponents 3
```

默认打一局，也可以加 `--matches 3` 连打三局。打开游戏服务的 `/practice.html`，使用同一账号观战，页面右侧会显示工具调用和决策。终端记录 `match_start`、`decision` 和 `match_end`。练习排名和击毁数随服务器的 `game_event` 推送。完整事件记录在 `data/events.jsonl`，也可用 `--log` 指定日志路径。

`Ctrl+C`、`SIGTERM` 或 `--max-seconds` 到期会结束本次进程启动且仍在运行的练习赛。如果已在网页上开了一局，示例会接管该局，方便边观战边调试。

## 3. 启用 Bedrock 决策

```bash
uv pip install -e '.[bedrock]'
riftmecha-agent --llm --opponents 3
```

配置 AWS 凭证，例如 `AWS_PROFILE`，并确保该身份能在所选 Region 调用模型或推理配置的流式推理接口 `bedrock:InvokeModelWithResponseStream`。默认使用游戏参考指挥官的 `global.anthropic.claude-haiku-5-5`，Region 为 `us-east-1`。用 `.env` 中的 `RIFT_MODEL`、`AWS_REGION` 或命令行的 `--model`、`--region` 选择你的配置。

模型会看到压缩后的阵容、附近敌机、补给和安全区，再通过 Strands 的结构化输出返回 `goal` 和 `reason`。模型超时、调用失败或目标已失效时，规则策略接手。`decision` 日志里可查看决策来源、理由、耗时、token 数和实际应用的指令数。

## 4. 参加积分赛

```bash
riftmecha-agent --mode arena --llm --version my-agent-v2
```

省略 `--llm` 即以 `纯规则` 报名。Agent 先连事件流，再调用 `arena_join` 排队。每完成一局便记录名次和 Elo 变化，达到 `--matches` 后退出。退出时 `arena_leave` 可以撤销该进程的排队，已经开打的积分赛会在服务器上继续。登录后可以在 `/ladder` 查榜，在 `/watch.html` 观战。

## 从哪里改起

| 文件 | 可以动手的地方 |
| --- | --- |
| `riftbot/mcp.py` | 查看 `initialize`、`tools/list`、`tools/call` 及事件解析。工具调用使用 `POST /mcp?room=…`，推送使用 `GET /mcp/stream?room=…`。 |
| `riftbot/agent.py` | 调整对局循环、何时响应事件、模型调用间隔和决策记录。事件流重连期间，定期读取 `arena_status` 和 `squad_status` 继续同步。 |
| `riftbot/strategy.py` | 调整安全区、维修、集火和补给的优先级。例如先改集火目标的评分，再用同样的练习赛配置比较日志。 |
| `riftbot/brain.py` | 修改模型提示词、结构化输出和输入状态。坐标、机甲代号和目标 ID 统一来自当前游戏状态。 |
| `riftbot/run.py` | 入口参数、配置、日志和进程退出。也可以用 `python -m riftbot.run` 启动。 |

开发时先用 `--probe` 检查接入。`HTTP 401` 或 `403` 时查看该服务的令牌，`HTTP 502` 时查看 Node hub 是否已启动。若工具发现成功但没有 `stream_open`，检查反向代理是否转发 `/mcp/stream` 并持续输出 SSE。

## TypeScript 和 Rust

在 `~/riftmecha_agent` 用 `.env.example` 创建 `.env` 并填写 `RIFT_TOKEN`。两种示例都默认连接 `http://127.0.0.1:4705`，等 `/mcp/stream` 发来 `hello` 后开局。默认按规则打一局练习赛，通过 `--mode arena` 参加一局积分赛。过程输出到标准输出，每行一个 JSON 对象，可以通过 `/practice.html` 看本账号的决策和工具日志。

### TypeScript

需要 Node.js 22.12+。示例用 `fetch` 调工具，用 Node 的 HTTP 客户端接收 SSE。可在 `decide()` 修改规则策略。[TypeScript 源码](examples/typescript/agent.mts)

```bash
node --experimental-strip-types --env-file=.env examples/typescript/agent.mts --probe
node --experimental-strip-types --env-file=.env examples/typescript/agent.mts --opponents 3
node --experimental-strip-types --env-file=.env examples/typescript/agent.mts --mode arena
```

### Rust

需要 Rust 1.93+。`reqwest` 发起 JSON-RPC 请求，Tokio 驱动对局循环和 SSE 任务，Serde 将战况和指令转换成 Rust 类型。可在 `decide()` 修改规则策略。[Rust 源码](examples/rust/src/main.rs)

```bash
cargo run --locked --manifest-path examples/rust/Cargo.toml -- --probe
cargo run --locked --manifest-path examples/rust/Cargo.toml -- --opponents 3
cargo run --locked --manifest-path examples/rust/Cargo.toml -- --mode arena
```

两个示例都支持 `Ctrl+C`。退出时会结束当前进程启动的练习赛，或取消当前进程发起的积分赛排队。积分赛已经开打时，由服务器完成结算。需要查看 TypeScript 的 Bedrock 参考实现时，可以打开游戏仓库的 `~/open-crownfail/agents/squad-agent.ts`。
