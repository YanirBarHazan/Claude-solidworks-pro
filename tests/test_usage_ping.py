"""The anonymous usage count is off unless the user opts in, a company policy beats the user, at most one ping a
week, and the ping carries only a random install id, the version and the plan."""
import json
import uuid

import pytest

import policy
import usage_ping as up


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(up, "STATE", str(tmp_path / "usage.json"))
    monkeypatch.setattr(up, "HOME", str(tmp_path))
    monkeypatch.setenv("SWPOLICY_FILE", str(tmp_path / "policy.json"))
    return tmp_path


def test_off_by_default(home):
    sent = []
    assert up.maybe_send("", settings={}, post=sent.append) == "off"
    assert not sent


def test_opted_in_sends_once_a_week_and_only_three_fields(home):
    sent = []
    post = lambda b: sent.append(b) or True
    on = {"usage_ping": True}
    t = 1796700000
    assert up.maybe_send("PRO: active (pro, active, features current)", on, now=t, post=post) == "sent"
    assert up.maybe_send("", on, now=t + 3600, post=post) == "already"
    assert up.maybe_send("", on, now=t + 8 * 86400, post=post) == "sent"
    assert len(sent) == 2
    assert set(sent[0]) == {"install_id", "version", "plan"}
    assert sent[0]["plan"] == "pro" and sent[1]["plan"] == "free"
    assert sent[0]["install_id"] == sent[1]["install_id"]
    uuid.UUID(sent[0]["install_id"], version=4)


def test_company_policy_beats_the_user(home):
    (home / "policy.json").write_text(json.dumps({"usage_ping": False}))
    assert up.maybe_send("", {"usage_ping": True}, post=lambda b: True) == "off"
    (home / "policy.json").write_text(json.dumps({"pro": False}))      # no licence server at all: no ping either
    assert up.maybe_send("", {"usage_ping": True}, post=lambda b: True) == "off"


def test_failure_is_retried_next_start(home):
    assert up.maybe_send("", {"usage_ping": True}, post=lambda b: False) == "failed"
    assert up.maybe_send("", {"usage_ping": True}, post=lambda b: True) == "sent"


def test_plan_of_unknown_line_is_free():
    assert up.plan_of("PRO: not active. ...") == "free"
    assert up.plan_of("PRO: active (company, active)") == "company"
    assert up.plan_of("PRO: active (weird, x)") == "free"
