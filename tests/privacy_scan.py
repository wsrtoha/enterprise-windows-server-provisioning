#!/usr/bin/env python3
"""Privacy scan of the repository: file names and the full content of every file, this file included.

Generic rules, each proven by --self-test:
  P-1 web addresses (http or https). The repository needs none, so every one is reported.
  P-2 email addresses.
  P-3 IPv4 addresses outside the documentation ranges 192.0.2.0/24, 198.51.100.0/24 and 203.0.113.0/24.
      A dotted quad is also reported when its spelling is ambiguous: a leading zero in any octet, or a decimal
      digit outside ASCII. An ambiguous quad is never parsed as an address.
  P-4 private key blocks and quoted secret assignments.
  P-5 terms from a private list named by the PRIVACY_DENYLIST environment variable (compared by sha256).
  P-6 regular expressions from a private file named by the PRIVACY_PATTERNS environment variable.
  P-7 absolute home-directory paths.
P-5 and P-6 are kept outside the repository. A finding names the rule, the file and the line, never the matched
text. A file name that itself matches a private rule is replaced by a digest. No output of this program can
carry a configured term, a configured pattern, or a path that matches one.

Configured private rules must work or the run stops. A file named by either variable must exist, decode as
UTF-8 and hold at least one usable entry. A denylist entry is usable when it is one to three words, each
starting with a letter and at least three characters long. Anything else is refused rather than counted,
because the matcher could never match it. Every pattern must compile. With neither variable set, only the
public rules run.

The scan must be complete or it fails. The root must be an existing readable directory that is not a symlink,
and it must hold at least one file. A clean verdict over nothing, or over a tree that was only partly read,
would mean nothing. Inside a git work tree the tracked files are scanned (git ls-files) and a
tracked path missing from disk is refused. Outside git every file is scanned except .git and caches. A file
that does not decode as UTF-8 is reported as binary and still has its name scanned.

The only accepted findings are the exact entries of tests/privacy_reviewed.json: each names one rule, one
path, one line number and the sha256 of that whole line, with a fixed reason code. The same text on another
line or in another file still fails, and an entry that matches nothing fails as stale. The private rules can
never be accepted this way.

Exit: 0 complete scan and nothing new, 1 findings, 2 configuration or root refused, 3 scan incomplete.
Usage: python3 tests/privacy_scan.py [--self-test | --root DIR]
"""
import hashlib
import ipaddress
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parent.parent
SKIP_DIRS = {".git", "__pycache__"}
AT = "@"
DOC_NETS = [ipaddress.ip_network(n) for n in ("192.0.2.0/24", "198.51.100.0/24", "203.0.113.0/24")]
RULES = [
    ("P-1", re.compile(r"\bhttps?" + ":" + r"//[^\s)>\]'\"`]+", re.I)),
    ("P-2", re.compile(r"[A-Za-z0-9._%+-]+" + AT + r"[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}")),
    ("P-4", re.compile("-----BEGIN [A-Z ]*PRIV" + "ATE KEY-----|(?i:\\b(api[_-]?key|secret|password|token)\\b\\s*[:=]"
                       "\\s*['\"][^'\"]{8,}['\"])")),
    ("P-7", re.compile("/ho" + "me/(?!runner\\b)[a-z][a-z0-9_-]*/|/Us" + "ers/[A-Za-z][^/\\s]*/|[A-Za-z]:\\\\Us"
                       + "ers\\\\")),
]
QUAD_ASCII = re.compile(r"(?<![0-9.])([0-9]{1,3})\.([0-9]{1,3})\.([0-9]{1,3})\.([0-9]{1,3})(?![0-9.])")
QUAD_ANY = re.compile(r"(?<![^\W\d_.])(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})(?![\d.])", re.UNICODE)
WORD = re.compile(r"[A-Za-z][A-Za-z'-]{2,}")
TERM = re.compile(r"[A-Za-z][A-Za-z'-]{2,}(?: [A-Za-z][A-Za-z'-]{2,}){0,2}")
PRIVATE_RULES = ("P-5", "P-6")
REVIEWED_FILE = "tests/privacy_reviewed.json"
REVIEW_REASONS = {"SCANNER_REGRESSION_PROBE": "synthetic input of a frozen scanner regression case",
                  "LICENSE_CANONICAL_URL": "canonical Apache-2.0 address in the unmodified LICENSE file"}
