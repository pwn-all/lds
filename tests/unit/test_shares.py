"""Test share-link tokens, expiry, viewer caps, revocation and failure throttling."""

import asyncio
import time

import pytest

from lds.core.errors import LdsError
from lds.core.events import EventBus
from lds.core.logging import redactor
from lds.services import shares


class Audit:
    def __init__(self):
        self.rows = []

    async def record(self, action, **kw):
        self.rows.append((action, kw))


class Container:
    def __init__(self):
        self.audit, self.bus = Audit(), EventBus()


async def test_a_link_keeps_only_its_tokens_hash_and_finds_it_again():
    c = Container()
    links = shares.Shares(c)
    s, token = await links.create("P1", "T1", 30, 3, "admin")
    assert len(token) >= 43 and s.digest == shares.digest(token) and token not in repr(s.public())
    assert links.find(token) is s and links.find(token + "x") is None and links.find("") is None
    assert redactor.scrub(f"GET /s/{token} HTTP/1.1") == "GET /s/*** HTTP/1.1"  # registered with the log redactor
    assert s.expires_at == pytest.approx(time.time() + 1800, abs=2)
    action, kw = c.audit.rows[0]
    assert action == "share.created" and kw["details"] == {"share": s.id, "target_id": "T1", "ttl_minutes": 30,
                                                           "max_viewers": 3}  # fmt: skip
    assert token not in str(c.audit.rows)
    await links.close()
    with pytest.raises(LdsError):
        await links.create("P1", "T1", 0, 3, "admin")
    with pytest.raises(LdsError):
        await links.create("P1", "T1", 1441, 3, "admin")


async def test_expiry_revokes_the_link_and_closes_its_viewers():
    c = Container()
    links = shares.Shares(c)
    s, token = await links.create("P1", "T1", 1, 3, "admin")
    viewer = links.admit(s)
    s.timer.cancel()
    s.timer = asyncio.get_running_loop().call_later(0.05, links._expire, s.id)  # one minute, made short
    await asyncio.sleep(0.2)
    assert viewer.is_set() and links.find(token) is None and s.id not in links.links
    assert [a for a, _kw in c.audit.rows] == ["share.created", "share.expired"]
    s2, token2 = await links.create("P1", "T1", 1, 3, "admin")
    s2.expires_at = time.time() - 1
    assert links.find(token2) is None
    await links.close()


async def test_the_viewer_cap_and_revoke():
    c = Container()
    links = shares.Shares(c)
    s, _token = await links.create("P1", "T1", 30, 2, "admin")
    a, b = links.admit(s), links.admit(s)
    assert a and b and links.admit(s) is None and s.public()["viewers"] == 2
    links.leave(s, a)
    assert (c3 := links.admit(s)) is not None
    assert await links.revoke(s.id, "admin") and b.is_set() and c3.is_set()
    assert not await links.revoke(s.id, "admin")
    assert c.audit.rows[-1][0] == "share.revoked" and c.audit.rows[-1][1]["details"]["reason"] == "revoked"
    await links.close()


async def test_the_profiles_stop_revokes_its_links():
    c = Container()
    links = shares.Shares(c)
    s, _t = await links.create("P1", "T1", 30, 3, "admin")
    other, _t2 = await links.create("P2", "T2", 30, 3, "admin")
    viewer = links.admit(s)
    await asyncio.sleep(0)
    c.bus.publish("profile.status", id="P1", status="STOPPING", previous="RUNNING")
    await asyncio.sleep(0.05)
    assert viewer.is_set() and s.id not in links.links and other.id in links.links
    assert "STOPPING" in c.audit.rows[-1][1]["details"]["reason"]
    await links.close()


async def test_a_wrong_token_gets_404_then_the_login_throttle(anon):
    codes = [(await anon.get("http://127.0.0.1:8765/s/" + "x" * 43)).status_code for _ in range(4)]
    assert codes[:3] == [404, 404, 404] and codes[3] == 429, codes


async def test_sharing_a_stopped_profile_is_refused(api):
    p = (await api.post("/profiles", json={"name": "not running"})).json()
    r = await api.post(f"/profiles/{p['id']}/shares", json={"target_id": "T1"})
    assert r.status_code == 409 and r.json()["code"] == "not_running"
    assert (
        await api.post(f"/profiles/{p['id']}/shares", json={"target_id": "T1", "ttl_minutes": 2000})
    ).status_code == 422
    assert (await api.get(f"/profiles/{p['id']}/shares")).json() == []
    assert (await api.delete(f"/profiles/{p['id']}/shares/nope")).status_code == 404


async def test_a_revoked_link_is_still_redacted_from_log_paths():
    links = shares.Shares(Container())
    s, token = await links.create("P1", "T1", 30, 3, "admin")
    assert token not in repr(s) and redactor.scrub("/s/" + token) == "/s/***"
    await links.revoke(s.id, "admin")
    assert redactor.scrub("/api/v1/s/" + token + "/ws") == "/api/v1/s/***/ws"
    await links.close()
