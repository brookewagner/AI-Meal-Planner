import os
import threading

from src.recipe_search import load_recipes
from src.guardrails import check_restrictions

_last = threading.local()


def reset_last():
    """Forget the previous request's candidates (call before process_request)."""
    _last.candidates = []
    _last.source = None


def get_last_candidates():
    """Candidate recipes from the most recent retrieval on this thread."""
    return getattr(_last, "candidates", [])


def get_last_source():
    """'server' or 'local' for the most recent retrieval on this thread, else None."""
    return getattr(_last, "source", None)


# Retrieve eligible recipes
def retrieve_recipes(request):

    reset_last()

    if request.pantry_status == "empty":
        return []

    # Set USE_LOCAL_RECIPES=1 to skip the server
    if os.getenv("USE_LOCAL_RECIPES") != "1":
        try:
            from src.server_recipes import retrieve_from_server
            candidates = retrieve_from_server(request)
            _last.candidates, _last.source = candidates, "server"
            return candidates
        except Exception as exc:
            if os.getenv("REQUIRE_SERVER") == "1":
                raise  # fail loudly instead of quietly using the 5 local recipes
            print(
                f"[retrieval] Server unavailable ({type(exc).__name__}: {exc}). "
                "Using local recipes."
            )

    candidates = retrieve_local_recipes(request)
    _last.candidates, _last.source = candidates, "local"
    return candidates


# Original local retrieval (unchanged)
def retrieve_local_recipes(request):

    recipes = load_recipes()

    if request.pantry_status == "empty":
        return []

    pantry = {
        item.strip().lower()
        for item in request.ingredients
    }

    # Handle a fully stocked pantry
    if request.pantry_status == "all":
        pantry = {
            ingredient.lower()
            for recipe in recipes
            for ingredient in recipe["ingredients"]
        }

    candidates = []

    for recipe in recipes:

        # Apply restrictions
        if not check_restrictions(recipe, request):
            continue

        required = {
            item.lower()
            for item in recipe["ingredients"]
        }

        available = sorted(required & pantry)
        missing = sorted(required - pantry)

        # Calculate pantry overlap
        score = len(available) / len(required) if required else 0

        if request.pantry_status == "specified" and not available:
            continue

        candidates.append({
            **recipe,
            "available": available,
            "missing": missing,
            "pantry_score": score
        })

    # Rank recipes
    candidates.sort(
        key=lambda recipe: (
            -recipe["pantry_score"],
            len(recipe["missing"]),
            recipe["cook_time"]
        )
    )

    return candidates