# A reason that holds for one rule at one path only. It is not a path exemption: the finding is still
# produced by its rule and still has to be matched by an exact line number and line digest.
REASON_SCOPE = {"LICENSE_CANONICAL_URL": ("P-1", "LICENSE")}
RULE_IDS = ("P-1", "P-2", "P-3", "P-4", "P-5", "P-6", "P-7")
HEX64 = re.compile(r"[0-9a-f]{64}")
CONFIG_BYTES = 1 << 20
DENY, PRIVATE_PATTERNS = set(), []


class ConfigError(Exception):
    """A configured private rule file, the root, or the reviewed-findings file is unusable. Exit 2.
    The message names only the variable or the kind of fault, never a path or a configured value."""


class ScanError(Exception):
    """The tree could not be read completely, so no verdict is given. Exit 3."""


def _regular_bytes(path, limit, what):
    """Read at most limit bytes of an ordinary file. Anything else is refused before a read can block."""
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0))
    except OSError:
        raise ConfigError("%s cannot be opened" % what) from None
    try:
        st = os.fstat(fd)
        if not os.path.stat.S_ISREG(st.st_mode):
            raise ConfigError("%s is not a regular file" % what)
        if st.st_size > limit:
            raise ConfigError("%s is larger than the bound this program reads" % what)
        data = b""
        while len(data) <= limit:
            chunk = os.read(fd, 65536)
            if not chunk:
                break
            data += chunk
    except OSError:
        raise ConfigError("%s cannot be read" % what) from None
    finally:
        os.close(fd)
    if len(data) > limit:
        raise ConfigError("%s is larger than the bound this program reads" % what)
    return data


def _entries(variable):
    path = os.environ.get(variable)
    if path is None:
        return None
    try:
        text = _regular_bytes(path, CONFIG_BYTES, "the file named by %s" % variable).decode("utf-8")
    except UnicodeDecodeError:
        raise ConfigError("%s is set but its file cannot be read as UTF-8 text" % variable) from None
    lines = [line.strip() for line in text.splitlines() if line.strip() and not line.strip().startswith("#")]
    if not lines:
        raise ConfigError("%s is set but its file holds no usable entry" % variable)
    return lines


def load_private():
    """Return (denylist hashes, compiled patterns) from the environment, or raise ConfigError."""
    terms = _entries("PRIVACY_DENYLIST")
    deny = set()
    unusable = 0
    for term in terms or []:
        if TERM.fullmatch(term) is None:
            unusable += 1
            continue
        deny.add(_sha(" ".join(term.split())))
    if unusable:
        raise ConfigError("PRIVACY_DENYLIST holds %d entry or entries the matcher cannot match" % unusable)
    patterns = []
    for line in _entries("PRIVACY_PATTERNS") or []:
        try:
            patterns.append(re.compile(line))
        except (re.error, OverflowError, RecursionError, MemoryError):
            raise ConfigError("PRIVACY_PATTERNS is set but one of its patterns cannot be compiled") from None
    return deny, patterns


def _sha(text):
    return hashlib.sha256(text.lower().encode()).hexdigest()


def _phrases(text):
    """Every run of one to three consecutive words, with the words joined by one space."""
    words = [m.group(0) for m in WORD.finditer(text)]
    for n in (1, 2, 3):
        for k in range(len(words) - n + 1):
            yield " ".join(words[k:k + n])


def check_text(text, deny=None, patterns=None):
    """Rule ids that match one line of text."""
    deny = DENY if deny is None else deny
    patterns = PRIVATE_PATTERNS if patterns is None else patterns
    found = [rule for rule, rx in RULES if rx.search(text)]
    for m in QUAD_ANY.finditer(text):
        octets = m.groups()
        if not all(o.isascii() for o in octets):
            found.append("P-3")                        # a decimal digit outside ASCII: ambiguous, never parsed
            break
        if any(int(o) > 255 for o in octets):
            continue                                   # not an address
        if any(len(o) > 1 and o.startswith("0") for o in octets):
            found.append("P-3")                        # ambiguous spelling: reported, never parsed
            break
        addr = ipaddress.IPv4Address(".".join(octets))
        if not any(addr in net for net in DOC_NETS):
            found.append("P-3")
            break
    if deny and any(_sha(p) in deny for p in _phrases(text)):
        found.append("P-5")
    if any(rx.search(text) for rx in patterns):
        found.append("P-6")
    return sorted(set(found))


