import streamlit as st

from src.pipeline import process_request
from src.retrieval import get_last_candidates, get_last_source, reset_last
from src.recipe_search import search_recipes, load_recipes
from src.meal_planner import (
    add_meal,
    remove_meal,
    generate_grocery_list
)


st.set_page_config(
    page_title="AI Meal Planner",
    page_icon="🍽️",
    layout="centered"
)


# Session data
if "meal_plan" not in st.session_state:
    st.session_state.meal_plan = {}

if "pantry" not in st.session_state:
    st.session_state.pantry = []

if "recommendations" not in st.session_state:
    st.session_state.recommendations = []

if "ai_recommendations" not in st.session_state:
    st.session_state.ai_recommendations = None

if "ai_details" not in st.session_state:
    st.session_state.ai_details = {}

if "ai_source" not in st.session_state:
    st.session_state.ai_source = None


days = [
    "Monday",
    "Tuesday",
    "Wednesday",
    "Thursday",
    "Friday",
    "Saturday",
    "Sunday"
]


# Load recipes
recipes = load_recipes()

recipe_lookup = {
    recipe["id"]: recipe
    for recipe in recipes
}


st.title("🍽️ AI Meal Planner")
st.write(
    "Discover recipes, plan your weekly meals, "
    "and generate a grocery list!"
)


# Pantry input
st.header("🥕 My Pantry")

pantry_input = st.text_area(
    "What ingredients do you have?",
    placeholder="eggs, cheese, spinach, rice",
    key="pantry_input"
)

st.session_state.pantry = [
    item.strip().lower()
    for item in pantry_input.split(",")
    if item.strip()
]


# Dietary preferences
st.subheader("Meal Preferences")

diet = st.selectbox(
    "Dietary Preference",
    ["any", "vegetarian", "vegan"]
)

max_time = st.slider(
    "Maximum Cooking Time (minutes)",
    min_value=5,
    max_value=120,
    value=30,
    step=5
)

st.caption(
    "These preferences apply to both recipe search "
    "and AI recommendations."
)


# Original recipe search
st.divider()
st.header("🔎 Recipe Search")

st.write(
    "Find recipes using the ingredients "
    "you already have."
)

if st.button("Find Recipes"):

    if not st.session_state.pantry:
        st.session_state.recommendations = []
        st.warning("Please enter at least one ingredient.")

    else:
        st.session_state.recommendations = search_recipes(
            st.session_state.pantry,
            diet=diet,
            max_time=max_time
        )


# Display original recommendations
recommendations = st.session_state.recommendations

if recommendations:

    st.subheader("Recommended Recipes")

    for recipe in recommendations[:5]:

        # Verify recipe still matches selected preferences
        stored_recipe = recipe_lookup.get(recipe["id"])

        if stored_recipe is None:
            continue

        if stored_recipe["cook_time"] > max_time:
            continue

        recipe_diet = stored_recipe["diet"]

        if diet == "vegan" and recipe_diet != "vegan":
            continue

        if diet == "vegetarian" and recipe_diet not in (
            "vegetarian",
            "vegan"
        ):
            continue

        with st.container(border=True):
            st.subheader(recipe["name"])

            st.progress(recipe["score"])

            st.write(
                f"**Ingredient Match:** {recipe['score']:.0%}"
            )

            st.write(
                f"**Cooking Time:** {recipe['cook_time']} minutes"
            )

            st.write(
                "**Ingredients You Have:** "
                + ", ".join(recipe["available"])
            )

            st.write(
                "**Missing Ingredients:** "
                + (
                    ", ".join(recipe["missing"])
                    if recipe["missing"]
                    else "None!"
                )
            )

            day = st.selectbox(
                "Add to which day?",
                days,
                key=f"day_{recipe['id']}"
            )

            if st.button(
                "Add to Meal Plan",
                key=f"add_{recipe['id']}"
            ):
                add_meal(
                    st.session_state.meal_plan,
                    day,
                    recipe
                )

                st.rerun()


# AI recipe assistant
st.divider()
st.header("🤖 AI Recipe Assistant")

st.write(
    "Your pantry and meal preferences are included automatically. "
    "Just describe what you'd like to cook!"
)

user_request = st.text_area(
    "What would you like to make?",
    placeholder="I want a quick breakfast with lots of protein.",
    height=100
)


