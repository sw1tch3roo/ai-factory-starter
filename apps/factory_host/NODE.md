# Node migration host API

Select **Node.js and npm migration demo** from the ready factory catalogue. It creates a private installation with fictional repositories and a local release mirror. The owner approves one campaign. While the HTTP host is running, it checks the pilot, processes the eligible waves and records verified packages in that installation's local inbox. Closing the browser or an HTTP connection does not stop it.

## Native prerequisites and local demo

Use macOS arm64 with a working `/usr/bin/sandbox-exec`, Python 3.12 or later, and the reviewed bundles listed below. The host checks the Node executable and npm installation bytes and runs each tool under Seatbelt to verify its actual version. Supply both `bin` directories explicitly. The demo never searches for an installed Node, downloads a bundle or writes to the global npm cache.

| Use | Node.js | npm |
| --- | --- | --- |
| Source for projects that need an update | 22.24.0 | 10.9.9 |
| Target and source for the already current fixture | 24.24.0 | 11.21.3 |

Use a private test directory, the approved Factory 1.0.1 bootstrap and archive, and an empty environment with a temporary HOME and cache. Set `SOURCE` to the absolute source root and `PYTHON` to the approved Python executable. The Starter template needs a numeric loopback fixture URL. Start the synthetic peer in a separate terminal, with the test directory as its working directory. Its first line gives the URL. Node uses no provider or model route.

```sh
"$PYTHON" -IB "$SOURCE/apps/factory_host/tests/test_host.py" peer
```

Set `DEMO_ROOT` to a new absolute directory inside your test space, and `BOOTSTRAP`, `RELEASE`, `NODE22_BIN` and `NODE24_BIN` to the supplied artifacts. Set `FIXTURE_ORIGIN` to the URL printed by the peer. Run both commands from `SOURCE` with the same data root.

```sh
PATH="$(dirname "$PYTHON"):/usr/bin:/bin" apps/factory_host/launch init "$DEMO_ROOT" \
  --bootstrap "$BOOTSTRAP" --bootstrap-sha 5f6aeecea243a2a80baf5b1d3f9b8e13ba701560bb4d913218ff769f85c3dfa7 \
  --release "$RELEASE" --release-sha 84be7155fa3839a25eb655d462223f54be41455118cab975ba68464a575af628 \
  --fixture-url "$FIXTURE_ORIGIN" --node-base-bin "$NODE22_BIN" --node-target-bin "$NODE24_BIN"
PATH="$(dirname "$PYTHON"):/usr/bin:/bin" apps/factory_host/launch serve "$DEMO_ROOT" --port 0
```

For an existing host, the local administrator registers the same two absolute paths as the private `host.json` `node_demo` array, selects the approved release, and grants the ready factory command and the allowed Node commands. With no registration, the catalogue shows an unavailable Node entry and Starter remains usable. `approved_node_bundles_required`, `unapproved_node_bundle`, `macos_arm64_seatbelt_required`, `node_python_312_required`, `node_adapter_not_approved` and `node_release_unavailable` identify the setup checks. A sandbox or subprocess fault can also report `node_check_unavailable`. The release catalogue uses synthetic LTS dates and a three-day mirror freshness window. An expired or unverified pair remains blocked.

## Requests for the wizard and instance

Use the existing [owner API](WIZARD.md) bearer, same origin and durable command envelope. The commands below are the HTTP contract for a client implementing the ready factory panel.

1. Pair using `POST /api/v1/pair` with a fresh code from the server. Read `GET /api/v1/wizard`. In `ready.adapters`, match `id: "node_migration"` and render `title`, `demo`, `available`, `reason`, `catalog`, `projects` and `pilot`. `ready.templates` lists eligible parent installation IDs. Pick distinct projects with `clean` first. The remainder are processed in their selected order.
2. Read the parent control version from `GET /api/v1/state`. Send `wizard_install_ready` to that parent. Its current version applies even when the parent is paused.

   ```json
   {
     "id": "node-create-1",
     "installation": "routes",
     "version": 1,
     "expires_at": 1798761600000,
     "action": "wizard_install_ready",
     "args": {
       "adapter": "node_migration",
       "catalog": "offline-node-fixtures",
       "projects": ["clean", "baseline", "dependency", "boolean", "current"]
     }
   }
   ```

