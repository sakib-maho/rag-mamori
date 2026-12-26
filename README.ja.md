# RAG Mamori（RAG守り）

[English](README.md)

RAG Mamori は、RAG の文書取り込みが途中で失敗したときに、インデックスがどうなるかを検証する
テストツールです。取り込み処理を決まった位置で失敗または一時停止させ、正しい版が残っているか、
チャンクが重複していないか、削除した文書が本当に消えているかを確認します。

合成文書と使い捨ての環境だけを使います。チャットボット、取り込みフレームワーク、LLM の評価ツール、
本番監視ツールではありません。

**状況：** 0.1.0 はアルファ版です。API やレポートの形式は今後変わる可能性があります。
Python 3.11、3.12、3.13 を使い、Linux（x86-64）と macOS（arm64）で検証しています。Windows では
検証していません。利用する前に[制約](#制約)を確認してください。

## 使い方

Python 3.11 以降で動作します。コア部分に依存パッケージはありません。

```sh
python -m pip install rag-mamori
mamori demo --profile healthy   # 終了コード 0
mamori demo --profile faulty    # 終了コード 1
```

デモでは、付属の小さなシステムを使います。`faulty` には意図的に不具合を入れてあり、
問題が見つかったときの表示を確認できます。出力の一部を示します。

```text
VIOLATION  delete-during-indexing: A document deleted during indexing stays deleted
    violation  after-resume:commuting-allowance-draft physical/no-orphaned-chunks: expected 0, observed 3
    violation  after-resume:commuting-allowance-draft retrieval/deleted-document-not-served: expected 0, observed 3
result: violation (exit 1)
```

削除したはずの文書のチャンクが 3 件残り、検索結果にも表示されていることを示しています。
同じバージョンで実行すれば同じレポートが得られ、`mamori replay` で確認できます。

同じテストを実際のライブラリに対して実行できます。API キーもネットワーク接続も不要です。

```sh
python -m pip install 'rag-mamori[llamaindex,langchain]'
mamori run --adapter llamaindex --json report.json --junit junit.xml
mamori run --adapter langchain
mamori replay report.json
```

実際の [Qdrant](https://qdrant.tech/) サーバーに対しても実行できます。ローカルの Docker が必要です。
サーバーはテスト専用のコンテナで起動し、終了後に削除します。既存のサーバーは指定できません。

```sh
python -m pip install 'rag-mamori[qdrant]'
docker pull "$(python -c 'from mamori.integrations.qdrant_server import IMAGE; print(IMAGE)')"
mamori run --adapter qdrant --scenario all --boundary partial-write
```

検証時と同じバージョンのライブラリを入れるには、`-c` で制約ファイルを指定します。次の例は
Python 3.12 と 3.13 用です。3.11 では `python-3.11.txt` を使ってください。

```sh
python -m pip install 'rag-mamori[llamaindex,langchain,qdrant]' \
  -c https://raw.githubusercontent.com/sakib-maho/rag-mamori/v0.1.0/constraints/qdrant.txt
```

| 終了コード | 意味 |
|---|---|
| 0 | 必須の検証にすべて合格 |
| 1 | 違反を確認 |
| 2 | 必須の検証を完了できなかった（1 より優先） |

## 背景と開発の動機

私は業務で RAG システムの開発に携わっています。回答品質のテストには力が入る一方で、取り込みは
「ジョブが成功すれば完了」と見なされがちだと感じてきました。「この更新が途中で失敗したら、利用者は
何を検索できるのか」を、小さく、何度でも同じ条件で確かめられる手段が欲しいと考えたのが出発点です。

最初に [PoC](rag-ingestion-resilience-poc/README.ja.md) を作り、報告済みの LlamaIndex の不具合 2 件を、
意図的に障害を起こして再現しました。この方法が有効だと分かったため、ほかのパイプラインや
実際のベクトルデータベースも検証できるツールへと発展させました。

名前は日本語の「守り」に由来します。

この問いに意味があることは、公開されている不具合報告からも分かります。

- 埋め込み処理中に更新が失敗すると、検索できていた旧版まで消える
  （[LlamaIndex #22639](https://github.com/run-llama/llama_index/issues/22639)）
- 初回の取り込みに失敗した文書が処理済みとして記録され、再試行してもスキップされ続ける
  （[LlamaIndex #22638](https://github.com/run-llama/llama_index/issues/22638)）
- インデックス作成中に削除した文書のデータが残る
  （[Dify #44363](https://github.com/langgenius/dify/issues/44363)）
- 再試行後にチャンクが重複する
  （[Dify #31951](https://github.com/langgenius/dify/issues/31951)）、削除したファイルが検索に出る
  （[RAGFlow #9109](https://github.com/infiniflow/ragflow/issues/9109)）という報告もあります

本プロジェクトは公開情報と合成データだけに基づいています。勤務先や顧客の情報は含まず、
過去に所属した企業での障害について述べたものでもありません。

## テストの種類

| テスト | 操作 | 満たすべき条件 |
|---|---|---|
| `failed-replacement` | 第 2 版の取り込みを失敗させ、その後に再試行 | 第 1 版を引き続き利用できる、または利用できないことをシステムが明示する（選択したポリシーによる）。復旧後は第 2 版だけが存在する |
| `failed-initial-ingestion` | 初回の取り込みを失敗させ、複数回再試行 | 文書が過不足なく 1 回だけ登録され、重複チャンクがない |
| `delete-during-indexing` | 取り込みを一時停止し、文書を削除してから再開 | その文書のチャンク、検索結果、管理情報がいずれも残らない |
| `interrupted-update` | 更新を途中でキャンセルし、その後に再試行 | `failed-replacement` と同じ |
| `out-of-order-update` | 古い更新が、新しい更新より後に完了 | 新しい版だけが残る |

既定では最初の 3 つを実行します。5 つすべてを実行するには `--scenario all` を指定します。

障害を発生させる位置は 3 つあり、`--boundary` で選びます。

- `embed`：新しいベクトルができる前
- `partial-write`：文書のベクトルの一部だけが書き込まれた時点
- `commit`：インデックスへの書き込み後、処理済みとして記録される前

インデックスの実データと検索結果は別々に検証します。検索結果が空であることを、
削除の証拠として扱うことはありません。

## 検証結果

既定の設定で、`embed` で障害を発生させた結果です。特定のバージョンを本ツールで観測したものです。

| テスト | リファレンス（正常） | LlamaIndex core 0.14.26（インメモリ） | LlamaIndex core 0.14.26 と Qdrant 1.21.0 | LangChain core 1.9.6（インメモリ） |
|---|---|---|---|---|
| `failed-replacement` | 合格 | 違反（#22639） | 違反（#22639） | 合格 |
| `failed-initial-ingestion` | 合格 | 合格 | 合格 | 合格 |
| `delete-during-indexing` | 合格 | 違反 | 違反 | 違反 |
| `interrupted-update` | 合格 | 違反 | 違反 | 合格 |
| `out-of-order-update` | 合格 | 違反 | 違反 | 違反 |

Qdrant の列は、実際のデータベースを使ったときの LlamaIndex の動作を示すものです。
Qdrant の不具合を示すものではありません。

- **再試行後のチャンク重複：** LlamaIndex では、ベクトルの書き込み後に docstore への書き込みが失敗すると、
  再試行時に同じチャンクが二重に登録されます。既存の報告が見つからなかったため、
  [LlamaIndex #25164](https://github.com/run-llama/llama_index/issues/25164) として報告しました。
  本ツールを使わない[再現スクリプト](repros/llamaindex_docstore_failure_duplicates.py)も用意しています。
- **スキップされる文書：** `duplicates_only` では、初回の取り込みに失敗した文書が、再試行しても
  スキップされ続けます（#22638）。
- **削除と更新順序：** 取り込み中の削除や更新の追い越しについて、動作を保証する記述はどちらの
  ライブラリにも見つかりませんでした。ここでの違反は「ライブラリの不具合」ではなく
  「アプリケーション側で排他制御が必要」という意味です。

ほかの位置で障害を発生させた場合も含め、すべての結果を
[docs/findings.md](docs/findings.md)（英語）にまとめています。

## アダプターの対応状況

| | リファレンス | LlamaIndex | LangChain | Qdrant |
|---|---|---|---|---|
| 保存先 | SQLite ファイル | メモリ | メモリ | Docker 上の実サーバー |
| `embed`、`commit` の障害 | 対応 | 対応 | 対応 | 対応 |
| `partial-write` の障害 | 対応 | 非対応 | `--option batch-size=1` で対応 | 対応 |
| 文書の差し替え | 対応 | `upserts` のみ | 対応 | `upserts` のみ |
| 削除と管理情報の確認 | 対応 | 対応 | 対応 | 対応 |
| 文書が利用できないことの明示 | 対応 | 非対応 | 非対応 | 非対応 |
| 接続先への所有確認 | なし | なし | なし | あり |
| Python 3.11、3.12、3.13 での検証 | 済み | 済み | 済み | 済み |
| Linux（x86-64）での検証 | 済み | 済み | 済み | 済み |
| macOS（arm64）での検証 | 済み | 済み | 済み | 済み |

macOS では、各ライブラリとの連携を Python 3.12 と 3.13 で、コア部分を 3 つのバージョンすべてで
検証しました。Windows では検証していません。
アダプターが対応していない項目は「未完了」として報告されます。

## 実行コスト

1 つのテストにかかる時間は、リファレンスとインメモリのアダプターで約 1～5 ミリ秒、Qdrant では
コンテナの起動後で約 100～130 ミリ秒です。これは本ツールの実行時間であり、ライブラリや
データベースの性能を示すものではありません。詳しくは [docs/benchmarks.md](docs/benchmarks.md)（英語）を
参照してください。

## 日本企業のナレッジシステムとの関わり

社内向けの RAG は、社内規程、業務マニュアル、通達など、定期的に改定され、文書ごと差し替えられる
資料を扱うことが多くあります。古い内容が残っていると、もっともらしい誤答になります。
たとえば通勤手当の上限が月額 20,000 円から 30,000 円に変わったのに旧規程が検索されれば、
誤った金額を案内してしまいます。誤って登録した未公開の草案は、削除後に検索できてはいけません。

付属の文書は、旧版の通勤手当規程、その改訂版、未公開の改定案を日本語で再現したものです。
会社名も金額もすべて架空です。

## 関連ツールとの違い

2026 年 12 月に公開ドキュメントを確認しました。実際に動かして比較したものではありません。

| ツール | 目的 | 本ツールとの違い |
|---|---|---|
| [RAG Preflight](https://pypi.org/project/rag-ingestion-preflight/) | 書き込み前に抽出漏れを検査し、安全な再取り込みを計画する | 本ツールは実行中の取り込みに障害を起こし、その後のインデックスを調べます。併用できます |
| [When Knowledge Changes](https://arxiv.org/abs/2607.26843)（[コード](https://github.com/dbr7/RAG-metamorphic-mutation)） | 文書を変化させ、RAG の回答の一貫性を検証する | 本ツールは LLM を使わず、回答も評価しません。障害後に保存されているチャンクを検証します |
| [muteval](https://pypi.org/project/muteval/) | LLM 評価スイートのミューテーションテスト | 対象は評価スイートであり、取り込みのライフサイクルではありません |
| [rag-core](https://kaanarici.github.io/rag-core/docs/sync) | 冪等な取り込みと照合機能を備えた取り込みエンジン | テストツールではなく、テスト対象になり得るシステムです |

抽出漏れの検査には RAG Preflight、文書の変化に対する回答の検証にはメタモルフィックテストの研究が
適しています。GitHub、PyPI、Web を何度か検索した範囲では、同じ目的のツールは見つかりませんでした。
ただし、存在しないことの証明ではありません。

## 自社のパイプラインをテストする

いくつかの小さなプロトコルを実装したアダプターを書き、埋め込みを呼び出す位置で
`await env.faults.reach(Boundary.EMBED)` を実行します。
[examples/custom_adapter.py](examples/custom_adapter.py) に完全な例、
[examples/github-actions.yml](examples/github-actions.yml) に CI の例があります。

```sh
mamori run --adapter my_package.my_adapter:factory
```

対応している機能だけを宣言してください。テストに必要な情報を観測できない場合は、
合格ではなく「未完了」として報告されます。

サーバーに接続するアダプターでは、認証情報を `env.secrets.add(value)` で登録してください。登録した値は
レポートから除去されます。また、接続先がテスト用に作成されたものであることを確認する
`verify_ownership()` を実装してください。1 つの Qdrant コンテナで複数のテストを実行する例は
[examples/qdrant_shared_server.py](examples/qdrant_shared_server.py) にあります。

## 制約

- 実際のデータベースで検証したのは Qdrant だけです。単一サーバー、LlamaIndex の非同期 API、
  インメモリの docstore という構成です。結果は、ほかのデータベース、同期 API、Qdrant クラスター、
  永続化した docstore には当てはまりません。
- LangChain と Qdrant の組み合わせは、依存パッケージのバージョンが競合するため未対応です。
- `interrupted-update` はタスクをキャンセルするもので、プロセスの強制終了は再現しません。
- Dify と RAGFlow は動機として挙げたもので、検証はしていません。
- 実行中の取り込みが終わるまで削除を待たせるシステムでは、削除のテストが制限時間に達し、
  「未完了」になります。
- 一時停止する処理は一度に 1 つです。汎用的な並行処理の検証ツールではありません。
- イベントループをブロックするアダプターは、制限時間で中断できません。
- アダプターは信頼できるコードであることが前提です。接続先はプロセス内、一時ファイル、ループバックに
  限られますが、アダプターが接続先を誤って申告しても検出できません。保証できない事項は
  [SECURITY.md](SECURITY.md)（英語）にまとめています。
- 合格は、この手順で問題がなかったことを示すもので、正しさの証明ではありません。

## 関連文書

[アーキテクチャ](docs/architecture.md) · [検証結果の詳細](docs/findings.md) ·
[ベンチマーク](docs/benchmarks.md) · [ロードマップ](docs/roadmap.md) · [セキュリティ](SECURITY.md) ·
[コントリビューション](CONTRIBUTING.md) · [変更履歴](CHANGELOG.md)（いずれも英語）

MIT License. Copyright (c) 2026 Md Robiul Islam Sakib.
