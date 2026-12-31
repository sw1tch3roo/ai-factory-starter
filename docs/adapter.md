# Integrate an installation

Build a zip application as shown in the [README](../README.md). Keep its absolute path and the approved SHA-256 in owner-controlled settings. Map installation IDs to known roots or database handles in trusted configuration. Use a fresh Python process for each selected release and keep the release loaded for the lifetime of its engine calls.

## Run and review a staged result

Load the approved bootstrap from its absolute path. Run the host with `python3 -IB`. The bootstrap verifies the archive hash and loads the Engine directly from those bytes. The host supplies `locked`, `adapter`, and a launcher that enforces the reserve.

```python
from importlib import util

spec = util.spec_from_file_location("approved_factory_bootstrap", bootstrap_path)
bootstrap = util.module_from_spec(spec)
spec.loader.exec_module(bootstrap)

with bootstrap.load_release(archive_path, approved_sha256) as Engine:
    factory = Engine(locked, adapter)
    # After an owner's release selection, call factory.select() once for this installation.
    factory.run("stage-package", 20, launch_worker)
    packet = factory.verify("stage-package")
    if packet["verdict"] == "ready_for_review":
        packet_for_reviewer = factory.review("stage-package")
```

A later, independent reviewer inspects the packet, its evidence, and any staged bytes against `artifact_hash`. The reviewer calls `factory.review(task_id, decision="approved", packet_hash=reviewed_hash)` or uses `decision="rejected"`. The host authenticates the reviewer and controls access to this call. A separate authorized operator can call `factory.send(task_id, reviewed_hash, target)`. Review reruns the trusted verifier. Sending repeats that check after authorization and before saving the write intent. Both calls require the same evidence for the pinned revision and artifact. An unavailable check or changed evidence leaves the decision and write state untouched. If the same observations return, the same packet can be reviewed or used with its existing approval. A status marked `verification_freshness: historical` describes the saved check.

## Host callbacks and state

| Callback | Returns or records |
| --- | --- |
| `locked()` | A context manager for an exclusive installation lock. It yields a store with `attempts(task_id)`, `save_attempts(task_id, entries)`, `task_ids()`, `pin()`, and `save_pin(pin)`. Missing tasks return an empty list. A new installation returns `None` for the pin. Each save must commit durably before it returns. |
| `plan(task_id)` | `input_version` as text, `inputs` as a nonempty map of names to bytes, a JSON `handoff`, `admission` as `allow`, `deny`, or `unknown`, and `limits` with `attempts`, `spend`, and `spend_unit`. Read fresh owner inputs, including the scenario and facts that affect admission, artifact validation, or the planned target. |
| `artifact(proposal)` | The exact staged bytes resolved from the opaque proposal by trusted code. Use the host's staging records and bound each read. |
| `verify(task_id, plan, proposal, artifact)` | `{"outcome": "...", "evidence": ...}` with `passed`, `rejected`, `unavailable`, or `not_run`. Use `rejected` for a reproducible candidate failure, `unavailable` when a check cannot answer, and `not_run` when there are no tracked checks. A passing report must contain actual observations. JSON `false` and `0` count as observations. Nulls, blank strings, and containers holding only empty values yield `verification_not_run`. Report stable observations and omit volatile fields such as timestamps. The evidence is visible in the review packet. |
| `authorize(plan, intent)` | `True` only when current policy grants this exact operation, target, and artifact under the reviewed plan. Required for external writes. |
| `send(intent, artifact)` and `lookup(intent)` | An external receipt with `operation_id`, `target`, `artifact_hash`, `outcome`, and `evidence`, or `None` while the result is unknown. Use `applied` for a matched result. Use `not_applied` only if the external system can establish that the operation did not happen and cannot arrive later. `lookup` only reads. |

Use the host's existing SQLite state and journal for these checkpoints. Lock the installation across the transition and commit each checkpoint before dispatching a worker, starting a check, or sending an external operation. Keep any needed database transactions short enough to commit at those boundaries. Host operations that change policy, inputs, or staging should coordinate through the same lock. Callback code must avoid re-entering the engine while it holds the lock.

The release version identifies a build. Worker envelopes use protocol `schema: 1`. The revision binds the installation selection, packaged code, adapter source, input version and bytes, and handoff. List any imported helper source that implements adapter behavior in `adapter_sources` as absolute paths. Restart the adapter process after changing those files.

## Worker usage and recovery

`run` reserves a positive bound before it calls the trusted launcher. The launcher returns `(response, spent)`, with spend measured by the host. Pass only the handoff, reserved bound, spend unit, and response template to the worker. The worker copies the four identity fields and fills `proposal` with a JSON value. Use `proposal: null` for an interruption or a handoff without a result. A host with a separate dispatch queue can use `issue` once and then `record`. It must dispatch each issued ID at most once.

If the launcher dies or loses usage statistics, the reserve stays in force and verification stops. Use `status(task_id)` to find the request ID and revision. After recovering confirmed usage, call `record` with the original response, or the original identity and a null proposal if the worker returned nothing. If an unknown-usage response was already recorded, supply that same response. Replaying the same usage and response charges once. An unavailable check or a `verification_not_run` verdict allows one retry with the recorded proposal and charge. The engine records actual spend above the bound and blocks readiness.

The engine saves an intent before calling `send` and passes the approved artifact bytes. The host should use the operation ID and any required external preconditions in that write. If the call loses its receipt, read the operation ID from `status` and call `reconcile(task_id, operation_id)`. Recovery uses the recorded intent even if the plan changed or verification became unavailable. An unresolved intent blocks a release switch. An authoritative receipt closes it and never authorizes a replay of that intent. Keep the previously selected release and the original adapter sources available until usage, retryable checks, and external intents have been settled. A switch preserves past records and invalidates their approval for new work.

## OSS and Node.js adapters

For OSS, resolve the proposal's `staged_package` reference through the existing trusted staging code. Read the package bytes and bind the repository revision, selected target, and check scenario in the plan. Call the existing OSS checker from `verify` and report its actual outcome and observations. Save checkpoints and receipts through the OSS database and journal. The adapter owns the final policy check, conditional external write, and lookup by the recorded intent. The core has no OSS, GitHub, npm, or OpenClaw dependency.

For Node.js migrations, include the current lockfile, package manifests, target Node.js and npm versions, and test scenario in the input snapshot. Return bytes from the staged plan or patch and call the owner's isolated check runner in `verify`. The host can stop after review. An integration that later writes externally uses the same intent and lookup callbacks. Neither adapter should execute a launcher or checker supplied by the worker.

The synthetic SQLite host and two check adapters in [tests/test_workflow.py](../tests/test_workflow.py) exercise the executable API without any external service.
