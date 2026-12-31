"""Independent local review of the deterministic migration recipes."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import migration
from node_migration import AUTO_REVIEWER, config
from support import Runner, decode, encode, fingerprint, need, sha

def decide(root, scratch, request):
    campaign, packet, artifact = (request[key] for key in ("campaign", "packet", "artifact"))
    context = artifact["plan"]
    proposal = packet["proposal"]
    cfg, tools = config(root)
    need(campaign["decision"] == {"value": "approved", "owner": cfg["roles"]["owner"]} and
         fingerprint({key: value for key, value in campaign.items() if key not in ("decision", "id")}) == campaign["id"],
         "pair decision does not bind the exact campaign")
    need(not campaign["blockers"] and context["campaign"] == campaign["id"] == proposal["campaign"] and
         context["installation"] == cfg["installation"] and context["project"] in campaign["scope"] and
         campaign["scope"] == cfg["projects"] and campaign["policy"] == cfg["policy"] and
         context["target"] == campaign["releases"]["target"] and context["recipes"] == campaign["policy"]["recipes"] and
         context["plan_expires"] == campaign["expires"], "project, target or policy is outside the approved campaign")
    project = context["project"]
    need(context["base_support"] in campaign["releases"]["approved"] and
         all(context["base_support"]["actual"][key] == project["base"][key] for key in ("node", "npm")),
         "baseline does not match the approved tools")
    need(proposal["strategy"] in ("metadata", "util-is-boolean", "local-dependency") and packet["spent"] == 0,
         "a separately authorized reviewer is required for this proposal")
    source = root / "projects" / project["id"]
    need(source.resolve() == source, "source path is outside the project scope")
    files = migration.snapshot(source, project["fixture"])
    rev = migration.revision(files)
    target = context["target"]["actual"]
    task = migration.task_id(project, rev, target)
    body = encode(artifact)
    need(rev == context["source_revision"] and task == proposal["task"] == context["task"] == packet["task_id"] and
         sha(body) == packet["artifact_hash"], "artifact or actual source does not match the reviewed task")
    # assess rebuilds the full artifact and runs checks on a fresh source copy with the pinned tools.
    report = migration.assess(Runner(scratch), tools, context, files, proposal, body)
    if report["outcome"] == "unavailable":
        return {"unavailable": "independent checks unavailable"}
    need(report["outcome"] == "passed" and report == packet["report"], "fresh independent evidence differs from the packet")
    return {"reviewer": AUTO_REVIEWER, "decision": "approved", "packet_hash": packet["packet_hash"],
            "artifact_hash": packet["artifact_hash"], "verification_hash": packet["verification_hash"]}


def main():
    root, scratch = map(Path, sys.argv[1:])
    try:
        data = sys.stdin.buffer.read(512 * 1024 + 1)
        need(len(data) <= 512 * 1024, "review request exceeds its limit")
        result = decide(root, scratch, decode(data))
    except (OSError, ValueError, KeyError, TypeError) as error:
        result = {"refused": str(error)}
    sys.stdout.buffer.write(encode(result))


if __name__ == "__main__":
    main()
