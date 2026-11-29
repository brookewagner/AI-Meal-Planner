"""Fetch candidate recipes from Nick's server in the shape the pipeline expects.

Put this file at: src/server_recipes.py

The pipeline wants each candidate to look like:
    id, name, ingredients (names), cook_time, diet, available, missing, pantry_score
The server gives summaries from search_recipes and full records (with ingredient
INDEX numbers) from get_recipe, so this module:
  1. maps pantry items to server ingredient indices (find_ingredients),
  2. searches recipes containing each one (searches run in parallel),
  3. fetches the full records and looks up ingredient names,
  4. infers a diet label, applies the guardrail checks, and scores pantry overlap.

Set RETRIEVAL_DEBUG=1 to print what each stage did.
"""
import json
import os
import time

from src.guardrails import check_restrictions, contains_term, tokens
from src.server_client import ServerCooldown, get_server_client, mark_server_failed

PAGE_SIZE = 25           # recipes requested per search call
# Each filtered search takes about 3 s on the server, so keep these small.
MAX_PAGES = int(os.getenv("SEARCH_PAGES", "1"))   # pages searched per ingredient
MAX_PAGES_TIMED = MAX_PAGES + 2                   # time limits are applied after searching
MAX_FETCH = 30           # full records fetched per request
MAX_CANDIDATES = 20      # candidates sent on to the LLM
FETCH_CHUNK = 10
NAME_CHUNK = 50
MIN_MATCH_SCORE = 0.8    # minimum find_ingredients score to trust a match
DEBUG = os.getenv("RETRIEVAL_DEBUG") == "1"

# In-memory caches, kept for the life of the process. Filtered searches are the
# slow part (about 3 s each), so repeated ingredients are much faster.
_name_cache = {}    # ingredient_index -> lowercase name
_index_cache = {}   # pantry word -> (ingredient_index, ingredient_name) or None
_search_cache = {}  # (ingredient_index or "all", page, meal_occasion) -> summaries
_recipe_cache = {}  # recipe_id -> compact record

# Salt, pepper, water and oil are assumed to be in every kitchen.
STAPLE_WORDS = {
    "salt", "pepper", "water", "oil", "kosher", "black", "sea", "freshly",
    "ground", "olive", "vegetable", "canola", "table",
}

# --- Diet inference -----------------------------------------------------------
# The server has no diet label that we've seen, so infer one from ingredient
# names. This is a heuristic: it can miss unlisted animal ingredients, so
# present results as suggestions, not guarantees.
MEAT_WORDS = {
    "chicken", "beef", "pork", "bacon", "ham", "sausage", "turkey", "lamb",
    "veal", "duck", "steak", "prosciutto", "salami", "pepperoni", "chorizo",
    "venison", "bison", "goat", "rabbit", "rib", "brisket", "gelatin", "lard",
    "tallow", "pancetta", "meatball", "meat", "oxtail", "liver", "goose",
    "quail", "mortadella", "guanciale", "bone", "drippings", "schmaltz",
    "worcestershire",
}
FISH_WORDS = {
    "fish", "salmon", "tuna", "cod", "shrimp", "prawn", "crab", "lobster",
    "clam", "mussel", "oyster", "scallop", "squid", "calamari", "anchovy",
    "sardine", "halibut", "tilapia", "trout", "snapper", "mackerel", "haddock",
    "caviar", "roe", "bonito", "eel", "octopus", "crawfish", "crayfish",
    "swordfish", "bass", "herring", "catfish", "seafood", "shellfish",
}
NON_VEGETARIAN = MEAT_WORDS | FISH_WORDS
NON_VEGAN = {
    "milk", "cheese", "butter", "cream", "yogurt", "yoghurt", "buttermilk",
    "ghee", "whey", "parmesan", "parmigiano", "mozzarella", "cheddar",
    "ricotta", "mascarpone", "feta", "gruyere", "paneer", "custard", "egg",
    "mayonnaise", "mayo", "aioli", "honey", "creme", "fraiche", "gouda", "brie",
    "gorgonzola", "pecorino", "romano", "provolone", "halloumi", "casein",
    "kefir", "curd", "yolk", "meringue", "marshmallow", "gelatine",
}
# Phrases containing a flagged word that are actually plant-based.
PLANT_BASED_PHRASES = [
    "coconut milk", "almond milk", "soy milk", "oat milk", "rice milk",
    "cashew milk", "peanut butter", "almond butter", "cashew butter",
    "nut butter", "sunflower butter", "cocoa butter", "coconut cream",
    "cream of tartar", "apple butter", "coconut butter",
]


