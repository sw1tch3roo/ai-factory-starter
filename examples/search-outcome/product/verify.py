"""Trusted probe for the declarative search outcome table."""

import ast
import json
import sys

SOURCE = "product/src/outcomes.py"
KEYS = {"complete_empty", "complete_matches", "partial_read"}
OUTCOMES = {"empty", "results", "incomplete"}


def read_table(source):
    statements = ast.parse(source).body
    if len(statements) != 1 or not isinstance(statements[0], ast.Assign):
        raise ValueError("expected one assignment")
    assignment = statements[0]
    if (len(assignment.targets) != 1 or not isinstance(assignment.targets[0], ast.Name)
            or assignment.targets[0].id != "OUTCOMES" or not isinstance(assignment.value, ast.Dict)):
        raise ValueError("expected a dictionary assigned to OUTCOMES")
    keys, values = assignment.value.keys, assignment.value.values
    if any(not isinstance(node, ast.Constant) or not isinstance(node.value, str)
           for node in (*keys, *values)):
        raise ValueError("expected string literals")
    table = {key.value: value.value for key, value in zip(keys, values)}
    if len(keys) != len(KEYS) or table.keys() != KEYS or not OUTCOMES.issuperset(table.values()):
        raise ValueError("unexpected keys or outcomes")
    return table


def classify(table, observation):
    complete = observation["complete"]
    matches = observation["matches"]
    if type(complete) is not bool or type(matches) is not int or matches < 0:
        raise ValueError("expected a completion flag and a nonnegative match count")
    if not complete:
        return table["partial_read"]
    return table["complete_matches" if matches else "complete_empty"]


def main():
    if sys.argv[1:] != ["--probe"]:
        raise SystemExit("expected --probe")
    request = json.load(sys.stdin)
    table = read_table(request["files"][SOURCE])
    observations = request["input"]
    if not isinstance(observations, list) or not observations:
        raise ValueError("expected a nonempty list of observations")
    print(json.dumps({"observed": [classify(table, item) for item in observations]}))


if __name__ == "__main__":
    main()
