import asyncio
import gzip
import json
import struct

from src.nicolas_corner.server_apis import RecipeClient


def _json_frame(payload: object) -> bytes:
    return gzip.compress(json.dumps(payload).encode("utf-8"))


def test_routes_concurrent_json_image_and_ping_frames_by_id() -> None:
    async def run() -> None:
        client = RecipeClient()
        loop = asyncio.get_running_loop()
        first = loop.create_future()
        second = loop.create_future()
        image = loop.create_future()
        client._pending.update({11: first, 12: second})
        client._pending_images[13] = image

        image_bytes = b"image bytes"
        compressed_image = gzip.compress(image_bytes)
        image_frame = (
            client.IMAGE_FRAME_BYTE
            + struct.pack(">II", 13, len(compressed_image))
            + compressed_image
        )
        incoming = bytearray(
            _json_frame({"id": 12, "data": "second"})
            + client.PONG_BYTE
            + image_frame
            + _json_frame({"id": 11, "data": "first"})
        )

        client._process_incoming_frames(incoming)

        assert incoming == b""
        assert await first == "first"
        assert await second == "second"
        assert await image == image_bytes
        assert client._pong_queue.get_nowait() == client.PONG_BYTE

    asyncio.run(run())


def test_waits_for_complete_gzip_response_frame() -> None:
    async def run() -> None:
        client = RecipeClient()
        future = asyncio.get_running_loop().create_future()
        client._pending[21] = future
        frame = _json_frame({"id": 21, "data": {"ok": True}})
        incoming = bytearray(frame[:5])

        client._process_incoming_frames(incoming)
        assert not future.done()
        assert incoming == frame[:5]

        incoming.extend(frame[5:])
        client._process_incoming_frames(incoming)

        assert incoming == b""
        assert await future == {"ok": True}

    asyncio.run(run())


def test_manual_ping_does_not_consume_heartbeat_pong() -> None:
    async def run() -> None:
        client = RecipeClient(ping_interval=0.01, ping_timeout=0.1)
        loop = asyncio.get_running_loop()

        class FakeWriter:
            def __init__(self) -> None:
                self.first_ping = asyncio.Event()
                self.ping_count = 0

            def is_closing(self) -> bool:
                return False

            def write(self, data: bytes) -> None:
                if data == client.PING_BYTE:
                    self.ping_count += 1
                    self.first_ping.set()
                    loop.call_later(
                        0.01,
                        client._pong_queue.put_nowait,
                        client.PONG_BYTE,
                    )

            async def drain(self) -> None:
                return None

        writer = FakeWriter()
        client._writer = writer
        heartbeat = asyncio.create_task(client._ping_loop())
        try:
            await asyncio.wait_for(writer.first_ping.wait(), timeout=0.1)
            await client.ping_once(timeout=0.1)
            assert writer.ping_count >= 2
        finally:
            client._stop_event.set()
            heartbeat.cancel()
            await asyncio.gather(heartbeat, return_exceptions=True)

    asyncio.run(run())


def test_heartbeat_failure_fails_pending_requests_before_reconnect() -> None:
    async def run() -> None:
        client = RecipeClient(ping_interval=0, ping_timeout=0.01)
        future = asyncio.get_running_loop().create_future()
        client._pending[31] = future

        class FakeWriter:
            def is_closing(self) -> bool:
                return False

            def write(self, data: bytes) -> None:
                assert data == client.PING_BYTE

            async def drain(self) -> None:
                return None

        client._writer = FakeWriter()
        reconnect_generations = []

        async def fake_reconnect(expected_generation=None) -> None:
            reconnect_generations.append(expected_generation)
            client._stop_event.set()

        client.reconnect = fake_reconnect
        await client._ping_loop()

        assert future.done()
        try:
            future.result()
        except TimeoutError:
            pass
        else:
            raise AssertionError("Pending request was not failed on heartbeat timeout")
        assert reconnect_generations == [client._connection_generation]

    asyncio.run(run())


def test_json_response_without_id_does_not_drop_reader_connection() -> None:
    async def run() -> None:
        client = RecipeClient()
        future = asyncio.get_running_loop().create_future()
        client._pending[41] = future
        incoming = bytearray(_json_frame({"error": "missing id"}))

        client._process_incoming_frames(incoming)

        assert incoming == b""
        assert not future.done()
        future.cancel()

    asyncio.run(run())


def test_stale_reconnect_request_does_not_replace_new_transport() -> None:
    async def run() -> None:
        client = RecipeClient()
        reader = object()

        class FakeWriter:
            pass

        writer = FakeWriter()
        client._reader = reader
        client._writer = writer
        client._connection_generation = 2

        await client.reconnect(expected_generation=1)

        assert client._reader is reader
        assert client._writer is writer
        assert client._connection_generation == 2

    asyncio.run(run())
