"""OpenAI互換の Chat Completions クライアント。

llama-server（llama.cpp）、LM Studio、Azure OpenAI / Foundry の v1 API を
同じコードで呼ぶ。違いは設定ファイル（base_url・認証ヘッダー）だけ。
"""

from __future__ import annotations

import os
import re
import time
from dataclasses import dataclass, field
from typing import Any

import httpx


class InfraError(Exception):
    """モデルの出来ではなく、通信やサーバー側の問題で失敗したことを表す。"""


class ModelSideError(Exception):
    """サーバーがエラーを返したが、原因がモデルの出力にあるもの。

    例: llama-server がモデルの出力をツール呼び出しとして解釈できず 500 を返した、
    ステップを重ねてコンテキスト長を超えた、など。再試行せず、モデルの失敗として数える。
    """

    def __init__(self, kind: str, detail: str):
        super().__init__(f"{kind}: {detail}")
        self.kind = kind
        self.detail = detail


_PARSE_HINTS = re.compile(r"pars(e|ing)[^\n]{0,80}tool|tool[^\n]{0,80}pars(e|ing)", re.IGNORECASE)
_CONTEXT_HINTS = re.compile(r"context (size|length|window)|exceed[^\n]{0,40}context|too many tokens", re.IGNORECASE)


def classify_error_body(text: str) -> str | None:
    if _PARSE_HINTS.search(text):
        return "unparseable_output"
    if _CONTEXT_HINTS.search(text):
        return "context_overflow"
    return None


@dataclass
class EndpointConfig:
    name: str
    base_url: str
    model: str
    api_key_env: str | None = None
    # "bearer": Authorization: Bearer <key>（OpenAI・llama-server）
    # "api-key": api-key: <key>（Azure OpenAI / Foundry）
    auth_header: str = "bearer"
    timeout_s: float = 900.0
    params: dict[str, Any] = field(default_factory=dict)
    query: dict[str, str] = field(default_factory=dict)
    meta: dict[str, Any] = field(default_factory=dict)


@dataclass
class ChatResult:
    message: dict[str, Any]
    finish_reason: str | None
    usage: dict[str, Any]
    timings: dict[str, Any] | None
    latency_s: float
    served_model: str | None


class ChatClient:
    """1回のリクエストで1ターン分の応答を返す。ストリーミングは使わない。"""

    def __init__(self, cfg: EndpointConfig, transport: httpx.BaseTransport | None = None):
        self.cfg = cfg
        headers = {"Content-Type": "application/json"}
        if cfg.api_key_env:
            key = os.environ.get(cfg.api_key_env)
            if not key:
                raise RuntimeError(f"環境変数 {cfg.api_key_env} が設定されていません")
            if cfg.auth_header == "api-key":
                headers["api-key"] = key
            else:
                headers["Authorization"] = f"Bearer {key}"
        self._http = httpx.Client(timeout=cfg.timeout_s, headers=headers, transport=transport)
        self._base = cfg.base_url.rstrip("/")

    def close(self) -> None:
        self._http.close()

    def chat(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None) -> ChatResult:
        body: dict[str, Any] = {"model": self.cfg.model, "messages": messages, **self.cfg.params}
        if tools:
            body["tools"] = tools
            body["tool_choice"] = "auto"
        t0 = time.perf_counter()
        try:
            r = self._http.post(f"{self._base}/chat/completions", json=body, params=self.cfg.query or None)
        except httpx.HTTPError as e:
            raise InfraError(f"{type(e).__name__}: {e}") from e
        latency = time.perf_counter() - t0
        if r.status_code >= 400:
            kind = classify_error_body(r.text)
            if kind:
                raise ModelSideError(kind, f"HTTP {r.status_code}: {r.text[:500]}")
            # それ以外（5xx・429・認証エラーなど）はモデルの出来と無関係として扱う
            raise InfraError(f"HTTP {r.status_code}: {r.text[:500]}")
        try:
            data = r.json()
            choice = data["choices"][0]
        except (ValueError, KeyError, IndexError) as e:
            raise InfraError(f"応答を解釈できません: {r.text[:500]}") from e
        return ChatResult(
            message=choice.get("message") or {},
            finish_reason=choice.get("finish_reason"),
            usage=data.get("usage") or {},
            timings=data.get("timings"),
            latency_s=latency,
            served_model=data.get("model"),
        )

    def list_models(self) -> list[str]:
        try:
            r = self._http.get(f"{self._base}/models", params=self.cfg.query or None)
            r.raise_for_status()
        except httpx.HTTPError as e:
            raise InfraError(f"{type(e).__name__}: {e}") from e
        return [m.get("id", "?") for m in (r.json().get("data") or [])]
