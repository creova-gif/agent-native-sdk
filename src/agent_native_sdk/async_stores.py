"""EXP-D (D23): executor-wrapped async ``IdempotencyStore`` adapters.

Wraps any synchronous :class:`~agent_native_sdk.store.IdempotencyStore` so
async FastAPI handlers can await store calls on a dedicated bounded
``ThreadPoolExecutor`` instead of blocking the event loop on sync socket
waits. No asyncpg/redis.asyncio — the same SQL/Lua runs verbatim inside
worker threads. Zero new mandatory dependencies (``asyncio`` is stdlib);
the ``[asyncio]`` extra is a capability marker only.

The wrapper is deliberately dual-face:

- It implements the synchronous ``IdempotencyStore`` protocol by direct
  delegation, so every existing sync call site (public previews, sync
  helpers, health ping) keeps working unchanged.
- ``.aio`` exposes an :class:`AsyncIdempotencyStore` facade whose methods
  are coroutines dispatched via ``loop.run_in_executor`` onto a dedicated
  bounded pool. ``AgentNativeSDK`` prefers this face on its async store
  call sites when configured.

Cancellation contract (autoplan eng H10):

- Cancel *before* dispatch (while waiting for a pool slot) → the call is
  never enqueued; the wrapped store is untouched.
- Cancel *after* dispatch → the inner future is ``asyncio.shield``ed, the
  worker runs to completion (store mutations are atomic per call), then
  ``CancelledError`` propagates. There is never a compensating abort that
  could race a still-running worker.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import threading
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Protocol, TypeVar, cast, runtime_checkable

from agent_native_sdk.store import (
    IdempotencyStore,
    RecordRangePage,
    ReservationOutcome,
    StoredIdempotencyRecord,
)

_T = TypeVar("_T")


@runtime_checkable
class AsyncIdempotencyStore(Protocol):
    """Async mirror of the ``IdempotencyStore`` protocol.

    Kept separate from the sync protocol so ``async`` never leaks into
    sync call signatures (autoplan eng: one interface, two faces).
    """

    async def record_dry_run_approval(
        self, request_fingerprint: str, *, org_id: str = "default"
    ) -> float: ...

    async def has_dry_run_approval(
        self, request_fingerprint: str, *, org_id: str = "default"
    ) -> bool: ...

    async def reserve_execution(
        self,
        *,
        org_id: str = "default",
        idempotency_key: str | None,
        transaction_id: str | None,
        action_name: str,
        method: str,
        path: str,
        request_fingerprint: str,
        request_payload: dict[str, Any],
        require_dry_run: bool,
    ) -> ReservationOutcome: ...

    async def commit_execution(
        self,
        *,
        org_id: str = "default",
        idempotency_key: str | None,
        lease_token: str | None,
        pre_state_snapshot: dict[str, Any],
        status_code: int,
        response_body: Any,
        response_media_type: str = "application/json",
        response_headers: list[tuple[str, str]] | None = None,
        response_raw_bytes: bytes | None = None,
        actor_sub: str | None = None,
        actor_act: str | None = None,
    ) -> bool: ...

    async def claim_rollback_batch(
        self,
        *,
        org_id: str = "default",
        idempotency_keys: list[str],
        fencing_token: str,
        ttl_seconds: float,
    ) -> list[str]: ...

    async def finalize_rollback_claim(
        self,
        *,
        org_id: str = "default",
        idempotency_key: str,
        fencing_token: str,
    ) -> bool: ...

    async def release_rollback_claims(
        self,
        *,
        org_id: str = "default",
        idempotency_keys: list[str],
        fencing_token: str,
    ) -> int: ...

    async def abort_execution(
        self,
        *,
        org_id: str = "default",
        idempotency_key: str | None,
        lease_token: str | None,
        request_fingerprint: str,
        restored_dry_run_expiry: float | None,
    ) -> None: ...

    async def get(
        self, idempotency_key: str, *, org_id: str = "default"
    ) -> StoredIdempotencyRecord | None: ...

    async def iter_records_range(
        self,
        org_id: str,
        seq_lo: int,
        seq_hi: int,
        *,
        limit: int = 500,
    ) -> RecordRangePage: ...

    async def get_transaction_records(
        self, transaction_id: str, *, org_id: str = "default"
    ) -> list[StoredIdempotencyRecord]: ...

    async def list_active_records_lifo(self, org_id: str = "default") -> list[StoredIdempotencyRecord]: ...

    async def list_recent_records(
        self, org_id: str = "default", limit: int = 50
    ) -> list[StoredIdempotencyRecord]: ...

    async def list_active_approvals(self, org_id: str = "default") -> list[dict[str, Any]]: ...

    async def mark_rolled_back(self, idempotency_key: str, org_id: str = "default") -> None: ...

    async def mark_rolled_back_batch(
        self, idempotency_keys: Sequence[str], org_id: str = "default"
    ) -> None: ...

    async def clear(self) -> None: ...

    async def ping(self) -> bool: ...

    async def close(self) -> None: ...


class _ExecutorAsyncStore:
    """``AsyncIdempotencyStore`` facade dispatching onto a bounded pool."""

    def __init__(self, pool: ExecutorBackedAsyncStore) -> None:
        self._pool = pool

    async def _run(self, fn: Callable[..., _T], /, *args: Any, **kwargs: Any) -> _T:
        return cast(_T, await self._pool._dispatch(fn, args, kwargs))

    async def record_dry_run_approval(self, request_fingerprint: str, *, org_id: str = "default") -> float:
        return await self._run(self._pool._store.record_dry_run_approval, request_fingerprint, org_id=org_id)

    async def has_dry_run_approval(self, request_fingerprint: str, *, org_id: str = "default") -> bool:
        return bool(await self._run(self._pool._store.has_dry_run_approval, request_fingerprint, org_id=org_id))

    async def reserve_execution(self, **kwargs: Any) -> ReservationOutcome:
        return await self._run(self._pool._store.reserve_execution, **kwargs)

    async def commit_execution(self, **kwargs: Any) -> bool:
        return bool(await self._run(self._pool._store.commit_execution, **kwargs))

    async def claim_rollback_batch(self, **kwargs: Any) -> list[str]:
        return await self._run(self._pool._store.claim_rollback_batch, **kwargs)

    async def finalize_rollback_claim(self, **kwargs: Any) -> bool:
        return bool(await self._run(self._pool._store.finalize_rollback_claim, **kwargs))

    async def release_rollback_claims(self, **kwargs: Any) -> int:
        return int(await self._run(self._pool._store.release_rollback_claims, **kwargs))

    async def abort_execution(self, **kwargs: Any) -> None:
        await self._run(self._pool._store.abort_execution, **kwargs)

    async def get(self, idempotency_key: str, *, org_id: str = "default") -> StoredIdempotencyRecord | None:
        return await self._run(self._pool._store.get, idempotency_key, org_id=org_id)

    async def iter_records_range(
        self, org_id: str, seq_lo: int, seq_hi: int, *, limit: int = 500
    ) -> RecordRangePage:
        return await self._run(
            self._pool._store.iter_records_range, org_id, seq_lo, seq_hi, limit=limit
        )

    async def get_transaction_records(
        self, transaction_id: str, *, org_id: str = "default"
    ) -> list[StoredIdempotencyRecord]:
        return await self._run(
            self._pool._store.get_transaction_records, transaction_id, org_id=org_id
        )

    async def list_active_records_lifo(self, org_id: str = "default") -> list[StoredIdempotencyRecord]:
        return await self._run(self._pool._store.list_active_records_lifo, org_id=org_id)

    async def list_recent_records(
        self, org_id: str = "default", limit: int = 50
    ) -> list[StoredIdempotencyRecord]:
        return await self._run(self._pool._store.list_recent_records, org_id=org_id, limit=limit)

    async def list_active_approvals(self, org_id: str = "default") -> list[dict[str, Any]]:
        return await self._run(self._pool._store.list_active_approvals, org_id=org_id)

    async def mark_rolled_back(self, idempotency_key: str, org_id: str = "default") -> None:
        await self._run(self._pool._store.mark_rolled_back, idempotency_key, org_id=org_id)

    async def mark_rolled_back_batch(
        self, idempotency_keys: Sequence[str], org_id: str = "default"
    ) -> None:
        await self._run(self._pool._store.mark_rolled_back_batch, idempotency_keys, org_id=org_id)

    async def clear(self) -> None:
        await self._run(self._pool._store.clear)

    async def ping(self) -> bool:
        return bool(await self._run(self._pool._store.ping))

    async def close(self) -> None:
        await self._run(self._pool._store.close)


class ExecutorBackedAsyncStore:
    """Dual-face store wrapper: sync ``IdempotencyStore`` + async ``.aio`` facade.

    The sync face delegates directly to the wrapped store (which is already
    thread-safe); the async face offloads each call onto a dedicated bounded
    ``ThreadPoolExecutor`` so event-loop handlers never block on store I/O.
    """

    def __init__(self, store: IdempotencyStore, *, max_workers: int = 8, max_pending: int | None = None) -> None:
        if max_workers < 1:
            raise ValueError("max_workers must be >= 1")
        self._store = store
        self._max_pending = max_pending or max_workers
        self._executor = ThreadPoolExecutor(
            max_workers=max_workers, thread_name_prefix="agent-sdk-store"
        )
        self._sems: dict[asyncio.AbstractEventLoop, asyncio.Semaphore] = {}
        self._sems_lock = threading.Lock()
        self._aio = _ExecutorAsyncStore(self)

    @property
    def aio(self) -> _ExecutorAsyncStore:
        """Async ``IdempotencyStore`` face backed by the bounded executor pool."""
        return self._aio

    @property
    def wrapped(self) -> IdempotencyStore:
        """The underlying synchronous store."""
        return self._store

    def _loop_semaphore(self) -> tuple[asyncio.AbstractEventLoop, asyncio.Semaphore]:
        """Return the backpressure semaphore bound to the running loop.

        ``asyncio.Semaphore`` binds to its first awaiting loop, so one
        semaphore is kept per event loop (stores are typically used from a
        single loop; extra loops simply get their own counter).
        """
        loop = asyncio.get_running_loop()
        with self._sems_lock:
            sem = self._sems.get(loop)
            if sem is None:
                sem = asyncio.Semaphore(self._max_pending)
                self._sems[loop] = sem
            return loop, sem

    async def _dispatch(self, fn: Callable[..., Any], args: tuple[Any, ...], kwargs: dict[str, Any]) -> Any:
        """Queue ``fn`` on the dedicated pool with bounded backpressure.

        The semaphore is acquired on the event loop before dispatch, so a
        cancelled waiter never enqueues work. Once dispatched, the worker
        runs to completion even if the awaiting coroutine is cancelled
        (shield-to-completion) — there is never a compensating abort that
        could race a still-running worker.
        """
        loop, sem = self._loop_semaphore()
        await sem.acquire()
        try:
            task = loop.run_in_executor(
                self._executor,
                functools.partial(self._invoke, fn, args, kwargs, loop, sem),
            )
        except BaseException:
            sem.release()
            raise
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            with contextlib.suppress(BaseException):
                await task
            raise

    @staticmethod
    def _invoke(
        fn: Callable[..., Any],
        args: tuple[Any, ...],
        kwargs: dict[str, Any],
        loop: asyncio.AbstractEventLoop,
        sem: asyncio.Semaphore,
    ) -> Any:
        try:
            return fn(*args, **kwargs)
        finally:
            loop.call_soon_threadsafe(sem.release)

    # -- sync IdempotencyStore passthrough -------------------------------------

    def record_dry_run_approval(self, request_fingerprint: str, *, org_id: str = "default") -> float:
        return self._store.record_dry_run_approval(request_fingerprint, org_id=org_id)

    def has_dry_run_approval(self, request_fingerprint: str, *, org_id: str = "default") -> bool:
        return self._store.has_dry_run_approval(request_fingerprint, org_id=org_id)

    def reserve_execution(self, **kwargs: Any) -> ReservationOutcome:
        return self._store.reserve_execution(**kwargs)

    def commit_execution(self, **kwargs: Any) -> bool:
        return self._store.commit_execution(**kwargs)

    def claim_rollback_batch(self, **kwargs: Any) -> list[str]:
        return self._store.claim_rollback_batch(**kwargs)

    def finalize_rollback_claim(self, **kwargs: Any) -> bool:
        return self._store.finalize_rollback_claim(**kwargs)

    def release_rollback_claims(self, **kwargs: Any) -> int:
        return self._store.release_rollback_claims(**kwargs)

    def abort_execution(self, **kwargs: Any) -> None:
        self._store.abort_execution(**kwargs)

    def get(self, idempotency_key: str, *, org_id: str = "default") -> StoredIdempotencyRecord | None:
        return self._store.get(idempotency_key, org_id=org_id)

    def iter_records_range(
        self, org_id: str, seq_lo: int, seq_hi: int, *, limit: int = 500
    ) -> RecordRangePage:
        return self._store.iter_records_range(org_id, seq_lo, seq_hi, limit=limit)

    def get_transaction_records(
        self, transaction_id: str, *, org_id: str = "default"
    ) -> list[StoredIdempotencyRecord]:
        return self._store.get_transaction_records(transaction_id, org_id=org_id)

    def list_active_records_lifo(self, org_id: str = "default") -> list[StoredIdempotencyRecord]:
        return self._store.list_active_records_lifo(org_id=org_id)

    def list_recent_records(
        self, org_id: str = "default", limit: int = 50
    ) -> list[StoredIdempotencyRecord]:
        return self._store.list_recent_records(org_id=org_id, limit=limit)

    def list_active_approvals(self, org_id: str = "default") -> list[dict[str, Any]]:
        return self._store.list_active_approvals(org_id=org_id)

    def mark_rolled_back(self, idempotency_key: str, org_id: str = "default") -> None:
        self._store.mark_rolled_back(idempotency_key, org_id=org_id)

    def mark_rolled_back_batch(self, idempotency_keys: Sequence[str], org_id: str = "default") -> None:
        self._store.mark_rolled_back_batch(idempotency_keys, org_id=org_id)

    def clear(self) -> None:
        self._store.clear()

    def ping(self) -> bool:
        return self._store.ping()

    def close(self) -> None:
        self._executor.shutdown(wait=True, cancel_futures=True)
        self._store.close()

    async def aclose(self) -> None:
        """Async variant of :meth:`close` for ``AgentNativeSDK.aclose``."""
        await asyncio.to_thread(self.close)


def wrap_async_store(store: IdempotencyStore, *, max_workers: int = 8, max_pending: int | None = None) -> ExecutorBackedAsyncStore:
    """Wrap a synchronous ``IdempotencyStore`` with an async executor face."""
    return ExecutorBackedAsyncStore(store, max_workers=max_workers, max_pending=max_pending)
