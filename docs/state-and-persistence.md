# State and persistence

## The state file

`state.json` holds one JSON object, encoded canonically: sorted keys, no spaces, ASCII, one line feed. The adapter accepts only that exact encoding.

| Key | Type | Values |
|---|---|---|
| `version` | integer | 1 |
| `revision` | integer | 0 to 999 |
| `phase` | string | BASE, PENDING, BOOTED or ACTIVE |
| `profile` | string | none in BASE; edge or hub otherwise |
| `capacity` | integer | 1 (blocked) or 8 (ready) |
| `settings` | object | exactly `feature` (off or on), `cache` (1 to 8) and `startup` (manual or auto) |
| `before` | object or null | null in BASE; otherwise the exact settings before the apply |

Invariants, all checked on every read and on every new state before it is written:

- In BASE the profile is none, the before-image is null and the settings are the baseline.
- In every other phase the profile is edge or hub, the before-image is the baseline, the settings are the profile's target, and the capacity covers the target's cache.
- BASE, PENDING, BOOTED and ACTIVE first occur at revisions 0, 1, 2 and 3 respectively. A return to BASE requires at least two changes, apply and rollback. Each phase can recur two or more revisions after its first occurrence, never just one revision later.
- A blocked lab (capacity 1) can only be in BASE at revision 0.

A broken rule or an unsupported version makes the file CORRUPT. So does a duplicate key, a number that is not a plain integer, nesting deeper than two levels or more than 4096 bytes. The lab never repairs it.

## Locking

Each run opens `state.lock` and takes an exclusive operating system lock before it reads the state: `flock` on POSIX, `msvcrt.locking` on Windows. It waits at most two seconds and answers BUSY otherwise. The lock covers the read, the engine run and the commit. The lock file is never deleted, and a lock is never stolen: the operating system releases it when the holding process ends.

## Atomic commit

A mutation writes the new state to a uniquely named temporary file in the same directory (`state.json.<pid>.<random>.tmp`), created exclusively. The adapter writes it completely, calls `fsync`, replaces `state.json` with it in one rename, and on POSIX also syncs the directory. It never edits `state.json` in place. On a handled failure or an interruption before the rename, it removes its own temporary file. It never deletes temporary files it did not create.

## What survives what

| Event | Result |
|---|---|
| The process ends normally or is interrupted with Ctrl-C | the state is either the old one or the new one; the lab's own temporary file is removed |
| The process is killed before the rename | the old state stands; a temporary file can be left behind and is never deleted automatically |
| The process is killed after the rename, before its answer | the new state stands; the caller sees no answer and can read the state or repeat the request, which then answers CONFLICT or a no-change status |
| Power loss | depends on the file system honoring `fsync` and rename ordering; not tested |
| Another user or a hostile process edits the directory | out of scope; see [threat-boundaries.md](threat-boundaries.md) |
