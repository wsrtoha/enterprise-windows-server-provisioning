"""Offline Windows Server provisioning lab: the Python adapter.

Run as `python -I /absolute/path/to/lab.py run` from a dedicated, owner-only working directory outside the
checkout, with one request on standard input, for example `apply 0 edge` and a line feed.

The adapter owns transport, strict validation, persistence and fail-closed checks. Every decision (preflight,
the setting diff, phase transitions, validation and rollback) belongs to the PowerShell 7 engine in
engine/provisioning.ps1, which the adapter starts with a fixed argument list. Nothing here touches the host
beyond the working directory: no registry, service, scheduled task, network, credential, elevation or reboot.
The state file is state.json and the lock file is state.lock, both in the working directory.
"""
import errno
import json
import os
import re
import select
import stat
import subprocess
import sys
import threading
import time

VERSION = "0.1.1"
ROOT = os.path.dirname(os.path.realpath(__file__))
ENGINE = os.path.join(ROOT, "engine", "provisioning.ps1")
STATE = "state.json"
LOCK = "state.lock"
REQUEST_CAP = 64
STATE_CAP = 4096
WORKER_OUTPUT_CAP = 1024
WORKER_TIMEOUT = 30.0
LOCK_WAIT = 2.0
WINDOWS = os.name == "nt"
PWSH_CANDIDATES = ((r"C:\Program Files\PowerShell\7\pwsh.exe",) if WINDOWS else
                   ("/usr/bin/pwsh", "/usr/local/bin/pwsh", "/opt/microsoft/powershell/7/pwsh"))
WORKER_ENV_KEEP = ("PATH", "HOME", "SYSTEMROOT", "WINDIR", "TEMP", "TMP", "USERPROFILE", "LOCALAPPDATA", "APPDATA",
                   "PROGRAMDATA", "SYSTEMDRIVE")

EXIT_OK, EXIT_REFUSED, EXIT_INVALID, EXIT_FAILED, EXIT_INTERRUPTED = 0, 1, 2, 3, 130
FAILURE_EXIT = {"BLOCKED": 1, "CONFLICT": 1, "LIMIT": 1, "MISSING": 1, "USAGE": 2, "INVALID": 2,
                "CORRUPT": 3, "BUSY": 3, "IO_ERROR": 3}

KEYS = ("feature", "cache", "startup")
INITIAL = {"feature": "off", "cache": 1, "startup": "manual"}
# The adapter keeps the reachable values only to reject impossible states and worker answers; it never uses them
# to decide a transition.
TARGETS = {"edge": {"feature": "on", "cache": 2, "startup": "manual"},
           "hub": {"feature": "on", "cache": 4, "startup": "auto"}}
PHASES = ("BASE", "PENDING", "BOOTED", "ACTIVE")
MIN_REVISION = {"BASE": 0, "PENDING": 1, "BOOTED": 2, "ACTIVE": 3}

_REVISION = rb"(0|[1-9][0-9]{0,2})"
REQUEST = re.compile(rb"(?:(init) (ready|blocked)|(plan|apply) " + _REVISION + rb" (edge|hub)"
                     rb"|(restart|resume|validate|rollback) " + _REVISION + rb")\n")


class Refusal(Exception):
    """An outcome that is reported by status alone."""

    def __init__(self, status):
        super().__init__(status)
        self.status = status


# ---------------------------------------------------------------- request

def parse_request(data):
    """Return (verb, argument, revision) from the exact request grammar, or raise Refusal('INVALID')."""
    match = REQUEST.fullmatch(data)
    if not match:
        raise Refusal("INVALID")
    groups = match.groups()
    if groups[0]:
        return "init", groups[1].decode("ascii"), None
    if groups[2]:
        return groups[2].decode("ascii"), groups[4].decode("ascii"), int(groups[3])
    return groups[5].decode("ascii"), None, int(groups[6])


def read_request(read=None):
    """Read at most REQUEST_CAP + 1 bytes. Reaching that many is INVALID at once, without waiting for EOF."""
    read = read or _read_stdin
    data = b""
    while len(data) <= REQUEST_CAP:
        chunk = read(REQUEST_CAP + 1 - len(data))
        if not chunk:
            return data
        data += chunk
    raise Refusal("INVALID")


