# Competitive Landscape: Comprehension-Debt-Aware Verification Harnesses for AI Coding Agents

*Compiled 26 November 2026. Evidence gathered from PyPI and npm registry metadata (dist-tags, publish timestamps, tarball contents), crates.io, GitHub READMEs and SPEC files, and arXiv abstracts. Every row below was checked against the actual published artifact — registry entry, README, or package tarball — not against a blog summary.*

## Headline finding

**No tool performs comprehension-load estimation on an evidence bundle.** The stop-and-report clause was not triggered. The nearest analogue anywhere is a per-file complexity clamp (`depthNeed`, 1–3) inside a repository-level debt scorer that has no evidence bundle at all. Three tools bound evidence for review; one of them (`comprehende`) even prints a size guess — but it sizes for an agent's tool-result budget, not a human's working memory, and none of them route reviewer attention by failure mode.

## Comparison table

| Tool | Category | What it verifies | Artifact produced | Bounds evidence? | Routes attention? | Primary constraint |
|---|---|---|---|---|---|---|
| **cdebt** 1.1.0rc12 (PyPI, pre-release, Oct 2026) | Comprehension-specific | Whether a *human* can answer questions about attributed AI code — sandboxed execution grading of quiz answers | Quiz result + git note bound to code hash + PR comment | No | No (gate is advisory; `--enforce` only fails a build) | Comprehension — but explicitly unvalidated |
| **CodeVoight** 0.1.0 (single release, 2026-10-11) | Comprehension-specific | Human comprehension of one staged diff via deterministic AST-derived quiz | HMAC-SHA256 capability token bound to SHA-256 of staged diff; SQLite state | No | No | Gating a commit on comprehension |
| **agent-comprehension-debt** 0.1.0 (`@siliconvalleyglobal`, 2026-08-31, never updated) | Comprehension-specific (repo scoring) | AI-authorship share × recency-decayed human engagement, per file, via `git blame --line-porcelain` | Repo `coverage`/`rankScore` report (JSON/CSV), `.agent-comprehension-debt/` | No | No | Ranking repo comprehension risk |
| **comprehende** 0.14.0 (npm, active Nov 2026) | Evidence bundling for review | That every review hunk cites live git, every hunk is grouped, every citation names a source; schema validity | Grouped review file + local web UI + `digest` (batch count, size guess, per-file hunks/symbols) | **Yes** — batches "fit one agent tool result"; explicit size guess | No | Agent context budget, not human working memory |
| **fathohm** 1.6.3 (npm, Sep 2026) | Comprehension scoring (git-only) | Byte share of code with no human-authored commit in a 180-day window | Card: per-directory bars, trend, next file to cross into debt; explicit range estimate for comprehension | No | No | Offline, git-only; declares "git alone cannot measure it" |
| **runrail** | Full harness | Workspace policy, path bounds, protected files, budgets, verification results | Content-free evidence (steps, digests, verification results) kept separate from transcripts | **Yes** — caps command output and run time; hard token/spend/tool-call/time budgets | No | Agent-side budget and containment |
| **veridict** 0.3.0 (stale since Jun 2026) | Agent self-report verifier | Agent claims vs ground truth: git history, files, real exit codes, HTTP endpoints, open ports | ACCEPT / REJECT / ESCALATE verdict | No | Partially — ESCALATE is an explicit abstention routed to a human | Correctness; deterministic, no LLM |
| **linejudge** | Agent self-report verifier | Independent re-execution of the goal; agent's own opinion never consulted | `verdict.json`, `run_cost.json`, append-only `ledger.jsonl`, sample `PROOF.md` | No | No | Reviewer independence |
| **Second Source** | Agent self-report verifier | Claims vs evidence from the systems acted on, re-checked on an interval | YAML + CEL checks, verdict report, `replay` for reproducibility | No | No — "never blocks a merge; a wrong verdict costs a reader's attention" | Replayability |
| **shallnot** | Test-execution gate | That no requirement lacks a passing test before the agent says "done" | Exit code 2 = no verdict; results file | No | No | Spec-to-test traceability |
| **Apex verify** | Test-execution gate | Checks the tests are missing, written by a *different* model, proven able to fail | One verdict comment kept current + required GitHub check | No | No | Adversarial check generation |
| **Proof Loop** 0.3 | Evidence / proof harness | Acceptance criteria frozen before build; fresh verifier grades each AC | `verdict.json` with `overall: PASS` and PASS/FAIL/UNKNOWN per AC, under `.agent/tasks/<ID>/` | No | Partially — per-AC status surfaces where attention is needed | AC traceability; deliberately not per-commit |
| **SE Harness / Verity Plane** 0.23.0 | Evidence / proof harness | Records linking intent → requirements → design → code → evidence | Engineering records stored in the repo; virtual-twin artifact graph | No | No | Traceability ("delegate the work, keep the authority") |
| **Luciazero** 3.1.0 | Evidence / proof harness | Artifact integrity: receiver supplies expected route/HEAD/manifest digest; nonce bound across sessions | Validated artifact; relay never executes artifact commands | No | No | Forgery resistance |
| **manifest-dev** | Full harness | Manifest Outcome/Deliverables/Acceptance Criteria/Global Invariants; progress and evidence waits | Manifest + status page listing what needs a human | No | Partially — each wait names recommendation, evidence, risk, next step | Human decision points |
| **Change Loop** | Full harness | Investigate → Change → Build → Prove → Land | Stage artifacts, assurance waivers | No | Partially — risk-tiered routing | Process discipline |
| **Nomos** | Execution substrate | Structural invariants, `<5ms`, zero LLM tokens | Invariant results + "AI Hangover Score" | No | No | Determinism and cost |
| **caddis** | Full harness (Claude Code plugin) | Cross-review by a different-vendor model | Review output | No | No | Model diversity |
| **tokenjuice** 0.11.2 | Adjacent (output compaction) | Nothing — compacts agent output before it reaches context | Compacted output | Yes, for agent context | No | Token cost |
| **agentboard** | Not a verification gate | Kanban/PM board (npm) or visualisation (PyPI) — neither verifies anything | Board state | No | No | Project tracking |
| **hrevn-workflow** | Evidence harness — **abandoned** | Preserved "as an open-source developer experiment… not a current HREVN product" | — | No | No | — |
| **trio-handoff** | Handoff tool — **feature-frozen** | Author stopped using the trio workflow Oct 2026 | — | No | No | — |
| **bazinga** | Full harness | Parallel AI dev teams | — | No | No | Throughput, not verification |

