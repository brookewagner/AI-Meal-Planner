
from src.recipe_search import load_recipes
from src.guardrails import check_restrictions


def retrieve_recipes(request):
    """Retrieve recipes matching pantry and user restrictions."""

    recipes = load_recipes()

    if request.pantry_status == "empty":
        return []

    pantry = {
        item.strip().lower()
        for item in request.ingredients
        if item.strip()
    }

    # Handle a fully stocked pantry
    if request.pantry_status == "all":
        pantry = {
            ingredient.strip().lower()
            for recipe in recipes
            for ingredient in recipe["ingredients"]
        }

    candidates = []

    for recipe in recipes:

        # Apply dietary, allergy, and cooking-time restrictions
        if not check_restrictions(recipe, request):
            continue

        # Filter by meal type
        if request.meal_type != "any":
            recipe_meal_types = recipe.get("meal_type", [])

            if request.meal_type not in recipe_meal_types:
                continue

        required = {
            item.strip().lower()
            for item in recipe["ingredients"]
        }

        available = sorted(required & pantry)
        missing = sorted(required - pantry)

        # Calculate pantry overlap
        score = (
            len(available) / len(required)
            if required
            else 0
        )

        if request.pantry_status == "specified" and not available:
            continue

        candidates.append({
            **recipe,
            "available": available,
            "missing": missing,
            "pantry_score": score
        })

    # Rank recipes by pantry overlap
    candidates.sort(
        key=lambda recipe: (
            -recipe["pantry_score"],
            len(recipe["missing"]),
            recipe["cook_time"]
        )
    )

    return candidates
