"""
Structured Output Reliability Layer.
Implements Module 28: JSON extraction, schema validation, repair prompt, retry, and fallback.
"""

import json
import re
from typing import Any, Dict, Optional, Type, TypeVar
from pydantic import BaseModel, ValidationError

T = TypeVar("T", bound=BaseModel)


def extract_json_candidate(raw_text: str) -> str:
    """
    Extracts JSON from markdown code blocks or finds the largest balanced JSON object/array.
    """
    if not raw_text:
        return ""
    
    text = raw_text.strip()
    
    # Strip <think> ... </think> or <reasoning> ... </reasoning> blocks if present
    text = re.sub(r"<(think|reasoning)>[\s\S]*?</\1>", "", text, flags=re.IGNORECASE).strip()
    
    # 1. Check markdown fenced code blocks ```json ... ```
    json_block_match = re.search(r"```(?:json)?\s*([\s\S]*?)\s*```", text, re.IGNORECASE)
    if json_block_match:
        candidate = json_block_match.group(1).strip()
        if (candidate.startswith("{") and candidate.endswith("}")) or (
            candidate.startswith("[") and candidate.endswith("]")
        ):
            return candidate

    # 2. Find outermost balanced braces {...}
    start_brace = text.find("{")
    end_brace = text.rfind("}")
    if start_brace != -1 and end_brace != -1 and end_brace > start_brace:
        return text[start_brace : end_brace + 1]

    # 3. Find outermost balanced brackets [...]
    start_bracket = text.find("[")
    end_bracket = text.rfind("]")
    if start_bracket != -1 and end_bracket != -1 and end_bracket > start_bracket:
        return text[start_bracket : end_bracket + 1]

    return text


import ast

def repair_common_json_issues(json_str: str) -> str:
    """
    Attempts repairs on common LLM JSON syntax errors (trailing commas, single quotes, unescaped quotes).
    """
    s = json_str.strip()
    
    # Only repair complete containers. Never turn a cut-off response into a partial success.
    if not s.startswith(("{", "[")) or not s.endswith(("}", "]")):
        raise ValueError("Incomplete structured response")
    # Try ast.literal_eval if it is a python dict literal (single quotes, True/False)
    try:
        py_obj = ast.literal_eval(s)
        if isinstance(py_obj, (dict, list)):
            return json.dumps(py_obj)
    except Exception:
        pass
    
    # Remove trailing commas before closing braces/brackets
    s = re.sub(r",\s*([\}\]])", r"\1", s)
    
    # Replace single quotes with double quotes
    s = re.sub(r"\'([a-zA-Z0-9_\-]+)\'\s*:", r'"\1":', s)
    s = re.sub(r":\s*\'([^\']*)\'", r': "\1"', s)
    
    # Fix boolean/null literals
    s = re.sub(r"\bTrue\b", "true", s)
    s = re.sub(r"\bFalse\b", "false", s)
    s = re.sub(r"\bNone\b", "null", s)
    
    return s


def parse_and_validate_json(raw_text: str, schema: Type[T]) -> T:
    """
    Attempts to extract, repair, parse and validate JSON against a Pydantic schema.
    Raises ValueError or ValidationError if parsing fails.
    """
    # Only fix syntax inside a complete response. Do not close a cut-off container
    # or accept a balanced prefix when later fields could have been lost.
    candidate = extract_json_candidate(raw_text)
    stripped = raw_text.strip()
    if (not candidate or not candidate.startswith(("{", "["))
            or (stripped.startswith(("{", "[")) and stripped != candidate)):
        raise ValueError("Missing or incomplete structured response")

    def unique_fields(pairs):
        result = dict(pairs)
        if len(result) != len(pairs):
            raise ValueError("Duplicate structured response field")
        return result

    try:
        data = json.loads(candidate, object_pairs_hook=unique_fields)
    except json.JSONDecodeError:
        try:
            repaired = repair_common_json_issues(candidate)
            data = json.loads(repaired, object_pairs_hook=unique_fields)
        except ValueError:
            raise ValueError("Incomplete structured response") from None
    return schema.model_validate(data)


def parse_float_safe(val: Any, default: float = 0.5) -> float:
    """
    Normalize explicit percentages and unit fractions. Reject ambiguous scales.
    """
    if val is None:
        return default
    if isinstance(val, bool):
        raise ValueError("Ambiguous score. Supply a fraction or explicit percentage.")
    val_str = str(val).strip().lower()
    if val_str in ("very high", "critical"):
        return 0.95
    if val_str in ("high", "severe", "major", "strong"):
        return 0.8
    if val_str in ("medium", "moderate", "normal", "average"):
        return 0.5
    if val_str in ("low", "minor", "weak"):
        return 0.2
    if val_str in ("very low", "negligible", "minimal"):
        return 0.05
    if isinstance(val, (int, float)) and 0 <= val <= 1:
        return float(val)
    try:
        match = re.fullmatch(r"([+]?(?:\d+(?:\.\d*)?|\.\d+))\s*(%|percent)?", val_str)
        if match:
            number = float(match[1]) / (100 if match[2] else 1)
            if 0 <= number <= 1:
                return number
    except OverflowError:
        pass
    raise ValueError("Ambiguous score. Supply a fraction or explicit percentage.")
