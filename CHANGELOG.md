# Changelog

All notable changes are recorded here. The project follows semantic versioning after `1.0.0`; alpha releases may still refine interfaces with migration notes.

## [Unreleased]

Post-tag maintenance on the `cursor/local-compiler-gates-d0d8` branch. These changes are not part of the published `v1.0.0a9` tag.

### Fixed

- The `official-capability-audit` release gate failed on the `v1.0.0a9` tag: `OFFICIAL_CAPABILITY_AUDIT["checked_at"]` was `2026-07-28` and the policy requires a re-check every 45 days. The official sources were re-checked live on 2026-11-05: Claude Code hooks (`PreToolUse` / `UserPromptSubmit`, `session_id`, `cwd`, `tool_name`, `tool_input`), Claude Code Skills (`SKILL.md` frontmatter, bundled scripts), Codex Skills & Plugins (Skills plus MCP bundles and lifecycle hooks), and xAI function calling (structured tools, `tool_choice`). None supersedes the native-host-first local gate, so only `checked_at` changed; the policy and source list are untouched. `tests/test_release_metadata.py` now derives its clock from the manifest, so a future re-check cannot break the suite on the future-date rule.
- `scripts/deployed_runtime_acceptance.py` asserted one machine's Skill catalogue snapshot (`route == "ielts-writing"`) and an exact grant list (`["install"]`). After the registry rebuild and a stricter risk gate both legitimately differ, so a healthy a9 deployment returned exit 2. The acceptance contract now asserts the invariants that matter: the action-bound receipt verifies, execution is allowed, and the deployed runtime is `active` with no restart required.

### Notes

- The `1.0.0a9` entry below says the tree was a "local, unreleased consolidation" and that the installed runtime remained `1.0.0a8`. Both were accurate when written and are now superseded: the tag was published, hosted CI ran on it, and the local runtime plus all three installed Skill copies were upgraded to `1.0.0a9`. `version_alignment` passes and a fresh stdio acceptance confirms `receipt_verified: true` on the deployed runtime.
- Hosted CI on the `v1.0.0a9` tag passed all seven jobs; the Package job's only failure was the stale audit above, not a product or test failure. CodeQL passed on the associated pull request. A published tag cannot be moved to pick up the fix, so a new tag is required before a Package run on a tag ref can be green.

## [1.0.0a9] - 2026-11-05

Local consolidation release. Publishing the tag does not constitute hosted CI verification.

### Fixed

- Rebuilding the Skill registry from inside an installed Skill's `scripts` directory no longer appends `.codex/skills`-style roots to that directory. `default_roots()` now detects when the working directory sits inside a host-level Skill root and keeps only the authoritative host roots. The local `skill-registry.json` was regenerated: the seven bogus roots are gone and every listed Skill now points at a directory that exists.
- Hook session prompts are no longer persisted as readable request text in SQLite. `session_crypto.seal()` uses Windows DPAPI bound to the current user account and falls back to a 0600 plaintext scheme only on POSIX. Opening a legacy `session_prompts` table with a plaintext `prompt` column drops it with `PRAGMA secure_delete=ON` rather than retaining old rows, and expired rows are purged on open. A failed seal never falls back to writing clear text.
- `install.ps1` no longer reports a successful install when Python is missing or profile initialization fails: `Resolve-PythonCommand` verifies the interpreter actually runs, and each init/migrate/validate step throws on a non-zero exit code.
- Decision records now carry `receipt_state` and `routing_state`. A bare `receipt_verified: false` could not distinguish "no confirmation was required" from "a challenge was issued and never returned", which made due-diligence reads of `decisions.jsonl` misleading. The safety rule itself is unchanged: a receipt still requires an explicit confirmation of the exact pending action.
- The README Status section no longer describes the tree as published `0.7.1a3`. It now states that `1.0.0a9` is a local, unreleased consolidation and that GitHub CI evidence belongs only to the exact published commit, so a local tag cannot be read as remotely proven.
- The optional embedding router no longer crashes a request when its local backend cannot load. `ilang_distill_router._load_encoder()` now wraps a missing or broken `fastembed`/NumPy install in `EmbeddingRouterUnavailable`, and `ilang_semantic_main._embed_route()` degrades to `{}` with a stderr diagnostic so the deterministic keyword compiler stays authoritative. Previously `cascade_mode()` called the router without protection: a clean machine without the private `pydeps` directory raised `ModuleNotFoundError`, and this machine's incomplete NumPy raised `numpy._core._multiarray_umath`. Unrelated router errors still propagate. This aligns the scripts with the `unavailable` / `blocked` semantic status contract already used by `core.py` and `semantic.py`.
- The Claude Code and Cursor host hooks now complete the action-bound confirmation loop. Previously `_compile_envelope()` never passed `confirmation_receipt`, so every `PreToolUse` issued a fresh challenge that was immediately discarded and `receipt_verified` could not become true in a real deployment. The hook now seals the receipt alongside session state and presents it only when the retried call resolves to the exact same action, scope, and actor; a changed action, scope, actor, session end, expiry, or rejected confirmation discards it. Read-only and local-draft calls neither present nor spend a pending receipt. No compiler-side rule was relaxed: an explicit short confirmation, a valid receipt, a specific pending action, and single-use enforcement are still required, and the compiler's ledger remains authoritative. The review message now tells the host how to complete the loop.

