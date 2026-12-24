"""Runs the real server on a real port and talks to it with the MCP client."""

import os
import socket
import subprocess
import sys
import time

import anyio
import httpx2
import pytest
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

from tide.store import Store


@pytest.fixture
def bus(tmp_path):
    db = str(tmp_path / "t.db")
    s = Store(db)
    tokens = {n: s.add_agent(n) for n in ("alice", "bob")}
    tokens |= {f"w{i}": s.add_agent(f"w{i}", group="workers") for i in range(50)}
    s.allow("alice", "bob")
    s.allow("bob", "alice")
    s.allow("group:workers", "alice")
    with socket.socket() as k:
        k.bind(("127.0.0.1", 0))
        port = k.getsockname()[1]
    proc = subprocess.Popen(
        [sys.executable, "-m", "tide.cli", "--db", db, "serve", "--port", str(port)],
        env={**os.environ, "PYTHONPATH": "src"},
    )
    for _ in range(100):
        with socket.socket() as k:
            if k.connect_ex(("127.0.0.1", port)) == 0:
                break
        time.sleep(0.1)
    yield f"http://127.0.0.1:{port}/mcp", tokens, s
    proc.terminate()
    proc.wait(10)
    s.close()


async def call(url, token, tool, **args):
    async with httpx2.AsyncClient(headers={"Authorization": f"Bearer {token}"}, timeout=40, trust_env=False) as http:
        async with Client(streamable_http_client(url, http_client=http)) as c:
            return await c.call_tool(tool, args)


def test_bad_token_is_refused(bus):
    url, _, _ = bus
    for headers in ({}, {"Authorization": "Bearer nope"}):
        assert httpx2.post(url, json={}, headers=headers, trust_env=False).status_code == 401


def test_two_claudes_talk(bus):
    url, t, _ = bus

    async def go():
        got = {}

        async def listen():
            got["r"] = await call(url, t["bob"], "read_inbox", wait_seconds=20)

        async with anyio.create_task_group() as tg:
            tg.start_soon(listen)
            await anyio.sleep(1)
            await call(url, t["alice"], "post_message", to="bob", body="ready?")
        msg = got["r"].structured_content["messages"][0]
        assert (msg["from"], msg["body"]) == ("alice", "ready?")
        await call(url, t["bob"], "post_message", to="alice", body="Deal", reply_to=msg["id"])
        await call(url, t["bob"], "ack", ids=[msg["id"]])
        back = (await call(url, t["alice"], "read_inbox")).structured_content["messages"][0]
        assert back["thread"] == msg["thread"]

    anyio.run(go)


def test_fifty_workers_at_once(bus):
    url, t, _ = bus

    async def go():
        async with anyio.create_task_group() as tg:
            for i in range(50):
                tg.start_soon(lambda i=i: call(url, t[f"w{i}"], "post_message", to="alice", body=f"done {i}"))
        inbox = (await call(url, t["alice"], "read_inbox", limit=100)).structured_content["messages"]
        assert {m["from"] for m in inbox} == {f"w{i}" for i in range(50)}
        refused = await call(url, t["w0"], "post_message", to="bob", body="hi")
        assert refused.is_error and "cannot message" in refused.content[0].text

    anyio.run(go)


def test_revoked_token_stops_at_once(bus):
    url, t, s = bus
    s.remove_agent("w0")
    r = httpx2.post(url, json={}, headers={"Authorization": f"Bearer {t['w0']}"}, trust_env=False)
    assert r.status_code == 401
