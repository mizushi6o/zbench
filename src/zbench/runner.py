"""設定とタスクを読み込み、繰り返し実行してJSONLに記録する。

- 1実行 = JSONL 1行。書くたびに flush するので、途中で止めても記録は残る。
- 同じ出力ファイルに対して再実行すると、記録済みの (構成, タスク, 試行) は飛ばす（再開）。
  通信エラー（infra_error）の行は飛ばさず、やり直す。
"""

from __future__ import annotations

import importlib.util
import json
import platform
import shutil
import sys
import tempfile
import time
import tomllib
import traceback
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable

from . import __version__
from .agent import AgentLimits, ChatLike, run_agent
from .client import EndpointConfig
from .task import CheckResult, Task

SCHEMA_VERSION = 1


def load_config(path: str | Path) -> EndpointConfig:
    with open(path, "rb") as f:
        data = tomllib.load(f)
    ep = data.get("endpoint") or {}
    missing = [k for k in ("name", "base_url", "model") if not ep.get(k)]
    if missing:
        raise ValueError(f"{path}: [endpoint] に {missing} がありません")
    return EndpointConfig(
        name=ep["name"],
        base_url=ep["base_url"],
        model=ep["model"],
        api_key_env=ep.get("api_key_env"),
        auth_header=ep.get("auth_header", "bearer"),
        timeout_s=float(ep.get("timeout_s", 900)),
        params=dict(ep.get("params") or {}),
        query=dict(ep.get("query") or {}),
        meta=dict(data.get("meta") or {}),
    )


def load_tasks(paths: Iterable[str | Path]) -> list[Task]:
    tasks: list[Task] = []
    for p in paths:
        p = Path(p)
        # フォルダ指定のときだけ "_" で始まるファイル（動作確認用など）を除く
        files = sorted(f for f in p.glob("*.py") if not f.name.startswith("_")) if p.is_dir() else [p]
        for f in files:
            spec = importlib.util.spec_from_file_location(f"zbench_tasks_{f.stem}", f)
            if spec is None or spec.loader is None:
                raise ImportError(f"読み込めません: {f}")
            mod = importlib.util.module_from_spec(spec)
            sys.modules[spec.name] = mod
            spec.loader.exec_module(mod)
            found = getattr(mod, "TASKS", None)
            if found is None:
                raise ValueError(f"{f} に TASKS がありません")
            tasks.extend(found)
    ids = [t.id for t in tasks]
    dup = {i for i in ids if ids.count(i) > 1}
    if dup:
        raise ValueError(f"タスクIDが重複しています: {sorted(dup)}")
    return tasks


