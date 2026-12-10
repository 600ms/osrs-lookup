"""The Bucket query API: a Lua query builder, and structured flags that compile to it."""

import re

from osrs_lookup.errors import UsageError

# Table and field names are plain identifiers, so only validated text ever reaches a query.
IDENTIFIER = re.compile(r"^[a-z_][a-z0-9_]*$")

_WHERE = re.compile(r"^\s*([A-Za-z_][A-Za-z0-9_]*)\s*(>=|<=|!=|<>|=|>|<|LIKE)\s*(.*?)\s*$", re.I)
_NUMBER = re.compile(r"^-?\d+(\.\d+)?$")
_ORDER_BY = re.compile(r"^\s*([A-Za-z_][A-Za-z0-9_]*)\s*(?::\s*(asc|desc))?\s*$", re.I)
_JOIN = re.compile(
    r"^\s*([A-Za-z_][A-Za-z0-9_]*)\s*,\s*([A-Za-z_][A-Za-z0-9_.]*)\s*=\s*([A-Za-z_][A-Za-z0-9_.]*)\s*$"
)
_PAGE_NAME = re.compile(r"['\"]page_name['\"]")
# A quoted literal that follows a comma, with its escapes still in place.
_NEXT_LITERAL = re.compile(r"\s*,\s*(['\"])((?:[^'\"\\]|\\.)*)\1")
_OPERATORS = frozenset({"=", "==", "!=", "<>", ">", ">=", "<", "<=", "LIKE"})

_LUA_ESCAPES = str.maketrans({"\\": "\\\\", "'": "\\'", "\n": "\\n", "\r": "\\r"})


def lua_string(value: str) -> str:
    return "'" + value.translate(_LUA_ESCAPES) + "'"


def lua_value(raw: str) -> str:
    """Numbers go unquoted; everything else becomes an escaped string literal."""
    stripped = raw.strip()
    if _NUMBER.match(stripped):
        return stripped
    if len(stripped) >= 2 and stripped[0] == stripped[-1] and stripped[0] in "\"'":
        stripped = stripped[1:-1]
    return lua_string(stripped)


def parse_where(text: str) -> tuple[str, str, str]:
    """``item_id=377`` and ``high_alch>=1000`` become (field, operator, Lua value)."""
    match = _WHERE.match(text)
    if not match:
        raise UsageError(
            f"cannot read the condition {text!r}: use FIELD=VALUE, or FIELD with one of "
            "!=, >, >=, <, <=, LIKE"
        )
    field, operator, value = match.groups()
    operator = "!=" if operator == "<>" else operator.upper()
    return field.lower(), operator, lua_value(value)


def parse_order_by(text: str) -> tuple[str, str]:
    match = _ORDER_BY.match(text)
    if not match:
        raise UsageError(f"cannot read the order {text!r}: use FIELD or FIELD:asc or FIELD:desc")
    field, direction = match.groups()
    return field.lower(), (direction or "asc").upper()


def parse_join(text: str) -> tuple[str, str, str]:
    """``infobox_monster,name=monster.name`` joins a table on two fields."""
    match = _JOIN.match(text)
    if not match:
        raise UsageError(
            f"cannot read the join {text!r}: use TABLE,FIELD=FIELD, for example "
            "other_table,other_table.item_id=item_id"
        )
    table, left, right = match.groups()
    return table.lower(), left.lower(), right.lower()


def _check_name(kind: str, name: str) -> str:
    if not IDENTIFIER.match(name):
        raise UsageError(
            f"{kind} names may use only lowercase letters, digits and underscores: {name!r}"
        )
    return name


def build_query(
    *,
    table: str,
    select: tuple[str, ...] = (),
    wheres: tuple[str, ...] = (),
    category: str | None = None,
    joins: tuple[str, ...] = (),
    order_by: str | None = None,
    limit: int | None = None,
    offset: int | None = None,
) -> str:
    """Compile structured flags into the query language the wiki documents."""
    if not select:
        raise UsageError("a structured query needs --select with at least one field")
    _check_name("table", table)
    parts = [f"bucket({lua_string(table)})"]
    parts.append(".select(" + ",".join(lua_string(_check_name("field", f)) for f in select) + ")")
    for where in wheres:
        field, operator, value = parse_where(where)
        parts.append(
            f".where({lua_string(_check_name('field', field))},{lua_string(operator)},{value})"
        )
    if category:
        parts.append(f".where({lua_string(category)})")
    for join in joins:
        joined, left, right = parse_join(join)
        parts.append(
            f".join({lua_string(_check_name('table', joined))},"
            f"{lua_string(left)},{lua_string(right)})"
        )
    if order_by:
        field, direction = parse_order_by(order_by)
        parts.append(f".orderBy({lua_string(_check_name('field', field))},{lua_string(direction)})")
    if limit is not None:
        parts.append(f".limit({int(limit)})")
    if offset is not None:
        parts.append(f".offset({int(offset)})")
    parts.append(".run()")
    return "".join(parts)


def _literal_after(query: str, position: int) -> tuple[str, int] | None:
    """The quoted string literal that follows position, and where it ends."""
    match = _NEXT_LITERAL.match(query, position)
    if match is None:
        return None
    return re.sub(r"\\(.)", r"\1", match.group(2)), match.end()


def page_name_in_query(query: str) -> str | None:
    """The one page a query names, when it names exactly one.

    A condition on ``page_name`` counts only when it is an equality: ``page_name != 'X'``
    excludes a page and names none.

    Used only to choose the fallback when the structured source fails: a lookup tied to a
    single wiki page can be answered from that page instead.
    """
    names: set[str] = set()
    for match in _PAGE_NAME.finditer(query):
        first = _literal_after(query, match.end())
        if first is None:
            continue
        value, end = first
        if value in _OPERATORS:  # the three-argument form: field, operator, value
            second = _literal_after(query, end) if value in ("=", "==") else None
            if second is None:
                continue
            value = second[0]
        names.add(value)
    return next(iter(names)) if len(names) == 1 else None


def is_error(data: object) -> bool:
    return isinstance(data, dict) and "error" in data and "bucket" not in data


def error_message(data: object) -> str:
    if isinstance(data, dict):
        return str(data.get("error", "the structured table API returned no rows"))
    return "the structured table API returned an unexpected result"


def rows(data: object) -> list[dict]:
    if not isinstance(data, dict) or not isinstance(data.get("bucket"), list):
        return []
    return [row for row in data["bucket"] if isinstance(row, dict)]


__all__ = [
    "build_query",
    "error_message",
    "is_error",
    "lua_string",
    "page_name_in_query",
    "rows",
]
