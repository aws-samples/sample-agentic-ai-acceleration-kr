"""Read-only enforcement shared by all backends.

Blocking writes in one place means every backend — and the raw-Cypher tool —
inherits the same guarantee. This is defense in depth alongside the database's
own read-only credentials/endpoint.
"""

from __future__ import annotations

import re

# Mutating clauses that must never reach the database. Matched as whole words
# so that identifiers like ``created_at`` or ``dataset`` do not trip the guard.
_WRITE_CLAUSES = (
    "CREATE",
    "DELETE",
    "DETACH",
    "SET",
    "MERGE",
    "REMOVE",
    "DROP",
    "CALL",  # blocks apoc/gds procedures that can mutate; read paths use MATCH
    "LOAD",
    "FOREACH",
)

_WRITE_RE = re.compile(
    r"\b(" + "|".join(_WRITE_CLAUSES) + r")\b",
    re.IGNORECASE,
)

# Comments and quoted literals are PROSE, not clauses. The model annotates its
# Cypher ("// drop that filter", "// set the scope to tier 1") and searches free
# text ("runbook for a DELETE storm"), so scanning the raw string rejects valid
# read-only queries with an error naming a clause the query does not contain —
# which derails the agent. We blank these regions before matching. Blanking (not deleting) preserves offsets and cannot splice two
# fragments into a new keyword, so the guard stays conservative: anything
# outside a comment/literal is still matched exactly as before.
_MASKABLE = re.compile(
    r"""
      /\*.*?\*/        # /* block comment */
    | //[^\n]*         # // line comment
    | --[^\n]*         # -- line comment (openCypher accepts this too)
    | '(?:\\.|[^'\\])*' # 'single-quoted literal'
    | "(?:\\.|[^"\\])*" # "double-quoted literal"
    """,
    re.DOTALL | re.VERBOSE,
)


def _strip_prose(query: str) -> str:
    """Blank out comments and string literals, preserving length."""
    return _MASKABLE.sub(lambda m: " " * len(m.group(0)), query)


# Keyword detection for ensure_row_limit, run on the prose-stripped query so a
# property such as ``credit_limit`` or a literal 'LIMIT' does not count.
_RETURN_RE = re.compile(r"\bRETURN\b", re.IGNORECASE)
_LIMIT_RE = re.compile(r"\bLIMIT\b", re.IGNORECASE)


class WriteQueryError(ValueError):
    """Raised when a query contains a write/mutating clause."""


def assert_read_only(query: str) -> None:
    """Raise :class:`WriteQueryError` if *query* contains a mutating clause.

    Comparison ignores case and requires whole-word matches so property names
    that merely contain a keyword substring are not rejected. Comments and
    quoted string literals are excluded from the scan — they are prose, not
    executable clauses (see ``_MASKABLE``).
    """
    match = _WRITE_RE.search(_strip_prose(query))
    if match:
        raise WriteQueryError(
            f"Write/procedure operations are not allowed. Found clause: "
            f"{match.group(1).upper()}"
        )


def ensure_row_limit(query: str, row_limit: int) -> str:
    """Append a ``LIMIT`` to a returning query that lacks one.

    Over-fetches by one row (``LIMIT row_limit + 1``) so the caller can detect
    real truncation: if ``row_limit + 1`` rows come back, more exist. The
    backend trims the extra row before returning. Queries that already carry
    their own ``LIMIT`` are left untouched.

    Prevents accidental full-result materialization at production scale.
    """
    code = _strip_prose(query)
    if _RETURN_RE.search(code) and not _LIMIT_RE.search(code):
        # New line, not a space: a query ending in a ``//`` comment would
        # otherwise swallow the appended LIMIT.
        return f"{query.rstrip().rstrip(';')}\nLIMIT {row_limit + 1}"
    return query.rstrip().rstrip(";")