def _walk(root):
    """Every entry below root, depth first. Any failure to enumerate raises ScanError."""
    out = []
    stack = [root]
    while stack:
        current = stack.pop()
        try:
            with os.scandir(current) as it:
                items = list(it)
        except OSError:
            raise ScanError("a directory below the root could not be listed") from None
        for entry in sorted(items, key=lambda e: e.name):
            if entry.name in SKIP_DIRS:
                continue
            try:
                is_dir = entry.is_dir(follow_symlinks=False)
            except OSError:
                raise ScanError("an entry below the root could not be inspected") from None
            if is_dir:
                stack.append(Path(entry.path))
            else:
                out.append(Path(entry.path))
    return out


def _kind(st):
    """True to read the file, False for a symbolic link, whose name is scanned and whose target is not opened.
    Anything else stops the scan."""
    if os.path.stat.S_ISREG(st.st_mode):
        return True
    if os.path.stat.S_ISLNK(st.st_mode):
        return False
    raise ScanError("an entry below the root is neither a regular file nor a symbolic link")


def files(root):
    """(relative path, read its content) for every entry to scan. Incomplete enumeration raises ScanError."""
    root = Path(root)
    listed = None
    try:
        out = subprocess.run(["git", "-C", str(root), "ls-files", "-z"], capture_output=True, check=True)
        names = [p for p in out.stdout.decode("utf-8", "surrogateescape").split("\0") if p]
        if names:
            listed = sorted(names)
    except (OSError, subprocess.CalledProcessError):
        listed = None
    if listed is not None:
        entries = []
        for rel in listed:
            try:
                st = (root / rel).lstat()
            except OSError:
                raise ScanError("a tracked path is missing from disk or cannot be inspected") from None
            entries.append((rel, _kind(st)))
        return entries
    out = []
    for path in _walk(root):
        try:
            st = path.lstat()
        except OSError:
            raise ScanError("an entry below the root could not be inspected") from None
        out.append((path.relative_to(root).as_posix(), _kind(st)))
    return out


def scan(root, entries=None):
    """Return (rule, path, line number) for every finding; line 0 means the file name."""
    root = Path(root)
    hits, binary = [], []
    for rel, content in files(root) if entries is None else entries:
        for rule in check_text(rel):
            hits.append((rule, rel, 0))
        if not content:
            continue
        try:
            raw = (root / rel).read_bytes()
        except OSError:
            raise ScanError("a file below the root could not be read") from None
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            binary.append(rel)
            continue
        for number, line in enumerate(text.splitlines(), 1):
            for rule in check_text(line):
                hits.append((rule, rel, number))
    scan.binary = binary
    return hits


def label(rel, rule):
    """How a finding is printed. A path that matches a private rule is replaced by its digest."""
    if rule in PRIVATE_RULES or any(r in PRIVATE_RULES for r in check_text(rel)):
        return "<path %s>" % hashlib.sha256(rel.encode("utf-8", "surrogateescape")).hexdigest()[:16]
    return rel


def line_sha(root, rel, number):
    text = (Path(root) / rel).read_bytes().decode("utf-8")
    return hashlib.sha256(text.splitlines()[number - 1].encode("utf-8")).hexdigest()


