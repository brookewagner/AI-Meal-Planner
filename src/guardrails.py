import re

# Common allergen mappings
ALLERGEN_MAP = {
    "eggs": {
        "egg", "eggs", "mayonnaise", "mayo", "aioli", "meringue", "custard"
    },
    "dairy": {
        "milk", "cheese", "butter", "cream", "yogurt", "yoghurt", "buttermilk",
        "ghee", "whey", "casein", "kefir", "custard", "paneer", "parmesan",
        "parmigiano", "reggiano", "pecorino", "romano", "mozzarella",
        "cheddar", "ricotta", "mascarpone", "feta", "gruyere", "gouda",
        "brie", "gorgonzola", "provolone", "halloumi", "fraiche"
    },
    "peanuts": {"peanut", "peanuts", "peanut butter", "groundnut"},
    "tree nuts": {
        "almonds", "walnuts", "cashews", "pecans", "pistachios", "hazelnut",
        "macadamia", "pine nut", "brazil nut", "chestnut", "marzipan",
        "praline", "nut"
    },
    "soy": {
        "soy", "soy sauce", "tofu", "edamame", "soybean", "tempeh", "miso",
        "tamari"
    },
    "wheat": {
        "wheat", "flour", "bread", "pasta", "semolina", "couscous", "bulgur",
        "farro", "breadcrumb", "panko", "cracker", "tortilla", "noodle",
        "seitan", "spelt", "orzo", "penne", "spaghetti", "fettuccine",
        "linguine", "macaroni", "lasagna", "orecchiette", "pappardelle",
        "capellini", "dough", "pita", "gluten"
    },
    "shellfish": {
        "shrimp", "crab", "lobster", "prawn", "crawfish", "crayfish",
        "scallop", "clam", "mussel", "oyster", "squid", "calamari",
        "shellfish"
    },
    "fish": {
        "fish", "salmon", "tuna", "cod", "anchovy", "sardine", "trout",
        "halibut", "tilapia", "mackerel", "haddock", "bass", "herring",
        "catfish", "swordfish", "snapper", "worcestershire", "bonito"
    },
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


# --- Word-based matching ----------------------------------------------------
# The server's ingredient names are specific ("unsalted butter", "cheddar
# cheese"), so exact-string matching would let allergens through. A term
# matches an ingredient when every word of the term appears in the ingredient.
# This errs on the side of excluding (e.g. "peanut butter" is flagged for
# dairy), which is the safe direction for allergies.

def _singular(word):
    if len(word) > 3 and word.endswith("ies"):
        return word[:-3] + "y"
    if len(word) > 3 and word.endswith("oes"):
        return word[:-2]
    if len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
        return word[:-1]
    return word


def tokens(text):
    """Lowercase, singularized words of a piece of text."""
    return {_singular(w) for w in re.findall(r"[a-z]+", text.lower())}


def contains_term(ingredient, term):
    """True if every word of `term` appears in `ingredient`."""
    term_tokens = tokens(term)
    return bool(term_tokens) and term_tokens <= tokens(ingredient)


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

    ingredients = [
        item.strip().lower()
        for item in recipe["ingredients"]
    ]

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

        if any(
            contains_term(item, term)
            for item in ingredients
            for term in restricted
        ):
            return False

    # Check disliked ingredients
    for dislike in request.dislikes:
        if any(contains_term(item, dislike) for item in ingredients):
            return False

    return True