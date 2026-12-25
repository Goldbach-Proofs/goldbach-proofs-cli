# Statement and text rules

## Two tracks, one publication standard

Track A/B admission, global reassessment, and external discovery are defined authoritatively in [decomposition deliverables](decomposition-deliverables.md). This file governs **Lean statement syntax/safety, difficulty prefixes, bilingual card content, public sources, and honest status labelling**.

- Both tracks share the same frozen-statement, locked-Lean, bilingual, scoring, authorization and readback gates; local track/tier/`status_kind` records are not API fields unless supported by the desk contract.
- Mathematical `status_kind` is distinct from desk lifecycle (`open/proved/refuted/closed`). Public cards must state the exact remaining work and parent consumer honestly; never advertise local precision, unverified claims, or model/institution reputation as proof, and never edit a frozen statement in place.

## The `statement` field

`statement` is a Lean 4 goal string, not a theorem declaration. It is built to
be dropped into a stub and elaborated:

```lean
import Mathlib

theorem <ModuleCamel> :
  (<statement>) := by
  sorry
```

So `statement` always starts with `by` and contains `exact`. Everything after
`by` is the proof term that states the goal, which is why it reads like
`by\n  classical\n  exact ∀ n : ℕ, ...`.

Publish the string **byte-identical** to the stub that was elaborated. Extract
it from the stub file rather than retyping it, and assert equality against the
copy in your task record before publishing; a silent mismatch means the desk
checked a different statement than the one you verified.

For batch evidence, use one `-- @@ <task-id>` marker per declaration in the
format above. A single declaration may omit the marker. The release check
compares the whole goal inside the parentheses, including its line endings.
A fragment, a comment or an unwrapped goal file cannot establish this match.
On Windows, write the generated file with `Path.write_bytes(source.encode("utf-8"))`
to preserve the goal bytes. If CRLF and LF differ, keep the original evidence,
regenerate from the frozen string and recheck the affected stub.

This check uses the task's locked Lean/Mathlib toolchain. Elaborating a stub
whose proof body is `sorry` validates the goal, not its truth. It earns no proof
credit for A and does not close B. An open premise of a conditional must appear
explicitly in the proposition; do not supply it through an unproved import or
an extra axiom.

`module` is a dotted Lean module path such as
`Conjectures.Goldbach.<ModuleCamel>`, and `file` is
`"lean/" + module.replace(".", "/") + ".lean"`. The desk normalises a trailing
digit run in the module name, so read the module back after publishing instead
of assuming your string survived.

### The precedence trap

Lean 4 binds `→` at precedence 25 and `↔` at precedence 20. A statement with
both at the top level therefore parses as

```
2 ≤ b → (∃ ...) ↔ (∀ d ∈ ...)      parses as      (2 ≤ b → ∃ ...) ↔ (∀ d ∈ ...)
```

which is a different proposition, usually a false one. This produced three real
defects in a published batch of 100; two of them were refuted on the desk by
other contributors, and the third happened to stay true by accident.

Before publishing, scan every statement for a top-level `→` **and** a top-level
`↔`. If both appear, parenthesise the intended grouping and re-elaborate. In a
scan of 204 published statements, 11 had both at the top level and 3 were
genuinely wrong; the other 8 were false positives because the `→` was followed
by a `∀` binder or was only a `ℕ → ℕ` type annotation. Read each hit rather
than auto-fixing.

### Server byte limit and Lean 4 compaction traps

- **UTF-8 byte limit (`8,192` bytes):** The desk's static guard checks `len(statement.encode("utf-8")) <= 8192` (**bytes**, not Unicode character count). Multi-byte mathematical Unicode symbols (`∀`, `∃`, `→`, `↔`, `ℕ`, `≤`, `≠`) take 3 bytes each, so a 7,800-character statement can exceed 9,000 UTF-8 bytes and be rejected instantly before Lean runs. Enforce `len(statement.encode("utf-8")) <= 8000` in pre-publication checks before preview/commit.
- **Compaction spacing and layout:** When shortening binder names or formatting a long `let`-chain statement to fit under the byte limit, preserve spaces around expression operators (` → `, ` ∧ `, ` ∨ `, ` ↔ `) and keep uniform indentation across chained `let` definitions; removing spaces around `→` (e.g. `g→g`) or mixing 2-space and 4-space `let` indentation triggers Lean 4 parser/type errors. Always re-elaborate and re-verify byte identity after any compaction.

