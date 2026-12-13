"""Find quoted passages in untrusted text, pairing quotation marks strictly in order.

Used to verify that every quotation in model output appears verbatim in its source, so the
scan must not be fooled: there is no minimum length (a short quotation cannot shift the
pairing of the next one), nesting is tracked, and text whose marks do not pair up returns
``None`` (the caller treats it as unverifiable, never as quotation-free). Recognized marks:
straight and full-width double quotes, curly double quotes, low-9 and guillemets, and single
quotes. An apostrophe between two letters or digits ("agency's") is not a quotation mark,
nor is a closing single quote with nothing open (a plural possessive, "agencies' bids").
"""

_TOGGLES = frozenset({'"', "＂"})  # the same mark opens and closes
_OPENERS = {"“": "”", "„": "“”", "«": "»"}
_CLOSERS = frozenset({"”", "»"})
_SINGLE_OPEN = frozenset({"'", "‘"})
_SINGLE_CLOSE = "'’"


def _alnum_at(text: str, index: int) -> bool:
    return 0 <= index < len(text) and text[index].isalnum()


def _single(text: str, index: int, stack: list[tuple[str, int]]) -> str:
    """What a single quote at ``index`` does: 'open', 'close' or 'ignore' (an apostrophe)."""
    before, after = _alnum_at(text, index - 1), _alnum_at(text, index + 1)
    if before and after:
        return "ignore"
    if stack and text[index] in stack[-1][0] and stack[-1][0] == _SINGLE_CLOSE:
        return "close" if index > 0 and not text[index - 1].isspace() else "ignore"
    following = index + 1 < len(text) and not text[index + 1].isspace()
    if text[index] in _SINGLE_OPEN and not before and following:
        return "open"
    return "ignore"


def _action(text: str, index: int, stack: list[tuple[str, int]]) -> str | None:
    """'open', 'close' or 'ignore' for the character at ``index``; None if it cannot pair."""
    char = text[index]
    if stack and char in stack[-1][0] and stack[-1][0] != _SINGLE_CLOSE:
        return "close"
    if char in _TOGGLES or char in _OPENERS:
        return "open"
    if char in _CLOSERS:
        return None  # a closing mark with nothing (or something else) open
    if char in _SINGLE_OPEN or char in _SINGLE_CLOSE:
        return _single(text, index, stack)
    return "ignore"


def _closers(char: str) -> str:
    if char in _TOGGLES:
        return char
    return _OPENERS.get(char, _SINGLE_CLOSE)


def quoted_passages(text: str) -> list[str] | None:
    """Every quoted passage (inner ones included), in order of closing; None if the
    quotation marks do not pair up."""
    passages: list[str] = []
    stack: list[tuple[str, int]] = []  # (marks that close it, index of the opening mark)
    for index in range(len(text)):
        action = _action(text, index, stack)
        if action is None:
            return None
        if action == "open":
            stack.append((_closers(text[index]), index))
        elif action == "close":
            _marks, start = stack.pop()
            passages.append(text[start + 1 : index])
    return None if stack else passages
