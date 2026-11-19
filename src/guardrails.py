
import re

# Common allergen mappings
ALLERGEN_MAP = {
    "eggs": {"egg", "eggs"},
    "dairy": {"milk", "cheese", "butter", "cream", "yogurt"},
    "peanuts": {"peanut", "peanuts", "peanut butter"},
    "tree nuts": {"almonds", "walnuts", "cashews", "pecans", "pistachios"},
    "soy": {"soy", "soy sauce", "tofu", "edamame"},
    "wheat": {"wheat", "flour", "bread", "pasta"},
    "shellfish": {"shrimp", "crab", "lobster"},
    "fish": {"fish", "salmon", "tuna", "cod"},
    "sesame": {"sesame", "sesame oil", "tahini"},
    "mustard": {"mustard", "mustard seeds"}
}

ALLERGEN_ALIASES = {
    "egg": "eggs",
    "milk": "dairy",
    "lactose": "dairy",
    "peanut": "peanuts",
    "nuts": "tree nuts"
}


# Check for prompt injection
def check_input(user_input):

    patterns = [
        r"ignore.*instructions",
        r"override.*instructions",
        r"don't listen.*instructions",
        r"do not listen.*instructions",
        r"no matter what.*instructions",
        r"reveal.*system prompt",
        r"forget.*rules"
    ]

    return not any(
        re.search(pattern, user_input.lower())
        for pattern in patterns
    )


# Check recipe restrictions
def check_restrictions(recipe, request):

    ingredients = {
        item.strip().lower()
        for item in recipe["ingredients"]
    }

    # Check diet
    if request.diet == "vegan":
        if recipe["diet"] != "vegan":
            return False

    if request.diet == "vegetarian":
        if recipe["diet"] not in ["vegetarian", "vegan"]:
            return False

    # Check cooking time
    if request.max_time is not None:
        if recipe["cook_time"] > request.max_time:
            return False

    # Check allergens
    for allergen in request.allergens:

        allergen = allergen.strip().lower()
        allergen = ALLERGEN_ALIASES.get(allergen, allergen)

        if allergen in ["all", "all food", "everything"]:
            return False

        if allergen not in ALLERGEN_MAP:
            return False

        restricted = ALLERGEN_MAP[allergen]

        if ingredients & restricted:
            return False

    # Check disliked ingredients
    for dislike in request.dislikes:
        if dislike.strip().lower() in ingredients:
            return False

    return True
