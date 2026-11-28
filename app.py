
import streamlit as st

from src.pipeline import process_request
from src.recipe_search import search_recipes, load_recipes
from src.meal_planner import (
    add_meal,
    remove_meal,
    generate_grocery_list
)


# Page configuration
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


# Days of the week
days = [
    "Monday",
    "Tuesday",
    "Wednesday",
    "Thursday",
    "Friday",
    "Saturday",
    "Sunday"
]


# Recipe lookup
recipes = load_recipes()

recipe_lookup = {
    recipe["id"]: recipe
    for recipe in recipes
}


# App title
st.title("🍽️ AI Meal Planner")
st.write(
    "Discover recipes, plan your weekly meals, "
    "and generate a grocery list!"
)

# Pantry and Preferences

st.header("🥕 My Pantry")

pantry_input = st.text_area(
    "What ingredients do you have?",
    placeholder="eggs, cheese, spinach, rice",
    key="pantry_input"
)

# Keep pantry updated for grocery list calculations
st.session_state.pantry = [
    item.strip().lower()
    for item in pantry_input.split(",")
    if item.strip()
]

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

# Original Recipe Search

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


# Display original search recommendations
recommendations = st.session_state.recommendations

if recommendations:

    st.subheader("Recommended Recipes")

    for recipe in recommendations[:5]:

        with st.container(border=True):

            st.subheader(recipe["name"])

            st.progress(recipe["score"])

            st.write(
                f"**Ingredient Match:** {recipe['score']:.0%}"
            )

            st.write(
                f"**Cooking Time:** "
                f"{recipe['cook_time']} minutes"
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

            # Choose a day
            day = st.selectbox(
                "Add to which day?",
                days,
                key=f"day_{recipe['id']}"
            )

            # Add recipe to meal plan
            if st.button(
                "Add to Meal Plan",
                key=f"add_{recipe['id']}"
            ):

                add_meal(
                    st.session_state.meal_plan,
                    day,
                    recipe["id"]
                )

                st.success(
                    f"{recipe['name']} added to {day}!"
                )

                st.rerun()


# AI Recipe Assistant 

st.divider()
st.header("🤖 AI Recipe Assistant")

st.write(
    "Tell the AI what you'd like to cook! "
    "Include your ingredients, preferences, "
    "or cooking goals."
)

user_request = st.text_area(
    "What would you like to make?",
    placeholder=(
        "I have eggs, cheese, and spinach. "
        "I want a vegetarian breakfast "
        "under 15 minutes."
    ),
    height=100
)


# Generate AI recommendations
if st.button("Find AI Recipes", type="primary"):

    if not user_request.strip():
        st.warning("Please enter a meal request first.")

    else:

        with st.spinner("Finding AI recipes for you..."):

            try:
                st.session_state.ai_recommendations = (
                    process_request(user_request)
                )

            except Exception as error:

                st.session_state.ai_recommendations = None

                st.error(
                    f"Unable to generate recipes: {error}"
                )


# Display AI recommendations
result = st.session_state.ai_recommendations

if result is not None:

    st.write(result.message)

    if not result.suggestions:

        st.info(
            "No recipes matched your request. "
            "Try different ingredients or preferences."
        )

    for index, recipe in enumerate(result.suggestions):

        with st.container(border=True):

            st.subheader(recipe.title)

            st.write(recipe.explanation)

            # Available ingredients
            if recipe.available_ingredients:

                st.success(
                    "Available: "
                    + ", ".join(recipe.available_ingredients)
                )

            # Missing ingredients
            if recipe.missing_ingredients:

                st.warning(
                    "Missing: "
                    + ", ".join(recipe.missing_ingredients)
                )

            # Suggested substitutions
            if recipe.substitutions:

                st.write("**Suggested Substitutions:**")

                for substitution in recipe.substitutions:
                    st.write(f"- {substitution}")

            # Choose a day for this AI recipe
            ai_day = st.selectbox(
                "Add to which day?",
                days,
                key=f"ai_day_{recipe.recipe_id}"
            )
        


            # Add AI recipe to the existing meal plan
            if st.button(
                "Add to Meal Plan",
                key=f"ai_add_{recipe.recipe_id}"
            ):

                # Verify the recipe exists in our database
                if recipe.recipe_id not in recipe_lookup:
                    st.error(
                        "This recipe could not be found "
                        "in the current recipe database."
                    )

                else:
                    add_meal(
                        st.session_state.meal_plan,
                        ai_day,
                        recipe.recipe_id
                    )

                    st.success(
                        f"{recipe.title} added to {ai_day}!"
                    )

                    st.rerun()




# Weekly Meal Plan

st.divider()
st.header("📅 My Weekly Meal Plan")

if not st.session_state.meal_plan:

    st.info("Your meal plan is empty.")

else:

    for day in days:

        if day not in st.session_state.meal_plan:
            continue

        recipe_id = st.session_state.meal_plan[day]

        recipe = recipe_lookup.get(recipe_id)

        if recipe is None:
            continue

        col1, col2 = st.columns([3, 1])

        with col1:

            st.write(
                f"**{day}:** {recipe['name']}"
            )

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


# Grocery List

st.divider()
st.header("🛒 Grocery List")

grocery_list = generate_grocery_list(
    st.session_state.meal_plan,
    st.session_state.pantry
)

if not st.session_state.meal_plan:

    st.info(
        "Add meals to generate a grocery list."
    )

elif not grocery_list:

    st.success(
        "You already have all the listed ingredients!"
    )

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
    "AI Meal Planner prototype: Uses sample recipes, "
    "LLM-powered recommendations, and embedding-based ranking. "
    "Allergy safety is not yet validated. "
    "Always verify ingredients for dietary restrictions."
)