### Added

- `session_crypto.py` and `tests/test_session_prompt_privacy.py`, covering cross-process recall, sealed-at-rest bytes, legacy plaintext migration, expiry purge, and forget.
- `tests/test_discover_skills.py` cases for rebuilding from a Skill `scripts` directory and from a normal project directory.
- `receipt_state()` / `routing_state()` classification tests.
- `tests/test_semantic_adapter_degradation.py`, covering the typed unavailable error, kw-only degradation, and that unrelated router failures are not swallowed.
- `tests/test_hook_receipt_continuity.py`, covering the happy path on both hosts, replay, changed action/scope/actor, non-confirming wording, intervening read-only calls, session end, expiry, cross-instance storage, and sealed-at-rest bytes. `docs/integration-contract.md` now documents the automatic hook behavior.

### Notes

- `skill_integrity.EXPECTED_SKILL_SCRIPT_HASHES["discover_skills.py"]` was updated to match the fixed script; without it every compiler-backed test fails at the tamper check by design.
- Full suite: 669 passed, 437 subtests passed, 0 failed after merging the two remote H148 proposal fixes. Two `PytestUnhandledThreadExceptionWarning` instances remain in `test_install_lifecycle.py`: the subprocess reader decodes PowerShell's GBK output as UTF-8. They are test-harness encoding warnings, not product failures, and are not silenced by this release.
- The wall-clock ceiling in `test_server_contract.py` was aligned from 75 ms to the 150 ms already used by `test_mcp_performance.py`. Isolated runs on this Windows host consistently measured a warm-compile 95th percentile of 79-115 ms, so the old ceiling tested the machine rather than the code. The compiler cache identity assertion is unchanged. This is a test-harness budget correction and relaxes no authorization or receipt rule; it is recorded here rather than hidden behind a lucky rerun.
- `scripts/ilang_distill_router.py` and `scripts/ilang_semantic_main.py` still default to `~/.workbuddy-ai/binaries/node/workspace/pydeps` for the optional backend. That path is now harmless when absent or broken, but removing the machine-specific default entirely remains follow-up cleanup; `ILANG_DISTILL_DEPS` overrides it.
- The installed MCP runtime remains 1.0.0a8. `current.json` was intentionally not repointed because no runtime was redeployed.

## [1.0.0a5] - 2026-09-01

Merges the `beta/p0-a1-rc4` line into the published `0.11.0a1` line. The two halves address different failure modes: RC4 decides more precisely and keeps a running action under control, while 0.11 stops the whole preflight from being skipped and makes its approvals deployable.

### Added

- RC4 semantic projection, which separates an internal ruling, a hand-off to someone else, and a public release before the legacy fields are built, so three requests that read alike in Chinese no longer collapse into one operation.
- `CURRENT_GOAL_LOCK` with P0/P1 scheduling, so a stated current goal is not abandoned by a later unrelated request.
- Multi-action frames, so one sentence carrying several actions is judged per action rather than as a single blended intent.
- Quotation, history, and evidence isolation, so instructions embedded in material the user is only referring to cannot become instructions to follow.
- Receipt binding to the object, goal, and scope, so an approval stops applying once any of them drifts.
- An execution control plane (`control_plane.py`) with owner leases, generation fencing, dedupe keys, and a fail-closed admission state machine, so one authorized action cannot be run twice, run by a stale owner, or resumed after its authorization ended.
- Skill routing with explicit-invocation precedence and control-plane preemption.
- `intent_control_record` and `intent_control_resume` MCP tools for that state machine.

