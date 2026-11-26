# Comprehension-Load Estimator on Evidence Bundles: Landscape and Prior Art

*Compiled 26 November 2026. Sources: arXiv abstracts and full texts, npm/PyPI registry metadata (dist-tags, publish dates), GitHub READMEs, and conference papers. Every row was checked against the published artifact or the paper itself, not a blog summary.*

## The artifact under test

A function `f(bundle shape) -> predicted reviewer load`, where bundle shape = (files touched, hunks, check count, capture bytes, failure classes present). A threshold on the output changes the bundle's default rendering: summarise harder, split into sub-bundles, or escalate to a human. It is **not** a PR scorer and **not** a quiz gate — it sizes the evidence artifact itself for human working memory.

## Headline finding

**No tool and no paper defines a function from evidence-bundle shape to predicted reviewer load with a threshold that changes rendering.** The stop-and-report clause was not triggered. The two halves of the claim exist separately and never meet: ReviewDebt is the most developed review-burden scoring function, but it scores PR metadata, not an evidence bundle, and its bands route author obligations rather than reviewer rendering. comprehende bounds evidence most aggressively for review, but its bounding unit is the agent's context window, not human working memory. The academic work measures the right phenomenon (attention dilution by change shape) but stops at proposing prioritisation without implementing it.

## Comparison table

| Tool / Paper | Category | Verifies | Artifact | Bounds evidence (unit)? | Routes by risk or failure? | Primary constraint |
|---|---|---|---|---|---|---|
| **ReviewDebt** (Sachin Gupta, eBay; AI Engineer 2026) | Review-burden scoring | Nothing — predicts review burden from PR metadata | Deterministic 0–100 score, 4 bands, zero-noise output below 50 | **No** — scores PR metadata (diff size, coupling, test-evidence gap, ownership spread, AI-authorship, rationale gap), not evidence volume | **Partially** — bands gate the review stage (e.g. 50–74 requires author evidence before senior review; 75+ split/add context); routes author obligations, not rendering | Comprehension / review triage |
| **arXiv 2610.11179** — reviewability debt | Construct / framework | Whether a change is reviewable at intake | Intake conditions: bounded scope, rationale, validation, ownership | **No** — qualitative conditions, no size unit | **No** | Auditability |
| **arXiv 2609.22610** — "Does Order Matter?" | Empirical study | How file position in a change affects review attention | Attention-dilution curve over 330,343 PRs / 756,814 file instances / 182 projects; proposes risk-aware prioritisation | **No** — measures the effect, defines no bundle metric | **No** — proposes prioritisation, does not implement routing | Review efficacy |
| **arXiv 2609.04207** — "Breaking the Alphabet" | Survey (n=1,355) | Developer experience of review under AI volume | Survey findings: 57.6% report context switching/fatigue; 63.9% fear missed bugs; 66% want dependency-aware grouping | **No** | **No** — expresses desire for grouping, defines no mechanism | Comprehension (human side) |
| **arXiv 2606.17099** — Software Delegation Contracts | Contract / evidence-bundle study | Whether an evidence-bundle condition improves reviewability | Rubric scores 1–5 (evidence sufficiency, ambiguity, reviewer confidence); evidence condition improved reviewability +0.83/5; **review time not measured** | **Partially** — the bundle is the artifact under test, but no byte/line unit is defined | **No** | Auditability / comprehension |
| **Google — Modern Code Review** (Sadowski et al., ICSE-SEIP 2018) | Empirical study | Reviewer behaviour at scale | Comment-volume curve: comments per change peak ~12.5 at ~1,250 lines, then decline (attributed to generated code/deletions, not measured attention) | **No** | **No** | Review efficacy |
| **comprehende** 0.14.0 (npm, active Nov 2026) | Evidence bundling for review | Every review hunk cites live git, is grouped, names a source; schema validity | Grouped review file + web UI + `digest` (batch count, size guess, per-file hunks/symbols) | **Yes** — batches "fit one agent tool result"; prints a size guess; unit = **agent context window** | **No** | Agent context budget |
| **runrail** | Full harness | Workspace policy, path bounds, protected files, budgets, verification results | Content-free evidence (steps, digests, verification results) kept apart from transcripts | **Yes** — caps command output and run time; hard token/spend/tool-call/time budgets; unit = **agent-side budget** | **No** | Cost / containment |
| **agent-comprehension-debt** 0.1.0 (`@siliconvalleyglobal`, 2026-08-31) | Repo comprehension scoring | AI-authorship share × recency-decayed human engagement, per file | Repo `coverage`/`rankScore` (JSON/CSV) | **No** — `depthNeed = clamp(1 + weight × max(0, log2(lineCount/baselineLines)), 1, 3)` scales a repo score per file; not a load estimate | **No** | Comprehension ranking |
| **cdebt** 1.1.0rc12 (PyPI, pre-release, Oct 2026) | Comprehension gate | Whether a human can answer questions about attributed AI code (sandboxed quiz grading) | Quiz result + git note bound to code hash + PR comment | **No** | **No** — advisory by default; `--enforce` only fails a build | Comprehension (explicitly unvalidated) |
| **CodeVoight** 0.1.0 (npm, 2026-10-11) | Comprehension gate | Human comprehension of one staged diff via AST-derived quiz | HMAC-SHA256 token bound to SHA-256 of staged diff | **No** | **No** | Gating a commit on comprehension |
| **fathohm** 1.6.3 (npm, Sep 2026) | Comprehension scoring (git-only) | Byte share of code with no human-authored commit in 180 days | Card: per-directory bars, trend, next file to cross into debt | **No** | **No** | Offline, git-only |
| **veridict** 0.3.0 (stale since Jun 2026) | Agent self-report verifier | Agent claims vs ground truth (git, files, exit codes, endpoints, ports) | ACCEPT / REJECT / ESCALATE verdict | **No** | **Partially** — ESCALATE is explicit abstention routed to a human | Correctness |
| **Proof Loop** 0.3 | Evidence / proof harness | Acceptance criteria frozen before build; fresh verifier grades each | `verdict.json` with PASS/FAIL/UNKNOWN per AC | **No** | **Partially** — per-AC status surfaces where attention is needed | AC traceability |
| **tokenjuice** 0.11.2 | Adjacent (output compaction) | Nothing — compacts agent output before it reaches context | Compacted output | **Yes** — for **agent context** | **No** | Token cost |

