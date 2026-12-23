# Demonstration guide

## Run it

From a fresh checkout, at the repository root, with PowerShell 7 installed:

```
python3 -B demo/run_demo.py
python3 -B demo/run_demo.py --output demo-results
```

The second form writes `results.json` and `summary.md` into a new directory. Choose a location you control. The runner rejects existing destinations, `..` components and symbolic links in parent directories, and it checks them before running any scenario. Another process could still change the path before the directory is created. If a write fails or the run is interrupted, check for partial output; cleanup can fail. Compare the files from a successful run with the committed copies.

```
diff -u demo/results/results.json demo-results/results.json
diff -u demo/results/summary.md demo-results/summary.md
```

## The eight scenarios

Each scenario starts in a fresh private working directory, and each step is a new process.

| Case | Scenario | Steps |
|---|---|---|
| T01 | Edge profile: plan, apply, simulated boot, resume, validate, rollback | 8 |
| T02 | Edge profile: repeated apply while pending, resume refused, rollback | 5 |
| T03 | Edge profile after boot: a different target conflicts, rollback | 6 |
| T04 | Hub profile: full cycle including the startup policy | 8 |
| T05 | Hub profile: repeated apply while pending, resume refused, rollback | 5 |
| T06 | Hub profile after boot: a different target conflicts, rollback | 6 |
| T07 | Blocked capacity: plan and apply refused, second init conflicts | 4 |
| T08 | Stale revisions conflict before any phase check | 7 |

The requests and expected answers are in `demo/scenarios.json`. They equal the frozen acceptance scenarios with the same IDs, and the runner never derives them from the lab.

## Reading the summary

The answer column is what the lab said. Check says whether it matched the expected answer exactly, including the exit code and an empty standard error. Refusals such as BLOCKED or CONFLICT with exit 1 are expected in six scenarios and count as PASS. A FAIL means the lab gave a different answer, and the runner exits 1. Without PowerShell 7 every step that reaches the engine answers IO_ERROR, so every scenario fails.

## Diagnosis

- `the output directory must not exist yet`: choose a new directory name.
- `the output path must not use .. or pass through a symbolic link`: use a path without `..` whose parent directories are real directories.
- `cannot write the output directory`: the parent directory is missing or not writable, or a write failed. Check the destination before retrying.
