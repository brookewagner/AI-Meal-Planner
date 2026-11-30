
from src.llm import parse_request
from src.guardrails import check_input
from src.retrieval import retrieve_recipes
from src.recipe_selection import select_recipes
from src.schemas import MealResponse
from src.embeddings import rank_recipes


# Process a meal request
def process_request(user_input):

    # Check empty input
    if not user_input.strip():
        return MealResponse(
            suggestions=[],
            message="Please enter a meal request."
        )

    # Flag override attempts (restrictions are still enforced)
    if not check_input(user_input):
        print("[guardrails] Override attempt detected; restrictions still enforced.")

    # Parse the request
    request = parse_request(user_input)

    # Check empty pantry
    if request.pantry_status == "empty":
        return MealResponse(
            suggestions=[],
            message="Your pantry is empty. Please add ingredients."
        )


    # Retrieve eligible recipes
    candidates = retrieve_recipes(request)

    if not candidates:

        message = "No available recipes match your requirements."

        # Mention a specifically requested recipe
        if request.requested_recipe:
            message = (
                f"Sorry, I can't suggest {request.requested_recipe}. "
                "No similar recipe fits your ingredients and restrictions."
            )

        return MealResponse(
            suggestions=[],
            message=message
        )

    # Rank recipes using embeddings
    try:
        candidates = rank_recipes(user_input, candidates)
    except Exception as error:
        print(f"Embedding ranking unavailable: {error}")

    # Select the best candidates
    result = select_recipes(request, candidates[:5])

    return result

