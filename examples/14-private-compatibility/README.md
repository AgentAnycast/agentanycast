# Recover a private compatibility check

Two owners expose the same task through Python and Node. Compare how much a second assistant can confirm when history disappears or the original acknowledgment is lost.

## Quick exercise

From the installed delegation preview's agentanycast-client directory set p to its absolute Python 3.14 interpreter. For a source checkout use compare.py in this directory instead of compatibility/compare.py.

```sh
"$p" -I compatibility/compare.py --quick --owner python
```

## Compare recovery paths

Use Node 25 for the second owner. Keep the output private.

```sh
"$p" -I compatibility/compare.py > comparison.jsonl
"$p" -I compatibility/compare.py --guards > controls.jsonl
```

Distinguish finding a ticket, locating an A2A task, matching an accepted input and proving actual execution. A receipt can establish the input under the service's trust boundary. A result must still match the current build, environment and acceptance conditions. Keep an ambiguous operation unresolved and ask the owner before doing more work.

See the independent job exercise in example 16 for failure between acceptance and the CI result.
