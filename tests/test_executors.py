"""Maigret checking logic test functions"""

import pytest
import asyncio
import logging
import time
from typing import List, Tuple, Callable
from maigret.executors import AsyncioQueueGeneratorExecutor

logger = logging.getLogger(__name__)

# Windows' clock ticks every ~15.6ms, so a sleep can finish up to one tick
# early when measured with time.time(); lower bounds allow for that.
TIMER_SLACK = 0.02


async def func(n):
    await asyncio.sleep(0.1 * (n % 3))
    return n


async def slow_cleanup_func(n, cleanup_time, **kwargs):
    """Never finishes on its own; its cancellation cleanup is itself slow —
    simulates closing an HTTP session on a connection bot protection is
    holding open without completing. Accepts **kwargs the same way
    check_site_for_username does, since worker() calls f(*args, **kwargs)
    with the same dict it later reads 'default' out of."""
    try:
        await asyncio.sleep(100)
        return n
    finally:
        await asyncio.sleep(cleanup_time)


def nominal_finish_times(n_tasks, in_parallel):
    """When each func() task would finish with ideal timers: workers take the
    next task in order as soon as they are free."""
    import heapq

    workers = [0.0] * in_parallel
    finish = {}
    for n in range(n_tasks):
        start = heapq.heappop(workers)
        finish[n] = round(start + 0.1 * (n % 3), 3)
        heapq.heappush(workers, finish[n])
    return finish


def assert_completion_order(results, in_parallel):
    """Results must come out in order of finish time. Tasks finishing at the
    same nominal instant may come out either way: which wins depends on timer
    resolution (~15ms on Windows)."""
    finish = nominal_finish_times(len(results), in_parallel)
    assert sorted(results) == list(range(len(results)))
    times = [finish[n] for n in results]
    assert times == sorted(times), list(zip(results, times))


@pytest.mark.asyncio
async def test_asyncio_queue_generator_executor():
    tasks: List[Tuple[Callable, list, dict]] = [(func, [n], {}) for n in range(10)]

    executor = AsyncioQueueGeneratorExecutor(logger=logger, in_parallel=2)
    results = [result async for result in executor.run(tasks)]  # type: ignore[arg-type]
    assert_completion_order(results, 2)
    assert executor.execution_time > 0.5 - TIMER_SLACK
    assert executor.execution_time < 1.3

    executor = AsyncioQueueGeneratorExecutor(logger=logger, in_parallel=3)
    results = [result async for result in executor.run(tasks)]  # type: ignore[arg-type]
    assert_completion_order(results, 3)
    assert executor.execution_time > 0.4 - TIMER_SLACK
    assert executor.execution_time < 1.2

    executor = AsyncioQueueGeneratorExecutor(logger=logger, in_parallel=5)
    results = [result async for result in executor.run(tasks)]  # type: ignore[arg-type]
    assert_completion_order(results, 5)
    assert executor.execution_time > 0.3 - TIMER_SLACK
    assert executor.execution_time < 1.1

    executor = AsyncioQueueGeneratorExecutor(logger=logger, in_parallel=10)
    results = [result async for result in executor.run(tasks)]  # type: ignore[arg-type]
    assert_completion_order(results, 10)
    assert executor.execution_time > 0.2 - TIMER_SLACK
    assert executor.execution_time < 1.0


@pytest.mark.asyncio
async def test_worker_does_not_block_on_slow_cancellation_cleanup():
    """A task whose cancellation cleanup itself hangs (e.g. closing a
    session on a connection bot protection holds open without completing)
    must not make the worker wait past `timeout` for that cleanup to
    finish — see the asyncio.wait() vs wait_for() comment in worker()."""
    cleanup_time = 0.4
    per_task_timeout = 0.15
    tasks: List[Tuple[Callable, list, dict]] = [
        (slow_cleanup_func, [n, cleanup_time], {'default': f'default-{n}'})
        for n in range(3)
    ]

    executor = AsyncioQueueGeneratorExecutor(
        logger=logger, in_parallel=3, timeout=per_task_timeout
    )
    start = time.monotonic()
    results = [result async for result in executor.run(tasks)]  # type: ignore[arg-type]
    elapsed = time.monotonic() - start

    assert sorted(results) == ['default-0', 'default-1', 'default-2']
    # Must return close to per_task_timeout, not cleanup_time — a
    # wait_for()-based implementation blocks until cleanup_time instead.
    assert elapsed < cleanup_time

    # Let the orphaned cleanup tasks actually finish before the test's event
    # loop closes, so they don't leak past this test as pending-task warnings.
    await asyncio.sleep(cleanup_time)


@pytest.mark.asyncio
async def test_task_can_carry_a_longer_deadline_than_the_executor():
    """Webgate checks wait on an external solver and get their own deadline;
    everything else is still cut off at the executor's timeout."""

    async def slow(n, **kwargs):
        await asyncio.sleep(0.3)
        return n

    tasks = [
        (slow, ['patient'], {'default': 'timed out', 'executor_timeout': 2}),
        (slow, ['ordinary'], {'default': 'timed out'}),
    ]
    executor = AsyncioQueueGeneratorExecutor(logger=logger, in_parallel=2, timeout=0.1)
    results = [result async for result in executor.run(tasks)]  # type: ignore[arg-type]

    assert sorted(results) == ['patient', 'timed out']