def _read_stdin(size):
    while True:
        try:
            return os.read(0, size)
        except BlockingIOError:
            select.select([0], [], [])


# ---------------------------------------------------------------- strict JSON for the state file

class _Int:
    __slots__ = ("text",)

    def __init__(self, text):
        self.text = text


def _reject(*_):
    raise ValueError("not allowed")


def _object(pairs):
    keys = [k for k, _ in pairs]
    if len(set(keys)) != len(keys):
        raise ValueError("duplicate key")
    return dict(pairs)


def _depth_ok(text, limit):
    depth, in_string, escaped = 0, False, False
    for ch in text:
        if in_string:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
        elif ch == '"':
            in_string = True
        elif ch in "[{":
            depth += 1
            if depth > limit:
                return False
        elif ch in "]}":
            depth -= 1
    return True


def decode_state(raw):
    """Strictly decode state bytes. Raise ValueError for anything but one plain JSON document."""
    text = raw.decode("utf-8")
    if text.startswith("\ufeff") or not _depth_ok(text, 2):
        raise ValueError("bad document")
    return json.loads(text, object_pairs_hook=_object, parse_int=_Int, parse_float=_reject, parse_constant=_reject)


def _number(value, low, high):
    if not isinstance(value, _Int) or not re.fullmatch(r"0|[1-9][0-9]{0,2}", value.text):
        raise ValueError("bad number")
    number = int(value.text)
    if not low <= number <= high:
        raise ValueError("out of range")
    return number


def _settings(value):
    if not isinstance(value, dict) or set(value) != set(KEYS):
        raise ValueError("bad settings")
    feature, startup = value["feature"], value["startup"]
    if feature not in ("off", "on") or startup not in ("manual", "auto") or type(feature) is not str:
        raise ValueError("bad settings")
    return {"feature": feature, "cache": _number(value["cache"], 1, 8), "startup": startup}


def check_invariants(state):
    """Reject any state the engine could never have produced. Raise ValueError."""
    phase, profile = state["phase"], state["profile"]
    if state["capacity"] not in (1, 8) or phase not in PHASES:
        raise ValueError("bad phase or capacity")
    # Returning to BASE takes at least an apply and a rollback.
    extra = state["revision"] - MIN_REVISION[phase]
    if extra < 0 or extra == 1:
        raise ValueError("unreachable revision for this phase")
    if phase == "BASE":
        if profile != "none" or state["before"] is not None or state["settings"] != INITIAL:
            raise ValueError("bad base")
        if state["capacity"] == 1 and state["revision"] != 0:
            raise ValueError("a blocked lab never changes")
        return
    if profile not in TARGETS or state["before"] != INITIAL or state["settings"] != TARGETS[profile]:
        raise ValueError("bad before-image or drift")
    if state["capacity"] < TARGETS[profile]["cache"]:
        raise ValueError("over capacity")


def encode_state(state):
    return (json.dumps(state, separators=(",", ":"), sort_keys=True) + "\n").encode("ascii")


def parse_state(raw):
    """Return the validated state dict. Raise ValueError if the bytes are not exactly a canonical valid state."""
    if len(raw) > STATE_CAP:
        raise ValueError("too large")
    value = decode_state(raw)
    keys = {"version", "revision", "phase", "profile", "capacity", "settings", "before"}
    if not isinstance(value, dict) or set(value) != keys:
        raise ValueError("bad keys")
    if _number(value["version"], 1, 1) != 1:
        raise ValueError("unsupported version")
    if not all(isinstance(value[k], str) for k in ("phase", "profile")):
        raise ValueError("bad types")
    state = {"version": 1, "revision": _number(value["revision"], 0, 999), "phase": value["phase"],
             "profile": value["profile"], "capacity": _number(value["capacity"], 1, 8),
             "settings": _settings(value["settings"]),
             "before": None if value["before"] is None else _settings(value["before"])}
    check_invariants(state)
    if encode_state(state) != raw:
        raise ValueError("not canonical")
    return state


# ---------------------------------------------------------------- workspace and files

