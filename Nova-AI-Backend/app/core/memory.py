"""Nova Memory limits and normalization, defined once and imported everywhere."""

MAX_MEMORY_CHARS = 40
MAX_MEMORIES = 30
MAX_MEMORY_ID = 2_147_483_647  # int4 max: larger ids make Postgres raise
# Cap on the memory lines in the system prompt: 30 lines of "#<id>: " + text + newline, ids up to 7 digits.
MAX_MEMORY_BLOCK_CHARS = MAX_MEMORIES * (MAX_MEMORY_CHARS + len("#9999999: ") + 1)


def normalize_memory(text):
    """Collapse all whitespace (newlines included) to single spaces so a memory stays one line.

    Non-printable characters (NUL etc.) are dropped: Postgres rejects NUL in text.

    Non-strings pass through untouched so validation can reject them.
    """
    if not isinstance(text, str):
        return text
    if len(text) > MAX_MEMORY_CHARS * 8:  # cheap guard: the loop below is O(n) on the event loop
        raise ValueError("too long")
    return " ".join("".join(c for c in text if c.isprintable() or c.isspace()).split())
