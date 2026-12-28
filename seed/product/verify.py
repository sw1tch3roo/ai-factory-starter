"""Trusted adapter and command-line entry point for the example product."""

import argparse
import json
import sys
from pathlib import Path


DATA = "product/data/routes.json"
QUEUES = {"billing", "returns", "general"}


def route(routes, topic):
    if (not isinstance(topic, str) or not isinstance(routes, dict)
            or "default" not in routes
            or any(not isinstance(queue, str) or queue not in QUEUES for queue in routes.values())):
        raise ValueError("invalid topic or routing table")
    return routes.get(topic, routes["default"])


def observe(routes, scenario):
    if isinstance(scenario, str):
        return route(routes, scenario)
    if (not isinstance(scenario, dict) or set(scenario) != {"except_topic", "unknown_topic"}
            or not isinstance(scenario["except_topic"], str)
            or scenario["except_topic"] in ("default", scenario["unknown_topic"])):
        raise ValueError("invalid preservation scenario")
    unknown_queue = route(routes, scenario["unknown_topic"])
    return {
        "routes": {topic: queue for topic, queue in routes.items() if topic not in ("default", scenario["except_topic"])},
        "fallback": routes["default"],
        "unknown_queue": unknown_queue,
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("topic", nargs="?")
    parser.add_argument("--probe", action="store_true")
    args = parser.parse_args()
    if args.probe:
        request = json.load(sys.stdin)
        routes = json.loads(request["files"][DATA])
        print(json.dumps({"observed": observe(routes, request["input"])}))
    elif args.topic:
        routes = json.loads((Path(__file__).parent / "data/routes.json").read_text(encoding="utf-8"))
        print(route(routes, args.topic))
    else:
        parser.error("provide a topic")


if __name__ == "__main__":
    main()