def completed_keys(out: Path) -> set[tuple[str, str, int]]:
    done: set[tuple[str, str, int]] = set()
    if not out.exists():
        return done
    with out.open(encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                r = json.loads(line)
            except ValueError:
                continue  # 書きかけの行（強制終了時）は無視
            if r.get("status") not in ("infra_error", "harness_error"):
                done.add((r["config"], r["task_id"], r["trial"]))
    return done


def _empty_record(status: str, error: str) -> dict[str, Any]:
    return {
        "status": status,
        "error": error,
        "final_answer": None,
        "text_tool_call": False,
        "n_steps": 0,
        "n_calls": 0,
        "n_valid_calls": 0,
        "n_invalid_calls": 0,
        "invalid_by_kind": {},
        "n_repeated_calls": 0,
        "n_tool_errors": 0,
        "faults_fired": [],
        "agent_wall_s": 0.0,
        "steps": [],
        "calls": [],
        "messages": [],
    }


def _run_check(task: Task, workdir: Path, record: dict[str, Any]) -> CheckResult:
    try:
        return task.check(workdir, record["final_answer"], record["calls"])
    except Exception:
        return CheckResult(False, "checker_error: " + traceback.format_exc(limit=3))


def run_one(
    client: ChatLike,
    cfg: EndpointConfig,
    task: Task,
    trial: int,
    limits: AgentLimits,
    keep_dir: Path | None = None,
) -> dict[str, Any]:
    workdir = Path(tempfile.mkdtemp(prefix=f"zbench_{task.id}_"))
    t0 = time.perf_counter()
    try:
        try:
            if task.setup:
                task.setup(workdir)
            rec = run_agent(client, task, workdir, limits)
        except Exception:
            # タスク定義やハーネスのバグ。1件の失敗で計測全体を止めない
            rec = _empty_record("harness_error", traceback.format_exc(limit=5))
        if rec["status"] in ("infra_error", "harness_error"):
            check = CheckResult(False, f"not_checked: {rec['status']}")
        else:
            check = _run_check(task, workdir, rec)
        if keep_dir is not None and not check.passed:
            dest = keep_dir / f"{cfg.name}__{task.id}__t{trial}"
            shutil.copytree(workdir, dest, dirs_exist_ok=True)
    finally:
        shutil.rmtree(workdir, ignore_errors=True)

    usage = {"prompt_tokens": 0, "completion_tokens": 0}
    tps: list[float] = []
    for s in rec["steps"]:
        for k in usage:
            usage[k] += int((s.get("usage") or {}).get(k) or 0)
        pps = (s.get("timings") or {}).get("predicted_per_second")
        if pps:
            tps.append(float(pps))

    extra = None
    if task.optimal_calls is not None and rec["status"] not in ("infra_error", "harness_error"):
        extra = rec["n_calls"] - task.optimal_calls

    return {
        "schema": SCHEMA_VERSION,
        "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "harness_version": __version__,
        "python": platform.python_version(),
        "platform": platform.platform(),
        "config": cfg.name,
        "model": cfg.model,
        "params": cfg.params,
        "meta": cfg.meta,
        "task_id": task.id,
        "level": task.level,
        "tags": task.tags,
        "trial": trial,
        "max_steps": limits.max_steps,
        "passed": check.passed,
        "check_detail": check.detail,
        # 自分で作業を終えた（最終回答を出した）のに判定に落ちた = 黙った失敗
        "silent_failure": rec["status"] == "finished" and not check.passed,
        "optimal_calls": task.optimal_calls,
        "extra_calls": extra,
        "usage_total": usage,
        "gen_tps_mean": round(sum(tps) / len(tps), 2) if tps else None,
        "wall_s": round(time.perf_counter() - t0, 3),
        **rec,
    }


def run(
    client: ChatLike,
    cfg: EndpointConfig,
    tasks: list[Task],
    out: Path,
    repeats: int = 5,
    limits: AgentLimits | None = None,
    infra_retries: int = 2,
    keep_dir: Path | None = None,
    progress: Callable[[str], None] = print,
) -> dict[str, int]:
    limits = limits or AgentLimits()
    out.parent.mkdir(parents=True, exist_ok=True)
    done = completed_keys(out)
    counts = {"run": 0, "skipped": 0, "passed": 0, "infra_error": 0}
    total = repeats * len(tasks)
    i = 0
    with out.open("a", encoding="utf-8") as f:
        # 試行を外側に回すので、途中で止めても全タスクが均等に進んでいる
        for trial in range(1, repeats + 1):
            for task in tasks:
                i += 1
                if (cfg.name, task.id, trial) in done:
                    counts["skipped"] += 1
                    continue
                for attempt in range(infra_retries + 1):
                    rec = run_one(client, cfg, task, trial, limits, keep_dir)
                    rec["infra_attempt"] = attempt
                    if rec["status"] != "infra_error" or attempt == infra_retries:
                        break
                    progress(f"  通信エラーのため再試行します（{attempt + 1}/{infra_retries}）: {rec['error']}")
                    time.sleep(5 * (attempt + 1))
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
                f.flush()
                counts["run"] += 1
                counts["passed"] += int(rec["passed"])
                counts["infra_error"] += int(rec["status"] == "infra_error")
                mark = "PASS" if rec["passed"] else ("ERR " if rec["status"] == "infra_error" else "FAIL")
                progress(
                    f"[{i}/{total}] {mark} {task.id} t{trial} "
                    f"status={rec['status']} calls={rec['n_calls']} invalid={rec['n_invalid_calls']} "
                    f"{rec['wall_s']:.1f}s"
                )
    return counts
