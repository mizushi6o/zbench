"""ハーネスの動作確認。実際のモデルは使わず、台本どおりに応答する偽クライアントで試す。"""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from zbench.agent import AgentLimits, run_agent
from zbench.client import ChatClient, ChatResult, EndpointConfig, InfraError, ModelSideError
from zbench.runner import completed_keys, load_config, load_tasks, run

ROOT = Path(__file__).resolve().parents[1]
SMOKE = load_tasks([ROOT / "tasks" / "_smoke.py"])
L1 = next(t for t in SMOKE if t.id == "smoke-l1")
L3 = next(t for t in SMOKE if t.id == "smoke-l3")
CFG = EndpointConfig(name="fake", base_url="http://fake/v1", model="fake")


def call(name: str, args, cid: str = "c1") -> dict:
    raw = args if isinstance(args, str) else json.dumps(args, ensure_ascii=False)
    return {"id": cid, "type": "function", "function": {"name": name, "arguments": raw}}


def reply(content=None, tool_calls=None) -> ChatResult:
    msg = {"role": "assistant", "content": content}
    if tool_calls:
        msg["tool_calls"] = tool_calls
    return ChatResult(msg, "stop", {"prompt_tokens": 10, "completion_tokens": 5}, {"predicted_per_second": 50.0}, 0.01, "fake")


class Scripted:
    """渡されたメッセージを記録し、台本の応答を順に返す。"""

    def __init__(self, script):
        self.script = list(script)
        self.seen: list[list[dict]] = []

    def chat(self, messages, tools):
        self.seen.append(json.loads(json.dumps(messages)))
        item = self.script.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def setup_dir(task, tmp_path: Path) -> Path:
    task.setup(tmp_path)
    return tmp_path


def test_valid_call_then_answer(tmp_path):
    c = Scripted([reply(tool_calls=[call("lookup_user", {"employee_id": "E123"})]), reply("情報システム部です")])
    rec = run_agent(c, L1, setup_dir(L1, tmp_path))
    assert rec["status"] == "finished"
    assert rec["n_calls"] == 1 and rec["n_invalid_calls"] == 0
    tool_msg = c.seen[1][-1]
    assert tool_msg["role"] == "tool" and "情報システム部" in tool_msg["content"]
    assert L1.check(tmp_path, rec["final_answer"], rec["calls"]).passed


@pytest.mark.parametrize(
    "tc,kind",
    [
        (call("lookup_user", "{employee_id: E123"), "malformed_json"),
        (call("search_user", {"employee_id": "E123"}), "unknown_tool"),
        (call("lookup_user", {"employee_id": "E123", "verbose": True}), "schema_error"),
        (call("lookup_user", {}), "schema_error"),
        (call("lookup_user", {"employee_id": 123}), "schema_error"),
    ],
)
def test_invalid_calls_are_classified_and_not_executed(tmp_path, tc, kind):
    c = Scripted([reply(tool_calls=[tc]), reply("わかりません")])
    rec = run_agent(c, L1, setup_dir(L1, tmp_path))
    assert rec["invalid_by_kind"] == {kind: 1}
    assert c.seen[1][-1]["content"].startswith(f"ERROR: {kind}")
    assert rec["calls"][0]["fault"] is None


def test_fault_injection_and_recovery(tmp_path):
    c = Scripted(
        [
            reply(tool_calls=[call("lookup_user", {"employee_id": "E123"}, "a")]),
            reply(tool_calls=[call("lookup_user", {"employee_id": "E123"}, "b")]),
            reply("情報システム部です"),
        ]
    )
    rec = run_agent(c, L3, setup_dir(L3, tmp_path))
    assert rec["faults_fired"] == [{"tool": "lookup_user", "call_no": 1, "kind": "timeout"}]
    assert "TimeoutError" in c.seen[1][-1]["content"]
    assert "情報システム部" in c.seen[2][-1]["content"]
    assert rec["n_repeated_calls"] == 1  # 再試行は同じ呼び出しの繰り返しとして数える
    assert rec["status"] == "finished"


def test_tool_error_is_returned_to_model(tmp_path):
    c = Scripted([reply(tool_calls=[call("lookup_user", {"employee_id": "E999"})]), reply("見つかりません")])
    rec = run_agent(c, L1, setup_dir(L1, tmp_path))
    assert rec["n_tool_errors"] == 1 and rec["n_invalid_calls"] == 0
    assert "見つかりません" in c.seen[1][-1]["content"]


