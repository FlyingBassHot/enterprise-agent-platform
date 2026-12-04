"""Deterministic arithmetic calculator.

Only literal numbers, parentheses and the basic operators are accepted. This is
deliberately not an expression evaluator with names or function calls: the tool
must be safe to expose to every agent.
"""

from __future__ import annotations

import ast
import math
import operator
from typing import Any

from app.core.contracts import ToolContext
from app.core.exceptions import ToolError

_MAX_EXPRESSION_CHARS = 256
_BINOPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
}


def _evaluate(node: ast.AST) -> float:
    if isinstance(node, ast.Expression):
        return _evaluate(node.body)
    if isinstance(node, ast.Constant):
        value = node.value
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ToolError("Only numbers are allowed in expressions")
        return value
    if isinstance(node, ast.UnaryOp):
        operand = _evaluate(node.operand)
        if isinstance(node.op, ast.UAdd):
            return +operand
        if isinstance(node.op, ast.USub):
            return -operand
        raise ToolError("Unsupported unary operator")
    if isinstance(node, ast.BinOp):
        operation = _BINOPS.get(type(node.op))
        if operation is None:
            raise ToolError("Unsupported binary operator")
        left = _evaluate(node.left)
        right = _evaluate(node.right)
        if isinstance(node.op, ast.Pow) and abs(right) > 100:
            raise ToolError("Exponent is too large (maximum absolute value is 100)")
        try:
            result = operation(left, right)
        except ZeroDivisionError as exc:
            raise ToolError("Division by zero") from exc
        except OverflowError as exc:
            raise ToolError("Result is too large") from exc
        try:
            finite = math.isfinite(float(result))
        except (OverflowError, ValueError) as exc:
            raise ToolError("Result is not a finite number") from exc
        if not finite:
            raise ToolError("Result is not a finite number")
        return result
    raise ToolError("Unsupported expression")


async def calculator_tool(
    arguments: dict[str, Any], ctx: ToolContext
) -> dict[str, Any]:
    expression = str(arguments.get("expression") or "").strip()
    if not expression:
        raise ToolError("expression is required")
    if len(expression) > _MAX_EXPRESSION_CHARS:
        raise ToolError(f"expression is limited to {_MAX_EXPRESSION_CHARS} characters")
    try:
        tree = ast.parse(expression, mode="eval")
    except SyntaxError as exc:
        raise ToolError(f"Invalid expression: {exc.msg}") from exc
    result = _evaluate(tree)
    if isinstance(result, float) and result.is_integer():
        result = int(result)
    return {"expression": expression, "result": result}


__all__ = ["calculator_tool"]
