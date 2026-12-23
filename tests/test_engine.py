"""The PowerShell engine itself: a static review of its source, and direct runs over the worker protocol.

The direct runs need PowerShell 7 and are skipped without it (and fail in CI, where LAB_REQUIRE_PWSH=1).
"""
import re
import subprocess
import unittest

from support import PWSH, ROOT, environment, lab, needs_pwsh, state

SOURCE = (ROOT / "engine" / "provisioning.ps1").read_text(encoding="ascii")
CODE = re.sub(r"<#.*?#>", "", SOURCE, flags=re.S)
CODE = "\n".join(line.split("#", 1)[0] if not line.startswith("#Requires") else "" for line in CODE.splitlines())


def run_engine(payload):
    proc = subprocess.run(lab.worker_command(), input=payload, capture_output=True, env=lab.worker_environment(),
                          timeout=60)
    return proc.returncode, proc.stdout, proc.stderr


class StaticReview(unittest.TestCase):
    def test_requires_powershell_7_4_and_strict_mode(self):
        self.assertTrue(SOURCE.startswith("#Requires -Version 7.4\n"))
        self.assertIn("Set-StrictMode -Version 3.0", CODE)
        self.assertIn("$ErrorActionPreference = 'Stop'", CODE)

    def test_no_host_management_network_process_file_or_module_use(self):
        forbidden = [r"Invoke-Expression", r"\biex\b", r"Start-Process", r"Restart-Computer", r"Stop-Computer",
                     r"Set-Service", r"New-Service", r"Get-Service", r"ScheduledTask", r"Registry", r"HKLM", r"HKCU",
                     r"Set-ItemProperty", r"New-Item", r"Remove-Item", r"Set-Content", r"Out-File", r"Add-Content",
                     r"Invoke-WebRequest", r"Invoke-RestMethod", r"System\.Net", r"WebClient", r"Socket",
                     r"Import-Module", r"Add-Type", r"Diagnostics\.Process", r"CimInstance", r"WmiObject",
                     r"Install-WindowsFeature", r"Enable-WindowsOptionalFeature", r"\$env:", r"\[Environment\]",
                     r"System\.IO\.File", r"Get-Content", r"\bcmd\b", r"powershell\.exe", r"&\s*\$", r"\.\s+\$",
                     r"-EncodedCommand", r"ScriptBlock", r"Invoke-Command", r"New-PSSession", r"Enter-PSSession"]
        for pattern in forbidden:
            self.assertIsNone(re.search(pattern, CODE, flags=re.I), pattern)

    def test_the_only_external_calls_are_console_io_and_exit(self):
        types = set(re.findall(r"\[([A-Za-z][\w.]*)\]::", CODE))
        self.assertEqual(types, {"Console", "string"})
        generic = set(re.findall(r"\[([A-Za-z][\w.]*)\[[^\]]*\]\]::", CODE))
        self.assertEqual(generic, {"System.Collections.Generic.List"})

    def test_only_its_own_functions_and_set_strictmode_are_called(self):
        defined = set(re.findall(r"^function ([A-Za-z]+-[A-Za-z]+)", CODE, flags=re.M))
        used = set(re.findall(r"\b[A-Z][a-z]+-[A-Z][A-Za-z]*\b", CODE))
        self.assertEqual(used - defined, {"Set-StrictMode"})
        self.assertEqual(len(defined), 16)
        bare = re.sub(r"'[^']*'|\"[^\"]*\"", "''", CODE)
        words = set(re.findall(r"(?<![$\w.-])(?:if|elseif|else|foreach|return|exit|function|while|for|do|switch|try|"
                               r"catch|finally|trap|throw|break|continue|param|begin|process|end|filter|workflow|"
                               r"class|enum|using|data|dynamicparam|until|in)(?![\w-])", bare))
        self.assertEqual(words - {"if", "elseif", "else", "foreach", "return", "exit", "function", "in"}, set())
        self.assertNotIn("&", bare)


def request(verb, arg="-", revision="-", stored=None):
    """A worker protocol request, written field by field."""
    lines = ["lab-worker 1", "verb " + verb, "arg " + arg, "revision " + revision]
    if stored is None:
        lines.append("state absent")
    else:
        lines += ["state present", "state_revision %d" % stored["revision"], "phase " + stored["phase"],
                  "profile " + stored["profile"], "capacity %d" % stored["capacity"]]
        lines += ["%s %s" % (key, stored["settings"][key]) for key in ("feature", "cache", "startup")]
        if stored["before"] is None:
            lines.append("before absent")
        else:
            lines.append("before present")
            lines += ["before_%s %s" % (key, stored["before"][key]) for key in ("feature", "cache", "startup")]
    lines.append("end")
    return ("\n".join(lines) + "\n").encode()


