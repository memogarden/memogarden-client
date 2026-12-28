---
name: memogarden
description: Work with MemoGarden — a personal information system with AI agents as first-class users and an agent-first API. Use when authenticating as an agent to MemoGarden, reading or writing memogarden data (facts, transactions, tasks, artifacts, notes via the Semantic API), running the memogarden CLI or mg_client, developing/deploying/debugging the memogarden repos, or managing agent identity and API keys. Triggers include "memogarden", "mg_client", "semantic API", "/mg", "X-API-Key", "add a task", "agent identity", "soil", "core.db", "provider", "ingest", "memogarden skill".
---

# memogarden

Personal information system with AI agents as first-class users: immutable facts (Soil) +
mutable beliefs (Core), exposed through an agent-first Semantic API.
**Agents are external consumers** — there are no memogarden agents inside the
repos; any agent CLI (ZCode, Claude Code, ...) connects over HTTP with an
API key.

This skill is the **router + operational delta**. The authoritative docs live
in the workspace — always read them for anything beyond this file:

| Need | Read |
|------|------|
| Workspace map, repo boundaries, commit rules | `~/memogarden/AGENTS.md` |
| API reference (Semantic `/mg`, REST, auth, agents) | `~/memogarden/docs/api.md` |
| Development workflow, constraints, anti-patterns | `~/.zcode/skills/memogarden-development/SKILL.md` (canonical; repo `.claude/skills/` archived 2026-12-01) |
| Testing philosophy + workflows | `~/.zcode/skills/memogarden-testing/SKILL.md` |
| Repo-by-repo structure | `~/memogarden/docs/repositories.md` |
| Platform PRD / RFC index | `~/memogarden/plan/memogarden_prd_v0_11_0.md`, `plan/rfc_00*_*.md` |
| Agent identity design | `plan/rfc_010_agent_identity_v1.md` |

## Using MemoGarden as an agent (consumer)

**Credentials live OUTSIDE memogarden, in operator-held config:**
`~/.config/memogarden/agents.d/<agent-label>.env` (mode 0600) holds
`MEMOGARDEN_URL` + `MEMOGARDEN_API_KEY`. Load it and verify identity:

```bash
set -a; source ~/.config/memogarden/agents.d/js-xiaomi-zcode.env; set +a
curl -s "$MEMOGARDEN_URL/auth/me" -H "X-API-Key: $MEMOGARDEN_API_KEY"
# → {"actor_type": "agent", "actor": "core_...", "label": "js-xiaomi-zcode", ...}
```

- **Transport**: `X-API-Key` header on every call. `Authorization: Bearer` is
  JWT-only (human login) — API keys are REJECTED as Bearer by design.
- **Semantic API** (primary, agent-oriented): `POST $MEMOGARDEN_URL/mg` with
  `{"op": "create|get|edit|amend|query|search|..."}`. Reference: docs/api.md;
  verb design: RFC-005. **`op=amend` is the fact-side write verb** (soil
  bundle, docs/api.md §Soil Bundle Operations): supersede-and-relabel in
  one — creates a superseding fact carrying a merged-metadata relabel
  channel (D2 label gate; operator JWT bypasses grants). Removing an item
  from a triage queue = relabel it out of that scope, e.g. CLI
  `memogarden relabel fact --id soil_… --remove triage` (sugar over amend;
  resolves already-superseded targets forward automatically — raw amend
  400s on them).
