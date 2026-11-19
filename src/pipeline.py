
from src.llm import parse_request
from src.guardrails import check_input
from src.retrieval import retrieve_recipes
from src.recipe_selection import select_recipes
from src.schemas import MealResponse


# Process a meal request
def process_request(user_input):

    # Check empty input
    if not user_input.strip():
        return MealResponse(
            suggestions=[],
            message="Please enter a meal request."
        )

    # Check input safety
    if not check_input(user_input):
        return MealResponse(
            suggestions=[],
            message=(
                "Please enter a valid meal request. "
                "Allergy and dietary restrictions cannot be ignored."
            )
        )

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
        return MealResponse(
            suggestions=[],
            message="No available recipes match your requirements."
        )

    # Select and validate recipes
    result = select_recipes(request, candidates)

    return result
