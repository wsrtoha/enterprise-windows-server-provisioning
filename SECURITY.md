# Security

## What this lab is

An offline lab with one effect boundary: the working directory you run it in. Each run reads at most 65 bytes from standard input and writes one line to standard output. In between it may create `state.lock`, may replace `state.json` through a temporary file in the same directory, and starts one PowerShell 7 process with a fixed argument list.

## What it is not

It is not a provisioning tool, a configuration manager or an installer. It reads no host inventory and changes no real setting: no registry, service, scheduled task, Windows feature, network, credential, elevation or reboot. The engine imports no module, reads no file or environment value and runs no command. `restart` is a marker in the lab state, not an operating system restart.

A VERIFIED or APPLIED answer describes the invented lab state only.

## Trust assumptions

- The checkout, the Python interpreter and the PowerShell installation are trusted. The adapter starts `pwsh` only from fixed installation paths and passes only the absolute path of `engine/provisioning.ps1`.
- The working directory is private and trusted. On POSIX the adapter refuses a directory that other users can access or that it does not own, and it refuses the checkout itself. On Windows those ownership checks are not made; see [docs/known-limitations.md](docs/known-limitations.md).
- Hostile processes running as the same user are out of scope. They could replace files between checks.

## Handling of untrusted input

- The request must match an exact grammar. Anything else is INVALID before any file is opened.
- Before opening `state.json` or `state.lock`, the adapter refuses either one if it is a symbolic link, a special file, a reparse point or a file with more than one hard link.
- `state.json` must be exactly the canonical encoding of a valid state, at most 4096 bytes. Anything else is CORRUPT, and nothing is repaired.
- The engine's answer is parsed strictly and checked against the request and the stored state before anything is written. A timeout, a nonzero exit, any text on standard error, more than 1024 bytes or an unexpected answer is IO_ERROR. Both output pipes are read while the engine runs, and it is stopped as soon as either bound is crossed.
- Output never contains input, paths, environment values or tracebacks.

## Reporting a problem

Open an issue in this repository. Please do not include real server names, configurations, scripts, account names or logs in a report; use invented examples like the requests above.
