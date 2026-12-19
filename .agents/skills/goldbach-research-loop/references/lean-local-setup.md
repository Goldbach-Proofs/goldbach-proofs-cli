# Local Lean setup

## Toolchain

`GOLDBACH_LEAN_REPO` must point at a Lean 4 project whose `.lake` already
contains a **built** Mathlib. A project that has never been built fails with
`unknown module prefix 'Mathlib'` no matter how `LEAN_PATH` is set.

On the reference machine the toolchain was Lean 4.36.0 with the project's
`lean-toolchain` pinned to `leanprover/lean4:v4.36.0` and Mathlib pinned to the
matching tag. Your machine may differ; read `lean-toolchain` in the project
rather than assuming a version, and re-check the "names that do not exist" list
below if the Mathlib commit is far from that one.

If a Lean checkout is shared with another session or another agent, treat it as
read-only: read from it, do not write into it.

`scripts/lean_elab.py --probe` prints the toolchain version and every
`LEAN_PATH` entry, marking the ones that are missing.

## Windows cache permissions and slow first imports

If `lake exe cache get` reports `permission denied` under your home directory's
`.cache`, open a new PowerShell session in **your own writable Lean project**
(the directory with `lean-toolchain` and a Lake file). Point Mathlib's download
cache at a project-local directory for this session:

```powershell
$env:MATHLIB_CACHE_DIR = Join-Path $PWD '.lake\mathlib-cache'
lake exe cache get
```

