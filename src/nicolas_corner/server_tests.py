import asyncio
import json
import ssl
from typing import Any, Dict, List, Optional
import traceback

from server_apis import RecipeClient, find_client_info_dir


async def test_async_ping_pong(
    client: RecipeClient,
    wait_for_auto_ping: bool = True,
) -> None:
    """Test manual 0x09 -> 0x0a ping and optional background heartbeat."""
    print("\n--- Testing Async Ping / Pong ---")

    # Drain any stale/background pongs before sending the manual ping
    while not client._pong_queue.empty():
        try:
            client._pong_queue.get_nowait()
        except asyncio.QueueEmpty:
            break

    async with client._write_lock:
        if client._writer is None or client._writer.is_closing():
            raise RuntimeError("Client is not connected.")
        print(
            "[PROBE pre-ping]",
            "reader_task_done=", getattr(client, "_reader_task", None) is None or client._reader_task.done(),
            "reader_task_exc=", client._reader_task.exception() if getattr(client, "_reader_task", None) and client._reader_task.done() and not client._reader_task.cancelled() else None,
            "writer_closing=", client._writer.is_closing() if client._writer else None,
            "pong_q_id=", id(client._pong_queue),
            "pong_q_size=", client._pong_queue.qsize(),
        )
        client._writer.write(client.PING_BYTE)
        await client._writer.drain()

    pong = await asyncio.wait_for(client._pong_queue.get(), timeout=5.0)
    assert pong == client.PONG_BYTE, f"Expected 0x0a pong, got {pong!r}"
    print("[PASS] Manual ping sent 0x09 and received 0x0a.")

    if wait_for_auto_ping:
        wait_seconds = client.ping_interval + 1.0
        print(f"[INFO] Waiting {wait_seconds:.1f}s to observe automatic background heartbeat...")
        await asyncio.sleep(wait_seconds)

        while not client._pong_queue.empty():
            try:
                client._pong_queue.get_nowait()
            except asyncio.QueueEmpty:
                break

        async with client._write_lock:
            if client._writer is None or client._writer.is_closing():
                raise RuntimeError("Client disconnected during heartbeat window.")
            client._writer.write(client.PING_BYTE)
            await client._writer.drain()

        post_pong = await asyncio.wait_for(client._pong_queue.get(), timeout=5.0)
        assert post_pong == client.PONG_BYTE, f"Expected 0x0a pong, got {post_pong!r}"
        print("[PASS] Connection stayed alive across automatic heartbeat cycle.")

