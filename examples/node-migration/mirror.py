"""Publish and consume snapshots from a host-owned offline release mirror."""

import argparse
from datetime import date
import fcntl
from pathlib import Path
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
from support import decode, encode, fingerprint, identifier, need, object_keys, read, sha

FEEDS = ("node-index.json", "node-schedule.json", "npm-metadata.json")
LIMIT = 16 * 1024 * 1024


def publish(root, provider, sequence, observed_on, source):
    """The trusted publisher calls this after validating the origin of the three responses."""
    policy = decode(read(root / "instance.json"))["mirror"]
    need(identifier(provider) == policy["provider"], "unrecognized mirror publisher")
    bodies = {name: read(source / name) for name in FEEDS}
    for body in bodies.values():
        decode(body)
    payload = {"provider": provider, "sequence": sequence, "observed_on": observed_on.isoformat(),
               "contents": {name: body.decode() for name, body in bodies.items()},
               "hashes": {name: sha(body) for name, body in bodies.items()}}
    with (root / "service.lock").open("ab") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        present = root / "mirror.json"
        if present.exists():
            prior = decode(read(present, LIMIT))
            if prior == payload:
                return summary(prior)
            need(sequence > prior["sequence"] and payload["observed_on"] >= prior["observed_on"],
                 "mirror publication must advance its sequence and date")
        need(type(sequence) is int and sequence > 0, "invalid mirror sequence")
        data = encode(payload)
        need(len(data) <= LIMIT, "mirror snapshot exceeds its size limit")
        with tempfile.NamedTemporaryFile(dir=root, prefix=".mirror-", delete=False) as file:
            file.write(data)
            path = Path(file.name)
        try:
            path.replace(present)
        finally:
            path.unlink(missing_ok=True)
    return summary(payload)


def summary(payload):
    return {key: payload[key] for key in ("provider", "sequence", "observed_on", "hashes")}


def current(root, policy, today, previous):
    payload = decode(read(root / "mirror.json", LIMIT))
    object_keys(payload, ("provider", "sequence", "observed_on", "contents", "hashes"))
    info = summary(payload)
    need(info["provider"] == policy["provider"] and type(info["sequence"]) is int and info["sequence"] > 0,
         "mirror publisher or sequence does not match the trusted input")
    object_keys(info["hashes"], FEEDS)
    object_keys(payload["contents"], FEEDS)
    need(all(type(payload["contents"][name]) is str for name in FEEDS), "invalid mirror content")
    bodies = {name: payload["contents"][name].encode() for name in FEEDS}
    need(info["hashes"] == {name: sha(body) for name, body in bodies.items()}, "mirror content hash mismatch")
    observed = date.fromisoformat(info["observed_on"])
    need(0 <= (today - observed).days <= policy["max_age_days"], "mirror snapshot is stale or future-dated")
    if previous:
        need(info == summary(previous) or (info["sequence"] > previous["sequence"] and
             info["observed_on"] >= previous["observed_on"]), "mirror sequence rolled back or was reused")
    return payload, bodies


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--provider", required=True)
    parser.add_argument("--sequence", type=int, required=True)
    parser.add_argument("--observed-on", type=date.fromisoformat, required=True)
    args = parser.parse_args()
    print(encode(publish(args.root, args.provider, args.sequence, args.observed_on, args.source)).decode())


if __name__ == "__main__":
    main()
