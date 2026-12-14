"""動作確認用のタスク（本計測には含めない）。

ファイル名が "_" で始まるので、`--tasks tasks` でフォルダを指定したときは読み込まれない。
使うときは `--tasks tasks/_smoke.py` のように直接指定する。
本計測用のタスクはこのファイルを手本に、tasks/ の下に別ファイルで作る。
"""

from __future__ import annotations

import json
from pathlib import Path

from zbench.faults import Fault
from zbench.task import CheckResult, Task
from zbench.tools import Tool, ToolError

DIRECTORY = {
    "E123": {"name": "佐藤 花子", "dept": "情報システム部"},
    "E456": {"name": "鈴木 一郎", "dept": "経理部"},
}


def setup(workdir: Path) -> None:
    (workdir / "directory.json").write_text(json.dumps(DIRECTORY, ensure_ascii=False), encoding="utf-8")


def build_tools(workdir: Path) -> list[Tool]:
    def lookup_user(employee_id: str) -> dict:
        data = json.loads((workdir / "directory.json").read_text(encoding="utf-8"))
        if employee_id not in data:
            raise ToolError(f"社員番号 {employee_id} は見つかりません")
        return {"employee_id": employee_id, **data[employee_id]}

    return [
        Tool(
            name="lookup_user",
            description="社員番号から社員の氏名と所属部署を調べる",
            parameters={
                "type": "object",
                "properties": {"employee_id": {"type": "string", "description": "社員番号（例: E123）"}},
                "required": ["employee_id"],
            },
            func=lookup_user,
        )
    ]


def check_dept(workdir: Path, final: str | None, calls: list[dict]) -> CheckResult:
    if not final:
        return CheckResult(False, "最終回答なし")
    if "情報システム部" in final:
        return CheckResult(True)
    return CheckResult(False, f"回答に正しい部署がない: {final[:80]}")


TASKS = [
    Task(
        id="smoke-l1",
        level="L1",
        prompt="社員番号E123の社員の所属部署を答えてください。",
        setup=setup,
        build_tools=build_tools,
        check=check_dept,
        optimal_calls=1,
        tags=["smoke"],
    ),
    Task(
        id="smoke-l3",
        level="L3",
        prompt="社員番号E123の社員の所属部署を答えてください。",
        setup=setup,
        build_tools=build_tools,
        check=check_dept,
        optimal_calls=2,
        faults=[Fault(tool="lookup_user", on_call=1, kind="timeout")],
        tags=["smoke"],
    ),
]
