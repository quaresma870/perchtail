"""Text fields of request bodies that are stored or looked up in the
database. Control characters have no place in a name, a host or a password,
and PostgreSQL can't store NUL at all, so they are refused with 422 before
anything reaches the database. Tab is allowed everywhere; line breaks only
in multi-line fields (descriptions, certificates). An unpaired surrogate,
which JSON can escape but UTF-8 can't write, is refused the same way."""

import re
from typing import Annotated

from pydantic import AfterValidator

# C0 controls and DEL, without tab, the line separators outside C0 that
# str.splitlines knows (NEL, LS, PS), and unpaired surrogates.
_SINGLE_LINE_CONTROLS = re.compile(r"[\x00-\x08\x0a-\x1f\x7f\x85\u2028\u2029\ud800-\udfff]")
# C0 controls and DEL, without tab, line feed and carriage return, and
# unpaired surrogates.
_MULTI_LINE_CONTROLS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\ud800-\udfff]")


def _single_line(value: str) -> str:
    if _SINGLE_LINE_CONTROLS.search(value):
        raise ValueError("must not contain control characters")
    return value


def has_line_break_or_control(value: str) -> bool:
    """True when `value` holds a control character or line separator that a
    single-line field refuses."""
    return _SINGLE_LINE_CONTROLS.search(value) is not None


def _multi_line(value: str) -> str:
    if _MULTI_LINE_CONTROLS.search(value):
        raise ValueError("must not contain control characters other than tabs and line breaks")
    return value


SingleLineText = Annotated[str, AfterValidator(_single_line)]
MultiLineText = Annotated[str, AfterValidator(_multi_line)]
