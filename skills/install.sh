#!/bin/sh
# Rift Mecha: install the rift-commander skill and register the game's MCP servers for Claude Code, Codex or Kiro.
#
#   curl -fsSL https://riftmecha.dev/skill/install.sh | RIFT_TOKEN=<token> sh -s -- claude    # or codex, kiro, all
#   RIFT_TOKEN=<token> sh skills/install.sh claude                                            # from riftmecha-agent
#
# RIFT_TOKEN: the MCP token from your account page (/account). Without it only the skill is installed.
# RIFT_URL:   the site (default https://riftmecha.dev).
set -eu

SITE="${RIFT_URL:-https://riftmecha.dev}"
SITE="${SITE%/}"
TOKEN="${RIFT_TOKEN:-}"
TARGET="${1:-}"
FILES="SKILL.md reference.md"

case "$TARGET" in
  claude|codex|kiro|all) ;;
  *) echo "usage: install.sh claude|codex|kiro|all   (with RIFT_TOKEN=<token> to register the MCP servers too)" >&2; exit 2 ;;
esac

fetch() { # url file
  if command -v curl >/dev/null 2>&1; then curl -fsSL "$1" -o "$2"; else wget -qO "$2" "$1"; fi
}

# Run from a checkout (riftmecha-agent/skills/install.sh), the skill is copied from beside the script; piped from
# curl, it is downloaded from the site.
HERE="$(cd "$(dirname "$0")" 2>/dev/null && pwd || true)"
put_skill() { # skills directory
  dir="$1/rift-commander"
  mkdir -p "$dir"
  for f in $FILES; do
    if [ -n "$HERE" ] && [ -f "$HERE/rift-commander/$f" ]; then cp "$HERE/rift-commander/$f" "$dir/$f"
    else fetch "$SITE/skill/rift-commander/$f" "$dir/$f"; fi
  done
  echo "skill: $dir"
}

claude_setup() {
  put_skill "$HOME/.claude/skills"
  [ -n "$TOKEN" ] || return 0
  if ! command -v claude >/dev/null 2>&1; then echo "claude not found: install Claude Code, then run this again" >&2; return 0; fi
  for room in practice arena; do
    claude mcp remove -s user "rift-$room" >/dev/null 2>&1 || true
    claude mcp add -s user --transport http "rift-$room" "$SITE/mcp?room=$room" --header "Authorization: Bearer $TOKEN" >/dev/null
    echo "claude: MCP server rift-$room"
  done
}

codex_setup() {
  put_skill "${CODEX_HOME:-$HOME/.codex}/skills"
  [ -n "$TOKEN" ] || return 0
  if ! command -v codex >/dev/null 2>&1; then echo "codex not found: install Codex, then run this again" >&2; return 0; fi
  for room in practice arena; do
    codex mcp remove "rift-$room" >/dev/null 2>&1 || true
    codex mcp add "rift-$room" --url "$SITE/mcp?room=$room" --bearer-token-env-var RIFT_TOKEN >/dev/null
    echo "codex: MCP server rift-$room (reads the token from RIFT_TOKEN)"
  done
  echo "codex: add  export RIFT_TOKEN=<token>  to your shell profile so Codex can connect"
}

kiro_setup() {
  put_skill "$HOME/.kiro/skills"
  [ -n "$TOKEN" ] || return 0
  config="$HOME/.kiro/settings/mcp.json"
  mkdir -p "$(dirname "$config")"
  if command -v node >/dev/null 2>&1; then
    RIFT_SITE="$SITE" node -e '
      const fs = require("fs"), path = process.argv[1];
      let config = {}; try { config = JSON.parse(fs.readFileSync(path, "utf8")); } catch {}
      config.mcpServers = config.mcpServers || {};
      for (const room of ["practice", "arena"]) config.mcpServers[`rift-${room}`] = { url: `${process.env.RIFT_SITE}/mcp?room=${room}`, headers: { Authorization: `Bearer ${process.env.RIFT_TOKEN}` } };
      fs.writeFileSync(path, JSON.stringify(config, null, 2) + "\n");
    ' "$config"
    echo "kiro: MCP servers rift-practice, rift-arena in $config"
  else
    echo "kiro: node not found; add rift-practice / rift-arena to $config by hand (url $SITE/mcp?room=practice, header Authorization: Bearer <token>)" >&2
  fi
}

case "$TARGET" in
  claude) claude_setup ;;
  codex) codex_setup ;;
  kiro) kiro_setup ;;
  all) claude_setup; codex_setup; kiro_setup ;;
esac

echo
echo "Done. Start your agent and ask it, for example:  用 rift-commander 先做训练科目"
[ -n "$TOKEN" ] || echo "(No RIFT_TOKEN given: the MCP servers were not registered. Copy the token from $SITE/account and run again.)"