### Named in the brief but not found as verification tools

`Tycho` (a game framework), `Tracekit` (stack-trace tooling), `driver-os`, `sg-harness`, `blyte`, `ReviewDebt`, `hdariodev` — absent from PyPI, npm, and crates.io, or present as unrelated packages. `agentboard` exists twice, neither a gate. `second-source` returns 404 on npm.

## Synthesis

No tool combines bounded evidence, comprehension-load estimation, and failure-mode routing. The three capabilities exist, but in separate products that do not talk to each other.

**Bounded evidence** is real in three places. `runrail` is the strongest: content-free evidence (steps, digests, verification results) with command-output caps and hard budgets for tokens, spend, tool calls, and wall-clock time. `comprehende` bounds review work into batches with a printed size guess and validates that every hunk cites live git. `tokenjuice` compacts output for context. But `runrail`'s budgets are agent-side — they stop the agent spending too much, not the reviewer reading too much. `comprehende`'s unit is "fits one agent tool result," an LLM context window, not human working memory; a batch sized for a 200k-token window is not a batch a person can hold.

**Comprehension measurement** exists, but never on an evidence bundle. `cdebt` is the only tool that tests whether a human actually understood AI-written code — sandboxed execution grading of quiz answers, bound to a code hash by git note. Its own README says the score is unvalidated, the quizzes have not been run, most clearing will be non-verified attestation, the gate is advisory by default, Windows is unsupported for anything that executes code, and a determined person can forge a local record. `CodeVoight` gates a commit on a 100% quiz score with an HMAC token, but only for one staged diff, with no bundle and no routing. `agent-comprehension-debt` has the only explicit complexity-scaling term found anywhere — `depthNeed = clamp(1 + weight × max(0, log2(lineCount / baselineLines)), 1, 3)` — which divides engagement and so penalises large files. It scales per file, by line count, inside a repo-level score. It is not a load estimate on a review artifact, and it shipped once, in August 2026, with no repository field and a homepage pointing at a trade-finance company.

**Failure-mode routing** exists only as coarse status, never as a routing mechanism. `veridict` escalates when it cannot decide. `Proof Loop` marks each acceptance criterion PASS/FAIL/UNKNOWN. `manifest-dev` names recommendation, evidence, risk, and next step on each wait. None of them says *which kind of failure* should pull a human's eyes, and none reorders or filters the bundle by failure class.

The closest single tool depends on which half of the claim you weight. On the estimator side it is **`agent-comprehension-debt`**: it is the only product with a complexity term that damps a score, and it is honest that its classifier is only as good as the attribution trailers it reads. What it lacks is everything else — no evidence bundle, no per-change scope, no reviewer-load threshold, no attention routing, and no maintenance after a single v0.1.0 publish. On the evidence side it is **`comprehende`**: it bounds review work, prints a size guess, and validates citation integrity against live git. What it lacks is the sizing unit (agent context, not human memory), any notion of comprehension, and any routing. Neither knows the other exists, and neither has a concept of a bundle that is *too large for a person*.

The white space is therefore narrower and more specific than "a verification harness." It is the estimator: a function from bundle shape (files touched, hunks, check count, capture bytes, failure classes present) to a predicted reviewer load, with a threshold that changes the bundle's default rendering — summarise harder, split, or escalate. Nothing found attempts it.

## Five search queries to run next

1. `"working memory" OR "cognitive load" "code review" measurement instrument empirical study` — is there any validated instrument for reviewer load, or does the field still only have comment-volume proxies?
2. `"reviewer load" OR "review capacity" site:arxiv.org 2025..2026 code review LLM` — recent HCI/SE work on review capacity under AI-generated volume.
3. `"evidence bundle" OR "proof artifact" "token budget" reviewer github` — does anyone size a review artifact by a token or attention budget rather than by file?
4. `"diff summarization" "attention routing" OR "triage" code review tool` — products that reorder or filter review surface by risk class rather than size (CodeRabbit, Graphite, What The Diff, Sourcery).
5. `"comprehension debt" OR "understanding debt" metric OR estimator tool 2026` — whether anyone has published a *scoring function* for comprehension debt rather than a narrative definition.
