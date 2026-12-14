"""Supervise a sequencer's receive loop, DB lanes and local shard admission."""

import asyncio
import random
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from uuid import UUID

from channels.exceptions import ChannelFull
from django.db import DatabaseError, connection
from redis.exceptions import RedisError

from sync.transport import SequencerTransport

from .commit import Status
from .ingress import SequencerIngress
from .leases import (
    LEASE_DURATION,
    MEMBERSHIP_WINDOW,
    claim_shard,
    heartbeat_worker,
    mark_draining,
    prune_workers,
    register_worker,
    release_shard,
    renew_shard,
    scan_shards,
    transfer_shard,
)
from .planner import replan
from .shards import shard_for

HEALTH_WINDOW = 2.0
RENEW_INTERVAL = 5.0
HEARTBEAT_INTERVAL = 3.0
DISCOVERY_INTERVAL = 2.0
DRAIN_SECONDS = 5.0
READ_MARGIN = 1.0
CLAIMS_PER_SCAN = 16
FALLBACK_DWELL = 15.0
PLANNER_INTERVAL = 2.0


class WorkerUnavailable(RuntimeError):
    """The process should exit and let another worker recover its leases."""


class UnsafeShutdown(WorkerUnavailable):
    """A DB worker thread may still be active at the process deadline."""


class DatabaseLane:
    def __init__(self, name: str) -> None:
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix=name)
        self._pending: asyncio.Future[None] | None = None

    async def call[T](self, function: Callable[..., T], *args: object) -> T:
        if self._pending is not None and not self._pending.done():
            raise TimeoutError("Sequencer database lane occupied")

        def run() -> T:
            try:
                return function(*args)
            except DatabaseError:
                connection.close()
                raise

        loop = asyncio.get_running_loop()
        pending: asyncio.Future[None] = loop.create_future()

        def finished(future: asyncio.Future[T]) -> None:
            if not future.cancelled():
                future.exception()
            pending.set_result(None)

        work = loop.run_in_executor(self._executor, run)
        work.add_done_callback(finished)
        self._pending = pending
        return await asyncio.wait_for(asyncio.shield(work), HEALTH_WINDOW)

    async def close(self, timeout: float) -> bool:
        loop = asyncio.get_running_loop()
        close = loop.run_in_executor(self._executor, lambda: connection.close())
        self._executor.shutdown(wait=False)
        _, pending = await asyncio.wait([close], timeout=max(timeout, 0))
        if close.done():
            close.result()
        return not pending


@dataclass
class LocalLease:
    epoch: int
    deadline: float
    renew_at: float
    verified: bool = True
    fallback_until: float = 0.0
    drain_deadline: float | None = None
    transfer_retry: float = 0.0
    yielding: bool = False


def jitter(seconds: float) -> float:
    return random.uniform(0.9, 1.1) * seconds


