"""The word lists that decide targets, read from data/targeting.toml (+ the user's own copy). No lists in code."""
from __future__ import annotations

import functools

from ..config import load_layered


@functools.cache
def cfg() -> dict:
    return load_layered("targeting.toml")


def words(key: str) -> list[str]:
    return list(cfg()["words"][key])


def match(key: str):
    return cfg()["match"][key]
