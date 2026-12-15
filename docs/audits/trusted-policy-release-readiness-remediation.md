# Trusted Repair-Validation — Release-Readiness Remediation Record

Date: 2026-10-19
Scope: the five findings from the read-only release-readiness audit of the
trusted repair-validation work (Design 02, P1–P8 + post-approval routing).
This record is the separate documentation correction required by the audit;
the frozen Design 02 files under `research-runs/repair-validation-design-02/`
were **not** modified.

Addendum (same date): the Docker-gated Strategy C integration verification
that followed found and corrected one P1–P8 integration gap — the P3
generation-ledger refresh after improve writes. The correction and the
real-Docker end-to-end results are recorded below.

## Dispositions

| # | Audit finding | Disposition | Evidence |
|---|---------------|-------------|----------|
| 1 | Selection-time metadata re-evaluation fail-open (`_attach_selection_trusted_metadata` silently dropped required trusted metadata when the second §3.2 evaluation returned `None` or a non-accept decision) | **FIXED** | See "Finding 1" below |
| 2 | Settlement identity mismatch (class-scoped diagnostics never matched pipeline routing names; bare-name comparison could also miss class-prefixed collisions) | **FIXED** | See "Finding 2" below |
| 3 | Acknowledgement rollback contract undocumented; ack gate is not flag-gated | **DOCUMENTED** (no code change) | See "Rollback contract" below |
| 4 | P1 ingest manifest implemented but not consulted by provenance resolution | **DOCUMENTED** (no code change; P6 untouched) | See "P1 trust contract" below |
| 5 | Acceptance criterion 13 "byte-identical" incompatible with additive persisted metadata | **DOCUMENTED** as decision equivalence | See "Criterion 13" below |

## Finding 1 — selection-time metadata fail-open (FIXED)

- Validation now records the §3.2 decision on the attempt:
  `RepairAttempt.trusted_decision` (additive, default `""`) is set by
  `_validate_one_candidate` and `validate_repair_batch`.
- `_attach_selection_trusted_metadata` re-derives the decision at selection
  time. When the recorded decision is accepting
  (`accept` / `accept_with_diagnostics`) and the re-derivation returns
  `None`, a different decision, or a non-accept outcome, the run fails
  closed through `_trusted_metadata_failure` (`status=repair_failed`,
  `approval_state=rejected`, explicit reason). A recorded A-fallback or
  absent decision keeps the previous Strategy A behavior (no metadata
  required, nothing silently discarded).
- Consequence: the affected candidate cannot be approved
  (`approve_repair` rejects; `acknowledge_repair` reports
  `no_pending_validated_candidate`) and the source is untouched.
- Fault-injection tests (`TestSelectionMetadataFailClosed`) force the
  selection-time call to return `None` and to return a reject decision;
  both assert the fail-closed outcome, the refused acknowledgement, the
  refused approval, and the unchanged source.

## Finding 2 — settlement identity normalization (FIXED)

- `settled_acknowledged_diagnostics` now maps its verified file-scoped keys
  to the routing layer's name shape (`_settlement_route_name`: drop the
  pytest class prefix, keep parametrized suffixes) **after** every
  file-scoped check has passed: diagnostic identity match, generated-origin
  provenance, execution-binding verification, and the collision guard.
- Pipeline subtraction (`_next_action`) keeps exact-identity comparison. No
  base-name-only matching was introduced in `pipeline.py`: settling on
  normalized names without the file-scoped checks would violate the
  "never settle solely by name" rule.
- The collision guard now also detects class-prefixed collisions
  (`TestPlatform::test_log` covered vs. failing `TestUser::test_log`),
  which the previous key-shape comparison missed.
- Tests: class-scoped completion without a new round, parametrized
  multi-identity settlement, unrecorded parametrized outcome blocking
  settlement, class-scoped user collision never suppressed, class-scoped
  tampered binding never settled.

## Rollback contract (DOCUMENTED)

Chosen contract: **the recorded policy version governs persisted artifacts**.

- The acknowledgement gate (`_assert_approval_acknowledged`) is evaluated
  from the persisted artifact's `ack_state`/digests, not from the current
  flag value. An artifact created under `trusted-c-1` with
  `acknowledge_required` stays blocked after the flag is turned off until
  its acknowledgement is recorded; once acknowledged, approval applies and
  final validation uses the recorded policy (Design 02 §4.3).
