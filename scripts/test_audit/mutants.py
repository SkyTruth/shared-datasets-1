"""The seven mutation operators, applied to statements inside function bodies.

swap comparison, swap and/or, negate condition, raise to pass, return None, flip boolean, integer plus one.
Each mutant is a byte-range replacement in one product file. A test covers a mutant when it executes any line of
the innermost enclosing statement header (the whole statement for simple statements).
"""
from __future__ import annotations

import ast

SWAP = {ast.Eq: "!=", ast.NotEq: "==", ast.Lt: ">=", ast.GtE: "<", ast.Gt: "<=", ast.LtE: ">", ast.In: "not in",
        ast.NotIn: "in", ast.Is: "is not", ast.IsNot: "is"}
OPERATORS = ("compare", "boolop", "negate", "raise", "return", "bool", "int")


def candidates(source: str) -> list[dict]:
    """Every mutation site in function bodies, with its byte span and covering line range."""
    tree = ast.parse(source)
    data = source.encode()
    starts = [0]
    for line in source.splitlines(keepends=True):
        starts.append(starts[-1] + len(line.encode()))

    def span(node):
        return starts[node.lineno - 1] + node.col_offset, starts[node.end_lineno - 1] + node.end_col_offset

    parents = {id(child): node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
    inside = {id(child) for node in ast.walk(tree) if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
              for statement in node.body for child in ast.walk(statement)}

    def header(node) -> tuple[int, int]:
        while not isinstance(node, (ast.stmt, ast.ExceptHandler, ast.match_case)):
            node = parents[id(node)]
        if isinstance(node, ast.match_case):
            return node.pattern.lineno, max(node.pattern.lineno, node.body[0].lineno - 1)
        first = min([node.lineno] + [decorator.lineno for decorator in getattr(node, "decorator_list", [])])
        body = getattr(node, "body", None)
        if isinstance(body, list) and body:
            return first, max(first, body[0].lineno - 1)
        return first, node.end_lineno or first

    sites = []
    for node in ast.walk(tree):
        if id(node) not in inside:
            continue
        edit = None
        if isinstance(node, ast.Compare) and len(node.ops) == 1 and type(node.ops[0]) in SWAP:
            start, end = span(node.left)[1], span(node.comparators[0])[0]
            if not any(mark in data[start:end].decode() for mark in "()#\n"):
                edit = node.lineno, "compare", start, end, f" {SWAP[type(node.ops[0])]} "
        elif isinstance(node, ast.BoolOp) and len(node.values) == 2:
            start, end = span(node.values[0])[1], span(node.values[1])[0]
            joiner = data[start:end].decode().strip()
            if joiner in ("and", "or"):
                edit = node.lineno, "boolop", start, end, " or " if joiner == "and" else " and "
        elif isinstance(node, (ast.If, ast.While, ast.IfExp)):
            start, end = span(node.test)
            edit = node.test.lineno, "negate", start, end, f"(not ({data[start:end].decode()}))"
        elif isinstance(node, ast.Raise):
            start, end = span(node)
            edit = node.lineno, "raise", start, end, "pass" + "\n" * data[start:end].count(b"\n")
        elif (isinstance(node, ast.Return) and node.value is not None and node.value.lineno == node.lineno
              and not (isinstance(node.value, ast.Constant) and node.value.value is None)):
            start, end = span(node.value)
            edit = node.lineno, "return", start, end, "None" + "\n" * data[start:end].count(b"\n")
        elif isinstance(node, ast.Constant) and isinstance(node.value, bool):
            start, end = span(node)
            edit = node.lineno, "bool", start, end, str(not node.value)
        elif isinstance(node, ast.Constant) and type(node.value) is int and 0 <= node.value <= 1000:
            start, end = span(node)
            if data[start:end].isdigit():
                edit = node.lineno, "int", start, end, str(node.value + 1)
        if edit is not None:
            line, operator, start, end, replacement = edit
            first, last = header(node)
            sites.append({"line": line, "operator": operator, "start": start, "end": end, "replacement": replacement,
                          "first": first, "last": last})
    return sorted(sites, key=lambda site: (site["start"], site["operator"]))


def body_lines(source: str) -> set[int]:
    """Lines of statements inside function bodies; import-time lines belong to no single test."""
    lines: set[int] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for statement in node.body:
                lines.update(range(statement.lineno, (statement.end_lineno or statement.lineno) + 1))
    return lines