# Generate AI recommendations
if st.button("Find AI Recipes", type="primary"):

    if not user_request.strip():
        st.warning("Please enter a meal request first.")

    else:
        pantry = st.session_state.pantry

        if pantry:
            pantry_context = (
                "The ingredients I currently have in my pantry "
                "are: " + ", ".join(pantry) + "."
            )
        else:
            pantry_context = (
                "I have not specified any pantry ingredients."
            )

        # Include selected preferences in the AI request
        preference_context = (
            f"My selected dietary preference is: {diet}. "
            f"My maximum cooking time is {max_time} minutes. "
            "These selected preferences are required limits."
        )

        full_request = (
            pantry_context
            + "\n"
            + preference_context
            + "\nMy meal request: "
            + user_request
        )

        reset_last()

        with st.spinner(
            "Finding AI recipes for you... this can take up to 20 seconds."
        ):
            try:
                st.session_state.ai_recommendations = (
                    process_request(full_request)
                )

                # Cook time, diet and source of the recipes that were considered
                st.session_state.ai_details = {
                    candidate["id"]: candidate
                    for candidate in get_last_candidates()
                }
                st.session_state.ai_source = get_last_source()

            except Exception as error:
                st.session_state.ai_recommendations = None
                st.session_state.ai_details = {}
                st.session_state.ai_source = None

                st.error(
                    f"Unable to generate recipes: {error}"
                )


# Filter AI recommendations against selected preferences
result = st.session_state.ai_recommendations

if result is not None:

    st.write(result.message)

    if st.session_state.ai_source == "local":
        st.warning(
            "The recipe server was not used, so these come from "
            "the built-in sample recipes."
        )

    valid_suggestions = []

    for recipe in result.suggestions:

        stored_recipe = (
            st.session_state.ai_details.get(recipe.recipe_id)
            or recipe_lookup.get(recipe.recipe_id)
        )

        if stored_recipe is None:
            continue

        if stored_recipe["cook_time"] > max_time:
            continue

        recipe_diet = stored_recipe["diet"]

        if diet == "vegan" and recipe_diet != "vegan":
            continue

        if diet == "vegetarian" and recipe_diet not in (
            "vegetarian",
            "vegan"
        ):
            continue

        valid_suggestions.append(recipe)

    if not valid_suggestions:
        st.info(
            "No recipes matched your request and selected preferences."
        )

    # Display verified AI recommendations
    for recipe in valid_suggestions:

        with st.container(border=True):
            st.subheader(recipe.title)
            st.write(recipe.explanation)

            if recipe.available_ingredients:
                st.success(
                    "Available: "
                    + ", ".join(recipe.available_ingredients)
                )

            if recipe.missing_ingredients:
                st.warning(
                    "Missing: "
                    + ", ".join(recipe.missing_ingredients)
                )

            if recipe.substitutions:
                st.write("**Suggested Substitutions:**")

                for substitution in recipe.substitutions:
                    st.write(f"- {substitution}")

            ai_day = st.selectbox(
                "Add to which day?",
                days,
                key=f"ai_day_{recipe.recipe_id}"
            )

            if st.button(
                "Add to Meal Plan",
                key=f"ai_add_{recipe.recipe_id}"
            ):
                add_meal(
                    st.session_state.meal_plan,
                    ai_day,
                    {
                        "id": recipe.recipe_id,
                        "name": recipe.title,
                        "cook_time": stored_recipe["cook_time"],
                        "ingredients": (
                            recipe.available_ingredients
                            + recipe.missing_ingredients
                        ),
                        "missing": recipe.missing_ingredients,
                    }
                )

                st.rerun()


# Weekly meal plan
st.divider()
st.header("📅 My Weekly Meal Plan")

if not st.session_state.meal_plan:
    st.info("Your meal plan is empty.")

else:
    for day in days:

        if day not in st.session_state.meal_plan:
            continue

        recipe = st.session_state.meal_plan[day]

        col1, col2 = st.columns([3, 1])

        with col1:
            st.write(f"**{day}:** {recipe['name']}")

        with col2:
            if st.button(
                "Remove",
                key=f"remove_{day}"
            ):
                remove_meal(
                    st.session_state.meal_plan,
                    day
                )

                st.rerun()


# Grocery list
st.divider()
st.header("🛒 Grocery List")

grocery_list = generate_grocery_list(
    st.session_state.meal_plan,
    st.session_state.pantry
)

if not st.session_state.meal_plan:
    st.info("Add meals to generate a grocery list.")

elif not grocery_list:
    st.success("You already have all the listed ingredients!")

else:
    st.write("Ingredients you need to buy:")

    for ingredient in grocery_list:
        st.checkbox(
            ingredient.capitalize(),
            key=f"grocery_{ingredient}"
        )


# Disclaimer
st.divider()

st.caption(
    "AI Meal Planner prototype: Recipes come from a recipe database "
    "and are chosen by an AI model. Diet labels and ingredient lists "
    "are estimated and can be incomplete. Allergy safety is not "
    "guaranteed. Always verify ingredients for dietary restrictions."
)