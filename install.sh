#!/bin/sh
# Install rex-crew for Claude Code, Codex, OpenCode and Rex.
#
#   ./install.sh                 everything below that applies to this machine
#   ./install.sh --native        build the native rex-crew (a checkout; needs cargo)
#   ./install.sh --bin           put the rex-crew command on PATH
#   ./install.sh --skills        skills for Codex and OpenCode (~/.agents/skills)
#   ./install.sh --claude        the Claude Code plugin (from this directory)
#   ./install.sh --rex           the "Crew: Open Project…" action and resume rules
#   ./install.sh --uninstall     remove all of the above
#
# Running it again is safe: it updates what is already there. A step that
# fails is reported and the others still run; the exit status is then 1.
# Set REX_CREW_BIN_DIR to choose where the command goes (default ~/.local/bin).
# In a git checkout, --rex and the default build the native side first.
set -eu

ROOT=$(cd "$(dirname "$0")" && pwd -P)
# Homebrew's copy lives in PREFIX/Cellar/rex-crew/VERSION/share/rex-crew, gone
# after the next upgrade: write down PREFIX/opt/rex-crew/share/rex-crew instead,
# and its command is in PREFIX/opt/rex-crew/bin.
BREW=""
case $ROOT in
    */Cellar/rex-crew/*/share/rex-crew)
        prefix=${ROOT%%/Cellar/rex-crew/*}
        if [ -d "$prefix/opt/rex-crew/share/rex-crew" ]; then
            ROOT=$prefix/opt/rex-crew/share/rex-crew
        fi
        BREW=${ROOT%/share/rex-crew}
        ;;
esac
if [ -n "$BREW" ]; then
    CLI=$BREW/bin/rex-crew
else
    CLI=$ROOT/bin/rex-crew
fi
BIN_DIR=${REX_CREW_BIN_DIR:-$HOME/.local/bin}
AGENTS_SKILLS=$HOME/.agents/skills
SKILLS="crew-setup crew-lead crew-recrew"

FAILED=""

say() { printf '%s\n' "$*"; }
fail() { printf '%s\n' "$*" >&2; FAILED=1; }
have() { command -v "$1" >/dev/null 2>&1; }

# Homebrew's rex-crew, when one is installed: PREFIX/opt/rex-crew/bin/rex-crew.
brew_cli() {
    if [ -n "$BREW" ]; then
        printf '%s\n' "$CLI"
        return
    fi
    have brew || return 0
    p=$(brew --prefix 2>/dev/null) || return 0
    [ -x "$p/opt/rex-crew/bin/rex-crew" ] && printf '%s\n' "$p/opt/rex-crew/bin/rex-crew"
    return 0
}

# The native rex-crew in a git checkout: rust/install-native builds it with
# cargo and renames it into libexec/ (Homebrew's comes built).
install_native() {
    if [ -n "$BREW" ]; then
        say "native: Homebrew's rex-crew comes built; nothing to build"
        return
    fi
    if ! have cargo && [ -x "$HOME/.cargo/bin/cargo" ]; then
        PATH=$HOME/.cargo/bin:$PATH
        export PATH
    fi
    if ! have cargo; then
        if [ -x "$ROOT/libexec/rex-crew-native" ]; then
            say "native: cargo not found, so the build in $ROOT/libexec was kept as it is; install Rust (https://rustup.rs) to build it again"
        else
            fail "native: a checkout needs cargo to build rex-crew; install Rust (https://rustup.rs), then run ./install.sh again"
        fi
        return
    fi
    if "$ROOT/rust/install-native"; then
        say "native: built $ROOT/libexec/rex-crew-native"
    else
        fail "native: \`rust/install-native\` failed (see above); continuing"
    fi
}

install_bin() {
    if [ -n "$BREW" ]; then
        say "bin: Homebrew puts rex-crew on PATH ($BREW/bin); nothing to link"
        if [ -e "$BIN_DIR/rex-crew" ] || [ -L "$BIN_DIR/rex-crew" ]; then
            say "  note: $BIN_DIR/rex-crew ($(readlink "$BIN_DIR/rex-crew" 2>/dev/null || echo a file)) comes before Homebrew's on PATH; remove it to use Homebrew's: rm $BIN_DIR/rex-crew"
        fi
        return
    fi
    brewed=$(brew_cli)
    if [ -n "$brewed" ]; then
        say "  note: Homebrew's rex-crew is installed too; the link below comes first on PATH and shadows it. To use Homebrew's instead: ./install.sh --uninstall, then rex-crew install-rex"
    fi
    # The native build itself when there is one: every command starts
    # without the stub's sh and readlink (~7 ms). Without one, the stub,
    # which says how to build it; run --bin again after a build.
    target=$ROOT/bin/rex-crew
    if [ -x "$ROOT/libexec/rex-crew-native" ]; then
        target=$ROOT/libexec/rex-crew-native
    fi
    if ! { mkdir -p "$BIN_DIR" && ln -sfn "$target" "$BIN_DIR/rex-crew"; }; then
        fail "bin: could not link $BIN_DIR/rex-crew; continuing"
        return
    fi
    say "bin: $BIN_DIR/rex-crew -> $target"
    case ":$PATH:" in
        *":$BIN_DIR:"*) ;;
        *) say "  note: $BIN_DIR is not on PATH; add it so agents can run rex-crew" ;;
    esac
}

install_skills() {
    if ! mkdir -p "$AGENTS_SKILLS"; then
        fail "skills: could not create $AGENTS_SKILLS; continuing"
        return
    fi
    linked=""
    for s in $SKILLS; do
        if ln -sfn "$ROOT/skills/$s" "$AGENTS_SKILLS/$s"; then
            linked="$linked $s"
        else
            fail "skills: could not link $AGENTS_SKILLS/$s; continuing"
        fi
    done
    if [ -n "$linked" ]; then
        say "skills:$linked in $AGENTS_SKILLS (Codex, OpenCode)"
    fi
}

# The folder Claude Code's "rex-crew" marketplace comes from, or nothing.
# macOS's plutil reads the JSON: no Python needed.
claude_marketplace() {
    list=$(claude plugin marketplace list --json 2>/dev/null) || return 0
    i=0
    # Each item of the list, until there is none (or it isn't a list).
    while printf '%s' "$list" | plutil -type "$i" - >/dev/null 2>&1; do
        name=$(printf '%s' "$list" | plutil -extract "$i.name" raw -o - - 2>/dev/null) || name=""
        if [ "$name" = rex-crew ]; then
            for key in path installLocation; do
                dir=$(printf '%s' "$list" | plutil -extract "$i.$key" raw -o - - 2>/dev/null) &&
                    [ -n "$dir" ] && { printf '%s\n' "$dir"; return 0; }
            done
            return 0
        fi
        i=$((i + 1))
    done
    return 0
}

# here DIR: DIR is this checkout.
here() {
    [ -d "$1" ] && [ "$(cd "$1" && pwd -P)" = "$(cd "$ROOT" && pwd -P)" ]
}

install_claude() {
    if ! have claude; then
        say "claude: not found, skipped"
        return
    fi
    old_mp=$(claude_marketplace)
    if [ -z "$old_mp" ]; then
        if ! claude plugin marketplace add "$ROOT" >/dev/null 2>&1 &&
            ! claude plugin marketplace update rex-crew >/dev/null 2>&1; then
            fail "claude: \`claude plugin marketplace add $ROOT\` failed; continuing"
            return
        fi
    elif here "$old_mp"; then
        claude plugin marketplace update rex-crew >/dev/null 2>&1 || true
    else
        # A moved clone or another checkout: point the marketplace here, or
        # Claude Code keeps loading the old folder.
        claude plugin marketplace add "$ROOT" >/dev/null 2>&1 || true
        if ! here "$(claude_marketplace)"; then
            claude plugin marketplace remove rex-crew >/dev/null 2>&1 || true
            claude plugin marketplace add "$ROOT" >/dev/null 2>&1 || true
        fi
        if ! here "$(claude_marketplace)"; then
            fail "claude: the rex-crew marketplace still points at $old_mp; run \`claude plugin marketplace remove rex-crew\`, then install.sh --claude"
            return
        fi
        say "claude: marketplace rex-crew moved from $old_mp to $ROOT"
    fi
    if claude plugin install rex-crew@rex-crew; then
        say "claude: plugin rex-crew@rex-crew (skills /rex-crew:crew-setup, /rex-crew:crew-lead, /rex-crew:crew-recrew)"
    else
        fail "claude: \`claude plugin install rex-crew@rex-crew\` failed (see above); continuing"
    fi
}

install_rex() {
    # A checkout's command runs its native build: build it first if missing.
    if [ -z "$BREW" ] && [ ! -x "$ROOT/libexec/rex-crew-native" ] && [ -z "$NATIVE_TRIED" ]; then
        install_native
    fi
    # rex-crew finds Rex in its app bundle too, so rex needn't be on PATH.
    "$CLI" install-rex --skip-without-rex ||
        fail "rex: \`rex-crew install-rex\` failed (see above); continuing"
}

# unlink LINK TARGET: remove LINK if it points at TARGET in this checkout, or
# at nothing any more. A link to another checkout stays.
# unlink_ours LINK TARGET...: remove LINK if it is a link to one of the
# TARGETs, or leads nowhere.
unlink_ours() {
    [ -L "$1" ] || return 0
    ours=
    [ -e "$1" ] || ours=1
    link_to=$(readlink "$1")
    l=$1
    shift
    for t in "$@"; do
        [ "$link_to" = "$t" ] && ours=1
    done
    set -- "$l"
    if [ -n "$ours" ]; then
        if rm -f "$1"; then
            say "removed $1"
        else
            fail "could not remove $1"
        fi
    else
        say "kept $1: it points at $(readlink "$1"), not this checkout"
    fi
}

# mcp_hints: how to give agents outside crews rex-crew's MCP tools (crew
# panes get them when rex-crew starts their agent). Printed, never written:
# the user's own agent config is theirs. OpenCode runs MCP servers in its
# shared background service, which can't tell crew panes apart, so it gets
# none.
mcp_hints() {
    have claude || have codex || return 0
    say "MCP tools outside crews (optional; crew panes already have them):"
    if have claude; then
        say "  claude mcp add --scope user rex-crew -- '$CLI' mcp"
    fi
    if have codex; then
        say "  codex: in ~/.codex/config.toml,"
        say "    [mcp_servers.rex-crew]"
        say "    command = \"$CLI\""
        say "    args = [\"mcp\"]"
        say "    env_vars = [\"REX_SERVER\", \"REX_BLOCK\", \"REX_SESSION\", \"REX_BIN\", \"REX_CREW_PROJECT\", \"REX_CREW_NAME\", \"REX_CREW_HOME\", \"REX_CREW_CONFIG_HOME\", \"REX_CREW_HOSTS\"]"
    fi
}

uninstall() {
    unlink_ours "$BIN_DIR/rex-crew" "$ROOT/bin/rex-crew" "$ROOT/libexec/rex-crew-native"
    for s in $SKILLS; do
        unlink_ours "$AGENTS_SKILLS/$s" "$ROOT/skills/$s"
    done
    if have claude; then
        old_mp=$(claude_marketplace)
        if [ -z "$old_mp" ] || here "$old_mp" || [ ! -d "$old_mp" ]; then
            if claude plugin uninstall rex-crew@rex-crew >/dev/null 2>&1; then
                say "removed the Claude plugin"
            fi
            claude plugin marketplace remove rex-crew >/dev/null 2>&1 || true
        else
            say "kept the Claude plugin: its marketplace is $old_mp, not this checkout"
        fi
    fi
    "$CLI" install-rex --uninstall || fail "rex: removing the init.lua lines failed"
    say "kept: project .rex-crew/ folders and ~/.local/state/rex-crew"
}

if [ $# -eq 0 ]; then
    set -- --native --bin --skills --claude --rex
fi
NATIVE_TRIED=""
HINTS=""
for arg in "$@"; do
    case $arg in
        --native) install_native; NATIVE_TRIED=1 ;;
        --bin) install_bin ;;
        --skills) install_skills ;;
        --claude) install_claude ;;
        --rex) install_rex ;;
        --uninstall) uninstall; HINTS=no ;;
        -h|--help) sed -n '2,15p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
        *) say "unknown option: $arg" >&2; exit 2 ;;
    esac
done
[ -n "$HINTS" ] || mcp_hints
[ -z "$FAILED" ]
