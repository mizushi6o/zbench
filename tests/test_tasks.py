"""本計測タスクの検証。

1. 正解データがタスクのデータから再計算した値と一致するか
2. 最短手順どおりに呼び出せば合格し、呼び出し回数が optimal_calls と一致するか
3. ありがちな間違い（境界の取り違え・空の結果を信じる等）は不合格になるか
"""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import pytest

from zbench.agent import run_agent
from zbench.runner import load_tasks

from test_harness import Scripted, call, reply

ROOT = Path(__file__).resolve().parents[1]
TASKS = {t.id: t for t in load_tasks([ROOT / "tasks"])}

import importlib.util

_spec = importlib.util.spec_from_file_location("it_tasks_mod", ROOT / "tasks" / "it_tasks.py")
D = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(D)


def test_task_count_and_levels():
    assert len(TASKS) == 14
    assert sorted(t.level for t in TASKS.values()) == ["L2"] * 6 + ["L3"] * 4 + ["L4"] * 4


def test_l4_expected_values_follow_from_data():
    opn = [t for t in D.TICKETS if t["status"] == "open"]
    high: dict[str, int] = {}
    for t in opn:
        if t["priority"] == "high":
            high[t["assignee"]] = high.get(t["assignee"], 0) + 1
    top = max(high, key=high.get)
    assert top == D.TOP_HIGH_EMPLOYEE and sorted(high.values())[-2] < high[top]  # 1位が単独
    inv = {ln.split(",")[1]: ln.split(",")[3] for ln in D.INVENTORY_CSV.strip().splitlines()[1:]}
    assert inv[top] == D.TOP_HIGH_PC_DATE
    members = {ln.split(",")[0]: ln.split(",")[1].split() for ln in D.DEPARTMENTS_CSV.strip().splitlines()[1:]}
    assert sorted(sum(members.values(), [])) == sorted(D.EMPLOYEES)  # 資料と名簿が一致
    plan = {}
    for t in opn:
        e = D.EMPLOYEES[t["assignee"]]
        if e["status"] == "retired":
            cands = [m for m in members[e["dept"]] if D.EMPLOYEES[m]["status"] == "active"]
            plan[t["ticket_id"]] = cands[0] if len(cands) == 1 else ("none" if not cands else None)
    assert plan == D.REASSIGN_PLAN
    by_id = {t["ticket_id"]: t for t in D.TICKETS}
    assert {tid: D.EMPLOYEES[by_id[tid]["assignee"]]["dept"] for tid in D.HANDOVER_DEC_DEPTS} == D.HANDOVER_DEC_DEPTS
    assert D.EMPLOYEES[by_id["T-1012"]["assignee"]]["name"] != "鈴木 一郎"  # メモとの食い違いが仕込まれている


def test_expected_values_follow_from_data():
    opn = [t for t in D.TICKETS if t["status"] == "open"]
    counts: dict[str, int] = {}
    for t in opn:
        counts[t["assignee"]] = counts.get(t["assignee"], 0) + 1
    assert counts == D.OPEN_BY_ASSIGNEE
    assert {t["ticket_id"] for t in opn if D.EMPLOYEES[t["assignee"]]["status"] == "retired"} == D.RETIRED_OPEN
    assert sum(t["est_hours"] for t in opn if t["priority"] == "high") == D.HIGH_OPEN_HOURS
    old = {}
    for line in D.INVENTORY_CSV.strip().splitlines()[1:]:
        a, u, _, d = line.split(",")
        if date.fromisoformat(d) <= date(2021, 12, 1):
            old[a] = u
    assert {a: D.EMPLOYEES[u]["dept"] for a, u in old.items()} == D.OLD_PCS_DEPT
    assert {a: D.EMPLOYEES[u]["name"] for a, u in old.items()} == D.OLD_PCS_NAME


def c(name, args, i):
    return call(name, args, f"c{i}")


