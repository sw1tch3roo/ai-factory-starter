"""Trusted verifier for a single bounded amount classification rule."""

from pathlib import Path

from apps.factory_sessions.protocols import Failure, json_read
from .setup import dump, sha


MAX_AMOUNT = 10_000
GENERATOR = "draft-rule"
AUTHOR = "classify"
REVIEWER = "check-rule"


def integer(value, low, high):
    return type(value) is int and low <= value <= high


def classify(amount, threshold):
    return "review" if amount >= threshold else "pass"


def validate_draft(data):
    if not isinstance(data, dict) or set(data) != {"goal", "threshold", "example"}:
        raise Failure("unsupported_scenario")
    example = data["example"]
    if (not isinstance(data["goal"], str) or not 1 <= len(data["goal"].strip()) <= 300
            or not integer(data["threshold"], 1, MAX_AMOUNT)
            or not isinstance(example, dict) or set(example) != {"amount", "result"}
            or not integer(example["amount"], 0, MAX_AMOUNT)
            or example["result"] != classify(example["amount"], data["threshold"])):
        raise Failure("unsupported_scenario")
    return data


def check_source(source, requirements):
    if (not isinstance(source, dict) or set(source) != {"operation", "threshold"}
            or source["operation"] not in ("at_least", "equal", "always")
            or not integer(source["threshold"], 1, MAX_AMOUNT)):
        return {"schema": False, "positive": False, "hidden": False, "coverage": 0}

    def run(amount):
        if source["operation"] == "at_least":
            return classify(amount, source["threshold"])
        if source["operation"] == "equal":
            return "review" if amount == source["threshold"] else "pass"
        return "review"

    example = requirements["example"]
    positive = run(example["amount"]) == example["result"]
    others = [amount for amount in range(MAX_AMOUNT + 1) if amount != example["amount"]]
    hidden = all(run(amount) == classify(amount, requirements["threshold"]) for amount in others)
    # The installation executes just this one operation.
    return {"schema": source["operation"] == "at_least", "positive": positive,
            "hidden": hidden, "coverage": len(others) if hidden else None}


class Rules:
    sources = (Path(__file__).resolve(),)

    def __init__(self, spec, store):
        self.spec, self.store = spec, store
        self.tasks = (GENERATOR,) if spec["phase"] == "draft" else (AUTHOR, REVIEWER)
        self.requirements = validate_draft(spec["requirements"])
        if self.tasks != (GENERATOR,) and not self.passes(check_source(spec["source"], self.requirements)):
            raise Failure("unverified_rule")

    @staticmethod
    def passes(evidence):
        return all(evidence[k] is True for k in ("schema", "positive", "hidden")) and evidence["coverage"] > 0

    def plan(self, task):
        if task not in self.tasks:
            raise Failure("unknown_task")
        draft = task == GENERATOR
        batch = self.store.read("@batch")
        snap = {"requirements": self.requirements} if draft else {"batch": batch, "source": self.spec["source"]}
        admission = draft or batch is not None
        if task == REVIEWER:
            rows = self.store.attempts(AUTHOR)
            point = rows[-1] if rows else {}
            packet = point.get("packet") or {}
            match = packet.get("report", {}).get("evidence", {}).get("batch") == batch
            admission = admission and match and point.get("status") in ("ready_for_review", "approved")
            snap["author_packet"] = packet.get("packet_hash") if admission else None
        handoff = ({"goal": self.requirements["goal"], "example": self.requirements["example"],
                    "threshold": self.requirements["threshold"],
                    "format": {"operation": "at_least", "threshold": "integer"}}
                   if draft else {"input": batch["amount"] if batch else None, "rule": self.spec["source"],
                                  "format": {"result": "pass or review"}})
        raw = dump(snap).encode()
        return {"input_version": sha(raw), "inputs": {"rule": raw}, "handoff": handoff,
                "admission": "allow" if admission else "deny",
                "limits": {"attempts": 1 if draft else 10, "spend": 1 if draft else 10, "spend_unit": "handoffs"}}

    def input(self, version, amount):
        if not integer(amount, 0, MAX_AMOUNT):
            raise Failure("invalid_amount")
        if self.plan(AUTHOR)["input_version"] != version:
            raise Failure("stale_task")
        old = self.store.read("@batch")
        self.store.save("@batch", {"amount": amount, "number": old["number"] + 1 if old else 1})

    def artifact(self, proposal):
        return dump(proposal).encode()

    def verify(self, task, plan, proposal, artifact):
        snap = json_read(plan["inputs"]["rule"])
        if task == GENERATOR:
            evidence = check_source(proposal, snap["requirements"])
            passed = self.passes(evidence)
        else:
            batch = snap["batch"]
            # Compare the running rule with the owner's criterion and the supplied result.
            observed = classify(batch["amount"], snap["source"]["threshold"])
            expected = classify(batch["amount"], self.requirements["threshold"])
            passed = proposal == {"result": observed} and observed == expected
            evidence = {"batch": batch, "observed": observed, "expected": expected}
            if task == REVIEWER:
                evidence["author_packet"] = snap["author_packet"]
                passed = passed and bool(snap["author_packet"])
        return {"outcome": "passed" if passed else "rejected", "evidence": evidence}
