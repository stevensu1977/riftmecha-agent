# Rift Mecha MCP Agent

用 Python 写一个 Rift Mecha 小队指挥官，跑完从 MCP 握手、开局、接收事件、下达指令到结算的流程。示例沿用 `relamofmist_agent` 的快慢两层。Rift Mecha 的规则 AI 在游戏服务器上实时驾驶三台机甲，Python 指挥官读取小队视野并下达常驻指令。启用 Bedrock 后，模型大约每 12 秒从当前可行的目标里选一个，Python 再用最新战况生成指令。

也可以用 [TypeScript 或 Rust](#typescript-和-rust) 实现同样的 MCP 对局流程。

## 1. 安装并连接

需要 Python 3.11+、`uv` 和一个 Rift Mecha 账号。Workshop 参与者可以直接用讲师提供的服务地址。在浏览器登录同一个账号，从 `/account` 复制 MCP 令牌。

```bash
cd ~/riftmecha-agent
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

## 5. 让 Claude Code、Codex 或 Kiro 当指挥官

不写代码也能指挥：`skills/rift-commander/` 是一个技能包（`SKILL.md` 和 `reference.md`），三个工具都能直接加载。它教 agent 按这个顺序上手：先做训练科目，再打练习赛，最后参加积分赛。每个科目该下什么指令、对局中怎么轮询和取舍，技能包里都写好了。

```bash
cd ~/riftmecha-agent
RIFT_TOKEN=<令牌> RIFT_URL=http://127.0.0.1:4705 sh skills/install.sh claude   # 或 codex、kiro、all
```

脚本做两件事：

- 把技能复制到对应工具的目录：`~/.claude/skills/`、`~/.codex/skills/`（设置了 `CODEX_HOME` 时用 `$CODEX_HOME/skills`）、`~/.kiro/skills/`。
- 注册两个 MCP 服务器：`rift-practice`（`/mcp?room=practice`）和 `rift-arena`（`/mcp?room=arena`）。三个工具注册方式不同：
  - Claude Code：用 `claude mcp add -s user` 注册，所有项目都能用。
  - Codex：用 `codex mcp add --bearer-token-env-var RIFT_TOKEN` 注册，令牌从环境变量读取，要把 `export RIFT_TOKEN=<令牌>` 加进 shell 配置。
  - Kiro：写进 `~/.kiro/settings/mcp.json`，需要 node。

不带 `RIFT_TOKEN` 时只复制技能，不注册 MCP 服务器。不想克隆仓库，也可以从游戏服务直接安装：`curl -fsSL <服务地址>/skill/install.sh | RIFT_URL=<服务地址> RIFT_TOKEN=<令牌> sh -s -- claude`。登录后的 `/account` 页面有带令牌的整行命令。

装好后启动工具，对它说「用 rift-commander 先做训练科目」。它会调用 `drill_start`：你的小队单独站在一块空场地上，依次完成 6 个科目，服务器逐个判定、计时，做完一个自动开下一个。

| # | 科目 | 完成条件 | 用到的指令 |
| --- | --- | --- | --- |
| 1 | 定点移动 | A 走到 1 号信标 | `move` |
| 2 | 全队集合 | 三台都到 2 号信标 10 米内 | `move`，`unit: all` |
| 3 | 分头行动 | 三台同时站在三个不同的信标上 | 一次下三条 `move` |
| 4 | 驻守 | 全队在 14 米内累计守住 15 秒 | `hold` |
| 5 | 拾取装备 | 任意一台捡起地上那把武器 | `loot` |
| 6 | 集火 | 两台靶机（不还手）都被击毁 | `engage` |

想先只操作一台机甲，就说「用 rift-commander 先做单机训练」：它会调用 `drill_start {mechs: 1}`，场上只有 A 一台，做 5 个单机科目（定点移动、巡逻、驻守、拾取装备、击毁靶机），之后用 `practice_start {opponents: 1, mechs: 1}` 打单机练习赛。没有 agent 时，也可以在练习场页面点「单机教程 · 1 台机甲」，按科目卡片上的「替 agent 发送」一步步体验，每一步发出的 `squad_order` 都显示在卡片和右侧日志里。

在 `/practice.html` 能看到信标、科目卡片，以及 agent 的每一次 MCP 调用。做完 6 个科目后，再让它 `practice_start {opponents: 1}` 打练习赛。这类工具只会调用工具，不能一直挂着推送流，所以技能包让它用 `squad_events {after}` 轮询推送，用 `squad_status` 看战况。

技能包和游戏仓库 `~/open-crownfail/client/public/skill/` 里的是同一份；游戏服务把它发布在 `/skill/` 下。改动时两边一起更新。

## 从哪里改起

| 文件 | 可以动手的地方 |
| --- | --- |
| `riftbot/mcp.py` | 查看 `initialize`、`tools/list`、`tools/call` 及事件解析。工具调用使用 `POST /mcp?room=…`，推送使用 `GET /mcp/stream?room=…`。 |
| `riftbot/agent.py` | 调整对局循环、何时响应事件、模型调用间隔和决策记录。事件流重连期间，定期读取 `arena_status` 和 `squad_status` 继续同步。 |
| `riftbot/strategy.py` | 调整安全区、维修、集火和补给的优先级。例如先改集火目标的评分，再用同样的练习赛配置比较日志。 |
| `riftbot/brain.py` | 修改模型提示词、结构化输出和输入状态。坐标、机甲代号和目标 ID 统一来自当前游戏状态。 |
| `skills/rift-commander/` | Claude Code、Codex、Kiro 的指挥官技能包：上手流程和指挥循环写在 `SKILL.md`，指令和字段的参考在 `reference.md`。 |
| `riftbot/run.py` | 入口参数、配置、日志和进程退出。也可以用 `python -m riftbot.run` 启动。 |

开发时先用 `--probe` 检查接入。`HTTP 401` 或 `403` 时查看该服务的令牌，`HTTP 502` 时查看 Node hub 是否已启动。若工具发现成功但没有 `stream_open`，检查反向代理是否转发 `/mcp/stream` 并持续输出 SSE。

## TypeScript 和 Rust

在 `~/riftmecha-agent` 用 `.env.example` 创建 `.env` 并填写 `RIFT_TOKEN`。两种示例都默认连接 `http://127.0.0.1:4705`，等 `/mcp/stream` 发来 `hello` 后开局。默认按规则打一局练习赛，通过 `--mode arena` 参加一局积分赛。过程输出到标准输出，每行一个 JSON 对象，可以通过 `/practice.html` 看本账号的决策和工具日志。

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