3. Read `GET /api/v1/commands/node-create-1` until terminal. Use its `result.id` in state. Render the discovered target and source pairs, project IDs, teams and wave membership before asking for approval. Wait for `phase: "awaiting_pair_decision"` and an unblocked `status.campaign`. Send one `node_approve` containing exactly that campaign ID.

   ```json
   {
     "id": "node-approve-1",
     "installation": "<result.id>",
     "version": 1,
     "expires_at": 1798761600000,
     "action": "node_approve",
     "args": {"campaign": "<status.campaign.id>"}
   }
   ```

Replace the example deadlines with `Date.now() + 120000` or a shorter future deadline. Use a new command ID for a new action. The same canonical body and ID replay the stored result without rerunning the command. `GET /api/v1/commands/<id>` recovers a lost response. When a restart leaves `outcome_unknown`, reread the installation or the catalogue before taking action. An interrupted creation may leave an unclaimed exercise at `ready.installations` with status `preparing`. The host does not start it on restart. A new explicit create uses a separate directory.

Set `ORIGIN` and `TOKEN` from the local pairing and save the command JSON in the private file named by `$REQUEST`.

```sh
curl --noproxy '*' -fsS -H "Authorization: Bearer $TOKEN" "$ORIGIN/api/v1/wizard"
curl --noproxy '*' -fsS -H "Authorization: Bearer $TOKEN" -H "Origin: $ORIGIN" \
  -H 'Content-Type: application/json' --data-binary "@$REQUEST" "$ORIGIN/api/v1/commands"
curl --noproxy '*' -fsS -H "Authorization: Bearer $TOKEN" "$ORIGIN/api/v1/state"
```

## What to display

| Field | Use |
| --- | --- |
| `control.version`, `control.revoked`, `phase` | Address actions and show whether the exercise is awaiting approval, running, waiting, blocked, complete or revoked. `status` is null during startup or when the check is unavailable. |
| `campaign_binding`, `diagnostic` | The last campaign ID verified by this host and the current diagnostic error, if any. Use the binding for an addressed revoke when live diagnostics are unavailable. The binding survives restart. |
| `operations` | The latest readable `local_operations` and `pending_receipts` for this installation. Use this field when live campaign status is unavailable. It is null if the journal cannot be read. |
| `status.campaign.mirror` | Show the trusted publisher, publication sequence, date and freshness. An unavailable or stale mirror can include `last_usable` for reference. It cannot authorize work. |
| `last_usable_publication` | Last usable mirror publication observed by this installation, kept across host restart for display. The current campaign determines whether work is allowed. |
| `status.campaign.releases` | Show the selected actual Node/npm pair, the approved actual versions and any `latest_catalog_lts_without_tool`. An unregistered newer bundle is information only. |
| `status.campaign.scope`, `decision`, `blockers` | Show projects, source pairs, teams, pilot and owner decision. A new campaign ID with an empty decision needs fresh approval. |
| `status.waves` | Wave zero is the pilot. Later entries are the remaining waves. Use the first unsettled wave and its project statuses to show progress. Display refusal reasons and the project's current effect, if present. |
| `status.pending_receipts`, `status.local_operations` | Show unresolved original operation IDs and the history of packages accepted by this instance's inbox. To decide whether the current project is delivered, read its entry in `waves`. |
| `status.usage` | The supported deterministic repairs use zero model handoffs. Show the independent review and actual offline verification from the packet. |

Refresh state on `node_changed` or `ready_factory` from `GET /api/v1/events?after=<cursor>&wait=1000`, or poll state directly. The event feed does not start work. One refused nonpilot project can leave the next wave eligible. A failed pilot, shared failure, changed campaign or unresolved operation can suspend new sends. A team change requires a new campaign even if the pair is unchanged. A clean mirror republication with the same contents updates the publication sequence without clearing a valid decision or reissuing an accepted package.

