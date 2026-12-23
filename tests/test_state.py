"""S4: the state file, unsafe paths, locking and atomic commits. Everything here is refused or decided before
the engine runs, or uses a stand-in worker, so no PowerShell is needed."""
import json
import os
import stat
import subprocess
import sys
import time
import unittest
from unittest import mock

from support import LAB, Workspace, environment, fail, lab, ok, state
from test_worker import PENDING_COMMIT, _reader, answer, inside

STEPS = [b"init ready\n", b"plan 0 edge\n", b"apply 0 edge\n", b"restart 1\n", b"resume 2\n", b"validate 3\n",
         b"rollback 3\n"]


def corrupt_variants():
    good = state("ACTIVE", "hub", 3)
    raw = lab.encode_state(good)
    out = {
        "empty": b"", "not json": b"{", "bom": b"\xef\xbb\xbf" + raw, "latin-1": raw.replace(b'"auto"', b'"\xe9"', 1),
        "no final newline": raw[:-1], "pretty": json.dumps(good, indent=1).encode() + b"\n",
        "unsorted": (json.dumps(dict([("version", 1)] + [(k, v) for k, v in good.items() if k != "version"]),
                                separators=(",", ":")) + "\n").encode(),
        "duplicate key": raw.replace(b'{"before"', b'{"version":1,"before"', 1),
        "extra field": raw.replace(b'"version":1', b'"version":1,"x":0', 1),
        "too large": raw[:-2] + b" " * 4100 + b"}\n", "nested": raw.replace(b'"before":{', b'"before":[[{', 1),
        "NaN": raw.replace(b'"revision":3', b'"revision":NaN', 1),
        "float": raw.replace(b'"revision":3', b'"revision":3.0', 1),
        "string revision": raw.replace(b'"revision":3', b'"revision":"3"', 1),
        "leading zero": raw.replace(b'"revision":3', b'"revision":03', 1),
    }
    for name, value in {
        "version 2": dict(good, version=2), "version 0": dict(good, version=0), "revision 1000": dict(good, revision=1000),
        "negative revision": dict(good, revision=-1), "bool revision": dict(good, revision=True),
        "unknown phase": dict(good, phase="DONE"), "lower-case phase": dict(good, phase="active"),
        "unknown profile": dict(good, profile="core"), "capacity 4": dict(good, capacity=4),
        "capacity too small": state("PENDING", "hub", 1, capacity=1), "drift": dict(good, settings=dict(good["settings"], cache=2)),
        "wrong before-image": dict(good, before=dict(good["before"], startup="auto")),
        "missing before-image": dict(good, before=None), "base with profile": state(profile="hub"),
        "base with before-image": state(before={"cache": 1, "feature": "off", "startup": "manual"}),
        "base with changed settings": dict(state(), settings={"cache": 2, "feature": "on", "startup": "manual"}),
        "base without a rollback cycle": state(revision=1),
        "pending after an impossible cycle": state("PENDING", "edge", 2),
        "booted after an impossible cycle": state("BOOTED", "hub", 3),
        "active after an impossible cycle": state("ACTIVE", "edge", 4),
        "active below its minimum revision": state("ACTIVE", "hub", 2),
        "blocked lab that changed": state(revision=3, capacity=1),
        "settings missing a key": dict(good, settings={"cache": 4, "feature": "on"}),
        "settings extra key": dict(good, settings=dict(good["settings"], color="red")),
    }.items():
        out[name] = (json.dumps(value, separators=(",", ":"), sort_keys=True) + "\n").encode()
    return out


class Corruption(unittest.TestCase):
    def test_every_corrupt_state_fails_closed_for_every_command_including_init(self):
        for name, raw in corrupt_variants().items():
            for request in (b"init ready\n", b"validate 3\n", b"rollback 3\n"):
                with Workspace() as ws:
                    with open(os.path.join(ws.path, "state.json"), "wb") as handle:
                        handle.write(raw)
                    self.assertEqual(ws.run(request)[:2], (3, fail("CORRUPT")), (name, request))
                    self.assertEqual(ws.state_bytes(), raw, name)
                    self.assertEqual(ws.files(), ["state.json", "state.lock"], name)

    def test_the_constructed_states_used_elsewhere_are_valid(self):
        for value in (state(), state("PENDING", "edge", 1), state("BOOTED", "hub", 2), state("ACTIVE", "hub", 999),
                      state(revision=999), state(capacity=1)):
            self.assertEqual(lab.parse_state(lab.encode_state(value)), value)


    def test_revision_reachability(self):
        # Derive all reachable pairs from the transition graph, independently of the validator.
        phases = {"BASE"}
        for revision in range(1000):
            for phase in ("BASE", "PENDING", "BOOTED", "ACTIVE"):
                for profile in (("none",) if phase == "BASE" else ("edge", "hub")):
                    sample = state(phase, profile, revision)
                    if phase in phases:
                        lab.check_invariants(sample)
                    else:
                        with self.assertRaises(ValueError, msg=(phase, profile, revision)):
                            lab.check_invariants(sample)
            transitions = {"BASE": {"PENDING"}, "PENDING": {"BOOTED", "BASE"},
                           "BOOTED": {"ACTIVE", "BASE"}, "ACTIVE": {"BASE"}}
            phases = set().union(*(transitions[p] for p in phases))