class Direct(unittest.TestCase):
    @needs_pwsh
    def test_decisions_by_phase(self):
        cases = [
            (request("init", "blocked"), "lab-result 1\nstatus INITIALIZED\nchanges -\nphase BASE\nprofile none\n"
             "revision 0\nwrite yes\ncapacity 1\nfeature off\ncache 1\nstartup manual\nbefore absent\nend\n"),
            (request("init", "ready", stored=state()), "lab-result 1\nstatus CONFLICT\nend\n"),
            (request("init", "ready", stored=state("ACTIVE", "hub", 2)), "lab-result 1\nstatus CORRUPT\nend\n"),
            (request("validate", revision="3", stored=state(revision=3, capacity=1)),
             "lab-result 1\nstatus CORRUPT\nend\n"),
            (request("validate", revision="0"), "lab-result 1\nstatus MISSING\nend\n"),
            (request("plan", "edge", "0", state()), "lab-result 1\nstatus PLANNED\nchanges feature,cache\nphase BASE\n"
             "profile none\nrevision 0\nwrite no\nend\n"),
            (request("plan", "edge", "0", state(capacity=1)), "lab-result 1\nstatus BLOCKED\nend\n"),
            (request("apply", "hub", "5", state(revision=5)), "lab-result 1\nstatus PENDING\n"
             "changes feature,cache,startup\nphase PENDING\nprofile hub\nrevision 6\nwrite yes\ncapacity 8\n"
             "feature on\ncache 4\nstartup auto\nbefore present\nbefore_feature off\nbefore_cache 1\n"
             "before_startup manual\nend\n"),
            (request("apply", "edge", "999", state(revision=999)), "lab-result 1\nstatus LIMIT\nend\n"),
            (request("plan", "edge", "999", state(revision=999)), "lab-result 1\nstatus PLANNED\nchanges feature,cache\n"
             "phase BASE\nprofile none\nrevision 999\nwrite no\nend\n"),
            (request("restart", revision="3", stored=state("ACTIVE", "edge", 3)), "lab-result 1\nstatus BLOCKED\nend\n"),
            (request("rollback", revision="3", stored=state("ACTIVE", "edge", 3)), "lab-result 1\nstatus ROLLED_BACK\n"
             "changes feature,cache\nphase BASE\nprofile none\nrevision 4\nwrite yes\ncapacity 8\nfeature off\n"
             "cache 1\nstartup manual\nbefore absent\nend\n"),
            (request("validate", revision="3", stored=state("ACTIVE", "hub", 3)), "lab-result 1\nstatus VERIFIED\n"
             "changes -\nphase ACTIVE\nprofile hub\nrevision 3\nwrite no\nend\n"),
            (request("resume", revision="1", stored=state("PENDING", "hub", 1)), "lab-result 1\nstatus BLOCKED\nend\n"),
            (request("plan", "hub", "1", state("PENDING", "edge", 1)), "lab-result 1\nstatus CONFLICT\nend\n"),
            (request("plan", "hub", "2", state("PENDING", "edge", 1)), "lab-result 1\nstatus CONFLICT\nend\n"),
            (request("validate", revision="3", stored=dict(state("ACTIVE", "hub", 3), settings={"cache": 2, "feature": "on", "startup": "auto"})),
             "lab-result 1\nstatus CORRUPT\nend\n"),
        ]
        for r, phase in enumerate(("BASE", "PENDING", "BOOTED", "ACTIVE"), 1):
            broken = state(phase, "none" if phase == "BASE" else "edge", r)
            self.assertEqual(run_engine(request("validate", revision=str(r), stored=broken)),
                             (0, b"lab-result 1\nstatus CORRUPT\nend\n", b""))
        for payload, expected in cases:
            self.assertEqual(run_engine(payload), (0, expected.encode(), b""), payload)

    @needs_pwsh
    def test_protocol_errors_exit_nonzero_with_no_answer(self):
        for payload in (b"", b"lab-worker 2\n", request("init", "ready")[:-1], request("init", "ready") + b"x\n",
                        request("init", "edge"), request("plan", "edge", "01", state()), request("shutdown"),
                        request("restart", "edge", "0", state()), b"\xff\n", b"lab-worker 1\n" * 200):
            code, out, err = run_engine(payload)
            self.assertNotEqual(code, 0, payload)
            self.assertEqual(out, b"", payload)


if __name__ == "__main__":
    unittest.main()