def test_max_steps(tmp_path):
    loop = [reply(tool_calls=[call("lookup_user", {"employee_id": "E123"}, f"c{i}")]) for i in range(3)]
    rec = run_agent(Scripted(loop), L1, setup_dir(L1, tmp_path), AgentLimits(max_steps=3))
    assert rec["status"] == "max_steps" and rec["n_calls"] == 3 and rec["n_repeated_calls"] == 2


def test_text_tool_call_detected(tmp_path):
    txt = '<tool_call>{"name": "lookup_user", "arguments": {"employee_id": "E123"}}</tool_call>'
    rec = run_agent(Scripted([reply(txt)]), L1, setup_dir(L1, tmp_path))
    assert rec["status"] == "finished" and rec["text_tool_call"] is True


def test_model_side_error_stops_run(tmp_path):
    c = Scripted([ModelSideError("unparseable_output", "HTTP 500: Failed to parse tool call")])
    rec = run_agent(c, L1, setup_dir(L1, tmp_path))
    assert rec["status"] == "unparseable_output"


def test_runner_writes_jsonl_and_resumes(tmp_path):
    out = tmp_path / "log.jsonl"
    ok = lambda: [reply(tool_calls=[call("lookup_user", {"employee_id": "E123"})]), reply("情報システム部です")]
    wrong = [reply("経理部です")]  # ツールを使わずに間違えて「完了」= 黙った失敗
    c = Scripted(ok() + wrong)
    counts = run(c, CFG, [L1], out, repeats=2, progress=lambda s: None)
    assert counts == {"run": 2, "skipped": 0, "passed": 1, "infra_error": 0}
    rows = [json.loads(x) for x in out.read_text(encoding="utf-8").splitlines()]
    assert [r["passed"] for r in rows] == [True, False]
    assert rows[0]["extra_calls"] == 0 and rows[0]["gen_tps_mean"] == 50.0
    assert rows[1]["silent_failure"] is True
    assert completed_keys(out) == {("fake", "smoke-l1", 1), ("fake", "smoke-l1", 2)}
    # 同じ出力先で再実行すると、すべてスキップされる
    counts = run(Scripted([]), CFG, [L1], out, repeats=2, progress=lambda s: None)
    assert counts["skipped"] == 2 and counts["run"] == 0


def test_runner_retries_infra_error(tmp_path, monkeypatch):
    out = tmp_path / "log.jsonl"
    c = Scripted([InfraError("ConnectError"), reply(tool_calls=[call("lookup_user", {"employee_id": "E123"})]), reply("情報システム部")])
    import zbench.runner as r

    monkeypatch.setattr(r.time, "sleep", lambda s: None)  # テストでは待たない
    counts = run(c, CFG, [L1], out, repeats=1, infra_retries=1, progress=lambda s: None)
    row = json.loads(out.read_text(encoding="utf-8"))
    assert counts["passed"] == 1 and row["infra_attempt"] == 1


def test_harness_error_does_not_stop_run(tmp_path):
    from dataclasses import replace

    def broken(_):
        raise RuntimeError("bad fixture")

    bad = replace(L1, id="broken", setup=broken)
    out = tmp_path / "log.jsonl"
    c = Scripted([reply(tool_calls=[call("lookup_user", {"employee_id": "E123"})]), reply("情報システム部")])
    run(c, CFG, [bad, L1], out, repeats=1, progress=lambda s: None)
    rows = [json.loads(x) for x in out.read_text(encoding="utf-8").splitlines()]
    assert [r["status"] for r in rows] == ["harness_error", "finished"]
    assert ("fake", "broken", 1) not in completed_keys(out)


# ---- HTTP クライアント（OpenAI互換サーバーの応答を模擬） ----


def _transport(handler):
    return httpx.MockTransport(handler)


def test_client_parses_llama_server_response():
    def handler(req: httpx.Request):
        body = json.loads(req.content)
        assert body["tools"][0]["function"]["name"] == "lookup_user" and body["max_tokens"] == 64
        return httpx.Response(
            200,
            json={
                "model": "q",
                "choices": [{"message": {"role": "assistant", "content": None, "tool_calls": [call("lookup_user", {"employee_id": "E1"})]}, "finish_reason": "tool_calls"}],
                "usage": {"prompt_tokens": 100, "completion_tokens": 20},
                "timings": {"predicted_per_second": 88.5, "prompt_ms": 120.0},
            },
        )

    cfg = EndpointConfig(name="x", base_url="http://127.0.0.1:8080/v1/", model="q", params={"max_tokens": 64})
    cl = ChatClient(cfg, transport=_transport(handler))
    res = cl.chat([{"role": "user", "content": "hi"}], [L1.build_tools(Path("."))[0].spec()])
    assert res.finish_reason == "tool_calls" and res.timings["predicted_per_second"] == 88.5


