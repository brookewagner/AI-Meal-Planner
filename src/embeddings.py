
import json
import time
import hashlib
import numpy as np
from pathlib import Path

from src.llm import get_client
from src.usage_logger import log_usage


EMBED_MODEL = "text-embedding-3-small"

CACHE_PATH = (
    Path(__file__).resolve().parent.parent
    / "data"
    / "embedding_cache.json"
)


# Generate embeddings
def generate_embeddings(texts):

    client = get_client()
    start_time = time.perf_counter()

    response = client.embeddings.create(
        model=EMBED_MODEL,
        input=texts
    )

    latency = time.perf_counter() - start_time

    tokens = response.usage.total_tokens
    cost = tokens * 0.02 / 1_000_000

    log_usage(
        operation="embeddings",
        model=EMBED_MODEL,
        input_tokens=tokens,
        output_tokens=0,
        cached_tokens=0,
        latency=latency,
        cost=cost
    )

    return [
        item.embedding
        for item in sorted(
            response.data,
            key=lambda item: item.index
        )
    ]


# Cache recipe embeddings
def get_recipe_embeddings(recipes):

    cache = {}

    if CACHE_PATH.exists():
        with open(CACHE_PATH, "r") as file:
            cache = json.load(file)

    texts = [
        f"{recipe['name']}. "
        f"Ingredients: {', '.join(recipe['ingredients'])}. "
        f"Diet: {recipe['diet']}. "
        f"Cooking time: {recipe['cook_time']} minutes."
        for recipe in recipes
    ]

    keys = [
        hashlib.sha256(
            f"{EMBED_MODEL}:{text}".encode()
        ).hexdigest()
        for text in texts
    ]

    missing_keys = []
    missing_texts = []

    for key, text in zip(keys, texts):
        if key not in cache:
            missing_keys.append(key)
            missing_texts.append(text)

    if missing_texts:

        vectors = generate_embeddings(missing_texts)

        for key, vector in zip(missing_keys, vectors):
            cache[key] = vector

        with open(CACHE_PATH, "w") as file:
            json.dump(cache, file)

    return [cache[key] for key in keys]


# Calculate cosine similarity
def cosine_similarity(a, b):

    a = np.array(a)
    b = np.array(b)

    denominator = np.linalg.norm(a) * np.linalg.norm(b)

    if denominator == 0:
        return 0.0

    return float(np.dot(a, b) / denominator)


# Combine ranking scores
def rank_recipes(user_input, candidates):

    if not candidates:
        return []

    recipe_vectors = get_recipe_embeddings(candidates)
    query_vector = generate_embeddings([user_input])[0]

    ranked = []

    for recipe, vector in zip(candidates, recipe_vectors):

        similarity = cosine_similarity(query_vector, vector)

        semantic_score = (similarity + 1) / 2

        final_score = (
            0.5 * recipe["pantry_score"]
            + 0.5 * semantic_score
        )

        ranked.append({
            **recipe,
            "semantic_score": semantic_score,
            "final_score": final_score
        })

    ranked.sort(
        key=lambda recipe: -recipe["final_score"]
    )

    return ranked
