import asyncio, sys, os
import pytest


async def test_shutdown(database):
    for role in ["expire", "reconcile", "publish"]:
        if role == "publish" and not os.getenv("LOCAL_KAFKA"):
            pytest.skip("requires isolated LOCAL_KAFKA")
        p = await asyncio.create_subprocess_exec(
            sys.executable,
            "worker.py",
            role,
            env=dict(
                os.environ,
                BANK_MODE="off",
                KAFKA_BOOTSTRAP_SERVERS=os.getenv("LOCAL_KAFKA", ""),
            ),
            stdout=asyncio.subprocess.PIPE,
        )
        try:
            assert b"started" in await asyncio.wait_for(p.stdout.readline(), 60)
            p.terminate()
            assert await asyncio.wait_for(p.wait(), 40) == 0
            assert b"stopped" in await p.stdout.read()
        finally:
            if p.returncode is None:
                p.kill()
                await p.wait()
