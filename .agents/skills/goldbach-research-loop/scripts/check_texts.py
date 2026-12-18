# -*- coding: utf-8 -*-
"""Validate the bilingual text blocks of a batch before publishing.

Standard library only, and write-free: the report goes to stdout and nothing
is created on disk.  Redirect stdout into a file under your own working
directory if you want to keep it.

The rules encoded here are the ones a published batch actually has to satisfy;
they are explained in references/statement-and-text-rules.md.  Breaking any
hard rule means the text must be rewritten, because the desk validates the
statement string and the texts are read by people who cannot see your notes.

Usage:
  python check_texts.py --tasks <tasks.json> --texts <texts.py>
  python check_texts.py --tasks <tasks.json> --texts-json <texts.json>

`tasks.json` is a list of objects with at least an `id` field.  `texts.py`
defines a module-level dict TEXTS keyed by task id; `texts.json` is the same
mapping as JSON.

Exit code 0 when there are no hard problems, 1 otherwise.
"""
import argparse
import importlib.util
import json
import re
import sys

FIELDS = ("plain_zh", "plain_en", "brief_zh", "brief_en")

QUOTES = "\"'\u201c\u201d\u2018\u2019"
BAD_TOKENS = ["本轮", "上一轮", "清单", "this round", "the list", "the tier list",
              "the task list", "the roster"]
LABEL_RE = re.compile(r"(?<![A-Za-z])(?:doi|arxiv)(?![A-Za-z])", re.IGNORECASE)
LEAN_RE = re.compile(r"(?:\bFinset\.filter\b|\bby\s+classical\s+exact\b)")
IDENT_RE = re.compile(r"(10\.\d{4,9}/|\b\d{4}\.\d{4,5}\b)")
PREFIX_RE = re.compile(r"^\s*(【难度：|\[Difficulty:)")

# Soft guidance only: the desk does not reject on length, but text outside
# these ranges usually means the wrong content ended up in the wrong field.
LEN = {"plain_zh": (150, 400), "plain_en": (150, 400),
       "brief_zh": (200, 500), "brief_en": (200, 500)}


TIERS = {"simple": ("简单", "simple"), "medium": ("中等", "medium"),
         "hard": ("困难", "hard"), "research": ("研究级", "research-level")}
MAX_STATEMENT_BYTES = 8000


def check_statement(statement):
    if not isinstance(statement, str) or not statement.strip():
        raise ValueError("missing Lean statement")
    size = len(statement.encode("utf-8"))
    if size > MAX_STATEMENT_BYTES:
        raise ValueError(f"statement is {size} UTF-8 bytes (limit {MAX_STATEMENT_BYTES})")


def prefixes(tier):
    if tier not in TIERS:
        raise ValueError("unknown difficulty tier")
    zh, en = TIERS[tier]
    return {"zh": f"【难度：{zh}】", "en": f"[Difficulty: {en}] "}


def extract_texts(task, *, published=False):
    """Return the four author fields and any matched pair of difficulty labels."""
    values = {}
    for key, short in (("plain_statement", "plain"), ("brief", "brief")):
        block = task.get(key)
        if (not isinstance(block, dict) or set(block) != {"zh", "en"}
                or not all(isinstance(v, str) for v in block.values())):
            raise ValueError(f"expected exactly zh and en for {key}")
        values.update({short + "_" + lang: v for lang, v in block.items()})
    for tier in TIERS:
        labels = prefixes(tier)
        if all(values["plain_" + k].startswith(v) for k, v in labels.items()):
            if task.get("tier", tier) != tier:
                raise ValueError("difficulty mismatch")
            for k, v in labels.items():
                values["plain_" + k] = values["plain_" + k][len(v):]
            return values, tier
    if published or any(PREFIX_RE.match(s) for s in values.values()):
        raise ValueError("missing or inconsistent difficulty prefixes")
    return values, None


