# State machine

## Phases

| Phase | Meaning | Allowed next steps |
|---|---|---|
| BASE | the baseline settings: feature off, cache 1, startup manual | plan, apply |
| PENDING | a profile's settings and the before-image are committed; no boot yet | restart, rollback, a matching plan or apply (no change) |
| BOOTED | a simulated boot was recorded after the change | resume, rollback, a matching plan or apply (no change) |
| ACTIVE | the target was confirmed after the boot | validate, rollback, a matching plan or apply (UNCHANGED) |

## Every command in every phase

The table assumes that the expected revision equals the stored one. A different revision is CONFLICT in every phase, checked first.

| Command | BASE | PENDING | BOOTED | ACTIVE |
|---|---|---|---|---|
| plan, same profile | PLANNED, or BLOCKED over capacity | PENDING, no change | BOOTED, no change | UNCHANGED |
| plan, other profile | PLANNED, or BLOCKED over capacity | CONFLICT | CONFLICT | CONFLICT |
| apply, same profile | PENDING (writes), or BLOCKED over capacity | PENDING, no change | BOOTED, no change | UNCHANGED |
| apply, other profile | PENDING (writes), or BLOCKED over capacity | CONFLICT | CONFLICT | CONFLICT |
| restart | BLOCKED | BOOTED (writes) | BLOCKED | BLOCKED |
| resume | BLOCKED | BLOCKED | APPLIED (writes) | BLOCKED |
| validate | BLOCKED | BLOCKED | BLOCKED | VERIFIED |
| rollback | BLOCKED | ROLLED_BACK (writes) | ROLLED_BACK (writes) | ROLLED_BACK (writes) |

In BASE there is no current profile, so "same" and "other" do not apply. Each "writes" entry moves the revision by exactly one; at 999 it is LIMIT instead. `init` is allowed only with no state; a second `init` is CONFLICT, and a corrupt state is CORRUPT even for `init`.

## Profiles

| Profile | feature | cache | startup | Changes from BASE |
|---|---|---|---|---|
| edge | on | 2 | manual | feature, cache |
| hub | on | 4 | auto | feature, cache, startup |

A blocked lab has capacity 1, so both profiles are BLOCKED there. Edge keeps the manual startup policy.

## Process restart, simulated boot and a real reboot

These are three different things.

- A process restart happens on every request: each run is a new process, and the only thing it inherits is `state.json`. The tests run every step as a separate process to prove that the committed state is all that carries over.
- A simulated boot is the `restart` request. It writes a marker (phase BOOTED) and nothing else. It shows where a real procedure would wait for a reboot before confirming the change.
- A real operating system reboot would also have to survive power loss, reorder writes in the storage stack and restart services. The lab models none of that. It flushes the new state and replaces the file atomically, which is the part a single process can control.
