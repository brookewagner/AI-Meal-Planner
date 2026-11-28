
from pydantic import BaseModel, Field
from typing import Literal


# Structured user request
class UserRequest(BaseModel):
    ingredients: list[str] = Field(default_factory=list)
    allergens: list[str] = Field(default_factory=list)
    dislikes: list[str] = Field(default_factory=list)

    diet: Literal["any", "vegetarian", "vegan"] = "any"

    max_time: int | None = Field(default=None, gt=0)
    goal: str | None = None
    requested_recipe: str | None = None

    meal_type: Literal[
        "any", "breakfast", "lunch", "dinner", "snack"
    ] = "any"

    days: int = Field(default=1, ge=1, le=7)

    pantry_status: Literal[
        "specified", "empty", "all", "unknown"
    ] = "unknown"


# Structured recipe recommendation
class MealSuggestion(BaseModel):
    recipe_id: int
    title: str
    available_ingredients: list[str]
    missing_ingredients: list[str]
    substitutions: list[str]
    explanation: str


# Final recommendation response
class MealResponse(BaseModel):
    suggestions: list[MealSuggestion]
    message: str
