# Installation wizard API

The wizard uses the owner bearer, project versions, command IDs and event feed described in the [host README](README.md). The existing console and asset routes can stay in place. A UI can build forms with these fields and use its existing command recovery code. Serve wizard UI assets from the same origin using the host's approved asset map.

## Select a template

Pair using `POST /api/v1/pair`. Send the returned bearer in the Authorization header. Read `GET /api/v1/wizard` for template IDs, available adapters, release IDs and route IDs. The `route_options` map describes each eligible executor and model. See the [route API](ROUTES.md) for choosing and inspecting these tuples. `GET /api/v1/state` supplies the chosen template's control version and approved release digests. The owner resumes the template before using it and before making a new trial. A fresh Starter example opts its `routes` template into the wizard. To enable an existing configuration, the local administrator must add that template to the private `wizard` list and grant the wizard commands it needs.

`starter` accepts a release and an author route. Its initial routing case is fixed by Starter. `amount_rule` accepts a release, a route for each of generator, author and reviewer, and structured requirements. The rule flags an integer amount at or above a threshold. Use amounts from 0 to 10000 and thresholds from 1 to 10000. Supply an example with the expected `pass` or `review` result. The goal is model context. The visible threshold and example define what the host checks.

Each role uses its own approved offline Ollama route with structured output and a handoff reservation. Author and reviewer may use different routes or share one. The host uses one verified tags snapshot per configured connection and running installation. Roles on that connection reuse its snapshot. A separate installation obtains its own snapshot, including after restart. `GET /api/v1/state` exposes `role_route_available` for each installation. For offline Ollama, availability reflects the startup snapshot and does not guarantee that a later HTTP request will succeed. Registered project controllers continue to use the existing private, pinned bridge integration. The API only accepts settings supported by the selected adapter.

The separate `ready` catalogue lists server-owned controllers. For the **Node.js and npm migration demo**, select its checked catalogue and project IDs, then approve the discovered campaign in the new instance. The [Node migration host API](NODE.md) gives the exact requests and explains what the owner can observe or recover. The generated rule still uses the trial below. An OSS controller is not registered.

## Trial and install

Use the normal `POST /api/v1/commands` envelope. Set `installation` to the selected template, even while the draft has its own trial identifier. The body examples below show `args` for `wizard_create`.

Starter

```json
{"adapter":"starter","release":"accepted","routes":{"author":"fixture"},"requirements":{}}
```

Expense rule

```json
{"adapter":"amount_rule","release":"accepted","routes":{"generator":"fixture","author":"fixture","reviewer":"fixture"},"requirements":{"goal":"Flag expense amounts at or above 200 for review.","threshold":200,"example":{"amount":200,"result":"review"}}}
```

1. `wizard_create` returns a draft ID, revision, chosen settings and requested rights. Keep the returned draft address `{"draft":"<id>","revision":1}`.
2. `wizard_trial` takes that address. It returns a trial session and a submission with a turn ID. The trial uses a separate product directory, Engine journal and 5A session store. Read the session feed for the actual reservation, selected and confirmed route, usage and terminal result.
3. After `turn_finished`, send `wizard_check` with the draft address. A valid trial returns `stage:"checked"`, `hash` and `proof`. Show the source, check evidence, route, receipts, approved release fingerprint and requested rights. The proof includes `product_files`, an array of paths and exact file contents for the product the wizard will create. This list covers the product directory. Starter installs the template files and retains the trial candidate as evidence. The amount adapter installs the verified `product/adapter.json`. A draft checked before this preview was available needs a fresh check and consent before installation. Starter proof includes the verified routing table. Rule proof reports the public example and the result over all 10000 other allowed amounts. The host does not put those cases in the generator handoff. A failed trial returns `stage:"failed"` with the transport and available verification evidence. It has no approval hash. The check reads the exact Engine packet even if task catalog polling lags.
4. `wizard_approve` takes the draft address plus `hash`. Request an explicit owner decision over the shown hash, settings and rights. `wizard_activate` takes the same fields in a separate command. The host checks the current proof and consent and returns the new paused instance. The returned `instance` shows its locations, release, budgets, roles, and state. The active installation also appears in `GET /api/v1/state`. It uses the approved external Engine without copying its bootstrap or release.
5. `wizard_edit` takes the draft address plus `release`, `routes` and `requirements`. It creates a new revision and drops approval. A running trial must settle before editing. The active installation retains its own settings.