class ReparsePoints(unittest.TestCase):
    def test_state_and_lock_reparse_attributes(self):
        flagged = mock.Mock(st_mode=stat.S_IFREG, st_nlink=1, st_file_attributes=0x400)
        for target in (lab.STATE, lab.LOCK):
            with mock.patch.object(lab, "_lstat", side_effect=lambda p: flagged if p == target else None), \
                    mock.patch.object(lab.os, "open") as opened:
                with self.assertRaises(lab.Refusal) as caught:
                    lab.check_paths()
                self.assertEqual(caught.exception.status, "IO_ERROR")
                opened.assert_not_called()

    @unittest.skipUnless(os.name == "nt", "Windows reparse points")
    def test_windows_link_refusal(self):
        for target in (lab.STATE, lab.LOCK):
            with Workspace() as ws:
                sentinel = os.path.join(ws.path, "sentinel")
                with open(sentinel, "wb") as handle:
                    handle.write(b"keep")
                try:
                    os.symlink(sentinel, os.path.join(ws.path, target))
                except OSError as exc:
                    if getattr(exc, "winerror", None) == 1314:
                        self.skipTest("Windows link privilege unavailable, attribute test still runs")
                    raise
                self.assertEqual(ws.run(b"init ready\n"), (3, fail("IO_ERROR"), b""))
                with open(sentinel, "rb") as handle:
                    self.assertEqual(handle.read(), b"keep")


class UnsafePaths(unittest.TestCase):
    def setUp(self):
        if os.name == "nt":
            self.skipTest("links, FIFOs and hard links are checked on POSIX here; Windows links have separate coverage")

    def check_refused(self, prepare, request=b"validate 3\n"):
        with Workspace() as ws:
            sentinel = os.path.join(ws.path, "sentinel")
            with open(sentinel, "wb") as handle:
                handle.write(b"keep")
            prepare(ws)
            listing = ws.files()
            code, out, err = ws.run(request)
            self.assertEqual((code, out, err), (3, fail("IO_ERROR"), b""))
            self.assertEqual(ws.files(), listing)
            with open(sentinel, "rb") as handle:
                self.assertEqual(handle.read(), b"keep")

    def test_links_fifos_and_hard_links_are_refused_before_access(self):
        good = lab.encode_state(state("ACTIVE", "hub", 3))

        def symlinked_state(ws):
            target = os.path.join(ws.path, "real.json")
            with open(target, "wb") as handle:
                handle.write(good)
            os.symlink(target, os.path.join(ws.path, "state.json"))

        def dangling_state(ws):
            os.symlink(os.path.join(ws.path, "nowhere"), os.path.join(ws.path, "state.json"))

        def fifo_state(ws):
            os.mkfifo(os.path.join(ws.path, "state.json"))

        def hardlinked_state(ws):
            ws.write_state(state("ACTIVE", "hub", 3))
            os.link(os.path.join(ws.path, "state.json"), os.path.join(ws.path, "copy.json"))

        def directory_state(ws):
            os.mkdir(os.path.join(ws.path, "state.json"))

        def symlinked_lock(ws):
            ws.write_state(state("ACTIVE", "hub", 3))
            os.symlink(os.path.join(ws.path, "elsewhere.lock"), os.path.join(ws.path, "state.lock"))

        def fifo_lock(ws):
            os.mkfifo(os.path.join(ws.path, "state.lock"))

        def hardlinked_lock(ws):
            with open(os.path.join(ws.path, "other"), "wb"):
                pass
            os.link(os.path.join(ws.path, "other"), os.path.join(ws.path, "state.lock"))

        for prepare in (symlinked_state, dangling_state, fifo_state, hardlinked_state, directory_state,
                        symlinked_lock, fifo_lock, hardlinked_lock):
            with self.subTest(prepare.__name__):
                self.check_refused(prepare)
        self.check_refused(dangling_state, b"init ready\n")
        self.assertFalse(os.path.exists(os.path.join("/", "nowhere")))


