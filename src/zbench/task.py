"""タスクの定義。

タスクファイル（Pythonファイル）にモジュール変数 TASKS = [Task(...), ...] を置く。
各実行は毎回新しい作業フォルダで行われ、setup → エージェント実行 → check の順に呼ばれる。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from .faults import Fault
from .tools import Tool


@dataclass
class CheckResult:
    passed: bool
    detail: str = ""


# check(作業フォルダ, モデルの最終回答, ツール呼び出しの記録) -> CheckResult
Checker = Callable[[Path, "str | None", "list[dict[str, Any]]"], CheckResult]


@dataclass
class Task:
    id: str
    level: str  # "L1" | "L2" | "L3"
    prompt: str
    build_tools: Callable[[Path], list[Tool]]
    check: Checker
    setup: Callable[[Path], None] | None = None
    optimal_calls: int | None = None  # 最短手順の呼び出し回数（余分な手数の計算用）
    faults: list[Fault] = field(default_factory=list)
    system_prompt: str | None = None  # 省略時はハーネス既定のシステムプロンプト
    tags: list[str] = field(default_factory=list)
