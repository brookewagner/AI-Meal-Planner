
import json
import time

from src.llm import get_client, MODEL
from src.schemas import MealResponse
from src.guardrails import check_restrictions
from src.usage_logger import log_usage


# Select the best recipes
def select_recipes(request, candidates):

    if not candidates:
        return MealResponse(
            suggestions=[],
            message="No recipes match your requirements."
        )

    client = get_client()

    instructions = """
    You are a recipe recommendation assistant.

    Select the best recipes from the provided candidates
    based on the user's request.

    Rules:
    - Only select recipes from the provided candidates.
    - Never invent recipe IDs or ingredients.
    - Respect all allergies and dietary restrictions.
    - Respect cooking time limits and disliked ingredients.
    - Consider meal type and nutritional goals.
    - Do not invent nutritional values.
    - Prefer recipes with fewer missing ingredients.
    - Do not suggest substitutions.
    - Select up to three relevant recipes.
    - If a specifically requested recipe is unavailable
      or violates restrictions, explain why and return
      no suggestions.
    """

    payload = {
        "request": request.model_dump(),
        "candidates": candidates
    }

    start_time = time.perf_counter()

    response = client.responses.parse(
        model=MODEL,
        instructions=instructions,
        input=json.dumps(payload),
        text_format=MealResponse,
        reasoning={"effort": "none"},
        max_output_tokens=1000,
        store=False
    )

    latency = time.perf_counter() - start_time

    # Record usage
    if response.usage:

        input_tokens = response.usage.input_tokens
        output_tokens = response.usage.output_tokens

        cached_tokens = getattr(
            response.usage.input_tokens_details,
            "cached_tokens",
            0
        ) or 0

        cost = (
            (input_tokens - cached_tokens) * 0.10
            + cached_tokens * 0.01
            + output_tokens * 0.50
        ) / 1_000_000

        log_usage(
            operation="recipe_selection",
            model=MODEL,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cached_tokens=cached_tokens,
            latency=latency,
            cost=cost
        )

    result = response.output_parsed

    if result is None:
        raise ValueError("Unable to generate recommendations.")

    # Validate selected recipes
    recipe_lookup = {
        recipe["id"]: recipe
        for recipe in candidates
    }

    approved = []
    seen = set()

    for suggestion in result.suggestions:

        recipe = recipe_lookup.get(suggestion.recipe_id)

        if recipe is None:
            continue

        if suggestion.recipe_id in seen:
            continue

        if not check_restrictions(recipe, request):
            continue

        # Use verified recipe information
        suggestion.title = recipe["name"]
        suggestion.available_ingredients = recipe["available"]
        suggestion.missing_ingredients = recipe["missing"]
        suggestion.substitutions = []

        approved.append(suggestion)
        seen.add(suggestion.recipe_id)

    # Keep the AI's explanation only if no recipe was removed
    ai_message = (result.message or "").strip()
    use_ai_message = (
        bool(ai_message)
        and len(approved) == len(result.suggestions)
    )

    if not approved:
        return MealResponse(
            suggestions=[],
            message=(
                ai_message if use_ai_message
                else "No verified recipe matches your request."
            )
        )

    return MealResponse(
        suggestions=approved[:3],
        message=(
            ai_message if use_ai_message
            else "Here are your recommended recipes."
        )
    )