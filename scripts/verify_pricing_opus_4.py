"""Verify which model ids reach the Claude Opus 4 and 4.1 price row: hyphen and
dot forms with an optional tier word price at 15 / 75, while Opus 4.5 and later
and look-alike ids stay on the Opus family row (5 / 25).

Kept apart from verify_model_pricing.py, which is at the file-size limit.
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from statusline_lib.cost import _price_row

_OPUS_4_ROW = (15.0, 75.0, 0.1)
_OPUS_FAMILY_ROW = (5.0, 25.0, 0.1)

_OPUS_4_IDS = (
    "claude-opus-4",
    "claude-opus-4-1",
    "claude-opus-4.1",
    "claude-opus-4-thinking",
    "claude-opus-4-1-thinking",
    "claude-opus-4.1-thinking",
    "claude-opus-4.1-low",
    "claude-opus-4.1-medium",
    "claude-opus-4-1-high",
    "Claude-Opus-4.1-Thinking",
    "claude-opus-4[1m]",
    "claude-opus-4.1[1m]",
    "claude-opus-4.1-thinking[1m]",
    "claude-opus-4-20250514",
    "claude-opus-4@20250514",
    "claude-opus-4-1-20250805-thinking",
    "us.anthropic.claude-opus-4-1-20250805-v1:0",
)

_OPUS_FAMILY_IDS = (
    "claude-opus-4-5",
    "claude-opus-4-6",
    "claude-opus-4.5",
    "claude-opus-4.10",
    "claude-opus-4-1-5",
    "claude-opus-40",
    "claude-opus-4-thinkingx",
    "claude-opus-4-1x",
    "claude-opus-4-thinking-high",
    "claude-opus-4.5-thinking",
    "claude-opus-4.6-high",
)


def check(failures):
    for models, expected in (
        (_OPUS_4_IDS, _OPUS_4_ROW),
        (_OPUS_FAMILY_IDS, _OPUS_FAMILY_ROW),
    ):
        for model in models:
            actual = _price_row(model)
            if actual != expected:
                failures.append(f"{model}: got {actual!r}, expected {expected!r}")


def main():
    failures = []
    check(failures)
    if failures:
        for failure in failures:
            print(f"FAIL: {failure}")
        sys.exit(1)
    print("OK: Opus 4 and 4.1 id forms price at their own row")


if __name__ == "__main__":
    main()