class SequencerRuntime:
    def __init__(self, worker_id: UUID, layer: SequencerTransport) -> None:
        self.worker_id = worker_id
        self.layer = layer
        self.ingress = SequencerIngress(worker_id, layer, self.admission)
        self.ingress.admitting = False
        self.leases: dict[int, LocalLease] = {}
        self.lease_lane = DatabaseLane("sequencer-leases")
        self.membership_lane = DatabaseLane("sequencer-membership")
        self.planner_lane = DatabaseLane("sequencer-planner")
        self._receiver: asyncio.Task[None] | None = None
        self._registered = False
        self._stopping = False
        self._draining = False
        self._loop_progress = self._edit_progress = self._transport_progress = float("-inf")
        self._membership_deadline = float("-inf")
        self._next_discovery = self._next_cleanup = 0.0

    def _healthy(self, now: float) -> bool:
        return (
            self._receiver is not None and not self._receiver.done()
            and self.ingress.failure is None
            and now - min(
                self._loop_progress, self._edit_progress, self._transport_progress,
                self.ingress.progress,
            ) < HEALTH_WINDOW
        )

    def admission(self, document_id: UUID, epoch: int) -> Status | None:
        now = asyncio.get_running_loop().time()
        if not self.ingress.admitting or not self._can_manage(now):
            return "temporarily_unavailable"
        lease = self.leases.get(shard_for(document_id))
        if lease is None or lease.epoch != epoch:
            return "not_owner"
        if not lease.verified or lease.drain_deadline is not None or now >= lease.deadline:
            return "temporarily_unavailable"
        return None

    def _can_manage(self, now: float) -> bool:
        return now < self._membership_deadline and self._healthy(now)

    def _drop_lease(self, shard: int) -> None:
        lease = self.leases.pop(shard)
        self.ingress.rooms.invalidate_shard(shard, lease.epoch)

    async def _watch_loop(self) -> None:
        loop = asyncio.get_running_loop()
        while True:
            await asyncio.sleep(0.25)
            now = loop.time()
            if now - self._loop_progress >= HEALTH_WINDOW:
                raise WorkerUnavailable("Sequencer event loop stalled")
            self._loop_progress = now

    async def _watch_edits(self) -> None:
        loop = asyncio.get_running_loop()
        while True:
            await asyncio.sleep(0.25)
            started = loop.time()
            if not await self.ingress.rooms.probe(HEALTH_WINDOW):
                raise WorkerUnavailable("Sequencer edit helpers stalled")
            self._edit_progress = started

    async def _watch_transport(self) -> None:
        loop = asyncio.get_running_loop()
        while True:
            await asyncio.sleep(0.5)
            try:
                async with asyncio.timeout(0.5):
                    await self.layer.send(self.ingress.address, {"type": "runtime.health"})
            except ChannelFull:
                pass  # Valkey answered. Receive progress is checked independently.
            self._transport_progress = loop.time()

    async def _heartbeat(self) -> None:
        loop = asyncio.get_running_loop()
        interval = jitter(HEARTBEAT_INTERVAL)
        while True:
            await asyncio.sleep(interval)
            started = loop.time()
            if not self._healthy(started):
                raise WorkerUnavailable("Sequencer is unhealthy before heartbeat")
            try:
                if not await self.membership_lane.call(heartbeat_worker, self.worker_id):
                    raise WorkerUnavailable("Sequencer membership expired")
            except (DatabaseError, TimeoutError):
                self._membership_deadline = 0.0
                interval = random.uniform(0.05, 0.15)
                continue
            self._membership_deadline = started + MEMBERSHIP_WINDOW.total_seconds()
            interval = jitter(HEARTBEAT_INTERVAL)
            if started >= self._next_cleanup and self._healthy(loop.time()):
                self._next_cleanup = started + 60
                try:
                    await self.membership_lane.call(prune_workers)
                except (DatabaseError, TimeoutError):
                    pass

    async def _plan(self) -> None:
        loop = asyncio.get_running_loop()
        while True:
            if not self._stopping and self._can_manage(loop.time()):
                try:
                    await self.planner_lane.call(replan)
                except (DatabaseError, TimeoutError):
                    pass
            await asyncio.sleep(jitter(PLANNER_INTERVAL))

    async def _renew(self, shard: int, lease: LocalLease) -> None:
        started = asyncio.get_running_loop().time()
        try:
            renewed = await self.lease_lane.call(renew_shard, self.worker_id, shard, lease.epoch)
        except (DatabaseError, TimeoutError):
            lease.verified = False
            lease.renew_at = started + random.uniform(0.05, 0.15)
            return
        if not renewed:
            self._drop_lease(shard)
            return
        if asyncio.get_running_loop().time() >= lease.deadline:
            self.ingress.rooms.invalidate_shard(shard, lease.epoch)
        lease.deadline = started + LEASE_DURATION.total_seconds()
        lease.renew_at = started + jitter(RENEW_INTERVAL)
        lease.verified = True

    async def _discover(self) -> None:
        loop = asyncio.get_running_loop()
        started = loop.time()
        self._next_discovery = started + jitter(DISCOVERY_INTERVAL)
        date, rows, eligible = await self.lease_lane.call(scan_shards)
        targeted: list[int] = []
        available: list[int] = []
        for shard, row in rows.items():
            expires = row.expires_at
            lease = self.leases.get(shard)
            if lease is not None and (
                row.owner_id != self.worker_id or row.epoch != lease.epoch
                or not row.active_at(date)
            ):
                self._drop_lease(shard)
            if row.owner_id == self.worker_id and expires is not None:
                remaining = (expires - date).total_seconds()
                if (
                    shard not in self.leases
                    and started + remaining - loop.time() > READ_MARGIN
                ):
                    # Recover an acquire/renew that committed before its reply was lost.
                    fallback = row.target_id in eligible and row.target_id != self.worker_id
                    self.leases[shard] = LocalLease(
                        row.epoch, started + remaining, loop.time(),
                        fallback_until=loop.time() + FALLBACK_DWELL if fallback else 0.0,
                    )
                current = self.leases.get(shard)
                if current is not None and not current.yielding:
                    self._reconcile_target(current, row.target_id, eligible, loop.time())
            if not row.active_at(date):
                (targeted if row.target_id == self.worker_id else available).append(shard)
        for shard in (targeted + available)[:CLAIMS_PER_SCAN]:
            observed = loop.time()
            if self._stopping or not self._can_manage(observed) or any(
                lease.renew_at <= observed for lease in self.leases.values()
            ):
                return
            try:
                grant = await self.lease_lane.call(claim_shard, self.worker_id, shard)
            except (DatabaseError, TimeoutError):
                # A later scan can establish authority for an ambiguous acquisition.
                continue
            if grant is not None:
                if shard in self.leases:
                    self._drop_lease(shard)
                self.leases[shard] = LocalLease(
                    grant.epoch, observed + LEASE_DURATION.total_seconds(),
                    observed + jitter(RENEW_INTERVAL),
                    fallback_until=loop.time() + FALLBACK_DWELL if grant.fallback else 0.0,
                )

    def _reconcile_target(
        self, lease: LocalLease, target: UUID | None, members: tuple[UUID, ...], now: float,
    ) -> None:
        other_live_target = target != self.worker_id and target in members
        if other_live_target and lease.drain_deadline is None and now >= lease.fallback_until:
            lease.drain_deadline = now + DRAIN_SECONDS
        elif not other_live_target and lease.drain_deadline is not None:
            lease.verified = False
            lease.renew_at = now
            lease.drain_deadline = None

    async def _advance_transfer(self, shard: int, lease: LocalLease, now: float) -> None:
        deadline = lease.drain_deadline
        if deadline is None or lease.yielding:
            return
        if now >= deadline:
            # Already-running DB guards keep their locks. Do not renew past the drain bound.
            lease.yielding = True
            lease.verified = False
            lease.renew_at = float("inf")
        elif not self.ingress.busy_shard(shard) and now >= lease.transfer_retry:
            try:
                async with asyncio.timeout_at(deadline):
                    released = await self.lease_lane.call(
                        transfer_shard, self.worker_id, shard, lease.epoch,
                    )
            except (DatabaseError, TimeoutError):
                lease.transfer_retry = now + random.uniform(0.05, 0.15)
                return
            if released:
                self._drop_lease(shard)
            else:
                # The target can change while draining. Reopen only after confirming ownership.
                lease.verified = False
                lease.renew_at = now
                lease.drain_deadline = None

    async def _maintain_leases(self) -> None:
        loop = asyncio.get_running_loop()
        while True:
            now = loop.time()
            if not self._healthy(now):
                raise WorkerUnavailable("Sequencer is unhealthy before lease maintenance")
            for shard, lease in sorted(self.leases.items(), key=lambda item: item[1].renew_at):
                now = loop.time()
                if now >= lease.deadline:
                    self._drop_lease(shard)
                elif self._can_manage(now):
                    if not self._stopping:
                        await self._advance_transfer(shard, lease, now)
                    now = loop.time()
                    if shard in self.leases and now >= lease.renew_at and self._can_manage(now):
                        await self._renew(shard, lease)
            now = loop.time()
            if not self._stopping and now >= self._next_discovery and self._can_manage(now):
                try:
                    await self._discover()
                except (DatabaseError, TimeoutError):
                    for lease in self.leases.values():
                        lease.verified = False
                        if not lease.yielding:
                            lease.renew_at = now + random.uniform(0.05, 0.15)
            await asyncio.sleep(0.05)

    async def run(self, stop: asyncio.Event, ready: Callable[[], None]) -> None:
        loop = asyncio.get_running_loop()
        jobs: set[asyncio.Task[None]] = set()
        stopped: asyncio.Task[bool] | None = None
        drain_deadline: float | None = None
        try:
            async with asyncio.timeout(3):
                await self.layer.send(self.ingress.address, {"type": "runtime.startup"})
                await self.layer.receive(self.ingress.address)
            if not await self.ingress.rooms.probe(HEALTH_WINDOW):
                raise WorkerUnavailable("Sequencer edit helpers failed startup")
            started = loop.time()
            await self.membership_lane.call(register_worker, self.worker_id)
            self._registered = True
            self._membership_deadline = started + MEMBERSHIP_WINDOW.total_seconds()
            self._loop_progress = self._edit_progress = self._transport_progress = loop.time()
            self._receiver = asyncio.create_task(self.ingress.receive())
            self.ingress.admitting = True
            jobs = {
                self._receiver,
                asyncio.create_task(self._watch_loop()),
                asyncio.create_task(self._watch_edits()),
                asyncio.create_task(self._watch_transport()),
                asyncio.create_task(self._heartbeat()),
                asyncio.create_task(self._maintain_leases()),
                asyncio.create_task(self._plan()),
            }
            stopped = asyncio.create_task(stop.wait())
            ready()
            done, _ = await asyncio.wait([*jobs, stopped], return_when=asyncio.FIRST_COMPLETED)
            for job in jobs.intersection(done):
                job.result()
                raise WorkerUnavailable("Sequencer task exited unexpectedly")
            drain_deadline = loop.time() + DRAIN_SECONDS
            await self._begin_drain(jobs, drain_deadline)
        except (OSError, DatabaseError, RedisError, TimeoutError) as exc:
            raise WorkerUnavailable("Sequencer dependency became unavailable") from exc
        finally:
            self.ingress.admitting = False
            if stopped is not None:
                stopped.cancel()
            for job in jobs:
                job.cancel()
            pending: set[asyncio.Task[None]] = set()
            if jobs:
                done, pending = await asyncio.wait(jobs, timeout=0.25)
                for job in done:
                    if not job.cancelled():
                        job.exception()
            await self._shutdown(drain_deadline)
            if pending:
                raise UnsafeShutdown("Sequencer tasks did not stop before shutdown")

    async def _begin_drain(self, jobs: set[asyncio.Task[None]], deadline: float) -> None:
        loop = asyncio.get_running_loop()
        self._stopping = True
        self.ingress.admitting = False
        async with asyncio.timeout_at(deadline):
            while not self._draining:
                if not self._healthy(loop.time()):
                    raise WorkerUnavailable("Sequencer became unhealthy during drain")
                try:
                    await self.membership_lane.call(mark_draining, self.worker_id)
                    self._draining = True
                except (DatabaseError, TimeoutError):
                    await asyncio.sleep(0.05)
            finish = asyncio.create_task(self.ingress.finish_requests(deadline - loop.time()))
            try:
                done, _ = await asyncio.wait([*jobs, finish], return_when=asyncio.FIRST_COMPLETED)
                if any(task is not finish for task in done):
                    raise WorkerUnavailable("Sequencer task failed during drain")
            finally:
                finish.cancel()
                await asyncio.gather(finish, return_exceptions=True)

    async def _shutdown(self, deadline: float | None = None) -> None:
        loop = asyncio.get_running_loop()
        if deadline is None:
            deadline = loop.time() + DRAIN_SECONDS
        if self._registered and not self._draining and loop.time() < deadline:
            try:
                async with asyncio.timeout_at(deadline):
                    await self.membership_lane.call(mark_draining, self.worker_id)
            except (DatabaseError, TimeoutError):
                pass
        drained = await self.ingress.drain(max(0, deadline - loop.time()))
        if drained and self._registered and loop.time() < deadline - 0.1:
            try:
                async with asyncio.timeout_at(deadline - 0.1):
                    await self._release_owned()
            except TimeoutError:
                pass
        remaining = max(0, deadline - loop.time())
        closed = await asyncio.gather(
            self.lease_lane.close(remaining), self.membership_lane.close(remaining),
            self.planner_lane.close(remaining),
        )
        try:
            async with asyncio.timeout(max(0.1, deadline - loop.time())):
                await self.layer.close_pools()
        except (OSError, RedisError, TimeoutError):
            pass
        if not drained or not all(closed):
            raise UnsafeShutdown("Sequencer database helpers exceeded the shutdown deadline")

    async def _release_owned(self) -> None:
        # Cancellation can hide the result of a committed claim. Wait for the lease lane
        # and discover ownership from PostgreSQL after all maintenance tasks have stopped.
        while True:
            try:
                now, rows, _ = await self.lease_lane.call(scan_shards)
            except (DatabaseError, TimeoutError):
                await asyncio.sleep(0.05)
                continue
            retry = False
            for shard, lease in rows.items():
                if lease.owner_id != self.worker_id or not lease.active_at(now):
                    continue
                try:
                    await self.lease_lane.call(release_shard, self.worker_id, shard, lease.epoch)
                except (DatabaseError, TimeoutError):
                    retry = True
            if not retry:
                return
            await asyncio.sleep(0.05)
