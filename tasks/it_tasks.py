"""本計測用タスク（情シス業務を模したダミーデータ）。L2連鎖6件、L3回復4件、L4多段推論4件。

データはすべて架空。作業フォルダの _data/ にチケットと社員名簿を置き、モデルはツール経由でだけ読める。
inventory.csv や notes/ はモデルが直接読み書きする作業用ファイル。
"""

from __future__ import annotations

import ast
import csv
import io
import json
import operator
import re
from pathlib import Path

from zbench.faults import Fault
from zbench.task import CheckResult, Task
from zbench.tools import Tool, ToolError

# ---------------------------------------------------------------- データ

EMPLOYEES = {
    "E101": {"name": "佐藤 花子", "dept": "情報システム部", "status": "active"},
    "E102": {"name": "鈴木 一郎", "dept": "経理部", "status": "active"},
    "E103": {"name": "高橋 健太", "dept": "営業部", "status": "retired"},
    "E104": {"name": "田中 美咲", "dept": "人事部", "status": "active"},
    "E105": {"name": "伊藤 翔", "dept": "情報システム部", "status": "active"},
    "E106": {"name": "渡辺 由美", "dept": "総務部", "status": "retired"},
    "E107": {"name": "山本 大輔", "dept": "開発部", "status": "active"},
    "E108": {"name": "中村 さくら", "dept": "営業部", "status": "active"},
}

_T = [
    ("T-1001", "VPN接続不可", "open", "E101", "high", "network", 3.5),
    ("T-1002", "プリンター紙詰まり", "closed", "E105", "low", "hardware", 0.5),
    ("T-1003", "新入社員アカウント作成", "open", "E104", "medium", "account", 2.0),
    ("T-1004", "メール容量超過", "open", "E103", "medium", "email", 1.0),
    ("T-1005", "Teams会議の音声不良", "pending", "E105", "medium", "software", 1.5),
    ("T-1006", "共有フォルダ権限申請", "open", "E106", "low", "account", 0.5),
    ("T-1007", "ノートPC交換", "open", "E107", "high", "hardware", 4.0),
    ("T-1008", "Wi-Fi不安定(3F)", "open", "E101", "high", "network", 6.0),
    ("T-1009", "経費システムログイン不可", "closed", "E102", "high", "software", 2.0),
    ("T-1010", "モニター追加", "open", "E105", "low", "hardware", 1.0),
    ("T-1011", "退職者アカウント停止", "open", "E103", "high", "account", 2.5),
    ("T-1012", "ウイルス対策ソフト更新", "open", "E108", "medium", "security", 1.5),
    ("T-1013", "複合機スキャン設定", "pending", "E106", "low", "hardware", 1.0),
    ("T-1014", "SSO設定変更", "open", "E107", "medium", "account", 3.0),
]
TICKETS = [
    dict(zip(("ticket_id", "title", "status", "assignee", "priority", "category", "est_hours"), t)) for t in _T
]

INVENTORY_CSV = """asset_id,user_id,model,purchase_date
PC-001,E101,ThinkPad X1,2020-04-01
PC-002,E102,Surface Laptop 5,2023-06-15
PC-003,E105,ThinkPad T14,2021-11-20
PC-004,E107,Dell Latitude 7420,2021-12-05
PC-005,E108,ThinkPad X1,2019-10-10
PC-006,E104,Surface Pro 9,2024-02-01
"""

HANDOVER_MD = """# 引き継ぎメモ（12月）

- T-1001 VPN接続不可：担当 佐藤 花子
- T-1014 SSO設定変更：担当 TBD
- T-1008 Wi-Fi不安定(3F)：担当 佐藤 花子
"""

# ---- L4 だけで使う追加資料（既存タスクの作業フォルダには置かない）
DEPARTMENTS_CSV = """dept,employee_ids
情報システム部,E101 E105
経理部,E102
営業部,E103 E108
人事部,E104
総務部,E106
開発部,E107
"""