## Synthesis

The gap is real, and it is narrow. Three capabilities exist — bounded evidence, review-burden estimation, and failure-mode routing — but no single tool or paper combines them, and the two closest candidates sit on opposite sides of the bundle boundary.

**Closest on the estimator side is ReviewDebt.** It is the only artifact found with a real scoring function for review burden: deterministic, 0–100, five signal families, four bands, calibrated over the last 200 merged PRs and validated on 524 PRs across three repos. Its discipline is notable — zero-noise output below 50, and AI-authorship indicators contribute only ~5 of 60 points (8%) in a typical high-burden PR; all four high-burden PRs in the validation set were structural (migrations, rewrites), not AI-flavoured. But it scores PR *metadata*, not an evidence bundle. It has no concept of capture bytes, check counts, or failure classes, and its bands route author obligations (produce evidence, split) rather than reviewer rendering.

**Closest on the evidence side is comprehende.** It bounds review work into batches, prints an explicit size guess, and validates that every hunk cites live git — the most aggressive human-facing bounding found. Its unit, though, is "fits one agent tool result," an LLM context window. A batch sized for a 200k-token window is not a batch a person can hold. runrail is stronger on hard budgets, but they are agent-side: they stop the agent spending, not the reviewer reading.

**On the academic side**, arXiv 2609.22610 is the nearest prior art: it measures attention dilution by file position (each added file cuts the odds of any comment ~8.7%; latent-bug rate rises 56.7% → 61.5%), the exact phenomenon a bundle-shape estimator would model. It stops at proposing prioritisation. arXiv 2609.04207 supplies the human-side demand (57.6% report fatigue; 66% want dependency-aware grouping) without a mechanism. Neither implements a threshold that changes rendering.

What every candidate lacks is the specific object: a bundle-shape vector mapped to predicted load, with the output wired to a rendering decision.

