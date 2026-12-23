#!/usr/bin/env python3
"""Secret-scan gate: detect-secrets over the repository, checked against a narrow reviewed baseline.

Two separately labeled modes:
  default      detect-secrets 1.5.0 with its default filters (12 heuristic and allowlist filters), compared with
               tests/credential_baseline.json.
  --unfiltered the same scan with every default filter disabled (DEFAULT_FILTERS, checked against the installed
               detect-secrets), compared with tests/credential_baseline_unfiltered.json. Each extra hit there is a
               reviewed false positive with one fixed reason code; there is no pattern or file-wide exemption.

Every finding must match one reviewed entry in tests/credential_baseline.json exactly: same file,
same detector type, same line number and same hashed value (detect-secrets' sha1 of the value).
Any other finding fails, and so does a baseline entry that no longer matches anything (stale
entries are not kept "just in case"). Secret values and hashes are never printed.

Inside a git work tree only tracked files are scanned; otherwise all files. The two baseline files are the
only paths excluded from the scan, because their hashed values would match. Instead, each baseline is
checked twice: every entry must use exactly the fixed keys, a known detector type, an existing
repository path, a positive line number, a 40-hex hash and one of the reason codes in REASONS
(free text is refused); and a copy of the baseline with the hash values blanked is scanned on its
own and must produce no finding. This gate checks what detect-secrets detects; it is not a claim
of a complete secret scan.
Usage: python3 tests/credential_gate.py [--unfiltered] [--self-test]      (needs detect-secrets on PATH)
"""
import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ALLOWLIST = ROOT / "tests" / "credential_baseline.json"
ALLOWLIST_UNFILTERED = ROOT / "tests" / "credential_baseline_unfiltered.json"
DEFAULT_FILTERS = (
    "detect_secrets.filters.allowlist.is_line_allowlisted",
    "detect_secrets.filters.common.is_invalid_file",
    "detect_secrets.filters.heuristic.is_indirect_reference",
    "detect_secrets.filters.heuristic.is_likely_id_string",
    "detect_secrets.filters.heuristic.is_lock_file",
    "detect_secrets.filters.heuristic.is_non_text_file",
    "detect_secrets.filters.heuristic.is_not_alphanumeric_string",
    "detect_secrets.filters.heuristic.is_potential_uuid",
    "detect_secrets.filters.heuristic.is_prefixed_with_dollar_sign",
    "detect_secrets.filters.heuristic.is_sequential_string",
    "detect_secrets.filters.heuristic.is_swagger_file",
    "detect_secrets.filters.heuristic.is_templated_secret",
)
_KEY = ("filename", "type", "line_number", "hashed_secret")
REASONS = {
    "SYNTHETIC_SHA256_DIGEST": "sha256 digest of synthetic fixture content",
    "CHARSET_CONSTANT": "character-set constant used for input validation (unfiltered mode only)",
    "DOCUMENTATION_ADDRESS_RFC5737": "RFC 5737 documentation address used by the network guard test",
    "YAML_BLOCK_MARKER": "YAML block scalar marker reported by the keyword detector (unfiltered mode only)",
}
TYPES = {"Hex High Entropy String", "Base64 High Entropy String", "Secret Keyword", "Public IP (ipv4)"}


def _tracked(root: Path):
    try:
        out = subprocess.run(["git", "-C", str(root), "ls-files", "-z"], capture_output=True, check=True)
        files = [p for p in out.stdout.decode().split("\0") if p]
        return files or None
    except (OSError, subprocess.CalledProcessError):
        return None


BASELINES_REL = ("tests/credential_baseline.json", "tests/credential_baseline_unfiltered.json")


def installed_default_filters():
    from detect_secrets.settings import default_settings
    with default_settings() as st:
        return tuple(sorted(st.filters))


def scan(root: Path, unfiltered: bool = False) -> list:
    tracked = _tracked(root)
    if tracked:
        cmd = ["detect-secrets", "scan"] + [f for f in tracked if f not in BASELINES_REL]
    else:
        cmd = ["detect-secrets", "scan", "--all-files", "--exclude-files",
               r"^tests/credential_baseline(_unfiltered)?\.json$"]
    if unfiltered:
        for f in DEFAULT_FILTERS:
            cmd += ["--disable-filter", f]
    res = subprocess.run(cmd, cwd=str(root), capture_output=True, text=True, check=True)
    found = []
    for fname, items in json.loads(res.stdout)["results"].items():
        for x in items:
            found.append({"filename": fname, "type": x["type"], "line_number": x["line_number"],
                          "hashed_secret": x["hashed_secret"]})
    return found


def gate(root: Path, allow: list, unfiltered: bool = False) -> tuple:
    found = scan(root, unfiltered)
    key = lambda e: tuple(e[k] for k in _KEY)  # noqa: E731
    allowed = {key(e) for e in allow}
    seen = {key(e) for e in found}
    new = sorted((e["filename"], e["line_number"], e["type"]) for e in found if key(e) not in allowed)
    stale = sorted((e["filename"], e["line_number"], e["type"]) for e in allow if key(e) not in seen)
    return found, new, stale


