import gzip
import io
import json
from pathlib import Path
import ssl
import asyncio
import json
import struct
import time
import traceback
from typing import Any, Dict, List, Optional, Tuple, Union


def find_client_info_dir(start: str | Path | None = None) -> Path:
    origin = Path(start if start is not None else __file__).resolve()
    search_root = origin if origin.is_dir() else origin.parent
    for candidate in [search_root, *search_root.parents]:
        target = candidate / "src" / "nicolas_corner" / "client_info"
        if target.is_dir():
            return target
    raise FileNotFoundError("Could not locate src/nicolas_corner/client_info")

class RecipeClient:
    PING_BYTE = b"\x09"
    PONG_BYTE = b"\x0a"
    GZIP_MAGIC = b"\x1f\x8b"
    IMAGE_FRAME_BYTE = b"\x02"

    def __init__(
        self,
        # Hard coding like this is not recomended, but its fine for a little application like this
        host: str = "50.35.52.61",
        port: int = 12824,
        ca_file: str = "ca.pem",
        cert_file: str = "client.pem",
        key_file: str = "client.key",
        server_hostname: str = "50.35.52.61",
        ping_interval: float = 8.0,
        timeout: float = 10.0,
        reconnect_delay: float = 2.0,
        ping_timeout: float = 5.0,
    ) -> None:
        self.host = host
        self.port = port
        keys_folder = find_client_info_dir(__file__)
        self.ca_file = keys_folder / ca_file
        self.cert_file = keys_folder / cert_file
        self.key_file = keys_folder / key_file
        self.server_hostname = server_hostname
        self.ping_interval = ping_interval
        self.ping_timeout = ping_timeout
        self.timeout = timeout
        self.reconnect_delay = reconnect_delay
        self._reader: Optional[asyncio.StreamReader] = None
        self._writer: Optional[asyncio.StreamWriter] = None
        self._next_id: int = 1
        self._pending: Dict[int, asyncio.Future[Any]] = {}
        self._pong_queue: asyncio.Queue[bytes] = asyncio.Queue()
        self._pending: Dict[int, asyncio.Future[Any]] = {}
        self._pending_images: Dict[int, asyncio.Future[bytes]] = {}

        self._write_lock = asyncio.Lock()
        self._reconnect_lock = asyncio.Lock()
        self._stop_event = asyncio.Event()
        self._tasks: List[asyncio.Task[Any]] = []
        self._reader_task: Optional[asyncio.Task[Any]] = None
        self._ping_task: Optional[asyncio.Task[Any]] = None
        self._tasks: List[asyncio.Task[Any]] = []


    async def __aenter__(self) -> "AsyncRecipeClient":
        await self.connect()
        return self

    async def __aexit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> bool:
        await self.close()
        return False

    async def get_image(
        self,
        image_name: str,
        save_path: Optional[str] = None,
        timeout: float = 15.0,
    ) -> bytes:
        loop = asyncio.get_running_loop()
        req_id = self._allocate_id()
        fut: asyncio.Future[bytes] = loop.create_future()
        self._pending_images[req_id] = fut

        msg = {"get_image": image_name, "id": req_id}
        try:
            async with self._write_lock:
                if self._writer is None or self._writer.is_closing():
                    raise ConnectionError("Not connected.")
                self._writer.write(json.dumps(msg).encode("utf-8"))
                await self._writer.drain()
            image_bytes = await asyncio.wait_for(fut, timeout=timeout)
        finally:
            self._pending_images.pop(req_id, None)

        if save_path:
            def _write_file() -> None:
                with open(save_path, "wb") as f:
                    f.write(image_bytes)

            await asyncio.to_thread(_write_file)
        return image_bytes

    def _fail_pending(self, exc: BaseException) -> None:
        for fut in self._pending.values():
            if not fut.done():
                fut.set_exception(exc)
        self._pending.clear()

        for fut in self._pending_images.values():
            if not fut.done():
                fut.set_exception(exc)
        self._pending_images.clear()
    
    def _build_ssl_context(self) -> ssl.SSLContext:
        ctx = ssl.create_default_context(ssl.Purpose.SERVER_AUTH, cafile=self.ca_file)
        ctx.load_cert_chain(certfile=self.cert_file, keyfile=self.key_file)
        return ctx

    def _allocate_id(self) -> int:
        req_id = self._next_id
        self._next_id = (self._next_id + 1) & 0xFFFFFFFF
        if self._next_id == 0:
            self._next_id = 1
        return req_id

    def _maybe_decompress(self, data: bytes) -> bytes:
        return gzip.decompress(data) if data.startswith(self.GZIP_MAGIC) else data

    async def _close_transport(self) -> None:
        writer = self._writer
        self._writer = None
        self._reader = None
        if writer is not None:
            writer.close()
            try:
                await writer.wait_closed()
            except Exception:
                pass

    async def _open_transport(self) -> Tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        await self._close_transport()
        ssl_ctx = self._build_ssl_context()
        return await asyncio.open_connection(
            self.host,
            self.port,
            ssl=ssl_ctx,
            server_hostname=self.server_hostname,
        )

    async def connect(self) -> None:
        self._stop_event.clear()

        for task in self._tasks:
            if not task.done():
                task.cancel()
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks.clear()

        attempt = 0
        while not self._stop_event.is_set():
            attempt += 1
            try:
                reader, writer = await self._open_transport()
                self._reader, self._writer = reader, writer
                break
            except Exception as exc:
                print(
                    f"[AsyncConnect] Attempt {attempt} failed: {exc}. "
                    f"Retrying in {self.reconnect_delay:.1f}s..."
                )
                try:
                    await asyncio.wait_for(self._stop_event.wait(), timeout=self.reconnect_delay)
                    return
                except asyncio.TimeoutError:
                    continue

        if not self._stop_event.is_set():
            self._reader_task = asyncio.create_task(self._reader_loop(), name="AsyncReaderLoop")
            self._ping_task = asyncio.create_task(self._ping_loop(), name="AsyncPingLoop")
            self._tasks = [self._reader_task, self._ping_task]

    async def reconnect(self) -> None:
        if self._stop_event.is_set():
            return

        async with self._reconnect_lock:
            if self._stop_event.is_set():
                return

            attempt = 0
            while not self._stop_event.is_set():
                attempt += 1
                try:
                    reader, writer = await self._open_transport()
                    async with self._write_lock:
                        self._reader, self._writer = reader, writer
                    print(f"[AsyncReconnect] Reconnected on attempt {attempt}.")
                    return
                except Exception as exc:
                    print(
                        f"[AsyncReconnect] Attempt {attempt} failed: {exc}. "
                        f"Retrying in {self.reconnect_delay:.1f}s..."
                    )
                    try:
                        await asyncio.wait_for(self._stop_event.wait(), timeout=self.reconnect_delay)
                        return
                    except asyncio.TimeoutError:
                        continue



    async def close(self) -> None:
        self._stop_event.set()
        for task in self._tasks:
            task.cancel()
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks.clear()
        self._fail_pending(ConnectionError("Client closed."))
        await self._close_transport()

    def _decompress_gzip_bytes(self, data: bytes) -> bytes:
        with gzip.GzipFile(fileobj=io.BytesIO(data), mode="rb") as gz:
            return gz.read()

    def _dispatch_json_payload(self, payload: Any) -> None:
        if isinstance(payload, dict) and "id" in payload and set(payload.keys()) == {"id", "data"}:
            req_id = payload["id"]
            result = payload["data"]
        elif isinstance(payload, dict):
            req_id = payload.get("id")
            result = payload
        else:
            req_id = None
            result = payload

        if req_id is not None and req_id in self._pending:
            fut = self._pending.pop(req_id, None)
            if fut is not None and not fut.done():
                fut.set_result(result)
        elif len(self._pending) == 1:
            only_id, only_fut = next(iter(self._pending.items()))
            if not only_fut.done():
                self._pending.pop(only_id, None)
                only_fut.set_result(result)

    async def _reader_loop(self) -> None:
        decoder = json.JSONDecoder()
        raw_buf = bytearray()
        text_buf = ""
        image_marker = (
            self.IMAGE_FRAME_BYTE
            if isinstance(self.IMAGE_FRAME_BYTE, (bytes, bytearray))
            else bytes([self.IMAGE_FRAME_BYTE])
        )

        while not self._stop_event.is_set():
            reader = self._reader
            if reader is None:
                await asyncio.sleep(0.05)
                continue

            try:
                chunk = await reader.read(65536)
                if not chunk:
                    raise ConnectionError("Server closed connection.")

                if not text_buf.strip():
                    text_buf = ""

                # Route standalone 0x0a pong bytes when no partial frame/text is buffered
                pos = 0
                while pos < len(chunk):
                    if chunk[pos : pos + 1] == self.PONG_BYTE and not raw_buf and not text_buf:
                        await self._pong_queue.put(self.PONG_BYTE)
                        pos += 1
                        continue
                    raw_buf.extend(chunk[pos:])
                    break

                while raw_buf:
                    # 1. Binary 0x02 image frame: [0x02][u32 id][u32 size][gzip_bytes]
                    if raw_buf[0:1] == image_marker:
                        if len(raw_buf) < 9:
                            break

                        resp_req_id, compressed_size = struct.unpack(">II", bytes(raw_buf[1:9]))
                        if compressed_size > 20 * 1024 * 1024:
                            raise ValueError(
                                f"Invalid 0x02 image compressed_size={compressed_size} for id={resp_req_id}"
                            )

                        total_frame_len = 9 + compressed_size
                        if len(raw_buf) < total_frame_len:
                            break

                        compressed_bytes = bytes(raw_buf[9:total_frame_len])
                        del raw_buf[:total_frame_len]

                        image_bytes = self._decompress_gzip_bytes(compressed_bytes)
                        fut = self._pending_images.pop(resp_req_id, None)
                        if fut is not None and not fut.done():
                            fut.set_result(image_bytes)
                        continue

                    # 2. Stop before any subsequent 0x02 frame marker
                    next_img_idx = raw_buf.find(image_marker, 1)
                    slice_end = next_img_idx if next_img_idx != -1 else len(raw_buf)
                    buf_bytes = bytes(raw_buf[:slice_end])
                    if not buf_bytes:
                        break

                    while raw_buf:
                        # 1. Binary 0x02 image frame: [0x02][u32 id][u32 size][gzip_bytes]
                        if raw_buf[0:1] == image_marker:
                            if len(raw_buf) < 9:
                                break

                            resp_req_id, compressed_size = struct.unpack(">II", bytes(raw_buf[1:9]))
                            if compressed_size > 20 * 1024 * 1024:
                                raise ValueError(
                                    f"Invalid 0x02 image compressed_size={compressed_size} for id={resp_req_id}"
                                )

                            total_frame_len = 9 + compressed_size
                            if len(raw_buf) < total_frame_len:
                                break

                            compressed_bytes = bytes(raw_buf[9:total_frame_len])
                            del raw_buf[:total_frame_len]

                            image_bytes = self._decompress_gzip_bytes(compressed_bytes)
                            fut = self._pending_images.pop(resp_req_id, None)
                            if fut is not None and not fut.done():
                                fut.set_result(image_bytes)
                            continue

                        # 2. Gzip-compressed stream (do NOT search for 0x02 inside compressed bytes)
                        if raw_buf[:2] == self.GZIP_MAGIC:
                            buf_bytes = bytes(raw_buf)
                            bio = io.BytesIO(buf_bytes)
                            try:
                                with gzip.GzipFile(fileobj=bio, mode="rb") as gz:
                                    out = gz.read()
                                consumed = bio.tell()
                            except (gzip.BadGzipFile, EOFError, OSError):
                                # Incomplete gzip frame; wait for more bytes on next read
                                break

                            del raw_buf[:consumed]

                            if out.startswith(b"\xff\xd8") or out.startswith(b"\x89PNG\r\n\x1a\n"):
                                for req_id, fut in list(self._pending_images.items()):
                                    if not fut.done():
                                        self._pending_images.pop(req_id, None)
                                        fut.set_result(out)
                                        break
                                continue

                            text_buf += out.decode("utf-8", errors="replace")
                            continue

                    # 3. Plain UTF-8 / JSON text (stop before a leading 0x02 if one appears later)
                    next_img_idx = raw_buf.find(image_marker, 1)
                    slice_end = next_img_idx if next_img_idx != -1 else len(raw_buf)
                    try:
                        decoded_text = bytes(raw_buf[:slice_end]).decode("utf-8")
                        del raw_buf[:slice_end]
                        text_buf += decoded_text
                    except UnicodeDecodeError:
                        break

                # 5. Decode and dispatch all complete JSON objects
                while text_buf:
                    stripped = text_buf.lstrip()
                    if not stripped:
                        text_buf = ""
                        break
                    try:
                        payload, end_idx = decoder.raw_decode(stripped)
                    except json.JSONDecodeError:
                        text_buf = stripped
                        break

                    text_buf = stripped[end_idx:]
                    self._dispatch_json_payload(payload)

            except asyncio.CancelledError:
                break
            except Exception as exc:
                raw_buf.clear()
                text_buf = ""
                traceback.print_exc()
                if self._stop_event.is_set():
                    break
                print(f"[AsyncReader] Connection dropped ({type(exc).__name__}: {exc!r}). Reconnecting...")
                self._fail_pending(exc)
                await self.reconnect()

    async def ping_once(self, timeout: float = 5.0) -> bool:
        """Send uncompressed 0x09 and expect uncompressed 0x0a back."""
        # Drain any stale pongs BEFORE sending 0x09
        while not self._pong_queue.empty():
            try:
                self._pong_queue.get_nowait()
            except asyncio.QueueEmpty:
                break

        start = time.monotonic()
        async with self._write_lock:
            if self._writer is None or self._writer.is_closing():
                raise ConnectionError("Writer is not connected.")
            self._writer.write(b"\x09")
            await self._writer.drain()

        await asyncio.wait_for(self._pong_queue.get(), timeout=timeout)
        return (time.monotonic() - start) * 1000.0

    async def _ping_loop(self) -> None:
        loop = asyncio.get_running_loop()
        next_ping = loop.time() + self.ping_interval
        pong_deadline: Optional[float] = None

        while not self._stop_event.is_set():
            try:
                if pong_deadline is not None and loop.time() >= pong_deadline:
                    raise asyncio.TimeoutError("Timed out waiting for a pong.")

                wait_until = (
                    next_ping
                    if pong_deadline is None
                    else min(next_ping, pong_deadline)
                )
                try:
                    pong = await asyncio.wait_for(
                        self._pong_queue.get(),
                        timeout=max(0.0, wait_until - loop.time()),
                    )
                except asyncio.TimeoutError:
                    if self._stop_event.is_set():
                        return
                    if pong_deadline is not None and loop.time() >= pong_deadline:
                        raise
                    if loop.time() >= next_ping:
                        async with self._write_lock:
                            if self._writer is None:
                                raise ConnectionError("Not connected.")
                            self._writer.write(self.PING_BYTE)
                            await self._writer.drain()
                        if pong_deadline is None:
                            pong_deadline = loop.time() + self.ping_timeout
                        next_ping = loop.time() + self.ping_interval
                    continue

                if pong != self.PONG_BYTE:
                    raise ValueError(f"Expected 0x0a pong, got {pong!r}")
                pong_deadline = None
            except Exception as exc:
                if self._stop_event.is_set():
                    break
                print(f"[AsyncHeartbeat] Ping failed ({exc}). Reconnecting...")
                await self.reconnect()
                pong_deadline = None
                next_ping = loop.time() + self.ping_interval

    async def call_json(self, payload: Dict[str, Any], timeout: float = 10.0) -> Any:
        loop = asyncio.get_running_loop()
        req_id = self._allocate_id()
        fut: asyncio.Future[Any] = loop.create_future()
        self._pending[req_id] = fut

        msg = dict(payload)
        msg["id"] = req_id

        try:
            async with self._write_lock:
                if self._writer is None:
                    raise ConnectionError("Not connected.")
                self._writer.write(json.dumps(msg).encode("utf-8"))
                await self._writer.drain()
            return await asyncio.wait_for(fut, timeout=timeout)
        finally:
            self._pending.pop(req_id, None)

    async def get_recipe(self, recipe_id: Union[int, List[int]]) -> Any:
        return await self.call_json({"get_recipe": recipe_id})

    async def get_ingredient(self, ingredient_index: Union[int, List[int]]) -> Any:
        return await self.call_json({"get_ingredient": ingredient_index})

    async def search_recipes(self, **kwargs: Any) -> Any:
        return await self.call_json({"search_recipes": True, **kwargs})

    async def find_ingredients(self, query: str, top_n: int = 5) -> Any:
        return await self.call_json({"find_ingredients": query, "top_n": top_n})