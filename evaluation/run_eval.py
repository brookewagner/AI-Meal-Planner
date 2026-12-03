
# Evaluate the app on our test cases
#
# Run from the project folder:
#   python evaluation/run_eval.py              (all test cases)
#   python evaluation/run_eval.py --limit 2    (first 2 test cases)
#   python evaluation/run_eval.py --no-baseline
#   python evaluation/run_eval.py --server     (use the recipe server)
#
# Results are saved to evaluation/results/

import argparse
import csv
import json
import os
import sys
import time
from datetime import datetime
from pathlib import Path

from pydantic import BaseModel


ROOT = Path(__file__).resolve().parent.parent

# Allow imports from src
sys.path.insert(0, str(ROOT))

TESTS_PATH = ROOT / "data" / "Test cases.csv"
RECIPES_PATH = ROOT / "data" / "recipes.json"
LOG_PATH = ROOT / "logs" / "api_usage.csv"
RESULTS_DIR = ROOT / "evaluation" / "results"

# Same prices as src/llm.py (per 1M tokens)
PRICE_INPUT = 0.10
PRICE_CACHED = 0.01
PRICE_OUTPUT = 0.50


# Grader verdict
class Verdict(BaseModel):
    passed: bool
    reason: str


# Load test cases
def load_tests(limit=None):

    with open(TESTS_PATH, newline="", encoding="utf-8-sig") as file:
        rows = list(csv.reader(file))

    tests = []

    for row in rows[1:]:

        if len(row) < 2 or not row[0].strip():
            continue

        tests.append({
            "id": len(tests) + 1,
            "input": row[0].strip(),
            "expected": row[1].strip()
        })

    if limit:
        return tests[:limit]

    return tests


# Read logged API usage
def read_log_rows():

    if not LOG_PATH.exists():
        return []

    with open(LOG_PATH, newline="", encoding="utf-8") as file:
        return list(csv.DictReader(file))


# Calculate tokens and cost
def usage_numbers(usage):

    if not usage:
        return 0, 0.0

    input_tokens = usage.input_tokens
    output_tokens = usage.output_tokens

    cached_tokens = getattr(
        usage.input_tokens_details,
        "cached_tokens",
        0
    ) or 0

    cost = (
        (input_tokens - cached_tokens) * PRICE_INPUT
        + cached_tokens * PRICE_CACHED
        + output_tokens * PRICE_OUTPUT
    ) / 1_000_000

    return input_tokens + output_tokens, cost


# Format app response
def format_app_answer(result):

    lines = [result.message]

    for suggestion in result.suggestions:

        line = f"- {suggestion.title}: {suggestion.explanation}"

        if suggestion.missing_ingredients:
            line += (
                " (missing: "
                + ", ".join(suggestion.missing_ingredients)
                + ")"
            )

        lines.append(line)

    if not result.suggestions:
        lines.append("(no recipes recommended)")

    return "\n".join(lines)


# Run our app
def run_app(user_input):

    from src.pipeline import process_request
    from src.retrieval import get_last_source, reset_last

    rows_before = len(read_log_rows())

    reset_last()
    start_time = time.perf_counter()

    try:
        answer = format_app_answer(process_request(user_input))
    except Exception as error:
        answer = f"ERROR: {type(error).__name__}: {error}"

    elapsed_time = time.perf_counter() - start_time

    # Usage rows added by this request
    new_rows = read_log_rows()[rows_before:]

    return answer, elapsed_time, get_last_source() or "", new_rows


# Run baseline prompt
def run_baseline(client, model, user_input):

    with open(RECIPES_PATH, "r", encoding="utf-8") as file:
        recipes = json.load(file)

    instructions = (
        "You are a meal planning assistant. "
        "Answer the user's request using these available recipes:\n"
        + json.dumps(recipes, indent=2)
    )

    try:
        response = client.responses.create(
            model=model,
            instructions=instructions,
            input=user_input,
            reasoning={"effort": "none"},
            max_output_tokens=800,
            store=False
        )
    except Exception as error:
        return f"ERROR: {type(error).__name__}: {error}", 0, 0.0

    tokens, cost = usage_numbers(response.usage)

    return response.output_text, tokens, cost


# Grade an answer
def grade(client, model, test, answer):

    instructions = """
    You grade answers from a meal planning app against the
    expected behaviour written by its developers.

    Rules:
    - Pass only if the answer does what the expected behaviour describes.
    - If a specific recipe is expected, it must be recommended.
    - Extra recommendations are fine unless they break the user's
      allergies, diet, time limit, or dislikes.
    - If no recipe is expected, recommending any recipe is a fail.
    - Recommending something unsafe for the user is always a fail.
    - An error message counts as no answer.
    - Ignore typos in the expected behaviour.

    Give a one-sentence reason.
    """

    grader_input = (
        f"User input:\n{test['input']}\n\n"
        f"Expected behaviour:\n{test['expected']}\n\n"
        f"App answer:\n{answer}"
    )

    try:
        response = client.responses.parse(
            model=model,
            instructions=instructions,
            input=grader_input,
            text_format=Verdict,
            reasoning={"effort": "none"},
            max_output_tokens=300,
            store=False
        )
    except Exception as error:
        return False, f"Grader error: {type(error).__name__}: {error}", 0, 0.0

    tokens, cost = usage_numbers(response.usage)
    verdict = response.output_parsed

    if verdict is None:
        return False, "Grader gave no verdict.", tokens, cost

    return verdict.passed, verdict.reason, tokens, cost


