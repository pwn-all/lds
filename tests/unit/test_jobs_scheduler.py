import asyncio

from lds.core.events import EventBus
from lds.core.jobs import JobDispatcher
from lds.models.db import Database, migrate
from lds.services.scheduler import ResourceScheduler


async def make_db(tmp_path):
    migrate(tmp_path / "t.db")
    return Database(tmp_path / "t.db")


async def test_a_job_reports_progress_from_many_tasks_at_once(tmp_path):
    """A job's own tasks report at once (open fonts: one per download): their writes queue, the job succeeds."""
    db = await make_db(tmp_path)
    d = JobDispatcher(db, EventBus(), workers=1)

    async def fan(ctx):
        await asyncio.gather(*(ctx.progress(i / 300, f"{i}") for i in range(300)))
        return {}

    d.register("fan", fan)
    await d.start()
    j = await d.submit("fan")
    assert (await d.wait(j.id, 60)).status == "succeeded"
    await d.stop()


async def test_jobs_progress_cancel_and_restart_recovery(tmp_path):
    db = await make_db(tmp_path)
    bus = EventBus()
    d = JobDispatcher(db, bus, workers=2)
    gate = asyncio.Event()

    async def quick(ctx):
        await ctx.progress(0.5, "half")
        return {"n": ctx.params["n"] * 2}

    async def slow(ctx):
        await gate.wait()
        return {}

    d.register("quick", quick)
    d.register("slow", slow)
    await d.start()
    j = await d.submit("quick", {"n": 21})
    done = await d.wait(j.id, 10)
    assert done.status == "succeeded" and done.result == {"n": 42} and done.progress == 1.0
    s = await d.submit("slow")
    for _ in range(50):
        if (await d.get(s.id)).status == "running":
            break
        await asyncio.sleep(0.05)
    await d.cancel(s.id)
    assert (await d.wait(s.id, 10)).status == "cancelled"
    # a job left "running" by a crashed server becomes "interrupted" on the next start
    s2 = await d.submit("slow")
    for _ in range(50):
        if (await d.get(s2.id)).status == "running":
            break
        await asyncio.sleep(0.05)
    await d.stop()
    d2 = JobDispatcher(db, bus, workers=1)
    d2.register("slow", slow)
    await d2.start()
    assert (await d2.get(s2.id)).status == "interrupted"
    await d2.stop()
    await db.close()


async def test_scheduler_limits_and_priorities(tmp_path):
    sched = ResourceScheduler(EventBus(), tmp_path, limits={"browser": 1}, min_free_ram_mb=1, min_free_disk_mb=1,
                              launch_timeout_s=5)
    order = []

    async def launch(pid):
        order.append(pid)

    await sched.start()
    f1 = sched.submit("a", "browser", 0, launch)
    await f1
    f_low = sched.submit("low", "browser", 0, launch)
    f_high = sched.submit("high", "browser", 10, launch)
    await asyncio.sleep(0.3)
    assert order == ["a"]  # slot held by "a" until it is released
    assert sched.queued()[0]["profile_id"] == "high"
    sched.release("a")
    await f_high
    sched.release("high")
    await f_low
    assert order == ["a", "high", "low"]
    sched.submit("x", "browser", 0, launch)
    assert sched.cancel("x")
    await sched.stop()


async def test_scheduler_deduplicates_concurrent_submits_for_same_profile(tmp_path):
    sched = ResourceScheduler(EventBus(), tmp_path, limits={"browser": 4}, min_free_ram_mb=1, min_free_disk_mb=1,
                              launch_timeout_s=5)
    started = asyncio.Event()
    release = asyncio.Event()
    calls = 0

    async def launch(_pid):
        nonlocal calls
        calls += 1
        started.set()
        await release.wait()

    await sched.start()
    try:
        # Submissions while queued or launching share one launch.
        f1 = sched.submit("dup", "browser", 0, launch)
        f2 = sched.submit("dup", "browser", 0, launch)
        assert len(sched.queued()) == 1
        await asyncio.wait_for(started.wait(), 5)
        f3 = sched.submit("dup", "browser", 0, launch)
        assert not sched.queued() and not f3.done()
        release.set()
        await asyncio.gather(f1, f2, f3)
        assert calls == 1
        # Even after launch finishes, a held profile is not launched a second time until released
        f4 = sched.submit("dup", "browser", 0, launch)
        await asyncio.sleep(0.15)
        assert calls == 1 and not f4.done()
        sched.release("dup")
        await asyncio.wait_for(f4, 5)
        assert calls == 2
        sched.release("dup")
    finally:
        await sched.stop()


async def test_scheduler_cancelling_one_waiter_preserves_shared_launch(tmp_path):
    sched = ResourceScheduler(EventBus(), tmp_path, limits={"browser": 2}, min_free_ram_mb=1,
                              min_free_disk_mb=1, launch_timeout_s=5)
    started = asyncio.Event()
    release = asyncio.Event()
    launches = []

    async def launch(pid):
        launches.append(pid)
        started.set()
        await release.wait()

    first = sched.submit("shared", "browser", 0, launch)
    queued = sched.submit("shared", "browser", 0, launch)
    first.cancel()
    assert not queued.cancelled()
    await sched.start()
    try:
        await asyncio.wait_for(started.wait(), 5)
        running = sched.submit("shared", "browser", 0, launch)
        queued.cancel()
        assert not running.cancelled()
        last = sched.submit("shared", "browser", 0, launch)
        release.set()
        await asyncio.wait_for(asyncio.gather(running, last), 5)
        assert launches == ["shared"] and sched.queued() == []
    finally:
        release.set()
        await sched.stop()
