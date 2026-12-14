"""Small text helpers shared by the routers."""
import re

_SENTENCE_END = re.compile(r"(?<=[.!?])\s+(?=[A-Z\d“(])")
# a fragment ending in an initial ("K." of K. Hovnanian) or a title or
# company abbreviation is not the end of a sentence
_NOT_AN_END = re.compile(
    r"(?:^|[\s(])(?:[A-Z]|Mr|Mrs|Ms|Dr|St|Jr|Sr|Inc|Ltd|Co|Corp|No|vs|Rev|Hon|Gen|Lt|Col|Ave|Blvd|Rd)\.$")


def split_sentences(text: str) -> list[str]:
    out: list[str] = []
    for part in _SENTENCE_END.split(text.strip()):
        if out and _NOT_AN_END.search(out[-1]):
            out[-1] = f"{out[-1]} {part}"
        else:
            out.append(part)
    return out


def lead(text: str | None, n: int = 2) -> str | None:
    """The first n sentences of a summary."""
    if not text:
        return None
    return " ".join(split_sentences(text)[:n]) or None
