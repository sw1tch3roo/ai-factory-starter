# Factory sessions

Import `apps.factory_sessions.service` from a trusted Python host. The host owns user authentication, installation policy, the journal directory, Factory adapters and permission to review. The service uses Python's standard library on POSIX. Use Python 3.11 or newer for the tests.

## Configure an installation

An `Installation` has a connection registry, named `Route` entries, a default route and named `Role` policies. A connection defines one approved endpoint or launcher. A route selects that connection, an exact model name and, where the protocol supports it, a reasoning level. Each role lists its permitted routes. Resolution starts with the installation default, then applies the role default, `Plan.route` and the route passed to `submit`, in that order. The role must allow the resolved route and its capabilities must satisfy the role requirements.

`catalog(installation)` returns public route IDs, model names, provider types, configured capabilities and role requirements. The catalog lists what the client can request. Runtime negotiation can reject a model or setting. Each `turn_started` event records the selection. Read the separate `confirmed` events for protocol observations and host attestations. Multiple confirmation events can accompany a turn.

```python
from apps.factory_sessions.protocols import Chat
from apps.factory_sessions.service import Installation, Plan, Role, Route, Service

approved = Installation(
    connections={"local": Chat("ollama", "http://127.0.0.1:11434", offline_ollama=True)},
    routes={"local-model": Route("local", "approved-model:latest")},
    default="local-model",
    roles={"assistant": Role(("local-model",))},
)

with Service(owner_journal, {"project": approved}) as service:
    a = service.open("project", "assistant", Plan("task-a", "v1", "Target context for A"))
    b = service.open("project", "assistant", Plan("task-b", "v1", "Target context for B"))
    service.submit(a, "client-a-1", "Summarize the proposed change")
    service.submit(b, "client-b-1", "List the acceptance checks")
```

Provision Ollama on a numeric loopback address with cloud access disabled and egress blocked. Set `offline_ollama=True` only for that deployment. For a bounded inventory run, call `snapshot = local.inventory()` on the approved `Chat` object, then pass `inventories={(installation_id, connection_id): snapshot}` to `Service`. One `GET /api/tags` supplies the snapshot for that connection during the run. Register the same connection object in the installation and keep its offline deployment unchanged for the lifetime of the snapshot. Each turn applies the role allowlist and blocks cloud names and remote entries even when it uses a snapshot. Use a new snapshot after changing the server or model inventory.

An OpenAI-compatible connection uses an explicit HTTP(S) API root, such as `https://approved.example/v1`. The HTTP client uses its configured authority directly and rejects redirects. An optional `credential` callable is private to the host. It may supply a bearer token over HTTPS or loopback.

An `Agent(kind, workspace, launch_confined, ...)` needs a host-provisioned launcher. It takes the approved workspace path and returns a context manager around a child process with binary stdin and stdout. The context manager must establish confinement before exec and tear down the process tree on exit. Pin the executable, arguments, clean environment, private home, workspace, and allowed egress in this launcher. Provision a read-only workspace and keep host files, secrets, shell and script execution, publishing, and installation permissions outside the child boundary. The service relies on this boundary and also denies server requests for tools, files and permissions. In Codex, configure `model_provider` explicitly. In ACP, pin provider access in the launcher because ACP v1 exposes model options without a portable provider selector.

A role can require `isolation`, `restricted_rights`, `structured_output` and `handoff_budget` together. Agents rely on host confinement and do not offer the structured Factory path. A loopback HTTP deployment can advertise isolation and restricted rights with `confined=True` when the host has established both properties for the server. HTTP JSON mode plus client JSON validation provides `structured_output`. Any application schema beyond a JSON object belongs to trusted verification.

Choose budget policy in the role and plan. A role that requires `handoff_budget` uses a Factory plan with a `handoffs` reserve and permits one model request per attempt. Usage events still report observed input, output and cache tokens. A role that requires `token_budget` uses a `tokens` reserve and an approved `Chat(token_input_ceiling=...)` for the exact deployment. The callable receives the exact generation request as immutable JSON bytes. Return a conservative full input bound for that model and all server-side prompt additions, or `None` if the deployment cannot establish one. Configure this capability only where the deployment also enforces the output limit, including any metered hidden output. The service rejects the turn before generation unless the bound plus the sent output cap fits the reserve.