def _int(value):
    """A line number is a plain non-negative integer. Booleans and floats are not integers here."""
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def reviewed_entries(root):
    """The exact accepted findings, or ConfigError. Every field is checked for type and form before use."""
    path = Path(root) / REVIEWED_FILE
    try:
        st = path.lstat()
    except OSError:
        return set()
    if not os.path.stat.S_ISREG(st.st_mode):
        raise ConfigError("the reviewed-findings file is not a regular file")
    try:
        entries = json.loads(_regular_bytes(path, CONFIG_BYTES, "the reviewed-findings file").decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        raise ConfigError("the reviewed-findings file cannot be read as JSON") from None
    if not isinstance(entries, list):
        raise ConfigError("the reviewed-findings file must hold a list of entries")
    keys = {"rule", "path", "line", "line_sha256", "reason"}
    wanted = set()
    for e in entries:
        if not isinstance(e, dict) or set(e) != keys:
            raise ConfigError("the reviewed-findings file holds an entry with unknown or missing fields")
        if not isinstance(e["rule"], str) or e["rule"] not in RULE_IDS:
            raise ConfigError("the reviewed-findings file holds an entry with an unknown rule")
        if e["rule"] in PRIVATE_RULES:
            raise ConfigError("the reviewed-findings file holds an entry for a private rule")
        if not isinstance(e["path"], str) or not e["path"]:
            raise ConfigError("the reviewed-findings file holds an entry whose path is not text")
        if e["path"] != PurePosixPath(e["path"]).as_posix() or e["path"].startswith("/") \
                or ".." in PurePosixPath(e["path"]).parts:
            raise ConfigError("the reviewed-findings file holds an entry whose path leaves the tree")
        if not _int(e["line"]):
            raise ConfigError("the reviewed-findings file holds an entry whose line is not a line number")
        if not isinstance(e["line_sha256"], str) or HEX64.fullmatch(e["line_sha256"]) is None:
            raise ConfigError("the reviewed-findings file holds an entry whose digest is not 64 hex characters")
        if not isinstance(e["reason"], str) or e["reason"] not in REVIEW_REASONS:
            raise ConfigError("the reviewed-findings file holds an entry with an unknown reason")
        scope = REASON_SCOPE.get(e["reason"])
        if scope is not None and (e["rule"], e["path"]) != scope:
            raise ConfigError("the reviewed-findings file holds an entry whose reason is not allowed for that rule and path")
        key = (e["rule"], e["path"], e["line"], e["line_sha256"])
        if key in wanted:
            raise ConfigError("the reviewed-findings file holds the same entry twice")
        wanted.add(key)
    return wanted


def review(root, hits, wanted=None):
    """Split findings into (unreviewed, stale entries, accepted count) against the exact reviewed entries."""
    wanted = reviewed_entries(root) if wanted is None else wanted
    found = set()
    for rule, rel, number in hits:
        try:
            digest = line_sha(root, rel, number) if number else ""
        except (OSError, UnicodeDecodeError, IndexError):
            raise ScanError("a finding could not be read back for review") from None
        found.add((rule, rel, number, digest))
    return sorted(found - wanted), sorted(wanted - found), len(found & wanted)


def check_root(root):
    """The root must be a readable directory, not a symlink, holding at least one file."""
    path = Path(root)
    try:
        st = path.lstat()
    except OSError:
        raise ConfigError("the root does not exist or cannot be inspected") from None
    if os.path.stat.S_ISLNK(st.st_mode):
        raise ConfigError("the root is a symlink")
    if not os.path.stat.S_ISDIR(st.st_mode):
        raise ConfigError("the root is not a directory")
    try:
        with os.scandir(path) as it:
            next(iter(it), None)
    except OSError:
        raise ConfigError("the root cannot be read") from None


def self_test():
    """Every rule fires on an assembled positive control and stays silent on its negative control. The
    scanner's own file and every file name are scanned. The configuration and review controls hold."""
    deny = {_sha("zebrafinch")}
    patterns = [re.compile("QX" + "-INTERNAL-[0-9]+")]
    positives = {
        "P-1": "see " + "https" + "://files.example.net/x",
        "P-2": "write to someone" + AT + "example.org",
        "P-3": "host " + ".".join(["10", "20", "30", "40"]) + " answered",
        "P-3 leading zero": "host " + ".".join(["010", "1", "2", "3"]),
        "P-3 non-ASCII digits": "host " + ".".join(["\u0661", "\u0662", "\u0663", "\u0664"]),
        "P-4": "-----BEGIN " + "PRIV" + "ATE KEY-----",
        "P-5": "the Zebrafinch project",
        "P-5 phrase spacing": "the zebrafinch  project",
        "P-6": "ticket QX" + "-INTERNAL-42",
        "P-7": "saved in " + "/ho" + "me/alex/notes",
    }
    negatives = ["connect to 192.0.2.1 port 9", "version 3.11.18", "the at sign alone @ here", "/home/runner/work",
                 "octets " + ".".join(["999", "1", "2", "3"]),
                 "sha256 37517e5f3dc66819f61f5a7bb8ace1921282415f10551d2defa5c3eb0985b570", "a zebra and a finch"]
    ok = True
    deny = deny | {_sha("zebrafinch project")}
    for name, text in positives.items():
        rule = name.split()[0]
        got = check_text(text, deny, patterns)
        print("%s positive control: %s" % (name, "PASS" if rule in got else "FAIL"))
        ok = ok and rule in got
    for text in negatives:
        got = check_text(text, deny, patterns)
        print("negative control %r: %s" % (text[:24], "PASS" if not got else "FAIL %s" % got))
        ok = ok and not got
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "tests").mkdir()
        (root / "tests" / "privacy_scan.py").write_text(positives["P-2"] + "\n", encoding="utf-8")
        (root / ("name-" + "someone" + AT + "example.org.txt")).write_text("plain\n", encoding="utf-8")
        found = sorted(scan(root))
        own = [h for h in found if h[1] == "tests/privacy_scan.py"]
        named = [h for h in found if h[2] == 0]
        print("own path scanned: %s; file names scanned: %s" % ("PASS" if own else "FAIL", "PASS" if named else "FAIL"))
        ok = ok and bool(own) and bool(named)
    ok = _sanitize_controls(deny) and ok
    ok = _incomplete_controls() and ok
    ok = _config_controls() and ok
    ok = _unsupported_controls() and ok
    ok = _schema_controls() and ok
    ok = _review_controls(positives["P-2"]) and ok
    print("self-test %s" % ("PASS" if ok else "FAIL"))
    return 0 if ok else 1


