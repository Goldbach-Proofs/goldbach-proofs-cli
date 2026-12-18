# -*- coding: utf-8 -*-
"""Collision check of a candidate batch against the desk's existing task corpus.

Standard library only, and write-free: the report goes to stdout and nothing
is created on disk.  Redirect stdout into a file under your own working
directory if you want to keep it.

Three passes:
  1. exact id collision
  2. character 3-gram Jaccard similarity on normalised text
  3. keyword sweep, so you can read the neighbourhood of each topic yourself

Pass 2 is a screening tool only.  Character n-grams cannot see "the same
conjecture phrased differently": in one 100-problem batch the automated pass
reported a maximum similarity of 0.212 and still missed three genuine semantic
collisions, all of which had to be found by reading the keyword hits.  Treat
every keyword hit as something to read, not something to dismiss.

Pass 3 has two known noise sources on this desk.  Many task ids contain
`-energy` while the statement is analytic (an integral of |f|^4), not the
combinatorial additive energy E(A).  And ids like `b11`, `b12`, `b22`, `b33`
and `type2-b2-b3` are Type-II grid-cell indices, not B_2 sets.  Both flood a
naive substring search, so read the statement before you believe a hit.

Usage:
  python collision_check.py --new <new.json> --corpus <existing.json> [--thresh 0.30]
  python collision_check.py --corpus <existing.json> --sweep-only

`new.json`      list of objects with `id` and `text` (or `plain_zh`).
`corpus.json`   either a list of task objects or a dict keyed by task id.
                Task objects may carry plain_statement.zh / .en and statement.

`--sweep-only` runs pass 3 alone: it prints which existing tasks mention each
topic, without needing a candidate batch. Use it when the question is "what
does the desk already cover" rather than "does my batch collide".

Exit code 0 when there is no exact id collision and nothing above the
similarity threshold; 1 otherwise.  With --sweep-only the exit code is 0.
"""
import argparse
import json
import re
import sys

PUNCT = re.compile(r"[\s\.,;:!?()\[\]{}<>\"'`·、，。；：！？（）【】《》—–\-]+")

KEYWORDS = {
    "Schnirelmann": ["schnirelmann", "schnirelman", "šnirelman",
                     "施尼雷尔曼", "施尼勒尔曼"],
    "Mann": ["mann", "曼定理"],
    "additive basis": ["additive basis", "加法基"],
    "Erdos-Turan": ["erdős–turán", "erdos-turan", "erdős-turán",
                    "埃尔德什", "图兰"],
    "representation function": ["representation function", "表示函数"],
    "numerical semigroup": ["numerical semigroup", "数值半群", "frobenius",
                            "弗罗贝尼乌斯", "半群"],
    "Sidon": ["sidon", "b2[", "b₂[", "b_2", "b₂", "西顿", "塞顿", "sidón"],
    "sum-free": ["sum-free", "sum free", "无和集", "sumfree", "无和"],
    "Goldbach graph": ["goldbach graph", "goldbach 图", "prime-sum",
                       "哥德巴赫图", "素数和图"],
    "restricted sumset": ["restricted sumset", "受限和集", "⊕", "限制和集"],
    "sumset": ["sumset", "和集", "a+b"],
    "prime power": ["prime power", "素数幂"],
    "squarefree": ["square-free", "squarefree", "平方自由", "无平方因子"],
    "additive energy": ["additive energy", "加性能量", "能量"],
    "Freiman": ["freiman", "弗莱曼"],
    "units mod n": ["(z/nz)^x", "单位", "units", "剩余类"],
    "residue ring": ["residue ring", "剩余类环", "z/nz", "ℤ/nℤ"],
    "matching / graph": ["matching", "匹配", "独立数", "alpha"],
}


def norm(s):
    if not s:
        return ""
    return PUNCT.sub("", s.lower())


def grams(s, n=3):
    if len(s) < n:
        return {s} if s else set()
    return {s[i:i + n] for i in range(len(s) - n + 1)}


def jac(a, b):
    if not a or not b:
        return 0.0
    inter = len(a & b)
    if not inter:
        return 0.0
    return inter / float(len(a | b))