class Locking(unittest.TestCase):
    def test_a_held_lock_gives_busy_after_a_bounded_wait_and_changes_nothing(self):
        holder_code = (
            "import os, sys\n"
            "fd = os.open('state.lock', os.O_RDWR | os.O_CREAT | getattr(os, 'O_BINARY', 0), 0o600)\n"
            "if os.name == 'nt':\n"
            "    import msvcrt\n"
            "    os.lseek(fd, 0, os.SEEK_SET)\n"
            "    msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)\n"
            "else:\n"
            "    import fcntl\n"
            "    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)\n"
            "sys.stdout.write('held\\n')\n"
            "sys.stdout.flush()\n"
            "sys.stdin.read()\n")
        with Workspace() as ws:
            ws.write_state(state())
            before = ws.state_bytes()
            holder = subprocess.Popen([sys.executable, "-I", "-c", holder_code], stdin=subprocess.PIPE,
                                      stdout=subprocess.PIPE, cwd=ws.path, env=environment())
            try:
                self.assertEqual(holder.stdout.readline().strip(), b"held")
                start = time.monotonic()
                code, out, err = ws.run(b"apply 0 edge\n")
                elapsed = time.monotonic() - start
            finally:
                holder.stdin.close()
                holder.wait(timeout=20)
                holder.stdout.close()
            self.assertEqual((code, out, err), (3, fail("BUSY"), b""))
            self.assertGreaterEqual(elapsed, lab.LOCK_WAIT * 0.9)
            self.assertLess(elapsed, lab.LOCK_WAIT + 15)
            self.assertEqual(ws.state_bytes(), before)
            self.assertEqual(ws.files(), ["state.json", "state.lock"])

    def test_the_lock_is_taken_before_the_state_is_read(self):
        order = []
        with Workspace() as ws, inside(ws):
            ws.write_state(state())
            with mock.patch.object(lab, "acquire", lambda fd: order.append("lock")), \
                    mock.patch.object(lab, "load_state", lambda: order.append("read") or (state(), None)):
                lab.decide(["run"], _reader(b"plan 0 edge\n"), answer("lab-result 1", "status BLOCKED", "end"))
        self.assertEqual(order, ["lock", "read"])


class AtomicCommit(unittest.TestCase):
    def test_interruption_before_replace_leaves_the_old_state_and_no_temporary_file(self):
        for failure in (KeyboardInterrupt, OSError(28, "No space left")):
            with Workspace() as ws, inside(ws):
                ws.write_state(state())
                before = ws.state_bytes()
                with mock.patch.object(lab.os, "replace", side_effect=failure):
                    if failure is KeyboardInterrupt:
                        with self.assertRaises(KeyboardInterrupt):
                            lab.decide(["run"], _reader(b"apply 0 edge\n"), answer(*PENDING_COMMIT))
                    else:
                        self.assertEqual(lab.decide(["run"], _reader(b"apply 0 edge\n"), answer(*PENDING_COMMIT)),
                                         (3, fail("IO_ERROR")))
                self.assertEqual(ws.state_bytes(), before)
                self.assertEqual(ws.files(), ["state.json", "state.lock"])

    def test_interruption_after_replace_keeps_the_commit(self):
        with Workspace() as ws, inside(ws):
            ws.write_state(state())
            real = lab.os.replace

            def replace_then_interrupt(a, b):
                real(a, b)
                raise KeyboardInterrupt

            with mock.patch.object(lab.os, "replace", replace_then_interrupt):
                with self.assertRaises(KeyboardInterrupt):
                    lab.decide(["run"], _reader(b"apply 0 edge\n"), answer(*PENDING_COMMIT))
            self.assertEqual(ws.state(), state("PENDING", "edge", 1))
            self.assertEqual(ws.files(), ["state.json", "state.lock"])

    def test_foreign_temporary_files_are_left_alone(self):
        with Workspace() as ws, inside(ws):
            ws.write_state(state())
            foreign = "state.json.1.abcdef.tmp"
            with open(foreign, "wb") as handle:
                handle.write(b"not ours")
            self.assertEqual(lab.decide(["run"], _reader(b"apply 0 edge\n"), answer(*PENDING_COMMIT))[0], 0)
            with open(foreign, "rb") as handle:
                self.assertEqual(handle.read(), b"not ours")
            self.assertEqual(ws.files(), sorted([foreign, "state.json", "state.lock"]))

    def test_the_new_state_is_flushed_before_the_replace(self):
        calls = []
        with Workspace() as ws, inside(ws):
            ws.write_state(state())
            real_fsync, real_replace = lab.os.fsync, lab.os.replace
            with mock.patch.object(lab.os, "fsync", lambda fd: calls.append("fsync") or real_fsync(fd)), \
                    mock.patch.object(lab.os, "replace", lambda a, b: calls.append("replace") or real_replace(a, b)):
                lab.decide(["run"], _reader(b"apply 0 edge\n"), answer(*PENDING_COMMIT))
        self.assertEqual(calls[:2], ["fsync", "replace"])


class OutputFailure(unittest.TestCase):
    def test_a_failed_output_after_commit_does_not_undo_it(self):
        if not os.path.exists("/dev/full"):
            self.skipTest("no /dev/full")
        with Workspace() as ws:
            with open("/dev/full", "wb") as full:
                proc = subprocess.run([sys.executable, "-I", str(LAB), "run"], input=b"plan 0 edge\n", stdout=full,
                                      stderr=subprocess.PIPE, cwd=ws.path, env=environment(), timeout=60)
            self.assertEqual((proc.returncode, proc.stderr), (3, b""))
            self.assertIsNone(ws.state_bytes())

    def test_a_write_failure_after_commit_exits_3_and_keeps_the_state(self):
        with Workspace() as ws, inside(ws):
            ws.write_state(state())
            with mock.patch.object(lab, "decide", return_value=(0, ok("PENDING", "PENDING", "edge", 1))), \
                    mock.patch.object(lab.os, "write", side_effect=BrokenPipeError()):
                self.assertEqual(lab.main(["run"]), 3)


if __name__ == "__main__":
    unittest.main()
