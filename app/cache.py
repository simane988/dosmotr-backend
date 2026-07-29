"""Caches.

Two of them, because the two things being cached are nothing alike: mapped JSON is
small, hot and cheap to rebuild, artwork is large, immutable and expensive to fetch
again. JSON lives in memory and dies with the process; images live on a volume and
survive a redeploy.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import time
from collections import OrderedDict
from pathlib import Path
from typing import Any, Awaitable, Callable


class JsonCache:
    """TTL + LRU cache of already-mapped responses, with single-flight.

    Single-flight matters more than the hit rate: without it, the first search for a
    newly popular title sends one upstream request per concurrent client. The lock is
    per key, so a slow `/v1/tv/1399` never blocks a `/v1/search`.
    """

    def __init__(self, ttl: float, max_entries: int, error_ttl: float | None = None) -> None:
        self._ttl = ttl
        #: A title that does not exist is remembered for much less time than one that
        #: does: an upstream hiccup should not pin a 404 in front of the app for hours.
        self._error_ttl = ttl if error_ttl is None else error_ttl
        self._max_entries = max_entries
        self._entries: OrderedDict[str, tuple[float, Any]] = OrderedDict()
        self._locks: dict[str, asyncio.Lock] = {}

    def _read(self, key: str) -> tuple[bool, Any]:
        entry = self._entries.get(key)
        if entry is None:
            return False, None
        expires_at, value = entry
        if expires_at <= time.monotonic():
            del self._entries[key]
            return False, None
        self._entries.move_to_end(key)
        return True, value

    def _write(self, key: str, value: Any, ttl: float) -> None:
        self._entries[key] = (time.monotonic() + ttl, value)
        self._entries.move_to_end(key)
        while len(self._entries) > self._max_entries:
            self._entries.popitem(last=False)

    async def get_or_load(
        self,
        key: str,
        load: Callable[[], Awaitable[Any]],
        *,
        is_error: Callable[[Any], bool] = lambda _: False,
    ) -> tuple[Any, str]:
        """Return `(value, "HIT" | "MISS")`.

        `is_error` picks which of the two TTLs a freshly loaded value gets.
        """
        hit, value = self._read(key)
        if hit:
            return value, "HIT"

        lock = self._locks.setdefault(key, asyncio.Lock())
        async with lock:
            # Somebody may have filled it while we waited for the lock.
            hit, value = self._read(key)
            if hit:
                return value, "HIT"
            try:
                value = await load()
                self._write(key, value, self._error_ttl if is_error(value) else self._ttl)
            finally:
                # Dropped only after the write, so anyone who takes a fresh lock from
                # here on finds the value already cached instead of refetching it.
                self._locks.pop(key, None)
            return value, "MISS"

    def clear(self) -> None:
        self._entries.clear()


class ImageCache:
    """Artwork on disk, keyed by the contract path and pruned when it grows too big.

    Files are never revalidated: an artwork path from a catalogue identifies one
    immutable image, so a hit is always correct until it expires.
    """

    def __init__(self, directory: str, ttl: float, max_bytes: int) -> None:
        self._dir = Path(directory)
        self._ttl = ttl
        self._max_bytes = max_bytes
        self._locks: dict[str, asyncio.Lock] = {}
        self._dir.mkdir(parents=True, exist_ok=True)

    def _paths(self, key: str) -> tuple[Path, Path]:
        digest = hashlib.sha256(key.encode()).hexdigest()
        # Two levels of fan-out: a flat directory with tens of thousands of posters is
        # slow to stat on the cheap disks this runs on.
        bucket = self._dir / digest[:2] / digest[2:4]
        return bucket / f"{digest}.bin", bucket / f"{digest}.json"

    def _read(self, key: str) -> tuple[bytes, str] | None:
        body_path, meta_path = self._paths(key)
        try:
            if time.time() - body_path.stat().st_mtime > self._ttl:
                return None
            meta = json.loads(meta_path.read_text())
            body = body_path.read_bytes()
        except (OSError, ValueError):
            return None
        os.utime(body_path, None)  # keep the LRU order honest
        return body, meta.get("content_type", "application/octet-stream")

    def _write(self, key: str, body: bytes, content_type: str) -> None:
        body_path, meta_path = self._paths(key)
        try:
            body_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = body_path.with_suffix(".part")
            tmp.write_bytes(body)
            tmp.replace(body_path)
            meta_path.write_text(json.dumps({"content_type": content_type}))
        except OSError:
            return  # a full or read-only disk must not turn into a 500 for the app
        self._prune()

    def _prune(self) -> None:
        files = [p for p in self._dir.rglob("*.bin") if p.is_file()]
        total = sum(p.stat().st_size for p in files)
        if total <= self._max_bytes:
            return
        # Drop the least recently served first, down to 80% so pruning is rare.
        for path in sorted(files, key=lambda p: p.stat().st_atime):
            if total <= self._max_bytes * 0.8:
                break
            try:
                total -= path.stat().st_size
                path.unlink()
                path.with_suffix(".json").unlink(missing_ok=True)
            except OSError:
                continue

    async def get_or_load(
        self, key: str, load: Callable[[], Awaitable[tuple[bytes, str]]]
    ) -> tuple[bytes, str, str]:
        """Return `(body, content_type, "HIT" | "MISS")`."""
        cached = self._read(key)
        if cached is not None:
            return cached[0], cached[1], "HIT"

        lock = self._locks.setdefault(key, asyncio.Lock())
        async with lock:
            cached = self._read(key)
            if cached is not None:
                return cached[0], cached[1], "HIT"
            try:
                body, content_type = await load()
                self._write(key, body, content_type)
            finally:
                self._locks.pop(key, None)
            return body, content_type, "MISS"