def _sanitize_controls(deny):
    """A private finding, and any finding whose path matches a private rule, is printed as a digest."""
    global DENY
    saved = DENY
    DENY = deny
    try:
        shown = [label("zebrafinch.txt", "P-5"), label("public.md", "P-5"), label("zebrafinch.txt", "P-2"),
                 label("public.md", "P-2")]
        ok = all("zebrafinch" not in s for s in shown[:3]) and shown[3] == "public.md"
    finally:
        DENY = saved
    print("sanitized diagnostics: %s" % ("PASS" if ok else "FAIL"))
    return ok


def _incomplete_controls():
    """An unreadable directory or file below the root is an incomplete scan, not a clean one."""
    ok = True
    if os.geteuid() == 0:
        print("incomplete-scan controls: SKIP (root ignores permission bits)")
        return ok
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "tree"
        (root / "sub").mkdir(parents=True)
        (root / "plain.txt").write_text("nothing\n", encoding="utf-8")
        (root / "sub" / "x.md").write_text("plain\n", encoding="utf-8")
        for target, kind in ((root / "sub", "directory"), (root / "plain.txt", "file")):
            mode = target.stat().st_mode
            os.chmod(target, 0o000)
            try:
                scan(root)
                hit = False
            except ScanError:
                hit = True
            finally:
                os.chmod(target, mode)
            print("unreadable %s control: %s" % (kind, "PASS" if hit else "FAIL"))
            ok = ok and hit
    return ok


def _unsupported_controls():
    """A named pipe is never opened: in the tree it stops the scan, as a configured file it is refused."""
    ok = True
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "tree"
        root.mkdir(parents=True)
        (root / "plain.txt").write_text("nothing\n", encoding="utf-8")
        os.mkfifo(root / "pipe")
        try:
            scan(root)
            hit = False
        except ScanError:
            hit = True
        print("named pipe in the tree control: %s" % ("PASS" if hit else "FAIL"))
        ok = ok and hit
        os.unlink(root / "pipe")
        os.symlink(os.path.join(tmp, "absent"), root / "link")
        try:
            scan(root)
            hit = True
        except ScanError:
            hit = False
        print("symbolic link stays name-only control: %s" % ("PASS" if hit else "FAIL"))
        ok = ok and hit
        fifo = Path(tmp) / "config.fifo"
        os.mkfifo(fifo)
        for what, target in (("a directory", tmp), ("a named pipe", str(fifo))):
            try:
                _regular_bytes(target, CONFIG_BYTES, "the control input")
                hit = False
            except ConfigError:
                hit = True
            print("%s as a configured file control: %s" % (what, "PASS" if hit else "FAIL"))
            ok = ok and hit
    return ok


