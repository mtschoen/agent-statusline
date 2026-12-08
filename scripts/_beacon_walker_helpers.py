"""Shared helpers for the verify_beacon_*.py walker-dependent verifiers."""

import re

_ANSI = re.compile(r"\[[0-9;]*m")
TEXT_ENCODING = "utf-8"


def strip_ansi(text):
    return _ANSI.sub("", text) if text else text


class SpawnRecorder:
    def __init__(self):
        self.calls = []

    def __call__(self, kind, argument):
        self.calls.append((kind, argument))
        return True