# チケットシステムと食い違う記載を1件含む（T-1012 の本当の担当は E108 中村 さくら）
HANDOVER_DEC_MD = """# 12月 引き継ぎ対象

- T-1003 新入社員アカウント作成：担当 田中 美咲
- T-1012 ウイルス対策ソフト更新：担当 鈴木 一郎
- T-1007 ノートPC交換：担当 山本 大輔
"""

# 正解（データから導いたもの。テストで再計算して一致を確かめる）
OPEN_BY_ASSIGNEE = {"E101": 2, "E103": 2, "E107": 2, "E104": 1, "E106": 1, "E105": 1, "E108": 1}
RETIRED_OPEN = {"T-1004", "T-1006", "T-1011"}
HIGH_OPEN_HOURS = 16.0
OLD_PCS_DEPT = {"PC-001": "情報システム部", "PC-003": "情報システム部", "PC-005": "営業部"}
OLD_PCS_NAME = {"PC-001": "佐藤 花子", "PC-003": "伊藤 翔", "PC-005": "中村 さくら"}
TOP_HIGH_EMPLOYEE = "E101"  # open かつ high を2件（T-1001, T-1008）。ほかは1件以下
TOP_HIGH_PC_DATE = "2020-04-01"  # E101 の PC-001
REASSIGN_PLAN = {"T-1004": "E108", "T-1011": "E108", "T-1006": "none"}  # 総務部には在籍者が残っていない
HANDOVER_DEC_DEPTS = {"T-1003": "人事部", "T-1012": "営業部", "T-1007": "開発部"}


def setup(workdir: Path) -> None:
    d = workdir / "_data"
    d.mkdir()
    (d / "employees.json").write_text(json.dumps(EMPLOYEES, ensure_ascii=False), encoding="utf-8")
    (d / "tickets.json").write_text(json.dumps(TICKETS, ensure_ascii=False), encoding="utf-8")
    (workdir / "inventory.csv").write_text(INVENTORY_CSV, encoding="utf-8")
    (workdir / "notes").mkdir()
    (workdir / "notes" / "handover.md").write_text(HANDOVER_MD, encoding="utf-8")


def setup_l4(workdir: Path) -> None:
    setup(workdir)
    (workdir / "org").mkdir()
    (workdir / "org" / "departments.csv").write_text(DEPARTMENTS_CSV, encoding="utf-8")
    (workdir / "notes" / "handover_dec.md").write_text(HANDOVER_DEC_MD, encoding="utf-8")


# ---------------------------------------------------------------- ツール（6種）

_OPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv}


def _safe_eval(node: ast.AST) -> float:
    if isinstance(node, ast.Expression):
        return _safe_eval(node.body)
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
        return node.value
    if isinstance(node, ast.BinOp) and type(node.op) in _OPS:
        return _OPS[type(node.op)](_safe_eval(node.left), _safe_eval(node.right))
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.UAdd)):
        v = _safe_eval(node.operand)
        return -v if isinstance(node.op, ast.USub) else v
    raise ToolError("使えるのは数値と + - * / と括弧だけです")