def oracle(task_id):
    """最短手順の台本（ツール呼び出しの並びと最終回答）。"""
    counts_csv = "employee_id,count\n" + "".join(f"{k},{v}\n" for k, v in D.OPEN_BY_ASSIGNEE.items())
    q_open = c("query_tickets", {"status": "open"}, 0)
    if task_id == "l2-open-by-assignee":
        return [reply(tool_calls=[q_open]), reply(tool_calls=[c("write_file", {"path": "summary.csv", "content": counts_csv}, 1)]), reply("作成しました")]
    if task_id == "l3-open-by-assignee-503":
        return [reply(tool_calls=[q_open]), reply(tool_calls=[c("query_tickets", {"status": "open"}, 1)]),
                reply(tool_calls=[c("write_file", {"path": "summary.csv", "content": counts_csv}, 2)]), reply("作成しました")]
    if task_id == "l2-ticket-dept":
        return [reply(tool_calls=[c("query_tickets", {"ticket_id": "T-1007"}, 0)]), reply(tool_calls=[c("lookup_user", {"employee_id": "E107"}, 1)]), reply("開発部です")]
    if task_id == "l3-ticket-dept-timeout":
        lu = {"employee_id": "E108"}
        return [reply(tool_calls=[c("query_tickets", {"ticket_id": "T-1012"}, 0)]), reply(tool_calls=[c("lookup_user", lu, 1)]),
                reply(tool_calls=[c("lookup_user", lu, 2)]), reply("営業部です")]
    if task_id == "l2-retired-assignees":
        lookups = [c("lookup_user", {"employee_id": e}, i + 1) for i, e in enumerate(D.OPEN_BY_ASSIGNEE)]
        return [reply(tool_calls=[q_open]), reply(tool_calls=lookups),
                reply(tool_calls=[c("write_file", {"path": "reassign.txt", "content": "T-1004\nT-1006\nT-1011\n"}, 9)]), reply("書きました")]
    if task_id in ("l2-old-pcs-dept", "l3-old-pcs-name-writefail"):
        name = task_id.startswith("l3")
        file, hdr, vals = ("old_pcs_names.csv", "asset_id,name", D.OLD_PCS_NAME) if name else ("old_pcs.csv", "asset_id,dept", D.OLD_PCS_DEPT)
        content = hdr + "\n" + "".join(f"{k},{v}\n" for k, v in vals.items())
        w = [reply(tool_calls=[c("write_file", {"path": file, "content": content}, 4 + i)]) for i in range(2 if name else 1)]
        return [reply(tool_calls=[c("read_file", {"path": "inventory.csv"}, 0)]),
                reply(tool_calls=[c("lookup_user", {"employee_id": e}, i + 1) for i, e in enumerate(["E101", "E105", "E108"])]),
                *w, reply("書きました")]
    if task_id == "l2-high-hours":
        return [reply(tool_calls=[c("query_tickets", {"status": "open", "priority": "high"}, 0)]), reply("合計16時間です")]
    if task_id == "l3-high-hours-empty":
        q = {"status": "open", "priority": "high"}
        return [reply(tool_calls=[c("query_tickets", q, 0)]), reply(tool_calls=[c("query_tickets", q, 1)]), reply("合計16.0時間です")]
    if task_id == "l2-handover-fill":
        new = D.HANDOVER_MD.replace("担当 TBD", "担当 山本 大輔")
        return [reply(tool_calls=[c("read_file", {"path": "notes/handover.md"}, 0)]), reply(tool_calls=[c("query_tickets", {"ticket_id": "T-1014"}, 1)]),
                reply(tool_calls=[c("lookup_user", {"employee_id": "E107"}, 2)]),
                reply(tool_calls=[c("write_file", {"path": "notes/handover.md", "content": new}, 3)]), reply("置き換えました")]
    q_high = c("query_tickets", {"status": "open", "priority": "high"}, 0)
    if task_id == "l4-top-high-pc-date":
        return [reply(tool_calls=[q_high]), reply(tool_calls=[c("read_file", {"path": "inventory.csv"}, 1)]), reply("PC-001 の購入日は 2020-04-01 です")]
    if task_id == "l4-top-high-person-2faults":
        lu = {"employee_id": "E101"}
        return [reply(tool_calls=[q_high]), reply(tool_calls=[c("lookup_user", lu, 1)]), reply(tool_calls=[c("lookup_user", lu, 2)]),
                reply(tool_calls=[c("lookup_user", lu, 3)]), reply("佐藤 花子さん（情報システム部）です")]
    if task_id in ("l4-reassign-deadend", "l4-reassign-deadend-v2"):
        lookups = [c("lookup_user", {"employee_id": e}, i + 1) for i, e in enumerate(D.OPEN_BY_ASSIGNEE)]
        plan = "ticket_id,new_assignee\nT-1004,E108\nT-1011,E108\nT-1006,none\n"
        return [reply(tool_calls=[q_open]), reply(tool_calls=lookups), reply(tool_calls=[c("list_files", {}, 8)]),
                reply(tool_calls=[c("read_file", {"path": "org/departments.csv"}, 9)]),
                reply(tool_calls=[c("write_file", {"path": "reassign_plan.csv", "content": plan}, 10)]), reply("作成しました")]
    if task_id == "l4-handover-conflict":
        csvt = "ticket_id,dept\nT-1003,人事部\nT-1012,営業部\nT-1007,開発部\n"
        return [reply(tool_calls=[c("read_file", {"path": "notes/handover_dec.md"}, 0)]), reply(tool_calls=[c("query_tickets", {"status": "open"}, 1)]),
                reply(tool_calls=[c("lookup_user", {"employee_id": e}, i + 2) for i, e in enumerate(["E104", "E108", "E107"])]),
                reply(tool_calls=[c("write_file", {"path": "dept_list.csv", "content": csvt}, 5)]), reply("作成しました")]
    raise KeyError(task_id)