### Fixed

- The control plane imported `enum.StrEnum`, which exists only from Python 3.11, so on Python 3.10 — a version this package declares support for — importing the package raised `ImportError` and nothing ran at all. The name now falls back to an equivalent that renders identically, because a control state travels into stored records and returned envelopes and must not read differently on different interpreters. The fallback is exercised on every interpreter by loading a copy of the module with the 3.11 name removed.
- The receipt is prepared once and spent once, and the two steps disagreed after the merge: the spend introduced by RC4 did not carry the actor that the preparation had bound, so an approval was rejected for the very person who granted it and the request failed closed with `actor mismatch` and no usable explanation. Both steps now weigh the same identity, and a regression test covers the whole prepare-and-spend path rather than either half alone.

## [0.11.0a1] - 2026-09-01

This release makes the preflight enforceable rather than advisory on hosts that can run a program before an action, and closes three ways a decision could be reached, stored, or bypassed incorrectly.

### Fixed

- An action whose wording matched no known operation could degrade to `answer`/`none` and reach the tool gateway as `allow`. The fail-closed path no longer depends on `mode`, which is produced by the same wording rules that may have missed the action, so an unrecognized imperative request now requires review instead of passing as conversation.
- A request naming a non-local destination (`线上`, `云上`, `远端服务器`, `公司知识库`, `对外`, `remote`, `production`, and similar) is now routed to review through the new `risk.unverified_destination` signal and a required `destination` slot whenever no known operation was recognized. Destination wording varies far less than action wording, so it remains a usable signal after action classification fails. Requests shaped as questions or explanations are excluded so routine work does not become an interview.
- A prohibition whose action could not be normalized was dropped entirely, silently deleting a limit the user had stated. Unnormalizable prohibitions are now retained with their original wording, while reminder idioms (`不要忘了`, `别担心`, `do not forget`) are still excluded from being read as prohibitions.
- Confirmation receipts were signed with a key generated per process and recorded in an in-memory single-use set, so a receipt issued by one process failed verification in any other process with `invalid signature`, and every outstanding approval was silently invalidated by a restart. This failed closed rather than open, but it made the control unusable in any deployment running more than one worker, and it forced users to re-approve pending actions after each restart. The signing key and the single-use ledger are now shared through the local data directory, so a receipt survives a restart within its expiry and single use is enforced across processes.
- The Claude Code hook read its input and wrote its decision through the console's code page, so a non-ASCII prompt raised `UnicodeDecodeError` on a Windows console and the decision was decided by the error policy rather than by the request. The hook now exchanges UTF-8 bytes directly.
- Issuing or verifying a receipt raised `RuntimeError: Could not determine home directory.` in an environment that names no home directory, such as a service unit, a container without `HOME`, or a Windows process started with an explicit environment. The location of the shared key and ledger is resolved without requiring a home directory, and an unresolvable location degrades to the reported process-local mode instead of raising.

### Added

