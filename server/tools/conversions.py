"""Instant <5ms kitchen, workshop, unit conversion, tip, and safe arithmetic helper."""

from __future__ import annotations

import ast
import operator
import re
from typing import Any

_FRACTIONS: dict[str, float] = {
    "a half": 0.5,
    "half a": 0.5,
    "half": 0.5,
    "a quarter": 0.25,
    "quarter": 0.25,
    "three quarters": 0.75,
    "a third": 1.0 / 3.0,
    "one third": 1.0 / 3.0,
    "two thirds": 2.0 / 3.0,
    "a": 1.0,
    "an": 1.0,
    "one": 1.0,
}

# Unit -> (category, factor to base unit: ml for volume, g for weight, mm for length)
_UNITS: dict[str, tuple[str, float, str]] = {
    # Volume -> ml
    "tsp": ("vol", 4.92892, "teaspoons"),
    "teaspoon": ("vol", 4.92892, "teaspoons"),
    "teaspoons": ("vol", 4.92892, "teaspoons"),
    "tbsp": ("vol", 14.7868, "tablespoons"),
    "tablespoon": ("vol", 14.7868, "tablespoons"),
    "tablespoons": ("vol", 14.7868, "tablespoons"),
    "fl oz": ("vol", 29.5735, "fluid ounces"),
    "fluid ounce": ("vol", 29.5735, "fluid ounces"),
    "fluid ounces": ("vol", 29.5735, "fluid ounces"),
    "cup": ("vol", 236.588, "cups"),
    "cups": ("vol", 236.588, "cups"),
    "pint": ("vol", 473.176, "pints"),
    "pints": ("vol", 473.176, "pints"),
    "quart": ("vol", 946.353, "quarts"),
    "quarts": ("vol", 946.353, "quarts"),
    "gallon": ("vol", 3785.41, "gallons"),
    "gallons": ("vol", 3785.41, "gallons"),
    "ml": ("vol", 1.0, "milliliters"),
    "milliliter": ("vol", 1.0, "milliliters"),
    "milliliters": ("vol", 1.0, "milliliters"),
    "l": ("vol", 1000.0, "liters"),
    "liter": ("vol", 1000.0, "liters"),
    "liters": ("vol", 1000.0, "liters"),
    # Weight -> g
    "g": ("wt", 1.0, "grams"),
    "gram": ("wt", 1.0, "grams"),
    "grams": ("wt", 1.0, "grams"),
    "kg": ("wt", 1000.0, "kilograms"),
    "kilogram": ("wt", 1000.0, "kilograms"),
    "kilograms": ("wt", 1000.0, "kilograms"),
    "oz": ("wt", 28.3495, "ounces"),
    "ounce": ("wt", 28.3495, "ounces"),
    "ounces": ("wt", 28.3495, "ounces"),
    "lb": ("wt", 453.592, "pounds"),
    "lbs": ("wt", 453.592, "pounds"),
    "pound": ("wt", 453.592, "pounds"),
    "pounds": ("wt", 453.592, "pounds"),
    # Length -> mm
    "mm": ("len", 1.0, "millimeters"),
    "millimeter": ("len", 1.0, "millimeters"),
    "millimeters": ("len", 1.0, "millimeters"),
    "cm": ("len", 10.0, "centimeters"),
    "centimeter": ("len", 10.0, "centimeters"),
    "centimeters": ("len", 10.0, "centimeters"),
    "m": ("len", 1000.0, "meters"),
    "meter": ("len", 1000.0, "meters"),
    "meters": ("len", 1000.0, "meters"),
    "in": ("len", 25.4, "inches"),
    "inch": ("len", 25.4, "inches"),
    "inches": ("len", 25.4, "inches"),
    "ft": ("len", 304.8, "feet"),
    "foot": ("len", 304.8, "feet"),
    "feet": ("len", 304.8, "feet"),
    "yd": ("len", 914.4, "yards"),
    "yard": ("len", 914.4, "yards"),
    "yards": ("len", 914.4, "yards"),
    "mi": ("len", 1609344.0, "miles"),
    "mile": ("len", 1609344.0, "miles"),
    "miles": ("len", 1609344.0, "miles"),
    "km": ("len", 1000000.0, "kilometers"),
    "kilometer": ("len", 1000000.0, "kilometers"),
    "kilometers": ("len", 1000000.0, "kilometers"),
    # Temperature (special formula)
    "f": ("temp", 1.0, "Fahrenheit"),
    "fahrenheit": ("temp", 1.0, "Fahrenheit"),
    "c": ("temp", 1.0, "Celsius"),
    "celsius": ("temp", 1.0, "Celsius"),
}

_UNIT_ALT = "|".join(sorted((re.escape(u) for u in _UNITS), key=len, reverse=True))
_NUM_ALT = r"(?:\d+\s+\d+/\d+|\d+/\d+|\d+(?:\.\d+)?|a\s+half|half\s+a|half|a\s+quarter|quarter|three\s+quarters|a\s+third|one\s+third|two\s+thirds|a|an|one)"

