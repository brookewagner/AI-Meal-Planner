"""Synchronous wrapper around Nick's async RecipeClient.

The pipeline is synchronous, but RecipeClient is async and keeps one mTLS
connection open. This runs the client on a background thread's event loop so
the whole app shares a single connection instead of reconnecting every request.

Put this file at: src/server_client.py
"""
import asyncio
import atexit
import os
import sys
import threading
import time
from pathlib import Path

try:
    from src.nicolas_corner.server_apis import RecipeClient, find_client_info_dir
except ImportError:  # server_apis may use flat imports on some setups
    sys.path.insert(0, str(Path(__file__).resolve().parent / "nicolas_corner"))
    from server_apis import RecipeClient, find_client_info_dir  # type: ignore

HOST = os.getenv("RECIPE_SERVER_HOST", "50.35.52.61")
PORT = int(os.getenv("RECIPE_SERVER_PORT", "12824"))
CONNECT_TIMEOUT = 30
CALL_TIMEOUT = 15
# The server appears to handle requests one at a time, and slow searches delay its
# heartbeat reply, which makes the client drop the connection. So calls run one
# after another unless SERVER_PARALLEL=1 is set.
PARALLEL = os.getenv("SERVER_PARALLEL") == "1"

# RecipeClient pings every 8 s and drops the connection (failing every pending
# request) if no pong arrives within 5 s. A slow search on the server delays the
# pong, so a long search can kill the connection. Pinging far less often avoids this;
# if the connection does go stale, the next request fails and a fresh one is made.
PING_INTERVAL = float(os.getenv("RECIPE_PING_INTERVAL", "600"))
# Searches by ingredient can take several seconds; the client's default limit is 10 s.
SEARCH_TIMEOUT = 30
COOLDOWN_SECONDS = float(os.getenv("RECIPE_SERVER_COOLDOWN", "30"))


class SyncRecipeClient:
    def __init__(self):
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._loop.run_forever, daemon=True)
        self._thread.start()
        try:
            self._client = self._submit(self._make(), CONNECT_TIMEOUT)
            self._submit(self._client.connect(), CONNECT_TIMEOUT)
        except Exception:
            self._loop.call_soon_threadsafe(self._loop.stop)
            raise

    async def _make(self):
        keys = find_client_info_dir()
        return RecipeClient(
            host=HOST,
            port=PORT,
            ca_file=str(keys / "ca.pem"),
            cert_file=str(keys / "client.pem"),
            key_file=str(keys / "client.key"),
            ping_interval=PING_INTERVAL,
            reconnect_delay=2.0,
        )

    def _submit(self, coro, timeout=CALL_TIMEOUT):
        future = asyncio.run_coroutine_threadsafe(coro, self._loop)
        try:
            return future.result(timeout)
        except BaseException:
            future.cancel()
            raise

    # --- the calls the pipeline needs -------------------------------------
    def _invoke(self, name, args, kwargs):
        """Create the coroutine for one client call (searches get a longer time limit)."""
        if name == "search_recipes":
            return self._client.call_json(
                {"search_recipes": True, **kwargs}, timeout=SEARCH_TIMEOUT
            )
        return getattr(self._client, name)(*args, **kwargs)

    def search_recipes(self, **filters):
        return self._submit(self._invoke("search_recipes", (), filters), SEARCH_TIMEOUT + 5)

    def get_recipe(self, recipe_ids):
        return self._submit(self._client.get_recipe(recipe_ids))

    def get_ingredient(self, indices):
        return self._submit(self._client.get_ingredient(indices))

    def find_ingredients(self, query, top_n=5):
        return self._submit(self._client.find_ingredients(query=query, top_n=top_n))

    async def _gather(self, calls):
        if PARALLEL:
            coros = [self._invoke(name, args, kwargs) for name, args, kwargs in calls]
            return await asyncio.gather(*coros, return_exceptions=True)
        results = []
        for name, args, kwargs in calls:
            try:
                results.append(await self._invoke(name, args, kwargs))
            except Exception as exc:  # stop at the first failure
                results.append(exc)
                break
        return results

    def many(self, calls, timeout=120):
        """Run several calls at once. `calls` is [(method_name, args, kwargs), ...]."""
        results = self._submit(self._gather(calls), timeout)
        for result in results:
            if isinstance(result, BaseException):
                raise result
        return results

    def close(self):
        try:
            self._submit(self._client.close(), 5)
        except Exception:
            pass
        self._loop.call_soon_threadsafe(self._loop.stop)


class ServerCooldown(ConnectionError):
    """Raised while the server is treated as down, so requests don't each wait for a timeout."""


_instance = None
_down_until = 0.0
_lock = threading.Lock()


def get_server_client():
    """Return the shared connection, creating it on first use.

    After a failure the server is skipped for COOLDOWN_SECONDS, then a fresh
    connection is attempted.
    """
    global _instance
    with _lock:
        if time.monotonic() < _down_until:
            raise ServerCooldown("recipe server failed recently; retrying shortly")
        if _instance is None:
            _instance = SyncRecipeClient()
        return _instance


def mark_server_failed():
    """Discard the current connection and skip the server for a short while."""
    global _instance, _down_until
    with _lock:
        old, _instance = _instance, None
        _down_until = time.monotonic() + COOLDOWN_SECONDS
    if old is not None:
        old.close()


@atexit.register
def _close_at_exit():
    if _instance is not None:
        _instance.close()