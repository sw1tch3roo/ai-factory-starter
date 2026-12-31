# Open Switchyard

Unpack the archive and double-click **Switchyard.app**. Choose **New workspace** and name a folder outside the app. Copy the code from the dialog, choose **Open browser**, then paste the code into the page. Each code works once and expires after two minutes. The host uses `127.0.0.1` and chooses its port when it starts.

Open **Settings** → **Work access** and choose **Allow work**. In **Work**, choose **Open session**, then **Author** and **Route return requests**. Choose **Run check**, then **View checked result** to review the proposed routing change. **Approve result** records your decision. The scripted executor proposes a change and the trusted checker tests it locally.

In **Create factory**, try **Routing starter** or **Amount review rule**. The `demo-writer` and `demo-reviewer` models are fixed scripts. Choose which model to use for each role when setting up the amount rule. The trial runs through the real checker and waits for your approval. Ordinary return routing uses the existing scripted Starter executor.

## Add training tools or an approved executor

Choose **New workspace with options**. To add Node and OSS training, choose **Choose Node/npm folder** and select the folder that contains these two complete approved distributions:

- `node-v22.24.0-darwin-arm64`, with npm 10.9.9.
- `node-v24.24.0-darwin-arm64`, with npm 11.21.3.

The launcher checks their bytes before asking whether to use Node alone or Node and OSS. It saves the selected paths in the new private workspace. If the folder is missing or fails verification, you can continue with Starter. The Node setup screen gives the reason when tools are unavailable. Adding either exercise does not approve a campaign or start work.

In **Create factory**, select **Node.js and npm migration demo** to prepare a plan. Review the exact tool pairs and authorize the pilot before it runs. Its verified package goes to a local demo inbox.

For OSS, select **OSS Contributor**, choose the prepared registration, then choose **Connect workspace**. Open the workspace, choose **Queue the example**, and confirm **Start local pass**. While triage is still accepting notes, write your note and choose **Queue note**. Check the attempt and delivery status, then open **Verification and receipt** for the checked package. The example uses synthetic input and scripted executors. It produces local evidence and has no external write transport. An actual factory requires its own approved registration and executor configuration.

**Queue note** uses the exact saved revision for that stage. If another tab saves a newer version, choose **Load saved note**, check the text, and queue it again. A queued receipt means delivery is pending. A delivered receipt names the stage that received it.

**Load an approved executor profile** accepts a version 1 loopback profile and the SHA-256 supplied separately by your operator. Starter remains the default. Choose among the registered model names in Settings and, for authorized offline Ollama routes, in the setup wizard. An OpenAI-compatible loopback profile can be used for work but does not meet the existing wizard's offline Ollama requirement. ACP and Codex require a separate trusted bridge registration in the stopped host's private configuration. [Executor setup](Switchyard.app/Contents/Resources/source/packaging/EXECUTORS.md)

## Return or stop

Closing the tab leaves the host running. Open Switchyard again, choose **Continue my instance**, select the same folder, and enter the new code in the browser. The old code and the closed tab cannot authorize the next tab.

Choose **Stop my instance** and select the same folder to stop its host. Continue the same folder to restart it. The port can change. The history stays in the workspace. If an Open request has **Outcome unknown**, check **Recent session requests** and **Sessions**. Start a fresh session if needed.

With OSS training configured, keep the workspace at its original location and keep the approved Node 24 files in place. If you moved the workspace, return it to its original path before continuing. A Starter-only workspace can be moved after its host stops. Separate workspaces use separate folders. People sharing one operating-system account also share access to its private files.

## Requirements and rebuild

The unsigned Finder app checks these locations in order for Python 3.11 or newer: `/opt/homebrew/bin/python3`, `/usr/local/bin/python3`, and `/Library/Frameworks/Python.framework/Versions/Current/bin/python3`. Node and OSS training need Python 3.12 or newer on an Apple silicon Mac with Seatbelt. Finder and Gatekeeper apply the owner's normal system policy. On Linux, use the Python launcher with Tk, a browser, and a filesystem that supports private Unix sockets and POSIX locks. The training paths require macOS. Windows and remote browser access are outside this package.

```sh
python3 -IB "Switchyard.app/Contents/Resources/source/apps/factory_host/local.py" --doctor
python3 -IB packaging/build_local.py "$FACTORY_BOOTSTRAP" "$FACTORY_RELEASE" "$OUTPUT" \
  --oss-source "$OSS_SOURCE_ARCHIVE" --oss-fixture "$SEALED_OSS_FIXTURE"
```

Run the builder from the Starter source root. It verifies the two Factory files, the separate OSS source archive and the sealed two-file fixture. For a checkout build, use a new output path under `.switchyard-local-1.0.1/`. That directory is reserved for this local release and ignored by Git. Keep approved build inputs and any separately supplied Node/npm distributions alongside the app there. Choose a different folder outside the checkout and app for your private workspace.
