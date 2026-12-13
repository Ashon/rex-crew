#!/bin/sh
# Install rex-crew for Claude Code, Codex, OpenCode and Rex.
#
#   ./install.sh                 everything below that applies to this machine
#   ./install.sh --bin           put the rex-crew command on PATH
#   ./install.sh --skills        skills for Codex and OpenCode (~/.agents/skills)
#   ./install.sh --claude        the Claude Code plugin (from this directory)
#   ./install.sh --rex           the "Crew: Open Project…" action and resume rules
#   ./install.sh --uninstall     remove all of the above
#
# Running it again is safe: it updates what is already there. A step that
# fails is reported and the others still run; the exit status is then 1.
# Set REX_CREW_BIN_DIR to choose where the command goes (default ~/.local/bin).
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
    if ! { mkdir -p "$BIN_DIR" && ln -sfn "$ROOT/bin/rex-crew" "$BIN_DIR/rex-crew"; }; then
        fail "bin: could not link $BIN_DIR/rex-crew; continuing"
        return
    fi
    say "bin: $BIN_DIR/rex-crew -> $ROOT/bin/rex-crew"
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
claude_marketplace() {
    claude plugin marketplace list --json 2>/dev/null | python3 -c '
import json, sys
try:
    items = json.load(sys.stdin)
except ValueError:
    sys.exit()
for m in items if isinstance(items, list) else []:
    if isinstance(m, dict) and m.get("name") == "rex-crew":
        print(m.get("path") or m.get("installLocation") or "")
' || true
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
    # rex-crew finds Rex in its app bundle too, so rex needn't be on PATH.
    "$CLI" install-rex --skip-without-rex ||
        fail "rex: \`rex-crew install-rex\` failed (see above); continuing"
}

# unlink LINK TARGET: remove LINK if it points at TARGET in this checkout, or
# at nothing any more. A link to another checkout stays.
unlink_ours() {
    [ -L "$1" ] || return 0
    if [ "$(readlink "$1")" = "$2" ] || [ ! -e "$1" ]; then
        if rm -f "$1"; then
            say "removed $1"
        else
            fail "could not remove $1"
        fi
    else
        say "kept $1: it points at $(readlink "$1"), not this checkout"
    fi
}

uninstall() {
    unlink_ours "$BIN_DIR/rex-crew" "$ROOT/bin/rex-crew"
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

if ! have python3; then
    say "rex-crew needs python3" >&2
    exit 1
fi

if [ $# -eq 0 ]; then
    set -- --bin --skills --claude --rex
fi
for arg in "$@"; do
    case $arg in
        --bin) install_bin ;;
        --skills) install_skills ;;
        --claude) install_claude ;;
        --rex) install_rex ;;
        --uninstall) uninstall ;;
        -h|--help) sed -n '2,13p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
        *) say "unknown option: $arg" >&2; exit 2 ;;
    esac
done
[ -z "$FAILED" ]