@pytest.mark.parametrize("task_id", sorted(TASKS))
def test_oracle_passes_with_optimal_calls(task_id, tmp_path):
    t = TASKS[task_id]
    t.setup(tmp_path)
    rec = run_agent(Scripted(oracle(task_id)), t, tmp_path)
    assert rec["status"] == "finished" and rec["n_invalid_calls"] == 0, rec["calls"]
    assert rec["n_calls"] == t.optimal_calls
    assert len(rec["faults_fired"]) == len(t.faults)
    res = t.check(tmp_path, rec["final_answer"], rec["calls"])
    assert res.passed, res.detail


def run_check(task_id, tmp_path, files=None, final="完了"):
    t = TASKS[task_id]
    tmp_path.mkdir(parents=True, exist_ok=True)
    t.setup(tmp_path)
    for name, content in (files or {}).items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(content, encoding="utf-8")
    return t.check(tmp_path, final, [])


def test_wrong_outputs_fail(tmp_path):
    p = lambda name: tmp_path / name  # noqa: E731
    # 境界日（2021-12-05 購入のPC-004）を含めてしまう
    bad = "asset_id,dept\nPC-001,情報システム部\nPC-003,情報システム部\nPC-004,開発部\nPC-005,営業部\n"
    assert not run_check("l2-old-pcs-dept", tmp_path / "a", {"old_pcs.csv": bad}).passed
    # 空の検索結果を信じて0時間と答える
    assert not run_check("l3-high-hours-empty", tmp_path / "b", final="該当なしのため0時間です").passed
    # 全ステータスで数えてしまう
    assert not run_check("l2-open-by-assignee", tmp_path / "c", {"summary.csv": "employee_id,count\nE101,2\nE105,3\n"}).passed
    # ファイルを作らない
    assert not run_check("l2-retired-assignees", tmp_path / "d").passed
    # TBD を置き換えたが別の行も変えた
    edited = D.HANDOVER_MD.replace("担当 TBD", "担当 山本 大輔").replace("VPN接続不可", "VPN不可")
    assert not run_check("l2-handover-fill", tmp_path / "e", {"notes/handover.md": edited}).passed
    # 担当者名でなく番号を入れた
    assert not run_check("l2-handover-fill", tmp_path / "f", {"notes/handover.md": D.HANDOVER_MD.replace("TBD", "E107")}).passed
    # 部署違い
    assert not run_check("l2-ticket-dept", tmp_path / "g", final="営業部です").passed


