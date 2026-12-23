"""S1 and S4: interruption, non-blocking input and broken output streams for the real command."""
import os
import signal
import subprocess
import sys
import time
import unittest
import unittest.mock

from support import LAB, Workspace, environment, fail, lab


class Streams(unittest.TestCase):
    def test_interrupt_during_a_blocked_read_exits_130_quietly(self):
        if os.name == "nt":
            self.skipTest("SIGINT delivery to a child differs on Windows")
        with Workspace() as ws:
            proc = subprocess.Popen([sys.executable, "-I", str(LAB), "run"], stdin=subprocess.PIPE,
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=ws.path, env=environment())
            try:
                proc.stdin.write(b"init")
                proc.stdin.flush()
                time.sleep(1.0)
                proc.send_signal(signal.SIGINT)
                out, err = proc.communicate(timeout=20)
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait()
                for stream in (proc.stdin, proc.stdout, proc.stderr):
                    stream.close()
            self.assertEqual((proc.returncode, out, err), (130, b"", b""))
            self.assertEqual(ws.files(), [])

    def test_a_closed_output_exits_3_without_traceback(self):
        with Workspace() as ws:
            read_end, write_end = os.pipe()
            os.close(read_end)
            proc = subprocess.run([sys.executable, "-I", str(LAB), "run"], input=b"x\n", stdout=write_end,
                                  stderr=subprocess.PIPE, cwd=ws.path, env=environment(), timeout=20)
            os.close(write_end)
            self.assertEqual((proc.returncode, proc.stderr), (3, b""))

    def test_non_blocking_input_waits_on_select(self):
        reads = iter([BlockingIOError(), b"plan 0 edge\n", b""])
        waits = []

        def read(fd, n):
            item = next(reads)
            if isinstance(item, Exception):
                raise item
            return item

        with unittest.mock.patch.object(lab.os, "read", read), \
                unittest.mock.patch.object(lab.select, "select", lambda r, w, x: waits.append((r, w)) or (r, w, x)):
            self.assertEqual(lab.read_request(), b"plan 0 edge\n")
        self.assertEqual(waits, [([0], [])])

    def test_a_full_non_blocking_output_waits_on_select(self):
        outcomes = iter([BlockingIOError(), None])
        waits, written = [], []

        def write(fd, data):
            item = next(outcomes)
            if isinstance(item, Exception):
                raise item
            written.append(bytes(data))
            return len(data)

        with unittest.mock.patch.object(lab.os, "write", write), \
                unittest.mock.patch.object(lab.select, "select", lambda r, w, x: waits.append((r, w)) or (r, w, x)):
            lab._write_all(1, fail("BUSY"))
        self.assertEqual((waits, written), ([([], [1])], [fail("BUSY")]))


if __name__ == "__main__":
    unittest.main()
