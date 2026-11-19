
import csv
from pathlib import Path
from datetime import datetime, timezone


LOG_PATH = (
    Path(__file__).resolve().parent.parent
    / "logs"
    / "api_usage.csv"
)


# Log API usage
def log_usage(
    operation,
    model,
    input_tokens,
    output_tokens,
    cached_tokens,
    latency,
    cost
):

    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)

    file_exists = LOG_PATH.exists()

    with open(LOG_PATH, "a", newline="", encoding="utf-8") as file:

        writer = csv.writer(file)

        if not file_exists:
            writer.writerow([
                "timestamp",
                "operation",
                "model",
                "input_tokens",
                "output_tokens",
                "cached_tokens",
                "total_tokens",
                "latency_seconds",
                "estimated_cost"
            ])

        writer.writerow([
            datetime.now(timezone.utc).isoformat(),
            operation,
            model,
            input_tokens,
            output_tokens,
            cached_tokens,
            input_tokens + output_tokens,
            round(latency, 4),
            round(cost, 8)
        ])