def validate_baseline(root: Path, allow) -> list:
    """Structural check of the baseline plus a separate scan of its non-hash content."""
    problems = []
    if not isinstance(allow, list):
        return ["baseline is not a list"]
    for i, e in enumerate(allow):
        if not isinstance(e, dict) or set(e) != set(_KEY) | {"reason"}:
            problems.append(f"entry {i}: keys")
            continue
        h = e["hashed_secret"]
        if not (isinstance(h, str) and len(h) == 40 and all(c in "0123456789abcdef" for c in h)):
            problems.append(f"entry {i}: hash format")
        if e["type"] not in TYPES:
            problems.append(f"entry {i}: detector type")
        if e["reason"] not in REASONS:
            problems.append(f"entry {i}: reason must be one of {sorted(REASONS)}")
        ln = e["line_number"]
        if not (isinstance(ln, int) and not isinstance(ln, bool) and ln > 0):
            problems.append(f"entry {i}: line number")
        f = e["filename"]
        if not (isinstance(f, str) and not f.startswith("/") and ".." not in f.split("/") and (root / f).is_file()):
            problems.append(f"entry {i}: filename")
    if problems:
        return problems
    with tempfile.TemporaryDirectory() as d:
        blank = [dict(e, hashed_secret="") for e in allow]
        Path(d, "baseline-copy.json").write_text(json.dumps(blank, indent=1))
        res = subprocess.run(["detect-secrets", "scan", "--all-files"], cwd=d, capture_output=True, text=True, check=True)
        if json.loads(res.stdout)["results"]:
            problems.append("baseline content (hashes blanked) contains a detect-secrets finding")
    return problems


def self_test() -> bool:
    ok = True
    value = hashlib.sha256(b"synthetic secrets-gate self-test").hexdigest()   # computed, not stored
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        (root / "fixture.json").write_text('{\n  "digest": "' + value + '"\n}\n')
        base = scan(root)
        allow = [dict(e, reason="SYNTHETIC_SHA256_DIGEST") for e in base]
        _, new, stale = gate(root, allow)
        ok &= bool(base) and not new and not stale
        print(f"self-test reviewed fixture accepted: {'yes' if base and not new and not stale else 'NO'}")
        (root / "new.json").write_text('{\n  "key": "' + hashlib.sha256(b"new synthetic value").hexdigest() + '"\n}\n')
        _, new, _ = gate(root, allow)
        ok &= ("new.json", 2, "Hex High Entropy String") in new
        print(f"self-test new 64-hex credential detected: {'yes' if new else 'MISSED'}")
        (root / "new.json").unlink()
        (root / "fixture.json").write_text('{\n  "digest": "' + hashlib.sha256(b"changed synthetic value").hexdigest() + '"\n}\n')
        _, new, stale = gate(root, allow)
        ok &= bool(new) and bool(stale)
        print(f"self-test changed fixture value detected (and old entry stale): {'yes' if new and stale else 'MISSED'}")
        bad_reason = [dict(allow[0], reason="looks fine " + "api_key" + ' = "' + hashlib.sha256(b"x").hexdigest()[:20] + '"')]
        rej1 = validate_baseline(root, bad_reason)
        bad_path = [dict(allow[0], filename="../outside.json")]
        rej2 = validate_baseline(root, bad_path)
        ok &= bool(rej1) and bool(rej2)
        print(f"self-test baseline with free-text reason or outside path rejected: {'yes' if rej1 and rej2 else 'MISSED'}")
    with tempfile.TemporaryDirectory() as d:          # unfiltered mode: controls a default filter suppresses
        root = Path(d)
        seq = "".join(chr(c) for c in range(ord("A"), ord("Z") + 1)) + "0123"
        line = "api" + '_key = "' + seq + '"\n'
        (root / "control.py").write_text(line)
        (root / "CONTROLNOEXT").write_text(line)
        dflt = scan(root)
        unf = {e["filename"] for e in scan(root, unfiltered=True)}
        hit = not dflt and unf == {"control.py", "CONTROLNOEXT"}
        ok &= hit
        print(f"self-test unfiltered positive controls (ordinary and extensionless file; default filters hide them): "
              f"{'yes' if hit else 'MISSED'}")
    same = installed_default_filters() == DEFAULT_FILTERS
    ok &= same
    print(f"self-test DEFAULT_FILTERS equals the installed detect-secrets default filters: {'yes' if same else 'NO'}")
    return ok


def main() -> int:
    if shutil.which("detect-secrets") is None:
        print("detect-secrets not installed")
        return 2
    if "--self-test" in sys.argv:
        return 0 if self_test() else 1
    unfiltered = "--unfiltered" in sys.argv
    if unfiltered and installed_default_filters() != DEFAULT_FILTERS:
        print("detect-secrets default filters differ from DEFAULT_FILTERS: unfiltered mode not established")
        return 1
    allow = json.loads((ALLOWLIST_UNFILTERED if unfiltered else ALLOWLIST).read_text())
    problems = validate_baseline(ROOT, allow)
    for pr in problems:
        print(f"BASELINE REJECTED: {pr}")
    if problems:
        return 1
    found, new, stale = gate(ROOT, allow, unfiltered)
    for f, n, t in new:
        print(f"FINDING not in baseline: {f}:{n} {t}")
    for f, n, t in stale:
        print(f"STALE baseline entry: {f}:{n} {t}")
    print(f"detect-secrets ({'ALL default filters disabled' if unfiltered else 'default filters'}) raw findings: "
          f"{len(found)}; reviewed baseline entries: {len(allow)}; "
          f"new: {len(new)}; stale: {len(stale)}")
    return 1 if new or stale else 0


if __name__ == "__main__":
    sys.exit(main())