_CONVERT_RE = re.compile(
    rf"^(?:please\s+)?(?:convert\s+|what(?:'s| is)\s+)?(?P<val>{_NUM_ALT})\s*(?:degrees?\s+)?(?P<u1>{_UNIT_ALT})\s+(?:to|in|into)\s+(?:degrees?\s+)?(?P<u2>{_UNIT_ALT})[?!.]*$",
    re.IGNORECASE,
)
_HOW_MANY_RE = re.compile(
    rf"^how\s+many\s+(?P<u2>{_UNIT_ALT})\s+(?:are\s+)?in\s+(?P<val>{_NUM_ALT})\s+(?:of\s+a\s+)?(?P<u1>{_UNIT_ALT})[?!.]*$",
    re.IGNORECASE,
)
_TIP_RE = re.compile(
    r"^(?:what(?:'s| is)\s+(?:an?\s+)?)?(?P<pct>\d+(?:\.\d+)?)\s*(?:%|percent)\s+(?P<kind>tip\s+on|of)\s+\$?(?P<amt>\d+(?:\.\d+)?)\s*(?:dollars?)?[?!.]*$",
    re.IGNORECASE,
)
_MATH_RE = re.compile(
    r"^(?:what(?:'s| is)\s+|calculate\s+)?(?P<expr>[\d\s.+\-*/()]+|[\d.]+\s*(?:plus|minus|times|multiplied\s+by|divided\s+by)\s*[\d.]+)[?!.]*$",
    re.IGNORECASE,
)


def _parse_number(raw: str) -> float | None:
    s = " ".join(raw.lower().split()).strip()
    if s in _FRACTIONS:
        return _FRACTIONS[s]
    if " " in s and "/" in s:
        whole, frac = s.split(" ", 1)
        num, den = frac.split("/", 1)
        return float(whole) + float(num) / float(den)
    if "/" in s:
        num, den = s.split("/", 1)
        return float(num) / float(den)
    try:
        return float(s)
    except ValueError:
        return None


def _fmt(v: float) -> str:
    if abs(v - round(v)) < 0.005:
        return str(int(round(v)))
    return f"{v:.2f}".rstrip("0").rstrip(".")


def convert_value(val: float, u1: str, u2: str) -> tuple[float, str] | None:
    k1, k2 = u1.lower().strip(), u2.lower().strip()
    if k1 not in _UNITS or k2 not in _UNITS:
        return None
    c1, f1, _ = _UNITS[k1]
    c2, f2, label2 = _UNITS[k2]
    if c1 != c2:
        return None
    if c1 == "temp":
        if k1.startswith("f") and k2.startswith("c"):
            return (val - 32.0) * 5.0 / 9.0, "degrees Celsius"
        if k1.startswith("c") and k2.startswith("f"):
            return (val * 9.0 / 5.0) + 32.0, "degrees Fahrenheit"
        return val, f"degrees {label2}"
    return (val * f1) / f2, label2


_SAFE_OPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
}


def _safe_eval(node: ast.AST) -> float:
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
        return float(node.value)
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
        val = _safe_eval(node.operand)
        return val if isinstance(node.op, ast.UAdd) else -val
    if isinstance(node, ast.BinOp) and type(node.op) in _SAFE_OPS:
        return _SAFE_OPS[type(node.op)](_safe_eval(node.left), _safe_eval(node.right))
    raise ValueError("unsupported expression")


def try_convert_or_math(text: str) -> dict[str, Any] | None:
    """Evaluate unit conversions, tips/percentages, or simple arithmetic deterministically."""
    s = " ".join((text or "").strip().split())
    if not s:
        return None

    m = _CONVERT_RE.match(s) or _HOW_MANY_RE.match(s)
    if m:
        val = _parse_number(m.group("val"))
        if val is None:
            return None
        conv = convert_value(val, m.group("u1"), m.group("u2"))
        if conv is None:
            return None
        out, unit_label = conv
        return {
            "kind": "convert",
            "value": round(out, 4),
            "reply": f"{_fmt(val)} {m.group('u1')} is {_fmt(out)} {unit_label}.",
        }

    m_tip = _TIP_RE.match(s)
    if m_tip:
        pct = float(m_tip.group("pct"))
        amt = float(m_tip.group("amt"))
        part = amt * pct / 100.0
        if "tip" in m_tip.group("kind").lower():
            total = amt + part
            return {
                "kind": "tip",
                "value": round(part, 2),
                "total": round(total, 2),
                "reply": f"A {_fmt(pct)} percent tip on ${amt:.2f} is ${part:.2f}, for a total of ${total:.2f}.",
            }
        return {
            "kind": "percent",
            "value": round(part, 4),
            "reply": f"{_fmt(pct)} percent of {_fmt(amt)} is {_fmt(part)}.",
        }

    m_math = _MATH_RE.match(s)
    if m_math:
        expr = m_math.group("expr").lower()
        expr = re.sub(r"\bplus\b", "+", expr)
        expr = re.sub(r"\bminus\b", "-", expr)
        expr = re.sub(r"\b(?:times|multiplied\s+by)\b", "*", expr)
        expr = re.sub(r"\bdivided\s+by\b", "/", expr)
        if not any(op in expr for op in ("+", "-", "*", "/")):
            return None
        try:
            tree = ast.parse(expr, mode="eval")
            val = _safe_eval(tree.body)
        except (SyntaxError, ValueError, ZeroDivisionError):
            return None
        return {"kind": "math", "value": val, "reply": f"That's {_fmt(val)}."}

    return None
