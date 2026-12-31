# Executor selection API

Pair with the local host and send its owner bearer in the Authorization header. `GET /api/v1/routes` returns an `installations` array. Each entry has the installation ID, control version, route catalog, inventory, persistent preferences, blocked routes and connections, and effective choices for the current task revisions.

## Show the available options

A route ID selects an approved tuple of connection, model and reasoning level. Use route IDs as option values. The catalog provides the configured provider family, connection ID, model ID, optional reasoning level and protocol capabilities. The same model can have several route IDs with different approved reasoning levels. Custom model IDs are allowed where the approved executor supports them. The browser supplies no hostnames, program paths, credentials or arbitrary model names.

`roles[role][route]` gives `available` and `reason` for each option admitted by the role's static allowlist. `validation: "local_inventory"` means the model passed the pinned local snapshot and cloud exclusions. The host takes one Ollama inventory snapshot per approved connection during each installation start. Menus, selections and turns reuse it. Separate installations have separate snapshots. `validation: "at_dispatch"` means the configured executor must still confirm the selection when it runs. For example, a native executor can refuse a hidden or missing model before the prompt is sent. Availability is an admission check, separate from task admission, budget and current executor health.

Do not infer an executed model from preferences. Read `turn_started` for the selected route and `confirmed` for what the executor attests. Read `turn_finished` for refusal, delivery or completion. A native executor can attest that a reasoning level is advertised and accepted for configuration. This does not measure how the provider computes its answer. The browser need not call a provider to display any of these states.

## Save a preference

Submit the [versioned command envelope](README.md) with `action: "settings"` and one of the following `args` objects. The server applies the command only to the target installation. Use the current control version from `GET /api/v1/routes` or `GET /api/v1/state`. The task version is the current Engine input version.

```json
{"route_selection":{"scope":"installation","route":"local-default"}}
{"route_selection":{"scope":"role","role":"author","route":"local-author"}}
{"route_selection":{"scope":"task","role":"author","task":"route-return","task_version":"current-task-version","route":"local-task"}}
```

Persistent preference order for a new session is task and role at the exact task revision, then role, then installation, then the administrator's default for that role. An installation preference applies to roles whose allowlists include that route. An unavailable choice that applies to the role produces a refusal. The host does not silently choose a substitute. Use `route: null` in the corresponding scope to restore inheritance. Editing a task makes a preference from the earlier revision historical. Each change advances the control version and records the selection in the existing project and command history. It does not alter task inputs or an approved proof.

The owner can block an approved route or a whole configured connection for future dispatch. Examples of `args` are `{"route_block":{"route":"local-author","blocked":true}}` and `{"route_block":{"connection":"local-runner","blocked":true}}`. Setting `blocked:false` removes that owner block and still requires the administrator's original allowlist. A blocked route reports `route_revoked`. Blocking cannot switch a started turn. The owner can still interrupt, revoke or close the session under the regular protocol.

## Choose at open or for one turn

Send `open` with `{role, task, version}` and an optional `route`. Omit it or use null to inherit. The selected route is pinned for the new session. The session state and `session_opened` event record it. Changing a task on an idle session preserves this pin.

For one new turn, send `submit` with `{address, text, mode:"queue", route}`. The optional route can choose another approved model or reasoning level on the same connection. Omit it or use null to use the session pin again. The one-turn selection is part of the original command, so retrying the same command ID does not submit a second turn. Active turns and steer commands cannot take an override. An override that crosses connections returns `new_session_required` before dispatch. Ask the user to open a new session explicitly with the chosen route and then send only the newly authorized input. The host does not transfer prior conversation text or use a provider thread from the old session.

Reading options uses the owner bearer. Changing persistent options or passing an explicit open or submit override requires the existing `settings` permission. The role still controls the allowed route, the task admission and what a model receives. Failures after command admission appear in the command result, such as `route_denied`, `route_revoked`, `ollama_model_unavailable`, `capability_unavailable`, `stale_project` or `stale_task`. Native validation at dispatch can also produce `model_unavailable`, `reasoning_unavailable` or `route_not_confirmed` in the addressed turn event.

A dropped HTTP response is recovered by looking up the existing command ID and reading the event cursor. A replacement host process restores preferences and journal history. Old sessions are detached and a fresh open produces a new address. A later local launcher could create a short-lived, single-use pairing offer after an explicit owner action on the same machine. Deliver the offer outside the URL through a local owner-controlled channel, bind redemption to the exact loopback Host and Origin, and keep the replacement bearer in that browser's session storage. Current pairing still uses the launcher's existing one-time code. No new credential or permission is issued by the selection API.

## Use the wizard

`GET /api/v1/wizard` adds `route_options` to each template. Its keys match the existing eligible route IDs and its values describe the approved connections, models and capabilities. The wizard's existing `routes` field on create and edit selects a tuple for each applicable role, including separate author and reviewer selections. Draft and activation approval hashes retain those choices. The wizard currently admits only its approved offline Ollama profile with structured output and handoff budgeting. Ollama thinking remains disabled under that profile.

A managed installation admits the exact route approved for each role. Preferences cannot give that role an alternative route or reasoning level that the draft did not authorize. To change the binding, create and approve a new revision of a draft for a new installation.

The protocol demonstration uses synthetic offline Ollama HTTP and a native JSON-RPC fixture. To run it from the archived source after verifying the approved release files, set the release and bootstrap path and SHA-256 environment variables described in the host README and use the loopback sandbox in the delivery report.

```sh
python3 -B -m unittest discover -s apps/factory_host/tests -k route_options -v
```
