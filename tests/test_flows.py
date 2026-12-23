"""S2 and S3 through the real command: stored values, every command by phase, stale revisions, repeats after a
lost answer, rollback and a fresh cycle, the revision limit, concurrency and restart of the process.

Each step is a separate process in the same working directory, so every step is also a process restart.
These tests need PowerShell 7.
"""
import os
import subprocess
import sys
import threading
import unittest

from support import LAB, Workspace, environment, fail, needs_pwsh, ok, state

ALL = [b"plan %d edge\n", b"plan %d hub\n", b"apply %d edge\n", b"apply %d hub\n", b"restart %d\n", b"resume %d\n",
       b"validate %d\n", b"rollback %d\n"]


def snapshot(ws):
    path = os.path.join(ws.path, "state.json")
    info = os.stat(path)
    return ws.state_bytes(), info.st_mtime_ns


class StoredValues(unittest.TestCase):
    @needs_pwsh
    def test_stored_values_for_both_targets_and_the_restored_baseline(self):
        for profile, settings in (("edge", {"cache": 2, "feature": "on", "startup": "manual"}),
                                  ("hub", {"cache": 4, "feature": "on", "startup": "auto"})):
            with Workspace() as ws:
                ws.run(b"init ready\n")
                self.assertEqual(ws.state(), state())
                ws.run(b"apply 0 %s\n" % profile.encode())
                self.assertEqual(ws.state()["settings"], settings)
                self.assertEqual(ws.state()["before"], {"cache": 1, "feature": "off", "startup": "manual"})
                ws.run(b"restart 1\n")
                ws.run(b"resume 2\n")
                self.assertEqual(ws.state(), state("ACTIVE", profile, 3))
                ws.run(b"rollback 3\n")
                self.assertEqual(ws.state(), state(revision=4))

    @needs_pwsh
    def test_blocked_capacity_and_init_twice(self):
        with Workspace() as ws:
            self.assertEqual(ws.run(b"init blocked\n")[:2], (0, ok("INITIALIZED", "BASE", "none", 0)))
            self.assertEqual(ws.state(), state(capacity=1))
            for request in (b"plan 0 edge\n", b"plan 0 hub\n", b"apply 0 edge\n", b"apply 0 hub\n"):
                before = snapshot(ws)
                self.assertEqual(ws.run(request)[:2], (1, fail("BLOCKED")))
                self.assertEqual(snapshot(ws), before)
            for request in (b"init ready\n", b"init blocked\n"):
                self.assertEqual(ws.run(request)[:2], (1, fail("CONFLICT")))
            self.assertEqual(ws.state(), state(capacity=1))


class EveryCommandByPhase(unittest.TestCase):
    """For each phase, every command with the current and a stale revision. Expected answers by hand."""

    EXPECTED = {
        "BASE": [ok("PLANNED", "BASE", "none", 0, ["feature", "cache"]),
                 ok("PLANNED", "BASE", "none", 0, ["feature", "cache", "startup"]), "write", "write",
                 fail("BLOCKED"), fail("BLOCKED"), fail("BLOCKED"), fail("BLOCKED")],
        "PENDING": [ok("PENDING", "PENDING", "edge", 1), fail("CONFLICT"), ok("PENDING", "PENDING", "edge", 1),
                    fail("CONFLICT"), "write", fail("BLOCKED"), fail("BLOCKED"), "write"],
        "BOOTED": [ok("BOOTED", "BOOTED", "edge", 2), fail("CONFLICT"), ok("BOOTED", "BOOTED", "edge", 2),
                   fail("CONFLICT"), fail("BLOCKED"), "write", fail("BLOCKED"), "write"],
        "ACTIVE": [ok("UNCHANGED", "ACTIVE", "edge", 3), fail("CONFLICT"), ok("UNCHANGED", "ACTIVE", "edge", 3),
                   fail("CONFLICT"), fail("BLOCKED"), fail("BLOCKED"), ok("VERIFIED", "ACTIVE", "edge", 3), "write"],
    }
    STORED = {"BASE": state(), "PENDING": state("PENDING", "edge", 1), "BOOTED": state("BOOTED", "edge", 2),
              "ACTIVE": state("ACTIVE", "edge", 3)}

    @needs_pwsh
    def test_every_command_in_every_phase(self):
        for phase, expected in self.EXPECTED.items():
            stored = self.STORED[phase]
            for template, answer in zip(ALL, expected):
                for revision, stale in ((stored["revision"], False), (stored["revision"] + 1, True)):
                    with Workspace() as ws:
                        ws.write_state(stored)
                        before = snapshot(ws)
                        code, out, err = ws.run(template % revision)
                        where = (phase, template, revision)
                        self.assertEqual(err, b"", where)
                        if stale:
                            self.assertEqual((code, out), (1, fail("CONFLICT")), where)
                            self.assertEqual(snapshot(ws), before, where)
                        elif answer == "write":
                            self.assertEqual(code, 0, where)
                            self.assertEqual(ws.state()["revision"], revision + 1, where)
                        else:
                            self.assertEqual(out, answer, where)
                            self.assertEqual(snapshot(ws), before, where)


