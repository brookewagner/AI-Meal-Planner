
def add_meal(meal_plan, day, recipe):
    """Add or replace the recipe for a day. `recipe` is a dict with id and name."""

    meal_plan[day] = {
        "id": recipe["id"],
        "name": recipe["name"],
        "cook_time": recipe.get("cook_time"),
        "ingredients": list(
            recipe.get("ingredients")
            or recipe.get("available", []) + recipe.get("missing", [])
        ),
        "missing": list(recipe.get("missing", [])),
    }

    return meal_plan


def remove_meal(meal_plan, day):
    """Remove the recipe from a day."""

    if day in meal_plan:
        del meal_plan[day]

    return meal_plan


def generate_grocery_list(meal_plan, pantry=None):

    pantry_items = {
        item.strip().lower()
        for item in (pantry or [])
        if item.strip()
    }

    needed = set()

    for recipe in meal_plan.values():

        for ingredient in recipe.get("missing", []):

            ingredient = ingredient.strip().lower()

            if ingredient and ingredient not in pantry_items:
                needed.add(ingredient)

    return sorted(needed)