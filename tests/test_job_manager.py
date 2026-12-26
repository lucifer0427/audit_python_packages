import asyncio

import pytest

from app.services.job_manager import JobManager


@pytest.mark.asyncio
async def test_job_lifecycle_and_subscribe():
    manager = JobManager(max_jobs=5, ttl_seconds=60)
    job = await manager.create_job()
    assert job.status == "pending"
    assert job.progress == 0

    received: list[dict] = []

    async def consumer():
        async for ev in manager.subscribe(job.job_id):
            if ev is not None:
                received.append(ev)

    consumer_task = asyncio.create_task(consumer())
    await asyncio.sleep(0.01)

    await manager.update_progress(job.job_id, 40, "查詢 PyPI")
    await manager.complete_job(job.job_id, {"message": "稽核完成", "total_packages": 2})
    await consumer_task

    assert received[0]["status"] == "pending"
    assert any(e["progress"] == 40 and e["step"] == "查詢 PyPI" for e in received)
    assert received[-1]["status"] == "completed"
    assert received[-1]["progress"] == 100
    assert received[-1]["result"]["total_packages"] == 2


@pytest.mark.asyncio
async def test_job_failure_and_eviction():
    manager = JobManager(max_jobs=2, ttl_seconds=60)
    j1 = await manager.create_job()
    await manager.fail_job(j1.job_id, "解析失敗")
    assert manager.get_job(j1.job_id).status == "failed"
    assert manager.get_job(j1.job_id).error == "解析失敗"

    j2 = await manager.create_job()
    await manager.complete_job(j2.job_id, {"message": "ok"})
    # Creating a 3rd job should evict the oldest finished job (j1)
    j3 = await manager.create_job()
    assert manager.get_job(j1.job_id) is None
    assert manager.get_job(j3.job_id) is not None


@pytest.mark.asyncio
async def test_cancel_all_tasks():
    manager = JobManager()
    job = await manager.create_job()

    async def forever():
        await asyncio.sleep(60)

    task = asyncio.create_task(forever())
    manager.register_task(job.job_id, task)
    await manager.cancel_all()
    assert task.cancelled()
