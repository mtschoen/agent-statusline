"""Verify Opus 5.6 and Sonnet 5.6 turn costs: input, output, 5m and 1h cache
writes, and 0.05x cache reads.

Kept apart from verify_model_pricing.py, which is at the file-size limit.
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from statusline_lib.cost import _cost_for_turn

_USAGE = {
    "input_tokens": 100_000,
    "output_tokens": 20_000,
    "cache_read_input_tokens": 500_000,
    "cache_creation_input_tokens": 100_000,
    "cache_creation": {
        "ephemeral_5m_input_tokens": 40_000,
        "ephemeral_1h_input_tokens": 60_000,
    },
}

_EXPECTED_USD = (
    (("claude-opus-5-6", "claude-opus-5.6", "claude-opus-5-6[1m]"), 1.58),
    (("claude-sonnet-5-6", "claude-sonnet-5.6", "claude-sonnet-5-6[1m]"), 0.79),
)


def check(failures):
    for models, expected in _EXPECTED_USD:
        for model in models:
            actual = _cost_for_turn(_USAGE, model)
            if abs(actual - expected) > 1e-9:
                failures.append(f"{model}: got {actual!r}, expected {expected!r}")


def main():
    failures = []
    check(failures)
    if failures:
        for failure in failures:
            print(f"FAIL: {failure}")
        sys.exit(1)
    print("OK: Opus 5.6 and Sonnet 5.6 price accurately")


if __name__ == "__main__":
    main()
