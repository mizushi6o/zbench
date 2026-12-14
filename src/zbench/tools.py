"""ツールの定義と、モデルが出したツール呼び出しの検証。"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Callable

from jsonschema import Draft202012Validator


class ToolError(Exception):
    """ツールが「正常に失敗した」ことを表す。メッセージはそのままモデルに返す。"""


@dataclass
class Tool:
    name: str
    description: str
    parameters: dict[str, Any]
    func: Callable[..., Any]

    def __post_init__(self) -> None:
        # 定義にない引数（でっち上げ）を検出するため、既定で追加の引数を禁止する
        self.parameters = {"additionalProperties": False, **self.parameters}
        self._validator = Draft202012Validator(self.parameters)

    def spec(self) -> dict[str, Any]:
        return {
            "type": "function",
            "function": {"name": self.name, "description": self.description, "parameters": self.parameters},
        }

    def validate(self, args: dict[str, Any]) -> list[str]:
        return sorted(e.message for e in self._validator.iter_errors(args))


class ToolRegistry:
    def __init__(self, tools: list[Tool]):
        names = [t.name for t in tools]
        if len(names) != len(set(names)):
            raise ValueError(f"ツール名が重複しています: {names}")
        self._tools = {t.name: t for t in tools}

    def specs(self) -> list[dict[str, Any]]:
        return [t.spec() for t in self._tools.values()]

    def get(self, name: str | None) -> Tool | None:
        return self._tools.get(name) if name else None

    def names(self) -> list[str]:
        return list(self._tools)


# 呼び出しが不正だった理由の分類（集計のキーになる）
MALFORMED_JSON = "malformed_json"  # 引数がJSONとして読めない
UNKNOWN_TOOL = "unknown_tool"  # 存在しないツール名
SCHEMA_ERROR = "schema_error"  # 型違い・必須引数の欠落・定義にない引数


@dataclass
class ParsedCall:
    call_id: str
    name: str | None
    raw_arguments: Any
    args: dict[str, Any] | None
    error_kind: str | None
    error_detail: str | None


def parse_call(tc: dict[str, Any], registry: ToolRegistry, fallback_id: str) -> ParsedCall:
    fn = tc.get("function") or {}
    name = fn.get("name")
    raw = fn.get("arguments")
    call_id = tc.get("id") or fallback_id

    if isinstance(raw, dict):
        args: Any = raw
    else:
        try:
            args = json.loads(raw) if raw not in (None, "") else {}
        except (TypeError, ValueError) as e:
            return ParsedCall(call_id, name, raw, None, MALFORMED_JSON, str(e))
    if not isinstance(args, dict):
        return ParsedCall(call_id, name, raw, None, MALFORMED_JSON, "引数がオブジェクトではありません")

    tool = registry.get(name)
    if tool is None:
        return ParsedCall(call_id, name, raw, args, UNKNOWN_TOOL, f"ツール '{name}' は存在しません")

    errors = tool.validate(args)
    if errors:
        return ParsedCall(call_id, name, raw, args, SCHEMA_ERROR, "; ".join(errors))
    return ParsedCall(call_id, name, raw, args, None, None)


def to_text(value: Any) -> str:
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False)
