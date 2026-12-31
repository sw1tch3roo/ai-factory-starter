# Registered OSS Contributor

The Starter host can attach a separately provisioned OSS Contributor factory. The OSS process uses the approved OSS CLI and the foreground hosted controller. It binds to the same verified Factory 1.0.1 bootstrap and release as Starter. Its own profile, queue, repository decisions, spend, and result store remain authoritative. The host stores command IDs and replayable observations.

## Provisioning

Start with the [local host setup](README.md#start-a-starter-instance). The host owner registers an OSS entry in the private host configuration before serving. The browser sends a registration ID. Registration, source updates, and profile provisioning are local operator tasks.

The registration root must be an existing private directory owned by the host user, with no symlinks in its path. Put the approved OSS source tree in `source` and the dedicated OSS profile in a sibling directory. Use a separate root for each registration. Use the OSS profile format specified by the accepted source. A source fingerprint mismatch or an unsupported host sandbox makes the catalog entry unavailable. The adapter has been exercised on macOS with Seatbelt.

An example private `host.json` fragment follows. Replace the absolute root and the example identity with the approved values for that deployment.

```json
{
  "oss_catalog": {
    "example": {
      "root": "/absolute/private/oss-installation",
      "profile": "oss-openclaw-example",
      "owner_id": 12345,
      "projects": {"example/repo": 123},
      "fixture": null
    }
  }
}
```

Use the identity accepted by the OSS CLI. Set `permissions` explicitly for `wizard_install_ready` and only the required `oss_*` commands. Serve one host against the registered OSS state. The selection precondition is serialized by that host. Stop the host before editing the same selection settings directly through the CLI.

The worker starts with a private home, no inherited credentials, a process allowlist, and no networking. The approved source and release are read-only to the worker. File writes are scoped to the registered OSS state, profile, and per-call scratch. The demo pins a synthetic driver and test Node binary. Provision its source, dedicated profile, sealed fixture directory, and approved Factory boot and release before registering it. The shipped server does not start an OSS watch, discover or launch models, or call an external forge when opened. A normal registration with `fixture: null` has no paid execution path.

## Attach and observe

Pair as described in the [host README](README.md#pair-and-reconnect). Check `GET /api/v1/wizard`, where `ready.oss` exposes availability, refusal reason, registered IDs, approved projects, and execution mode. `ready.adapters` includes OSS only when a registration is available. An absent registration reports `oss_registration_required`. Starter and Node keep their existing catalog entries.

An entry in `ready.oss.registrations[]` can include `"example_key":"synthetic-parser-10"`. The attached OSS installation exposes the same optional field in `GET /api/v1/state`. Use the example's display name only when that key is present and the visible task is `example/repo#10`. The host checks the sealed fixture's file bytes and modes and the exact registered synthetic owner and repository. A registration label or the selected execution mode is insufficient. Missing or mismatched evidence leaves the field absent. The field confers no permission and requires no new registration option.

Send `wizard_install_ready` against the Starter template installation with this exact `args` object:

```json
{"adapter":"oss_contributor","catalog":"registered-oss","registration":"example"}
```

Retain the returned installation `id`. Look up its control version in `GET /api/v1/state`. Use that ID and version on each OSS command. Each command uses the [host envelope and deadlines](README.md#api-and-navigation). For example, send this command body to `POST /api/v1/commands` after supplying the current installation, control version, and a fresh deadline in Unix milliseconds:

```json
{
  "id":"oss-queue-1",
  "installation":"ready-0123456789abcdef",
  "version":1,
  "expires_at":2000000000000,
  "action":"oss_queue",
  "args":{"issue":"https://github.com/example/repo/issues/10","priority":50}
}
```

Read `GET /api/v1/commands/oss-queue-1` to obtain the OSS task ID. The issue URL is an identifier validated against the registration. It does not become a filesystem path or a request made by the host.

| Action | Exact arguments and result |
| --- | --- |
| `oss_status` | `{}`. Public factory summary, pinned Engine, selection and limits snapshots, experience state, and configured stage routes. A configured stage route is a choice from the profile. Treat actual activity as a separate observation. |
| `oss_queue` | `{issue, priority}`. Allowlisted issue URL and integer from -100 through 100. Returns task `id`, `priority`, and `status`. |
| `oss_activity` | `{}`. OSS timestamps, phase, agent ID, assignment, address, and public hint receipts where present. A missing or stale observation does not establish delivery. Use `target.id` and `target.attempt_id` when `can_hint` is true. Task-level pause is unavailable. Factory-level pause is a separate command. |
| `oss_task` | `{task}`. OSS task status, phase history, outcome, calls, tokens, evidence and permitted private drafts where present. Render drafts as text only. |
| `oss_handoff` | `{task}`. Factory handoff mode, request and packet IDs, spend unit, spend, reservation, verification, and decision when known. A publication intent may have no receipt. |
| `oss_run` | `{task, routes_revision, executor_revision, confirmed:true}`. Use the full route revision from `oss_status`. Starts the pinned exercise for the one eligible queued task. A successful command schedules work. Read `oss_work` events for the outcome. |
| `oss_pause`, `oss_stop`, `oss_resume` | `{confirmed:true}`. Apply the hosted controller operation and increment the host control version. Pause and stop close admission. An accepted stop does not establish interruption of a model call. Resume enables a later admission and does not launch anything itself. |
| `oss_selection` | `{expected_revision, settings, confirmed:true}`. Use the revision returned by `oss_status.selection`. The product validates the settings before saving. |
| `oss_experience` | `{mode, confirmed:true}`. Choose `on`, `off`, or `clear`. Returns the product's resulting experience state. |
| `oss_results` | `{}`. The OSS CLI's four-week result report, including unknowns, coverage, and separate cost categories. |
| `oss_rights_status` | `{}`. Only `owner_id`, `repo_id`, `policy`, `revision`, `autonomous`, `decision`, and `actions` for each matching record. |
| `oss_rights_decide` | `{project, owner_id, repo_id, policy, expected_revision, actions, confirmed:true}`. Use the displayed identity and permission revision. `actions` can contain `open` and `update`, or use an empty list to revoke. This records an owner decision through the OSS CLI. |
| `oss_hint` | `{id, attempt_id, text}` using the exact target of `oss_activity`, or the saved draft form below. The initial receipt may say `queued`. Follow the matching receipt through `oss_activity.hint_receipts`. |
| `oss_limits` | `{expected_limits_revision, quota_stop, confirmed:true}` using `oss_status.factory.control.limits_revision`. The threshold means percent remaining. |
| `oss_routes` | `{expected_revision, selected, confirmed:true}`. Supply one approved executor ID per role from `oss_status.executors.allowed`. Route changes require an idle scheduler. |
| `oss_retry` | `{id, confirmed:true}`. Stop and wait for the pass to finish first. OSS validates the exact skipped, pre-model candidate. The retry leaves the installation stopped. |
| `oss_discover` | `{}`. Schedules an ordinary pass after OSS returns `requested`. The synthetic discovery pass requires an empty eligible queue. |
| `oss_pass` | `{executor_revision, confirmed:true}`. Explicitly schedule an ordinary pass on the demo's empty queue, including after a saved discovery request survives a restart. |

Selection settings follow the OSS contract. Read the current settings, edit the relevant fields, then confirm. For example, `"languages":{"js":"JavaScript","go":"Go"}`, `"min_stars":500` and `"preferred_projects":{"example/repo":"js"}` allow two languages, lower the star minimum and give one project priority. Project keys must be approved by the host owner. Preserve unrelated fields unless the owner changes them. A stale revision returns `oss_selection_changed`.

For a permission confirmation, show the exact project name from the registered scope, account and repository IDs, policy fingerprint, requested actions and current decision. The revision changes after grant or revocation. Reject an absent, ambiguous or stale binding. A grant is one prerequisite. It does not mark any package ready for submission. The installation reports `write_readiness: "external_transport_unavailable"`. The host exposes no publish, public comment, raw command, verifier override or model-generated permission action.

See the public [host errors](README.md#resolve-an-interrupted-client-request) for HTTP admission. A command accepted for execution can later fail with `oss_scope_denied`, `rights_stale_decision`, `confirmation_required`, `oss_selection_changed`, `oss_guarded_runner_required`, `oss_routes_changed` or another recorded product refusal. A physical channel loss may instead yield `outcome_unknown`.

## Follow a run across reconnects

Use the common event feed cursor. An `oss_work` event identifies the installation, scheduling command ID and OSS task. Its state can be `scheduled`, `started`, `observed`, `refused` or `outcome_unknown`. `observed` carries the actual task and shared handoff observations. Use `oss_activity` and `oss_task` for phase and role progress. A worker process starting does not by itself establish that a model call started.

If the client loses its reply, look up the same command ID and resume reading events. Sending the identical command returns its existing receipt. A changed payload with the same ID returns a conflict. After a service interruption, a run without a terminal event remains unknown and is not started again. Read `oss_handoff` and `oss_task` before deciding what to do next. Factory handoff units and OSS token costs are different measures. Token reservations, charged tokens, measured tokens and missing owner time remain separate. Zero external results are valid for a local exercise.

## Private OSS hint drafts

Use the paired owner's bearer and the existing local launch header and same-origin rules. Send `Content-Type: application/json` with PUT and DELETE. The draft is tied to that owner, the registered installation ID, and the OSS task ID, attempt ID and agent `phase` from the same `oss_activity` observation. Use that full address in `/api/v1/oss-hint-drafts/<installation>/<task>/<attempt>/<phase>`. Keep the address with the draft editor while the page is open. After a reload, ask the host for the draft at the same address. Never carry text from an earlier address into the live editor for a different phase or attempt.

| Method | JSON body | HTTP 200 response |
| --- | --- | --- |
| `GET` | None | `{"text":null,"revision":0,"sendable":false}` for a previously unseen inactive address. The response contains the saved text, if any, and the current attempt-wide revision. |
| `PUT` | `{"revision":0,"text":"Check the synthetic regression."}` | The saved text and the new revision. Up to 500 characters. Use the revision returned by the previous read or write. |
| `DELETE` | `{"revision":1}` | `text:null`, the resulting revision and current `sendable`. This clears only the addressed phase. |

`sendable` reflects an observation of the original controller's current eligible target. The phase can end before the next request. A read still returns the owner's saved text after the phase or process ends. Keep it readable at its original address and offer an explicit discard. Disable sending or editing that draft as part of the live conversation. Saving, reading and discarding drafts never send advice to the agent. Draft text stays out of state, events, URLs and logs.

Wrong ownership or missing hint permission returns `403 conversation_denied`. An invalid address or body returns 400. A conflicting revision returns `409 draft_changed`. Read the current revision and let the owner resolve the conflict. A save to a phase that is no longer eligible returns `409 stale_address`. A failed live lookup can return `503 hint_target_unavailable` on save. Reads and deletes can still return the stored draft with `sendable:false` when live status is unavailable.

To send a saved note, use the same `oss_hint` command with the exact task, attempt, phase and editor revision:

```json
{"id":"<target.id>","attempt_id":"<target.attempt_id>","draft":{"phase":"triage","revision":2}}
```

The host reads that owner's saved text and records the command in one transaction. It rejects a changed revision or missing text with HTTP `409 draft_changed` before recording a command or sending anything. Leave the editor text intact and let the owner decide whether to load the saved version. A fresh submission requires an explicit action. Clients that send `{id, attempt_id, text}` directly keep their existing behavior.

Admission advances the attempt's draft revision, fencing older edits and deletes. The accepted command keeps its phase and revision in its receipt and dispatches the text read at admission. The host checks the phase again before dispatch. OSS chooses the next eligible step under its existing attempt-level contract and reports the stage that actually took the note. Follow the exact command ID and the OSS receipt for delivery. A queued receipt confirms neither delivery nor its stage. Display the saved editor text as a private draft even after a send. It can change independently of an earlier receipt.

A replay with the same command ID and envelope returns the original result after later edits, deletion or restart. A changed envelope with that ID is rejected. Reload never sends a draft, and a receipt never clears one. After the stage ends, the draft remains readable and can be discarded at its known address. A fresh tab without the address cannot list it.

### Failed admission and lost responses

For `oss_hint`, `wizard_revoke` or `wizard_interrupt`, a received HTTP `403 conversation_denied` means the host rejected that command before recording it. Show the denial. If the HTTP response is lost or times out, the outcome remains unknown. Read `GET /api/v1/commands/<id>` using the original command ID. A `404 unknown_command` before the original deadline is not proof that the POST never arrived. Follow the [command recovery procedure](README.md#resolve-an-interrupted-client-request) to resolve or close that ID. A recorded attempted interruption can fail as unsupported. An accepted revoke can discard the eventual response without interrupting its executor.

## Run the isolated demonstration

Use the accepted OSS source package, the supplied offline exercise pack, the approved Node test binary and the four release environment variables from the host README. Prepare a fresh temporary home and scratch directory. Unpack both source archives into separate directories. With those directories and the exercise archive supplied as variables, run:

```sh
python3 -IB "$STARTER/apps/factory_host/tests/oss_compose_fixture.py" "$OSS_REPLAY_TOOLS" "$SCRATCH/fixture"
python3 -IB "$STARTER/apps/factory_host/tests/oss_probe.py" "$STARTER" "$OSS" "$SCRATCH/fixture" "$TEST_NODE"
```

The probe starts two physical local processes for the host and its Starter loopback fixture. Each OSS worker runs with networking denied. A scheduled pass holds its hosted controller in one worker process until it finishes. It attaches two isolated OSS registrations, exercises one real OSS candidate through guarded synthetic role replies, reopens its receipts, and compares the HTTP observations against the OSS CLI. It also checks grant and revoke against synthetic repository policy. External publication is outside this demonstration.

## Controls, choices, and receipts

All commands use the installation and version from the owner host. For attachments, the host matches the registration and source fingerprint. A browser cannot submit a local path, account substitution, executable or model text as an executor choice. Each command ID maps to a stable OSS request UUID for that installation. Use a fresh command ID for a new action. An exact HTTP replay returns the original host receipt.

An operator can offer a 40% quota threshold while showing the actual value of 70% on a new profile. Send a confirmation only after the operator approves it. A stale limits form returns `limits_changed`. Changing the quota does not change the other limit values.

Example arguments for the command envelope:

```json
{"expected_limits_revision":"<revision from oss_status.factory.control>","quota_stop":40,"confirmed":true}
```

```json
{"expected_revision":1,"selected":{"main":"fixture-main-alt","implement":"fixture-builder","review":"fixture-reviewer"},"confirmed":true}
```

```json
{"id":"<target.id>","attempt_id":"<target.attempt_id>","text":"Check the synthetic regression."}
```

The next pass captures the saved executor revision. `oss_work.result.applied_executors` records the tuples resolved by the selector under the OSS role guard. A resolved tuple is a selection for a turn. Model usage and a verified result come from separate OSS observations. The model string is the configured fixture route, and the selected executable produces synthetic replies. Live execution would require a trusted guarded executor, admission and spend controls, process confinement and approved upstream transport.

Treat a queued hint as pending until the receipt with the same task, attempt and request UUID reports `delivered`. Display `hint_unavailable`, `hint_pending`, `expired` and `discarded` separately. The active pass does not accept a change to its selected executors. It closes the hosted context before the next pass can apply a new revision. Operator pause and stop can clear pending hints and search requests.

A `requested` discovery receipt establishes registration. Later read `oss_status.factory.last_discovery` or the pass event for the installation's latest search observation. It has no request ID. Cooldown, pause, quota holds and a failed pass can leave the observation unchanged. A saved request can be consumed by another explicit pass after resume. An exact replay leaves the original acceptance receipt intact. The host always calls `run_once()` with its default options.

The four-week results retain costs, time coverage and unknowns from OSS. A local verified package does not count as an external merge. Viewer permission data stays in `oss_rights_status`, separate from agent advice, and revocation uses the approved CLI even when the fixture cannot start another pass.