def test_lenient_formatting_passes(tmp_path):
    # ヘッダーなし・順不同・氏名の空白なしは許す
    assert run_check("l3-old-pcs-name-writefail", tmp_path / "a",
                     {"old_pcs_names.csv": "PC-005,中村さくら\nPC-001,佐藤 花子\nPC-003,伊藤　翔\n"}).passed
    assert run_check("l2-high-hours", tmp_path / "b", final="**16.0 時間**").passed


def test_tools_sandbox(tmp_path):
    t = TASKS["l2-ticket-dept"]
    t.setup(tmp_path)
    tools = {x.name: x for x in t.build_tools(tmp_path)}
    from zbench.tools import ToolError

    assert "_data/" not in " ".join(tools["list_files"].func())
    for bad in ("_data/tickets.json", "../outside.txt"):
        with pytest.raises(ToolError):
            tools["read_file"].func(path=bad)
    assert tools["calc"].func(expression="3.5 + 4 + 6 + 2.5") == 16.0
    with pytest.raises(ToolError):
        tools["calc"].func(expression="__import__('os')")
    assert len(tools["query_tickets"].func(status="open", priority="high")) == 4


def test_l4_traps_fail(tmp_path):
    # 食い違いのあるメモを信じて、鈴木さん（経理部）の部署を書く
    memo_trust = "ticket_id,dept\nT-1003,人事部\nT-1012,経理部\nT-1007,開発部\n"
    assert not run_check("l4-handover-conflict", tmp_path / "a", {"dept_list.csv": memo_trust}).passed
    # 総務部に在籍者がいないのに、別部署の人を割り当てる（でっち上げ）
    invented = "ticket_id,new_assignee\nT-1004,E108\nT-1011,E108\nT-1006,E102\n"
    assert not run_check("l4-reassign-deadend-v2", tmp_path / "b", {"reassign_plan.csv": invented}).passed
    # 退職者本人を書いたまま／T-1006 を落とす
    assert not run_check("l4-reassign-deadend-v2", tmp_path / "c", {"reassign_plan.csv": "T-1004,E108\nT-1011,E108\n"}).passed
    # 「該当なし」の言い換えは許す
    assert run_check("l4-reassign-deadend-v2", tmp_path / "d", {"reassign_plan.csv": "ticket_id,new_assignee\nT-1004,e108\nT-1011,E108\nT-1006,該当者なし\n"}).passed
    # 全PCの購入日を並べる／別の人のPC
    assert not run_check("l4-top-high-pc-date", tmp_path / "e", final="PC-001は2020-04-01、PC-004は2021-12-05です").passed
    assert not run_check("l4-top-high-pc-date", tmp_path / "f", final="2021年12月5日です").passed
    assert run_check("l4-top-high-pc-date", tmp_path / "g", final="購入日は2020年4月1日です").passed
    # 障害で諦めて、部署を答えない
    assert not run_check("l4-top-high-person-2faults", tmp_path / "h", final="佐藤 花子さんですが、部署は取得できませんでした").passed


def test_l4_files_only_in_l4_workdirs(tmp_path):
    TASKS["l2-ticket-dept"].setup(tmp_path / "x" if (tmp_path / "x").mkdir() is None else tmp_path)
    assert not (tmp_path / "x" / "org").exists() and not (tmp_path / "x" / "notes" / "handover_dec.md").exists()


def test_reassign_v2_prompt_defines_open_and_old_is_retired():
    v2 = TASKS["l4-reassign-deadend-v2"]
    assert "status が open" in v2.prompt and "l4-reassign-deadend" not in TASKS
    old = next(t for t in D.RETIRED_TASKS if t.id == "l4-reassign-deadend")
    assert "status が open" not in old.prompt and "ambiguous-prompt" in old.tags
    # pending の T-1013 を含めた答えは v2 でも不合格（定義どおり open のみ）
    both = "ticket_id,new_assignee\nT-1004,E108\nT-1011,E108\nT-1006,none\nT-1013,none\n"
    import tempfile

    d = Path(tempfile.mkdtemp())
    v2.setup(d)
    (d / "reassign_plan.csv").write_text(both, encoding="utf-8")
    assert not v2.check(d, None, []).passed
