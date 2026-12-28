# Start a local AI factory

You need Python 3.11 or later on macOS or Linux. Start with a clean copy.

You can give an agent this request. "Run `python3 factory.py doctor` and `python3 factory.py demo`. Show me the diff and stop before editing or approving anything."

```sh
python3 factory.py doctor
python3 factory.py demo
```

The demo uses a fixed proposal. It checks that the original table sends `return` to `general` and the candidate sends it to `returns`. On both versions, it also checks every other rule, the value of `default`, and the queue for an unknown topic. The packet contains a one-line diff and reaches `ready_for_review`. With the same source files, running the demo again returns the same packet.

Running `demo` again resumes an unfinished attempt. If the revision changed, it closes its old attempt with zero spend. After the technical retries run out, another explicit call can open an attempt if the task has room under its limit.

```sh
python3 factory.py status route-return
python3 factory.py review route-return > .factory/review.json
```

Open `.factory/review.json` and inspect `diff` and `checks`. The `review` command reruns the checks and compares the packet with the stored one. When you decide to accept a proposal, record the decision against the packet hash you reviewed.

```sh
packet=$(python3 -c 'import json; print(json.load(open(".factory/review.json"))["packet_hash"])')
python3 factory.py review route-return --approve "$packet"
```

Use `--reject "$packet"` to decline the proposal. The decision stays in the local `.factory/` directory. The owner applies changes to the product separately.

## Create a project and hand off a task

```sh
python3 factory.py init ../route-factory
cd ../route-factory
python3 factory.py doctor
exchange=$(mktemp -d "${TMPDIR:-/tmp}/factory-exchange.XXXXXXXX")
python3 factory.py request route-return > "$exchange/request.json"
```

`init` requires a new directory. It checks the hash of the built-in example and copies it from `seed/product/` along with the starter files. The local `product/`, `.factory/`, Git metadata, caches, and other files stay behind.

Give the agent only `request.json`. It contains the goal, allowed context, a `response_template` with the identifiers filled in, and `response_instructions`. Check that you can share the context and task wording before sending it. Keep the project directory, review packet, and user environment outside the agent's access.

The agent returns one JSON object. Copy `schema`, `request_id`, `task_id`, and `revision` exactly from the template. In `replacements`, map each changed, permitted path to the complete new file text. Preserve the declared structure and value types. The owner reports spend separately through the CLI.

```json
{
  "schema": 1,
  "request_id": "<request_id>",
  "task_id": "route-return",
  "revision": "<revision>",
  "replacements": {
    "product/data/routes.json": "{\n  \"billing\": \"billing\",\n  \"return\": \"returns\",\n  \"default\": \"general\"\n}\n"
  }
}
```

```sh
python3 factory.py submit "$exchange/response.json"
python3 factory.py status route-return
python3 factory.py submit "$exchange/response.json" --spent 1
python3 factory.py review route-return
```

Save the response as `"$exchange/response.json"`. The first submission omits `--spent` and returns `usage_unknown`, leaving the attempt open. Here, `--spent 1` records one confirmed handoff.

Set `limits.spend` and `limits.spend_unit` in `product/factory.json` before issuing a request.

- Use `handoffs` for tools without usage telemetry. Count each confirmed task handoff, including a repeat. The owner records the actual count. This mode leaves tokens and money outside the CLI's accounting and limits.
- Use `tokens` when the owner can measure token use. Omit `--spent` if usage is unknown. Enter `0` only when you have confirmed zero usage. If you cannot establish the spend, keep the response for manual inspection. The attempt stays open and has no verified packet.

`doctor`, `request`, and the result show the spend unit. The first request fixes it for that task. Use a new task ID to change units. To settle an existing request, use the unit recorded in `status TASK`. Set any limits for the external agent before it runs.

If you know the spend and have no usable response, submit an empty `replacements` object with the original identifiers. The first empty response for a revision closes the attempt as `no_changes`. The next one on a new request closes as `duplicate_proposal`. Both count toward spend.

Running `request` again returns the same open request. If the baseline changes, submit the response for the old revision with its spend. The stale proposal skips verification against the new baseline. After a verification error, retry `submit` once with the same file and spend. The same completed proposal for the same revision gives `duplicate_proposal`, even on a new request. `status` gives a summary, while `status TASK` includes the latest packet and paths to saved attempt packets.

## Set up your own product

```sh
cp -R seed/product product
```

Set the mission, task list, and per-task limits in `product/factory.json`. In `product/tasks/<id>.json`, set the goal, admission (`allow`, `deny`, or `unknown`), format (`json` or `text`), context, and `writes`. Every write path must appear in the context. File names use lowercase ASCII letters, digits, dots, hyphens, and underscores. Put context files under `product/data/` or `product/src/`. JSON replacements must parse as JSON. Use `text` for proposals that replace source files.

In `goal`, describe the smallest useful change, the observable result, and what must stay the same. Include the schema and units where they affect the outcome. For example, "Keep `settings.json` a flat object. Set `retry_limit` to the integer 2 within the range of 0 to 5 attempts. Preserve other fields and their types." The request includes this wording and the context. Use a trusted adapter to check the behavior.

To adapt the router, add `"refund": "general"` to the baseline table. Replace `route-return` with `route-refund` in the task list and copy the task and scenario files under the new ID. Set the new `id` and ask to change only the `refund` queue to `returns`. In the scenario, set `defect.input` and `control.input.except_topic` to `refund`. Set `control.expected.routes` to `{"billing": "billing", "return": "general"}` and keep `fallback` and `unknown_queue` as `general`. Run `doctor` and `request route-refund`, then hand off the request JSON. You only need a custom `product/demo.json` to run a repeatable demo for your product.

For a new product, replace `product/verify.py`. The factory runs this trusted adapter with `--probe` in a separate temporary directory and gives it an empty environment. The adapter reads a JSON object from stdin, such as `{"input": ..., "files": {"product/src/rules.py": "..."}}`. The `files` object holds the permitted baseline or candidate texts. Write one JSON object with `observed` to stdout. Define a defect observation before and after the change, plus a separate control that should match on both versions. A timeout, a nonzero exit, or a missing observation is a verification error.

In the examples, the trusted adapter reads candidate text as data. The temporary directory alone provides no sandbox. If your checks must execute proposed code, use a sandbox you have verified and pass observations back through the trusted adapter. Check its access to the network, secrets, files, and other resources. The CLI runs only the trusted adapter, so review that code as part of the project.

```sh
python3 -B -m unittest discover -s tests
```

See [AGENTS.md](AGENTS.md) for the project map and [docs/lessons.md](docs/lessons.md) for integration checks. The source repository also has a Python example at `examples/search-outcome/README.md`. The `examples/` directory stays outside `init`.
