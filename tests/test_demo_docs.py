"""Demonstrations and documents: exact regeneration, failure handling, the diagram, examples, version, limits."""
import ast
import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from support import ROOT, Workspace, environment, lab, load_oracle, needs_pwsh

DOCS = ["README.md", "SECURITY.md"] + sorted(str(p.relative_to(ROOT)) for p in (ROOT / "docs").rglob("*.md"))


def read(path):
    return (ROOT / path).read_text(encoding="utf-8")


def read_bytes(path):
    with open(path, "rb") as handle:
        return handle.read()


def method_names():
    names = set()
    for path in sorted((ROOT / "tests").glob("test_*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.ClassDef):
                names.update(n.name for n in node.body if isinstance(n, ast.FunctionDef) and n.name.startswith("test_"))
    return names


def load_runner():
    spec = importlib.util.spec_from_file_location("run_demo_under_test", ROOT / "demo" / "run_demo.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


CANNED = {"command": "python -I lab.py run", "limitations": [],
          "counts": {"scenarios": {"FAIL": 0, "PASS": 8}, "steps": {"FAIL": 0, "PASS": 49}},
          "scenarios": [{"id": "T01", "label": "x", "check": "PASS",
                         "steps": [{"request": "init ready\n", "exit": 0, "check": "PASS",
                                    "answer": {"status": "BLOCKED"}}]}]}


class Demonstrations(unittest.TestCase):
    def test_scenarios_are_the_frozen_cases_t01_to_t08(self):
        _, cases = load_oracle()
        oracle = {c["id"]: c for c in cases}
        scenarios = json.loads(read("demo/scenarios.json"))
        self.assertEqual([s["id"] for s in scenarios], ["T01", "T02", "T03", "T04", "T05", "T06", "T07", "T08"])
        for s in scenarios:
            steps = oracle[s["id"]]["steps"]
            self.assertEqual([(st["request"].encode("ascii"), st["expect_exit"], st["expect_stdout"]) for st in s["steps"]],
                             [(bytes(st["stdin_bytes"]), st["exit"], st["stdout"]) for st in steps], s["id"])
            self.assertTrue(all(st["argv"] == [] for st in steps))

    @needs_pwsh
    def test_regenerated_results_match_the_committed_files_twice(self):
        with tempfile.TemporaryDirectory() as base:
            outputs = []
            for run in ("first", "second"):
                target = os.path.join(base, run)
                proc = subprocess.run([sys.executable, "-B", "demo/run_demo.py", "--output", target], cwd=ROOT,
                                      capture_output=True, env=environment(), timeout=600)
                self.assertEqual((proc.returncode, proc.stderr), (0, b""))
                outputs.append({n: read_bytes(os.path.join(target, n)) for n in ("results.json", "summary.md")})
            self.assertEqual(outputs[0], outputs[1])
            for name, data in outputs[0].items():
                self.assertEqual(data, (ROOT / "demo" / "results" / name).read_bytes(), name)
            self.assertEqual(sorted(os.listdir(base)), ["first", "second"])

    def test_demo_refuses_an_existing_output_directory_and_leaves_it_alone(self):
        with tempfile.TemporaryDirectory() as existing:
            marker = os.path.join(existing, "keep.txt")
            with open(marker, "w", encoding="ascii") as handle:
                handle.write("mine")
            proc = subprocess.run([sys.executable, "-B", "demo/run_demo.py", "--output", existing], cwd=ROOT,
                                  capture_output=True, env=environment(), timeout=60)
            self.assertEqual((proc.returncode, proc.stdout), (2, b""))
            self.assertEqual(os.listdir(existing), ["keep.txt"])
            self.assertEqual(read_bytes(marker), b"mine")

    def test_a_failed_write_leaves_no_partial_or_temporary_directory(self):
        runner = load_runner()
        with tempfile.TemporaryDirectory() as base:
            target = os.path.join(base, "out")
            real_write = runner.write_file
            calls = []

            def failing(directory, name, text):
                calls.append(name)
                if len(calls) == 2:
                    raise OSError("disk full")
                real_write(directory, name, text)

            with mock.patch.object(runner, "write_file", failing), mock.patch.object(sys, "stdout"), \
                    mock.patch.object(sys, "stderr"), mock.patch.object(runner, "build", return_value=CANNED):
                self.assertEqual(runner.main(["--output", target]), 2)
            self.assertEqual(calls, ["results.json", "summary.md"])
            self.assertEqual(os.listdir(base), [])

    def test_publish_never_replaces_an_existing_directory(self):
        runner = load_runner()
        with tempfile.TemporaryDirectory() as base:
            target = os.path.join(base, "out")
            os.mkdir(target, 0o700)
            before = os.stat(target)
            with self.assertRaises(FileExistsError):
                runner.publish(target, {"a.txt": "x"})
            self.assertEqual(os.listdir(target), [])
            after = os.stat(target)
            self.assertTrue(os.path.samestat(before, after))
            self.assertEqual(after.st_mode, before.st_mode)

    def test_a_failed_summary_write_exits_2_without_traceback(self):
        if not os.path.exists("/dev/full"):
            self.skipTest("no /dev/full on this platform")
        with open("/dev/full", "wb") as full:
            proc = subprocess.run([sys.executable, "-B", "demo/run_demo.py"], cwd=ROOT, stdout=full,
                                  stderr=subprocess.PIPE, env=environment(), timeout=600)
        self.assertEqual(proc.returncode, 2)
        self.assertNotIn(b"Traceback", proc.stderr)

    def test_scenarios_of_the_wrong_shape_exit_2_without_traceback(self):
        runner = load_runner()
        for bad in ([{"id": "T01"}], {"id": "T01"}, [{"id": "T01", "label": "x", "steps": []}],
                    [{"id": "T01", "label": "x", "steps": [{"request": 1, "expect_exit": 0, "expect_stdout": ""}]}]):
            with mock.patch.object(runner, "_read_scenarios", return_value=bad), \
                    mock.patch.object(sys, "stdout"), mock.patch.object(sys, "stderr"):
                self.assertEqual(runner.main([]), 2, bad)

    def test_a_timeout_is_a_fail_not_a_crash(self):
        runner = load_runner()
        scenarios = runner.load_scenarios()
        with mock.patch.object(runner.subprocess, "run", side_effect=subprocess.TimeoutExpired("x", 30)):
            row = runner.run_scenario(scenarios[1])
        self.assertEqual(row["check"], "FAIL")
        self.assertEqual({(s["exit"], s["check"]) for s in row["steps"]}, {(-1, "FAIL")})

    def test_unreadable_scenarios_exit_2_without_traceback(self):
        runner = load_runner()
        with mock.patch.object(runner, "load_scenarios", side_effect=ValueError("bad")), \
                mock.patch.object(sys, "stdout"), mock.patch.object(sys, "stderr"):
            self.assertEqual(runner.main([]), 2)

    def test_a_wrong_exit_line_or_any_stderr_is_a_fail(self):
        runner = load_runner()
        step = runner.load_scenarios()[0]["steps"][0]
        good = subprocess.CompletedProcess([], step["expect_exit"], step["expect_stdout"].encode(), b"")
        for proc, check in ((good, "PASS"),
                            (subprocess.CompletedProcess([], 1, good.stdout, b""), "FAIL"),
                            (subprocess.CompletedProcess([], 0, good.stdout.replace(b"BASE", b"BOOT"), b""), "FAIL"),
                            (subprocess.CompletedProcess([], 0, good.stdout, b"x"), "FAIL")):
            with mock.patch.object(runner.subprocess, "run", return_value=proc):
                self.assertEqual(runner.run_step("/nonexistent", step)["check"], check)

    def test_one_failing_step_fails_its_scenario_and_the_run(self):
        runner = load_runner()
        canned = json.loads(json.dumps(CANNED))
        canned["scenarios"][0]["steps"][0]["check"] = "FAIL"
        canned["counts"]["steps"] = {"FAIL": 1, "PASS": 48}
        with mock.patch.object(runner, "build", return_value=canned), mock.patch.object(sys, "stdout"):
            self.assertEqual(runner.main([]), 1)
        with mock.patch.object(runner, "build", return_value=CANNED), mock.patch.object(sys, "stdout"):
            self.assertEqual(runner.main([]), 0)

    def test_dangling_links_and_linked_ancestors_are_refused(self):
        runner = load_runner()
        with tempfile.TemporaryDirectory() as base:
            dangling = os.path.join(base, "dangling")
            os.symlink(os.path.join(base, "nowhere"), dangling)
            real = os.path.join(base, "real")
            os.mkdir(real)
            linked = os.path.join(base, "linked")
            os.symlink(real, linked)
            for target, error in ((dangling, FileExistsError), (os.path.join(linked, "out"), runner.UnsafePath)):
                with self.assertRaises(error):
                    runner.publish(target, {"a.txt": "x"})
            self.assertFalse(os.path.exists(os.path.join(base, "nowhere")))
            self.assertEqual(os.listdir(real), [])
            proc = subprocess.run([sys.executable, "-B", "demo/run_demo.py", "--output", os.path.join(linked, "out")],
                                  cwd=ROOT, capture_output=True, env=environment(), timeout=120)
            self.assertEqual((proc.returncode, proc.stdout), (2, b""))
            self.assertIn(b"symbolic link", proc.stderr)
            for target in (os.path.join(base, "real", "..", "x"), "../outside"):
                with self.assertRaises(runner.UnsafePath):
                    runner.publish(target, {"a.txt": "x"})
            self.assertEqual(os.listdir(real), [])

    def test_an_interrupted_write_removes_the_new_directory(self):
        runner = load_runner()
        with tempfile.TemporaryDirectory() as base:
            target = os.path.join(base, "out")
            with mock.patch.object(runner, "write_file", side_effect=KeyboardInterrupt):
                with self.assertRaises(KeyboardInterrupt):
                    runner.publish(target, {"a.txt": "x"})
            self.assertEqual(os.listdir(base), [])

    def test_summary_counts(self):
        results = json.loads(read("demo/results/results.json"))
        self.assertEqual(results["counts"], {"scenarios": {"FAIL": 0, "PASS": 8}, "steps": {"FAIL": 0, "PASS": 49}})
        self.assertIn("Scenarios: 8 PASS, 0 FAIL. Steps: 49 PASS, 0 FAIL.", read("demo/results/summary.md"))


class Documents(unittest.TestCase):
    def test_readme_diagram_is_the_source_diagram(self):
        block = re.search(r"```mermaid\n(.*?)```", read("README.md"), re.S).group(1)
        self.assertEqual(block, read("architecture/components.mmd"))

    @needs_pwsh
    def test_readme_example_runs_with_the_stated_result(self):
        readme = read("README.md")
        block = re.search(r"Output:\n\n```\n(.*?)```", readme, re.S).group(1).splitlines()
        with Workspace() as ws:
            got = []
            for request in ("init ready", "plan 0 edge", "apply 0 edge", "restart 1", "resume 2", "validate 3",
                            "rollback 3"):
                self.assertIn(request, readme)
                got.append(ws.run((request + "\n").encode())[1].decode().rstrip("\n"))
        self.assertEqual(block, got)

    def test_version_is_stated_consistently(self):
        self.assertEqual(lab.VERSION, "0.1.1")
        self.assertIn("Version 0.1.1.", read("README.md"))
        self.assertIn("version 0.1.1", read("docs/known-limitations.md"))

    def test_limitations_match_the_demo(self):
        table = read("docs/known-limitations.md")
        for item in json.loads(read("demo/results/results.json"))["limitations"]:
            self.assertIn("| %s | %s |" % (item["id"], item["text"]), table)

    def test_requirements_mapping_names_every_test_and_only_real_tests(self):
        named = set(re.findall(r"`(test_[a-z0-9_]+)`", read("docs/requirements-to-tests.md")))
        self.assertEqual(named, method_names())

    def test_test_coverage_counts_are_current(self):
        files = len(list((ROOT / "tests").glob("test_*.py")))
        self.assertIn("%d test methods in %d files" % (len(method_names()), files), read("docs/test-coverage.md"))

    def test_every_relative_link_resolves(self):
        for path in DOCS:
            for target in re.findall(r"\]\(([^)#]+)\)", read(path)):
                self.assertTrue((ROOT / path).parent.joinpath(target).resolve().is_file(), (path, target))

    def test_documents_never_claim_what_the_lab_does_not_do(self):
        text = " ".join(read(p) for p in DOCS).lower()
        for phrase in ("production-ready", "certified", "deploy to production", "supports windows server 20",
                       "provisions real", "compliant with", "tested on windows server"):
            self.assertNotIn(phrase, text)

    def test_no_web_addresses_outside_the_license(self):
        for path in DOCS:
            self.assertNotRegex(read(path), r"https?" + "://", path)

    def test_documents_use_no_em_dash(self):
        for path in DOCS + ["demo/results/summary.md"]:
            self.assertNotIn("\u2014", read(path), path)


if __name__ == "__main__":
    unittest.main()
