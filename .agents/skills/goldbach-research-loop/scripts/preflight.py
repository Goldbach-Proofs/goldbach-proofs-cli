# -*- coding: utf-8 -*-
"""First-run check for a machine that has never run this skill.

Standard library only, and write-free: it prints a checklist to stdout and
creates nothing on disk.  It answers three questions:

  1. is the desk reachable at GOLDBACH_BASE, and how big is it?
  2. is a token candidate present (and, with --probe, can it write)?
  3. does the Lean toolchain resolve, and is LEAN_PATH complete?

Nothing here is required for a read-only round except GOLDBACH_BASE: every read
endpoint on this desk is public.  A missing token or a missing Lean checkout is
reported as a warning, not a failure.

Usage:
  python preflight.py            # no writes, no token probe
  python preflight.py --probe    # real PATCH on an approved GOLDBACH_PROBE_TASK

Exit code 0 when the desk is reachable (and, with --probe, a write-capable
token was found); 1 otherwise; 2 when GOLDBACH_BASE is not set.
"""
import argparse
import json
import os
import subprocess
import sys
import urllib.error
import urllib.request

sys.dont_write_bytecode = True          # keep the skill directory clean
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import desk_auth  # noqa: E402

OK, WARN, BAD = "[ ok ]", "[warn]", "[FAIL]"


def _get(path, timeout=60):
    req = urllib.request.Request(
        desk_auth.base_or_none() + path,
        headers={"Accept": "application/json",
                 "User-Agent": "goldbach-research-loop"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")
    except Exception as e:              # noqa: BLE001
        return -1, repr(e)


def check_python():
    v = "%d.%d.%d" % sys.version_info[:3]
    print("%s python %s" % (OK if sys.version_info[:2] >= (3, 7) else WARN, v))


def check_base():
    b = desk_auth.base_or_none()
    if not b:
        print("%s GOLDBACH_BASE is not set" % BAD)
        print("       " + desk_auth.CONFIG_HINT.replace("\n", "\n       "))
        return False
    print("%s GOLDBACH_BASE = %s" % (OK, b))

    code, txt = _get("/api/v1/tasks?limit=1&status=all")
    if code != 200:
        print("%s desk not reachable: GET /api/v1/tasks -> HTTP %s" % (BAD, code))
        print("       %s" % txt[:200].replace("\n", " "))
        return False
    try:
        d = json.loads(txt)
        total = d.get("total")
    except Exception:                   # noqa: BLE001
        total = None
    print("%s desk reachable; status=all reports total=%s" % (OK, total))

    code2, _ = _get("/api/catalogue-status?view=compact")
    print("%s /api/catalogue-status -> HTTP %s" % (OK if code2 == 200 else WARN,
                                                  code2))
    if code2 != 200:
        print("       assignments will be unavailable; a survey can still run")
    return True


def check_token(probe):
    cands = desk_auth.candidates()
    if not cands:
        print("%s no token candidate: set GOLDBACH_TOKEN"
              % WARN)
        print("       reads do not need one; writes do")
        return False
    print("%s %d token candidate(s)" % (OK, len(cands)))
    for tok, origin in cands:
        print("       %-12s len=%-4d %s" % (desk_auth.digest(tok)[:12],
                                            len(tok), origin))
    if not probe:
        print("       (not probed; --probe requires authorization for an actual PATCH)")
        return True
    task = desk_auth.pick_probe_task()
    if not task:
        print("%s --probe requires GOLDBACH_PROBE_TASK" % BAD)
        return False
    tok = desk_auth.get_token(verbose=True, probe_task=task)
    if tok is None:
        print("%s PATCH probe not confirmed" % BAD)
        return False
    print("%s patch_probe=PASS sha256[:12]=%s len=%d"
          % (OK, desk_auth.digest(tok)[:12], len(tok)))
    return True


def check_lean():
    lean = os.environ.get("GOLDBACH_LEAN", "lean")
    repo = os.environ.get("GOLDBACH_LEAN_REPO", "").strip()
    if not repo or not os.path.isdir(repo):
        print("%s set GOLDBACH_LEAN_REPO to an existing Lean project" % WARN)
        return False
    print("%s GOLDBACH_LEAN_REPO = %s" % (OK, repo))
    if os.path.dirname(lean):
        lean = os.path.abspath(lean)
    try:
        v = subprocess.run([lean, "--version"], cwd=repo, capture_output=True, text=True,
                           encoding="utf-8", errors="replace")
    except OSError:
        print("%s cannot run Lean in the selected project" % WARN)
        return False
    out = (v.stdout or v.stderr).strip().splitlines()
    print("%s %s -> %s" % (OK if v.returncode == 0 else BAD, lean, out[0] if out else "(no output)"))
    if v.returncode:
        return False

    parts = [os.path.join(repo, ".lake", "build", "lib", "lean")]
    pkgs = os.path.join(repo, ".lake", "packages")
    if os.path.isdir(pkgs):
        for d in sorted(os.listdir(pkgs)):
            p = os.path.join(pkgs, d, ".lake", "build", "lib", "lean")
            if os.path.isdir(p):
                parts.append(p)
    missing = [p for p in parts if not os.path.isdir(p)]
    print("%s LEAN_PATH entries: %d (%d missing)" % (OK if not missing else WARN,
                                                    len(parts), len(missing)))
    for p in missing:
        print("       MISSING %s" % p)
    if missing:
        print("       build the project first (lake build / lake exe cache get)")
        return False
    return True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--probe", action="store_true", help="PATCH an approved task of your own")
    probe = parser.parse_args().probe
    if not desk_auth.base_or_none():
        print(desk_auth.CONFIG_HINT)
        return 2
    if probe and not desk_auth.pick_probe_task():
        parser.error("--probe requires GOLDBACH_PROBE_TASK")
    print("=" * 72)
    print("goldbach-research-loop preflight%s" % ("  [write probe]" if probe else ""))
    print("=" * 72)

    check_python()
    base_ok = check_base()
    if not base_ok:
        print("\nnot ready: the desk must be reachable before anything else.")
        return 1
    token_ok = check_token(probe)
    lean_ok = check_lean()

    print("-" * 72)
    if probe and not token_ok:
        print("PATCH not verified. Check the selected task, site and credential.")
        return 1
    if not lean_ok:
        print("ready for a read-only round; step 6 (elaboration) needs Lean.")
    else:
        print("ready.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
