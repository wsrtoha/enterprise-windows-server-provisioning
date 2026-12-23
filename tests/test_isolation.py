"""S1 and S4: what one run may touch. An audit hook in the child process records file opens for writing,
sockets and child processes. These requests are refused before the engine, so no PowerShell is needed; the
run with the engine is covered when PowerShell is present."""
import ast
import os
import subprocess
import sys
import unittest

from support import LAB, Workspace, environment, lab, needs_pwsh, state

AUDITED = r"""
import os, runpy, sys
seen = []
def hook(event, args):
    if event in ("subprocess.Popen", "os.posix_spawn"):
        seen.append([event, (args[0], args[1])])
    elif event.startswith("socket.") or event in ("os.system", "os.exec",
                                                "os.spawn", "os.startfile", "winreg.OpenKey", "winreg.CreateKey"):
        seen.append([event, str(args[0]) if args else ""])
    elif event == "open" and len(args) > 1 and isinstance(args[1], str) and any(c in args[1] for c in "wax+"):
        seen.append(["open", os.path.realpath(str(args[0]))])
    elif event == "open" and len(args) > 2 and isinstance(args[2], int) and args[2] & (os.O_WRONLY | os.O_RDWR | os.O_CREAT):
        seen.append(["open", os.path.realpath(str(args[0]))])
    elif event in ("os.remove", "os.rename", "os.replace", "os.mkdir", "os.rmdir", "os.symlink", "os.link", "shutil.rmtree"):
        seen.append([event, os.path.realpath(str(args[0]))])
sys.addaudithook(hook)
sys.argv = [sys.argv[1], "run"]
code = 0
try:
    runpy.run_path(sys.argv[0], run_name="__main__")
except SystemExit as exit:
    code = exit.code
finally:
    os.write(2, repr(seen).encode())
sys.exit(code)
"""


def audited(ws, stdin):
    proc = subprocess.run([sys.executable, "-I", "-c", AUDITED, str(LAB)], input=stdin, capture_output=True,
                          cwd=ws.path, env=environment(), timeout=120)
    return proc.returncode, proc.stdout, ast.literal_eval(proc.stderr.decode()) if proc.stderr else []


class Isolation(unittest.TestCase):
    def test_refused_requests_open_nothing_for_writing_and_start_nothing(self):
        for stdin, expected in ((b"init ready", 2), (b"\xff", 2), (b"plan 00 edge\n", 2)):
            with Workspace() as ws:
                code, out, events = audited(ws, stdin)
                self.assertEqual((code, events), (expected, []), stdin)
                self.assertEqual(ws.files(), [])

    def test_a_corrupt_state_creates_only_the_lock_and_starts_nothing(self):
        with Workspace() as ws:
            with open(os.path.join(ws.path, "state.json"), "wb") as handle:
                handle.write(b"{}")
            code, out, events = audited(ws, b"validate 0\n")
            self.assertEqual(code, 3)
            lock = os.path.realpath(os.path.join(ws.path, "state.lock"))
            self.assertEqual(events, [["open", lock]])

    @needs_pwsh
    def test_a_committed_run_writes_only_inside_the_workspace_and_starts_only_the_engine(self):
        with Workspace() as ws:
            code, out, events = audited(ws, b"init ready\n")
            self.assertEqual(code, 0)
            here = os.path.realpath(ws.path)
            command = lab.worker_command()
            expected = (None, subprocess.list2cmdline(command)) if os.name == "nt" else (command[0], command)
            launches = [e for e in events if e[0] in ("subprocess.Popen", "os.posix_spawn")]
            allowed = [[["subprocess.Popen", expected]]]
            if os.name == "posix":
                allowed.append([["subprocess.Popen", expected], ["os.posix_spawn", expected]])
            self.assertIn(launches, allowed)
            self.assertFalse([e for e in events if e[0].startswith("socket.")])
            for event, path in events:
                if event not in ("subprocess.Popen", "os.posix_spawn"):
                    self.assertTrue(path == here or path.startswith(here + os.sep), (event, path))
            self.assertEqual(ws.files(), ["state.json", "state.lock"])

    def test_the_audit_hook_itself_catches_writes_sockets_and_processes(self):
        planted = AUDITED.replace('runpy.run_path(sys.argv[0], run_name="__main__")',
                                  "open('planted.txt', 'w').close(); import socket; socket.socket().close(); "
                                  "import subprocess; subprocess.run([sys.executable, '-c', 'pass'])")
        with Workspace() as ws:
            proc = subprocess.run([sys.executable, "-I", "-c", planted, str(LAB)], capture_output=True, cwd=ws.path,
                                  env=environment(), timeout=60)
            events = [e[0] for e in ast.literal_eval(proc.stderr.decode())]
        self.assertIn("open", events)
        self.assertIn("socket.__new__", events)
        self.assertIn("subprocess.Popen", events)


if __name__ == "__main__":
    unittest.main()
