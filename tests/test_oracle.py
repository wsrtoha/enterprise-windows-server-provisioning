"""The 45 frozen acceptance scenarios (99 steps), each in its own fresh working directory, each step a separate
real process. Every expectation comes from the frozen file; persistence is checked after every step."""
import hashlib
import json
import unittest

from support import Workspace, lab, load_oracle, needs_pwsh

ORACLE_SHA256 = "bb3aecfcb412e548317cd1aa3eb0a093500f8ce7629e01873e93b0c34c305d38"
READ_ONLY = {"PLANNED", "UNCHANGED", "VERIFIED"}


class Oracle(unittest.TestCase):
    def test_oracle_file_is_the_frozen_bytes(self):
        raw, cases = load_oracle()
        self.assertEqual(hashlib.sha256(raw).hexdigest(), ORACLE_SHA256)
        self.assertEqual([c["id"] for c in cases], ["T%02d" % n for n in range(1, 46)])
        self.assertEqual(sum(len(c["steps"]) for c in cases), 99)

    @needs_pwsh
    def test_every_oracle_step(self):
        _, cases = load_oracle()
        for case in cases:
            with Workspace() as ws:
                for number, step in enumerate(case["steps"], 1):
                    before = ws.state_bytes()
                    code, out, err = ws.run(bytes(step["stdin_bytes"]), step["argv"])
                    where = "%s step %d" % (case["id"], number)
                    self.assertEqual((code, out.decode("ascii"), err.decode("ascii")),
                                     (step["exit"], step["stdout"], step["stderr"]), where)
                    body = json.loads(out)
                    after = ws.state_bytes()
                    if code != 0 or body["status"] in READ_ONLY or (body["status"] in ("PENDING", "BOOTED")
                                                                  and body["changes"] == [] and before is not None
                                                                  and json.loads(before)["phase"] == body["phase"]
                                                                  and json.loads(before)["revision"] == body["revision"]):
                        self.assertEqual(after, before, where)
                    else:
                        lab.parse_state(after)
                        stored = json.loads(after)
                        self.assertEqual((stored["phase"], stored["profile"], stored["revision"]),
                                         (body["phase"], body["profile"], body["revision"]), where)
                    self.assertEqual(sorted(set(ws.files()) - {"state.json", "state.lock"}), [], where)


if __name__ == "__main__":
    unittest.main()
