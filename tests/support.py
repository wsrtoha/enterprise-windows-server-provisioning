"""Shared helpers. Every program run is a real child process: python -I <absolute lab.py> run, in a fresh
owner-only working directory outside the checkout, with literal stdin bytes and no shell."""
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LAB = ROOT / "lab.py"
ORACLE = ROOT / "tests" / "oracle" / "acceptance-oracle-v1.0.json"
TIMEOUT = 120


def load_lab():
    spec = importlib.util.spec_from_file_location("lab_under_test", LAB)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


lab = load_lab()
PWSH = lab.find_pwsh()
REQUIRE_PWSH = os.environ.get("LAB_REQUIRE_PWSH") == "1"


def needs_pwsh(test):
    """Skip without PowerShell 7 locally. With LAB_REQUIRE_PWSH=1 (set in CI) a missing pwsh fails instead."""
    if PWSH is not None:
        return test
    if REQUIRE_PWSH:
        def fail(self):
            self.fail("PowerShell 7 is required here and was not found")
        fail.__name__ = test.__name__ if callable(test) else "test_requires_pwsh"
        return fail if callable(test) else test
    return unittest.skip("PowerShell 7 is not installed in this environment")(test)


def environment():
    keep = ("PATH", "HOME", "SYSTEMROOT", "WINDIR", "TEMP", "TMP", "USERPROFILE", "LOCALAPPDATA", "APPDATA",
            "PROGRAMDATA", "SYSTEMDRIVE")
    env = {k: os.environ[k] for k in keep if k in os.environ}
    env["PYTHONHASHSEED"] = "0"
    return env


class Workspace:
    """A fresh owner-only working directory outside the checkout, removed afterward."""

    def __init__(self):
        self.path = tempfile.mkdtemp(prefix="lab-")
        os.chmod(self.path, 0o700)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        shutil.rmtree(self.path, ignore_errors=True)

    def run(self, stdin, extra=(), timeout=TIMEOUT):
        proc = subprocess.run([sys.executable, "-I", str(LAB), "run", *extra], input=stdin, capture_output=True,
                              cwd=self.path, env=environment(), timeout=timeout, shell=False)
        return proc.returncode, proc.stdout, proc.stderr

    def state_bytes(self):
        try:
            return (Path(self.path) / "state.json").read_bytes()
        except FileNotFoundError:
            return None

    def state(self):
        raw = self.state_bytes()
        return None if raw is None else json.loads(raw)

    def write_state(self, value):
        (Path(self.path) / "state.json").write_bytes(lab.encode_state(value))

    def files(self):
        return sorted(os.listdir(self.path))


def line(body):
    return (json.dumps(body, separators=(",", ":"), sort_keys=True) + "\n").encode("ascii")


def ok(status, phase, profile, revision, changes=()):
    return line({"changes": list(changes), "phase": phase, "profile": profile, "revision": revision, "status": status})


def fail(status):
    return line({"status": status})


def state(phase="BASE", profile="none", revision=0, capacity=8, before="auto"):
    """A valid stored state, built by hand."""
    initial = {"cache": 1, "feature": "off", "startup": "manual"}
    targets = {"edge": {"cache": 2, "feature": "on", "startup": "manual"},
               "hub": {"cache": 4, "feature": "on", "startup": "auto"}}
    settings = initial if phase == "BASE" else targets[profile]
    if before == "auto":
        before = None if phase == "BASE" else dict(initial)
    return {"before": before, "capacity": capacity, "phase": phase, "profile": profile, "revision": revision,
            "settings": dict(settings), "version": 1}


def load_oracle():
    raw = ORACLE.read_bytes()
    cases = json.loads(raw)["cases"]
    for case in cases:
        for step in case["steps"]:
            data = step["stdin_bytes"]
            if not isinstance(data, list) or not all(type(b) is int and 0 <= b <= 255 for b in data):
                raise ValueError("stdin_bytes must be a list of integers from 0 to 255")
    return raw, cases
