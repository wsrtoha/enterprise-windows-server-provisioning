"""S1 and S4: the adapter's side of the engine contract, checked with tiny stand-in workers.

The stand-ins below only print fixed answers. They make the adapter's fail-closed paths reachable without
PowerShell; they never stand in for the engine's decisions, which test_engine.py and the oracle cover.
"""
import contextlib
import json
import os
import sys
import tempfile
import textwrap
import time
import unittest
from unittest import mock

from support import Workspace, fail, lab, ok, state

STORED_PENDING = state("PENDING", "edge", 1)


_SCRIPTS = tempfile.TemporaryDirectory(prefix="lab-workers-")


def tearDownModule():
    _SCRIPTS.cleanup()


def worker(body):
    """Write a stand-in worker script into one temporary directory, removed after the module, and return its command."""
    handle = tempfile.NamedTemporaryFile("w", suffix=".py", dir=_SCRIPTS.name, delete=False)
    handle.write(textwrap.dedent(body))
    handle.close()
    return [sys.executable, "-I", handle.name]


def answer(*lines):
    return worker("import sys\nsys.stdin.read()\nsys.stdout.buffer.write(%r.encode('ascii'))\n" % ("\n".join(lines) + "\n"))


@contextlib.contextmanager
def inside(ws):
    previous = os.getcwd()
    os.chdir(ws.path)
    try:
        yield
    finally:
        os.chdir(previous)


def decide(ws, request, command):
    with inside(ws):
        return lab.decide(["run"], _reader(request), command)


def _reader(data):
    chunks = [data]

    def read(n):
        return chunks.pop(0)[:n] if chunks else b""
    return read


PENDING_COMMIT = ("lab-result 1", "status PENDING", "changes feature,cache", "phase PENDING", "profile edge",
                  "revision 1", "write yes", "capacity 8", "feature on", "cache 2", "startup manual",
                  "before present", "before_feature off", "before_cache 1", "before_startup manual", "end")