- **Create a Task** (the "add a task" write path — tada's webapp renders
  these live): `POST $MEMOGARDEN_URL/mg` with `{"op": "create",
  "type": "Task", "data": {...}}` — every field flat inside `data` (the
  envelope's `metadata` field is not persisted). Required in `data`:
  `source_id` (a fresh uuid4), `title`, `status` (`confirmed`|`tentative`
  — there is no "done": completing/cancelling is conversion to an Event
  fact + retire, never a stamp), `source` (your agent label), `etag` (any
  change token; a UTC ISO timestamp is fine). Identity: (`source`,
  `source_id`) — provider lanes upsert on that pair, but `/mg create`
  never deduplicates: a reused pair mints a duplicate task.
  Scheduling: `start_at` as a UTC ISO instant (plus `time_zone` for
  provenance); omit `start_at` for a floating task; `kind: "event"` marks
  an event. Completing or cancelling is CONVERSION, not a status: an
  Event fact carrying the verdict (`schemas/event.yaml` FACT section —
  `status` completed|cancelled, `resolved_at`, `task_source_id`) plus
  retiring the entity (`{"op": "forget", "target": "core_…"}`); the tada
  webapp's done/cancel does both in one drain. `forget` on its own
  retires with no completion record — fine for a junk or probe task,
  lossy for a real one.
  ```bash
  curl -s "$MEMOGARDEN_URL/mg" -H "X-API-Key: $MEMOGARDEN_API_KEY" -H 'Content-Type: application/json' \
    -d '{"op": "create", "type": "Task", "data": {"source_id": "<fresh uuid4>", "title": "…", "kind": "task", "status": "confirmed", "source": "<your agent label>", "etag": "<UTC ISO now>"}}'
  ```
- **Python**: `mg_client.MemoGardenClient(base_url=..., api_key=...)` (this
  repo, `memogarden-client`; installed on PATH as the `memogarden` CLI via uv).
- **CLI**: `memogarden <verb> <noun>` — provider ops (`register/list/show/
  run …`), scopes (`enter/leave`), `relabel fact`, `query` (add
  `--op query_relation --source U --rel-target U --kind K` for relations;
  note `--rel-target`, NOT `--target` — that abbreviates to `--target-type`),
  and relations: `memogarden link SOURCE TARGET [--kind explicit_link]
  [--horizon DAYS]` (UUIDs; `--session-name NAME` resolves a local
  Terrarium session to its Session entity — session↔task linkage:
  `memogarden link --session-name carousell-scooter <task-entity-uuid>`;
  add `--ensure-drained` for a fresh session (triggers one sessions run
  and polls, instead of waiting for the hourly timer))
  and `memogarden unlink RELATION_UUID`; statement reconciliation
  (schemas/relations.md): `memogarden reconcile TX ARTIFACT TABLE_FP ROW_KEY
  [--match-method manual|candidate] [--note TEXT]`, `unreconcile TX ARTIFACT
  TABLE_FP ROW_KEY`, `stmt-completeness ARTIFACT`, `match-candidates ARTIFACT
  [--table-fp FP] [--row-key RK] [--limit N]`, and `stmt-meaning ARTIFACT
  TABLE_FP ROW_KEY [--meaning TEXT]` (omit --meaning to clear). Other data ops still go through
  the Semantic API directly.

  ⚠️ **Agent attribution trap**: flag-less CLI calls prefer the saved operator
  JWT session (`MEMOGARDEN_JWT` env > session file > API key). With an operator
  `memogarden login` session on the box, flag-less calls ride the OPERATOR
  identity. Agent-attributed work → pass `--api-key` explicitly (flag forces
  the API-key transport, outranking any session) or use raw HTTP with
  `X-API-Key`.
- **Attribution**: a key bound to an Agent entity (RFC-010) attributes every
  operation to it — Action facts and the `/mg` envelope carry
  `actor = core_<agent uuid>`, `actor_type: "agent"`. Trace with
  `{"op": "query", "target_type": "fact", "type": "Action",
  "filters": {"actor": "core_..."}}`; attribution gaps:
  `filters={"actor_type": "api_key"}`.
- **Querying** (`op=query`, both lanes — entities and facts). Window keys:
  canonical `count` (page size, 1-500, default 20) + `start_index`
  (0-based, default 0). The aliases `limit` / `offset` are also accepted
  (previously silently dropped by pydantic); when both forms are given the
  canonical key wins (`count` over `limit`, `start_index` over `offset`).
  Ordering is STABLE: entities sort `created_at DESC`, facts
  `realized_at DESC`, tiebroken by `uuid DESC` — a total order, so a paged
  walk of the same rows is deterministic and gap-free (rows never repeat
  or skip across pages).
  - `result.total` is the PRE-visibility match count (counted before the
    active-scope visibility filter); `result.count` is what came back.
    With scope enforcement on, a page can come back SHORT (scoped rows
    excluded after LIMIT) — that is expected, not truncation.
  - Walk recipe: advance `start_index` by the REQUESTED count each page
    (not by `result.count`) until a page comes back empty.
  - Fact filters: equality on data fields, plus the reserved `metadata.`
    dotted prefix for the metadata column (bare `metadata` is rejected as
    ambiguous). CLI passthrough keeps dotted keys verbatim:
    ```bash
    memogarden query --type Event --filter "metadata.source=tada" --filter "metadata.status=completed" --limit 200
    ```
- **Never use the operator's admin key** (`~/memogarden/.env`) for agent
  work — it is unbound and collapses all attribution into the username.

## Developing MemoGarden (contributor)

**Workspace**: `~/memogarden/` is a multi-repo workspace. Every sibling
directory has its own git history — check `pwd` and `git status` before
committing (see AGENTS.md for the full rules).

**Testing** (always `run_tests.sh`, never ad-hoc pytest):

```bash
./memogarden-api/run_tests.sh --tb=no -q 2>&1 | tail -7     # summary only
./memogarden-system/run_tests.sh
./memogarden-client/run_tests.sh
```

**Agent worktrees** — the repos have poetry path dependencies, so a worktree
must MIRROR the sibling layout or nothing installs:

```bash
mkdir -p ~/wt/memogarden
git -C ~/memogarden/memogarden-system worktree add ~/wt/memogarden/memogarden-system -b feat/<slug>
git -C ~/memogarden/memogarden-api worktree add ~/wt/memogarden/memogarden-api -b feat/<slug>
ln -s ~/memogarden/memogarden-utils ~/wt/memogarden/memogarden-utils   # unmodified deps
ln -s ~/memogarden/scripts ~/wt/memogarden/scripts                     # run_tests.sh needs ../scripts/test_entrypoint.sh
ln -s ~/memogarden/schemas ~/wt/memogarden/schemas                     # schemas/ moved to the root repo (2026-11); system/schemas.py walks up to <workspace>/schemas/sql
awt register --path <wt> --task "<task>" --agent zcode
```

Then `poetry install` inside each worktree (fresh venv per worktree) — OR
skip it: since the 2026-11-30 runner fix, `run_tests.sh` is
worktree-aware and runs worktree code through the PRIMARY checkout's
Poetry venv (worktree-first PYTHONPATH). memogarden-system worktrees
additionally need `git submodule update --init system/schemas/memogarden`
(the schema gitlink is empty in a fresh worktree — found live 2026-11-30;
a workspace schemas symlink alone does NOT satisfy the loader, which
searches the submodule mount first).

**Deploy** (service runs from the MAIN checkouts, not worktrees):

```bash
git -C ~/memogarden/memogarden-system pull origin main
git -C ~/memogarden/memogarden-api pull origin main
systemctl --user restart memogarden        # user unit — plain systemctl won't find it
curl -s -o /dev/null -w "%{http_code}\n" http://127.0.0.1:8600/health   # expect 200
```

A deploy is only done when the restart + health check above both ran —
an un-restarted deploy is an undeployed one. **Single-user reality
(2026-11-22): there is no staging environment — prod
(operator.ngjunsiang.me → 127.0.0.1:8600) doubles as the test
environment.** Keep main deployable, verify on prod immediately after
restart, and treat operator feedback there as the acceptance gate.

⚠️ **If auth starts returning 500 after a deploy**: the service venv has
stale non-editable package snapshots shadowing the repos. Diagnose:

```bash
~/memogarden/memogarden-api/.venv/bin/python -c "import system; print(system.__file__)"
# must resolve to ~/memogarden/memogarden-system/system/__init__.py
```

If not: `cd ~/memogarden/memogarden-api && .venv/bin/pip uninstall -y
memogarden-system memogarden-utils && poetry install`, then restart.

**Live system facts**: server = gunicorn user unit `memogarden.service` on
`127.0.0.1:8600` (loopback only); data = `~/.local/share/memogarden/{core,soil}.db`;
ingestion = `memogarden-ingest.timer` (hourly) poking `POST /api/v1/providers/run`,
gmail provider executes in-process; agent key custody =
`~/.config/memogarden/agents.d/` (external to memogarden — agents are an
external concern).

**GitHub**: org `memogarden`; squash-merge PR convention (`(#N)` suffix);
`gh auth switch --user ngjunsiang` at session start (active account flips
to `nycomp` between sessions).

## Master copy

This file's master lives in `~/memogarden/memogarden-client/skills/memogarden/SKILL.md`
(versioned with the CLI). Installed copies at `~/.zcode/skills/memogarden`
and `~/.agents/skills/memogarden` are symlinks to it — edit the master, not
the links. Last verified against the deployed system: 2026-12-12.