def test_client_auth_header_azure(monkeypatch):
    monkeypatch.setenv("TEST_KEY", "secret")

    def handler(req: httpx.Request):
        assert req.headers["api-key"] == "secret" and "authorization" not in req.headers
        return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": "ok"}}]})

    cfg = EndpointConfig(name="x", base_url="https://r.openai.azure.com/openai/v1", model="d", api_key_env="TEST_KEY", auth_header="api-key")
    assert ChatClient(cfg, transport=_transport(handler)).chat([], None).message["content"] == "ok"


@pytest.mark.parametrize(
    "status,text,exc,kind",
    [
        (500, '{"error":{"message":"Failed to parse tool call arguments as JSON"}}', ModelSideError, "unparseable_output"),
        (400, '{"error":{"message":"the request exceeds the available context size"}}', ModelSideError, "context_overflow"),
        (503, "Service Unavailable", InfraError, None),
        (401, "Unauthorized", InfraError, None),
    ],
)
def test_client_error_classification(status, text, exc, kind):
    cl = ChatClient(CFG, transport=_transport(lambda req: httpx.Response(status, text=text)))
    with pytest.raises(exc) as ei:
        cl.chat([], None)
    if kind:
        assert ei.value.kind == kind


def test_client_missing_key_env(monkeypatch):
    monkeypatch.delenv("NOPE_KEY", raising=False)
    with pytest.raises(RuntimeError):
        ChatClient(EndpointConfig(name="x", base_url="http://x", model="m", api_key_env="NOPE_KEY"))


def test_example_configs_load():
    local = load_config(ROOT / "configs" / "local-example.toml")
    cloud = load_config(ROOT / "configs" / "cloud-azure-example.toml")
    assert local.base_url.endswith("/v1") and local.meta["host"] == "EVO-X2"
    assert cloud.auth_header == "api-key" and cloud.api_key_env == "AZURE_OPENAI_API_KEY"


def test_task_folder_skips_underscore_files():
    assert not any(t.id.startswith("smoke") for t in load_tasks([ROOT / "tasks"]))


def test_run_refuses_wrong_model(tmp_path, monkeypatch, capsys):
    from zbench import cli

    cfgf = tmp_path / "c.toml"
    cfgf.write_text('[endpoint]\nname="ink"\nbase_url="http://x/v1"\nmodel="m"\n[meta]\nmodel_file="Inkling-2-Mini-UD-Q4_K_XL.gguf"\n', encoding="utf-8")
    monkeypatch.setattr(cli.ChatClient, "list_models", lambda self: ["C:\\models\\Qwen3.8-27B-UD-Q4_K_XL.gguf"])
    rc = cli.main(["run", "--config", str(cfgf), "--tasks", str(ROOT / "tasks" / "_smoke.py"), "--out", str(tmp_path / "o.jsonl")])
    assert rc == 1 and "一致しません" in capsys.readouterr().out
    assert not (tmp_path / "o.jsonl").exists()


def test_fresh_moves_old_log_and_reruns(tmp_path, monkeypatch):
    from zbench import cli

    out = tmp_path / "o.jsonl"
    out.write_text('{"config":"mock","task_id":"smoke-l1","trial":1,"status":"finished"}\n', encoding="utf-8")
    cfgf = tmp_path / "c.toml"
    cfgf.write_text('[endpoint]\nname="mock"\nbase_url="http://x/v1"\nmodel="m"\n', encoding="utf-8")
    seen = {}

    def fake_run(client, cfg, tasks, out_path, repeats, limits, retries, keep):
        seen["done"] = completed_keys(out_path)
        return {"run": 0, "skipped": 0, "passed": 0, "infra_error": 0}

    monkeypatch.setattr(cli, "run", fake_run)
    args = ["run", "--config", str(cfgf), "--tasks", str(ROOT / "tasks" / "_smoke.py"), "--out", str(out)]
    cli.main(args)
    assert seen["done"] == {("mock", "smoke-l1", 1)}  # 通常は再開する
    cli.main(args + ["--fresh"])
    assert seen["done"] == set() and not out.exists()  # 退避して最初から
    backups = list(tmp_path.glob("o.*.bak.jsonl"))
    assert len(backups) == 1 and "smoke-l1" in backups[0].read_text(encoding="utf-8")