class WorkerFailures(unittest.TestCase):
    def setUp(self):
        self.ws = Workspace()
        self.ws.write_state(state())
        self.before = self.ws.state_bytes()

    def tearDown(self):
        self.ws.__exit__()

    def assertFailsClosed(self, command, status="IO_ERROR"):
        self.assertEqual(decide(self.ws, b"apply 0 edge\n", command), (3, fail(status)))
        self.assertEqual(self.ws.state_bytes(), self.before)
        self.assertEqual(self.ws.files(), ["state.json", "state.lock"])

    def test_a_valid_answer_commits(self):
        self.assertEqual(decide(self.ws, b"apply 0 edge\n", answer(*PENDING_COMMIT)),
                         (0, ok("PENDING", "PENDING", "edge", 1, ["feature", "cache"])))
        self.assertEqual(self.ws.state(), state("PENDING", "edge", 1))

    def test_nonzero_exit_stderr_and_timeout(self):
        self.assertFailsClosed(worker("import sys\nsys.stdin.read()\nsys.exit(1)\n"))
        self.assertFailsClosed(worker("import sys\nsys.stdin.read()\nsys.stderr.write('warning')\nsys.stdout.buffer.write(%r.encode('ascii'))\n"
                                      % ("\n".join(PENDING_COMMIT) + "\n")))
        start = time.monotonic()
        with mock.patch.object(lab, "WORKER_TIMEOUT", 1.0):
            with inside(self.ws):
                code, out = lab.decide(["run"], _reader(b"apply 0 edge\n"),
                                       worker("import time\ntime.sleep(30)\n"))
        self.assertEqual((code, out), (3, fail("IO_ERROR")))
        self.assertLess(time.monotonic() - start, 15)
        self.assertEqual(self.ws.state_bytes(), self.before)

    def test_plan_must_fit_capacity(self):
        self.ws.write_state(state(capacity=1))
        before = self.ws.state_bytes()
        for name, keys in (("edge", "feature,cache"), ("hub", "feature,cache,startup")):
            request = f"plan 0 {name}\n".encode()
            cmd = answer("lab-result 1", "status PLANNED", "changes " + keys, "phase BASE",
                         "profile none", "revision 0", "write no", "end")
            self.assertEqual(decide(self.ws, request, cmd), (3, fail("IO_ERROR")))
            refused = answer("lab-result 1", "status BLOCKED", "end")
            self.assertEqual(decide(self.ws, request, refused), (1, fail("BLOCKED")))
            self.assertEqual(self.ws.state_bytes(), before)

    def test_missing_executable(self):
        self.assertFailsClosed([os.path.join(self.ws.path, "no-such-worker")])
        with mock.patch.object(lab, "PWSH_CANDIDATES", (os.path.join(self.ws.path, "absent"),)):
            with self.assertRaises(lab.Refusal):
                lab.worker_command()

    def test_malformed_and_oversized_answers(self):
        bad = [
            (),
            ("lab-result 2", "status BLOCKED", "end"),
            ("lab-result 1", "status SUCCESS", "end"),
            ("lab-result 1", "status BLOCKED"),
            ("lab-result 1", "status BLOCKED", "end", "extra"),
            PENDING_COMMIT[:-1],
            PENDING_COMMIT[:7] + ("capacity 08",) + PENDING_COMMIT[8:],
            tuple(l.replace("cache 2", "cache 3") for l in PENDING_COMMIT),
            tuple(l.replace("revision 1", "revision 2") for l in PENDING_COMMIT),
            tuple(l.replace("changes feature,cache", "changes cache,feature") for l in PENDING_COMMIT),
            tuple(l.replace("changes feature,cache", "changes feature") for l in PENDING_COMMIT),
            tuple(l.replace("before_cache 1", "before_cache 2") for l in PENDING_COMMIT),
            tuple(l.replace("capacity 8", "capacity 1") for l in PENDING_COMMIT),
            tuple(l.replace("status PENDING", "status APPLIED") for l in PENDING_COMMIT),
            ("lab-result 1", "status MISSING", "end"),
            ("lab-result 1", "status PLANNED", "changes -", "phase PENDING", "profile edge", "revision 0",
             "write no", "end"),
            ("lab-result 1", "status BLOCKED", "end") + ("x" * 1100,),
        ]
        for lines in bad:
            self.assertFailsClosed(answer(*lines) if lines else worker("import sys\nsys.stdin.read()\n"))
        self.assertFailsClosed(worker("import sys\nsys.stdin.read()\nsys.stdout.buffer.write(b'lab-result 1\\r\\nstatus BLOCKED\\r\\nend\\r\\n')\n"))
        self.assertFailsClosed(worker("import sys\nsys.stdin.read()\nsys.stdout.buffer.write(b'\\xef\\xbb\\xbflab-result 1\\nstatus BLOCKED\\nend\\n')\n"))

    def test_the_worker_receives_exact_bytes_and_no_extra_environment(self):
        record = os.path.join(self.ws.path, "..", os.path.basename(self.ws.path) + ".seen")
        command = worker("import json, os, sys\ndata = sys.stdin.buffer.read()\n"
                         "open(%r, 'w').write(json.dumps([data.decode(), sorted(os.environ)]))\n"
                         "sys.stdout.buffer.write(b'lab-result 1\\nstatus BLOCKED\\nend\\n')\n" % record)
        self.assertEqual(decide(self.ws, b"plan 0 hub\n", command), (1, fail("BLOCKED")))
        with open(record) as handle:
            data, names = json.load(handle)
        os.unlink(record)
        self.assertEqual(data, "lab-worker 1\nverb plan\narg hub\nrevision 0\nstate present\nstate_revision 0\n"
                               "phase BASE\nprofile none\ncapacity 8\nfeature off\ncache 1\nstartup manual\n"
                               "before absent\nend\n")
        self.assertTrue({"POWERSHELL_TELEMETRY_OPTOUT", "POWERSHELL_UPDATECHECK"} <= set(names))
        self.assertTrue(set(names) <= set(lab.WORKER_ENV_KEEP) | {"POWERSHELL_TELEMETRY_OPTOUT",
                                                                  "POWERSHELL_UPDATECHECK",
                                                                  "DOTNET_CLI_TELEMETRY_OPTOUT", "DOTNET_NOLOGO",
                                                                  "LC_CTYPE", "__CF_USER_TEXT_ENCODING"})

    def test_the_fixed_command_line(self):
        with mock.patch.object(lab, "find_pwsh", return_value="/trusted/pwsh"):
            self.assertEqual(lab.worker_command(), ["/trusted/pwsh", "-NoLogo", "-NoProfile", "-NonInteractive",
                                                    "-File", lab.ENGINE])
        self.assertTrue(os.path.isabs(lab.ENGINE))


