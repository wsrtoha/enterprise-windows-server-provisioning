# Test coverage

82 test methods in 9 files, run with `python3 -B -W always::ResourceWarning -m unittest discover -s tests`.

| File | Methods | What it covers |
|---|---|---|
| test_oracle.py | 2 | the frozen 45 scenarios and 99 steps |
| test_request.py | 8 | the request grammar, the read bound, arguments and the workspace checks |
| test_worker.py | 11 | the adapter's side of the engine contract, with stand-in workers that print fixed answers |
| test_engine.py | 6 | a static review of the PowerShell source, and direct engine runs |
| test_flows.py | 9 | every command by phase, sequences, the revision limit and concurrency through the real command |
| test_state.py | 14 | corrupt states, unsafe paths, locking, atomic commit and lost output |
| test_cli_io.py | 4 | interruption, non-blocking streams and a closed output |
| test_isolation.py | 4 | what one run may open, write or start, with an audit hook |
| test_demo_docs.py | 24 | demonstrations, their failure handling and the documents |

Results are recorded outside the repository with the exact tree and environment they ran on. Without PowerShell 7, 15 engine-dependent tests are skipped; with `LAB_REQUIRE_PWSH=1` they fail instead. A pass count is not a status count: BLOCKED, CONFLICT and other refusals are expected answers and count as passes. Both platforms check simulated reparse attributes. Windows also tests real links when permitted. Tests for POSIX links, FIFOs, hard links, SIGINT and `/dev/full` run on POSIX only. The held-lock test runs on both, with `flock` on POSIX and `msvcrt.locking` on Windows.
