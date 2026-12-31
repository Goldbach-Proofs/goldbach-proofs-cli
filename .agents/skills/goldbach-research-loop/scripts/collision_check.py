# -*- coding: utf-8 -*-
"""Collision check of a candidate batch against the desk's existing task corpus.

Standard library only. The report goes to stdout or a new --out file.
Repeat --corpus to check snapshots in order. Each keeps its own task IDs,
top matches and keyword hits. Only the supplied snapshots are covered.

Three passes:
  1. exact id collision
  2. character 3-gram Jaccard similarity against the corpus and within the draft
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
  python collision_check.py --new draft.json --corpus today.json --corpus archive.json.gz
  python collision_check.py --corpus <existing.json> --sweep-only

Both inputs can be a task object, a list, a {"tasks": [...]} batch or
an ID-indexed export. Drafts may use `text` or `plain_zh`.
                Task objects may carry plain_statement.zh / .en and statement.

`--sweep-only` runs pass 3 alone: it prints which existing tasks mention each
topic, without needing a candidate batch. Use it when the question is "what
does the desk already cover" rather than "does my batch collide".

Exit 1 for an ID collision or similarity at or above the threshold, including
within the draft. Exit 0 for a clean check or a successful --sweep-only.
Malformed files and argument parsing errors exit 2 without a report.
Missing --new outside --sweep-only prints help and exits 1. A failed --out
write also exits 1 with a diagnostic. Explicit --help exits 0.
"""
import argparse
import gzip
from itertools import combinations
import json
import os
import re
import sys
import zlib

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from desk_response import emit  # noqa: E402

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
    "restricted sumset": ["restricted sumset", "受限和集", "限制和集", "a ⊕ b", "a⊕b"],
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
    return inter / float(len(a) + len(b) - inter)


def similarity_detail(first, second):
    """Return (max_score, triggering_field, max_text_score)."""
    best, field = 0.0, "text"
    text_best = 0.0
    for f1, g1 in first["fg"]:
        for f2, g2 in second["fg"]:
            score = jac(g1, g2)
            if f1 in ("zh", "en") and f2 in ("zh", "en") and score > text_best:
                text_best = score
            if score > best:
                best = score
                field = f1 if f1 == f2 else f"{f1}/{f2}"
    return best, field, text_best


def similarity(first, second):
    return similarity_detail(first, second)[0]


def _export_rows(raw):
    """Check explicit page and coverage fields without requiring them on drafts."""
    rows = raw["tasks"]
    if not isinstance(rows, list):
        raise ValueError("expected a tasks array")
    if raw.get("error") or raw.get("ok", True) is not True:
        raise ValueError("task export reports an error")
    if (raw.get("complete", True) is not True or raw.get("shortfalls", []) != []
            or raw.get("summary", False) is not False):
        raise ValueError("incomplete or summary export. Use desk_api.py tasks --status all --out FILE")
    offset = raw.get("offset", 0)
    if (type(offset) is not int or offset != 0 or raw.get("has_more", False) is not False
            or raw.get("next_offset") is not None):
        raise ValueError("incomplete task page. Use desk_api.py tasks --status all --out FILE")
    for field in ("total", "api_total", "collected", "available", "returned"):
        if field in raw and (type(raw[field]) is not int or raw[field] != len(rows)):
            raise ValueError(f"{field} must be an integer matching the number of tasks")
    return rows


