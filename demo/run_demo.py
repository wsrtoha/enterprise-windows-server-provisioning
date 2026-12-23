#!/usr/bin/env python3
"""Run the eight labeled demonstration scenarios through the real command and summarize them.

Usage, from the repository root:
  python3 -B demo/run_demo.py                     print the Markdown summary
  python3 -B demo/run_demo.py --output NEW_DIR    also write results.json and summary.md into NEW_DIR

Each scenario runs its steps in a fresh owner-only working directory, one child process per step:
`python -I <absolute path>/lab.py run` with the request on standard input. Every step therefore starts a new
process that must find the state the previous one committed. The runner checks each exact output line, exit
code and empty standard error against demo/scenarios.json. The status is what the lab answered; the check
(PASS or FAIL) says whether that answer was the expected one, so BLOCKED or CONFLICT with exit 1 is an expected
answer here, not a failure of the demonstration. The lab needs PowerShell 7; without it every step answers
IO_ERROR and every scenario fails.

NEW_DIR must not exist, must not contain a .. component, and none of its existing parent directories may be a
symbolic link. The runner creates it with an exclusive mkdir, so an existing path or a dangling link is never
replaced, and writes each file with an exclusive create. If any write fails, including the summary on standard
output, or the run is interrupted, the runner tries to remove the directory it created. Cleanup ignores errors,
so check for partial output after a failure.

A step whose child run times out is reported as a FAIL, not a crash.

Exit: 0 every check passed, 1 a check failed, 130 interrupted, 2 bad usage, unreadable or malformed
scenarios, an output directory that was refused or not written, or a failed write to standard output.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEMO = ROOT / "demo"
LAB = ROOT / "lab.py"
LIMITATIONS = [
    {"id": "invented-settings-only",
     "text": "Every profile and setting is invented. Nothing here reads or changes a real server."},
    {"id": "simulated-boot",
     "text": "restart writes a boot marker in the lab state. No operating system restarts, and a real reboot is not modeled."},
    {"id": "trusted-workspace",
     "text": "The working directory must be private and trusted. Hostile same-user processes are out of scope."},
]
SCENARIO_KEYS = {"id": str, "label": str, "steps": list}
STEP_KEYS = {"request": str, "expect_exit": int, "expect_stdout": str}


def _read_scenarios():
    with open(DEMO / "scenarios.json", encoding="utf-8") as handle:
        return json.load(handle)


def load_scenarios():
    """Read demo/scenarios.json and check its shape. Raises OSError or ValueError."""
    scenarios = _read_scenarios()
    if not isinstance(scenarios, list) or not scenarios:
        raise ValueError("scenarios must be a non-empty list")
    for scenario in scenarios:
        if not isinstance(scenario, dict) or set(scenario) != set(SCENARIO_KEYS) or not all(
                type(scenario[k]) is t for k, t in SCENARIO_KEYS.items()) or not scenario["steps"]:
            raise ValueError("a scenario has the wrong shape")
        for step in scenario["steps"]:
            if not isinstance(step, dict) or set(step) != set(STEP_KEYS) or not all(
                    type(step[k]) is t for k, t in STEP_KEYS.items()):
                raise ValueError("a step has the wrong shape")
    return scenarios


def environment():
    keep = ("PATH", "HOME", "SYSTEMROOT", "WINDIR", "TEMP", "TMP", "USERPROFILE", "LOCALAPPDATA", "APPDATA",
            "PROGRAMDATA", "SYSTEMDRIVE")
    return {k: os.environ[k] for k in keep if k in os.environ}


def run_step(workspace, step):
    try:
        proc = subprocess.run([sys.executable, "-I", str(LAB), "run"], input=step["request"].encode("ascii"),
                              capture_output=True, cwd=workspace, env=environment(), timeout=120, shell=False)
    except subprocess.TimeoutExpired:
        return {"request": step["request"], "exit": -1, "answer": None, "check": "FAIL"}
    stdout = proc.stdout.decode("ascii", "replace")
    passed = proc.returncode == step["expect_exit"] and stdout == step["expect_stdout"] and proc.stderr == b""
    try:
        answer = json.loads(stdout)
    except ValueError:
        answer = None
    return {"request": step["request"], "exit": proc.returncode, "answer": answer,
            "check": "PASS" if passed else "FAIL"}


def run_scenario(scenario):
    workspace = tempfile.mkdtemp(prefix="lab-demo-")
    try:
        os.chmod(workspace, 0o700)
        steps = [run_step(workspace, step) for step in scenario["steps"]]
    finally:
        shutil.rmtree(workspace, ignore_errors=True)
    return {"id": scenario["id"], "label": scenario["label"], "steps": steps,
            "check": "PASS" if all(s["check"] == "PASS" for s in steps) else "FAIL"}


def build(scenarios=None):
    scenarios = scenarios if scenarios is not None else load_scenarios()
    rows = [run_scenario(s) for s in scenarios]
    steps = [s for r in rows for s in r["steps"]]
    counts = {"scenarios": {c: sum(r["check"] == c for r in rows) for c in ("PASS", "FAIL")},
              "steps": {c: sum(s["check"] == c for s in steps) for c in ("PASS", "FAIL")}}
    return {"command": "python -I lab.py run", "scenarios": rows, "counts": counts, "limitations": LIMITATIONS}


def describe(answer):
    if not answer:
        return "no answer"
    if set(answer) == {"status"}:
        return answer["status"]
    changes = ", ".join(answer["changes"]) or "none"
    return "%s: phase %s, profile %s, revision %d, changes %s" % (
        answer["status"], answer["phase"], answer["profile"], answer["revision"], changes)


def markdown(results):
    lines = ["# Demonstration summary", "",
             "Each step ran the real command once, as a new process in the scenario's working directory. The answer "
             "is what the lab said; check says whether it matched the expected answer.", ""]
    for r in results["scenarios"]:
        lines += ["## %s %s (%s)" % (r["id"], r["label"], r["check"]), "",
                  "| Request | Answer | Exit | Check |", "|---|---|---|---|"]
        for s in r["steps"]:
            lines.append("| `%s` | %s | %d | %s |" % (s["request"].rstrip("\n"), describe(s["answer"]), s["exit"],
                                                      s["check"]))
        lines.append("")
    c = results["counts"]
    lines += ["Scenarios: %d PASS, %d FAIL. Steps: %d PASS, %d FAIL." % (
        c["scenarios"]["PASS"], c["scenarios"]["FAIL"], c["steps"]["PASS"], c["steps"]["FAIL"]), "",
        "## Limitations", ""]
    lines += ["- LIMITATION %s: %s" % (item["id"], item["text"]) for item in results["limitations"]]
    return "\n".join(lines) + "\n"


def write_file(directory, name, text):
    fd = os.open(os.path.join(directory, name), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
    with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)


class UnsafePath(Exception):
    """The output path uses .. or passes through a symbolic link."""


def check_ancestors(target):
    """Refuse a target that uses a .. component or whose existing parent directories include a symbolic link.

    A .. component is refused before anything else, because a path such as link/../out would resolve through
    the link while a normalized path would hide it.
    """
    if ".." in target.replace(os.sep, "/").split("/"):
        raise UnsafePath()
    parent = os.path.dirname(os.path.abspath(target))
    while True:
        if os.path.islink(parent):
            raise UnsafePath()
        above = os.path.dirname(parent)
        if above == parent:
            return
        parent = above


def publish(target, files):
    """Create target exclusively, write every file into it, and remove it again if anything fails."""
    check_ancestors(target)
    os.mkdir(target, 0o755)
    try:
        for name, text in files.items():
            write_file(target, name, text)
    except BaseException:
        shutil.rmtree(target, ignore_errors=True)
        raise


def run(args):
    if args and not (len(args) == 2 and args[0] == "--output"):
        print("usage: python3 -B demo/run_demo.py [--output NEW_DIR]", file=sys.stderr)
        return 2
    try:
        scenarios = load_scenarios()
    except (OSError, ValueError):
        print("cannot read demo/scenarios.json", file=sys.stderr)
        return 2
    if args:
        try:
            check_ancestors(args[1])
        except UnsafePath:
            print("the output path must not use .. or pass through a symbolic link", file=sys.stderr)
            return 2
        if os.path.lexists(args[1]):
            print("the output directory must not exist yet", file=sys.stderr)
            return 2
    results = build(scenarios)
    summary = markdown(results)
    created = None
    if args:
        try:
            publish(args[1], {"results.json": json.dumps(results, indent=2, sort_keys=True) + "\n",
                              "summary.md": summary})
        except FileExistsError:
            print("the output directory must not exist yet", file=sys.stderr)
            return 2
        except UnsafePath:
            print("the output path must not use .. or pass through a symbolic link", file=sys.stderr)
            return 2
        except OSError:
            print("cannot write the output directory", file=sys.stderr)
            return 2
        created = args[1]
    try:
        try:
            sys.stdout.write(summary)
            sys.stdout.flush()
        except OSError:
            try:
                sys.stdout = open(os.devnull, "w", encoding="utf-8")
            except OSError:
                pass
            if created:
                shutil.rmtree(created, ignore_errors=True)
            return 2
    except KeyboardInterrupt:
        if created:
            shutil.rmtree(created, ignore_errors=True)
        raise
    return 0 if results["counts"]["steps"]["FAIL"] == 0 else 1


def main(args):
    """Run once. Ctrl-C ends the runner with exit 130, after removing any output directory it created."""
    try:
        return run(args)
    except KeyboardInterrupt:
        return 130

if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
