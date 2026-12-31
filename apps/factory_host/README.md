# Local Factory host

The host runs Factory 1.0.1 and the addressed session service behind an owner-only API on `127.0.0.1`. Switchyard is its built-in browser console. The service owns work after a tab closes. Run a separate private instance for each deployment.

## Start a Starter instance

Use Python 3.11 or later on a POSIX host. The launcher runs in the foreground and prints the address and a one-time pairing code. Start it from a shell you control. The command needs an explicit instance directory and an approved release. The example expects an owner-provisioned offline Ollama-protocol fixture with model `starter:local`. Use a numeric loopback address for that fixture. In the isolated test environment, run the fixture from a separate empty temporary directory. It prints its origin.

```sh
python3 -IB "$SOURCE/apps/factory_host/tests/test_host.py" peer
```

Set `SOURCE` to the reviewed source directory and `FIXTURE_ORIGIN` to the printed `url`. The fixture holds each author task until its corresponding `release-route-return` or `release-route-control` file appears in the fixture's working directory, or for up to six seconds. To see both reservations, resume the instance, open an author session for each task and submit both idle addresses before releasing the two fixture gates. The host integration test runs this sequence automatically through HTTP and verifies both candidates against the actual Factory release.

```sh
apps/factory_host/launch init "$INSTANCE" \
  --bootstrap "$FACTORY_BOOTSTRAP" --bootstrap-sha "$FACTORY_BOOTSTRAP_SHA256" \
  --release "$FACTORY_RELEASE" --release-sha "$FACTORY_RELEASE_SHA256" \
  --fixture-url "$FIXTURE_ORIGIN"
apps/factory_host/launch serve "$INSTANCE" --port 8765
```

`init` creates a fresh private instance with the Starter routing example and two independent task IDs. The copy of the baseline stays in `routes/product`. The host supports proposing routing tables, showing the checked candidate, and recording a review. Applying or publishing changes is outside this example. One process holds an exclusive lease for the instance.

## Pair and reconnect

Open the printed address and enter the code in the pairing form. The form sends it in a JSON request body. Treat the launcher's output as private. A code expires after ten minutes and one successful exchange consumes it.

An API client can pair from the same machine. Keep the pairing and session files in a private directory. Replace the example code with the value printed by your instance. The server never asks for a provider credential.

```sh
umask 077
origin=http://127.0.0.1:8765
# pair.json contains {"code":"the value printed by the launcher"}.
curl --noproxy '*' -sS -X POST "$origin/api/v1/pair" \
  -H "Origin: $origin" -H 'Content-Type: application/json' \
  --data-binary @pair.json > browser-session.json
python3 -c 'import json; print("Authorization: Bearer " + json.load(open("browser-session.json"))["token"])' > browser.headers
curl --noproxy '*' -sS "$origin/api/v1/state" --header @browser.headers
```

Pairing returns `201` with `token` and `expires_in`. Subsequent calls send the bearer token in the Authorization header. The built-in browser keeps the short-lived bearer in tab session storage for this origin. The server accepts it for eight hours or until it stops. A reload in the same tab can reuse it. After a server restart, use the new code. The journal and command IDs survive restart. A command left in progress by a crash is marked `outcome_unknown`. Inspect its original outcome before issuing any replacement work. Treat `pair.json`, `browser-session.json` and `browser.headers` as private credentials and remove them when finished.

The service checks the numeric Host header on every request, requires the exact Origin on POST, and rejects foreign Origin and browser fetch-site values. The owner grants command names in the private configuration. A bearer token identifies the local owner. The server does not grant CORS access and accepts credentials in headers or pairing bodies only.

## Use Switchyard

A new instance starts with work paused. Pair the browser, select a factory and choose **Allow work** in Settings. Return to Work, choose **Open session**, and select a role and task. Working sessions appear first. Each row shows the registered role, the task and the latest observed action. Select a session to see its turn, the active route, messages and evidence. On a phone, **Sessions** in the header returns to the same factory and filter. Use **Show earlier messages** at the top of a long conversation. Switchyard keeps your reading position as replies arrive.