def _schema_controls():
    """The reviewed-findings file is refused unless every field has the right type and value."""
    ok = True
    good = {"rule": "P-2", "path": "a.md", "line": 1, "line_sha256": "0" * 64,
            "reason": "SCANNER_REGRESSION_PROBE"}
    bad = [("an object at the top level", {}), ("null at the top level", None),
           ("a number at the top level", 7), ("an entry that is not an object", ["x"]),
           ("a list as the line number", [dict(good, line=[])]),
           ("a boolean as the line number", [dict(good, line=True)]),
           ("a negative line number", [dict(good, line=-1)]),
           ("an unknown rule", [dict(good, rule="P-99")]),
           ("a path that leaves the tree", [dict(good, path="../x.md")]),
           ("an uppercase digest", [dict(good, line_sha256="A" * 64)]),
           ("a private rule", [dict(good, rule="P-5")]),
           ("the same entry twice", [good, dict(good)]),
           ("an unhashable reason", [dict(good, reason=[])]),
           ("a mapping as the reason", [dict(good, reason={})]),
           ("a reason of the wrong case", [dict(good, reason="scanner_regression_probe")]),
           ("an unhashable rule", [dict(good, rule=[])]),
           ("an unhashable path", [dict(good, path=[])]),
           ("an unhashable digest", [dict(good, line_sha256=[])])]
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "tree"
        (root / "tests").mkdir(parents=True)
        target = root / REVIEWED_FILE
        for name, body in bad:
            target.write_text(json.dumps(body), encoding="utf-8")
            try:
                reviewed_entries(root)
                hit = False
            except ConfigError:
                hit = True
            print("reviewed schema refuses %s: %s" % (name, "PASS" if hit else "FAIL"))
            ok = ok and hit
        target.write_text(json.dumps([good]), encoding="utf-8")
        accepted = reviewed_entries(root) == {("P-2", "a.md", 1, "0" * 64)}
        print("reviewed schema accepts a valid entry: %s" % ("PASS" if accepted else "FAIL"))
        target.write_text("[]", encoding="utf-8")
        empty = reviewed_entries(root) == set()
        print("reviewed schema accepts an empty list: %s" % ("PASS" if empty else "FAIL"))
    return ok and accepted and empty


def _review_controls(probe):
    """An exact reviewed entry accepts only its own line. A copy of that line elsewhere is a new finding,
    and an entry whose line has changed is stale."""
    ok = True
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "tests").mkdir()
        (root / "a.md").write_text(probe + "\n", encoding="utf-8")
        entry = {"rule": "P-2", "path": "a.md", "line": 1, "line_sha256": line_sha(root, "a.md", 1),
                 "reason": "SCANNER_REGRESSION_PROBE"}
        (root / REVIEWED_FILE).write_text(json.dumps([entry]), encoding="utf-8")
        new, stale, accepted = review(root, scan(root))
        ok = ok and (not new and not stale and accepted == 1)
        (root / "b.md").write_text(probe + "\n", encoding="utf-8")
        new, stale, accepted = review(root, scan(root))
        ok = ok and len(new) == 1 and new[0][1] == "b.md"
        (root / "a.md").write_text("changed\n", encoding="utf-8")
        new, stale, accepted = review(root, scan(root))
        ok = ok and len(stale) == 1
        (root / REVIEWED_FILE).write_text(json.dumps([dict(entry, rule="P-5")]), encoding="utf-8")
        try:
            review(root, scan(root))
            refused = False
        except ConfigError:
            refused = True
        ok = ok and refused
    print("exact review controls: %s" % ("PASS" if ok else "FAIL"))
    return ok


