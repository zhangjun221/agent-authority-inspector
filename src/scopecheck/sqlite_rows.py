"""Optional decoder for the flat Python row representation used by mcp-server-sqlite."""

import ast
import math


def scalar(node):
    if isinstance(node, ast.Constant):
        v = node.value
        if v is None or type(v) in (str, bytes, int) or type(v) is float and math.isfinite(v):
            return v
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
        if isinstance(node.operand, ast.Constant) and type(node.operand.value) in (int, float):
            return -scalar(node.operand)
    raise ValueError


def parse_rows(text):
    if len(text) > 262144 or not text.startswith("[") or not text.endswith("]"):
        return None
    try:
        tree = ast.parse(text, mode="eval").body
        if not isinstance(tree, ast.List):
            return None
        rows = []
        for node in tree.elts:
            if not isinstance(node, ast.Dict):
                return None
            row = {}
            for k, v in zip(node.keys, node.values):
                key = scalar(k)
                if type(key) != str or key in row:
                    return None
                row[key] = scalar(v)
            rows.append(row)
        # Accept only the exact flat repr produced by the service. No expressions or SQL evaluation.
        return rows if repr(rows) == text else None
    except (TypeError, ValueError, OverflowError, RecursionError, SyntaxError):
        return None
