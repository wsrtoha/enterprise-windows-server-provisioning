# Windows Server provisioning lab

Plan a change, simulate a restart and restore the previous settings in an offline PowerShell lab. The simulator stores three values before applying a profile. Rollback restores that snapshot, including settings the profile left untouched.

Version 0.1.1. It is a lab, not an installer. It changes no real server: no registry, service, scheduled task, network, credential, elevation or reboot. It never installs a role. During normal operation it writes only its local state and lock files.

## How the settings relate to Windows Server

| Lab setting | Windows Server example | What the simulation leaves out |
|---|---|---|
| `feature` | Inspect a role with `Get-WindowsFeature`. An administrator could install it with `Install-WindowsFeature`. | Dependencies, installation sources and real restarts |
| `cache` | An application's cache budget compared with its available capacity | The lab uses invented units. Windows has no single equivalent for this application setting. |
| `startup` | Inspect a service's `StartType` with `Get-Service`. An administrator could change it with `Set-Service`. | Service dependencies, delayed start and whether the service is running |

The table describes analogies. The simulation runs none of these commands.

## How it is built

`lab.py` is a Python 3.11 to 3.13 standard-library adapter. It reads one request, checks it, takes a lock, loads and validates the stored state, and commits a new state atomically. Every decision belongs to the PowerShell 7.4+ engine in `engine/provisioning.ps1`: the preflight, the setting diff, phase transitions, validation and rollback. The adapter starts `pwsh` with a fixed argument list: `-NoLogo -NoProfile -NonInteractive -File` and the absolute engine path. It sends the request and state on standard input and fails closed on any answer it does not expect. There is no Python fallback: without PowerShell 7 every request that reaches the engine answers IO_ERROR. On Windows the execution policy must allow the engine script to load; see [docs/known-limitations.md](docs/known-limitations.md).

## Quick start

Create a private working directory outside the checkout, then run each request as its own process:

```
mkdir -m 700 ~/lab-work && cd ~/lab-work
printf 'init ready\n'   | python3 -I /path/to/checkout/lab.py run
printf 'plan 0 edge\n'  | python3 -I /path/to/checkout/lab.py run
printf 'apply 0 edge\n' | python3 -I /path/to/checkout/lab.py run
printf 'restart 1\n'    | python3 -I /path/to/checkout/lab.py run
printf 'resume 2\n'     | python3 -I /path/to/checkout/lab.py run
printf 'validate 3\n'   | python3 -I /path/to/checkout/lab.py run
printf 'rollback 3\n'   | python3 -I /path/to/checkout/lab.py run
```

Output:

```
{"changes":[],"phase":"BASE","profile":"none","revision":0,"status":"INITIALIZED"}
{"changes":["feature","cache"],"phase":"BASE","profile":"none","revision":0,"status":"PLANNED"}
{"changes":["feature","cache"],"phase":"PENDING","profile":"edge","revision":1,"status":"PENDING"}
{"changes":[],"phase":"BOOTED","profile":"edge","revision":2,"status":"BOOTED"}
{"changes":[],"phase":"ACTIVE","profile":"edge","revision":3,"status":"APPLIED"}
{"changes":[],"phase":"ACTIVE","profile":"edge","revision":3,"status":"VERIFIED"}
{"changes":["feature","cache"],"phase":"BASE","profile":"none","revision":4,"status":"ROLLED_BACK"}
```

Each line is one process. The plan writes nothing. The apply commits the edge settings and an exact before-image, so the next process finds the change pending. `restart` records a simulated boot, `resume` confirms the target and activates it, and `validate` compares the stored settings with the profile without writing. The rollback restores the before-image and ends in BASE at revision 4.

## Requests

One request per run, ASCII, exactly one line feed, at most 64 bytes before it. Case matters, and no other whitespace, sign, leading zero or trailing byte is accepted.

| Request | Meaning |
|---|---|
| `init ready` or `init blocked` | create revision 0 in BASE with feature off, cache 1, startup manual. Ready has capacity 8, blocked has capacity 1 |
| `plan R edge`, `plan R hub` | show which settings the profile would change; writes nothing |
| `apply R edge`, `apply R hub` | preflight and commit the profile's settings with a before-image; enters PENDING |
| `restart R` | from PENDING, record a simulated boot; enters BOOTED |
| `resume R` | from BOOTED, confirm the target and activate it; enters ACTIVE |
| `validate R` | in ACTIVE, compare the stored settings with the profile; writes nothing |
| `rollback R` | from any phase but BASE, restore the before-image; enters BASE |

`R` is the revision the caller expects, a decimal from 0 to 999. The edge profile targets feature on, cache 2, startup manual. The hub profile targets feature on, cache 4, startup auto. Changes are always listed in the order feature, cache, startup.

## Decision order

The engine applies these rules in order. See [docs/state-machine.md](docs/state-machine.md).