### When a statement turns out to be wrong

`statement`, `module` and `file` are frozen. A wrong statement cannot be
repaired in place. Publish a corrected task under a new id (the convention used
so far is a `-v2` or `-fixed` suffix) and close the old one with
`POST /api/v1/tasks/<old id>/close` and a `reason` that names the defect and
the replacement id.

## Difficulty

Difficulty lives in `plain_statement` only, as a prefix added by the publisher:

| tier | zh prefix | en prefix |
|---|---|---|
| `simple` | `【难度：简单】` | `[Difficulty: simple]` |
| `medium` | `【难度：中等】` | `[Difficulty: medium]` |
| `hard` | `【难度：困难】` | `[Difficulty: hard]` |
| `research` | `【难度：研究级】` | `[Difficulty: research-level]` |

The Lean `statement` never carries a difficulty marker, and the authored text
must not carry the prefix either — the publisher adds it, and a prefix in the
authored text produces a doubled prefix.

Tier criteria used so far:

- **research** — A has a complete checked proof but is a main theorem, an
  asymptotic result or needs tools Mathlib does not have; B is an admitted open
  frontier target. These are different mathematical statuses, not different
  display tiers.
- **hard** — needs a non-trivial strategy.
- **medium** — needs several strategies combined, or a rewrite of a literature
  assertion into Mathlib form.
- **simple** — definition unfolding, a finite classification, or a one-step
  identity.

## Proposed initial scores and semantic checks

Use [the five scoring bands](task-scoring-rubric.md) in addition to the four display tiers. Inspect implications whose conclusion already follows from an allowed import (including the exact form of a GRH input), and check sign and positive-cone restrictions when transferring additive statements to rings. A score or successful elaboration cannot detect these mathematical bypasses. A Q0 flag must block publication.

Keep A and B counts and score tables separate. B uses `research_open` with the
existing 60–150 band; openness alone is not a Q0 defect. Score a conditional's
actual implication proof, not the unsolved premise. A high score does not waive
the branch-advancement gate or justify a 99+1 decomposition.

## Bilingual text

Four fields per task: `plain_zh`, `plain_en`, `brief_zh`, `brief_en`.

- `plain_*` restates what the statement asserts for a reader who does not read
  Lean: spell out the inlined definitions, the `Finset.filter` shape, the index
  conventions. 150–400 characters. No proof ideas.
- `brief_*` gives the provenance and the route: which literature theorem or
  which derivation, what local computation backs it, which tools are expected,
  how the dependencies are used. 200–500 characters.
- Chinese and English need not be literal translations, but they must assert
  the same proposition.

For **both tracks**, the public card plus its accessible dependencies must tell
a non-author how to get started. Keep the exact assertion, quantifiers, range
and conditions in each `plain_*`. Put the following in each `brief_*` (or the
public route material it actually points to; the first step and exact parent
use still belong in the brief):

- **Existing inputs versus new work:** name the reusable result or route and
  say whether it is a verified proof, a conditional, a finite test, or only
  a lead. Identify the precise additional obligation; do not ask solvers to
  reprove a covered result or silently solve an unresolved dependency.
- **First step and boundaries:** give one concrete first test or proof step,
  the intended tool, and a checked failure/exception if one exists. Mark
  suggestions as untested when appropriate; do not fabricate failed shortcuts.
- **What to submit and where it goes:** state what counts as a complete
  proof/verified formalisation, an admissible counterexample, a partial
  result or a reproducible blocker, and name the parent step or branch each
  would affect. Explain the scope of negative evidence. A solver may use a
  different method; changing the frozen proposition is not a proof of it.

Private chat, unpublished inputs and internal notes cannot supply a missing
hypothesis, first step or public route. Check that the two languages agree
on the assertion, open and verified parts, dependency scope and positive and
negative criteria. Keep contribution process notes and internal review records
outside the mathematical fields; link or provide them only through supported,
authorized public locations.

For B, **both** `plain_*` and `brief_*` must explicitly say that the assertion
is open / not known to be true. Keep proof ideas out of `plain_*`. Each
`brief_*` must give the positive deliverable and its exact consequence, the
negative witness and the route it would eliminate (or why it would refute the
parent), the checked failed shortcuts and their limits, and a concrete first
test using named reusable inputs. State which conditional connects the target
to the branch consequence. Explain what remains open after a partial result;
a model counterexample is not automatically a parent counterexample.