## Read packages and recover

Send these actions to the ready installation using the same command envelope and current control version.

| Action | Exact `args` | Effect |
| --- | --- | --- |
| `node_handoff` | `{"operation":"<local operation ID>"}` | Read the exact local package with its intent, recipient, plan, diff, packet, evidence and independent decision. A historical package remains available under its original operation. |
| `node_reconcile` | `{"task":"<task ID>","operation":"<pending operation ID>"}` | Look up the original pending operation without sending it again. This also works after host revocation. |
| `node_retry` | `{"campaign":"<current ID>","task":"<task ID>","operation":"<declined operation ID>"}` | Retry only after the adapter confirms that exact send was declined and the source and eligible wave allow recovery. Fresh checks and review can produce a new operation. |
| `node_retry` | `{"campaign":"<current ID>","task":"<task ID>"}` | Ask the adapter to retry a recorded shared check failure once its cause has been fixed. |
| `node_retry` | `{"campaign":"<current ID>","task":"<task ID>","packet_hash":"<refused packet hash>"}` | Schedule one fresh verification and independent review for a temporary source mismatch in the eligible wave. Restore the exact previously checked inputs first. |
| `node_revoke` | `{"campaign":"<campaign_binding>"}` | Stop future passes for this exercise. The host checks the last trusted campaign binding and current control version without running native diagnostics. Revocation is recorded on disk and survives restart. |

For a temporary review refusal, display the reason and offer the packet-addressed retry when the wave entry is `review_required` with `recheckable: true`. The previous verification and refusal remain in the journal. The eligible task can use this route once per campaign. The host schedules a new verification and the independent process must approve its new packet before delivery. If inputs still differ, the campaign or packet is stale, the refusal was final, or an earlier wave or pending receipt blocks progress, the request fails. A terminal response with `status: "recheck_scheduled"` reports scheduling only. Follow the wave to see the result.

After requesting revocation, keep showing the operation as pending while the command result is `accepted`. Confirm revocation only from the durable control record. `control.revocation.campaign` records the addressed campaign. `control.revocation.in_flight` is null when no pass overlapped the request. It can report `finished_before_revocation` with accepted and pending operation IDs, or `outcome_unknown` when the pass could not be observed. A pass already in progress can finish before revocation is recorded. Revocation prevents later passes and leaves existing receipts intact. Read or reconcile pending operation IDs separately.

`stale_campaign`, `campaign_binding_unavailable`, `stale_task`, `unconfirmed_decline`, `pending_operation_required`, `node_retry_unavailable`, `node_recheck_unavailable` and `node_exercise_revoked` require reading current state before showing another action. An unknown receipt is never retried as though it were an authoritative decline. Keep its original ID for reconciliation. With the host running, the adapter also reconciles pending operations on its normal pass. A pending intent recorded by an older adapter fingerprint must be reconciled with that exact reviewed adapter if the Engine returns `adapter_changed`.

The HTTP owner can approve the campaign and operate the exercise. The API has no reviewer, executor, direct-delivery, path or command input for Node. The native adapter runs independent checks for the reviewed recipes. The fixture requiring a separate repair author is absent from the catalogue because this host has no approved Node author route. Use the adapter's trusted local workflow for such exceptions. Inbox acceptance records a verified package for a fictional team. It performs no merge, deployment or external delivery.

## Register another controller

A repository maintainer can register another trusted controller in `ready.CONTROLLERS` with its own actions, descriptor, selection validation, preparation and instance opening. Its instance supplies `snapshot`, `dispatch`, `stop` and a controller for serial commands. A private host configuration must explicitly grant its actions. The ready catalogue does not accept plug-in code, script text, executable names or arbitrary project roots from HTTP. Generated rule trials still use the existing draft workflow.
