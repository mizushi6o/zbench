"""コマンドライン入口。

  zbench ping       --config configs/local.toml
  zbench list-tasks --tasks tasks
  zbench run        --config configs/local.toml --tasks tasks --repeats 5 --out logs/local.jsonl
  zbench summary    logs/*.jsonl
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict
from datetime import datetime
from pathlib import Path

from .agent import AgentLimits
from .client import ChatClient, InfraError
from .runner import load_config, load_tasks, run


def _utf8_stdout() -> None:
    # Windows のコンソールでも日本語を出せるようにする
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
        except Exception:
            pass


def cmd_ping(a: argparse.Namespace) -> int:
    cfg = load_config(a.config)
    client = ChatClient(cfg)
    try:
        try:
            print("models:", ", ".join(client.list_models()) or "(なし)")
        except InfraError as e:
            print(f"/models は取得できませんでした（続行）: {e}")
        res = client.chat([{"role": "user", "content": "「ok」とだけ返してください。"}], None)
    except InfraError as e:
        print(f"接続できません: {e}")
        return 1
    finally:
        client.close()
    print(f"応答: {(res.message.get('content') or '').strip()!r}  {res.latency_s:.2f}s")
    if res.timings:
        print(f"生成速度: {res.timings.get('predicted_per_second')} tok/s")
    return 0


def cmd_list(a: argparse.Namespace) -> int:
    for t in load_tasks(a.tasks):
        faults = ",".join(f"{f.tool}#{f.on_call}:{f.kind}" for f in t.faults) or "-"
        print(f"{t.id}\t{t.level}\toptimal={t.optimal_calls}\tfaults={faults}")
    return 0


def cmd_run(a: argparse.Namespace) -> int:
    cfg = load_config(a.config)
    tasks = load_tasks(a.tasks)
    if a.only:
        wanted = set(a.only.split(","))
        tasks = [t for t in tasks if t.id in wanted or t.level in wanted]
    if not tasks:
        print("実行するタスクがありません")
        return 1
    out = Path(a.out) if a.out else Path("logs") / f"{cfg.name}.jsonl"
    keep = Path(a.keep_failed) if a.keep_failed else None
    if a.fresh and out.exists():
        # 既存のログは消さずに別名で残し、最初から全件を実行する
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        backup = out.with_name(f"{out.stem}.{stamp}.bak{out.suffix}")
        out.rename(backup)
        print(f"既存のログを {backup} に退避しました")
    print(f"構成={cfg.name} モデル={cfg.model} タスク={len(tasks)} 繰り返し={a.repeats} 出力={out}")
    client = ChatClient(cfg)
    expected = Path(str(cfg.meta.get("model_file") or "")).stem.lower()
    if expected:
        # 別のモデルのサーバーが動いたままになっていないかを確かめる
        try:
            served = client.list_models()
        except InfraError as e:
            print(f"サーバーに接続できません: {e}")
            client.close()
            return 1
        if served and not any(expected in Path(m.replace("\\", "/")).stem.lower() for m in served):
            print(f"中止: サーバーが読み込んでいるモデル {served} が、設定の model_file（{expected}）と一致しません")
            client.close()
            return 1
    try:
        counts = run(client, cfg, tasks, out, a.repeats, AgentLimits(a.max_steps), a.infra_retries, keep)
    finally:
        client.close()
    print(
        f"完了: 実行 {counts['run']} / スキップ {counts['skipped']} / "
        f"合格 {counts['passed']} / 通信エラー {counts['infra_error']}"
    )
    return 0


def cmd_summary(a: argparse.Namespace) -> int:
    """取り急ぎの確認用。詳しい分析はログ（JSONL）から行う。"""
    agg: dict[tuple[str, str], dict[str, int]] = defaultdict(
        lambda: {"n": 0, "pass": 0, "silent": 0, "infra": 0, "calls": 0, "invalid": 0}
    )
    for path in a.logs:
        with open(path, encoding="utf-8") as f:
            for line in f:
                if not line.strip():
                    continue
                r = json.loads(line)
                g = agg[(r["config"], r["level"])]
                if r["status"] in ("infra_error", "harness_error"):
                    g["infra"] += 1
                    continue
                g["n"] += 1
                g["pass"] += int(r["passed"])
                g["silent"] += int(r["silent_failure"])
                g["calls"] += r["n_calls"]
                g["invalid"] += r["n_invalid_calls"]
    print("config\tlevel\tn\t完了率\t黙った失敗\t不正呼び出し率\t通信エラー")
    for (cfg, lvl), g in sorted(agg.items()):
        n = g["n"] or 1
        inv = g["invalid"] / g["calls"] if g["calls"] else 0.0
        print(f"{cfg}\t{lvl}\t{g['n']}\t{g['pass'] / n:.0%}\t{g['silent'] / n:.0%}\t{inv:.1%}\t{g['infra']}")
    return 0


def main(argv: list[str] | None = None) -> int:
    _utf8_stdout()
    p = argparse.ArgumentParser(prog="zbench", description="エージェント信頼性ベンチのハーネス")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("ping", help="接続確認")
    s.add_argument("--config", required=True)
    s.set_defaults(func=cmd_ping)

    s = sub.add_parser("list-tasks", help="タスク一覧")
    s.add_argument("--tasks", nargs="+", required=True, help="タスクファイルまたはフォルダ")
    s.set_defaults(func=cmd_list)

    s = sub.add_parser("run", help="計測を実行")
    s.add_argument("--config", required=True)
    s.add_argument("--tasks", nargs="+", required=True)
    s.add_argument("--repeats", type=int, default=5)
    s.add_argument("--out", help="出力JSONL（既定: logs/<構成名>.jsonl）")
    s.add_argument("--only", help="タスクIDまたはレベルをカンマ区切りで（例: L1,smoke-l3）")
    s.add_argument("--max-steps", type=int, default=15)
    s.add_argument("--infra-retries", type=int, default=2)
    s.add_argument("--keep-failed", help="不合格だった実行の作業フォルダをここに残す")
    s.add_argument("--fresh", action="store_true", help="既存のログを別名に退避し、再開せずに最初から全件を実行する")
    s.set_defaults(func=cmd_run)

    s = sub.add_parser("summary", help="ログの簡易集計")
    s.add_argument("logs", nargs="+")
    s.set_defaults(func=cmd_summary)

    a = p.parse_args(argv)
    return a.func(a)


if __name__ == "__main__":
    raise SystemExit(main())
