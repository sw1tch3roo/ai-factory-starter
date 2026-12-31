# Approved executor profiles on macOS

Prepare a JSON profile on the host. It names one approved loopback HTTP service and up to eight registered model choices. Give the workspace owner the file and its SHA-256 through a separate trusted channel. The example address and model names below are placeholders.

```json
{
  "version": 1,
  "connection": {
    "kind": "ollama",
    "url": "http://127.0.0.1:12345",
    "timeout": 20
  },
  "models": {
    "author": "approved-author:local",
    "reviewer": "approved-reviewer:local"
  }
}
```

Choose **New workspace with options**, then **Load an approved executor profile**. Select the file and enter its approved digest. The launcher accepts numeric loopback HTTP endpoints. Use `ollama` for an approved offline Ollama service or `openai` for an OpenAI-compatible loopback service. The timeout is in seconds, from 1 to 120. The launcher saves the approved settings in the new workspace and leaves the Starter executor as its default.

The existing role allowlists and admission rules still apply when a model is selected. Authorized offline Ollama routes can be assigned independently to the author, reviewer, and generator in the amount-rule wizard. An OpenAI-compatible profile provides work routes but does not satisfy the wizard's offline Ollama requirement. Provision ACP or Codex separately through the [trusted bridge contract](../apps/factory_host/README.md). An operator prepares and pins the bridge in the stopped workspace's private configuration. The browser selects registered routes and never supplies an executable path or an endpoint.

For a local operator run, select **New workspace** after launching with the profile file and digest explicitly. To register Node or Node and OSS at the same time, use `--tools-folder` and optionally `--oss-demo`.

```sh
python3 -IB "Switchyard.app/Contents/Resources/source/apps/factory_host/local.py" \
  --executor-profile "$APPROVED_PROFILE" "$PROFILE_SHA256" \
  --tools-folder "$APPROVED_NODE_DISTRIBUTIONS" --oss-demo
```
