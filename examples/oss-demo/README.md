# Offline OSS demo

Try OSS Contributor on a synthetic parser issue. During triage you have up to 30 seconds to send a note. The result stays local.

## Bundle inputs

The demo installs no background service. A local launcher can provision the workspace once, then invoke the existing Starter host for that workspace. No terminal entry is needed in that launcher flow.

| Input | Required for |
| --- | --- |
| Starter source including this example | Provisioning and serving |
| Approved OSS source archive, SHA-256 `3c185cbe021aef1480c5604bd99b668019d4b5440ce616481a8e30cc23cb6d95` | Provisioning one separate source tree per registration |
| Approved Factory 1.0.1 bootstrap and pyz | Provisioning, opening, and serving |
| Approved macOS arm64 Node 24.24.0 executable, SHA-256 `83f766c7d54f39f0f8f99bf6ae4364c1db505399c2fb270155d3d975d2789c37` | Running the guarded synthetic role and actual Node checks |
| Assembled fixture directory containing `candidate.py` and `driver.py` | Provisioning and executing the demo |
| Approved OSS replay archive, SHA-256 `7e1b529a6d5df2b78b0021b6605f15fa6f29b9b11ea136eb9d6ada6b31b2dec5` | Building the fixture only |
| `probe.py` and the Starter HTTP test helpers | Release verification only |

The ordinary Starter and OSS archives contain the runtime and its data helpers. The approved replay archive also supplies the checked synthetic candidate and package evidence adapter. The assembly step extracts that adapter from the approved input and omits review commands, native-runner paths and publication cases. The assembled runtime imports fixture data from the separate OSS source. It does not invoke a test runner. Bundle the assembled directory with the installer, or reproduce it at build time:

```sh
"$PYTHON" -IB "$STARTER/examples/oss-demo/assemble.py" "$OSS_REPLAY_TOOLS" "$FIXTURE"
```

Use the approved Python 3.12 interpreter, macOS Seatbelt and the macOS patch utility. Without Seatbelt or the pinned Node executable this demo refuses to provision. Starter's normal launch flow remains separate. The example needs no OpenClaw installation, account, downloads, or external source or write connection. The synthetic results still cross the actual OSS controller, Factory and Node verification path.

## Switchyard app

In the Mac app, use **New workspace with options**, choose the shared approved Node/npm folder, then choose **Use Node and OSS training**. This adds the synthetic OSS registration alongside the existing Starter and Node entries. Starter keeps its routes and permissions. The host starts with the OSS registration ready to connect. In **Create factory**, choose **OSS Contributor**, then **Connect workspace**. The registration ID is `switchyard-demo`. Once connected, choose **Queue the example** and confirm **Start local pass**. Use **Queue note** on the active triage attempt. After the pass, open **Verification and receipt** to inspect the checked package.

Open the same workspace path with **Continue my instance** to obtain a fresh code. The runtime uses the copies provisioned in that workspace, the approved Factory release in the app and Node 24 at the registered path. Keep that Node executable and the workspace at their original locations.

## Standalone launcher handoff

For a new private workspace use this argument vector. `--registration other` is optional and creates a second isolated exercise.

```sh
"$PYTHON" -IB "$STARTER/examples/oss-demo/prepare.py" prepare "$WORKSPACE" \
  --oss-archive "$OSS_SOURCE_ARCHIVE" --fixture "$FIXTURE" \
  --bootstrap "$FACTORY_BOOTSTRAP" --release "$FACTORY_RELEASE" --node "$TEST_NODE" \
  --registration demo
```

The script returns one JSON object with `instance`, `home` and `tmp`. Pass the home and temporary directories to a clean process environment. Invoke the existing launcher with `["serve", instance, "--port", "0"]`, where `instance` is the returned path. Set `PATH` to the approved Python directory and system utilities. Keep the process in the foreground under the future launcher. Read its listening address and one-time owner pairing code from its initial output. The provisioner does not start a server. The dormant Starter wizard template has no permission to submit inference and makes no inventory request.

On later launches use:

```sh
"$PYTHON" -IB "$STARTER/examples/oss-demo/prepare.py" check "$WORKSPACE"
```

Open the same canonical path. `host/` retains the Starter command journal and installation IDs. Each `exercises/<registration>/` has its own `source/`, `oss-openclaw-demo/` and sealed `fixture/`. OpenClaw is part of the accepted profile directory name. Reopening requires the approved release files and Node at their original paths. The workspace may contain spaces. Preparation refuses to overwrite an existing workspace.

## UI flow

1. Sign in through the existing local pairing flow. Load `GET /api/v1/wizard` and use its `ready.oss.registrations`. Send `wizard_install_ready` against the Starter template `routes`, with `{"adapter":"oss_contributor","catalog":"registered-oss","registration":"demo"}`. Use the returned installation ID for the exercise. On reopen, resolve the active row by registration and keep that installation ID.
2. Send `oss_queue` with `{"issue":"https://github.com/example/repo/issues/10","priority":40}`. Number 12 is the second eligible synthetic issue. Number 11 demonstrates refusal before model work. These are fixture identifiers.
3. Read `oss_status` to obtain route and executor revisions, then submit `oss_run` with the queued task ID and explicit confirmation. Poll `oss_activity` for an eligible triage address. The demo holds the actual admitted role for up to 30 seconds while the existing scheduler continues its normal activity heartbeat. It resumes early once advice is queued. Exclude the deliberate wait from performance measurements.
4. Send `oss_hint` with the current `target.id`, `target.attempt_id` and the owner's text. Match the delivered receipt by request, task and attempt. Wait for the `oss_work` result and read the task and handoff. `ready_local` with an approved handoff describes a verified local result. There is no submission to a forge.

See the [existing OSS HTTP contract](../../apps/factory_host/OSS.md) for command envelopes and statuses.

Closing a tab does not control the worker. Save installation identity and command IDs in the trusted client so the same operations can be read on return. The current browser uses tab-scoped authentication. Use **Continue my instance** and the fresh code for a new tab. The launcher authenticates the owner without attaching or approving the factory again. After interruption, keep `outcome_unknown` visible, inspect the task and retained receipts, and avoid silently issuing a new command. Replaying the same command ID reads the original outcome.

## Verification

Run the physical HTTP probe in a clean private temporary home. It provisions two independent copies under a path with spaces, verifies explicit failures for missing inputs, sends advice after disconnecting the client, checks the local package, and reopens the same workspace after a host interruption.

```sh
"$PYTHON" -IB "$STARTER/examples/oss-demo/probe.py" \
  --oss-archive "$OSS_SOURCE_ARCHIVE" --fixture "$FIXTURE" \
  --bootstrap "$FACTORY_BOOTSTRAP" --release "$FACTORY_RELEASE" --node "$TEST_NODE"
```
