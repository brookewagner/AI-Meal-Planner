
from src.recipe_search import load_recipes
from src.guardrails import check_restrictions


# Retrieve eligible recipes
def retrieve_recipes(request):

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
