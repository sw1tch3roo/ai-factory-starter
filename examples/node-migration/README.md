# Node.js and npm migration adapter

The owner approves a target pair, an exact project list and the migration policy together. The service checks the pilot before it opens the remaining waves. For supported changes, a separate reviewer process checks the evidence and the host records its decision before sending a local team package.

## Run the offline demo

Use Python 3.12 or later on macOS arm64, the approved Factory 1.0.1 bootstrap and archive, and the pinned Node 22.24.0 and 24.24.0 bundles with their included npm 10.9.9 and 11.21.3. Set absolute paths for `APP`, `DATA`, `BOOTSTRAP`, `RELEASE`, `BASE_BIN` and `TARGET_BIN`. Start with a new data directory and a temporary HOME, TMPDIR and cache. The synthetic catalog needs a date within the fixture support window.

```sh
migration() {
  python3 -IB "$APP/cli.py" --root "$DATA" --bootstrap "$BOOTSTRAP" --release "$RELEASE" "$@"
}
migration demo --installation fictional-work --base-bin "$BASE_BIN" --target-bin "$TARGET_BIN"
migration select
migration discover
migration decide-pair --campaign "$CAMPAIGN" --decision approved
migration watch --passes 5 --interval 1
migration status
migration handoff --operation "$OPERATION"
```

Use the ID from `discover` for `CAMPAIGN`. The default scope produces three local packages across the pilot and subsequent waves. The baseline failure, current project and empty test suite produce project outcomes without a package. One owner approval covers the ordinary packages. The service runs one wave per pass and checks projects serially.

Use a different data root and installation ID for each installation. The CLI is a single-user demo with fixed owner and operator actions. A principal supplied by a trusted application is required for manual review and executor submission.

## Publish release snapshots

The host's trusted publisher validates the origin of the official responses before passing them to the offline mirror. Place the Node distribution index, Node release schedule and npm metadata in a local publisher directory as `node-index.json`, `node-schedule.json` and `npm-metadata.json`. The npm response includes `dist-tags` and `versions`. The demo seeds those three files with synthetic records.

```sh
python3 -IB "$APP/mirror.py" --root "$DATA" --source "$PUBLISHER_INPUT" \
  --provider fixture-release-publisher --sequence 2 --observed-on "$(date +%F)"
migration cycle
```

The atomic publication records the configured publisher identity, sequence, observation date and content hashes. Give only the trusted host and publisher write access to the installation and mirror files. The publisher owns origin verification and downloads.

An unavailable, expired, mismatched or rolled-back snapshot prevents further issuance. The journal retains the last successfully checked usable publication, even when its content matches an earlier publication. The API marks it stale while the source is unavailable. A content change in the feed, project scope or policy requires a fresh owner decision, as does plan expiry. The adapter requires an eligible LTS build and a pinned local npm matching the selected tag. The actual Node binary must satisfy the published and installed npm requirements. Discovery lists newer catalog versions without approved tools separately.

The host can schedule publication and call `cycle` from its own service. `watch` lets an existing local process repeat the same pass.

## Checks and supported files

The verifier requires the exact workflow. It checks the actual Node and npm versions and runs the workflow's `npm ci` and Node test commands on fresh copies. The dependency fixture declares `--install-links` alongside a matching lockfile. Each copy has its own HOME, temporary directory, cache and npm prefix. Seatbelt blocks network access, outside file reads and writes, and unrelated executable launches during Node and npm commands. The hosted CI setup steps need a separate infrastructure check.

| Files | Supported scope |
| --- | --- |
| `package.json` and `package-lock.json` | Exact Node/npm pins, object-form `devEngines`, a matching v3 lockfile and at most the single reviewed local dependency. |
| Runtime and CI | Exact `.node-version` and `.nvmrc` pins and the required workflow variant for the fixture. |
| Source and tests | Reviewed synthetic source. The recipes cover `util.isBoolean` and one local dependency proven to fail on the target. Tracked test bytes stay fixed. |

An isolated project refusal carries a reason and allows later waves to continue. A failed pilot or common runner failure stops the rollout. Workspaces, native addons, registries, lifecycle-dependent checks, other runtimes and arbitrary workflow commands require separately reviewed integration.

## Review and recovery

The trusted host starts an independent reviewer process with its own temporary HOME, working directory and cache. The reviewer reads the current project and pinned configuration, checks the approved scope and versions, rebuilds the exact patch and reruns the baseline, target and any required fix. Its response binds the packet, artifact and verification hashes. Factory repeats its normal checks when recording the decision and before the write. The reviewer process has no action namespace or caller-selectable identity.

Manual mode uses `policy.review_mode: "manual"` in the owner configuration. The bounded `util.isNumber` example needs an authenticated executor to submit a restricted proposal and a different authenticated reviewer to decide it. In automatic mode an executor result waits with `review_required`.

