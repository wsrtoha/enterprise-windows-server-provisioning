# ADR 0002: One locked, atomically replaced state file

Status: accepted for version 0.1.0.

## Context

Two runs in the same directory can race, and a run can stop at any point. A half-written state file, or two writers that both read revision 0, would turn into silent drift.

## Decision

- One fixed state file, `state.json`, in the working directory, with a closed schema and canonical encoding.
- A cross-process lock on `state.lock` around the whole read, decide and commit sequence, with a bounded wait and BUSY instead of waiting forever.
- Every mutation names the revision the caller expects. A stale revision is CONFLICT before any other check, so of two writers that read the same revision only one can commit.
- New states go to a unique temporary file, are flushed with `fsync` and replace the old file in one rename.

## Consequences

The state is always the old one or the new one. A killed process can leave its temporary file behind; the lab never deletes files it did not create, so cleanup of such leftovers is manual. The lock file stays in the directory.
