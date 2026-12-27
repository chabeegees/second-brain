"""용어 사전. 같은 뜻으로 함께 찾을 말의 묶음을 다룬다."""

import re
from collections.abc import Iterable
from functools import lru_cache
from importlib import resources

import yaml

from .text import normalize

# 한글 용어 뒤에는 조사 정도만 붙을 수 있다. '포트'가 '포트폴리오'에 걸리지 않게 한다
_PARTICLE = r"(?=(?:[가-힣]{0,2}|에서는|으로는|에서의|이라는)(?![가-힣]))"


@lru_cache(maxsize=1)
def builtin() -> tuple[tuple[str, ...], ...]:
    text = (resources.files(__package__) / "terms.yaml").read_text("utf8")
    return tuple(tuple(str(w) for w in group) for group in yaml.safe_load(text))


@lru_cache(maxsize=4096)
def _pattern(word: str) -> re.Pattern[str]:
    parts = normalize(word).split()
    body = r"\s*".join(re.escape(p) for p in parts)
    tail = _PARTICLE if re.search(r"[가-힣]$", parts[-1]) else r"(?![a-z0-9])"
    return re.compile(rf"(?<![a-z0-9가-힣]){body}{tail}")


def merge(groups: Iterable[Iterable[str]]) -> list[set[str]]:
    """같은 말이 든 묶음끼리 합친다."""
    merged: list[set[str]] = []
    for group in groups:
        new = {" ".join(normalize(w).split()) for w in group} - {""}
        rest = []
        for old in merged:
            if old & new:
                new |= old
            else:
                rest.append(old)
        merged = [*rest, new]
    return merged


def others(query: str, groups: Iterable[set[str]]) -> list[str]:
    """질문에 나온 말과 같은 묶음에 있지만 질문에는 없는 말."""
    text, found = normalize(query), []
    for group in groups:
        inside = {w for w in group if _pattern(w).search(text)}
        if inside:
            found += sorted(group - inside)
    return found