- Rationale: turning the flag off is a forward-behavior rollback, not a
  time-travel rewrite of historical evidence. Fail-closed is the safe
  direction: it can delay an approval, never bypass a recorded
  acknowledgement or silently switch an applied/validated artifact to
  Strategy A mid-flight.
- Documented deviation: Design 02 §8 describes the acknowledgement check as
  "flag-gated and unreachable" after rollback. The implemented, documented,
  and tested behavior is recorded-policy semantics per §4.3. The §8 wording
  is a Design 03 correction item; the frozen Design 02 text is untouched.
- Regression test:
  `TestReleaseReadinessContracts.test_flag_rollback_keeps_recorded_acknowledgement_required`.

## P1 trust contract (DOCUMENTED)

Decision: **the ingest manifest (P1) is not required during generated-test
provenance resolution, and will not be wired into it.**

- P1 records ingestion provenance of *source* files (`source_rel_path`,
  hash, origin) at upload/registration time. The file-scoped trust decision
  concerns files under `generated_tests/`, whose provenance is the merge map
  (P2) and generation ledger (P3), bound to the executed bytes by the
  execution-content binding (P6).
- Adding P1 verification to provenance resolution would not add decision
  evidence for generated tests and would fail closed on path-origin/legacy
  projects whose source manifests predate or postdate `generated_tests/`
  content.
- Design 02 §1.4 item 6 ("verify against the manifest") is implemented as
  verification against the per-file generation/merge records plus the
  execution-time hashes. This is strictly stronger for the decision at hand
  (current executed bytes vs. recorded creation/merge bytes); P6 is
  unchanged.
- Contract test:
  `TestPostApprovalRouting.test_settlement_does_not_require_p1_ingest_manifest`
  (settlement still succeeds while the P1 readers are forced to raise).
- Design 03 correction item: describe P1 as ingestion-integrity provenance
  for source files and P2/P3/P6 as the generated-test trust chain.

## Criterion 13 (DOCUMENTED as decision equivalence)

Decision: criterion 13 is interpreted as **decision equivalence**, not
serialized byte equality.

- The design itself mandates additive persisted metadata (§1.4 item 5,
  §6.1: additive result fields, defaults keeping legacy artifacts readable),
  so persisted artifacts cannot be byte-identical across the flag states.
- The compatibility contract that matters: with the flag off, every
  pre-existing Strategy A decision field (status, attempts, acceptance,
  baseline, targets, reasons, warnings, final validation) is unchanged, and
  a run where C cannot be evaluated produces the same decisions as flag-off.
- Test:
  `TestReleaseReadinessContracts.test_criterion_13_decision_equivalence_without_additive_metadata`
  compares the full decision dump of a flag-off run and a
  no-provenance flag-on run after excluding the explicitly additive fields
  and volatile timestamps.
- The earlier field-level test
  (`test_missing_provenance_matches_flag_off_byte_for_byte`) is retained;
  its name is a legacy shorthand for the same decision-level check.

## P3 generation-ledger refresh on improve writes (FIXED)

Root cause (found by the Docker-gated Strategy C integration test): the
improve stage rewrites generated test files after generation, but the P3
generation ledger kept the hash of the pre-improve scaffold bytes. At repair
validation, P6 content binding hashed the executed (post-improve) bytes and
compared them against the stale ledger record; the mismatch downgraded the
file to `unknown_legacy`, provenance was incomplete, and every candidate
fell back to Strategy A. Row-30 `accept_with_diagnostics` was therefore
unreachable on the real pipeline.

- P6 was not at fault and is unchanged: the executed bytes genuinely did not
  match the persisted record, and the designed fail-closed downgrade is the
  correct outcome for unverifiable content binding.
- `_refresh_generation_ledger()` (`backend/app/services/pipeline.py`, called
  by `_exec_improve` immediately after the improve service runs) re-binds
  the P3 ledger to the platform's own write moment: for every
  ledger-covered file whose on-disk bytes differ from the recorded hash, the
  entry hash is recomputed and the artifact re-validated
  (`validate_generation_ledger`) before it is saved.
- Fail-closed persistence semantics: only hashes of existing ledger-covered
  files are refreshed; unreadable or missing files are skipped so their
  stale records stay in place and binding still rejects them; a missing
  artifact, an unreadable/corrupt artifact, or a failed re-validation leaves
  the persisted records unchanged. The refresh never weakens evidence and
  never fabricates a record.
