# Known limitations

These are deliberate limits of version 0.1.1.

| ID | Limitation |
|---|---|
| invented-settings-only | Every profile and setting is invented. Nothing here reads or changes a real server. |
| simulated-boot | restart writes a boot marker in the lab state. No operating system restarts, and a real reboot is not modeled. |
| trusted-workspace | The working directory must be private and trusted. Hostile same-user processes are out of scope. |
| hard-kill | A process killed between creating its temporary file and the rename leaves that file behind. The lab never deletes files it did not create, so remove such leftovers by hand. |
| power-loss | Durability after power loss depends on the file system honoring `fsync` and rename ordering. It is not tested. |
| lost-output | If the answer cannot be written after a commit, the commit stands and the exit code is 3. Read `state.json` or repeat the request; a repeat answers CONFLICT or a no-change status. |
| forged-state | A canonical, valid `state.json` written by someone with access to the directory is accepted. The lab detects impossible states, not forged ones. |
| windows-workspace | On Windows the adapter does not check the working directory's owner or access rights. It does not compare file identity between the check and the open, and it detects reparse points only through the file attributes Python reports. |
| powershell-required | PowerShell 7.4 or later must be installed at one of the paths the adapter accepts: `/usr/bin/pwsh`, `/usr/local/bin/pwsh` or `/opt/microsoft/powershell/7/pwsh` on Linux and macOS, `C:\Program Files\PowerShell\7\pwsh.exe` on Windows. Snap, Store and other installs are not found. Without it every request that reaches the engine answers IO_ERROR. PowerShell itself may keep its own caches under the user profile; the lab does not control that. |
| execution-policy | On Windows an execution policy of AllSigned, or a script marked as downloaded from the internet under RemoteSigned, stops `pwsh -File` from loading the engine, and every request answers IO_ERROR. A git clone carries no such mark. For a downloaded archive, run `Unblock-File` on `engine/provisioning.ps1` or check `Get-ExecutionPolicy`. The adapter does not bypass the policy. |
| engine-cost | Every request starts a new `pwsh` process, which takes noticeable time. |
| open-writer | The lab reads until end of input or until 65 bytes have arrived. A writer that never closes its end and sends fewer bytes keeps it waiting while it holds no lock. |
| platform | The lock uses `flock` on POSIX and `msvcrt.locking` on Windows. Tests for POSIX links, FIFOs, hard links, SIGINT and `/dev/full` run on POSIX only. Both platforms check simulated reparse attributes. Windows also tests real links when the account may create them. |
