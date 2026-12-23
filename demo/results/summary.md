# Demonstration summary

Each step ran the real command once, as a new process in the scenario's working directory. The answer is what the lab said; check says whether it matched the expected answer.

## T01 Edge profile: plan, apply, simulated boot, resume, validate, rollback (PASS)

| Request | Answer | Exit | Check |
|---|---|---|---|
| `init ready` | INITIALIZED: phase BASE, profile none, revision 0, changes none | 0 | PASS |
| `plan 0 edge` | PLANNED: phase BASE, profile none, revision 0, changes feature, cache | 0 | PASS |
| `apply 0 edge` | PENDING: phase PENDING, profile edge, revision 1, changes feature, cache | 0 | PASS |
| `restart 1` | BOOTED: phase BOOTED, profile edge, revision 2, changes none | 0 | PASS |
| `resume 2` | APPLIED: phase ACTIVE, profile edge, revision 3, changes none | 0 | PASS |
| `validate 3` | VERIFIED: phase ACTIVE, profile edge, revision 3, changes none | 0 | PASS |
| `apply 3 edge` | UNCHANGED: phase ACTIVE, profile edge, revision 3, changes none | 0 | PASS |
| `rollback 3` | ROLLED_BACK: phase BASE, profile none, revision 4, changes feature, cache | 0 | PASS |

## T02 Edge profile: repeated apply while pending, resume refused, rollback (PASS)

| Request | Answer | Exit | Check |
|---|---|---|---|
| `init ready` | INITIALIZED: phase BASE, profile none, revision 0, changes none | 0 | PASS |
| `apply 0 edge` | PENDING: phase PENDING, profile edge, revision 1, changes feature, cache | 0 | PASS |
| `apply 1 edge` | PENDING: phase PENDING, profile edge, revision 1, changes none | 0 | PASS |
| `resume 1` | BLOCKED | 1 | PASS |
| `rollback 1` | ROLLED_BACK: phase BASE, profile none, revision 2, changes feature, cache | 0 | PASS |

## T03 Edge profile after boot: a different target conflicts, rollback (PASS)

| Request | Answer | Exit | Check |
|---|---|---|---|
| `init ready` | INITIALIZED: phase BASE, profile none, revision 0, changes none | 0 | PASS |
| `apply 0 edge` | PENDING: phase PENDING, profile edge, revision 1, changes feature, cache | 0 | PASS |
| `restart 1` | BOOTED: phase BOOTED, profile edge, revision 2, changes none | 0 | PASS |
| `plan 2 hub` | CONFLICT | 1 | PASS |
| `apply 2 edge` | BOOTED: phase BOOTED, profile edge, revision 2, changes none | 0 | PASS |
| `rollback 2` | ROLLED_BACK: phase BASE, profile none, revision 3, changes feature, cache | 0 | PASS |

## T04 Hub profile: full cycle including the startup policy (PASS)

| Request | Answer | Exit | Check |
|---|---|---|---|
| `init ready` | INITIALIZED: phase BASE, profile none, revision 0, changes none | 0 | PASS |
| `plan 0 hub` | PLANNED: phase BASE, profile none, revision 0, changes feature, cache, startup | 0 | PASS |
| `apply 0 hub` | PENDING: phase PENDING, profile hub, revision 1, changes feature, cache, startup | 0 | PASS |
| `restart 1` | BOOTED: phase BOOTED, profile hub, revision 2, changes none | 0 | PASS |
| `resume 2` | APPLIED: phase ACTIVE, profile hub, revision 3, changes none | 0 | PASS |
| `validate 3` | VERIFIED: phase ACTIVE, profile hub, revision 3, changes none | 0 | PASS |
| `apply 3 hub` | UNCHANGED: phase ACTIVE, profile hub, revision 3, changes none | 0 | PASS |
| `rollback 3` | ROLLED_BACK: phase BASE, profile none, revision 4, changes feature, cache, startup | 0 | PASS |

## T05 Hub profile: repeated apply while pending, resume refused, rollback (PASS)

| Request | Answer | Exit | Check |
|---|---|---|---|
| `init ready` | INITIALIZED: phase BASE, profile none, revision 0, changes none | 0 | PASS |
| `apply 0 hub` | PENDING: phase PENDING, profile hub, revision 1, changes feature, cache, startup | 0 | PASS |
| `apply 1 hub` | PENDING: phase PENDING, profile hub, revision 1, changes none | 0 | PASS |
| `resume 1` | BLOCKED | 1 | PASS |
| `rollback 1` | ROLLED_BACK: phase BASE, profile none, revision 2, changes feature, cache, startup | 0 | PASS |

## T06 Hub profile after boot: a different target conflicts, rollback (PASS)

| Request | Answer | Exit | Check |
|---|---|---|---|
| `init ready` | INITIALIZED: phase BASE, profile none, revision 0, changes none | 0 | PASS |
| `apply 0 hub` | PENDING: phase PENDING, profile hub, revision 1, changes feature, cache, startup | 0 | PASS |
| `restart 1` | BOOTED: phase BOOTED, profile hub, revision 2, changes none | 0 | PASS |
| `plan 2 edge` | CONFLICT | 1 | PASS |
| `apply 2 hub` | BOOTED: phase BOOTED, profile hub, revision 2, changes none | 0 | PASS |
| `rollback 2` | ROLLED_BACK: phase BASE, profile none, revision 3, changes feature, cache, startup | 0 | PASS |

## T07 Blocked capacity: plan and apply refused, second init conflicts (PASS)

| Request | Answer | Exit | Check |
|---|---|---|---|
| `init blocked` | INITIALIZED: phase BASE, profile none, revision 0, changes none | 0 | PASS |
| `plan 0 edge` | BLOCKED | 1 | PASS |
| `apply 0 hub` | BLOCKED | 1 | PASS |
| `init ready` | CONFLICT | 1 | PASS |

## T08 Stale revisions conflict before any phase check (PASS)

| Request | Answer | Exit | Check |
|---|---|---|---|
| `init ready` | INITIALIZED: phase BASE, profile none, revision 0, changes none | 0 | PASS |
| `apply 0 hub` | PENDING: phase PENDING, profile hub, revision 1, changes feature, cache, startup | 0 | PASS |
| `apply 0 hub` | CONFLICT | 1 | PASS |
| `restart 1` | BOOTED: phase BOOTED, profile hub, revision 2, changes none | 0 | PASS |
| `resume 2` | APPLIED: phase ACTIVE, profile hub, revision 3, changes none | 0 | PASS |
| `validate 2` | CONFLICT | 1 | PASS |
| `validate 3` | VERIFIED: phase ACTIVE, profile hub, revision 3, changes none | 0 | PASS |

Scenarios: 8 PASS, 0 FAIL. Steps: 49 PASS, 0 FAIL.

## Limitations

- LIMITATION invented-settings-only: Every profile and setting is invented. Nothing here reads or changes a real server.
- LIMITATION simulated-boot: restart writes a boot marker in the lab state. No operating system restarts, and a real reboot is not modeled.
- LIMITATION trusted-workspace: The working directory must be private and trusted. Hostile same-user processes are out of scope.
