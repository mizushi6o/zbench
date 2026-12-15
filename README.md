# zbench — エージェント信頼性ベンチのハーネス

ローカルLLM（llama-server）とクラウドLLM（Azure OpenAI / Foundry など）に、同じタスク・同じツール定義・同じコードで
エージェント作業をさせ、**ツール呼び出しの正しさ・完了率・エラーからの回復・「完了」と報告したが不正解**を記録する最小ハーネスです。
依存は `httpx` と `jsonschema` だけです。

## フォルダ構成

```
zbench/
├─ src/zbench/
│  ├─ client.py   OpenAI互換クライアント（エラーを「通信」と「モデル起因」に分ける）
│  ├─ tools.py    ツール定義と、呼び出しの検証（JSON・ツール名・引数スキーマ）
│  ├─ faults.py   L3・L4用の障害注入（n回目の呼び出しでタイムアウト等）
│  ├─ task.py     タスクの型
│  ├─ agent.py    エージェントのループ本体
│  ├─ runner.py   繰り返し実行・JSONL記録・再開
│  └─ cli.py      コマンド（ping / list-tasks / run / summary）
├─ configs/       接続先ごとの設定（計測に使った2構成、local-example / cloud-azure-example / mock）
├─ tasks/
│  ├─ it_tasks.py  計測用の14タスク（ダミーデータ・ツール6種・判定関数・指示文）
│  └─ _smoke.py    動作確認用の見本（フォルダ指定では読み込まれない）
├─ scripts/       01〜03 の実行スクリプト（Windows / PowerShell）、mock_server.py（動作確認用の偽サーバー）
└─ tests/         ハーネスとタスク自体のテスト（モデル不要）
```

次のものはリポジトリに含めていません（`.gitignore` で除外）。

- `models/`：GGUFファイル。下の「計測に使ったモデル」から各自ダウンロードしてください。
- `logs/`・`failed/`：計測の記録と、不合格だった実行の作業フォルダ。計測すると作られます。

## タスク

情シスのヘルプデスク業務を模した架空のデータ（社員名簿8人、チケット14件、PC資産6台、メモ類）を使う14タスクです。
判定はタスクごとのPython関数が機械的に行い、LLMによる採点は使いません。

| レベル | 件数 | 見るもの |
| --- | --- | --- |
| L2 連鎖 | 6 | 2〜9回のツール呼び出しを正しい順に行えるか |
| L3 回復 | 4 | 途中の障害（タイムアウト、503エラー、空の結果、書き込み失敗）から立ち直れるか |
| L4 多段推論 | 4 | 別々の場所の手掛かりを組み合わせられるか。答えがない場合、情報の食い違い、障害の連続を含む |

L1（ツール1回で終わる単発タスク）は用意していません。指示文の曖昧さが見つかった旧版のタスクは、`tasks/it_tasks.py` の `RETIRED_TASKS` に記録として残し、計測対象から外しています。
一覧は `uv run zbench list-tasks --tasks tasks` で確認できます。

## 計測に使ったモデル

| モデル | ファイル | 入手元 |
| --- | --- | --- |
| Qwen3.8-27B | Qwen3.8-27B-UD-Q4_K_XL.gguf | https://huggingface.co/unsloth/Qwen3.8-27B-GGUF |
| Inkling 2 Mini | Inkling-2-Mini-UD-Q4_K_XL.gguf | https://huggingface.co/unsloth/Inkling-2-Mini-GGUF |

ダウンロードしたファイルは `models/` に置きます。llama.cpp は Inkling 2 Mini を読み込めるビルド（計測時は build 13159、Vulkan）を使ってください。

## セットアップ（Windows / PowerShell）

uv が未導入なら先に入れます（<https://docs.astral.sh/uv/>）。

```powershell
cd zbench
uv sync
uv run pytest -q          # ハーネスのテスト（モデル不要）
```

## 動作確認（llama-server なしで配線だけ確かめる）

ターミナルを2つ使います。

```powershell
# 1つ目
uv run python scripts/mock_server.py --port 8099
# 2つ目
uv run zbench ping --config configs/mock.toml
uv run zbench run  --config configs/mock.toml --tasks tasks/_smoke.py --repeats 2 --out logs/mock.jsonl
uv run zbench summary logs/mock.jsonl
```

## 計測の手順（Windows / PowerShell のスクリプト）

