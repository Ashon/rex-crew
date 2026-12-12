/** @jsxImportSource @opentui/solid */
// OpenCode TUI plugin: shows this pane's rex-crew status line under the prompt.
//
// rex-crew loads it in the panes it starts by setting OPENCODE_CLI_CONFIG_CONTENT
// to {"plugins": [{"package": "<this directory>", "options": {"cli": "<rex-crew>"}}]}.
// It runs `rex-crew statusline` every few seconds; outside a crew pane that prints
// nothing and the plugin shows nothing.
import { createSignal } from "solid-js"
import { execFile } from "node:child_process"

const EVERY_MS = 3000

export default {
  id: "rex-crew.statusline",
  setup(ctx: any) {
    const cli: string = (ctx.options && ctx.options.cli) || "rex-crew"
    const [line, setLine] = createSignal("")
    // The room the slot gets on its row, once laid out; a guess until then.
    let width = Math.max((process.stdout.columns || 80) - 50, 16)
    let busy = false
    const refresh = () => {
      if (busy) return
      busy = true
      // `statusline` keeps 4 columns spare for Claude Code's padding; this slot needs none.
      execFile(cli, ["statusline", "--width", String(width + 4)], { timeout: 5000 }, (err, stdout) => {
        busy = false
        setLine(err ? "" : String(stdout).trim().split("\n")[0])
      })
    }
    refresh()
    const timer = setInterval(refresh, EVERY_MS)
    const off = ctx.ui.slot({
      append: "prompt.footer.status",
      render: () => (
        <box
          flexGrow={1}
          flexShrink={1}
          minWidth={0}
          onSizeChange={function (this: any) {
            if (this.width > 0 && this.width !== width) {
              width = this.width
              refresh()
            }
          }}
        >
          <text fg="#8a8a8a" wrapMode="none">
            {line()}
          </text>
        </box>
      ),
    })
    return () => {
      clearInterval(timer)
      if (typeof off === "function") off()
    }
  },
}