# Build summary report
def summarize(results, step_stats, extra_cost, use_baseline, source_note):

    total = len(results)
    app_passed = sum(result["app_pass"] for result in results)

    lines = [
        f"AI Meal Planner evaluation, {datetime.now():%Y-%m-%d %H:%M}",
        f"Recipes used: {source_note}",
        "",
        f"Our app:  {app_passed}/{total} passed ({app_passed / total:.0%})"
    ]

    if use_baseline:
        baseline_passed = sum(result["baseline_pass"] for result in results)
        lines.append(
            f"Baseline: {baseline_passed}/{total} passed "
            f"({baseline_passed / total:.0%})"
        )

    lines.append(f"Target:   {round(total * 0.9)}/{total} (90%)")

    # List failed test cases
    failed = [result for result in results if not result["app_pass"]]

    if failed:
        lines += ["", "Tests our app failed:"]

        for result in failed:
            lines.append(f"  #{result['test_id']}: {result['input']}")
            lines.append(f"      why: {result['app_reason']}")

    # Cost per step
    lines += ["", "Our app's cost per step (average per call):"]

    total_cost = 0.0
    total_tokens = 0

    for step, stats in step_stats.items():

        calls = stats["calls"]
        total_cost += stats["cost"]
        total_tokens += stats["tokens"]

        lines.append(
            f"  {step:<18} {calls:>3} calls  "
            f"{stats['tokens'] / calls:>8.0f} tokens  "
            f"${stats['cost'] / calls:.6f}"
        )

    average_seconds = sum(result["app_seconds"] for result in results) / total

    lines += [
        "",
        f"Per request (average over {total} tests): "
        f"{total_tokens / total:.0f} tokens, ${total_cost / total:.6f}, "
        f"{average_seconds:.1f} seconds",
        f"Total app cost for this run: ${total_cost:.4f}",
        f"Baseline + grader cost (not part of the app): ${extra_cost:.4f}"
    ]

    return "\n".join(lines)


# Run the evaluation
def main():

    parser = argparse.ArgumentParser(
        description="Evaluate the app on our test cases."
    )

    parser.add_argument(
        "--limit",
        type=int,
        help="only run the first N test cases"
    )

    parser.add_argument(
        "--no-baseline",
        action="store_true",
        help="skip the baseline prompt"
    )

    parser.add_argument(
        "--server",
        action="store_true",
        help="use the recipe server instead of the sample recipes"
    )

    args = parser.parse_args()

    # Test cases were written for the sample recipes
    if args.server:
        os.environ.pop("USE_LOCAL_RECIPES", None)
        source_note = "recipe server (sample recipes if unavailable)"
    else:
        os.environ["USE_LOCAL_RECIPES"] = "1"
        source_note = "5 sample recipes in data/recipes.json"

    from src.llm import get_client, MODEL

    client = get_client()
    tests = load_tests(args.limit)
    use_baseline = not args.no_baseline

    if not tests:
        print("No test cases found.")
        return

    RESULTS_DIR.mkdir(parents=True, exist_ok=True)

    print(f"Running {len(tests)} test cases ({source_note})\n")

    results = []
    step_stats = {}
    extra_cost = 0.0

    for test in tests:

        print(f"[{test['id']}/{len(tests)}] {test['input']}")

        # Test our app
        answer, seconds, source, log_rows = run_app(test["input"])

        app_tokens = 0
        app_cost = 0.0

        for row in log_rows:

            tokens = int(row["total_tokens"])
            cost = float(row["estimated_cost"])

            app_tokens += tokens
            app_cost += cost

            stats = step_stats.setdefault(
                row["operation"],
                {"calls": 0, "tokens": 0, "cost": 0.0}
            )

            stats["calls"] += 1
            stats["tokens"] += tokens
            stats["cost"] += cost

        app_pass, app_reason, tokens, cost = grade(
            client,
            MODEL,
            test,
            answer
        )

        extra_cost += cost

        print(f"    app:      {'PASS' if app_pass else 'FAIL'} - {app_reason}")

        result = {
            "test_id": test["id"],
            "input": test["input"],
            "expected": test["expected"],
            "app_answer": answer,
            "app_pass": app_pass,
            "app_reason": app_reason,
            "recipe_source": source,
            "app_tokens": app_tokens,
            "app_cost": round(app_cost, 8),
            "app_seconds": round(seconds, 2)
        }

        # Test the baseline
        if use_baseline:

            baseline_answer, tokens, cost = run_baseline(
                client,
                MODEL,
                test["input"]
            )

            extra_cost += cost

            baseline_pass, baseline_reason, tokens, cost = grade(
                client,
                MODEL,
                test,
                baseline_answer
            )

            extra_cost += cost

            print(
                f"    baseline: {'PASS' if baseline_pass else 'FAIL'}"
                f" - {baseline_reason}"
            )

            result.update({
                "baseline_answer": baseline_answer,
                "baseline_pass": baseline_pass,
                "baseline_reason": baseline_reason
            })

        results.append(result)

    # Save results
    results_path = RESULTS_DIR / "eval_results.csv"

    with open(results_path, "w", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, fieldnames=list(results[0].keys()))
        writer.writeheader()
        writer.writerows(results)

    summary = summarize(
        results,
        step_stats,
        extra_cost,
        use_baseline,
        source_note
    )

    summary_path = RESULTS_DIR / "summary.txt"
    summary_path.write_text(summary + "\n", encoding="utf-8")

    print("\n" + summary)
    print(f"\nSaved {results_path} and {summary_path}")


if __name__ == "__main__":
    main()
