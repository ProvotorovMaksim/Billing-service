import asyncio
import json
from types import SimpleNamespace

import pytest

import worker


async def test_worker_dependency_gates(database):
    await worker.dependencies(None)
    await worker.dependencies(SimpleNamespace(
        list_topics=lambda timeout: SimpleNamespace(brokers={1: "ok"})
    ))
    with pytest.raises(RuntimeError, match="Broker unavailable"):
        await worker.dependencies(SimpleNamespace(
            list_topics=lambda timeout: SimpleNamespace(brokers={})
        ))


async def test_worker_backoff(monkeypatch, capsys):
    waits = []
    steps = []
    probes = []
    stop = asyncio.Event()

    async def probe(broker):
        probes.append(1)
        if len(probes) <= 7:
            raise ConnectionError()

    async def step():
        steps.append(len(probes))
        if len(steps) == 1:
            return False
        if len(steps) == 2:
            raise ConnectionError()
        stop.set()
        return True

    async def record(stop, delay):
        waits.append(delay)

    monkeypatch.setattr(worker, "dependencies", probe)
    monkeypatch.setattr(worker, "pause", record)
    await worker.run_loop("expire", stop, None, step)
    assert waits == [1, 2, 4, 8, 16, 30, 30, 1, 1]
    assert steps == [8, 8, 9]
    statuses = [json.loads(line)["status"] for line in capsys.readouterr().out.splitlines()]
    assert statuses == ["unavailable"] * 7 + ["ready", "unavailable", "ready"]


async def test_stop_during_startup(monkeypatch):
    stop = asyncio.Event()

    async def probe(broker):
        stop.set()

    async def step():
        pytest.fail("No claims during shutdown")

    monkeypatch.setattr(worker, "dependencies", probe)
    await worker.run_loop("expire", stop, None, step)

async def test_backoff_interruptible():
    stop = asyncio.Event()
    asyncio.get_running_loop().call_soon(stop.set)
    await asyncio.wait_for(worker.pause(stop, 30), 2)
    assert stop.is_set()


async def test_pending_schema(database, monkeypatch):
    async def pending(*args):
        return {"version_num": "bill_intake"}

    monkeypatch.setattr(worker, "one", pending)
    with pytest.raises(RuntimeError, match="Migration pending"):
        await worker.dependencies(None)


@pytest.mark.parametrize("head", ["bill_admin_controls", "admin_grant_binding"])
async def test_current_schema_heads_are_ready(database, monkeypatch, head):
    async def current(*args):
        return {"version_num": head}

    monkeypatch.setattr(worker, "one", current)
    await worker.dependencies(None)
