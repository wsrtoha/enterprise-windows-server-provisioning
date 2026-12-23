# Review history

## v0.1.0 author checks before delivery

No PowerShell was available in the author environment, and none was downloaded. The PowerShell-dependent tests ran there only against a line-by-line Python transliteration of the engine, kept outside the repository. The first run of the real engine is the CI run.

The author ran a mutation spot-check on the adapter that changed it in 18 places. Each change failed the suite.

A separate, read-only audit pass by the same AI tooling, run by the author, reviewed the PowerShell engine statically and the adapter, tests and CI by reading and running them. Its items and the changes are below. The two adapter items were reproduced first, and their tests in `tests/test_worker.py` failed on the tree before the change.

| Item | Change |
|---|---|
| The engine's output was collected in full before its size was checked, so a runaway engine could fill memory until the timeout | Both pipes are read while the engine runs, and it is stopped as soon as standard output passes 1024 bytes or standard error receives any byte. `test_a_runaway_worker_is_stopped_at_the_output_bound` |
| The answer check did not compare the answer with the requested revision and profile. A faulty engine could have had a stale-revision commit, a commit for the other profile or a wrong plan accepted | The check now requires those to match. `test_answers_inconsistent_with_the_request_are_refused` |
| The engine answered CONFLICT for `init` on an existing state without checking it, and its own state check lacked two invariants the adapter applies | The engine now checks the state first and applies both invariants. The adapter still refuses a corrupt file before the engine starts. |
| The static review of the engine source listed forbidden commands, so an unlisted command would have passed | A second test now allows only the engine's own functions, `Set-StrictMode` and a short keyword list. |
| The held-lock test ran on POSIX only | It now holds the lock from a child process with `flock` or `msvcrt.locking`, so it also runs on Windows. |
| CI logged the `pwsh` on the search path, not the one the lab uses | CI now logs and checks the path the adapter resolves. |
| Stand-in worker scripts were left in the temporary directory, and the scenario test checked only part of each stored state | Both fixed. |
| A Windows execution policy can stop the engine from loading | Recorded in the limitations and the README; the adapter does not bypass the policy. |
| The pwsh host might read redirected standard input itself before the script does | Not settled without a real PowerShell run. The direct engine tests and the scenario tests in CI would fail at once if it did. |

No review by a second AI provider had happened when version 0.1.0 was built.

## v0.1.1 corrections after review by a second AI provider

A second AI provider reviewed version 0.1.0 and wrote the corrections below. It reproduced the first two findings on version 0.1.0 before changing the code. No real PowerShell or Windows run had happened when version 0.1.1 was built.

| Finding | Change |
|---|---|
| The state check accepted revisions one above a phase's first occurrence, which no sequence of requests can reach | The adapter and the engine now answer CORRUPT. `test_revision_reachability` |
| The answer check accepted PLANNED for a profile that exceeds the stored capacity | The adapter now answers IO_ERROR and leaves the state unchanged. `test_plan_must_fit_capacity` |
| Stand-in workers wrote text that Windows would translate to CRLF, which the strict parser refuses | They now write the protocol bytes directly. |
| No test covered reparse points | `test_state_and_lock_reparse_attributes` checks simulated attributes on both platforms. `test_windows_link_refusal` uses real links on Windows when the account may create them. |