For the Starter author, **Run check** sends a handoff. Optional advice goes to that handoff. **Edit goal** selects a product-supported queue and creates a task revision. Use **Change task** on an idle session to bind the new revision. Open **View checked result** to see the observed route and preservation checks. Approving or rejecting the candidate records the owner's decision after the service reruns the check. The Starter does not apply candidates to the product.

For a conversational role, send a message from the selected session. The activity feed shows delivery and the final reply separately. The session can accept a steer or stop request only when the active route supports it. A stop request remains pending until the executor reports its outcome. Use Settings for work access, budget warnings, model preferences and task goals. **Model for the next turn** is available on an idle session when the owner policy permits it. A choice on the same connection applies to one turn. A different connection needs an explicit **Open separate session** action. The new session has its own history and waits for input. The executor can refuse an advertised model when dispatch begins. **Details** shows the most recent executor confirmation alongside the next choice.

Open **Create factory** for the registered routing template or a bounded amount review rule. Set the roles and release, then run a trial. The evidence shows the proposed change, requested access and observed spend. Approve the exact revision before installing the factory. New factories start paused. To use the amount rule, allow work, set an amount in Settings and run an author check. Run an independent review in its own session before approving the author’s result. See [executor selection](ROUTES.md) and [the installation wizard](WIZARD.md) for supported parameters and roles.

Same-tab reloads restore the selected factory, filter, session and any unresolved command marker. Switchyard saves the text and model choice together in the private host journal for that session and task revision. If a saved choice can no longer be verified, choose a model before sending. After changing tasks, **Use earlier text** can copy a previous draft from the same session. Confirm a model for the new task before sending that text. Wait for **Draft saved privately** before closing or reloading a tab if the connection is interrupted. A restart requires the new pairing code. The same tab can restore its conversation and saved draft after pairing. A fresh browser workspace starts separately. If history cannot load while the service is online, use **Retry history** to restore the private thread and draft. Sending waits for that recovery. While a command outcome is unknown, check its receipt before starting replacement work.

## HTTP API

| Request | Successful result |
| --- | --- |
| `GET /` | Switchyard pairing and owner console |
| `GET /api/v1/wizard` | Setup templates and durable draft records for the [installation wizard](WIZARD.md) |
| `GET /api/v1/routes` | Approved executor options and scoped preferences. See [executor selection](ROUTES.md). |
| `GET /api/v1/state` | API version, local mode, approved release IDs and fingerprints, enabled commands and installations |
| `POST /api/v1/commands` | `202` with the new command ID and `status: "accepted"`. An exact replay returns `200` and the existing status |
| `GET /api/v1/commands/<id>` | `200` with the installation, original deadline, current status, result or error code |
| `POST /api/v1/commands/<id>/close` | `200` with the existing command, or `not_admitted` for an absent expired ID. This operation never dispatches work |
| `GET /api/v1/events?after=0&wait=500` | `events`, latest page `cursor` and current `head`. An empty page is valid |
| `POST /api/v1/console/thread` | Private owner messages, admission statuses and the current binding’s draft |
| `POST /api/v1/console/draft` | The effective draft revision, text and model choice after an ordered save |

State lists registered roles and route capabilities, exact session addresses, task versions, Factory pin and generation, approved Ollama model names and sizes where available, and locations relative to the instance root. `locations.installation` names the installation directory, `locations.product` points to its product source directory, and `locations.state` names the three SQLite files. Timestamps show when the host last polled sessions and task state. Treat those read views as snapshots. A command can still refuse stale state. Per-task budgets report the original unit, limit, confirmed spend, held reserves, remaining availability and attempts. The owner can set a warning threshold within the allowed range.

