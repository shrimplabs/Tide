import pytest

from tide.store import Limits, Store, TideError


@pytest.fixture
def s(tmp_path):
    s = Store(str(tmp_path / "t.db"), Limits(body_bytes=100, sends_per_minute=5, unread_per_agent=3))
    s.add_agent("alice")
    s.add_agent("bob")
    for i in range(3):
        s.add_agent(f"w{i}", group="workers")
    yield s
    s.close()


def test_nobody_can_talk_by_default(s):
    assert s.contacts("alice") == []
    with pytest.raises(TideError):
        s.post("alice", "bob", "hi")


def test_rules_are_one_way(s):
    s.allow("alice", "bob")
    s.post("alice", "bob", "hi")
    with pytest.raises(TideError):
        s.post("bob", "alice", "hi")


def test_workers_reach_alice_but_not_bob(s):
    s.allow("group:workers", "alice")
    s.post("w0", "alice", "done")
    with pytest.raises(TideError):
        s.post("w0", "bob", "hi")


def test_unknown_and_forbidden_look_the_same(s):
    def refusal(to):
        with pytest.raises(TideError) as e:
            s.post("w0", to, "x")
        return str(e.value).replace(to, "X")

    assert refusal("bob") == refusal("nobody")


def test_group_send_shares_a_thread(s):
    s.allow("alice", "group:workers")
    sent = s.post("alice", "group:workers", "stop")
    assert [m["to"] for m in sent] == ["w0", "w1", "w2"]
    assert len({m["thread"] for m in sent}) == 1


def test_mail_repeats_until_acked_by_its_owner(s):
    s.allow("alice", "bob")
    mid = s.post("alice", "bob", "hi")[0]["id"]
    assert s.inbox("bob") == s.inbox("bob") != []
    assert s.ack("alice", [mid]) == 0
    assert s.ack("bob", [mid]) == 1
    assert s.inbox("bob") == []


def test_reply_keeps_thread_and_needs_your_own_mail(s):
    s.allow("*", "*")
    first = s.post("alice", "bob", "hi")[0]
    assert s.post("bob", "alice", "yo", first["id"])[0]["thread"] == first["thread"]
    with pytest.raises(TideError):
        s.post("w0", "bob", "me too", first["id"])


def test_limits(s):
    s.allow("*", "*")
    with pytest.raises(TideError, match="over"):
        s.post("alice", "bob", "x" * 101)
    for _ in range(3):
        s.post("alice", "bob", "x")
    with pytest.raises(TideError, match="full"):
        s.post("alice", "bob", "x")
    with pytest.raises(TideError, match="Rate"):
        s.post("alice", "group:workers", "x")
    assert s.inbox("w0") == []


def test_rotate_and_remove(s):
    old = s.rotate("bob")
    new = s.rotate("bob")
    assert s.authenticate(old) is None and s.authenticate(new) == "bob"
    s.allow("alice", "bob")
    s.post("alice", "bob", "private")
    s.remove_agent("bob")
    assert s.authenticate(new) is None
    s.add_agent("bob")
    assert s.inbox("bob") == [] and s.contacts("alice") == []