Use `wizard_interrupt` or `wizard_revoke` with the draft address plus the exact active 5A `address`, including its turn. These commands and `wizard_check` use the original trial binding even when its route or connection is blocked. The block still prevents a new trial, approval or activation using that route. After a restart, `wizard_check` can read the saved trial if its approved profile still matches.

Offline HTTP chat reports `control_unavailable` on interrupt. Revocation discards a late reply and preserves observed usage. Use the original command ID to read the result of a lost control response. After `turn_finished`, `wizard_check` reports the discard and receipt without sending another model request. Unblocking does not make a discarded reply eligible for approval.

New commands return HTTP `202` and exact repeats return `200`. A conflict in command content, stale project version, or invalid deadline returns `409`. After admission, failures appear in the command result. Examples include `unknown_draft`, `stale_draft`, `wizard_role_route_denied`, `unsupported_scenario`, `unsupported_parameters`, `draft_approval_required`, and `stale_draft_proof`. A disabled or paused template yields `wizard_unavailable`. A selected route missing from its verified inventory fails with `wizard_author_route_unavailable`, `wizard_reviewer_route_unavailable`, or `wizard_generator_route_unavailable` as appropriate. The host does not substitute a route or reserve a turn for an unavailable role.

`GET /api/v1/wizard` returns `capacity: {limit, used, remaining}`. The test stand has 12 slots, including installed drafts. A full catalog returns `draft_capacity` on create. Edit an existing failed or interrupted draft with `wizard_edit`, then run its new revision in the same slot. The old command and event records remain readable. The API has no deletion operation.

### Resume an interrupted activation

Pair again after restart and read the original command ID. If the result is `outcome_unknown`, read the draft. When `activation.status` is `prepared`, its `installation`, `revision`, `hash` and instance-relative `directory` identify the pending activation. Send a new explicit `wizard_activate` command with the same draft ID, revision and approved hash. The host rechecks the proof and resumes the recorded directory. If no preparation was recorded, it builds a fresh directory for the same approval. That retry leaves any unclaimed directory intact. A replaced directory or altered product yields `activation_directory_changed`. The owner can restore the verified inputs or edit the draft to start a new revision. Activation never reruns the model trial.

When the draft is already active, a matching activation with a new command ID returns that existing installation. An exact replay with the original command ID always returns that command's recorded outcome. An interrupted approval can be confirmed again using the same proof hash.

## Run a saved installation

Send `resume` to the new installation ID with its control version. For Starter, use `open` on `route-return` as `author`, then `submit` with an empty text field and `mode:"queue"`. Use the returned session and Factory packet to inspect or record a review.

For the amount rule, read task `classify` from state. Send `input` with `{"version":"<classify version>","amount":199}`. Open `classify` as `author` on the returned version. Submit an empty queue message and wait for the Factory verification and terminal turn. Inspect the packet. For threshold 200, the expected result is `pass`.

Wait for `check-rule` to show admission `allow`, then open its current version as `reviewer`. Submit an empty queue message. The reviewer has its own request and reservation. The host checks the result against the selected rule and owner criterion and binds the evidence to the author's exact packet. The reviewer receives the input and rule. It does not receive the author's answer. An owner approval for `classify` requires that reviewer proof. The task in state exposes `independent_review` with the exact author packet, a current reviewer target when admitted, and a `ready` flag. Opening the target does not dispatch a turn. The command still revalidates the reviewer proof before accepting approval. A new input changes the task revision so the old packet cannot be approved for the new input. Pause and resume use the regular instance controls. The saved instance directory, decision and source stay available after reconnect.

The generated source is bounded declarative data stored as `product/adapter.json`. The worker only interprets the supported amount comparison. A generated script, command, filesystem permission, network destination or unsupported operation cannot be installed. Quotas count explicitly approved handoffs, with token observations recorded separately. The local fixtures exercise HTTP and the approved Engine. Production networking, live model access and browser rendering need separate verification.