def _flagged(name, words):
    name_tokens = tokens(name)
    if "vegan" in name_tokens:
        return False
    exempt = set()
    for phrase in PLANT_BASED_PHRASES:
        if contains_term(name, phrase):
            exempt |= tokens(phrase)
    return bool((name_tokens & words) - exempt)


def infer_diet(names, record):
    """Return 'vegan', 'vegetarian' or 'regular' for a recipe."""
    if "is_vegan" in record or "is_vegetarian" in record:
        if record.get("is_vegan"):
            return "vegan"
        return "vegetarian" if record.get("is_vegetarian") else "regular"
    if not names:
        return "regular"  # unknown ingredients: don't claim it's vegetarian
    if any(_flagged(n, NON_VEGETARIAN) for n in names):
        return "regular"
    if any(_flagged(n, NON_VEGAN) for n in names):
        return "vegetarian"
    return "vegan"


# --- Parsing helpers ------------------------------------------------------------
def _as_list(result):
    if isinstance(result, dict) and isinstance(result.get("data"), list):
        return result["data"]
    if isinstance(result, list):
        return result
    if isinstance(result, dict):
        return [result]
    return []


def _json_field(value):
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            return None
    return value


def _flatten_ints(node):
    if isinstance(node, bool):
        return []
    if isinstance(node, int):
        return [node]
    if isinstance(node, list):
        return [i for child in node for i in _flatten_ints(child)]
    return []


def _ingredient_indices(record):
    """All ingredient index numbers in a recipe's parsed_ingredients."""
    parsed = _json_field(record.get("parsed_ingredients"))
    found = []

    def walk(node):
        if isinstance(node, dict):
            for key, value in node.items():
                if key == "n":
                    found.extend(_flatten_ints(value))
                else:
                    walk(value)
        elif isinstance(node, list):
            for child in node:
                walk(child)

    walk(parsed)
    return list(dict.fromkeys(found))  # de-duplicate, keep order


# Words that make an ingredient a derived product rather than the pantry item itself:
# "rice wine" or "rice vinegar" is not rice, "chicken broth" is not chicken.
DERIVED_WORDS = {
    "broth", "stock", "bouillon", "wine", "vinegar", "powder", "flake", "juice",
    "extract", "seasoning", "chive", "noodle", "flour", "paper", "cracker",
    "paste", "sauce", "puree", "ketchup", "soup", "dressing",
}


def _uses(ingredient, pantry_word):
    """True if a recipe ingredient is (a form of) the pantry item."""
    have, want = tokens(ingredient), tokens(pantry_word)
    return bool(want) and want <= have and not ((have - want) & DERIVED_WORDS)


def _is_staple(name):
    words = tokens(name)
    return bool(words) and words <= STAPLE_WORDS


# --- Server calls ---------------------------------------------------------------
def _log(*parts):
    if DEBUG:
        print("[retrieval]", *parts)


def _singularize(phrase):
    """'potatoes' -> 'potato', 'peppers' -> 'pepper' (last word only)."""
    words = phrase.split()
    if not words:
        return phrase
    last = words[-1]
    if len(last) > 3 and last.endswith("ies"):
        last = last[:-3] + "y"
    elif len(last) > 3 and last.endswith("oes"):
        last = last[:-2]
    elif len(last) > 3 and last.endswith("s") and not last.endswith("ss"):
        last = last[:-1]
    return " ".join(words[:-1] + [last])


def _resolve_pantry(client, pantry):
    """Map each pantry word to (ingredient_index, name), or None if not found.

    find_ingredients is a fuzzy search and can return unrelated names (we have
    seen "tomatoes" -> "toast"), so a match is only trusted if it actually
    contains the pantry word. Among those, the closest name wins ("potato" over
    "sweet potato"). Both the typed word and its singular form are searched.
    """
    todo = [p for p in pantry if p not in _index_cache]
    if todo:
        queries = []  # (pantry word, text to search for)
        for word in todo:
            for text in dict.fromkeys([word, _singularize(word)]):
                queries.append((word, text))
        results = client.many(
            [("find_ingredients", (), {"query": text, "top_n": 10}) for _, text in queries]
        )
        best_for = {}  # word -> (rank, match)
        for (word, _), result in zip(queries, results):
            for match in _as_list(result):
                if not isinstance(match, dict) or match.get("ingredient_index") is None:
                    continue
                name = str(match.get("ingredient_name", ""))
                if not _uses(name, word):
                    continue
                extra_words = len(tokens(name)) - len(tokens(word))
                rank = (extra_words, -match.get("score", 0))
                if word not in best_for or rank < best_for[word][0]:
                    best_for[word] = (rank, match)
        for word in todo:
            if word in best_for:
                match = best_for[word][1]
                _index_cache[word] = (int(match["ingredient_index"]),
                                      match.get("ingredient_name", word))
            else:
                _index_cache[word] = None
    return {p: _index_cache[p] for p in pantry}


