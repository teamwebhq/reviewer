"""JSON-RPC 2.0 over stdio, for out-of-process plugins written in any language.

Framing is newline-delimited JSON: one message per line on the plugin's stdin/stdout.
The plugin's stderr is passed through to our log. A request may be answered with any
number of notifications carrying `params.request_id` (used for streaming, e.g. exec
output) before its final response.
"""

from __future__ import annotations

import asyncio
import contextlib
import itertools
import json
import logging
from collections.abc import AsyncIterator, Sequence
from typing import Any

from reviewbyrobot.plugins.interfaces import PluginError

log = logging.getLogger(__name__)

_MAX_LINE = 64 * 1024 * 1024


class RemoteError(PluginError):
    def __init__(self, code: int, message: str, data: Any = None) -> None:
        super().__init__(f"[{code}] {message}")
        self.code = code
        self.data = data


class StdioJsonRpcClient:
    def __init__(self, argv: Sequence[str], *, env: dict[str, str] | None = None) -> None:
        self._argv = list(argv)
        self._env = env
        self._proc: asyncio.subprocess.Process | None = None
        self._reader: asyncio.Task[None] | None = None
        self._stderr: asyncio.Task[None] | None = None
        self._ids = itertools.count(1)
        self._pending: dict[int, asyncio.Future[Any]] = {}
        self._streams: dict[int, asyncio.Queue[dict[str, Any]]] = {}
        self._write_lock = asyncio.Lock()
        self._start_lock = asyncio.Lock()

    async def _ensure_started(self) -> asyncio.subprocess.Process:
        async with self._start_lock:
            if self._proc is not None and self._proc.returncode is None:
                return self._proc
            log.info("starting plugin process: %s", " ".join(self._argv))
            self._proc = await asyncio.create_subprocess_exec(
                *self._argv,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=self._env,
                limit=_MAX_LINE,
            )
            self._reader = asyncio.create_task(self._read_loop(self._proc))
            self._stderr = asyncio.create_task(self._stderr_loop(self._proc))
            return self._proc

    async def _stderr_loop(self, proc: asyncio.subprocess.Process) -> None:
        assert proc.stderr
        while line := await proc.stderr.readline():
            log.info("[plugin] %s", line.decode(errors="replace").rstrip())

    async def _read_loop(self, proc: asyncio.subprocess.Process) -> None:
        assert proc.stdout
        try:
            while line := await proc.stdout.readline():
                try:
                    message = json.loads(line)
                except json.JSONDecodeError:
                    log.warning("plugin wrote non-JSON to stdout: %r", line[:200])
                    continue
                self._dispatch(message)
        finally:
            await proc.wait()
            error = PluginError(f"plugin process exited with code {proc.returncode}")
            for future in self._pending.values():
                if not future.done():
                    future.set_exception(error)
            self._pending.clear()
            for queue in self._streams.values():
                queue.put_nowait({"__closed__": True})

    def _dispatch(self, message: dict[str, Any]) -> None:
        if "id" in message and ("result" in message or "error" in message):
            future = self._pending.pop(message["id"], None)
            if future is None or future.done():
                return
            if "error" in message:
                err = message["error"]
                future.set_exception(
                    RemoteError(err.get("code", -32000), err.get("message", ""), err.get("data"))
                )
            else:
                future.set_result(message["result"])
        elif "method" in message:
            params = message.get("params") or {}
            queue = self._streams.get(params.get("request_id"))
            if queue is not None:
                queue.put_nowait({"method": message["method"], "params": params})
            else:
                log.debug("unrouted notification %s", message["method"])

    async def _send(self, message: dict[str, Any]) -> None:
        proc = await self._ensure_started()
        assert proc.stdin
        data = json.dumps(message, separators=(",", ":")).encode() + b"\n"
        async with self._write_lock:
            proc.stdin.write(data)
            await proc.stdin.drain()

    async def request(self, method: str, params: dict[str, Any] | None = None) -> Any:
        request_id = next(self._ids)
        future: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
        self._pending[request_id] = future
        await self._send(
            {"jsonrpc": "2.0", "id": request_id, "method": method, "params": params or {}}
        )
        return await future

    async def stream(
        self, method: str, params: dict[str, Any] | None = None
    ) -> AsyncIterator[dict[str, Any]]:
        """Send a request and yield its notifications, then {"result": ...} last."""
        request_id = next(self._ids)
        future: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self._pending[request_id] = future
        self._streams[request_id] = queue
        try:
            await self._send(
                {"jsonrpc": "2.0", "id": request_id, "method": method, "params": params or {}}
            )
            while True:
                getter = asyncio.ensure_future(queue.get())
                done, _ = await asyncio.wait({getter, future}, return_when=asyncio.FIRST_COMPLETED)
                if getter in done:
                    item = getter.result()
                    if "__closed__" in item:
                        break
                    yield item
                    continue
                getter.cancel()
                # Drain notifications that arrived before the response.
                while not queue.empty():
                    item = queue.get_nowait()
                    if "__closed__" not in item:
                        yield item
                break
            yield {"result": await future}
        finally:
            self._streams.pop(request_id, None)
            self._pending.pop(request_id, None)

    async def aclose(self) -> None:
        proc = self._proc
        if proc is None or proc.returncode is not None:
            return
        assert proc.stdin
        proc.stdin.close()
        try:
            async with asyncio.timeout(5):
                await proc.wait()
        except TimeoutError:
            proc.kill()
            await proc.wait()
        for task in (self._reader, self._stderr):
            if task:
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task
