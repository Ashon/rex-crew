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
# Set REX_CREW_BIN_DIR to choose where the command goes (default ~/.local/bin).
set -eu

ROOT=$(cd "$(dirname "$0")" && pwd -P)
BIN_DIR=${REX_CREW_BIN_DIR:-$HOME/.local/bin}
AGENTS_SKILLS=$HOME/.agents/skills
SKILLS="crew-setup crew-lead"

say() { printf '%s\n' "$*"; }
have() { command -v "$1" >/dev/null 2>&1; }

install_bin() {
    mkdir -p "$BIN_DIR"
    ln -sfn "$ROOT/bin/rex-crew" "$BIN_DIR/rex-crew"
    say "bin: $BIN_DIR/rex-crew -> $ROOT/bin/rex-crew"
    case ":$PATH:" in
        *":$BIN_DIR:"*) ;;
        *) say "  note: $BIN_DIR is not on PATH; add it so agents can run rex-crew" ;;
    esac
}

install_skills() {
    mkdir -p "$AGENTS_SKILLS"
    for s in $SKILLS; do
        ln -sfn "$ROOT/skills/$s" "$AGENTS_SKILLS/$s"
    done
    say "skills: $SKILLS in $AGENTS_SKILLS (Codex, OpenCode)"
}

install_claude() {
    if ! have claude; then
        say "claude: not found, skipped"
        return
    fi
    claude plugin marketplace add "$ROOT" >/dev/null 2>&1 ||
        claude plugin marketplace update rex-crew >/dev/null 2>&1 || true
    claude plugin install rex-crew@rex-crew
    say "claude: plugin rex-crew@rex-crew (skills /rex-crew:crew-setup, /rex-crew:crew-lead)"
}

install_rex() {
    if ! have rex; then
        say "rex: not found, skipped"
        return
    fi
    "$ROOT/bin/rex-crew" install-rex
}

uninstall() {
    [ -L "$BIN_DIR/rex-crew" ] && rm -f "$BIN_DIR/rex-crew" && say "removed $BIN_DIR/rex-crew"
    for s in $SKILLS; do
        [ -L "$AGENTS_SKILLS/$s" ] && rm -f "$AGENTS_SKILLS/$s" && say "removed $AGENTS_SKILLS/$s"
    done
    if have claude; then
        claude plugin uninstall rex-crew@rex-crew >/dev/null 2>&1 && say "removed the Claude plugin" || true
        claude plugin marketplace remove rex-crew >/dev/null 2>&1 || true
    fi
    if have rex; then
        "$ROOT/bin/rex-crew" install-rex --uninstall || true
    fi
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
        -h|--help) sed -n '2,11p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
        *) say "unknown option: $arg" >&2; exit 2 ;;
    esac
done