The event feed uses one durable, increasing sequence across the owner's installations. Fetch at most 100 events per page and pass the returned `cursor` as the next `after` value. A response with a gap or a `409 cursor_reset` requires refetching from a known valid cursor. Wait is in milliseconds, at most 2000. Event type `session` carries the original scoped 5A event. Event type `operation` reports host command status. `project_changed` includes the new version and the control change. Render event data as text. A provisional reply, a terminal answer, a verified candidate, an owner decision and a confirmed external effect describe different observations.

### Browser workspace

The console pairs with `previous_token` set to null or to its previous tab bearer. A fresh valid pairing code is always required. The server keeps the token digest in the instance journal and rotates it on successful continuation. The response field `resumed` reports whether the old workspace matched. An expired bearer alone cannot read the journal. Existing clients can continue to pair using only `code`.

Both console endpoints require the active paired bearer and a JSON body with `installation`, `session`, `generation` and `plan_version`. A draft write adds `revision`, `text` and an optional `choice`. The choice contains `route`, `connection`, `model`, `reasoning`, `provider` and the boolean `once`. Missing choices, including rows saved by older clients, require confirmation before the browser sends existing text. An empty draft can still hold a model choice. When no draft exists for the current binding, the thread can return earlier text from the same session and workspace for explicit reuse.

A draft-backed `submit` supplies `draft_revision` and the saved `route` for a one-turn override. The host checks the exact text, revision and route claim when admitting the command, then checks the configured model and dispatch permissions. A client that omits the draft revision cannot dispatch the same text from a draft with a saved model. The same command ID retains its original decision on replay. A successful handoff clears both text and choice for the submitted revision. Later revisions survive, including when the original HTTP response was lost.

Conversation text remains in the private host journal. The browser stores its bearer and recovery marker in tab session storage and keeps conversation text in memory. State and command lookups exclude sessions and commands created by another paired workspace. Wizard drafts, their trial events and installations created from those drafts use the same workspace boundary. Code-only API clients continue to see their unscoped data. The event feed emits a `private` placeholder to preserve its cursor when an event belongs to another workspace. Sessions created by earlier versions or code-only clients have no browser workspace owner and remain part of the instance’s shared session view. Their agent history remains available. The host cannot recover old owner text that was never saved.

Send a unique opaque `id`, the installation, its current control `version`, an `expires_at` Unix time in milliseconds, an `action` and an `args` object. The host checks the version and deadline again before executing. The deadline must be within 120 seconds at admission. Factory also checks it before reserving a model run. Protocol timeouts govern execution already in progress. Keep the full original request for replay, including its deadline. The host claims the ID durably before dispatch. Terminal status is `succeeded`, `failed`, `outcome_unknown` or `not_admitted`. A successful submit accepts an addressed turn and the turn's own terminal result arrives through the session feed.

```json
{
  "id": "resume-1",
  "installation": "routes",
  "version": 1,
  "expires_at": 2000000000000,
  "action": "resume",
  "args": {}
}
```

In this example replace `expires_at` with the current time plus a short interval. Submit operations separately from pairing:

```sh
curl --noproxy '*' -sS -X POST "$origin/api/v1/commands" \
  -H "Origin: $origin" -H 'Content-Type: application/json' \
  --header @browser.headers --data-binary @command.json
curl --noproxy '*' -sS --header @browser.headers "$origin/api/v1/commands/resume-1"
```

### Resolve an interrupted client request

The console saves only the command ID, installation and deadline before POST. It keeps the payload in memory for a deliberate exact retry while that document is open. On reload it looks up the same ID using GET. It does not invent a new ID or send a POST on reload. The payload, prompts and private history stay out of browser persistence. A status of `succeeded` for submit still returns an addressed turn. Read that turn's events for delivery and completion.

An API client follows the same manual procedure:

