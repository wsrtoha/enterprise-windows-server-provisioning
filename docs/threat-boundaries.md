# Threat boundaries

| Boundary | Inside | Outside | What the lab does at the boundary |
|---|---|---|---|
| Arguments | exactly `run` | anything else | USAGE before reading input |
| Standard input | one request of at most 64 bytes and a line feed | everything else | reads at most 65 bytes, matches an exact grammar, never echoes input |
| Working directory | `state.json`, `state.lock` and the lab's own temporary file | every other file, the checkout, other directories | refuses the checkout and, on POSIX, a directory other users can access; refuses linked, special, multi-link and reparse state or lock paths before opening them; leaves foreign files alone |
| State file | the canonical valid state | anything else | CORRUPT, never repaired |
| Engine | `pwsh` from a fixed installation path running `engine/provisioning.ps1` | user-supplied scripts, commands, modules, profiles and paths | fixed argument list without a shell, bounded time and answer size, strict answer parsing, IO_ERROR on any failure |
| Host | none | registry, services, scheduled tasks, Windows features, network, credentials, elevation, reboot | not touched; the engine uses only console input and output |
| Standard output | one sorted ASCII line | paths, tracebacks, input | every handled outcome maps to a status |

Out of scope: hostile processes running as the same user and a hostile Python or PowerShell installation. Also out of scope are forged but canonical state files written by someone with access to the directory, and the storage stack's behavior on power loss.