class Sequences(unittest.TestCase):
    @needs_pwsh
    def test_a_repeat_after_a_lost_answer_is_safe(self):
        with Workspace() as ws:
            ws.run(b"init ready\n")
            ws.run(b"apply 0 hub\n")
            self.assertEqual(ws.run(b"apply 0 hub\n")[:2], (1, fail("CONFLICT")))
            self.assertEqual(ws.run(b"apply 1 hub\n")[:2], (0, ok("PENDING", "PENDING", "hub", 1)))
            ws.run(b"restart 1\n")
            self.assertEqual(ws.run(b"restart 1\n")[:2], (1, fail("CONFLICT")))
            self.assertEqual(ws.run(b"restart 2\n")[:2], (1, fail("BLOCKED")))
            self.assertEqual(ws.state(), state("BOOTED", "hub", 2))

    @needs_pwsh
    def test_rollback_from_each_phase_then_a_fresh_cycle(self):
        for steps, revision in (([b"apply 0 edge\n"], 1), ([b"apply 0 edge\n", b"restart 1\n"], 2),
                                ([b"apply 0 edge\n", b"restart 1\n", b"resume 2\n"], 3)):
            with Workspace() as ws:
                ws.run(b"init ready\n")
                for step in steps:
                    self.assertEqual(ws.run(step)[0], 0)
                self.assertEqual(ws.run(b"rollback %d\n" % revision)[:2],
                                 (0, ok("ROLLED_BACK", "BASE", "none", revision + 1, ["feature", "cache"])))
                self.assertEqual(ws.run(b"rollback %d\n" % (revision + 1))[:2], (1, fail("BLOCKED")))
                r = revision + 1
                for step, answer in ((b"apply %d hub\n" % r, ok("PENDING", "PENDING", "hub", r + 1,
                                                                  ["feature", "cache", "startup"])),
                                     (b"restart %d\n" % (r + 1), ok("BOOTED", "BOOTED", "hub", r + 2)),
                                     (b"resume %d\n" % (r + 2), ok("APPLIED", "ACTIVE", "hub", r + 3)),
                                     (b"validate %d\n" % (r + 3), ok("VERIFIED", "ACTIVE", "hub", r + 3))):
                    self.assertEqual(ws.run(step)[:2], (0, answer))

    @needs_pwsh
    def test_the_revision_limit(self):
        for stored, request in ((state(revision=999), b"apply 999 edge\n"), (state("PENDING", "edge", 999), b"restart 999\n"),
                                (state("BOOTED", "edge", 999), b"resume 999\n"),
                                (state("ACTIVE", "edge", 999), b"rollback 999\n")):
            with Workspace() as ws:
                ws.write_state(stored)
                before = snapshot(ws)
                self.assertEqual(ws.run(request)[:2], (1, fail("LIMIT")), request)
                self.assertEqual(snapshot(ws), before)
        with Workspace() as ws:
            ws.write_state(state("ACTIVE", "edge", 999))
            self.assertEqual(ws.run(b"validate 999\n")[:2], (0, ok("VERIFIED", "ACTIVE", "edge", 999)))
            self.assertEqual(ws.run(b"apply 999 edge\n")[:2], (0, ok("UNCHANGED", "ACTIVE", "edge", 999)))

    @needs_pwsh
    def test_missing_state_for_every_command_but_init(self):
        for template in ALL:
            with Workspace() as ws:
                self.assertEqual(ws.run(template % 0)[:2], (1, fail("MISSING")), template)
                self.assertEqual(ws.files(), ["state.lock"])


class Concurrency(unittest.TestCase):
    @needs_pwsh
    def test_same_revision_writers_commit_once(self):
        with Workspace() as ws:
            ws.run(b"init ready\n")
            results = []

            def writer(profile):
                proc = subprocess.run([sys.executable, "-I", str(LAB), "run"], input=b"apply 0 %s\n" % profile,
                                      capture_output=True, cwd=ws.path, env=environment(), timeout=120)
                results.append((proc.returncode, proc.stdout))

            threads = [threading.Thread(target=writer, args=(p,)) for p in (b"edge", b"hub", b"edge", b"hub")]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
            winners = [r for r in results if r[0] == 0]
            self.assertEqual(len(winners), 1, results)
            self.assertTrue(all(r in ((1, fail("CONFLICT")), (3, fail("BUSY"))) for r in results if r[0] != 0), results)
            self.assertEqual(ws.state()["revision"], 1)
            self.assertEqual(ws.files(), ["state.json", "state.lock"])

    @needs_pwsh
    def test_independent_workspaces_do_not_interfere(self):
        with Workspace() as one, Workspace() as two:
            one.run(b"init ready\n")
            two.run(b"init blocked\n")
            one.run(b"apply 0 hub\n")
            self.assertEqual(two.state(), state(capacity=1))
            self.assertEqual(one.state(), state("PENDING", "hub", 1))


if __name__ == "__main__":
    unittest.main()