def _search_by_ingredient(client, resolved, occasion, pages):
    """Return {pantry word: [summaries in server order]}. Calls run in parallel."""

    def run(meal):
        for page in range(1, pages + 1):
            wanted = []
            for found in resolved.values():
                if found is None:
                    continue
                key = (found[0], page, meal)
                if key in _search_cache or key in wanted:
                    continue
                if page > 1:  # only ask for the next page if the last one was full
                    previous = _search_cache.get((found[0], page - 1, meal), [])
                    if len(previous) < PAGE_SIZE:
                        continue
                wanted.append(key)
            if not wanted:
                continue
            calls = []
            for index, page_no, meal_name in wanted:
                filters = {
                    "ingredient_filters": [{
                        "ingredient_index": index,
                        "min_grams": 1.0,
                        "max_grams": 5000.0,
                    }],
                    "limit": PAGE_SIZE,
                    "page": page_no,
                }
                if meal_name:
                    filters["meal_occasion"] = meal_name
                calls.append(("search_recipes", (), filters))
            for key, result in zip(wanted, client.many(calls)):
                _search_cache[key] = [s for s in _as_list(result) if isinstance(s, dict)]

        by_item = {}
        for word, found in resolved.items():
            if found is None:
                continue
            merged = []
            for page in range(1, pages + 1):
                merged.extend(_search_cache.get((found[0], page, meal), []))
            by_item[word] = merged
        return by_item

    by_item = run(occasion)
    if occasion and not any(by_item.values()):
        by_item = run(None)  # nothing for that meal type: search without it
    return by_item


def _search_plain(client, occasion):
    key = ("all", 1, occasion)
    if key not in _search_cache:
        found = []
        if occasion:
            found = _as_list(client.search_recipes(
                limit=MAX_FETCH, page=1, meal_occasion=occasion))
        if not found:
            found = _as_list(client.search_recipes(limit=MAX_FETCH, page=1))
        _search_cache[key] = [s for s in found if isinstance(s, dict)]
    return _search_cache[key]


def _fetch_recipes(client, summaries, ids):
    """Fetch full records for uncached ids (parallel chunks) into _recipe_cache."""
    missing = [rid for rid in ids if rid not in _recipe_cache]
    chunks = [missing[i:i + FETCH_CHUNK] for i in range(0, len(missing), FETCH_CHUNK)]
    if not chunks:
        return
    results = client.many([("get_recipe", (chunk,), {}) for chunk in chunks])
    for chunk, result in zip(chunks, results):
        by_image = {r.get("image_name"): r for r in _as_list(result) if isinstance(r, dict)}
        for rid in chunk:
            record = by_image.get(summaries[rid].get("image_name"))
            if record is None:
                continue
            meal_occasions = _json_field(record.get("meal_occasions"))
            _recipe_cache[rid] = {
                "indices": _ingredient_indices(record),
                "meal_occasions": meal_occasions if isinstance(meal_occasions, list) else [],
                "is_drink": bool(record.get("is_drink") or record.get("is_cocktail")),
                "flags": {k: record[k] for k in ("is_vegan", "is_vegetarian") if k in record},
            }


def _load_names(client, indices):
    missing = [i for i in indices if i not in _name_cache]
    chunks = [missing[i:i + NAME_CHUNK] for i in range(0, len(missing), NAME_CHUNK)]
    if not chunks:
        return
    results = client.many([("get_ingredient", (chunk,), {}) for chunk in chunks])
    for chunk, result in zip(chunks, results):
        for pos, item in enumerate(_as_list(result)):
            if not isinstance(item, dict):
                continue
            default_index = chunk[pos] if pos < len(chunk) else None
            index = item.get("ingredient_index", item.get("index", default_index))
            name = item.get("ingredient_name") or item.get("name")
            if index is not None and name:
                _name_cache[int(index)] = str(name).lower()