def _unsafe(info):
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        return True
    return bool(getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0))


def check_workspace():
    """The working directory must be owner-only (POSIX) and outside the checkout. Raise Refusal('IO_ERROR')."""
    here = os.path.normcase(os.path.realpath(os.getcwd()))
    root = os.path.normcase(ROOT)
    if here == root or here.startswith(root + os.sep):
        raise Refusal("IO_ERROR")
    if not WINDOWS:
        info = os.stat(here)
        if info.st_uid != os.geteuid() or info.st_mode & 0o077:
            raise Refusal("IO_ERROR")


def _lstat(name):
    try:
        return os.lstat(name)
    except FileNotFoundError:
        return None


def _moved(before, opened):
    """True if the file opened is not the one checked. On Windows the identifiers Python reports for a path and
    for an open handle can differ, so the comparison is made on POSIX only."""
    return not WINDOWS and (opened.st_ino, opened.st_dev) != (before.st_ino, before.st_dev)


NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
BINARY = getattr(os, "O_BINARY", 0)


def check_paths():
    """Refuse an unsafe state or lock path before creating or opening anything."""
    for name in (STATE, LOCK):
        info = _lstat(name)
        if info is not None and _unsafe(info):
            raise Refusal("IO_ERROR")


def open_lock():
    """Open state.lock after refusing a link, special file, multi-link or reparse point."""
    info = _lstat(LOCK)
    if info is not None and _unsafe(info):
        raise Refusal("IO_ERROR")
    fd = os.open(LOCK, os.O_RDWR | os.O_CREAT | NOFOLLOW | BINARY, 0o600)
    try:
        opened = os.fstat(fd)
        if _unsafe(opened) or (info is not None and _moved(info, opened)):
            raise Refusal("IO_ERROR")
    except BaseException:
        os.close(fd)
        raise
    return fd


def acquire(fd, wait=LOCK_WAIT):
    """Take the exclusive cross-process lock, waiting at most `wait` seconds. Raise Refusal('BUSY')."""
    deadline = time.monotonic() + wait
    while True:
        try:
            if WINDOWS:
                import msvcrt
                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return
        except OSError as error:
            if error.errno not in (errno.EACCES, errno.EAGAIN, errno.EWOULDBLOCK, errno.EDEADLK):
                raise
        if time.monotonic() >= deadline:
            raise Refusal("BUSY")
        time.sleep(0.02)


def release(fd):
    if WINDOWS:
        import msvcrt
        try:
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        except OSError:
            pass
    os.close(fd)


def load_state():
    """Return (state or None, raw bytes or None). CORRUPT for bad content, IO_ERROR for an unsafe path."""
    info = _lstat(STATE)
    if info is None:
        return None, None
    if _unsafe(info):
        raise Refusal("IO_ERROR")
    fd = os.open(STATE, os.O_RDONLY | NOFOLLOW | BINARY)
    try:
        opened = os.fstat(fd)
        if _unsafe(opened) or _moved(info, opened):
            raise Refusal("IO_ERROR")
        raw = b""
        while len(raw) <= STATE_CAP:
            chunk = os.read(fd, STATE_CAP + 1 - len(raw))
            if not chunk:
                break
            raw += chunk
    finally:
        os.close(fd)
    try:
        return parse_state(raw), raw
    except (ValueError, UnicodeDecodeError, RecursionError):
        raise Refusal("CORRUPT") from None


class Commit:
    """Write the new state to a unique temporary file in the same directory, fsync it, then replace."""

    def __init__(self):
        self.temp = None

    def write(self, state):
        data = encode_state(state)
        name = "%s.%d.%s.tmp" % (STATE, os.getpid(), os.urandom(6).hex())
        fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | NOFOLLOW | BINARY, 0o600)
        self.temp = name
        try:
            view = memoryview(data)
            while view:
                view = view[os.write(fd, view):]
            os.fsync(fd)
        finally:
            os.close(fd)
        info = _lstat(STATE)
        if info is not None and _unsafe(info):
            raise Refusal("IO_ERROR")
        os.replace(name, STATE)
        self.temp = None
        if not WINDOWS:
            directory = os.open(".", os.O_RDONLY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)

    def cleanup(self):
        if self.temp is not None:
            try:
                os.unlink(self.temp)
            except OSError:
                pass
            self.temp = None