def corpus_rows(path):
    with open(path, encoding="utf-8") as fh:
        raw = json.load(fh)
    items = raw.values() if isinstance(raw, dict) else raw
    rows = []
    for t in items:
        if not isinstance(t, dict):
            continue
        ps = t.get("plain_statement")
        zh = ps.get("zh", "") if isinstance(ps, dict) else ""
        en = ps.get("en", "") if isinstance(ps, dict) else ""
        st = t.get("statement") or ""
        rows.append({"id": t.get("id"), "route": t.get("route_id"),
                     "desk": t.get("desk"), "zh": zh, "en": en, "stmt": st,
                     "g": [grams(norm(zh)), grams(norm(en)), grams(norm(st))],
                     "blob": (zh + " " + en + " " + st).lower()})
    return rows


def new_rows(path):
    with open(path, encoding="utf-8") as fh:
        raw = json.load(fh)
    out = []
    for t in raw:
        text = t.get("text") or t.get("plain_zh") or ""
        if not text and isinstance(t.get("plain_statement"), dict):
            text = t["plain_statement"].get("zh", "")
        out.append({"id": t.get("id"), "text": text, "g": grams(norm(text))})
    return out


def sweep(ex):
    """Pass 3: which existing tasks mention each topic.  Read the hits."""
    print("\n## 3. keyword sweep over the corpus (read these, do not dismiss them)")
    for name, pats in KEYWORDS.items():
        ids = sorted({e["id"] for e in ex
                      if any(p in e["blob"] for p in pats)})
        print("\n  %-24s %d corpus task(s)" % (name, len(ids)))
        for i in ids[:25]:
            e = next(x for x in ex if x["id"] == i)
            print("      %-56s route=%s" % (i, e["route"]))
        if len(ids) > 25:
            print("      ... +%d more" % (len(ids) - 25))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--new")
    ap.add_argument("--corpus", required=True)
    ap.add_argument("--thresh", type=float, default=0.30)
    ap.add_argument("--top", type=int, default=3)
    ap.add_argument("--sweep-only", action="store_true",
                    help="run the keyword sweep alone, no candidate batch needed")
    a = ap.parse_args()

    ex = corpus_rows(a.corpus)
    print("=" * 78)
    print("COLLISION CHECK   corpus=%d  threshold=%.2f%s"
          % (len(ex), a.thresh, "  [sweep only]" if a.sweep_only else ""))
    print("=" * 78)

    if a.sweep_only:
        sweep(ex)
        print("\nReminder: built-in sweep keywords cover additive combinatorics only "
              "and cannot detect restated conjectures. For other domains also run "
              "'desk_api.py search <term> --status all' and read the hits.")
        return 0

    if not a.new:
        ap.print_help()
        return 1
    new = new_rows(a.new)
    print("new=%d" % len(new))

    ex_ids = {r["id"] for r in ex}
    hits = [r["id"] for r in new if r["id"] in ex_ids]
    print("\n## 1. exact id collision: %d" % len(hits))
    for h in hits:
        print("  !! %s" % h)

    print("\n## 2. char 3-gram Jaccard")
    flagged, worst = [], 0.0
    for r in new:
        scored = []
        for e in ex:
            s = max([jac(r["g"], g) for g in e["g"]] or [0.0])
            if s > 0:
                scored.append((s, e))
        scored.sort(key=lambda x: -x[0])
        top = scored[:a.top]
        best = top[0][0] if top else 0.0
        worst = max(worst, best)
        print("  %-46s max=%.3f" % (r["id"], best))
        for s, e in top:
            print("        %.3f  %-56s route=%s" % (s, e["id"], e["route"]))
        if best >= a.thresh:
            flagged.append((r, top))
    print("\n### above threshold %.2f: %d   (worst overall %.3f)"
          % (a.thresh, len(flagged), worst))
    for r, top in flagged:
        print("\n  %s" % r["id"])
        print("    NEW: %s" % r["text"][:160])
        for s, e in top:
            print("    %.3f %s [%s]" % (s, e["id"], e["route"]))
            print("         %s" % (e["zh"] or e["en"] or e["stmt"])[:160])

    sweep(ex)
    print("\nReminder: pass 2 cannot detect restated conjectures, and pass-3 "
          "built-in keywords cover additive combinatorics only. For other domains "
          "also run 'desk_api.py search <term> --status all' and read the hits.")
    return 1 if (hits or flagged) else 0


if __name__ == "__main__":
    sys.exit(main())