def inspect_texts(v):
    probs, soft = [], []
    if sorted(v) != sorted(FIELDS):
        probs.append("field set is %s, expected %s" % (sorted(v), sorted(FIELDS)))
    for f in FIELDS:
        s = v.get(f)
        if not isinstance(s, str) or not s.strip():
            probs.append("%s is not a non-empty string" % f)
            continue
        if any(c in s for c in QUOTES):
            probs.append("%s contains a quote character" % f)
        if PREFIX_RE.match(s):
            probs.append("%s carries a difficulty prefix (the publisher adds it)" % f)
        low = s.lower()
        for tok in BAD_TOKENS:
            if tok in low:
                probs.append("%s contains the banned token %r" % (f, tok))
        if LEAN_RE.search(s):
            probs.append("%s contains Lean syntax" % f)
        if IDENT_RE.search(s) or LABEL_RE.search(s):
            probs.append("%s contains a literature identifier (DOI / arXiv id)" % f)
        lo, hi = LEN[f]
        if not (lo <= len(s) <= hi):
            soft.append("%s length %d outside %d..%d" % (f, len(s), lo, hi))
    return probs, soft


def load_texts(path):
    if path.endswith(".json"):
        with open(path, encoding="utf-8-sig") as fh:
            return json.load(fh)
    spec = importlib.util.spec_from_file_location("_texts", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.TEXTS


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--tasks", required=True)
    ap.add_argument("--texts")
    ap.add_argument("--texts-json")
    a = ap.parse_args()

    src = a.texts or a.texts_json
    if not src:
        ap.print_help()
        return 1

    with open(a.tasks, encoding="utf-8-sig") as fh:
        tasks = json.load(fh)
    if isinstance(tasks, dict):
        tasks = tasks.get("tasks", [tasks])
    if not isinstance(tasks, list) or not tasks or any(
            not isinstance(t, dict) or not isinstance(t.get("id"), str) or not t["id"].strip() for t in tasks):
        print("[HARD] expected a nonempty task list with IDs")
        return 1
    ids = [t["id"] for t in tasks]
    task_map = {t["id"]: t for t in tasks}
    texts = load_texts(src)
    if len(task_map) != len(ids) or not isinstance(texts, dict):
        print("[HARD] duplicate task ID or invalid text mapping")
        return 1

    hard = 0
    missing = [i for i in ids if i not in texts]
    extra = [i for i in texts if i not in task_map]
    if missing:
        hard += 1
        print("[MISSING] %d task id(s) have no text: %s" % (len(missing), missing[:10]))
    if extra:
        hard += 1
        print("[EXTRA] %d text key(s) are not task ids: %s" % (len(extra), extra[:10]))

    for f in FIELDS:
        ls = [len(v[f]) for v in texts.values()
              if isinstance(v, dict) and isinstance(v.get(f), str)]
        if ls:
            print("  %-9s len %d..%d over %d entries" % (f, min(ls), max(ls), len(ls)))

    for tid in ids:
        if tid not in texts:
            continue
        v = texts[tid]
        if not isinstance(v, dict):
            print("[HARD] %s: expected an object with four text fields" % tid)
            hard += 1
            continue
        probs, soft = inspect_texts(v)
        task = task_map[tid]
        try:
            if "statement" in task:
                check_statement(task["statement"])
            if "plain_statement" in task or "brief" in task:
                actual, _ = extract_texts(task)
                if actual != v:
                    probs.append("actual task text differs from checked author text")
        except ValueError as exc:
            probs.append(str(exc))
        if probs:
            hard += 1
            print("[HARD] %s: %s" % (tid, "; ".join(probs)))
        if soft:
            print("[soft] %s: %s" % (tid, "; ".join(soft)))

    print("--- tasks %d, texts %d, hard problems %d" % (len(ids), len(texts), hard))
    return 1 if hard else 0


if __name__ == "__main__":
    sys.exit(main())
