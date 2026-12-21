"""Text utilities: stats, transforms, JSON path access, math evaluation, time."""
from __future__ import annotations

import ast
import json
import math
import operator
import re
import unicodedata
from datetime import datetime
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .core import mcp

_MAX_MAGNITUDE = 1e100

_BINARY_OPERATORS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
}
_UNARY_OPERATORS = {ast.UAdd: operator.pos, ast.USub: operator.neg}
_CONSTANTS = {"pi": math.pi, "e": math.e}


def _evaluate_math(node: ast.AST, depth: int = 0) -> int | float:
    if depth > 32:
        raise ValueError("Expression is too deeply nested.")

    if isinstance(node, ast.Constant) and type(node.value) in (int, float):
        result = node.value
    elif isinstance(node, ast.Name) and node.id in _CONSTANTS:
        result = _CONSTANTS[node.id]
    elif isinstance(node, ast.UnaryOp) and type(node.op) in _UNARY_OPERATORS:
        result = _UNARY_OPERATORS[type(node.op)](_evaluate_math(node.operand, depth + 1))
    elif isinstance(node, ast.BinOp) and type(node.op) in _BINARY_OPERATORS:
        left = _evaluate_math(node.left, depth + 1)
        right = _evaluate_math(node.right, depth + 1)
        if isinstance(node.op, ast.Pow) and abs(right) > 100:
            raise ValueError("Exponent magnitude must not exceed 100.")
        result = _BINARY_OPERATORS[type(node.op)](left, right)
    else:
        raise ValueError("Only numeric literals, pi, e, and basic arithmetic are supported.")

    if abs(result) > _MAX_MAGNITUDE or (
        isinstance(result, float) and not math.isfinite(result)
    ):
        raise ValueError("The result is outside the supported numeric range.")
    return result


@mcp.tool()
def text_stats(text: str) -> dict[str, int]:
    """Return character, word, line, and UTF-8 byte counts for text."""
    return {
        "characters": len(text),
        "words": len(text.split()),
        "lines": len(text.splitlines()) if text else 0,
        "utf8_bytes": len(text.encode("utf-8")),
    }


@mcp.tool()
def transform_text(
    text: str,
    operation: Literal["upper", "lower", "trim", "slug", "replace"],
    search: str = "",
    replacement: str = "",
) -> str:
    """Transform text. The replace operation requires a non-empty search string."""
    if operation == "upper":
        return text.upper()
    if operation == "lower":
        return text.lower()
    if operation == "trim":
        return text.strip()
    if operation == "slug":
        ascii_text = (
            unicodedata.normalize("NFKD", text)
            .encode("ascii", "ignore")
            .decode("ascii")
            .lower()
        )
        return re.sub(r"-+", "-", re.sub(r"[^a-z0-9]+", "-", ascii_text)).strip("-")
    if not search:
        raise ValueError("The search argument must not be empty for replace.")
    return text.replace(search, replacement)


def _parse_json_path(path: str) -> list[str | int]:
    if not path:
        return []

    parts: list[str | int] = []
    index = 0
    need_key = True
    while index < len(path):
        if path[index] == ".":
            if need_key:
                raise ValueError(f"Invalid JSON path near position {index}.")
            need_key = True
            index += 1
            continue
        if path[index] == "[":
            end = path.find("]", index + 1)
            if end == -1 or (need_key and parts):
                raise ValueError(f"Invalid JSON path near position {index}.")
            token = path[index + 1 : end]
            if not token.isdecimal():
                raise ValueError("Array indexes in JSON paths must be non-negative integers.")
            parts.append(int(token))
            index = end + 1
            need_key = False
            continue

        if not need_key:
            raise ValueError(f"Expected '.' or '[' near position {index}.")
        end = index
        while end < len(path) and path[end] not in ".[":
            if path[end] == "]":
                raise ValueError(f"Invalid JSON path near position {end}.")
            end += 1
        parts.append(path[index:end])
        index = end
        need_key = False

    if need_key:
        raise ValueError("JSON path must not end with '.'.")
    return parts


@mcp.tool()
def json_get(json_text: str, path: str = "") -> dict[str, object]:
    """Parse JSON and return the value at a dot/index path, e.g. users[0].name.

    An empty path returns the complete parsed JSON value.
    """
    value: object = json.loads(json_text)
    for part in _parse_json_path(path):
        if isinstance(part, int):
            if not isinstance(value, list):
                raise ValueError(f"Cannot use array index {part} on a non-array value.")
            if part >= len(value):
                raise ValueError(f"Array index {part} is out of range.")
            value = value[part]
        else:
            if not isinstance(value, dict):
                raise ValueError(f"Cannot access key {part!r} on a non-object value.")
            if part not in value:
                raise ValueError(f"JSON key {part!r} was not found.")
            value = value[part]
    return {"value": value}


@mcp.tool()
def calculate(expression: str) -> dict[str, int | float]:
    """Evaluate basic arithmetic safely; supports +, -, *, /, //, %, **, pi, and e."""
    if len(expression) > 256:
        raise ValueError("Expression must be 256 characters or fewer.")
    try:
        tree = ast.parse(expression, mode="eval")
    except SyntaxError as exc:
        raise ValueError("Invalid arithmetic expression.") from exc
    try:
        return {"result": _evaluate_math(tree.body)}
    except (OverflowError, ZeroDivisionError) as exc:
        raise ValueError(f"Invalid arithmetic operation: {exc}") from exc


@mcp.tool()
def current_time(timezone: str = "UTC") -> dict[str, str]:
    """Return the current time in an IANA timezone, such as UTC or Europe/Paris."""
    try:
        zone = ZoneInfo(timezone)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ValueError(f"Unknown IANA timezone: {timezone}") from exc
    now = datetime.now(zone)
    return {"timezone": timezone, "iso8601": now.isoformat(), "utc_offset": str(now.utcoffset())}