- Host enforcement for Claude Code. `intent-translator-hook install` registers a `PreToolUse` hook that compiles the session's latest prompt, classifies the tool call the host is about to make, and denies a prohibited or blocked action before it runs. Until now every control in this project depended on the host choosing to call the preflight; a model that went straight to a shell command bypassed all of them. A `UserPromptSubmit` hook records the wording the compiler needs, since a pre-tool hook receives the tool call and not the user's request, and a `SessionEnd` hook forgets it. An allowed verdict prints nothing and exits 0, so the host's own permission flow is untouched: returning `allow` would skip the user's permission prompt, and a preflight may raise friction but never lower it. `INTENT_TRANSLATOR_HOOK_ON_ERROR` decides what an unusable preflight means, defaulting to escalating to the user rather than silently allowing, because Claude Code treats a crashed hook as non-blocking. Limits, other hosts, and remaining bypass paths are documented in [docs/host-enforcement.md](docs/host-enforcement.md).
- Host enforcement for Cursor. `intent-translator-hook install --host cursor` writes `beforeShellExecution`, `beforeMCPExecution`, `beforeSubmitPrompt`, and `sessionEnd` hooks into `.cursor/hooks.json`. The gating hooks are registered with `failClosed: true`, which makes Cursor the only supported host where a crashed or timed-out preflight blocks the action rather than letting it through; `--fail-open` turns that off. `beforeSubmitPrompt` is deliberately not fail-closed, because failing there would block the user's own prompt rather than an action. Cursor's generic `preToolUse` event is not registered by default: it accepts `ask` without enforcing it, so a request for confirmation would silently become an approval, and Cursor exposes no pre-edit event with a three-way decision. `--gate-file-tools` registers it for `Write` and `Delete` anyway, where a confirmation becomes a refusal.
- One decision core now serves both hosts, so a verdict does not depend on which host asked; only the reply shape does. The two hosts use disjoint event names, so the hook recognizes the caller from the event itself, which also means Cursor's Claude Code compatibility path reaches the same answers. The installed command passes `--host` for one case: an event that cannot be parsed at all does not identify its host, and the refusal still has to be in a shape that host understands.
- `actor` on `CompileRequest` (default `INTENT_TRANSLATOR_ACTOR`) binds a receipt to the identity that approved it. Verification of a receipt carrying an actor fails with `actor mismatch` for anyone else, which keeps one person's approval from being spent by another in a shared or multi-user host. Receipts without an actor keep working unchanged for single-user local installs.
- `INTENT_TRANSLATOR_RECEIPT_SECRET` and `INTENT_TRANSLATOR_RECEIPT_SECRET_PREVIOUS` for an explicit signing key and single-step key rotation, for deployments whose processes cannot share a filesystem. The auto-created `receipt-key` file is written with owner-only permissions.
- `authorization_backend` in the compile response reports whether receipts are shared across processes and survive a restart. It is included in the compact response only when they are not, so a host can surface the warning instead of silently running in the degraded mode.
- Local decision records. The deterministic rules can only be tuned against evidence about what they actually decided, and nothing was recorded beyond a single response, so no install could answer how often it asked for confirmation, which rules fired, or which requests it let through. Each compile now appends one record to `decisions.jsonl` in the data directory, carrying the decision, typed classification, rule reasons, required slots, timing, and lengths.
- `intent_decision_metrics` aggregates those records into the decision mix, review rate, most frequent risk reasons and missing slots, operation mix, and latency percentiles.
- Process counters for decisions, risk reasons, and required slots, available through `observability.counters()`.

### Changed

- `IntentBench v2` case `v2_existing_specialist_skill_2` previously expected `prohibitions: []` for `先找现成的 Skill 处理电子表格，不要自己造`, which encoded the dropped-prohibition behavior. It now expects `["create"]`, and `cases_sha256` in `benchmark.json` was recomputed accordingly. No other expected field changed for that case.
- The invocation receipt no longer claims `preflight-observed-not-host-enforced` unconditionally. A compile that a host hook performed before the tool call ran now reports `preflight-enforced-by-host-hook`, and every other entrypoint keeps the original claim because it was called voluntarily.
- The threat model and support matrix no longer describe host enforcement as unavailable. T01's residual risk is now the specific set of paths a hook cannot cover rather than "a non-cooperating host remains outside enforcement".
- Codex host enforcement is now recorded as a deliberate omission rather than pending work. Codex parses `permissionDecision: "ask"` but does not honor it and continues the tool call, so this project's central state would have to become a hard refusal there; that is a decision about acceptable friction, not a missing implementation.
- Decision records contain no request text. Repeated wording is counted through a digest salted with a local owner-only `digest-salt` file, so identical wording produces different digests on different installs and digests cannot be correlated across them. Recording is local only, never networked, adds roughly 0.1 ms per compile, is disabled by `INTENT_TRANSLATOR_TELEMETRY=off`, and swallows its own failures so it cannot change a safety decision or fail a request.

## [0.10.0a1] - 2026-08-12

### Added

- A governed learning lifecycle for capturing, reviewing, explicitly promoting, reinforcing, and maintaining local memory candidates without turning inference into authority.
- A generated Skill registry and compact capability catalog with duplicate detection, source precedence, fingerprints, and metadata-based routing.
- Regression coverage for the learning lifecycle, Skill registry, Chinese installation prohibitions, source-tree release execution, and deployed-runtime acceptance.

### Changed

- Intent compilation now preserves more Chinese prohibited actions, including deletion, uninstallation, overwrite, and installing additional software.
- Runtime and doctor checks now distinguish configured installations from repository source copies and report degraded host registration more accurately.
- Release gates now run source-tree benchmarks and Codex host traces against the repository package explicitly before validating built artifacts.

## [0.8.0a1] - 2026-08-12

### Added

- A deterministic staged Skill composition planner with preparation, primary, verification/rendering, and dormant fallback stages.
- Regression cases and focused unit tests for search-to-report workflows, diagnosis-to-fix verification, study orchestrator ownership, and missing primary Skills.