# ---------------------------------------------------------------- the PowerShell worker

def find_pwsh():
    """The first trusted PowerShell 7 path that exists, resolved. None if there is none."""
    for candidate in PWSH_CANDIDATES:
        if os.path.isfile(candidate):
            return os.path.realpath(candidate)
    return None


def worker_command():
    pwsh = find_pwsh()
    if pwsh is None:
        raise Refusal("IO_ERROR")
    return [pwsh, "-NoLogo", "-NoProfile", "-NonInteractive", "-File", ENGINE]


def worker_input(verb, argument, revision, state):
    lines = ["lab-worker 1", "verb " + verb, "arg " + (argument or "-"),
             "revision " + ("-" if revision is None else str(revision))]
    if state is None:
        lines.append("state absent")
    else:
        lines += ["state present", "state_revision %d" % state["revision"], "phase " + state["phase"],
                  "profile " + state["profile"], "capacity %d" % state["capacity"]]
        lines += ["%s %s" % (key, state["settings"][key]) for key in KEYS]
        if state["before"] is None:
            lines.append("before absent")
        else:
            lines.append("before present")
            lines += ["before_%s %s" % (key, state["before"][key]) for key in KEYS]
    lines.append("end")
    return ("\n".join(lines) + "\n").encode("ascii")


def worker_environment():
    env = {k: os.environ[k] for k in WORKER_ENV_KEEP if k in os.environ}
    env.update({"POWERSHELL_TELEMETRY_OPTOUT": "1", "POWERSHELL_UPDATECHECK": "Off",
                "DOTNET_CLI_TELEMETRY_OPTOUT": "1", "DOTNET_NOLOGO": "1"})
    return env


def _drain(stream, limit, sink, overflow):
    """Read a pipe into sink until EOF; set overflow and stop reading once more than `limit` bytes arrived."""
    try:
        while True:
            chunk = stream.read1(4096) if hasattr(stream, "read1") else stream.read(4096)
            if not chunk:
                return
            sink.append(chunk)
            if sum(map(len, sink)) > limit:
                overflow.set()
                return
    except (OSError, ValueError):
        overflow.set()


def run_worker(payload, command=None, timeout=None):
    """Run the engine once. Any timeout, nonzero exit, stderr text or answer over WORKER_OUTPUT_CAP is IO_ERROR.

    Both output pipes are read while the engine runs, and the engine is stopped as soon as standard output passes
    the bound or standard error receives any byte, so a runaway engine cannot fill memory.
    """
    command = command or worker_command()
    timeout = WORKER_TIMEOUT if timeout is None else timeout
    try:
        proc = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                env=worker_environment(), shell=False)
    except OSError:
        raise Refusal("IO_ERROR") from None
    out, err, overflow = [], [], threading.Event()
    readers = [threading.Thread(target=_drain, args=(proc.stdout, WORKER_OUTPUT_CAP, out, overflow), daemon=True),
               threading.Thread(target=_drain, args=(proc.stderr, 0, err, overflow), daemon=True)]
    try:
        for reader in readers:
            reader.start()
        try:
            proc.stdin.write(payload)
            proc.stdin.close()
        except OSError:
            pass
        deadline = time.monotonic() + timeout
        while proc.poll() is None and not overflow.is_set() and time.monotonic() < deadline:
            time.sleep(0.01)
        failed = proc.poll() is None or overflow.is_set()
    except BaseException:
        _stop(proc, readers)
        raise
    _stop(proc, readers)
    if failed or proc.returncode != 0 or err or overflow.is_set():
        raise Refusal("IO_ERROR")
    return b"".join(out)


def _stop(proc, readers):
    if proc.poll() is None:
        proc.kill()
    proc.wait()
    for reader in readers:
        reader.join(timeout=5)
    for stream in (proc.stdin, proc.stdout, proc.stderr):
        try:
            stream.close()
        except OSError:
            pass


