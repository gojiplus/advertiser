"""Preview and apply retention to one Bluesky repository."""

import argparse
import hashlib
import json
import os
import sys
from collections import Counter
from datetime import UTC, datetime, timedelta

from atproto import Client, models

DID = "did:plc:qu32s4qnz6t5yprqnzxb6rvj"
HANDLE = "soodoku.bsky.social"
PDS = "https://lionsmane.us-east.host.bsky.network"
ACCOUNTS = {
    HANDLE: (DID, PDS),
    "sudasia.bsky.social": (
        "did:plc:symxk23ddhd4ol7gcqxsthlp",
        "https://gomphidius.us-west.host.bsky.network",
    ),
}
COLLECTIONS = {
    "posts": "app.bsky.feed.post",
    "reposts": "app.bsky.feed.repost",
    "likes": "app.bsky.feed.like",
}


def contents(record):
    return record.value.model_dump(by_alias=True, exclude_none=True)


def pinned_post(repo, did):
    profile = repo.get_record(
        {"repo": did, "collection": "app.bsky.actor.profile", "rkey": "self"}
    )
    return contents(profile).get("pinnedPost", {}).get("uri")


def candidates(repo, kinds, cutoff, did):
    pin = pinned_post(repo, did)
    result = {}
    for kind in kinds:
        collection = COLLECTIONS[kind]
        params = {"repo": did, "collection": collection, "limit": 100}
        cursors = set()
        while True:
            page = repo.list_records(params)
            for record in page.records:
                prefix = f"at://{did}/{collection}/"
                if not record.uri.startswith(prefix):
                    raise ValueError("Unexpected record owner or collection")
                key = record.uri.removeprefix(prefix)
                if not key or "/" in key or not record.cid:
                    raise ValueError("Invalid record identity")
                value = contents(record)
                if value["$type"] != collection:
                    raise ValueError("Unexpected record type")
                created = datetime.fromisoformat(value["createdAt"])
                if created < cutoff and record.uri != pin:
                    result[record.uri] = (collection, key, record.cid)
            if not page.cursor:
                break
            if page.cursor in cursors:
                raise ValueError("Repeated pagination cursor")
            cursors.add(page.cursor)
            params["cursor"] = page.cursor
    return result


def digest(records, days, kinds, did):
    payload = [did, days, sorted(kinds), sorted(records.items())]
    return hashlib.sha256(json.dumps(payload).encode()).hexdigest()


def apply_batches(repo, records, revision, did):
    ordered = sorted(records.values())
    for start in range(0, len(ordered), 50):
        end = start + 50
        batch = ordered[start:end]
        result = repo.apply_writes(
            {
                "repo": did,
                "swap_commit": revision,
                "writes": [
                    models.ComAtprotoRepoApplyWrites.Delete(
                        collection=collection, rkey=key
                    )
                    for collection, key, _ in batch
                ],
            }
        )
        if result.commit is None:
            raise ValueError("Server did not return a repository commit")
        revision = result.commit.cid
        print(f"Deleted {start + len(batch)}/{len(ordered)}", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--days", type=int, default=60)
    parser.add_argument(
        "--kinds", choices=COLLECTIONS, nargs="+", default=["posts", "reposts"]
    )
    parser.add_argument("--apply", metavar="PREVIEW_SHA256")
    parser.add_argument("--account", choices=ACCOUNTS, default=HANDLE)
    args = parser.parse_args()
    did, pds = ACCOUNTS[args.account]
    if not 1 <= args.days <= 36500:
        parser.error("--days must be between 1 and 36500")
    kinds = sorted(set(args.kinds))
    public = Client(pds).com.atproto
    revision = public.sync.get_latest_commit({"did": did}).cid
    repo = public.repo
    cutoff = datetime.now(UTC).replace(
        hour=0, minute=0, second=0, microsecond=0
    ) - timedelta(days=args.days)
    records = candidates(repo, kinds, cutoff, did)
    fingerprint = digest(records, args.days, kinds, did)
    counts = Counter(c for c, _, _ in records.values())
    print(f"Account: {args.account} ({did})\nOlder than: {cutoff.isoformat()}")
    for kind in kinds:
        print(f"{kind}: {counts[COLLECTIONS[kind]]}")
    print(f"Preview SHA256: {fingerprint}", flush=True)
    if args.apply is None:
        return
    if args.apply != fingerprint:
        parser.error("Records changed. Run a fresh preview.")
    if not records:
        return
    password = os.environ.get("BSKY_PASSWORD")
    if not password:
        parser.error(
            "Set BSKY_PASSWORD to the selected account's Bluesky app password."
        )
    client = Client(pds)
    client.login(args.account, password, fetch_bsky_profile=False)
    if client.com.atproto.server.get_session().did != did:
        raise ValueError("Authenticated account differs from the configured account")
    apply_batches(client.com.atproto.repo, records, revision, did)


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        # SDK exceptions may contain request details; never log credentials.
        sys.exit(f"Cleanup stopped ({type(error).__name__}). Run a new preview.")
