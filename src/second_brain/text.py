"""글자를 검색용 조각으로 바꾸는 규칙. 색인과 질문이 같은 규칙을 쓴다."""

import re
import unicodedata

# 기호를 떼면 뜻이 사라지는 이름은 자르기 전에 낱말로 바꿔 둔다
_SYMBOL_NAMES = (
    (re.compile(r"(?<![a-z0-9])c\+\+"), " cplusplus "),
    (re.compile(r"(?<![a-z0-9])c#"), " csharp "),
    (re.compile(r"(?<![a-z0-9])f#"), " fsharp "),
    (re.compile(r"(?:(?<![a-z0-9])|(?<=\basp))\.net(?![a-z0-9])"), " dotnet "),
)


def normalize(text: str) -> str:
    t = unicodedata.normalize("NFC", text).lower()
    for pattern, name in _SYMBOL_NAMES:
        t = pattern.sub(name, t)
    return t


def pieces(text: str) -> list[str]:
    """한글은 띄어쓰기를 무시하고 두 글자씩, 영어와 숫자는 단어 그대로."""
    t = normalize(text)
    out = re.findall(r"[a-z0-9]+", t)
    for run in re.split(r"[^가-힣\s]+", t):
        joined = re.sub(r"\s+", "", run)
        if len(joined) > 1:
            out += [joined[i:i + 2] for i in range(len(joined) - 1)]
        elif joined:
            out.append(joined)
    return out


def prefix(word: str) -> str:
    """앞부분 일치에 쓸 꼴. porter는 deployed와 deployment를 다른 말로 봐서 여기서 어미를 뗀다."""
    return re.sub(r"(?<=[a-z]{4})(?:ing|ed|s)$", "", word)