SUCCESS = ("INITIALIZED", "PLANNED", "PENDING", "BOOTED", "APPLIED", "VERIFIED", "UNCHANGED", "ROLLED_BACK")
WORKER_FAILURES = ("BLOCKED", "CONFLICT", "LIMIT", "MISSING", "CORRUPT")


def parse_worker(out):
    """Parse the engine's answer strictly. Return (status, view or None, new state or None)."""
    try:
        text = out.decode("ascii")
    except UnicodeDecodeError:
        raise Refusal("IO_ERROR") from None
    if not text.endswith("\n"):
        raise Refusal("IO_ERROR")
    lines = iter(text[:-1].split("\n"))

    def field(name, allowed=None, number=False):
        line = next(lines, None)
        if line is None or not line.startswith(name + " "):
            raise Refusal("IO_ERROR")
        value = line[len(name) + 1:]
        if number:
            if not re.fullmatch(r"0|[1-9][0-9]{0,2}", value):
                raise Refusal("IO_ERROR")
            return int(value)
        if allowed is not None and value not in allowed:
            raise Refusal("IO_ERROR")
        return value

    if next(lines, None) != "lab-result 1":
        raise Refusal("IO_ERROR")
    status = field("status", SUCCESS + WORKER_FAILURES)
    if status in WORKER_FAILURES:
        if next(lines, None) != "end" or next(lines, None) is not None:
            raise Refusal("IO_ERROR")
        return status, None, None
    changes_text = field("changes")
    changes = [] if changes_text == "-" else changes_text.split(",")
    if len(set(changes)) != len(changes) or changes != [k for k in KEYS if k in changes]:
        raise Refusal("IO_ERROR")
    view = {"status": status, "changes": changes, "phase": field("phase", PHASES),
            "profile": field("profile", ("none",) + tuple(TARGETS)), "revision": field("revision", number=True)}
    new = None
    if field("write", ("yes", "no")) == "yes":
        capacity = field("capacity", number=True)
        settings = _worker_settings(field, "")
        before = None
        if field("before", ("present", "absent")) == "present":
            before = _worker_settings(field, "before_")
        new = {"version": 1, "revision": view["revision"], "phase": view["phase"], "profile": view["profile"],
               "capacity": capacity, "settings": settings, "before": before}
    if next(lines, None) != "end" or next(lines, None) is not None:
        raise Refusal("IO_ERROR")
    return status, view, new


def _worker_settings(field, prefix):
    return {"feature": field(prefix + "feature", ("off", "on")), "cache": field(prefix + "cache", number=True),
            "startup": field(prefix + "startup", ("manual", "auto"))}


MUTATIONS = {"init": "INITIALIZED", "apply": "PENDING", "restart": "BOOTED", "resume": "APPLIED",
             "rollback": "ROLLED_BACK"}
READ_ONLY = {"plan": ("PLANNED", "PENDING", "BOOTED", "UNCHANGED"), "apply": ("PENDING", "BOOTED", "UNCHANGED"),
             "validate": ("VERIFIED",)}