## Five search queries to run next

1. `"working memory" OR "cognitive load" "code review" measurement instrument empirical study` — is there any validated instrument for reviewer load, or does the field still only have comment-volume proxies?
2. `"reviewer load" OR "review capacity" site:arxiv.org 2025..2026 code review LLM` — recent HCI/SE work on review capacity under AI-generated volume.
3. `"evidence bundle" OR "proof artifact" "token budget" reviewer github` — does anyone size a review artifact by a token or attention budget rather than by file?
4. `"diff summarization" "attention routing" OR "triage" code review tool` — products that reorder or filter review surface by risk class rather than size (CodeRabbit, Graphite, What The Diff, Sourcery).
5. `"comprehension debt" OR "understanding debt" metric OR estimator tool 2026` — whether anyone has published a *scoring function* for comprehension debt rather than a narrative definition.

## Kill criteria

The gap is already filled if you find any artifact meeting all four conditions at once: (1) it takes an *evidence bundle* — not a PR, not a diff, not a repo — as input; (2) it computes a quantitative load estimate from bundle shape (files, hunks, check count, capture bytes, or failure classes), not from diff line count alone; (3) it applies a threshold that *changes the bundle's default rendering* — summarise harder, split, or escalate — rather than only labelling or scoring it; and (4) it is either implemented and maintained (a live registry package or shipped product) or empirically validated in a paper with a measured reviewer-load outcome. Finding a scorer that only labels (fails 3), a bundler that sizes for agent context (fails 1/2), or a paper that proposes prioritisation without rendering (fails 3) does not kill the gap — it is the prior art this report already catalogues. Only a tool that closes the loop from bundle shape to a rendering decision would.

## Sources

- ReviewDebt — Sachin Gupta (eBay), AI Engineer 2026 talk; five-signal 0–100 framework, four bands, calibration over last 200 merged PRs, validation on 524 PRs / 3 repos.
- [arxiv.org/abs/2610.11179](https://arxiv.org/abs/2610.11179) — reviewability debt; bounded scope, rationale, validation, ownership as intake conditions.
- [arxiv.org/abs/2609.22610](https://arxiv.org/abs/2609.22610) — "Does Order Matter?"; 330,343 PRs, 756,814 file instances, 182 projects; ~8.7% drop in comment odds per added file; latent-bug rate 56.7% → 61.5%; ~10 files lowest risk.
- [arxiv.org/abs/2609.04207](https://arxiv.org/abs/2609.04207) — "Breaking the Alphabet"; survey n=1,355; 57.6% context switching/fatigue, 63.9% fear missed bugs, 66% want dependency-aware grouping.
- [arxiv.org/abs/2606.17099](https://arxiv.org/abs/2606.17099) — Software Delegation Contracts; evidence-bundle condition improved reviewability +0.83/5; rubric 1–5; review time not measured.
- [sback.it/publications/icse2018seip.pdf](https://www.sback.it/publications/icse2018seip.pdf) — Google Modern Code Review (ICSE-SEIP 2018); comments per change peak ~12.5 at ~1,250 lines.
- **comprehende** 0.14.0 — npm registry; grouped review, digest with size guess, live-git citation validation.
- **runrail** — full harness; content-free evidence, command-output caps, hard agent-side budgets.
- **agent-comprehension-debt** 0.1.0 — npm `@siliconvalleyglobal`, published 2026-08-31, never updated; `depthNeed` per-file line-count clamp (1–3).
- **cdebt** 1.1.0rc12 — PyPI pre-release, Oct 2026; sandboxed quiz grading; README states score unvalidated.
- **CodeVoight** 0.1.0 — npm, single release 2026-10-11; HMAC token bound to staged-diff hash.
- **fathohm** 1.6.3 — npm, Sep 2026; byte share without human commit in 180 days.
- **veridict** 0.3.0 — stale since Jun 2026; ACCEPT/REJECT/ESCALATE.
- **Proof Loop** 0.3 — `verdict.json` with PASS/FAIL/UNKNOWN per acceptance criterion.
- **tokenjuice** 0.11.2 — output compaction for agent context.
