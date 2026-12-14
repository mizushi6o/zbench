"""L3（回復）タスク用の障害注入。

「lookup_user の1回目の呼び出しだけタイムアウトさせる」といった指定をし、
モデルが再試行・方針変更で完了できるかを見る。
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass

FAULT_MESSAGES = {
    "timeout": "ERROR: TimeoutError: upstream did not respond within 30s",
    "error": "ERROR: 503 Service Unavailable",
    "empty": "[]",
}


@dataclass(frozen=True)
class Fault:
    tool: str
    on_call: int = 1  # そのツールの何回目の呼び出しで起こすか（1始まり）
    kind: str = "timeout"  # "timeout" | "error" | "empty"
    message: str | None = None  # 指定すれば既定の文言を置き換える

    def text(self) -> str:
        return self.message or FAULT_MESSAGES[self.kind]


class FaultInjector:
    def __init__(self, faults: list[Fault]):
        for f in faults:
            if f.kind not in FAULT_MESSAGES:
                raise ValueError(f"未知の障害種別: {f.kind}")
        self._faults = list(faults)
        self._counts: Counter[str] = Counter()
        self.fired: list[dict] = []

    def check(self, tool_name: str) -> Fault | None:
        """正しい呼び出しが実行される直前に呼ぶ。該当すれば Fault を返す。"""
        self._counts[tool_name] += 1
        n = self._counts[tool_name]
        for f in self._faults:
            if f.tool == tool_name and f.on_call == n:
                self.fired.append({"tool": tool_name, "call_no": n, "kind": f.kind})
                return f
        return None
