"""動作確認用の偽 OpenAI 互換サーバー（標準ライブラリのみ）。

llama-server を起動しなくても、ハーネスの配線（接続・ツール実行・記録）を確かめられる。
_smoke.py のタスク向けに、決まった手順で応答する:
  1. ユーザーの依頼を受けたら lookup_user を呼ぶ
  2. ツール結果が ERROR なら同じ呼び出しをもう一度
  3. 結果が返ったら、その部署名で回答する

  uv run python scripts/mock_server.py --port 8099
"""

from __future__ import annotations

import argparse
import json
import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def respond(messages: list[dict]) -> dict:
    last = messages[-1]
    if last["role"] == "tool" and not last["content"].startswith("ERROR"):
        dept = json.loads(last["content"]).get("dept", "不明")
        return {"role": "assistant", "content": f"所属部署は{dept}です。"}
    m = re.search(r"E\d+", next(x["content"] for x in messages if x["role"] == "user"))
    n = sum(1 for x in messages if x["role"] == "assistant")
    return {
        "role": "assistant",
        "content": None,
        "tool_calls": [
            {
                "id": f"call_{n}",
                "type": "function",
                "function": {"name": "lookup_user", "arguments": json.dumps({"employee_id": m.group(0) if m else "E000"})},
            }
        ],
    }


class Handler(BaseHTTPRequestHandler):
    def _send(self, code: int, obj: dict) -> None:
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:
        if self.path.rstrip("/").endswith("/models"):
            self._send(200, {"data": [{"id": "mock"}]})
        else:
            self._send(404, {"error": "not found"})

    def do_POST(self) -> None:
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        msgs = body["messages"]
        msg = respond(msgs) if body.get("tools") else {"role": "assistant", "content": "ok"}
        self._send(
            200,
            {
                "model": "mock",
                "choices": [{"message": msg, "finish_reason": "tool_calls" if msg.get("tool_calls") else "stop"}],
                "usage": {"prompt_tokens": 50, "completion_tokens": 10},
                "timings": {"predicted_per_second": 100.0, "prompt_ms": 5.0},
            },
        )

    def log_message(self, *args) -> None:
        pass


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8099)
    a = ap.parse_args()
    print(f"mock server: http://127.0.0.1:{a.port}/v1")
    ThreadingHTTPServer(("127.0.0.1", a.port), Handler).serve_forever()