def check_answer(verb, argument, revision, old, status, view, new):
    """Fail closed unless the engine's answer is consistent with the request and the stored state.

    This checks bookkeeping only: which statuses a request may produce, that a stale revision can only be refused,
    that a write moves the revision by exactly one and carries the requested profile, that the reported view
    matches the state, and that a new state is itself valid. It never chooses a transition.
    """
    if old is None:
        if status != ("INITIALIZED" if verb == "init" else "MISSING"):
            raise Refusal("IO_ERROR")
    elif status == "MISSING":
        raise Refusal("IO_ERROR")
    elif verb == "init":
        if status not in ("CONFLICT", "CORRUPT"):
            raise Refusal("IO_ERROR")
        return
    elif revision != old["revision"] and status not in ("CONFLICT", "CORRUPT"):
        raise Refusal("IO_ERROR")
    if status == "LIMIT" and (old["revision"] != 999 or verb not in MUTATIONS):
        raise Refusal("IO_ERROR")
    if status in WORKER_FAILURES:
        return
    if new is None:
        if status not in READ_ONLY.get(verb, ()):
            raise Refusal("IO_ERROR")
        if (view["phase"], view["profile"], view["revision"]) != (old["phase"], old["profile"], old["revision"]):
            raise Refusal("IO_ERROR")
        if status in ("PENDING", "BOOTED", "UNCHANGED", "VERIFIED") and view["changes"]:
            raise Refusal("IO_ERROR")
        if status in ("PENDING", "BOOTED") and old["phase"] != status:
            raise Refusal("IO_ERROR")
        if status in ("PENDING", "BOOTED", "UNCHANGED") and old["profile"] != argument:
            raise Refusal("IO_ERROR")
        if status == "UNCHANGED" and old["phase"] != "ACTIVE":
            raise Refusal("IO_ERROR")
        if status == "VERIFIED" and old["phase"] != "ACTIVE":
            raise Refusal("IO_ERROR")
        if status == "PLANNED" and old["capacity"] < TARGETS[argument]["cache"]:
            raise Refusal("IO_ERROR")
        if status == "PLANNED" and (old["phase"] != "BASE" or view["changes"] != [
                k for k in KEYS if old["settings"][k] != TARGETS[argument][k]]):
            raise Refusal("IO_ERROR")
        return
    if MUTATIONS.get(verb) != status:
        raise Refusal("IO_ERROR")
    try:
        check_invariants(new)
    except ValueError:
        raise Refusal("IO_ERROR") from None
    if verb == "init":
        if new["revision"] != 0 or new["phase"] != "BASE" or view["changes"]:
            raise Refusal("IO_ERROR")
        if new["capacity"] != {"ready": 8, "blocked": 1}[argument]:
            raise Refusal("IO_ERROR")
        return
    if new["revision"] != old["revision"] + 1 or new["capacity"] != old["capacity"]:
        raise Refusal("IO_ERROR")
    expected = [k for k in KEYS if old["settings"][k] != new["settings"][k]]
    if view["changes"] != expected:
        raise Refusal("IO_ERROR")
    moves = {"apply": ("BASE", "PENDING"), "restart": ("PENDING", "BOOTED"), "resume": ("BOOTED", "ACTIVE")}
    if verb in moves and (old["phase"], new["phase"]) != moves[verb]:
        raise Refusal("IO_ERROR")
    if verb == "apply" and new["profile"] != argument:
        raise Refusal("IO_ERROR")
    if verb == "rollback" and (old["phase"] == "BASE" or new["phase"] != "BASE"):
        raise Refusal("IO_ERROR")
    if verb in ("restart", "resume") and (new["profile"], new["settings"]) != (old["profile"], old["settings"]):
        raise Refusal("IO_ERROR")


# ---------------------------------------------------------------- the command

def render(body):
    return (json.dumps(body, separators=(",", ":"), sort_keys=True) + "\n").encode("ascii")


def decide(args, read=None, command=None):
    """Return (exit code, output line). Writes state.json only for a validated mutation."""
    if list(args) != ["run"]:
        return EXIT_INVALID, render({"status": "USAGE"})
    commit = Commit()
    fd = None
    try:
        verb, argument, revision = parse_request(read_request(read))
        check_workspace()
        check_paths()
        fd = open_lock()
        acquire(fd)
        old, _ = load_state()
        out = run_worker(worker_input(verb, argument, revision, old), command)
        status, view, new = parse_worker(out)
        check_answer(verb, argument, revision, old, status, view, new)
        if status in WORKER_FAILURES:
            return FAILURE_EXIT[status], render({"status": status})
        if new is not None:
            commit.write(new)
        return EXIT_OK, render(view)
    except Refusal as refusal:
        return FAILURE_EXIT[refusal.status], render({"status": refusal.status})
    except OSError:
        return EXIT_FAILED, render({"status": "IO_ERROR"})
    finally:
        commit.cleanup()
        if fd is not None:
            release(fd)


def _write_all(fd, data):
    view = memoryview(data)
    while view:
        try:
            written = os.write(fd, view)
        except BlockingIOError:
            select.select([], [fd], [])
            continue
        view = view[written:]


def main(args):
    try:
        code, line = decide(args)
        try:
            _write_all(1, line)
        except OSError:
            return EXIT_FAILED
        return code
    except KeyboardInterrupt:
        return EXIT_INTERRUPTED


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