- P6 execution-binding checks were not weakened: every candidate still
  requires the host-side executed hashes to match persisted records, and any
  user or third-party edit between generation and execution still downgrades
  to `unknown_legacy` and Strategy A. Only the platform's own improve write
  is re-recorded.
- The merge map (P2) is intentionally never touched by the refresh: the
  improve stage cannot write merged user files, and any modification of a
  user file between generation and execution must keep failing closed.
- Remaining limitation: standalone or legacy workflows whose records are not
  refreshed by the pipeline improve stage (for example artifacts produced
  before this correction) continue to fall back to Strategy A — fail closed,
  never a forced C decision.

## Real-Docker Strategy C end-to-end verification (integration test)

`backend/tests/test_trusted_policy_live.py` runs the real pipeline with the
flag enabled for the test only; every execution is a real sandbox run (no
stubbed execution boundary) and the provenance artifacts are the persisted
ones. Verified path:

1. `decide_repair` produces `status=validated_pending_approval`,
   `policy_version=trusted-c-1`,
   `trusted_decision=accept_with_diagnostics`, `ack_state=required`, a
   64-hex `required_digest`, file-scoped diagnostics
   (`test_calc.py::test_subtract_success`, passed → failed), the trusted
   target (`user_test_contract.py::test_subtract_returns_difference`), a real
   `execution_run_id`, and evidence-file hashes matching the on-disk bytes.
2. Approval before acknowledgement is refused:
   `RepairAcknowledgementError` with `acknowledgement_required`; nothing runs
   and the pipeline stays at the approval gate.
3. Tampering the selected candidate after validation (stale evidence) is
   refused: `ack_digest_mismatch`; restoring the exact evidence restores the
   gate.
4. A valid acknowledgement (server-recomputed digest) is recorded
   (`ack_state=acknowledged`).
5. Approval applies the exact patch, and final validation passes under the
   recorded trusted policy ("recorded generated-test diagnostics tolerated;
   no trusted regressions introduced"); the acknowledged diagnostic is
   settled (`settled_acknowledged_diagnostics` = {`test_subtract_success`}).
6. Post-approval routing completes with no additional repair round
   (`current_repair_round=1`, `repairs_applied=1`, exactly one `repair`
   stage; the settled diagnostic is surfaced as tolerated, never counted as
   passing).

Scenario mechanics: the user contract test transitions failing → passing
under the name-derived `+` → `-` candidate, while the improved generated
smoke call (`subtract("", "")`, plan-pinned literals) passes at baseline and
fails on the candidate (`TypeError`) — the recorded generated diagnostic the
user must acknowledge. `ATP_REPAIR_TRUSTED_POLICY` remains `False` by
default; Strategy C was not activated.

## Verification

- New/updated tests first: `tests/test_trusted_policy_enablement.py`
  — 37 passed (was 27; +10 remediation tests).
- Focused regression batch (`test_repair`, `test_repair_api`,
  `test_pipeline`, `test_pipeline_api`, `test_trusted_decisions`,
  `test_execution_binding`, `test_acknowledgement_persistence`,
  `test_merge_map`, `test_generation_ledger`, `test_ingest_manifest`,
  `test_trusted_policy_enablement`) — 490 passed, 1 skipped.
- Full backend suite — 1747 passed, 4 skipped.
- `py_compile` clean for all changed files;
  `git diff --check` shows only the pre-existing
  `backend/tests/test_upload.py:192` blank-line-at-EOF notice.
- Strategy A remains the default (`ATP_REPAIR_TRUSTED_POLICY` default
  `False`); Strategy C was not activated; no Docker/Ollama/eval-harness/
  MarketFlow runs were used; no frozen research artifact, git state, or
  pre-existing working-tree change was altered.

### Post-remediation verification (P3 refresh + live Strategy C test)

- New suite `tests/test_trusted_policy_live.py` — 4 passed (flag-default
  guard, two ledger-refresh unit tests, and the Docker-gated end-to-end
  test, which executed against real Docker on this host — no skip).
- Focused batch (`test_trusted_policy_enablement`, `test_trusted_decisions`,
  `test_execution_binding`, `test_file_scoped_statuses`,
  `test_acknowledgement_persistence`, `test_pipeline`, `test_pipeline_api`,
  `test_repair`, `test_repair_api`, `test_retest`, `test_retest_api`,
  `test_improvement`, `test_improvement_api`, `test_generation_ledger`,
  `test_merge_map`, `test_m15_persistence`) — 597 passed, 1 skipped.
- Full backend suite — 1751 passed, 4 skipped.