class AnswerChecks(unittest.TestCase):
    """check_answer is bookkeeping only; each case here is an answer the engine must never give."""

    def refuse(self, verb, old, status, view, new, argument="edge", revision=None):
        revision = old["revision"] if revision is None and old is not None else revision
        with self.assertRaises(lab.Refusal):
            lab.check_answer(verb, argument, revision, old, status, view, new)

    def view(self, s, status, changes=()):
        return {"status": status, "changes": list(changes), "phase": s["phase"], "profile": s["profile"],
                "revision": s["revision"]}

    def test_inconsistent_answers_are_refused(self):
        base, pending = state(), state("PENDING", "edge", 1)
        self.refuse("plan", None, "PLANNED", self.view(base, "PLANNED"), None)
        self.refuse("init", None, "MISSING", None, None)
        self.refuse("plan", base, "MISSING", None, None)
        self.refuse("validate", base, "VERIFIED", self.view(base, "VERIFIED"), None)
        self.refuse("plan", pending, "PLANNED", self.view(pending, "PLANNED"), None)
        self.refuse("apply", base, "PENDING", self.view(base, "PENDING"), None)
        self.refuse("restart", base, "BOOTED", self.view(state("BOOTED", "edge", 1), "BOOTED"),
                    state("BOOTED", "edge", 1))
        self.refuse("rollback", base, "ROLLED_BACK", self.view(base, "ROLLED_BACK"), state(revision=1))
        self.refuse("apply", base, "PENDING", self.view(pending, "PENDING", ["feature", "cache"]),
                    state("PENDING", "edge", 2))
        self.refuse("init", base, "INITIALIZED", self.view(base, "INITIALIZED"), state(), argument="ready")
        self.refuse("init", None, "INITIALIZED", self.view(base, "INITIALIZED"), state(), argument="blocked")
        self.refuse("plan", base, "PLANNED", self.view(base, "PLANNED", ["feature", "cache"]), None, argument="hub")
        self.refuse("apply", pending, "PENDING", self.view(pending, "PENDING"), None, argument="hub")
        self.refuse("plan", base, "BLOCKED", None, None, revision=4)
        self.refuse("apply", base, "LIMIT", None, None)

    def test_consistent_answers_pass(self):
        base, pending = state(), state("PENDING", "edge", 1)
        lab.check_answer("plan", "edge", 0, base, "PLANNED", self.view(base, "PLANNED", ["feature", "cache"]), None)
        lab.check_answer("apply", "edge", 0, base, "PENDING", self.view(pending, "PENDING", ["feature", "cache"]),
                         pending)
        lab.check_answer("apply", "edge", 1, pending, "PENDING", self.view(pending, "PENDING"), None)
        lab.check_answer("init", "ready", None, None, "INITIALIZED", self.view(base, "INITIALIZED"), base)
        lab.check_answer("init", "ready", None, base, "CONFLICT", None, None)
        lab.check_answer("plan", "edge", 0, None, "MISSING", None, None)
        lab.check_answer("plan", "hub", 3, base, "CONFLICT", None, None)


if __name__ == "__main__":
    unittest.main()


class Audit17Regressions(unittest.TestCase):
    """Findings from the v0.1.0 author audit. Each test failed on the tree before its fix."""

    def test_answers_inconsistent_with_the_request_are_refused(self):
        hub_commit = tuple(l.replace("profile edge", "profile hub").replace("cache 2", "cache 4")
                           .replace("startup manual", "startup auto", 1).replace("changes feature,cache",
                                                                                "changes feature,cache,startup")
                           for l in PENDING_COMMIT)
        cases = [
            (b"apply 7 edge\n", answer(*PENDING_COMMIT)),
            (b"apply 0 edge\n", answer(*hub_commit)),
            (b"plan 0 hub\n", answer("lab-result 1", "status PLANNED", "changes -", "phase BASE", "profile none",
                                     "revision 0", "write no", "end")),
            (b"init ready\n", answer("lab-result 1", "status LIMIT", "end")),
            (b"validate 5\n", answer("lab-result 1", "status BLOCKED", "end")),
        ]
        for request, command in cases:
            with Workspace() as ws:
                ws.write_state(state())
                before = ws.state_bytes()
                self.assertEqual(decide(ws, request, command), (3, fail("IO_ERROR")), request)
                self.assertEqual(ws.state_bytes(), before, request)

    def test_a_runaway_worker_is_stopped_at_the_output_bound(self):
        flood = worker("import sys, time\nsys.stdin.read()\nfor _ in range(160):\n    sys.stdout.write('x' * 65536)\n"
                       "    sys.stdout.flush()\ntime.sleep(60)\n")
        noisy = worker("import sys, time\nsys.stdin.read()\nsys.stderr.write('x')\nsys.stderr.flush()\ntime.sleep(60)\n")
        for command in (flood, noisy):
            with Workspace() as ws:
                ws.write_state(state())
                start = time.monotonic()
                with mock.patch.object(lab, "WORKER_TIMEOUT", 20.0):
                    self.assertEqual(decide(ws, b"plan 0 edge\n", command), (3, fail("IO_ERROR")))
                self.assertLess(time.monotonic() - start, 10)
