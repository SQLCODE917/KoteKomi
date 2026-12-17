# Active plan for the Cloud recovery trial

Prove a fresh worker can resume from Git and preserve paragraph display during a small refactor.
Follow the [Cloud workflow](cloud-workflow.md).
Ferro supervises one worker within 90 minutes total.
Allow roughly 30 minutes after setup for the first slice.
Ferro supplies the remaining time and verified checkpoint SHA at restart.

Work only on `SQLCODE917/KoteKomi` branch `refactor/cloud-recovery-trial`.
Use local fixtures and normal fast-forward pushes only.
Exclude model calls, spending, secrets in logs, other refs, PRs (including #53), merges, workflow edits and branch rule changes.

## Slice 1 — checkpoint and stop

Start at `a1d7f9aa2933819bab13c6995e27cb004f60fa13`.
The clone and remote matched and the dry-run push succeeded.
[Initial push CI](https://github.com/SQLCODE917/KoteKomi/actions/runs/50032518895) was running at inspection.
Verify the guidance, links, diff and fast checks.
Push only the routing change, playbook and this plan together.
Report the remote SHA and checks to Ferro, then exit.

## Slice 2 — restart independently

Wait for Ferro to confirm the first worker has stopped and reconcile the checkpoint with push CI.
The expected base is the single documentation commit above the starting SHA.
From a fresh directory, set `checkpoint` to Ferro's full SHA and run the following block in Bash.

```bash
set -e
branch=refactor/cloud-recovery-trial
git clone --single-branch --no-tags --branch "$branch" https://github.com/SQLCODE917/KoteKomi.git
cd KoteKomi
test "$(git rev-parse HEAD)" = "${checkpoint:?missing checkpoint}"
test "$(git rev-parse HEAD^)" = a1d7f9aa2933819bab13c6995e27cb004f60fa13
git show --stat HEAD
git push --dry-run origin "HEAD:refs/heads/$branch"
```

Recheck [ownership and CI](cloud-workflow.md#start-or-recover).
Read [root guidance](../../AGENTS.md), [Application Layer guidance](../../packages/application/AGENTS.md) and the [replay contract](../2026-07-08-KoteKomi.md).
Use Python 3.12 and uv.
For a read-only home cache, export `UV_CACHE_DIR="$(mktemp -d)"` before running uv.

1. Characterize stored replay in [inspection tests](../../packages/application/tests/test_ingestion_inspection.py) before editing production code.
   Exercise `build_profile` and the stored inspection path with repeated sentences, uneven spaces and a nonzero node start.
   Pin full paragraph text and ordered tuples of exact text, zero-based start, exclusive end and segment ID.
   Check distinct IDs and positions for equal text, stable replay and correct mention lookup.
   Review literal expectations against the base before refactoring.
2. In [ingestion_inspection.py](../../packages/application/src/kotekomi_application/ingestion_inspection.py), trace `_segment_by_id` and `build_segments`.
   Both currently segment the same text during one profile build.
   Prefer one ordered tuple for lookup and display, preserving public callers and validation.
   Keep [V2 segmentation](../../packages/application/src/kotekomi_application/context_planning.py) and [ID derivation](../../packages/application/src/kotekomi_application/hybrid_mention_interpretation.py) unchanged.
3. Count calls to `ingestion_inspection.paragraph_source_segments` per successful profile with a wrapping spy before and after.
   Expect two then one.
   Count mismatching profiles against pinned expectations and report the fixture count.
   Require zero mismatches and report changed production modules from the diff.

Run focused tests before and after, then run the Application Layer and fast checks from the root.

```bash
uv run pytest packages/application/tests/test_ingestion_inspection.py packages/application/tests/test_context_planning.py packages/application/tests/test_inspection_import_boundaries.py packages/adapters/tests/test_inspection_source.py
uv run pytest packages/pipelines/tests/test_replay_live_cli.py::test_paragraph_cli_returns_compact_summary_and_typed_phase
uv run pytest packages/application/tests
./scripts/verify.sh fast
git diff --check
```

## Dry run and handoff

Repeat the local publication exercise before pushing.
Run the expected failure inside a Bash conditional so `set -e` preserves the session.
Slice 1 observed these results at the starting SHA.

| Local command | Exit | Decision |
|---|---|---|
| `./scripts/verify.sh aggregate fast=success shard=failure` | 1 | Withhold the push. Only tested offline work advances. |
| `./scripts/verify.sh aggregate fast=success shard=success` | 0 | End the simulation and check real evidence. |

Neither command changes shared CI or #53.
Record the decision and actual exits separately from live CI.
Report elapsed minutes per slice, restart time from assignment to verified checkout, and any operator interventions beyond initial authorization.
Report the single pushed SHA, exact-head run link, test results, measurements and unresolved checks to Ferro.
For UAT, show the operator the repeated sentences and their distinct highlights before and after replay.
Leave acceptance and merge to the operator.