def _config_controls():
    """Configured but unusable private rules must be refused; usable ones must load and match."""
    saved = {k: os.environ.get(k) for k in ("PRIVACY_DENYLIST", "PRIVACY_PATTERNS")}
    ok = True
    with tempfile.TemporaryDirectory() as tmp:
        files_ = {"comments only": "# none\n", "bad regex": "([\n", "overflow": "a{4294967296}\n",
                  "usable patterns": "QX" + "-INTERNAL-[0-9]+\n", "numeric only": "1234567\n",
                  "four words": "one two three four\n", "punctuated": "alpha_beta!\n",
                  "usable terms": "zebrafinch\nazure heron song\n", "mixed terms": "zebrafinch\n1234567\n"}
        for name, body in files_.items():
            Path(tmp, name).write_text(body, encoding="utf-8")
        Path(tmp, "not utf8").write_bytes(b"\xff\xfe\n")
        cases = [("PRIVACY_DENYLIST", "missing", False), ("PRIVACY_DENYLIST", ".", False),
                 ("PRIVACY_DENYLIST", "comments only", False), ("PRIVACY_DENYLIST", "not utf8", False),
                 ("PRIVACY_DENYLIST", "numeric only", False), ("PRIVACY_DENYLIST", "four words", False),
                 ("PRIVACY_DENYLIST", "punctuated", False), ("PRIVACY_DENYLIST", "mixed terms", False),
                 ("PRIVACY_DENYLIST", "usable terms", True), ("PRIVACY_PATTERNS", "bad regex", False),
                 ("PRIVACY_PATTERNS", "overflow", False), ("PRIVACY_PATTERNS", "usable patterns", True)]
        for variable, name, usable in cases:
            for k in saved:
                os.environ.pop(k, None)
            os.environ[variable] = str(Path(tmp, name))
            try:
                deny, patterns = load_private()
                loaded = True
                message = ""
            except ConfigError as exc:
                loaded, message = False, str(exc)
            shown = loaded == usable and (loaded or (tmp not in message and "zebrafinch" not in message))
            print("config control %s/%s: %s" % (variable, "usable" if usable else "unusable",
                                                "PASS" if shown else "FAIL"))
            ok = ok and shown
        for k in saved:
            os.environ.pop(k, None)
        os.environ["PRIVACY_DENYLIST"] = str(Path(tmp, "usable terms"))
        deny, _ = load_private()
        matched = "P-5" in check_text("the azure  heron   song", deny, [])
        print("config control accepted phrase matches: %s" % ("PASS" if matched else "FAIL"))
        ok = ok and matched
    for k, v in saved.items():
        os.environ.pop(k, None)
        if v is not None:
            os.environ[k] = v
    return ok


def main(argv):
    global DENY, PRIVATE_PATTERNS
    if argv[1:] == ["--self-test"]:
        return self_test()
    if argv[1:] and (len(argv) != 3 or argv[1] != "--root"):
        print(__doc__)
        return 2
    root = Path(argv[2]) if argv[1:] else ROOT
    try:
        check_root(root)
        DENY, PRIVATE_PATTERNS = load_private()
        wanted = reviewed_entries(root)
        entries = files(root)
        if not entries:
            raise ConfigError("the root holds no file to scan")
        hits = scan(root, entries)
        new, stale, accepted = review(root, hits, wanted)
        count = len(entries)
    except ConfigError as exc:
        print("configuration error: %s" % exc)
        return 2
    except ScanError as exc:
        print("incomplete scan: %s" % exc)
        return 3
    for rule, rel, number, _ in new:
        print("%s %s:%d" % (rule, label(rel, rule), number))
    for rule, rel, number, _ in stale:
        print("stale reviewed entry %s %s:%d" % (rule, label(rel, rule), number))
    print("private list: %s; private patterns: %d" % ("loaded (%d terms)" % len(DENY) if DENY else "not configured",
                                                       len(PRIVATE_PATTERNS)))
    print("%d findings in %d files (%d binary, names only): %d new, %d accepted by exact review, %d stale"
          % (len(hits), count, len(scan.binary), len(new), accepted, len(stale)))
    return 1 if new or stale else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