def _task_rows(path):
    def unique(pairs):
        obj = {}
        for key, value in pairs:
            if key in obj:
                raise ValueError("duplicate JSON key")
            obj[key] = value
        return obj

    path_str = str(path)
    opener = gzip.open if path_str.lower().endswith(".gz") else open
    with opener(path_str, "rt", encoding="utf-8-sig") as fh:
        raw = json.load(fh, object_pairs_hook=unique)
    if isinstance(raw, dict) and "tasks" in raw:
        rows = _export_rows(raw)
    elif isinstance(raw, dict) and "id" in raw:
        rows = [raw]
    elif isinstance(raw, dict):
        if any(not isinstance(t, dict) or t.get("id") != key for key, t in raw.items()):
            raise ValueError("expected a task index keyed by ID")
        rows = list(raw.values())
    else:
        rows = raw
    if not isinstance(rows, list) or not rows:
        raise ValueError("no tasks to compare. Check coverage before continuing")
    seen = set()
    for t in rows:
        tid = t.get("id") if isinstance(t, dict) else None
        if not isinstance(tid, str) or not tid.strip() or tid in seen:
            raise ValueError("missing or repeated task ID")
        seen.add(tid)
        ps = t.get("plain_statement")
        if ps is None:
            ps = {}
        if isinstance(ps, str):
            ps = {"zh": ps}
        if not isinstance(ps, dict):
            raise ValueError("task needs text or a bilingual plain_statement")
        # Check types before fallback so e.g. statement=[] cannot silently
        # disable statement comparisons on an otherwise readable row.
        for obj, keys in ((ps, ("zh", "en")), (t, ("plain_zh", "plain_en", "text", "statement"))):
            for key in keys:
                if obj.get(key) is not None and not isinstance(obj[key], str):
                    raise ValueError(f"invalid text field {key}")
        zh = ps.get("zh") or t.get("plain_zh") or t.get("text") or ""
        en = ps.get("en") or t.get("plain_en") or ""
        stmt = t.get("statement") or ""
        if not (zh + en + stmt).strip():
            raise ValueError("task needs full text or statement. Do not compare summary rows")
        fg = [(name, grams(norm(s))) for name, s in (("zh", zh), ("en", en), ("stmt", stmt)) if s]
        yield {"id": tid, "route": t.get("route_id"), "desk": t.get("desk"),
               "zh": zh, "en": en, "stmt": stmt, "text": zh or en or stmt,
               "g": [g for _, g in fg], "fg": fg,
               "blob": (zh + " " + en + " " + stmt).lower()}


def corpus_rows(path):
    return list(_task_rows(path))


def new_rows(path):
    return list(_task_rows(path))


def sweep(ex, out=print):
    """Pass 3: which existing tasks mention each topic.  Read the hits."""
    out("\n## 3. keyword sweep over the corpus (read these, do not dismiss them)")
    for name, pats in KEYWORDS.items():
        ids = sorted({e["id"] for e in ex
                      if any(p in e["blob"] for p in pats)})
        out("\n  %-24s %d corpus task(s)" % (name, len(ids)))
        for i in ids[:25]:
            e = next(x for x in ex if x["id"] == i)
            out("      %-56s route=%s" % (i, e["route"]))
        if len(ids) > 25:
            out("      ... +%d more" % (len(ids) - 25))


def compare_corpus(ex, new, a, out):
    out("new=%d" % len(new))

    ex_ids = {r["id"] for r in ex}
    hits = [r["id"] for r in new if r["id"] in ex_ids]
    out("\n## 1. exact id collision: %d" % len(hits))
    for h in hits:
        out("  !! %s" % h)

    out("\n## 2. char 3-gram Jaccard")
    flagged, worst = [], 0.0
    for r in new:
        scored = []
        for e in ex:
            s, fld, txt_s = similarity_detail(r, e)
            if s > 0:
                scored.append((s, fld, txt_s, e))
        scored.sort(key=lambda x: -x[0])
        top = scored[:a.top]
        best = top[0][0] if top else 0.0
        worst = max(worst, best)
        out("  %-46s max=%.3f" % (r["id"], best))
        for s, fld, txt_s, e in top:
            out("        %.3f [field=%-5s text=%.3f]  %-56s route=%s" % (s, fld, txt_s, e["id"], e["route"]))
        if best >= a.thresh:
            flagged.append((r, top))
    out("\n### above threshold %.2f: %d   (worst overall %.3f)"
        % (a.thresh, len(flagged), worst))
    for r, top in flagged:
        out("\n  %s" % r["id"])
        out("    NEW: %s" % r["text"][:160])
        for s, fld, txt_s, e in top:
            out("    %.3f [field=%s, text=%.3f] %s [%s]" % (s, fld, txt_s, e["id"], e["route"]))
            snippet = e["stmt"] if fld == "stmt" and txt_s < a.thresh else (e["zh"] or e["en"] or e["stmt"])
            out("         %s" % " ".join(snippet.split())[:160])

    return bool(hits or flagged)