If no shortcut has yet been refuted, say so and distinguish screened tests from
untested suggestions. Do not invent failed attempts. A longer brief is allowed
when needed for these criteria: length warnings are advisory, but source,
syntax and semantic rules remain binding. Publish the mathematical guidance in
both languages; keep operational feedback logs and private paths local.

Hard rules, each of which has already cost a rewrite:

- No quote characters anywhere in the four fields — not `"`, `'`, `“”` or
  `‘’`. The desk validates the statement string, and quotes in the text are a
  known source of trouble. Use 「」 or rephrase.
- No DOI, arXiv id, volume, issue or page number. Those live in `source`. The
  validator rejects `10.\d{4,9}/` and bare `\d{4}\.\d{4,5}`.
- No internal-process words: 本轮, 上一轮, 清单, this round, the list, the
  roster. The reader cannot see your working documents.
- No Lean syntax in the text (`Finset.filter`, `by classical exact`). Use
  mathematical language.
- No difficulty judgement in the text; the tier already says it.

Run `scripts/check_texts.py` for field structure, quote marks, listed process
phrases, identifier patterns and common Lean markers. Length warnings are
advisory. Read each field for other Lean syntax, volume/issue/page references,
difficulty judgements and semantic accuracy. A clean script run alone cannot
establish those properties.

## Sources

`source` is a URL that was actually resolved. Resolve DOIs in two steps —
OpenAlex bibliographic search, then Crossref `works/<DOI>` — and never guess a
DOI. In one round, 9 guessed DOIs produced 7 links to unrelated papers and 2
404s.

If a source cannot be resolved, say so and drop the problem rather than
inventing an identifier. A problem whose only support is an unverified citation
does not belong in the batch.

For B, a verified source supports the problem's origin, a known reduction or a
boundary result, not a claim that the target has a proof. For A based on an
independent complete paper proof, describe that provenance honestly and provide
an authorized fixed public source before publication. A bibliographic match
alone does not verify a theorem's hypotheses or its use here.

## Honest labelling

`brief_*` has to tell the truth about the status of the assertion. Three
categories, and the text must make clear which one applies:

1. **Track A: provable with available tools.** Give the complete checked proof
   route and the inputs actually needed. Do not imply that a paper proof or a
   goal stub is already an accepted Lean proof.
2. **Track A: known theorem with missing formal machinery.** Identify the
   checked literature proof or independently reviewed complete paper proof and
   name the missing tools. Do not call an original derivation a published
   theorem or present a major formalisation as a routine lemma. A conditional
   states all premises and reports only the implication established.
3. **Track B: not known to be true.** Use all three markers
   `role: target`, `tier: research`, `status_kind: open_conjecture`. State the
   reduced scope, verified inputs and bounded tests, positive and negative
   acceptance criteria, failed shortcuts and an entry point. Link the exact
   consequence through a checked conditional; being relevant to, or implying,
   the parent is not by itself evidence of a useful decomposition.

Never state an unproven claim as a pending routine lemma. A contributor who
picks the task up and finds it equivalent to an open problem will say so in
public.

These mathematical-status categories are separate from the evidence-confidence
labels in [review guide §4.5](difficulty-and-review-guide.md).
A finite test may be fully reproduced while its conjecture remains open.
Likewise, timeout or no counterexample found does not determine truth.

At readback, check the role, open wording, both languages, frozen statement hash
and `points_base` against the reviewed version. Also check that a user can
still find the public first step and the exact reusable inputs after readback.
Attach next-wave criteria for
proved / refuted / stuck outcomes to each frontier target and its receipt, as
specified in the deliverables. Reuse the actual community result only after
checking its precise scope and acceptance stage. Changed propositions require
a new task id and the authorized correction/closure flow, never an in-place
edit of frozen fields.

## Scope

Exclude problems whose conclusion is mainly about a parsing or tooling
artefact. Keep the batch inside the route's declared scope and away from routes
that already cover the ground.

Always derive the exclusion list fresh from the live desk
(`scripts/desk_api.py routes`, `scripts/desk_api.py catalogue`, and domain
keyword sweeps via `scripts/desk_api.py search`) rather than copying an older
batch's topic exclusions.
