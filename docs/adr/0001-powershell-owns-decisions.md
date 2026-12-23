# ADR 0001: PowerShell owns the decisions, Python owns the boundary

Status: accepted for version 0.1.0.

## Context

Windows operators write their own provisioning logic in PowerShell, so the decision logic should be readable and runnable there. File locking, atomic replace and strict parsing are easier to get right, and to test across platforms, in a small Python adapter.

## Decision

- The PowerShell 7.4+ engine decides everything: preflight and capacity, the ordered setting diff, phase transitions, validation, rollback and the revision limit.
- The Python adapter reads and checks the request, takes the lock, and loads and validates the state. It then starts the engine with a fixed argument list, checks the engine's answer and commits it.
- The two sides talk through a small line-based protocol of fixed `key value` lines. The engine needs no JSON library, imports no module and touches no file.
- There is no Python fallback. If `pwsh` is missing or fails, the answer is IO_ERROR.

## Consequences

- The adapter knows the reachable values only to reject impossible states and inconsistent answers. It never chooses a transition. Both sides check a stored state: the adapter refuses a corrupt file before the engine starts, and the engine applies the same invariants again.
- Every decision path runs through a real `pwsh` process, so CI must install and log PowerShell on both Linux and Windows. Without it those tests fail.
- Starting `pwsh` costs time on every request; the lab accepts that for clarity.