def compare_draft(new, threshold, out):
    out("\n## 2b. within-batch candidates for independent merge review")
    pairs = 0
    for left, right in combinations(new, 2):
        score, fld, txt_s = similarity_detail(left, right)
        if score >= threshold:
            out(f"  {left['id']} <-> {right['id']}  similarity={score:.3f} [field={fld}, text={txt_s:.3f}]")
            pairs += 1
    out(f"  {pairs} pair(s). Similarity alone does not establish redundancy.")

    return bool(pairs)


def read_input(parser, loader, path, label):
    try:
        return loader(path)
    except (OSError, EOFError, zlib.error) as exc:
        parser.error(f"{label}: cannot read input ({type(exc).__name__})")
    except ValueError as exc:
        parser.error(f"{label}: {exc}")


def main():
    ap = argparse.ArgumentParser(
        description="Compare supplied snapshots only. Verify export coverage separately.",
        epilog="Exit 0 for a clean report, --sweep-only or --help. Exit 1 for a match, "
               "missing draft or --out failure. Exit 2 for malformed input or arguments.",
    )
    ap.add_argument("--new", help="candidate batch, required unless using --sweep-only")
    ap.add_argument("--corpus", required=True, action="append", metavar="FILE",
                    help="repeat for multiple snapshots, checked separately in input order")
    ap.add_argument("--thresh", type=float, default=0.30)
    ap.add_argument("--top", type=int, default=3, help="matches per candidate per snapshot (default 3)")
    ap.add_argument("--sweep-only", action="store_true",
                    help="run the keyword sweep alone, no candidate batch needed")
    ap.add_argument("--out", help="save a new UTF-8 report file without overwriting")
    a = ap.parse_args()

    if not 0 <= a.thresh <= 1 or a.top < 1:
        ap.error("use --thresh between 0 and 1 and a positive --top")
    if not a.sweep_only and not a.new:
        ap.print_help()
        return 1
    new = [] if a.sweep_only else read_input(ap, new_rows, a.new, "Draft")
    lines = []
    out = lines.append
    count = len(a.corpus)
    review = False
    if count > 1:
        out("Only the supplied snapshots are checked. Verify historical coverage separately.")

    # Buffer text only. Keep same-ID versions in separate reports and never
    # emit a partial result if a later input is unreadable or incomplete.
    for number, path in enumerate(a.corpus, 1):
        label = f"Corpus {number} of {count}"
        ex = read_input(ap, corpus_rows, path, label)
        if count > 1:
            out("\n" + label)
        out("=" * 78)
        out("COLLISION CHECK   corpus=%d  threshold=%.2f%s"
            % (len(ex), a.thresh, "  [sweep only]" if a.sweep_only else ""))
        out("=" * 78)
        if new:
            review |= compare_corpus(ex, new, a, out)
            if count == 1:
                review |= compare_draft(new, a.thresh, out)
        sweep(ex, out=out)
        del ex

    if new and count > 1:
        review |= compare_draft(new, a.thresh, out)
    if a.sweep_only:
        out("\nReminder: built-in sweep keywords cover additive combinatorics only "
            "and cannot detect restated conjectures. For other domains also run "
            "'desk_api.py search <term> --status all' and read the hits.")
    else:
        out("\nReminder: pass 2 cannot detect restated conjectures, and pass-3 "
            "built-in keywords cover additive combinatorics only. For other domains "
            "also run 'desk_api.py search <term> --status all' and read the hits.")
    try:
        emit("\n".join(lines), a.out)
    except SystemExit:
        raise SystemExit("Cannot write --out. Choose a new file in a writable directory.") from None
    return int(review)


if __name__ == "__main__":
    from desk_response import utf8_output

    utf8_output()
    sys.exit(main())