A final `rejected` review closes that project as `blocked_review`. Subsequent waves can proceed after an individual rejection. A pilot rejection blocks the rollout. A reviewer can attach a `shared_issue` identifier to a rejection. When two projects in the current campaign report the same identifier, the service returns `shared_failure` before starting another wave.

Both `cycle` and public `deliver` use the same wave gate. Factory checks the approved campaign, the current pilot and the preceding waves before writing to the inbox. Changing a pilot's files invalidates its old result until the updated pilot passes. An approved packet in a later wave still needs an open gate.

| Path under the data root | Contents |
| --- | --- |
| `instance.json`, `mirror.json`, `projects/` | Owner policy, current offline publication and source snapshots. |
| `journal.sqlite3` | Release pin, prior usable mirror, campaigns, attempts, artifacts, reviews and intents. |
| `team-inbox.sqlite3` | Local team packages and receipts. The receiver checks the Engine proof and the durable intent and approval on accept and read. |

The next pass reconciles a pending intent before starting more work. To look it up yourself, use `migration reconcile --task "$TASK" --operation "$OPERATION"` with the IDs from the original intent. Reconciliation remains available after the plan changes. It reads the original outcome without sending another package. If Factory reports `adapter_changed`, reconcile using the archived adapter that created the intent. Keep the journal and inbox together.

An approved recipient change creates a distinct task and requires its own verified delivery. The service credits an existing delivery only after verifying the exact receipt and confirming that its recipient, project, source revision, pair and patch match the approved scope. Completed receipts from the previous task-ID format are checked the same way. The original operation stays in the history. `delivery_conflict` holds progress if a recorded receipt or its content fails that check.

A final `not_applied` receipt appears as `retry_required`. Restore the original materials and confirm the receipt with `reconcile`. When the wave is eligible, run `migration retry --task "$TASK" --operation "$OPERATION"`. This schedules a fresh check under the approved campaign. Automatic review checks the new packet on the next pass. Manual mode waits for a new reviewer decision. A successful write gets a new operation ID. Repeating the same retry request leaves its original scheduling decision intact.

Use `migration retry --task "$TASK"` after correcting a common runner failure. `handoff` exports a package by operation ID. A company transport needs its own authenticated inbox and durable receipts. This example uses the local journal to verify receipts and final declines.

## Connect a browser host

Start a fresh Python process with the adapter source on a trusted import path. Resolve installation IDs to owner-approved paths server-side. Authenticate the principal before dispatch and keep a separate principal for the owner, operator, executor and manual reviewer. Browser request bodies contain action fields.

```python
from node_migration import register

with register(installation_root, bootstrap_path=bootstrap, release_path=release) as app:
    proposal = app.dispatch("discover", {}, actor=operator_principal)
    # Call from the authenticated owner's decision handler.
    decision = app.dispatch("decide-pair", owner_submission, actor=owner_principal)
    # Call from the operator's scheduled pass.
    status = app.dispatch("cycle", {}, actor=operator_principal)
```

| Action | Payload | Role |
| --- | --- | --- |
| `select` | `{}` | Owner, once per release selection |
| `discover`, `status` | `{}` | Registered principal |
| `decide-pair` | `{"campaign": id, "decision": "approved"}` | Owner |
| `cycle` | `{}` | Operator or its scheduled service |
| `deliver` | `{"task": id, "packet_hash": hash}` | Operator, within the open wave |
| `retry` | `{"task": id, "operation": declined_id}`, or task alone after a common runner failure | Operator |
| `review` | `{"task": id}` or task, `packet_hash` and `decision`. A rejection can include `shared_issue`. | Manual reviewer |
| `issue-proposal`, `record-proposal` | Task ID or `{"response": response}` | Executor within the reviewed fixture scope |
| `reconcile`, `handoff` | Task and operation IDs, or operation ID alone | Operator |

The local trusted publisher uses `mirror.publish(root, provider, sequence, observed_on, source)`. Keep this entry point outside the browser action dispatcher.

`status.waves` shows the current task and its matched `effect.intent.operation_id` when delivered. If Factory credited a receipt issued under the previous task-ID format, its intent may contain a different task ID. Use that original ID for reconciliation. `status.local_operations` and the `operations` list returned by a completed cycle include other campaigns' receipts.

## Run the checks

The tests use synthetic dates, local feeds and two preapproved real tool bundles. Provide the existing bootstrap and archive paths and fresh test directories.

```sh
env -i PATH="$PYTHON_BIN_DIR:/usr/bin:/bin" HOME="$TEST_HOME" TMPDIR="$TEST_TMP" \
  XDG_CACHE_HOME="$TEST_CACHE" NODE_MIGRATION_TEST_ROOT="$TEST_ROOT" \
  NODE_MIGRATION_BASE_BIN="$BASE_BIN" NODE_MIGRATION_TARGET_BIN="$TARGET_BIN" \
  NODE_MIGRATION_BOOTSTRAP="$BOOTSTRAP" NODE_MIGRATION_RELEASE="$RELEASE" \
  "$PYTHON_BIN_DIR/python3" -IB "$APP/test_node_migration.py" -v
```
