"""IZO Source Format and local consistency verification for generated source code.

This is an audit format, not a claim of blockchain submission or invisible installation.
"""

from __future__ import annotations

import ast
import hashlib
import json
import math
import re
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Dict, Iterable, List, Optional


@dataclass
class IzoSourceFormat:
    version: str = "1.0.0"
    timestamp: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    kappa: float = 0.0
    R: float = 6.0
    Phi: float = 0.0
    context: Dict = field(default_factory=dict)
    generated_code: str = ""
    intersection: Dict = field(default_factory=dict)
    errors: List[Dict] = field(default_factory=list)
    fixes: List[Dict] = field(default_factory=list)
    verified_code: str = ""
    i2_status: bool = False
    integrity: float = 0.0

    def to_json(self) -> str:
        return json.dumps(asdict(self), indent=2, ensure_ascii=False)

    def to_izo_hash(self) -> str:
        first = hashlib.sha256(self.to_json().encode("utf-8")).digest()
        return hashlib.sha256(first).hexdigest()

    def is_verified(self) -> bool:
        unresolved = [e for e in self.errors if not e.get("resolved", False)]
        return (
            self.kappa >= 0.3
            and self.integrity >= 0.3
            and bool(self.verified_code)
            and not unresolved
        )


class IzoCodeProcessor:
    """Extract project/generated consistency, classify differences and apply limited safe fixes."""

    def __init__(self, kappa_min: float = 0.3, c_max: float = 0.8):
        if not 0 <= kappa_min <= 1:
            raise ValueError("kappa_min must be within 0 and 1")
        if not 0 <= c_max <= 1:
            raise ValueError("c_max must be within 0 and 1")
        self.kappa_min = kappa_min
        self.c_max = c_max

    def process(self, generated_code: str, project_context: Dict) -> IzoSourceFormat:
        if not isinstance(generated_code, str):
            raise ValueError("generated_code must be a string")
        if not isinstance(project_context, dict):
            raise ValueError("project_context must be a dictionary")

        result = IzoSourceFormat(generated_code=generated_code, context=project_context)
        k2 = self._extract_context(project_context)
        k1 = self._extract_generated(generated_code)
        result.kappa = self._compute_kappa(k1, k2)
        result.Phi = result.kappa
        result.intersection = self._intersect(k1, k2)
        result.errors = self._classify_errors(k1, k2)

        if result.kappa < 0.2:
            result.errors.append({
                "type": "E_CONTEXT",
                "item": "whole_generated_code",
                "severity": 10,
                "frequency": 1,
                "cost": 10,
                "priority": 100,
                "resolved": False,
            })
            result.fixes.append({
                "type": "reject",
                "reason": f"Kappa {result.kappa:.3f} is below 0.2",
            })
            result.verified_code = ""
        else:
            fixed_code = generated_code
            for error in sorted(result.errors, key=lambda e: e["priority"], reverse=True):
                fix = self._apply_fix(fixed_code, error)
                if fix:
                    fixed_code = fix["code"]
                    error["resolved"] = True
                    result.fixes.append(fix)
            result.verified_code = fixed_code

        result.integrity = self._compute_integrity(result)
        result.i2_status = result.is_verified()
        result.R = self._compute_r(result)
        return result

    def _extract_context(self, ctx: Dict) -> Dict:
        return {
            "types": set(ctx.get("types", [])),
            "architecture": set(ctx.get("architecture", [])),
            "security": set(ctx.get("security", [])),
            "style": set(ctx.get("style", [])),
        }

    def _extract_generated(self, code: str) -> Dict:
        types = set(re.findall(r"\b[A-Z][A-Za-z0-9_]*\b", code))
        architecture = set(re.findall(r"\b(?:class|def|interface|module)\s+\w+", code))
        security = set(re.findall(r"\b(?:eval|exec|os\.system|subprocess\.run)\b", code))
        style = set(re.findall(r"\b[a-z_][A-Za-z0-9_]*\b", code))

        try:
            tree = ast.parse(code)
        except SyntaxError:
            architecture.add("SYNTAX_ERROR")
            types.add("SyntaxError")
        else:
            types.update(n.id for n in ast.walk(tree) if isinstance(n, ast.Name))
            architecture.update(n.name for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)))
            for node in ast.walk(tree):
                if isinstance(node, ast.Attribute):
                    if isinstance(node.value, ast.Name):
                        security.add(f"{node.value.id}.{node.attr}")
                elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                    if node.func.id in {"eval", "exec"}:
                        security.add(node.func.id)
        return {
            "types": types,
            "architecture": architecture,
            "security": security,
            "style": style,
        }

    def _compute_kappa(self, k1: Dict, k2: Dict) -> float:
        intersection = 0
        union = 0
        for key in ("types", "architecture", "security", "style"):
            s1 = set(k1[key])
            s2 = set(k2[key])
            intersection += len(s1 & s2)
            union += len(s1 | s2)
        return intersection / union if union else 0.0

    def _intersect(self, k1: Dict, k2: Dict) -> Dict:
        return {key: sorted(set(k1[key]) & set(k2[key]))
                for key in ("types", "architecture", "security", "style")}

    def _classify_errors(self, k1: Dict, k2: Dict) -> List[Dict]:
        result = []
        for key, error_type in (
            ("types", "E_T"), ("architecture", "E_A"),
            ("security", "E_S"), ("style", "E_C"),
        ):
            unknown = set(k1[key]) - set(k2[key])
            for item in sorted(unknown):
                if error_type == "E_A" and item == "SYNTAX_ERROR":
                    severity, cost = 10, 8
                elif error_type == "E_S":
                    severity, cost = 9, 3
                else:
                    severity, cost = 5, 5
                frequency = sum(item == candidate for candidate in k1[key])
                priority = severity * max(1, frequency) * cost
                result.append({
                    "type": error_type,
                    "item": item,
                    "severity": severity,
                    "frequency": max(1, frequency),
                    "cost": cost,
                    "priority": priority,
                    "resolved": False,
                })
        return result

    def _apply_fix(self, code: str, error: Dict) -> Optional[Dict]:
        if error["type"] != "E_S":
            return None
        dangerous = error["item"]
        safe_map = {"eval": "ast.literal_eval"}
        if dangerous not in safe_map:
            return None
        return {
            "type": "substitution",
            "original": dangerous,
            "replacement": safe_map[dangerous],
            "code": code.replace(dangerous, safe_map[dangerous]),
        }

    def _compute_integrity(self, result: IzoSourceFormat) -> float:
        unresolved = sum(not e.get("resolved", False) for e in result.errors)
        if result.kappa < self.kappa_min:
            return 0.0
        return min(result.kappa, 1 - unresolved / 100, 1.0)

    def _compute_r(self, result: IzoSourceFormat) -> float:
        operations = len(result.fixes) + len(result.errors) + 1
        complexity = max(1.0, len(result.errors) * 0.5 + 1)
        return 5 + math.log2(operations / complexity)
