"""CSV cells a spreadsheet won't run as a formula, for every CSV PerchTail
writes (the audit log export, app/api/audit.py, and the access report,
app/access_report.py): usernames, display names, paths and user agents
come from outside."""

# A cell starting with one of these, after any leading whitespace, is read as
# a formula by spreadsheet programs, which also take the full-width forms
# (U+FF1D, U+FF0B, U+FF0D, U+FF20) for the ASCII ones.
FORMULA_PREFIXES = ("=", "+", "-", "@", "＝", "＋", "－", "＠")
# A cell starting with one of these is refused as is: a spreadsheet may drop
# it and read what follows as a formula.
CONTROL_PREFIXES = ("\t", "\r", "\n")
# What a spreadsheet skips before it looks for a formula character.
LEADING_SPACE = " \t\r\n 　"


def safe_cell(value) -> str:
    """A CSV cell that a spreadsheet won't run: one starting with a tab, a
    carriage return or a line feed, or with a formula character (ASCII or
    full-width) after any leading whitespace, gets a leading `'`."""
    text = "" if value is None else str(value)
    if text.startswith(CONTROL_PREFIXES) or text.lstrip(LEADING_SPACE).startswith(FORMULA_PREFIXES):
        return "'" + text
    return text
