"""Render inline Markdown links while preserving balanced parentheses in destinations."""

import re
from collections.abc import Callable


_LABEL = re.compile(r"\[([^\[\]\n]+)\]\(")


def replace_inline_links(text: str, render: Callable) -> str:
    pieces = []
    start = 0
    for label in _LABEL.finditer(text):
        if label.start() < start:
            continue
        depth = 1
        for end in range(label.end(), len(text)):
            char = text[end]
            if char.isspace():
                break
            if char == "(":
                depth += 1
            elif char == ")":
                depth -= 1
                if depth == 0:
                    target = text[label.end():end]
                    replacement = render(label.group(1), target) if target else None
                    if replacement is not None:
                        pieces.extend([text[start:label.start()], replacement])
                        start = end + 1
                    break
    pieces.append(text[start:])
    return "".join(pieces)