[Mathlib checks `MATHLIB_CACHE_DIR` first](https://github.com/leanprover-community/mathlib4/blob/fc4f59e577feb1a4956671bc04ac18aaaf8cd842/Cache/IO.lean#L60-L75).
If it is unset and `XDG_CACHE_HOME` is set, Mathlib uses the `mathlib`
subdirectory there. The example leaves other tools' caches alone. Closing the
session clears the override. The downloaded files remain on disk.

Even after the download succeeds, the first `import Mathlib` can take minutes
while Lean reads compiled modules from disk. Check disk activity in Task
Manager and compare a second run of `lake env lean` on the same file. A warm
run can be much faster.

## LEAN_PATH

`LEAN_PATH` is built by hand from the project layout:

```
<REPO>/.lake/build/lib/lean
<REPO>/.lake/packages/<pkg>/.lake/build/lib/lean     for each package
```

The separator is `os.pathsep`: **`;` on Windows, `:` on macOS and Linux**. A
`:` on Windows makes Lean report `unknown module prefix 'Mathlib'`.
`scripts/lean_elab.py` joins with `os.pathsep`, so it is correct on both.

If you are elaborating against a custom module tree, put that tree **first** in
`LEAN_PATH`. Otherwise Lean resolves a same-named directory inside the shared
project first — a `Conjectures/Goldbach` directory there will shadow yours.

## Elaborating

Single file, Windows PowerShell:

```powershell
$ErrorActionPreference='Continue'
$env:GOLDBACH_LEAN_REPO = '<path>/<lean-project>'
python '<skill-dir>/scripts/lean_elab.py' --file '<abs.lean>' 2>&1 |
  Out-File -FilePath '<abs-log>' -Encoding utf8
```

Single file, bash:

```bash
export GOLDBACH_LEAN_REPO='<path>/<lean-project>'
python3 '<skill-dir>/scripts/lean_elab.py' --file '<abs.lean>' > '<abs-log>' 2>&1
```

`scripts/lean_elab.py` is write-free, so redirect its stdout if you want the
log. It passes `-DautoImplicit=false -DrelaxedAutoImplicit=false` by default;
override with `--flags`.

For a batch, put several stubs in one `.lean` file, each preceded by a marker
line `-- @@ <task-id>`, and run `--batch` instead of `--file`. The marker lets
an error line be attributed back to the task that produced it, which matters
because one bad statement in a 25-stub file otherwise costs a manual bisect.

For a statement-only stub, batch mode requires exit 0, a unique marker per
task and exactly one declaration-uses-`sorry` warning per marker in that file.
Unexpected, missing or ambiguous diagnostics require review. Compare marker
IDs and extracted statement bytes with the frozen task list separately.

## Attaching the batch log

Save the entire stdout of one run to a fresh log. For example, in PowerShell

```powershell
py -3 -X utf8 scripts/lean_elab.py --batch .\stubs.lean | Out-File -Encoding utf8 .\stubs-run-01.log
if ($LASTEXITCODE -ne 0) { throw "Stub check failed" }
Get-FileHash -Algorithm SHA256 -LiteralPath .\stubs.lean, .\stubs-run-01.log
```

Use the same review page. Attach the stub and the matching UTF-8 or BOM-marked
UTF-16 log to each relevant `gates.lean.evidence` list as two `path` and `sha256`
references. A whole batch can share this pair. Keep the full stub hash in
`gates.lean.lean.stub_sha256` and record the checker's exit code. Its final
`LEAN_STUB_OK` line binds the file bytes and total number of placeholder
warnings. Any supplied integer `errors` and `warnings` totals must match the
**whole file**, even for a subset. The original summary line is checked too.

For a single unmarked declaration, `--file` can emit the same line if it has
exactly one valid placeholder warning. Ordinary file checks retain their
diagnostic behavior. A successful file exit alone gives no publication clearance.
Keep earlier logs for provenance. If the line is missing, recheck the affected
frozen file under the locked toolchain within the current authorization and
attach the new log. Never edit a historical log or reconstruct a success line.
This local consistency check does not authenticate the runner or prove the goal.

## Proofs
To confirm a real proof, add `#print axioms <name>` at the end and check the
output: `[propext, Classical.choice, Quot.sound]` and nothing else means no
`sorryAx` and no `Lean.ofReduceBool` / `Lean.trustCompiler`. `native_decide`
shows up as `Lean.ofReduceBool`; `decide` on a large term can show up as
`Lean.trustCompiler`.

## Mathlib names that are not available

These were tried at the reference Mathlib commit and do not exist. Do not spend
time rediscovering them; pick a different formulation. Re-test if your Mathlib
is much newer.

```
add_eq_univ_of_one_le_schnirelmannDensity_add_schnirelmannDensity
SimpleGraph.card_edgeFinset        SimpleGraph.matchingNumber
SimpleGraph.IsMatching             SimpleGraph.walk
SimpleGraph.IsNCliqueBot           Finset.Nat.antidiagonal
Finset.disjoint_iff                Finset.card_congr
Finset.image_subset                Nat.primeCounting_le*
Nat.nth_prime                      Nat.Prime.dvd_iff
Nat.prime_of_dvd_prime             Nat.totient_eq_card_units
Finset.card_units
```

`Finset.pi` is a dependent type; use `Fintype.piFinset` instead.

Two things that *are* available and often needed:

- `Mathlib/NumberTheory/Chebyshev.lean` provides
  `Chebyshev.eventually_primeCounting_le`, for statements needing an
  asymptotic upper bound on the prime counting function.
- `Nat.exists_prime_lt_and_le_two_mul` is Bertrand's postulate.

`Mathlib/Combinatorics/Schnirelmann.lean` exists and carries
`schnirelmannDensity`; the Mann and Schnirelmann theorems themselves are
explicit TODOs in that file, which makes them good problem sources. There is no
Sidon-set file at all.

## Shell pitfalls

Windows PowerShell:

- `python script.py > out.txt` is rejected. Use
  `python script.py 2>&1 | Out-File -FilePath <absolute path> -Encoding utf8`.
- With `$ErrorActionPreference='Stop'`, anything a native program writes to
  stderr kills the process. Use `'Continue'` around Python and Lean.
- `.ps1` files may be blocked by the execution policy. Inline the PowerShell.
- `Set-Content -Encoding UTF8` writes a BOM. To write UTF-8 without one:
  `[System.IO.File]::WriteAllText($path, $text, (New-Object System.Text.UTF8Encoding($false)))`.
- Python's stdout is block-buffered when redirected, so a log file can sit at
  zero bytes for a long time while the script is still working. `-u` does not
  help here. Judge progress by the process, not the file size.
- `python -c "..."` containing f-string braces or nested quotes is mangled by
  PowerShell. Write a `.py` file and run it.
- A GraphQL query inside a PowerShell here-string comes back with no `data`
  key. Put the query in a `.py` file.

macOS / Linux bash:

- Use `python3` unless `python` already points at Python 3.
- Redirection is ordinary: `> log 2>&1`.
- `LEAN_PATH` uses `:`.

## Arithmetic that is too big for naive code

- Trial division is hopeless past about 10^12. Use `sympy.factorint`, and
  tighten the range until it finishes: factoring a 135-digit number took long
  enough to abandon, while `p ≤ 60, ℓ ≤ 31` (values up to about 10^55) was
  fine.
- `pow(M, -1, m)` raises `ValueError: base is not invertible` for
  non-coprime moduli. Enumerate modulo `lcm` instead of doing CRT.
- A divisor-sum sieve built only up to `N` breaks because `σ(n)` can be far
  larger than `n` (for `n ≤ 20000`, `max σ = 72540`). Build the smallest-prime-
  factor sieve up to `max(sigma) + 1`.
- Computing a multiplicative order with `q = 2` in an odd-prime list loops
  forever, because `2 % 2 == 0`. Filter to odd primes and assert the count.