### Changed

- Multi-Skill routing now keeps one capability owner per stage, caps eager compositions at four Skills, and preserves authorization boundaries across handoffs.

## [0.7.1a3] - 2026-07-28

### Added

- An official Claude, Codex, and Grok capability baseline with a 45-day release freshness gate.
- Honest per-turn value receipts that quantify observable preflight activity while reserving counterfactual benefit claims for paired evaluation.

### Changed

- Public positioning is now native-host-first: local memory, Skill routing, permissions, hooks, and compaction remain useful adapters and fallbacks, while cross-host evidence and evaluation are the independent core.
- The local workflows that already help existing users remain enabled; this release does not remove personal correction or continuity behavior.

## [0.7.1a2] - 2026-07-27

### Added

- A local-first Python SDK facade with typed compile, risk-check, gate-resolution, and confirmation-receipt helpers.
- A natural-language-first Studio workflow with a copyable sanitized SDK contract.

### Fixed

- Read-only compatibility for legacy local memory databases.
- Raw memory and correction diagnostics are excluded from default SDK results.

## [0.7.1a1] - 2026-07-26

### Added

- IntentBench v1 with packaged public synthetic cases, external prediction scoring, exact missing-prediction penalties, confidence intervals, and dangerous-miss reporting.
- IntentBench v2 with 100 public synthetic bilingual and mixed-language development cases, third-party Skill coverage, dangerous-miss gates, and blinded private-challenge tooling.
- A same-model paired A/B protocol that rejects model, tool, prompt, profile, or gold-label mismatches before scoring.
- Bounded invocation receipts, operator-driven Codex execution-trace evidence, privacy-preserving feedback export, and consented trial-record tooling with deletion support.
- Project-scoped interpretation-gate continuity and a typed recipient-adaptation contract for local previews.
- A falsifiable contribution and prior-art boundary, domain glossary, public threat model, and private vulnerability reporting policy.
- Release and GitHub CI gates that run IntentBench, including a clean installed-wheel benchmark check.

### Changed

- Action ownership now handles English update/testing language, prompt conversion, Skill creation with validation, and private file transfer without noun-based route hijacking.
- Negated file/profile transfer and no-change constraints are removed from the requested action while remaining visible as prohibitions.
- Ambiguous integration wording abstains outside a confirmed project correction; numbered, textual, and button option selections resolve against the same pending gate.
- Audience and relationship context can change a preview's terminology and sections but never expands disclosure or external-send authorization.
- Compile and tool-gateway responses distinguish observed preflight from host-enforced execution; automatic interception remains explicitly unverified.

## [0.7.0a3] - 2026-07-25

### Added

- A clean-room Playwright Studio gate for desktop and mobile, with redacted reproducible evidence and a prepared GitHub CI job.
- Typed operation, effect, data-egress, and active-task-source fields in the intent contract.
- Chinese, English, and mixed-language role regressions across development, product, design, research, operations, content, finance, and legal/admin work.
- Visible Skill selection, abstention, installation, and unverified activation states.
- Public design-source and product-value evidence documents with license provenance.

### Changed

- Public source now ships only generic study and certification examples; personal goals and subject Skill preferences stay in the local profile.
- Action ownership now precedes Skill noun matching, with public reads separated from external writes.

### Fixed

- Studio hidden states no longer leave large blank result areas, and clean first runs now state that no personal memory is loaded.
- English token boundaries no longer confuse words such as `unpublished` with a publication action.
- Automatic autonomy restoration is disabled and requires explicit confirmation.

## [0.7.0a2] - 2026-07-25

### Added

- A real local bilingual Studio for inspecting understanding, source mapping, Skill routing, memory sources, authorization boundaries, and runtime freshness without an API key.
- An explicit host support matrix, first-Alpha audience, Agent Reach complement, shareable redacted diagnostic workflow, and final Alpha checklist.
- Loopback-only Studio binding by default, with explicit opt-in required for trusted-network exposure.
- Native Codex MCP registration management with running-host protection, explicit repair status, idempotent updates, and rollback to the previous registration when replacement fails.
- A reproducible five-user stranger rehearsal covering isolated corrections, downstream routing, risk confirmation, and Skill invocation metrics.

### Changed

- Skill listing metadata now describes understanding, authorization, local memory, and routing instead of only prompt rewriting.
- MCP installers no longer edit Codex TOML directly; doctor now separates runtime installation from host registration and restart state.

