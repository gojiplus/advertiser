import unittest
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from scripts import cleanup_bsky as cleanup


def record(key, date):
    collection = cleanup.COLLECTIONS["posts"]
    row = Mock(uri=f"at://{cleanup.DID}/{collection}/{key}", cid="cid-" + key)
    row.value.model_dump.return_value = {
        "$type": collection,
        "createdAt": date,
    }
    return row


class CleanupTests(unittest.TestCase):
    def test_pagination_cutoff_and_pin(self):
        old = record("old", "2020-02-01T00:00:00Z")
        pin = record("pinned", "2020-01-01T00:00:00Z")
        boundary = record("new", "2021-01-01T00:00:00Z")
        repo = Mock()
        repo.list_records.side_effect = [
            SimpleNamespace(records=[boundary], cursor="next"),
            SimpleNamespace(records=[old, pin], cursor=None),
        ]
        repo.get_record.return_value.value.model_dump.return_value = {
            "pinnedPost": {"uri": pin.uri}
        }
        cutoff = datetime(2021, 1, 1, tzinfo=UTC)
        assert list(cleanup.candidates(repo, ["posts"], cutoff, cleanup.DID)) == [
            old.uri
        ]
        assert repo.list_records.call_args.args[0]["cursor"] == "next"

    def test_review_binds_record_version_and_policy(self):
        value = {"uri": ("collection", "key", "old-cid")}
        before = cleanup.digest(value, 30, ["posts"], cleanup.DID)
        assert before != cleanup.digest(value, 31, ["posts"], cleanup.DID)
        assert before != cleanup.digest(value, 30, ["likes"], cleanup.DID)
        assert before != cleanup.digest(
            value, 30, ["posts"], cleanup.ACCOUNTS["sudasia.bsky.social"][0]
        )
        value["uri"] = ("collection", "key", "changed-cid")
        assert before != cleanup.digest(value, 30, ["posts"], cleanup.DID)

    def test_batches_stop_at_first_concurrent_write(self):
        rows = {
            str(i): (cleanup.COLLECTIONS["posts"], str(i), "cid") for i in range(120)
        }
        repo = Mock()
        repo.apply_writes.side_effect = [
            SimpleNamespace(commit=SimpleNamespace(cid="second")),
            ValueError("revision changed"),
        ]
        with (
            pytest.raises(ValueError, match="revision changed"),
            patch("builtins.print"),
        ):
            cleanup.apply_batches(repo, rows, "first", cleanup.DID)
        calls = repo.apply_writes.call_args_list
        assert [c.args[0]["swap_commit"] for c in calls] == ["first", "second"]
        assert len(calls[0].args[0]["writes"]) == 50


def test_public_preview_omits_record_identifiers(monkeypatch, capsys):
    post = record("private-key-must-not-appear", "2020-01-01T00:00:00Z")
    client = Mock()
    repo = client.com.atproto.repo
    repo.get_record.return_value.value.model_dump.return_value = {}
    repo.list_records.side_effect = [
        SimpleNamespace(records=[post], cursor=None),
        SimpleNamespace(records=[], cursor=None),
    ]
    monkeypatch.setattr(cleanup, "Client", lambda *args: client)
    monkeypatch.setattr("sys.argv", ["cleanup"])
    cleanup.main()
    output = capsys.readouterr().out
    assert "posts: 1" in output
    assert "reposts: 0" in output
    assert "private-key" not in output
    assert "at://" not in output
    client.login.assert_not_called()
