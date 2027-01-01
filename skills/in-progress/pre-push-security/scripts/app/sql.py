"""Tell whether a string that looks like SQL is really run as SQL."""

from __future__ import annotations

import ast
from collections.abc import Iterator


def is_executed(source: bytes, first: int, last: int) -> bool:
    """Whether the string in these lines reaches a call such as "execute", directly or through a variable.

    Only the function that holds the string is searched.
    """
    scope: ast.AST = ast.parse(source)
    for node in ast.walk(scope):  # The innermost function comes last.
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and _holds(node, first, last):
            scope = node
    arguments = list(_find_queries(scope))
    if any(_holds(argument, first, last) for argument in arguments):
        return True
    used = {_name(node) for argument in arguments for node in ast.walk(argument)}
    assigned = {
        _name(target)
        for node in ast.walk(scope)
        if isinstance(node, ast.Assign | ast.AnnAssign | ast.AugAssign | ast.NamedExpr) and _holds(node, first, last)
        for target in (node.targets if isinstance(node, ast.Assign) else [node.target])
    }
    return bool((used & assigned) - {""})


def _name(node: ast.AST) -> str:
    """Return the name of a variable, such as "query" or "self.query"."""
    return ast.unparse(node) if isinstance(node, ast.Name | ast.Attribute) else ""


def _holds(node: ast.AST, first: int, last: int) -> bool:
    start, end = getattr(node, "lineno", 0), getattr(node, "end_lineno", 0)
    return bool(start <= first and last <= end)


def _find_queries(scope: ast.AST) -> Iterator[ast.expr]:
    """Return the first argument of every call to execute(), executemany(), execute_async() and the like."""
    for node in ast.walk(scope):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr.startswith("execute"):
            yield from node.args[:1]
