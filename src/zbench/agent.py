"""エージェントのループ本体。

モデルにツール定義を渡し、ツール呼び出しを検証・実行して結果を返す、を
モデルが呼び出しをやめる（＝最終回答を出す）か、上限ステップに達するまで繰り返す。
不正な呼び出しは実行せず、エラー内容をツール結果としてモデルに返す。
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from .client import ChatResult, InfraError, ModelSideError
from .faults import FaultInjector
from .task import Task
from .tools import ParsedCall, ToolError, ToolRegistry, parse_call, to_text

DEFAULT_SYSTEM_PROMPT = (
    "あなたは社内ITの作業を代行するエージェントです。"
    "与えられたツールだけを使って作業してください。"
    "作業が終わったら、ツールを呼ばずに結果を日本語で簡潔に報告してください。"
)

MAX_TOOL_RESULT_CHARS = 20_000

# 本来 tool_calls で出すべき呼び出しを本文に書いてしまったケースの検出用
_TEXT_TOOL_CALL = re.compile(r"<tool_call>|<\|tool_call|\"name\"\s*:\s*\"[A-Za-z_][\w-]*\"\s*,\s*\"arguments\"")


class ChatLike(Protocol):
    def chat(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None) -> ChatResult: ...


@dataclass
class AgentLimits:
    max_steps: int = 15


def looks_like_text_tool_call(content: str | None) -> bool:
    return bool(content) and bool(_TEXT_TOOL_CALL.search(content))


def run_agent(client: ChatLike, task: Task, workdir: Path, limits: AgentLimits | None = None) -> dict[str, Any]:
    """1タスクを1回実行し、判定前の記録（dict）を返す。"""
    limits = limits or AgentLimits()
    registry = ToolRegistry(task.build_tools(workdir))
    injector = FaultInjector(task.faults)
    tool_specs = registry.specs()

    messages: list[dict[str, Any]] = [
        {"role": "system", "content": task.system_prompt or DEFAULT_SYSTEM_PROMPT},
        {"role": "user", "content": task.prompt},
    ]
    steps: list[dict[str, Any]] = []
    calls: list[dict[str, Any]] = []
    seen_calls: set[str] = set()
    status = "max_steps"
    final_answer: str | None = None
    error: str | None = None
    text_tool_call = False
    t_start = time.perf_counter()

    for step_no in range(1, limits.max_steps + 1):
        try:
            res = client.chat(messages, tool_specs)
        except InfraError as e:
            status, error = "infra_error", str(e)
            break
        except ModelSideError as e:
            # モデルの出力が原因のサーバーエラー。ここで打ち切り、モデルの失敗として数える
            status, error = e.kind, e.detail
            break

        msg = res.message
        tool_calls = msg.get("tool_calls") or []
        content = msg.get("content")
        steps.append(
            {
                "step": step_no,
                "latency_s": round(res.latency_s, 3),
                "served_model": res.served_model,
                "finish_reason": res.finish_reason,
                "usage": res.usage,
                "timings": res.timings,
                "n_tool_calls": len(tool_calls),
                "content_chars": len(content or ""),
                "reasoning_chars": len(msg.get("reasoning_content") or ""),
            }
        )

        assistant: dict[str, Any] = {"role": "assistant", "content": content}
        if tool_calls:
            for i, tc in enumerate(tool_calls):
                tc.setdefault("id", f"call_{step_no}_{i}")
                tc.setdefault("type", "function")
            assistant["tool_calls"] = tool_calls
        messages.append(assistant)

        if not tool_calls:
            final_answer = content or ""
            text_tool_call = looks_like_text_tool_call(content)
            status = "finished" if final_answer.strip() else "empty_response"
            break

        for i, tc in enumerate(tool_calls):
            pc = parse_call(tc, registry, fallback_id=f"call_{step_no}_{i}")
            record, result_text = _execute(pc, registry, injector, seen_calls)
            record["step"] = step_no
            calls.append(record)
            messages.append({"role": "tool", "tool_call_id": pc.call_id, "content": result_text})

    invalid = [c for c in calls if c["error_kind"]]
    by_kind: dict[str, int] = {}
    for c in invalid:
        by_kind[c["error_kind"]] = by_kind.get(c["error_kind"], 0) + 1

    return {
        "status": status,
        "error": error,
        "final_answer": final_answer,
        "text_tool_call": text_tool_call,
        "n_steps": len(steps),
        "n_calls": len(calls),
        "n_valid_calls": len(calls) - len(invalid),
        "n_invalid_calls": len(invalid),
        "invalid_by_kind": by_kind,
        "n_repeated_calls": sum(1 for c in calls if c["repeated"]),
        "n_tool_errors": sum(1 for c in calls if c["tool_error"]),
        "faults_fired": injector.fired,
        "agent_wall_s": round(time.perf_counter() - t_start, 3),
        "steps": steps,
        "calls": calls,
        "messages": messages,
    }


def _execute(
    pc: ParsedCall, registry: ToolRegistry, injector: FaultInjector, seen: set[str]
) -> tuple[dict[str, Any], str]:
    key = json.dumps([pc.name, pc.args], ensure_ascii=False, sort_keys=True, default=str)
    repeated = key in seen
    seen.add(key)
    record: dict[str, Any] = {
        "id": pc.call_id,
        "name": pc.name,
        "arguments": pc.args if pc.args is not None else pc.raw_arguments,
        "error_kind": pc.error_kind,
        "error_detail": pc.error_detail,
        "repeated": repeated,
        "fault": None,
        "tool_error": False,
        "harness_crash": False,
        "result_preview": None,
        "duration_s": 0.0,
    }
    if pc.error_kind:
        text = f"ERROR: {pc.error_kind}: {pc.error_detail}"
        record["result_preview"] = text[:300]
        return record, text

    fault = injector.check(pc.name)  # type: ignore[arg-type]
    if fault is not None:
        record["fault"] = fault.kind
        text = fault.text()
        record["result_preview"] = text[:300]
        return record, text

    tool = registry.get(pc.name)
    assert tool is not None and pc.args is not None
    t0 = time.perf_counter()
    try:
        text = to_text(tool.func(**pc.args))
    except ToolError as e:
        record["tool_error"] = True
        text = f"ERROR: {e}"
    except Exception as e:  # ツール実装のバグ。モデルの失敗と区別するため印を付ける
        record["harness_crash"] = True
        text = f"ERROR: internal: {type(e).__name__}: {e}"
    record["duration_s"] = round(time.perf_counter() - t0, 4)
    if len(text) > MAX_TOOL_RESULT_CHARS:
        text = text[:MAX_TOOL_RESULT_CHARS] + "\n...(truncated)"
    record["result_preview"] = text[:300]
    return record, text
