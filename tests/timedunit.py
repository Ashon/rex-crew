"""`python -m unittest NAMES`, with each test's wall time written to the
file $REX_CREW_TEST_DURATIONS names (JSON: [[test id, seconds], ...]).
tests/run.py runs every class through this for --durations; the output and
exit status are unittest's own. A class's setUpClass counts toward its
first test."""

import json
import os
import sys
import time
import unittest


class TimedResult(unittest.TextTestResult):
    durations = []

    def startTest(self, test):
        self._t0 = time.monotonic()
        super().startTest(test)

    def stopTest(self, test):
        super().stopTest(test)
        TimedResult.durations.append([test.id(), round(time.monotonic() - self._t0, 3)])


def main(argv):
    path = os.environ.pop("REX_CREW_TEST_DURATIONS", None)  # not the tests' business
    t0 = time.monotonic()
    prog = unittest.main(module=None, argv=["python -m unittest"] + argv, exit=False,
                         testRunner=unittest.TextTestRunner(resultclass=TimedResult))
    if path:
        # Time outside the tests (imports, setUpClass of a class whose first
        # test never started) goes to the class as a whole.
        spent = sum(d for _, d in TimedResult.durations)
        rest = time.monotonic() - t0 - spent
        with open(path, "w") as f:
            json.dump(TimedResult.durations + [["(outside tests)", round(rest, 3)]], f)
    return 0 if prog.result.wasSuccessful() else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
