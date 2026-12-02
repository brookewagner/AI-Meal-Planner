import gzip
import io
import json
from pathlib import Path
import ssl
import asyncio
import struct
import time
import traceback
import zlib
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
        self._pending_images: Dict[int, asyncio.Future[bytes]] = {}

        self._write_lock = asyncio.Lock()
        self._ping_lock = asyncio.Lock()
        self._reconnect_lock = asyncio.Lock()
        self._connection_generation = 0
        self._stop_event = asyncio.Event()
        self._tasks: List[asyncio.Task[Any]] = []
        self._reader_task: Optional[asyncio.Task[Any]] = None
        self._ping_task: Optional[asyncio.Task[Any]] = None


    async def __aenter__(self) -> "RecipeClient":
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
        async with self._write_lock:
            writer = self._writer
            self._writer = None
            self._reader = None
        while not self._pong_queue.empty():
            try:
                self._pong_queue.get_nowait()
            except asyncio.QueueEmpty:
                break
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
                async with self._write_lock:
                    self._reader, self._writer = reader, writer
                    self._connection_generation += 1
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

    async def reconnect(self, expected_generation: Optional[int] = None) -> None:
        if self._stop_event.is_set():
            return

        async with self._reconnect_lock:
            if self._stop_event.is_set():
                return
            if (
                expected_generation is not None
                and expected_generation != self._connection_generation
            ):
                return
            self._fail_pending(ConnectionError("Connection reset; reconnecting."))

            attempt = 0
            while not self._stop_event.is_set():
                attempt += 1
                try:
                    reader, writer = await self._open_transport()
                    async with self._write_lock:
                        self._reader, self._writer = reader, writer
                        self._connection_generation += 1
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

        if req_id is None:
            print("[AsyncReader] Ignoring JSON response without a request ID.")
            return

        fut = self._pending.pop(req_id, None)
        if fut is not None and not fut.done():
            fut.set_result(result)

    def _process_incoming_frames(self, raw_buf: bytearray) -> None:
        while raw_buf:
            frame_type = raw_buf[0]

            if frame_type == self.PONG_BYTE[0]:
                del raw_buf[:1]
                self._pong_queue.put_nowait(self.PONG_BYTE)
                continue

            if frame_type == self.IMAGE_FRAME_BYTE[0]:
                if len(raw_buf) < 9:
                    return

                req_id, compressed_size = struct.unpack(">II", raw_buf[1:9])
                if compressed_size > 20 * 1024 * 1024:
                    raise ValueError(
                        f"Invalid image frame size {compressed_size} for request {req_id}"
                    )

                frame_size = 9 + compressed_size
                if len(raw_buf) < frame_size:
                    return

                image_bytes = self._decompress_gzip_bytes(bytes(raw_buf[9:frame_size]))
                del raw_buf[:frame_size]

                fut = self._pending_images.pop(req_id, None)
                if fut is not None and not fut.done():
                    fut.set_result(image_bytes)
                continue

            if raw_buf[0:1] == self.GZIP_MAGIC[:1]:
                if len(raw_buf) < 2:
                    return
                if raw_buf[:2] != self.GZIP_MAGIC:
                    raise ValueError("Invalid compressed JSON frame header")

                decompressor = zlib.decompressobj(16 + zlib.MAX_WBITS)
                payload_bytes = decompressor.decompress(raw_buf)
                if not decompressor.eof:
                    return

                consumed = len(raw_buf) - len(decompressor.unused_data)
                del raw_buf[:consumed]
                payload = json.loads(payload_bytes.decode("utf-8"))
                self._dispatch_json_payload(payload)
                continue

            raise ValueError(f"Unknown server frame type: 0x{frame_type:02x}")

    async def _reader_loop(self) -> None:
        raw_buf = bytearray()

        while not self._stop_event.is_set():
            reader = self._reader
            if reader is None:
                await asyncio.sleep(0.05)
                continue
            generation = self._connection_generation

            try:
                chunk = await reader.read(65536)
                if not chunk:
                    raise ConnectionError("Server closed connection.")
                if (
                    reader is not self._reader
                    or generation != self._connection_generation
                ):
                    raw_buf.clear()
                    continue

                raw_buf.extend(chunk)
                self._process_incoming_frames(raw_buf)

            except asyncio.CancelledError:
                break
            except Exception as exc:
                raw_buf.clear()
                traceback.print_exc()
                if self._stop_event.is_set():
                    break
                if (
                    reader is not self._reader
                    or generation != self._connection_generation
                ):
                    continue
                print(f"[AsyncReader] Connection dropped ({type(exc).__name__}: {exc!r}). Reconnecting...")
                self._fail_pending(exc)
                await self.reconnect(expected_generation=generation)

    async def ping_once(self, timeout: float = 5.0) -> float:
        """Send uncompressed 0x09 and expect uncompressed 0x0a back."""
        async with self._ping_lock:
            while not self._pong_queue.empty():
                try:
                    self._pong_queue.get_nowait()
                except asyncio.QueueEmpty:
                    break

            start = time.monotonic()
            async with self._write_lock:
                if self._writer is None or self._writer.is_closing():
                    raise ConnectionError("Writer is not connected.")
                self._writer.write(self.PING_BYTE)
                await self._writer.drain()

            await asyncio.wait_for(self._pong_queue.get(), timeout=timeout)
            return (time.monotonic() - start) * 1000.0

    async def _ping_loop(self) -> None:
        loop = asyncio.get_running_loop()
        next_ping = loop.time() + self.ping_interval
        while not self._stop_event.is_set():
            generation = self._connection_generation
            try:
                await asyncio.sleep(max(0.0, next_ping - loop.time()))
                if self._stop_event.is_set():
                    return

                async with self._ping_lock:
                    if self._stop_event.is_set():
                        return
                    generation = self._connection_generation
                    async with self._write_lock:
                        if self._writer is None or self._writer.is_closing():
                            raise ConnectionError("Not connected.")
                        self._writer.write(self.PING_BYTE)
                        await self._writer.drain()

                    await asyncio.wait_for(
                        self._pong_queue.get(),
                        timeout=self.ping_timeout,
                    )

                next_ping = loop.time() + self.ping_interval
            except Exception as exc:
                if self._stop_event.is_set():
                    break
                if generation != self._connection_generation:
                    next_ping = loop.time() + self.ping_interval
                    continue
                print(
                    f"[AsyncHeartbeat] Ping failed "
                    f"({type(exc).__name__}: {exc}). Reconnecting..."
                )
                self._fail_pending(exc)
                await self.reconnect(expected_generation=generation)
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
                if self._writer is None or self._writer.is_closing():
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