# --- Main entry point -----------------------------------------------------------
def _retrieve(request):
    client = get_server_client()
    started = time.perf_counter()

    occasion = None if request.meal_type == "any" else request.meal_type.capitalize()
    pantry = [item.strip().lower() for item in request.ingredients if item.strip()]
    specified = request.pantry_status == "specified" and bool(pantry)
    pages = MAX_PAGES_TIMED if request.max_time is not None else MAX_PAGES

    summaries = {}
    hits = {}      # recipe_id -> how many pantry items it was found under
    position = {}  # recipe_id -> best rank within any one ingredient's results

    def add(summary, rank, weight):
        if summary.get("recipe_id") is None:
            return
        rid = int(summary["recipe_id"])
        summaries.setdefault(rid, summary)
        hits[rid] = hits.get(rid, 0) + weight
        position[rid] = min(position.get(rid, rank), rank)

    if specified:
        resolved = _resolve_pantry(client, pantry)
        _log("pantry ->", {p: (r[1] if r else None) for p, r in resolved.items()})
        for word, found in _search_by_ingredient(client, resolved, occasion, pages).items():
            _log(f"search '{word}': {len(found)} recipes")
            for rank, summary in enumerate(found):
                add(summary, rank, 1)
    else:
        for rank, summary in enumerate(_search_plain(client, occasion)):
            add(summary, rank, 0)

    # The server has no time filter in search, so prefilter on the summaries.
    if request.max_time is not None:
        summaries = {
            rid: s for rid, s in summaries.items()
            if s.get("total_time_minutes") is None
            or s["total_time_minutes"] <= request.max_time
        }
        _log(f"after {request.max_time}-minute limit: {len(summaries)} recipes")

    # Recipes found under several pantry items first, then interleave the
    # ingredients by rank so no single ingredient (or very short recipe) dominates.
    order = sorted(
        summaries, key=lambda rid: (-hits.get(rid, 0), position.get(rid, 0))
    )[:MAX_FETCH]
    if not order:
        _log("no recipes found")
        return []

    _fetch_recipes(client, summaries, order)
    all_indices = []
    for rid in order:
        if rid in _recipe_cache:
            all_indices.extend(_recipe_cache[rid]["indices"])
    _load_names(client, list(dict.fromkeys(all_indices)))

    pantry_all = request.pantry_status == "all"
    dropped = {"not fetched": 0, "drink": 0, "restrictions": 0, "no pantry match": 0}
    candidates = []

    for rid in order:
        info = _recipe_cache.get(rid)
        if info is None:
            dropped["not fetched"] += 1
            continue
        if info["is_drink"]:
            dropped["drink"] += 1
            continue

        names = list(dict.fromkeys(
            _name_cache[i] for i in info["indices"] if i in _name_cache
        ))
        summary = summaries[rid]
        cook_time = summary.get("total_time_minutes")

        title = summary.get("title") or f"Recipe {rid}"
        # The server's ingredient lists can be missing items (e.g. a "potatoes"
        # recipe with no potatoes listed), so the title also takes part in the diet
        # and allergen checks: "Shrimp Scampi" is never vegetarian or shellfish-free.
        check_terms = names + [title]

        recipe = {
            "id": rid,
            "name": title,
            "ingredients": names,
            "cook_time": int(round(cook_time)) if cook_time is not None else 0,
            "diet": infer_diet(check_terms, info["flags"]),
        }

        if not check_restrictions({**recipe, "ingredients": check_terms}, request):
            dropped["restrictions"] += 1
            continue

        needed = [n for n in names if not _is_staple(n)]
        if pantry_all:
            available, missing = list(needed), []
        else:
            available = [n for n in needed if any(_uses(n, p) for p in pantry)]
            missing = [n for n in needed if n not in available]

        if specified and not available:
            dropped["no pantry match"] += 1
            continue

        pantry_matches = (
            sum(1 for p in pantry if any(_uses(n, p) for n in needed))
            if specified else 0
        )
        candidates.append({
            **recipe,
            "available": available,
            "missing": missing,
            "pantry_score": len(available) / len(needed) if needed else 0,
            "pantry_matches": pantry_matches,
            "calories": summary.get("total_estimated_calories"),
            "meal_occasions": info["meal_occasions"],
        })

    candidates.sort(key=lambda r: (
        -r["pantry_matches"], -r["pantry_score"], len(r["missing"]), r["cook_time"]
    ))
    _log(f"fetched {len(order)}, kept {len(candidates)}, dropped {dropped}, "
         f"{time.perf_counter() - started:.1f}s")
    return candidates[:MAX_CANDIDATES]


def retrieve_from_server(request):
    """Return candidate recipes (same shape as the local retrieval) from the server.

    The server closes idle connections and the client reconnects by itself, so a
    request that lands in that gap gets one retry. Any other failure drops the
    connection and skips the server for a short cooldown; the caller decides
    whether to fall back to local data.
    """
    for attempt in (1, 2):
        try:
            return _retrieve(request)
        except ServerCooldown:
            raise
        except ConnectionError:
            if attempt == 2:
                mark_server_failed()
                raise
            _log("connection dropped; waiting for the client to reconnect, then retrying")
            time.sleep(2)
        except Exception:
            mark_server_failed()
            raise