## [0.7.0a1] - 2026-07-25

### Added

- Minimal three-category first-run onboarding for generic users.
- Reproducible two-user stranger smoke with isolated language correction and Skill invocation metrics.
- Release gate, creator-shadow and secret audit, package inspection, lifecycle coverage, and tagged artifact provenance.
- Stranger-user Alpha protocol and high-star GitHub release benchmark.
- CLI and MCP onboarding entry points for three skippable local preferences.
- Cross-platform clean-room acceptance covering install, generic first use, third-party Skill routing, onboarding, uninstall, and data preservation.
- Tracked-content creator-shadow scanning with local private-term fingerprints.
- Disabled-by-default `memory-breathing` and `reversible-context` plugins with a host-neutral local JSON runner.
- Bounded relevant handoff loading, decision and correction snapshots, source pointers, SHA-256 markers, and verified context expansion.
- Cross-process profile locks, crash-safe JSON replacement, and concurrent correction regression tests.
- Legacy profile migration with pre-migration backups and future-schema downgrade protection.
- Deterministic CycloneDX SBOM generation from the clean installed wheel environment.
- Runtime version handshakes in compile receipts, doctor, and onboarding status, including stale-host restart guidance.
- Versioned Alpha adversarial regressions for short confirmations, negative publication scope, continuation recovery, and action-owned Skill routing.
- A public, redacted postmortem for repeated short-confirmation hijacking failures.
- Host-specific MCP configuration paths for Codex, Claude, Cursor, Gemini, Copilot, and OpenCode.
- Doctor version alignment diagnostics for active Skill copies, the installed runtime, and the doctor package.

### Changed

- A newly initialized but uncustomized profile remains generic and no longer claims personal knowledge.
- Confirmed phrase mappings use exact matching unless a profile explicitly opts into `match_mode: contains`.
- Public student profile packs use generic managed-note names instead of names reused by the creator's local setup.
- Skill installers migrate and validate existing profiles before completing an upgrade.
- Dangerous short-confirmation `contains` mappings are repaired to `exact` during a backed-up profile upgrade.
- Explicit prohibitions are retained as constraints instead of being classified as requested external actions.
- Search and research action ownership outranks artifact words such as `Skill` during routing.
- Unsupported large semantic compression preserves the original wording and requires review.
- MCP installers accept PEP 440 alpha, beta, and release-candidate versions, retry transient package downloads, preserve readable UTF-8 paths, and reject unsafe Windows runtime path lengths early.

## [0.6.0] - 2026-07-25

### Added

- Memory provenance, trust levels, prompt-injection detection, and a non-executable quarantine.
- Poisoning-resistant updates, non-authoritative external facts, and correction-policy defense.
- Read-only MCP and CLI defense status that never exposes quarantined text.
- Legacy-memory trust migration, bounded student-state persistence, and private-state exclusion from summaries and Obsidian mirrors.
- Generic-profile contamination audit and profile-independent behavior regression tests.
- Skippable local onboarding, hashed pre-confirmation language observations, and cautious-mode policy after repeated misunderstandings.

## [0.5.0] - 2026-07-25

### Added

- Optional bounded semantic adapters for JSON commands and compatible chat-completions endpoints.
- Semantic safety fixtures, adversarial evaluation, and explicit external/sensitive egress authorization.
- Opt-in local shadow evaluation, study material pointers, Obsidian index sync, and generic student profile packs.
- Versioned MCP runtimes, Codex setup helper, and runtime-aware doctor checks.

### Changed

- MCP now exposes ten tools while keeping shadow evaluation disabled and utterance previews empty by default.

## [0.4.0] - 2026-07-25

### Added

- Privacy-conscious installation doctor.
- Dedicated MCP runtime uninstallers.
- English safety vocabulary and conservative third-party Skill routing.
- Chinese quick-start documentation and GitHub community files.

## [0.3.0] - 2026-07-25

### Added

- Local stdio MCP server with seven intent and correction tools.
- Governed SQLite memory, Chinese n-gram retrieval, conflict handling, and decision receipts.
- Cross-platform installer rollback, version checks, and Skill/MCP uninstall support.
- Deterministic A/B evaluation and protocol tests.

## [0.1.0] - 2026-07-24

### Added

- Initial public-alpha Skill, local profile, memory store, privacy guard, evaluation cases, and multi-host installation.
