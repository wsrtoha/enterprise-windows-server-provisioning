"""S1: the exact request grammar, the 65-byte read bound and argument handling. None of these reach the engine."""
import os
import subprocess
import sys
import time
import unittest

from support import LAB, ROOT, Workspace, environment, fail, lab, load_oracle

VALID = [b"init ready\n", b"init blocked\n", b"plan 0 edge\n", b"plan 999 hub\n", b"apply 10 edge\n",
         b"apply 7 hub\n", b"restart 0\n", b"resume 1\n", b"validate 999\n", b"rollback 42\n"]


class Grammar(unittest.TestCase):
    def test_every_valid_form_parses(self):
        self.assertEqual([lab.parse_request(r) for r in VALID],
                         [("init", "ready", None), ("init", "blocked", None), ("plan", "edge", 0), ("plan", "hub", 999),
                          ("apply", "edge", 10), ("apply", "hub", 7), ("restart", None, 0), ("resume", None, 1),
                          ("validate", None, 999), ("rollback", None, 42)])

    def test_near_misses_are_invalid(self):
        for raw in (b"", b"\n", b"init ready", b"init ready\r\n", b"init ready\n\n", b"\xef\xbb\xbfinit ready\n",
                    b" init ready\n", b"init  ready\n", b"init ready \n", b"init\tready\n", b"Init ready\n",
                    b"init Ready\n", b"init edge\n", b"init\n", b"init ready 0\n", b"plan 0\n", b"plan edge\n",
                    b"plan 00 edge\n", b"plan 01 edge\n", b"plan +1 edge\n", b"plan -0 edge\n", b"plan 1000 edge\n",
                    b"plan 1.0 edge\n", b"plan 1e2 edge\n", b"plan 0 EDGE\n", b"plan 0 edge hub\n", b"plan 0 ready\n",
                    b"restart\n", b"restart 0 edge\n", b"restart 0 now\n", b"resume 0 \n", b"validate 0 hub\n",
                    b"rollback -1\n", b"run\n", b"init ready\nvalidate 0\n", b"plan \xd9\xa0 edge\n",
                    b"plan 0 edge\x00\n", b"\xff", b"x" * 64):
            with self.assertRaises(lab.Refusal, msg=raw) as caught:
                lab.parse_request(raw)
            self.assertEqual(caught.exception.status, "INVALID")


class ReadBound(unittest.TestCase):
    def test_64_bytes_are_read_completely_and_65_are_refused_at_once(self):
        def reader(chunks):
            def read(n):
                return chunks.pop(0)[:n] if chunks else b""
            return read

        self.assertEqual(lab.read_request(reader([b"x" * 64])), b"x" * 64)
        self.assertEqual(lab.read_request(reader([b"x" * 30, b"y" * 34])), b"x" * 30 + b"y" * 34)
        with self.assertRaises(lab.Refusal):
            lab.read_request(reader([b"x" * 65, b"never read"]))

    def test_no_read_ever_asks_past_byte_65(self):
        asked = []

        def read(n):
            asked.append(n)
            return b"a" * min(n, 7)

        with self.assertRaises(lab.Refusal):
            lab.read_request(read)
        self.assertLessEqual(65 - sum(min(n, 7) for n in asked[:-1]), asked[-1])
        self.assertEqual(sum(min(n, 7) for n in asked), 65)

    def test_65_bytes_without_eof_is_invalid_without_waiting(self):
        with Workspace() as ws:
            proc = subprocess.Popen([sys.executable, "-I", str(LAB), "run"], stdin=subprocess.PIPE,
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=ws.path, env=environment())
            try:
                proc.stdin.write(b"x" * 65)
                proc.stdin.flush()
                start = time.monotonic()
                out = proc.stdout.read()
                code = proc.wait(timeout=20)
                self.assertLess(time.monotonic() - start, 10)
            finally:
                proc.stdin.close()
                proc.stdout.close()
                proc.stderr.close()
                if proc.poll() is None:
                    proc.kill()
                    proc.wait()
            self.assertEqual((code, out), (2, fail("INVALID")))
            self.assertEqual(ws.files(), [])


class Arguments(unittest.TestCase):
    def test_wrong_arguments_are_usage_without_reading_input(self):
        for extra in (["extra"], ["run"], ["--help"], [""]):
            with Workspace() as ws:
                proc = subprocess.Popen([sys.executable, "-I", str(LAB), "run", *extra], stdin=subprocess.PIPE,
                                        stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=ws.path,
                                        env=environment())
                try:
                    out = proc.stdout.read()
                    code = proc.wait(timeout=20)
                    err = proc.stderr.read()
                finally:
                    proc.stdin.close()
                    proc.stdout.close()
                    proc.stderr.close()
                self.assertEqual((code, out, err), (2, fail("USAGE"), b""), extra)
                self.assertEqual(ws.files(), [])
        for argv in ([], ["Run"], ["init"]):
            with Workspace() as ws:
                proc = subprocess.run([sys.executable, "-I", str(LAB), *argv], stdin=subprocess.DEVNULL,
                                      capture_output=True, cwd=ws.path, env=environment(), timeout=20)
                self.assertEqual((proc.returncode, proc.stdout), (2, fail("USAGE")), argv)

    def test_syntax_cases_of_the_oracle_never_touch_the_workspace(self):
        _, cases = load_oracle()
        checked = 0
        for case in cases:
            if len(case["steps"]) != 1 or case["steps"][0]["exit"] != 2:
                continue
            step = case["steps"][0]
            with Workspace() as ws:
                code, out, err = ws.run(bytes(step["stdin_bytes"]), step["argv"])
                self.assertEqual((code, out.decode(), err.decode()), (step["exit"], step["stdout"], step["stderr"]),
                                 case["id"])
                self.assertEqual(ws.files(), [], case["id"])
            checked += 1
        self.assertEqual(checked, 29)


class Workspace_(unittest.TestCase):
    def test_the_checkout_and_shared_directories_are_refused(self):
        proc = subprocess.run([sys.executable, "-I", str(LAB), "run"], input=b"init ready\n", capture_output=True,
                              cwd=ROOT, env=environment(), timeout=20)
        self.assertEqual((proc.returncode, proc.stdout), (3, fail("IO_ERROR")))
        self.assertFalse((ROOT / "state.json").exists())
        self.assertFalse((ROOT / "state.lock").exists())
        if os.name != "nt":
            with Workspace() as ws:
                os.chmod(ws.path, 0o750)
                self.assertEqual(ws.run(b"init ready\n")[:2], (3, fail("IO_ERROR")))
                self.assertEqual(ws.files(), [])


if __name__ == "__main__":
    unittest.main()