1. Save the ID and deadline before sending. Keep the complete original envelope in a private file only if exact replay is needed.
2. After a disconnect, GET the original ID. If it exists, continue observing it. With the original envelope, an explicit identical POST returns the same command. Changing its body yields `409 command_conflict`.
3. A `404 unknown_command` leaves admission unconfirmed while the request window is open. After the deadline, explicitly close it with `POST /api/v1/commands/<id>/close` and JSON `{"installation":"routes","expires_at":<original deadline>}`. If no command exists, the host durably closes that ID and reports `not_admitted`. A delayed POST with that ID yields `409 command_closed`. If the original command exists, close returns its current status and leaves it running.
4. Acknowledge a terminal outcome before creating a separate request. `outcome_unknown` means that the host cannot establish what happened. Check the turn and its receipts before deciding on further work.

A tab whose storage cannot save the marker cannot submit from the console. The marker is scoped to the tab and origin. A client in a new tab can use the original ID and deadline from a saved private envelope for manual reconciliation. The API rejects a close request that disagrees with an existing command's installation or deadline with `409 operation_binding_mismatch`. Closing an unreceived ID before the deadline yields `409 operation_window_open`.

| Error | Meaning |
| --- | --- |
| `400` | Invalid JSON, fields or cursor query |
| `401` | Missing, expired or invalid session token or pairing code |
| `403` | Foreign origin or an operation outside owner policy |
| `404` | Unknown API path or command ID |
| `409` | Conflicting or closed ID, mismatched operation binding, an open submission window, stale project version, invalid deadline or cursor reset |
| `413`, `415`, `421`, `429` | Request too large, invalid content type, wrong Host, or full operation queue |
| `500` | Host error with private details withheld |

A failure after `202` is recorded on the command and appears in the feed. For example, an interrupt can fail with `control_unavailable` for HTTP chat, an old turn address with `stale_address`, and review after an edit with `stale_task` or the engine's `stale_request`.

## Operations

The address object contains `session`, `generation`, `plan_version` and `turn`, including explicit null for an idle turn. Pass the complete address from state or the returned binding. A task version belongs to the approved adapter's current plan. The role bound on open stays attached when the task changes.

| Action | Exact args |
| --- | --- |
| `pause`, `resume` | `{}`. Pause closes admission to new model work. Already sent work can still report its result |
| `settings` | `{quota_threshold}` with an integer from 0 through 1000000 |
| `open` | `{role, task, version}` using the task version from state |
| `submit` | `{address, text, mode}`. Use `queue` for an idle turn. Active turns permit `steer` only when the bound 5A connection supports it. For the built-in author role, optional `text` up to 1200 characters is a hint for that handoff. It leaves the criterion and task version in place. Other Factory adapters currently require empty text |
| `interrupt`, `revoke`, `close` | `{address}`. Interruption reports a confirmed stop only when the executor confirms it. Close requires idle. Revocation preserves effects already observed |
| `route` | `{address, task, version}`. Rebind an idle session to the current task plan |
| `edit` | `{task, version, criterion}`. The Starter adapter accepts `{"kind":"route_queue","queue":"billing"}` for the task's fixed topic. It creates a new task version and makes the prior packet stale |
| `inspect` | `{address, packet}`. Return the verified packet summary, with proposal and evidence for the built-in Starter adapter |
| `review` | `{address, packet, decision}`. Use the exact packet hash and `approved` or `rejected`. The Engine rechecks current evidence |
| `recover` | `{address, response, spent, confirmed}`. Use the original turn address, exact executor response, independently confirmed spend in the issued unit and `confirmed: true` |
| `release` | `{release, sha256}`. The instance must be paused and idle. The verified Engine must permit selection, and a changed pin closes live sessions from the prior selection |

The Starter criterion lists the queues supported by the product, excluding the task's baseline queue. Unknown queues and unsupported criterion structures yield `invalid_criterion`. A saved unsupported queue or an old free-text goal blocks author admission until the owner selects a supported criterion. When the complete Engine revision changes or the plan denies admission, the catalog marks the old review as `stale` and keeps its decision status in `historical_latest`.

