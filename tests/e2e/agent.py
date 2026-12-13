"""A stand-in agent for the E2E scripts: `agent.py DIR NAME [ARGS...]`.

It appends its ARGS (as JSON) to DIR/argv-NAME, reports the state written
in DIR/state-NAME to Rex (OSC 7501; idle when there is none), and appends
every line typed into it to DIR/got-NAME."""

import json
import os
import sys
import threading
import time

folder, name = sys.argv[1], sys.argv[2]
with open(os.path.join(folder, "argv-" + name), "a") as f:
    f.write(json.dumps(sys.argv[3:]) + "\n")


def report():
    last = None
    while True:
        try:
            with open(os.path.join(folder, "state-" + name)) as f:
                state = f.read().strip()
        except OSError:
            state = "idle"
        if state != last:
            sys.stdout.write("\033]7501;state=%s\033\\" % state)
            sys.stdout.flush()
            last = state
        time.sleep(0.2)


threading.Thread(target=report, daemon=True).start()
print("stand-in agent %s %s" % (name, sys.argv[3:]), flush=True)
for line in sys.stdin:
    with open(os.path.join(folder, "got-" + name), "a") as f:
        f.write(line)