async def query_all_ways_async(client: RecipeClient) -> Dict[str, Any]:
    """
    Exercise supported query patterns on AsyncRecipeClient, including concurrent
    independent searches via asyncio.gather.
    """
    results: Dict[str, Any] = {}

    single_test = await client.call_json({"search_recipes": True, "limit": 2, "page": 1}, timeout=5.0)
    print("[Single Call Result]:", str(single_test)[:200])

    # Run independent search & lookup queries concurrently
    (
        search_default,
        search_calories,
        search_meal_occasion,
        search_recipe_type,
        ingredient_matches,
    ) = await asyncio.gather(
        client.search_recipes(limit=5, page=1),
        client.search_recipes(min_calories=150.0, max_calories=600.0, limit=5, page=1),
        client.search_recipes(meal_occasion="Dinner", limit=5, page=1),
        client.search_recipes(recipe_type="Soup", limit=5, page=1),
        client.find_ingredients(query="garlic", top_n=5),
    )

    results["search_default"] = search_default
    results["search_calories"] = search_calories
    results["search_meal_occasion"] = search_meal_occasion
    results["search_recipe_type"] = search_recipe_type
    results["find_ingredients"] = ingredient_matches

    # Extract ingredient indices and run single + batch lookups + gram filter
    ingredient_indices: List[int] = []
    if isinstance(ingredient_matches, list):
        ingredient_indices = [
            int(m["ingredient_index"])
            for m in ingredient_matches
            if isinstance(m, dict) and m.get("ingredient_index") is not None
        ]

    if ingredient_indices:
        ing_single, ing_list, search_grams = await asyncio.gather(
            client.get_ingredient(ingredient_indices[0]),
            client.get_ingredient(ingredient_indices[:3]),
            client.search_recipes(
                ingredient_filters=[
                    {
                        "ingredient_index": ingredient_indices[0],
                        "min_grams": 1.0,
                        "max_grams": 250.0,
                    }
                ],
                limit=5,
                page=1,
            ),
        )
        results["get_ingredient_single"] = ing_single
        results["get_ingredient_list"] = ing_list
        results["search_ingredient_grams"] = search_grams

    # Combined filters on page 2
    results["search_combined_filters_page_2"] = await client.search_recipes(
        min_calories=100.0,
        max_calories=900.0,
        meal_occasion="Dinner",
        recipe_type="Main",
        limit=3,
        page=2,
    )

    # Single & batch recipe lookups by ID / list of IDs
    sample_recipes = results.get("search_default")
    if isinstance(sample_recipes, list) and sample_recipes:
        recipe_ids = [
            int(r["recipe_id"])
            for r in sample_recipes
            if isinstance(r, dict) and r.get("recipe_id") is not None
        ]
        if recipe_ids:
            rec_single, rec_list = await asyncio.gather(
                client.get_recipe(recipe_ids[0]),
                client.get_recipe(recipe_ids[:3]),
            )
            results["get_recipe_single"] = rec_single
            results["get_recipe_list"] = rec_list

    # Image download test from first recipe with an image_name
    sample_recipes = results.get("search_default")
    if isinstance(sample_recipes, dict) and isinstance(sample_recipes.get("data"), list):
        recipe_items = sample_recipes["data"]
    elif isinstance(sample_recipes, list):
        recipe_items = sample_recipes
    else:
        recipe_items = []
    # Get the second image
    recipe_items = recipe_items[1:]
    
    image_name: Optional[str] = next(
        (
            r.get("image_name")
            for r in recipe_items
            if isinstance(r, dict) and r.get("image_name")
        ),
        None,
    )
    if image_name:
        out_file = f"downloaded_{image_name}"
        if not out_file.lower().endswith(".jpg"):
            out_file += ".jpg"
        img_bytes = await client.get_image(image_name, save_path=out_file)
        assert len(img_bytes) > 0, "Downloaded image was empty."

    return results


async def run_async_tests(
    host: str = "50.35.52.61",
    port: int = 12824,
    ping_interval: float = 8.0,
    reconnect_delay: float = 2.0,
    wait_for_auto_ping: bool = True,
) -> None:
    keys_dir = find_client_info_dir()
    client = RecipeClient(
        host=host,
        port=port,
        ca_file=str(keys_dir / "ca.pem"),
        cert_file=str(keys_dir / "client.pem"),
        key_file=str(keys_dir / "client.key"),
        ping_interval=ping_interval,
        reconnect_delay=reconnect_delay,
    )

    try:
        await client.connect()
        print(f"Connected to {host}:{port} via mTLS (async).")

        await test_async_ping_pong(client, wait_for_auto_ping=wait_for_auto_ping)

        print("\n--- Running Async Query Scenarios ---")
        all_results = await query_all_ways_async(client)
        for name, data in all_results.items():
            preview = json.dumps(data, default=str)
            if len(preview) > 300:
                preview = preview[:300] + "..."
            print(f"[{name}]: {preview}")

        print("\n[PASS] All async query scenarios completed.")

    except ssl.SSLError as exc:
        print(f"[SSL/TLS Error] {exc}")
    except asyncio.CancelledError:
        print("\nAsync test run cancelled.")
    except Exception as exc:
        print(f"[Async Test Error] {type(exc).__name__}: {exc!r}")
    finally:
        await client.close()
        print("\nAsync connection closed cleanly.")


if __name__ == "__main__":
    HOST = "50.35.52.61"
    PORT = 12824
    try:
        asyncio.run(
            run_async_tests(
                host=HOST,
                port=PORT,
                ping_interval=8.0,
                reconnect_delay=2.0,
                wait_for_auto_ping=False,
            )
        )
    except KeyboardInterrupt:
        print("\nInterrupted by user.")