During verification and review, Factory runs the unchanged Starter observer on the baseline and candidate. The evidence records both target results and both control observations. The adapter also checks that every other route stays unchanged. Rebind an idle session with `route` and the new task version after an edit.

The host schedules commands for each installation independently. 5A model calls run outside the HTTP request. The feed remains readable when an executor call or verifier has not finished. Commands that change the same installation serialize. Factory's trusted verification can hold that installation's engine lock. Treat a verifier that needs long-running external work as a separate adapter design task. The local example uses bounded in-process checks and never dispatches publication.

## Register an approved installation

Only the host owner edits `host.json` in the instance root. Keep mode `0600`. Its bootstrap and release entries hold absolute paths and independently approved SHA-256 values. Each installation has a distinct instance-relative directory, named routes and role allowlists, and an explicit owner policy per role. The JSON settings from `init` are a working example. Start a second instance for a separate owner or company environment. Within one instance, every installation has a separate Engine process and checkpoint store, plus a separate 5A journal. An earlier pin chooses its approved release on restart. Selection uses the digest supplied in the owner command and the actual Engine transition. Config changes require a host restart.

Built-in HTTP connections accept numeric loopback endpoints. The owner can register a local Python bridge by adding `"bridge":{"path":"trusted_adapter.py","sha256":"..."}` to an installation. The host accepts the exact pinned bytes from the private instance directory. A bridge exposes `adapter(directory, store)`, returning an object with `tasks`, `plan`, `artifact` and `verify` as described in the Factory adapter contract. It may provide a list of absolute `sources` for Factory's adapter fingerprint. The Starter structured-edit and turn hint operations are limited to the built-in adapter. An approved bridge can declare an instance-relative `product_directory` for its location label. Optional `connections(directory)` returns explicitly approved 5A Chat or Agent objects. A native launcher must enforce the approved executable, workspace, egress, private environment and process cleanup. The host offers no browser registration path, shell commands or arbitrary file access.

For a Factory role in tokens, require `token_budget` and supply a trusted executor claim for the full input, provider-added tokens and enforced output cap. Without it, the role fails before generation. A role in handoffs requires `handoff_budget`. It retains actual token observations separately. Each approved built-in Ollama connection obtains one memory-resident tags snapshot for the run. It reuses that snapshot for authorized turns and reports sizes for approved local names. Use a dedicated offline server with cloud disabled and egress blocked. Live deployments require separate validation of confinement, budget guarantees and credential handling. For a real non-loopback browser, the owner must arrange a separately approved transport with authentication and address binding. The host provides no network exposure by default.

Switchyard ships with local resources. To override a trusted asset, configure `assets` in the private JSON as an explicit URL-to-`{path,sha256}` map. The host serves exact checked bytes for `/`, `/screen.js`, `/operations.js`, `/workflow.js` and approved single-file names under `/assets/`. The same-origin script and resource policy applies. Asset paths are instance-relative and no directory is browsable.

## Verify in an isolated directory

Use the four Factory delivery variables shown above and make a fresh copy of the reviewed source. The HTTP and native tests use separate peer processes. Set `FACTORY_TEST_NODE` to the approved isolated Node executable to run the restored-client module against the physical loopback host. That check skips if the executable is absent. The host tests exercise pairing, foreign origins, duplicate requests, the operator workflow, trusted verification and review, recovery after restart, independent installations and latency from fixture answer to the console's feed. The latency check uses the console poll cadence. This test suite measures the feed. A browser replay measures when a reply becomes visible on screen. Native execution on other operating systems requires its own check.

```sh
python3 -B -m unittest discover -s apps/factory_host/tests -v
python3 -B -m unittest discover -s apps/factory_sessions/tests -v
```

The real Engine checks skip when the approved delivery variables are absent. Use the report's loopback sandbox command when running the full isolated replay.