A legacy token plan without the role's `token_budget` requirement bounds the requested output by the reserve and reconciles actual spend through Factory. It provides no hard total token guarantee. A deployment that can only guarantee call count can use the explicit handoff policy. The service never substitutes a spend unit.

## Commands and addresses

The host calls the Python API after authorizing the installation, role, session and method. `open(installation, role, plan)` returns an `Address(session, generation, plan_version, turn)`. Read `state(session)` or `session_states(installation)` to obtain current addresses and status. `Plan.task` and `Plan.version` are owner-assigned identifiers. Keep them current with the plan the host authorizes. Call `switch(address, new_plan)` at idle to move the session to a new generation. An earlier generation, version or turn fails with `stale_address`. `revoke(address)` drops queued input and unwritten steering, suppresses late answers and requests an interrupt where available. Already written controls retain their delivery history. An idle session can be closed with `close(address)`.

| Call | Behavior |
| --- | --- |
| `submit(address, command, text, route=None, within_turn="queue")` | Starts a new turn from idle or queues a new turn behind the exact active turn. Queued turns keep their selected route and plan. |
| `submit(address, command, text, within_turn="steer")` | Sends text to the confirmed active Codex turn. The route stays fixed. Factory turns reject steering. |
| `interrupt(address, command)` | Queues an interruption for the exact active Codex or ACP turn. HTTP chat exposes queuing for follow-up messages and has no confirmed cancellation. |
| `command(session, command)` | Returns `id`, `status`, and the service turn ID associated with the command. |
| `recover_factory(original_turn_address, response, spent)` | A trusted owner submits the complete original response and independently confirmed spend in the issued unit, including after a service restart. Returns the Factory receipt and, when available, its verification. |
| `review(address, packet_hash, decision)` | An independently authorized host reviewer records `approved` or `rejected` against a packet from the current Factory binding. Factory rechecks the exact packet and current evidence. |

Use a client command ID unique within its session. Replaying identical arguments returns the recorded status even after the address changes. Reusing an ID with different arguments yields `command_conflict`. Admission failures raise `Failure` with a stable code. The journal records accepted commands and their status transitions.

An incoming command can be `queued`, `dispatched` when a send is attempted, `delivered` after writing to the transport or `accepted` when the protocol acknowledges it. A turn can then be `responded`, `interrupted`, `failed`, `incomplete`, `discarded` or `delivery_unknown`. A control can also be `rejected` or `ineffective`. For a steer, `accepted` means the server acknowledged the exact target. The turn result arrives separately. Queueing never changes the active prompt. Each new turn starts fresh with only its target context and message. A Factory turn sends only the engine's issued request.

## Events and recovery

`events(session, after=0, limit=100)` returns events ordered by journal sequence. Use the last `seq` as the next `after` cursor. The envelope has `schema` (currently 1), `seq`, `session`, `generation`, `installation`, `role`, `task`, `plan_version`, `turn`, `type` and `data`. Event sequences can have gaps within a session because the sequence is shared by the journal.

| Event | Public data |
| --- | --- |
| `session_opened`, `task_changed`, `session_revoked`, `session_closed`, `session_detached` | The envelope records the targeted binding. |
| `turn_started`, `confirmed` | Configured route and capabilities, then capabilities confirmed by the provider or attested by the host. |
| `command` | Command ID and status. |
| `text`, `answer` | Provisional text or a completed answer. Render these as plaintext. Factory responses stay with the owner's verifier. |
| `provider_action`, `route_invalidated` | An enumerated reported action and state, or a route confirmation invalidated by a later ACP configuration update. |
| `usage` | Input, output and cached input tokens where observed, accounting status, and handoffs. Cached tokens are part of input when both are reported. A missing value is JSON null. Counters received before transport loss are partial observations even when the provider sent both token counts. They do not settle the reserve. The role in the envelope lets the host group observations. |
| `factory_reserved`, `factory_receipt` | Request ID, Factory revision and reserve, followed by the engine receipt status, its unit and confirmed spend if known. |
| `factory_verification`, `factory_review` | Trusted verdict, packet and artifact hashes where available, and an independent review decision. |
| `turn_finished` | Terminal status and optional public failure code. |

Keep the SQLite journal in a private host directory and run one service process per journal. After a restart, old sessions are detached and their events remain readable. Queued messages are discarded and unresolved deliveries become unknown. Open a fresh session under current policy to resume work. Prompts and untrusted protocol payloads stay out of the journal. Public answers can contain user data. Apply the same access control to events as to the session.

