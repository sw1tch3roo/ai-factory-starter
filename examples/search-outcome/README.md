# Search outcomes

The baseline table treats a partial read as a successful search with no matches. The proposed fix gives partial reads their own outcome. The private scenario covers complete and partial reads, each with and without matches.

From the starter root, create separate copies for the demo and the handoff.

```sh
umask 077
sandbox=$(mktemp -d)
python3 -B factory.py init "$sandbox/demo"
cp -R examples/search-outcome/product "$sandbox/demo/product"
(cd "$sandbox/demo" && python3 -B factory.py doctor && python3 -B factory.py demo)

python3 -B factory.py init "$sandbox/agent"
cp -R examples/search-outcome/product "$sandbox/agent/product"
mkdir -m 700 "$sandbox/handoff"
(cd "$sandbox/agent" && python3 -B factory.py doctor)
(cd "$sandbox/agent" && python3 -B factory.py request search-incomplete) > "$sandbox/handoff/request.json"
```

The demo checks a fixed text replacement without a model and records zero external handoffs. In the second copy, give the agent only `request.json`. The product directory contains the check scenario and the demo solution. The adapter parses one assignment as a Python AST and reads its string literals without executing the source. This example provides no sandbox for arbitrary code.

The example sets the spend unit to `handoffs` before the first request. Each confirmed task assignment to an independent agent counts once. An acknowledgment without a new assignment costs nothing. The owner passes the confirmed count for the attempt in `submit --spent`. Use `--spent 1` for one confirmed handoff. This example has no token or money accounting.

Run the regression tests from the starter root.

```sh
python3 -B -m unittest discover -s examples/search-outcome -p 'test_search_outcome.py'
```