1. A request that does not match the grammar is INVALID, before any state is read.
2. With no state, everything but `init` is MISSING. A corrupt state is CORRUPT, even for `init`. A second `init` is CONFLICT.
3. A revision other than the stored one is CONFLICT, before any phase or capacity check.
4. In PENDING, BOOTED or ACTIVE, a plan or apply for the other profile is CONFLICT. The same profile answers PENDING or BOOTED with no change, or UNCHANGED in ACTIVE.
5. In BASE, a profile whose cache exceeds the capacity is BLOCKED.
6. Every other combination of command and phase is BLOCKED.
7. Every mutation after `init` moves the revision by exactly one. At 999 it is refused as LIMIT.

Read-only and refused requests leave `state.json` byte for byte unchanged.

## Output

One line of compact JSON with sorted keys on standard output. Standard error stays empty, and the lab never echoes input or prints a path.

| Exit | Status | Content |
|---|---|---|
| 0 | INITIALIZED, PLANNED, PENDING, BOOTED, APPLIED, VERIFIED, UNCHANGED, ROLLED_BACK | `changes`, `phase`, `profile`, `revision`, `status` |
| 1 | BLOCKED, CONFLICT, LIMIT, MISSING | status only |
| 2 | USAGE, INVALID | status only; USAGE means the arguments were not exactly `run`, and input is not read |
| 3 | CORRUPT, BUSY, IO_ERROR | status only; IO_ERROR includes any engine failure |
| 130 | none | interrupted (Ctrl-C); the lab removes its own temporary file |

A failed write of the answer after a commit does not undo the commit. Check the exit code and, if needed, read `state.json`.

## Architecture

```mermaid
flowchart LR
    cli["lab.py: arguments must be exactly run"] -->|other arguments| usage["USAGE, exit 2, input not read"]
    cli --> read["read at most 65 bytes, exact request grammar"]
    read -->|anything else| invalid["INVALID, exit 2, workspace untouched"]
    read --> ws["workspace checks: owner-only, outside the checkout, no linked or special state or lock path"]
    ws --> lock["state.lock: exclusive OS lock, bounded wait or BUSY"]
    lock --> load["state.json: strict canonical schema and invariants, else CORRUPT"]
    load --> engine["engine/provisioning.ps1 in pwsh 7: preflight, diff, transitions, validation, rollback"]
    engine --> check["adapter checks the answer, else IO_ERROR"]
    check -->|mutation| commit["unique temp file, fsync, atomic replace"]
    check --> out["one sorted JSON line: exit 0, 1, 2 or 3"]
    commit --> out
    cli -.->|Ctrl-C| stop["exit 130, own temp file removed"]
```

See [docs/state-and-persistence.md](docs/state-and-persistence.md) for the file format, locking and atomic replace, and [docs/adr](docs/adr/0001-powershell-owns-decisions.md) for the decisions behind the split.

## Demonstration

```
python3 -B demo/run_demo.py
```

This runs eight scenarios, T01 to T08, step by step through the real command, and checks every answer. Six of them include expected refusals with exit 1. The committed results are in `demo/results/`. See [docs/demo-guide.md](docs/demo-guide.md).

## Testing

```
python3 -B -W always::ResourceWarning -m unittest discover -s tests
python3 tests/privacy_scan.py
```

Run `python3 tests/privacy_scan.py --self-test` on Linux. It checks Unix permissions and named pipes. CI runs this self-test on Linux with Python 3.11, 3.12 and 3.13. Both Linux and Windows scan tracked files and verify that the scanner flags a planted email address.

Tests that need PowerShell 7 are skipped when it is not installed and fail instead when `LAB_REQUIRE_PWSH=1`, which CI sets on Ubuntu and Windows. The credential gate needs `detect-secrets` 1.5.0: `python3 tests/credential_gate.py` and `python3 tests/credential_gate.py --unfiltered`. The tests run the 45 frozen scenarios (99 steps) and the additional checks listed in [docs/requirements-to-tests.md](docs/requirements-to-tests.md).

## Layout

- `lab.py`: the adapter.
- `engine/provisioning.ps1`: the PowerShell decision engine.
- `demo/`: eight scenarios, their expected answers and the committed results.
- `tests/`: the frozen scenarios, the additional checks, the privacy scan and the credential gate.
- `docs/`: state machine, state and persistence, threat boundaries, decisions, requirements to tests, test coverage, limitations, demo guide and review history.

## Provenance

This is personal work. The implementation is AI-assisted: AI models wrote the code, tests and documents from a written specification, and the author directed and checked the work. Every profile and setting is invented. No real server, image, deployment script or configuration was used or modeled. A second AI provider reviewed version 0.1.0 and wrote the corrections in version 0.1.1.

## License

Apache License 2.0. See `LICENSE`.