After a transport loss, the original Factory reserve remains held without recording a substitute response. Keep the original turn address from the `factory_reserved` event. Once the owner obtains the actual response and final spend, call `recover_factory` with the original address, that response and the confirmed spend. Install the original approved Engine and adapter in the restarted host. Recovery binds the receipt to the original session generation, plan version, task, request ID and Factory revision. The engine checks exact replays. Recovery does not dispatch another model request or reactivate a detached session. The owner can inspect and independently review a detached packet using the engine. For revoked or superseded bindings use the engine's owner accounting path, subject to current authorization.

## Protocol subset

| Connection | Supported exchange |
| --- | --- |
| Ollama | `GET /api/tags` checks the exact installed model before `POST /api/chat`. Chat reads assistant content from streaming NDJSON and requires a final `done` record. Cloud model names and remote tag entries are refused. Final evaluation counters supply input and output usage. |
| OpenAI-compatible | `POST /chat/completions` relative to the configured API root. SSE uses the exact model and one stream ID, choice zero, a supported finish reason and `[DONE]`. Structured turns request JSON-object mode. Refusals, unsupported output shapes, incomplete streams and empty answers cannot produce a Factory candidate. Usage comes from the streamed usage record when supplied. |
| ACP v1 | `initialize`, `session/new` and `session/prompt` over stdio. Flat advertised model and thought-level selects can be applied with `session/set_config_option`. The final snapshot must confirm both selections before the prompt. A matching-session `config_option_update` must still confirm both selections during the prompt. `current_mode_update` reports `currentModeId` and leaves the route evidence unchanged. ACP confirmation describes the observed options. The host launcher pins provider access. Text and action updates match `sessionId`. `session/cancel` targets the current prompt, which must return `stopReason: "cancelled"` to confirm interruption. Token billing is unknown on this subset. |
| Codex App Server | `initialize`, `initialized`, paginated `model/list`, ephemeral `thread/start` and `turn/start` over stdio. The thread response confirms the model and model provider. Reasoning support is checked against the list before requesting the level. Text, usage and completion match the provider thread and turn. `turn/steer` carries `expectedTurnId`. `turn/interrupt` confirms interruption only through a matching `turn/completed` with status `interrupted`. |

The stream clients expose assistant text and bounded action summaries. Dedicated reasoning fields, tool arguments, tool results, file contents requested by an agent and provider diagnostics stay private. Each agent turn uses a fresh process, and the host can supply a different permitted route on the next turn. Native resume, arbitrary tool callbacks and provider fallback are outside this subset.

## Verified release and isolated tests

Use a fresh Python process to load one approved release. The helper in `release.py` checks the exact bootstrap bytes, then uses that bootstrap's `load_release` to verify and load the archive. Construct the engine with the host's trusted lock and adapter, select the approved release for that installation, and pass it to `Service(..., engines={installation: engine})`. For a Factory run, pass a `Plan` with `reserve` and `spend_unit`. The service calls `issue` before handing the request to the model, then passes the original response identity and measured spend to `record`. Trusted verification runs on a checkable receipt. The host's independent reviewer can use the packet hash to record a decision.

From a fresh project root, use an empty temporary home and pass the four preapproved delivery values to run the release tests. HTTP runs only against a loopback fixture process. ACP and Codex use separate Python fixture processes with clean environments.

```sh
tmp=$(mktemp -d)
mkdir "$tmp/home" "$tmp/scratch"
py=$(command -v python3)
env -i HOME="$tmp/home" TMPDIR="$tmp/scratch" \
  FACTORY_BOOTSTRAP="$FACTORY_BOOTSTRAP" FACTORY_BOOTSTRAP_SHA256="$FACTORY_BOOTSTRAP_SHA256" \
  FACTORY_RELEASE="$FACTORY_RELEASE" FACTORY_RELEASE_SHA256="$FACTORY_RELEASE_SHA256" \
  "$py" -B -m unittest discover -s apps/factory_sessions/tests -v
```

The release checks skip when the delivery settings are absent. The release example inspects a 20-token reserve while the fixture holds the response. It then checks one 10-token charge, duplicate command and receipt replay, trusted verification, and independent approval. The release checks also exercise recovery after transport loss, stale review, incomplete usage, the explicit one-handoff policy and a hard token ceiling on the fixture deployment.
