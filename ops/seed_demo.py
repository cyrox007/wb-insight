"""Сухой прогон закреплённых синтетических фактов WB Insight (#251)."""

import argparse
import json
import os
from pathlib import Path

from ops.acceptance.demo_fixture import EXPECTED_SHA256, load_verified


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fixture", type=Path, required=True)
    parser.add_argument("--expected-sha", required=True)
    parser.add_argument("--dry-run", action="store_true", required=True)
    args = parser.parse_args()
    if os.environ.get("ALLOW_DEMO_SEED") != "true":
        parser.exit(2, "Сухой прогон требует ALLOW_DEMO_SEED=true.\n")
    if args.expected_sha != EXPECTED_SHA256:
        parser.exit(2, "Ожидаемый SHA-256 не совпадает с закреплённым набором.\n")
    try:
        # Import using the normal backend module path, but do not load database configuration.
        from services.demo.fact_projection import project_fixture

        days = project_fixture(load_verified(args.fixture))
    except (OSError, ValueError) as error:
        parser.exit(1, f"Демо-набор отклонён: {error}.\n")
    counts = {kind: sum(len(getattr(day, kind)) for day in days) for kind in ("orders", "sales", "reports")}
    print(json.dumps({"mode": "dry-run", "sha256": EXPECTED_SHA256, "daily_rows": len(days),
                      "projected_rows": counts, "db_writes": 0}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