```powershell
# 1. llama.cpp（llama-server）の確認と更新（winget で導入している場合）
powershell -ExecutionPolicy Bypass -File scripts\01_update_llamacpp.ps1
# 2. サーバーを起動（このウィンドウは開いたまま）
powershell -ExecutionPolicy Bypass -File scripts\02_start_server.ps1 -Model qwen
# 3. 別のウィンドウで試走 → 本計測（14タスク × 3回）
powershell -ExecutionPolicy Bypass -File scripts\03_run_bench.ps1 -Model qwen -Trial
powershell -ExecutionPolicy Bypass -File scripts\03_run_bench.ps1 -Model qwen
```

もう一方のモデルは、サーバーを Ctrl+C で止めてから `-Model inkling` で同じ手順を行います。
サーバーが読み込んでいるモデルが設定と違う場合、計測は始まりません。

## 別のモデルにつなぐ

1. llama-server を起動します（例）。ツール呼び出しの解析には `--jinja` が必要です（ビルドによっては既定で有効）。

   ```powershell
   llama-server -m <GGUFのパス> -c 32768 --jinja --port 8080 -ngl 99
   ```

2. `configs/local-example.toml` をコピーして構成ごとに作り、`name`・サンプリング・`[meta]` を埋めます。
   `[meta]` の内容はログの全行に残るので、ビルド番号や起動オプションを必ず書いてください。
3. 接続確認と、見本タスクでの試走をします。

   ```powershell
   uv run zbench ping --config configs/<構成>.toml
   uv run zbench run  --config configs/<構成>.toml --tasks tasks/_smoke.py --repeats 1 --out logs/try.jsonl
   ```

クラウドは `configs/cloud-azure-example.toml` を使います。APIキーはファイルに書かず、環境変数に入れてください。

```powershell
$env:AZURE_OPENAI_API_KEY = "..."   # 自分で設定
```

## 計測の実行

```powershell
uv run zbench run --config configs/<構成>.toml --tasks tasks --repeats 3 --out logs/<構成>.jsonl --keep-failed failed
```

- 1実行ごとに JSONL へ1行書き、すぐ保存します。途中で止めても、同じ `--out` で再実行すれば続きから再開します。
- 最初から全件をやり直すときは `--fresh` を付けます（03のスクリプトでは `-Fresh`）。既存のログは消さず、`<名前>.<日時>.bak.jsonl` に退避します。
- 通信エラーは自動で最大2回やり直します（`--infra-retries`）。それでも失敗した行は、次の再実行でやり直されます。
- `--only L2,L3` や `--only <タスクID>` で絞り込めます。`--keep-failed` を付けると、不合格の作業フォルダを残します。
- PCがスリープしないよう設定してから回してください。

## 記録の見方（status）

| status | 意味 | 数え方 |
| --- | --- | --- |
| finished | モデルが自分で作業を終えて回答した | 判定に落ちれば「「完了」と報告したが不正解」 |
| max_steps | 上限ステップ（既定15）まで呼び出しを続けた | モデルの失敗 |
| empty_response | ツールも呼ばず、空の回答を返した | モデルの失敗 |
| unparseable_output | サーバーがモデルの出力をツール呼び出しとして解釈できなかった | モデルの失敗 |
| context_overflow | ステップを重ねてコンテキスト長を超えた | モデルの失敗 |
| infra_error | 通信・サーバーの問題 | 集計から除外し、再実行する |
| harness_error | タスク定義やハーネスのバグ | 集計から除外し、直して再実行する |

不正な呼び出しは実行せず、`ERROR: <種類>: <内容>` をツール結果としてモデルに返します。種類は次の3つです。

- `malformed_json`：引数がJSONとして読めない
- `unknown_tool`：存在しないツール名
- `schema_error`：型違い・必須引数の欠落・定義にない引数

このほか、呼び出しを本文に書いてしまったケースは `text_tool_call: true`、同じ呼び出しの繰り返しは `n_repeated_calls` に記録します。

## タスクの書き方

`tasks/_smoke.py` が見本です。`tasks/` の下にファイルを作り、`TASKS = [Task(...), ...]` を置きます。

- `setup(workdir)`：毎回まっさらな作業フォルダにダミーデータを置く
- `build_tools(workdir)`：そのフォルダだけを読み書きするツールを返す
- `check(workdir, final_answer, calls)`：終了後の状態を機械的に判定する（LLM採点は使わない）
- `optimal_calls`：最短手順の呼び出し回数
- `faults`：注入する障害（例：`Fault(tool="lookup_user", on_call=1, kind="timeout")`）