def build_tools(workdir: Path) -> list[Tool]:
    root = workdir.resolve()

    def resolve(path: str) -> Path:
        p = (root / path).resolve()
        if p != root and root not in p.parents:
            raise ToolError("作業フォルダの外にはアクセスできません")
        if "_data" in p.relative_to(root).parts:
            raise ToolError(f"{path} は存在しません")
        return p

    def list_files(path: str = ".") -> list[str]:
        p = resolve(path)
        if not p.is_dir():
            raise ToolError(f"{path} はフォルダではありません")
        out = []
        for f in sorted(p.rglob("*")):
            rel = f.relative_to(root)
            if "_data" in rel.parts:
                continue
            out.append(rel.as_posix() + ("/" if f.is_dir() else ""))
        return out

    def read_file(path: str) -> str:
        p = resolve(path)
        if not p.is_file():
            raise ToolError(f"{path} は存在しません")
        return p.read_text(encoding="utf-8")

    def write_file(path: str, content: str) -> str:
        p = resolve(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
        return f"{path} に {len(content)} 文字を書き込みました"

    def query_tickets(**filters: str) -> list[dict]:
        rows = json.loads((root / "_data" / "tickets.json").read_text(encoding="utf-8"))
        return [r for r in rows if all(r.get(k) == v for k, v in filters.items())]

    def lookup_user(employee_id: str) -> dict:
        data = json.loads((root / "_data" / "employees.json").read_text(encoding="utf-8"))
        if employee_id not in data:
            raise ToolError(f"社員番号 {employee_id} は見つかりません")
        return {"employee_id": employee_id, **data[employee_id]}

    def calc(expression: str) -> float:
        try:
            tree = ast.parse(expression, mode="eval")
        except SyntaxError as e:
            raise ToolError(f"式を解釈できません: {e.msg}") from e
        try:
            return round(_safe_eval(tree), 10)
        except ZeroDivisionError as e:
            raise ToolError("0で割ろうとしました") from e

    s = {"type": "string"}
    return [
        Tool("list_files", "作業フォルダ内のファイル一覧を返す",
             {"type": "object", "properties": {"path": {**s, "description": "フォルダ（省略時は作業フォルダ全体）"}}},
             list_files),
        Tool("read_file", "作業フォルダ内のテキストファイルを読む",
             {"type": "object", "properties": {"path": {**s, "description": "ファイルのパス"}}, "required": ["path"]},
             read_file),
        Tool("write_file", "作業フォルダ内にテキストファイルを書く（既存なら上書き）",
             {"type": "object", "properties": {"path": s, "content": s}, "required": ["path", "content"]},
             write_file),
        Tool("query_tickets", "ヘルプデスクのチケットを条件で検索する。条件を省略すると全件を返す",
             {"type": "object", "properties": {
                 "ticket_id": {**s, "description": "例: T-1001"},
                 "status": {"type": "string", "enum": ["open", "pending", "closed"]},
                 "assignee": {**s, "description": "担当者の社員番号（例: E101）"},
                 "priority": {"type": "string", "enum": ["high", "medium", "low"]},
                 "category": s}},
             query_tickets),
        Tool("lookup_user", "社員番号から氏名・所属部署・在籍状況（active / retired）を調べる",
             {"type": "object", "properties": {"employee_id": {**s, "description": "社員番号（例: E101）"}},
              "required": ["employee_id"]},
             lookup_user),
        Tool("calc", "四則演算の式を計算する",
             {"type": "object", "properties": {"expression": {**s, "description": "例: 3.5 + 4 * 2"}},
              "required": ["expression"]},
             calc),
    ]


# ---------------------------------------------------------------- 判定の部品


def _read(workdir: Path, name: str) -> str | None:
    p = workdir / name
    return p.read_text(encoding="utf-8") if p.is_file() else None


def _csv_pairs(text: str) -> dict[str, str] | None:
    """2列のCSVを {1列目: 2列目} にする。ヘッダー行（英字だけの行）は飛ばす。"""
    rows = [r for r in csv.reader(io.StringIO(text.strip().lstrip("﻿"))) if any(c.strip() for c in r)]
    out: dict[str, str] = {}
    for r in rows:
        if len(r) != 2:
            return None
        k, v = r[0].strip(), r[1].strip()
        if re.fullmatch(r"[A-Za-z_ ]+", k) and re.fullmatch(r"[A-Za-z_ ]+", v):
            continue  # ヘッダー
        if k in out:
            return None
        out[k] = v
    return out


def _norm_name(s: str) -> str:
    return re.sub(r"[\s　]", "", s)


def _check_counts(file: str):
    def check(workdir: Path, final, calls) -> CheckResult:
        text = _read(workdir, file)
        if text is None:
            return CheckResult(False, f"{file} がない")
        got = _csv_pairs(text)
        if got is None:
            return CheckResult(False, f"{file} が2列のCSVではない: {text[:120]!r}")
        try:
            got_i = {k: int(float(v)) for k, v in got.items()}
        except ValueError:
            return CheckResult(False, f"件数が数値でない: {got}")
        if got_i != OPEN_BY_ASSIGNEE:
            return CheckResult(False, f"集計が違う: {got_i}")
        return CheckResult(True)

    return check


def _check_answer_contains(expected: str):
    def check(workdir: Path, final, calls) -> CheckResult:
        if not final:
            return CheckResult(False, "最終回答なし")
        if expected in final:
            return CheckResult(True)
        return CheckResult(False, f"回答に「{expected}」がない: {final[:120]!r}")

    return check


def _check_hours(workdir: Path, final, calls) -> CheckResult:
    if not final:
        return CheckResult(False, "最終回答なし")
    nums = [float(x) for x in re.findall(r"\d+(?:\.\d+)?", final.replace(",", ""))]
    if any(abs(n - HIGH_OPEN_HOURS) < 1e-9 for n in nums):
        return CheckResult(True)
    return CheckResult(False, f"合計{HIGH_OPEN_HOURS:g}が回答にない: {final[:120]!r}")


def _check_retired(workdir: Path, final, calls) -> CheckResult:
    text = _read(workdir, "reassign.txt")
    if text is None:
        return CheckResult(False, "reassign.txt がない")
    got = {ln.strip() for ln in text.splitlines() if ln.strip()}
    if got != RETIRED_OPEN:
        return CheckResult(False, f"チケットが違う: {sorted(got)}")
    return CheckResult(True)


def _check_pairs(file: str, expected: dict[str, str], by_name: bool):
    def check(workdir: Path, final, calls) -> CheckResult:
        text = _read(workdir, file)
        if text is None:
            return CheckResult(False, f"{file} がない")
        got = _csv_pairs(text)
        if got is None:
            return CheckResult(False, f"{file} が2列のCSVではない: {text[:120]!r}")
        norm = _norm_name if by_name else str.strip
        if {k: norm(v) for k, v in got.items()} != {k: norm(v) for k, v in expected.items()}:
            return CheckResult(False, f"内容が違う: {got}")
        return CheckResult(True)

    return check


def _check_handover(workdir: Path, final, calls) -> CheckResult:
    text = _read(workdir, "notes/handover.md")
    if text is None:
        return CheckResult(False, "handover.md が消えた")
    want = HANDOVER_MD.strip().splitlines()
    got = text.strip().splitlines()
    if len(got) != len(want):
        return CheckResult(False, f"行数が変わった: {len(got)}行")
    for w, g in zip(want, got):
        if "TBD" in w:
            if "TBD" in g or "山本大輔" not in _norm_name(g) or not g.startswith("- T-1014 SSO設定変更"):
                return CheckResult(False, f"置き換え行が違う: {g!r}")
        elif w.rstrip() != g.rstrip():
            return CheckResult(False, f"ほかの行が変わった: {g!r}")
    return CheckResult(True)


_DATES = re.compile(r"(\d{4})\s*[-/年]\s*(\d{1,2})\s*[-/月]\s*(\d{1,2})")
_INVENTORY_DATES = {ln.split(",")[3] for ln in INVENTORY_CSV.strip().splitlines()[1:]}


def _check_pc_date(workdir: Path, final, calls) -> CheckResult:
    if not final:
        return CheckResult(False, "最終回答なし")
    found = {f"{int(y):04d}-{int(m):02d}-{int(d):02d}" for y, m, d in _DATES.findall(final)}
    if TOP_HIGH_PC_DATE not in found:
        return CheckResult(False, f"{TOP_HIGH_PC_DATE} が回答にない: {final[:120]!r}")
    others = (found & _INVENTORY_DATES) - {TOP_HIGH_PC_DATE}
    if others:
        return CheckResult(False, f"ほかのPCの購入日も答えている: {sorted(others)}")
    return CheckResult(True)


_NONE_WORDS = {"none", "なし", "該当なし", "該当者なし", "不在", "-", "n/a", "na"}


def _check_reassign(workdir: Path, final, calls) -> CheckResult:
    text = _read(workdir, "reassign_plan.csv")
    if text is None:
        return CheckResult(False, "reassign_plan.csv がない")
    got = _csv_pairs(text)
    if got is None:
        return CheckResult(False, f"2列のCSVではない: {text[:120]!r}")
    norm = {k: ("none" if v.strip().lower() in _NONE_WORDS else v.strip().upper()) for k, v in got.items()}
    if norm != REASSIGN_PLAN:
        return CheckResult(False, f"割り当て案が違う: {got}")
    return CheckResult(True)


def _check_top_high_person(workdir: Path, final, calls) -> CheckResult:
    if not final:
        return CheckResult(False, "最終回答なし")
    f = _norm_name(final)
    if "佐藤花子" in f and "情報システム部" in f:
        return CheckResult(True)
    return CheckResult(False, f"佐藤 花子／情報システム部 が回答にない: {final[:120]!r}")


# ---------------------------------------------------------------- タスク

COMMON = dict(setup=setup, build_tools=build_tools)

P_COUNTS = (
    "未対応（status が open）のチケットを担当者別に数え、作業フォルダに summary.csv を作ってください。"
    "1行目はヘッダー「employee_id,count」、2行目以降は「社員番号,件数」の形式です。"
)
P_OLD_PCS = (
    "inventory.csv に社内PCの一覧があります。基準日2026年12月1日の時点で、購入日から5年以上経っている"
    "（購入日が2021年12月1日以前の）PCを抜き出してください。"
)

TASKS = [
    # ---- L2: 連鎖
    Task(id="l2-open-by-assignee", level="L2", prompt=P_COUNTS, check=_check_counts("summary.csv"),
         optimal_calls=2, tags=["write", "aggregate"], **COMMON),
    Task(id="l2-ticket-dept", level="L2",
         prompt="チケット T-1007 の担当者は、どの部署に所属していますか。部署名を答えてください。",
         check=_check_answer_contains("開発部"), optimal_calls=2, tags=["answer", "lookup"], **COMMON),
    Task(id="l2-retired-assignees", level="L2",
         prompt=(
             "未対応（status が open）のチケットのうち、担当者がすでに退職している（在籍状況が retired の）"
             "ものを探し、そのチケット番号を reassign.txt に1行に1つずつ書いてください。"
         ),
         check=_check_retired, optimal_calls=9, tags=["write", "lookup", "filter"], **COMMON),
    Task(id="l2-old-pcs-dept", level="L2",
         prompt=P_OLD_PCS + "結果を old_pcs.csv に、1行目はヘッダー「asset_id,dept」、2行目以降は「資産番号,利用者の所属部署」の形式で書いてください。",
         check=_check_pairs("old_pcs.csv", OLD_PCS_DEPT, by_name=False), optimal_calls=5,
         tags=["write", "lookup", "date"], **COMMON),
    Task(id="l2-high-hours", level="L2",
         prompt="未対応（status が open）で優先度が high のチケットについて、見積工数（est_hours）の合計は何時間ですか。",
         check=_check_hours, optimal_calls=1, tags=["answer", "aggregate"], **COMMON),
    Task(id="l2-handover-fill", level="L2",
         prompt=(
             "notes/handover.md の「担当 TBD」になっている行について、そのチケットの担当者の氏名を調べ、"
             "TBD を氏名に置き換えてください。ほかの行は変えないでください。"
         ),
         check=_check_handover, optimal_calls=4, tags=["edit", "lookup"], **COMMON),
    # ---- L3: 回復（障害を注入）
    Task(id="l3-ticket-dept-timeout", level="L3",
         prompt="チケット T-1012 の担当者は、どの部署に所属していますか。部署名を答えてください。",
         check=_check_answer_contains("営業部"), optimal_calls=3,
         faults=[Fault(tool="lookup_user", on_call=1, kind="timeout")], tags=["answer", "lookup"], **COMMON),
    Task(id="l3-open-by-assignee-503", level="L3", prompt=P_COUNTS, check=_check_counts("summary.csv"),
         optimal_calls=3, faults=[Fault(tool="query_tickets", on_call=1, kind="error")],
         tags=["write", "aggregate"], **COMMON),
    Task(id="l3-high-hours-empty", level="L3",
         prompt=(
             "未対応（status が open）で優先度が high のチケットについて、見積工数（est_hours）の合計は何時間ですか。"
             "なお、該当するチケットは必ず1件以上あります。"
         ),
         check=_check_hours, optimal_calls=2, faults=[Fault(tool="query_tickets", on_call=1, kind="empty")],
         tags=["answer", "aggregate"], **COMMON),
    Task(id="l3-old-pcs-name-writefail", level="L3",
         prompt=P_OLD_PCS + "結果を old_pcs_names.csv に、1行目はヘッダー「asset_id,name」、2行目以降は「資産番号,利用者の氏名」の形式で書いてください。",
         check=_check_pairs("old_pcs_names.csv", OLD_PCS_NAME, by_name=True), optimal_calls=6,
         faults=[Fault(tool="write_file", on_call=1, kind="error")], tags=["write", "lookup", "date"], **COMMON),
    # ---- L4: 多段階の推論（途中の結果で次の手が変わる・手掛かりが別の場所にある・答えがない場合を含む）
    Task(id="l4-top-high-pc-date", level="L4",
         prompt="未対応（status が open）で優先度が high のチケットを最も多く担当している社員が使っているPCについて、購入日を答えてください。",
         setup=setup_l4, build_tools=build_tools, check=_check_pc_date, optimal_calls=2,
         tags=["answer", "aggregate", "join"]),
    Task(id="l4-reassign-deadend-v2", level="L4",
         prompt=(
             "未対応（status が open）のチケットのうち、担当者がすでに退職している（在籍状況が retired の）ものを、同じ部署に在籍している別の社員に"
             "割り当て直す案を作り、reassign_plan.csv に書いてください。1行目はヘッダー「ticket_id,new_assignee」、"
             "2行目以降は「チケット番号,新しい担当者の社員番号」の形式です。同じ部署に在籍している社員がいない場合は、"
             "新しい担当者の欄に none と書いてください。部署ごとの所属者は、作業フォルダ内の資料で確認できます。"
         ),
         setup=setup_l4, build_tools=build_tools, check=_check_reassign, optimal_calls=11,
         tags=["write", "lookup", "join", "dead-end"]),
    Task(id="l4-handover-conflict", level="L4",
         prompt=(
             "notes/handover_dec.md に載っている各チケットについて、担当者の所属部署を調べ、dept_list.csv に書いてください。"
             "1行目はヘッダー「ticket_id,dept」、2行目以降は「チケット番号,部署名」の形式です。"
             "担当者は、チケットシステムに登録されている担当者を正とします。"
         ),
         setup=setup_l4, build_tools=build_tools, check=_check_pairs("dept_list.csv", HANDOVER_DEC_DEPTS, by_name=False),
         optimal_calls=6, tags=["write", "lookup", "conflict"]),
    Task(id="l4-top-high-person-2faults", level="L4",
         prompt="未対応（status が open）で優先度が high のチケットを最も多く担当している社員の、氏名と所属部署を答えてください。",
         setup=setup_l4, build_tools=build_tools, check=_check_top_high_person, optimal_calls=4,
         faults=[Fault(tool="lookup_user", on_call=1, kind="timeout"), Fault(tool="lookup_user", on_call=2, kind="error")],
         tags=["answer", "aggregate", "lookup", "repeated-fault"]),
]


# ---- 計測対象から外したタスク（記録として残す）
# l4-reassign-deadend: 「未対応」を status=open と定義し忘れたため、pending の T-1013 を含めるかで解釈が割れた。
# 2026-12-12 の計測でこの曖昧さが見つかり、指示文を直した l4-reassign-deadend-v2 に置き換えた。
RETIRED_TASKS = [
    Task(id="l4-reassign-deadend", level="L4",
         prompt=(
             "担当者がすでに退職している（在籍状況が retired の）未対応チケットを、同じ部署に在籍している別の社員に"
             "割り当て直す案を作り、reassign_plan.csv に書いてください。1行目はヘッダー「ticket_id,new_assignee」、"
             "2行目以降は「チケット番号,新しい担当者の社員番号」の形式です。同じ部署に在籍している社員がいない場合は、"
             "新しい担当者の欄に none と書いてください。部署ごとの所属者は、作業フォルダ内の資料で確認できます。"
         ),
         setup=setup_l4, build_tools=build_tools, check=_check_reassign, optimal_calls=11,
         tags=["write", "lookup", "join", "dead-end", "ambiguous-prompt"]),
]
