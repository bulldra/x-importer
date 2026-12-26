# x-importer

X (Twitter) の自分の投稿およびいいねを取得して Obsidian に Markdown 保存するバッチツール。
OAuth 1.0a 認証で X API v2 から投稿・いいねを取得し、日付別の Markdown ファイルとして出力する。
X 公式アーカイブ（ZIP / 展開済みディレクトリ）からの API 不使用復元にも対応しており、cron 等での自動実行に適した構成。

## 技術スタック

| 項目 | 技術 |
|------|------|
| 言語 | Python 3.11+ |
| パッケージ管理 | uv |
| X API クライアント | tweepy 4.14.0+ |
| 認証方式 | OAuth 1.0a |
| API エンドポイント | `GET /2/users/:id/tweets`, `GET /2/users/:id/liked_tweets`, `GET /2/tweets` |
| 環境変数管理 | python-dotenv 1.0.0+ |
| テスト | pytest 9.0.2+ |
| 型チェック | mypy 1.19.1+ |

## インストール

```bash
uv tool install --editable .
```

これで `x-importer` コマンドがグローバルに利用可能になる。ソース変更も即反映。

## 使い方

```bash
x-importer                                      # 前日1日分の投稿 + いいね差分取得
x-importer 2026-02-19                           # 指定日の1日分 + いいね差分取得
x-importer 2026-02-15 --end 2026-02-20          # 期間指定
x-importer --refresh                            # キャッシュを無視して再取得
x-importer --no-likes                           # いいね取得をスキップ
x-importer --likes-only                         # いいねのみ取得（初回上限 1000 件）
x-importer --likes-only --likes-limit 100       # いいね取得の上限件数を指定
x-importer --archive /path/to/twitter-archive.zip  # X アーカイブから復元（API 不使用）
x-importer -v                                   # 詳細ログ表示
```

### CLI 引数

| 引数 | 必須 | 説明 |
|------|------|------|
| `date` | 省略可 | 取得開始日 (YYYY-MM-DD, JST)。省略時は前日（`--archive` 時は全期間） |
| `--end` | 省略可 | 取得終了日 (YYYY-MM-DD, JST)。省略時は `date` + 1日 |
| `--refresh` | 省略可 | キャッシュ・取得済みいいね ID を無視して API から再取得 |
| `--no-likes` | 省略可 | いいねの取得をスキップ |
| `--likes-only` | 省略可 | 自分の投稿を取得せず、いいねのみ取得 |
| `--likes-limit N` | 省略可 | いいね取得の上限件数（デフォルト: `1000`、`0` で無制限） |
| `--archive PATH` | 省略可 | X アーカイブ（ZIP または展開済みディレクトリ）から復元（API 不使用） |
| `--verbose`, `-v` | 省略可 | DEBUG レベルのログをコンソールに表示 |

日付は JST (Asia/Tokyo) で解釈され、API リクエスト時に UTC に変換される。

### ログ

- コンソール: INFO レベル（`-v` で DEBUG）
- ファイル: `LOG_DIR/YYYY-MM-DD.log` に DEBUG レベルで常時出力（デフォルト: `OBSIDIAN_OUTPUT_DIR/.logs/`）

## モジュール構成

```
src/x_importer/
├── __main__.py      # エントリポイント (python -m x_importer)
├── main.py          # CLI 引数解析・メインワークフロー
├── config.py        # 環境変数の読み込み・バリデーション
├── client.py        # X API クライアント (tweepy ラッパー・投稿/いいね/メディア補完取得)
├── formatter.py     # Markdown フォーマッタ (投稿・スレッド・記事・いいね・RT重複判定)
├── media.py         # メディアダウンロード (画像・動画・404フォールバック)
├── cache.py         # 日次 JSON キャッシュ・いいね/RT 状態管理
├── archive.py       # X 公式アーカイブ (ZIP / ディレクトリ) からの復元
└── url_resolver.py  # URL タイトル取得 (SSRF 対策付き)
```

### main.py - メインワークフロー

1. CLI 引数を解析し、取得期間を JST → UTC に変換
2. `--archive` 指定時は X アーカイブから復元（API 不使用）
3. `config.validate()` で環境変数と出力先を検証
4. `--likes-only` でなければ自分の投稿を取得（日次キャッシュ確認 → ミス時に X API 取得）
5. URL タイトル解決・引用先の未取得メディア補完・メディアダウンロード・キャッシュ保存
6. 日付別 Markdown ファイルを出力（既存の `## Likes` セクションは保持）
7. `--no-likes` でなければいいねを差分取得し、RT 重複を除外したうえで各ツイートの元の投稿日 (JST) ファイルに `## Likes` として追記
8. API 使用量と推定コスト (\$0.005/tweet) を表示

### config.py - 設定管理

`.env` から以下の環境変数を読み込む。

| 変数名 | 必須 | デフォルト | 説明 |
|--------|------|-----------|------|
| `X_API_KEY` | Yes | - | API Key (Consumer Key) |
| `X_API_SECRET` | Yes | - | API Key Secret (Consumer Secret) |
| `X_ACCESS_TOKEN` | Yes | - | Access Token |
| `X_ACCESS_TOKEN_SECRET` | Yes | - | Access Token Secret |
| `OBSIDIAN_VAULT_PATH` | Yes | - | Obsidian Vault のパス |
| `OBSIDIAN_OUTPUT_DIR` | No | `x-posts` | Vault 内の出力ディレクトリ |
| `FILENAME_FORMAT` | No | `x-post-%Y-%m-%d` | ファイル名のフォーマット |
| `HEADING_FORMAT` | No | `%Y-%m-%d %H:%M` | 見出しの日時フォーマット |
| `CACHE_DIR` | No | `OBSIDIAN_OUTPUT_DIR/.cache` | キャッシュディレクトリ |
| `LOG_DIR` | No | `OBSIDIAN_OUTPUT_DIR/.logs` | ログディレクトリ |

`CACHE_DIR` / `LOG_DIR` を指定すると、Vault とは独立した場所にキャッシュ・ログを配置できる。
`validate()` で必須変数の存在と `OBSIDIAN_VAULT_PATH` のディレクトリ存在を検証する。

### client.py - X API クライアント

- `create_client()`: OAuth 1.0a で `tweepy.Client` を初期化
- `get_me()`: 認証ユーザー情報 (`UserInfo`) を取得
- `fetch_user_tweets()`: ページネーション対応の自分の投稿取得 (`FetchResult`)
  - `tweet_fields`: `created_at`, `public_metrics`, `entities`, `referenced_tweets`, `author_id`, `attachments`, `note_tweet`, `article`
  - `expansions`: `referenced_tweets.id`, `referenced_tweets.id.author_id`, `attachments.media_keys`, `article.cover_media`, `article.media_entities`
  - 1リクエストあたり最大 100 件、`next_token` で全件取得
- `fetch_liked_tweets()`: いいねした投稿の差分取得
  - 取得済み ID (`known_ids`) に到達した時点でページネーションを打ち切り
  - 差分取得時の初回ページは `max_results=20` に抑えて API コストを節約
- `fetch_missing_media()`: `includes.tweets` 内でメディアメタデータが欠落しているツイートを `GET /2/tweets` でバッチ補完
- `result_to_cache_dict()` / `result_from_cache_dict()`: キャッシュ用シリアライズ（API レスポンス全フィールド保持）

### formatter.py - Markdown フォーマッタ

- `group_tweets_by_date()`: ツイートを JST 日付でグルーピング
- `format_tweet()` / `format_thread()` / `format_day()`: 個別投稿・自己リプライスレッド・日次 Markdown 変換
- `format_liked_tweet()` / `write_liked_markdown_files()`: いいね投稿を元の投稿日 (JST) のファイル末尾へ `## Likes` セクションとして追記・作成（投稿 ID で重複排除）
- `filter_retweeted_likes()`: リツイートと重複するいいねを除外（キャッシュの RT 元 ID および既存 Markdown の RT ブロックと照合）
- `write_markdown_files()`: 日付別ファイルへ書き出し（既存の `## Likes` セクションを保持）
- 内部処理:
  - 自己リプライチェーン統合、引用RT・リプライ先の再帰展開（最大 5 段階）
  - `note_tweet`（長文投稿）全文出力、`article`（X 記事）のタイトル・カバー画像・本文出力
  - t.co URL 展開 + タイトル付きリンク変換、画像・動画の Obsidian 埋め込み
  - Analytics サマリ（Posts / Like / RT / Reply / Imp / Cost）

### media.py - メディアダウンロード

- 画像（`photo`）および動画・GIF（`video` / `animated_gif`、最高ビットレート mp4）を `OBSIDIAN_OUTPUT_DIR/media/` に保存
- 自分の投稿・いいね・引用先ツイート・X 記事カバー画像に対応
- `pbs.twimg.com` で 404 が返った場合は `?format=ext&name=large` 形式に自動フォールバック

### cache.py - 日次 JSON キャッシュ・状態管理

- 保存先: `CACHE_DIR`（デフォルト: `OBSIDIAN_OUTPUT_DIR/.cache/`）
- 自分の投稿: 日付単位の `YYYYMMDD.json`（API レスポンス全文を保存し、フォーマット変更時の再取得を回避）
- いいね:
  - `likes_state.json`: 取得済みいいねツイート ID 一覧（RT 重複スキップ分も含めて記録し再取得を防止）
  - `likes/YYYYMMDD.json`: 元の投稿日 (JST) ごとのいいねキャッシュ
- リツイート: `retweeted_ids.json`（日次キャッシュとあわせて RT 重複判定に使用）

### archive.py - X アーカイブ復元

- X 公式の「データのアーカイブをダウンロード」で取得した ZIP または展開済みディレクトリを読み込み、API モードと同一形式の Markdown・メディアを出力（API 不使用・無料）
- `date` / `--end` による期間絞り込みにも対応

### url_resolver.py - URL タイトル解決

- ツイート内の t.co URL に対して展開先ページの `<title>` タグを取得
- X / Twitter 自身の URL はスキップ
- SSRF 対策: プライベート IP・ループバック・リンクローカルアドレスをブロック
- タイムアウト: 5秒、リダイレクト上限: 5回、取得済みタイトルはスキップ

## 出力形式

`OBSIDIAN_VAULT_PATH/OBSIDIAN_OUTPUT_DIR/<FILENAME_FORMAT>.md` に日付別で出力。

```markdown
---
date: 2026-02-21
type: x-posts
---

## Analytics

| Posts | Like | RT | Reply | Imp | Cost |
|------:|-----:|---:|------:|----:|-----:|
| 5 | 23 | 4 | 2 | 1500 | $0.025 |

---

## [2026-02-21 14:30](https://x.com/username/status/xxxxx)

投稿本文テキスト

[ページタイトル](https://example.com/article)

![](media/3_xxxxxxxxx.jpg)

| Like | RT | Reply | Imp |
|-----:|---:|------:|----:|
| 5 | 2 | 1 | 120 |

---

## Likes

### [2026-02-21 10:15](https://x.com/other_user/status/zzzzz) @other_user

いいねした投稿本文
```

### 出力の特徴

- **YAML front matter**: `date` と `type: x-posts` を付与
- **Analytics セクション**: RT を除いた自身の投稿の日次集計と API 推定コスト
- **見出しリンク**: 各投稿の見出しが X の投稿 URL へのリンク
- **URL 展開・メディア埋め込み**: t.co URL をタイトル付きリンクに変換し、画像・動画をローカル保存して埋め込み
- **長文・記事対応**: `note_tweet` 全文および `article`（タイトル・カバー画像・本文）を出力
- **引用 RT・リプライ**: blockquote で再帰展開（最大 5 段階）
- **自己リプライチェーン**: スレッドとして 1 つのセクションにまとめて出力
- **純粋な RT**: 引用のみ表示（メトリクスなし）
- **いいね (`## Likes`)**: 元の投稿日 (JST) のファイル末尾へ追記（RT と重複する投稿は自動除外）

## セットアップ

### 1. X API の準備

#### API プラン（2026年最新）

X API の料金体系は従来の月額サブスクリプション（Free / Basic / Pro）が廃止・新規受付終了となり、現在は **Pay-Per-Use（従量課金制）** と **Enterprise** の2本立てとなっている。

| プラン | 月額固定費 | 読み取り上限 | ツイート読み取り単価 | 備考 |
|--------|-----------|-------------|---------------------|------|
| **Pay-Per-Use** | **\$0（従量課金）** | **300万件/月** | **\$0.005 / 件** | **現行の標準プラン（クレジット事前購入制）** |
| Enterprise | 個別見積もり | カスタム | カスタム | 大規模・法人向け |

※ 従来の Free / Basic（\$200/月）/ Pro（\$5,000/月）プランは新規受付が終了し、Pay-Per-Use へ移行されている。

**Pay-Per-Use の主な単価とコスト目安:**

- **ポスト読み取り（Post Read）**: \$0.005 / 件（タイムライン取得・いいね取得ともに API から返却された件数に応じて課金）
- **ユーザー情報読み取り（User Read）**: \$0.010 / 件
- **1日 10 件の投稿 + 差分いいね 20 件を毎日取得**: 約 30 件 × 30 日 × \$0.005 = **約 \$4.50 / 月**
- 意図しない高額課金を防ぐため、X Developer Console で **Spending Limit（支出上限）** を設定しておくことを推奨。
- 過去分の大量アーカイブには `--archive` モード（API 不使用・\$0）を利用できる。ブックマークは OAuth 2.0 必須かつ課金タイミングが増えるため対象外としている。

登録・クレジット管理: https://console.x.com （または https://developer.x.com/ ）

#### Developer アカウント・App の作成

1. https://console.x.com に X アカウントでログインし、開発者登録・プロジェクト／App を作成
2. クレジットをチャージし、Spending Limit を設定

#### OAuth 1.0a の設定

1. App → Settings → User authentication settings → 「Set up」
2. 以下を設定:
   - **App permissions**: 「Read」を選択
   - **Type of App**: 「Web App, Automated App or Bot」を選択
   - **Callback URI**: `https://example.com/callback`（ダミーで可）
   - **Website URL**: 自分の X プロフィール URL 等
3. 「Save」

**注意**: App permissions を後から変更した場合、Access Token の再生成が必要。

#### Keys and Tokens の取得

App → Keys and tokens タブで以下を取得:

| .env の変数名 | Developer Portal での表示名 | 取得ボタン |
|--------------|---------------------------|-----------|
| `X_API_KEY` | API Key (Consumer Key) | Consumer Keys → Regenerate |
| `X_API_SECRET` | API Key Secret (Consumer Secret) | Consumer Keys → Regenerate |
| `X_ACCESS_TOKEN` | Access Token | Authentication Tokens → Generate |
| `X_ACCESS_TOKEN_SECRET` | Access Token Secret | Authentication Tokens → Generate |

全て**一度だけしか表示されない**ため、即座に保存すること。

### 2. 環境設定

```bash
cp .env.example .env
```

`.env` を編集:

```env
X_API_KEY=取得した API Key
X_API_SECRET=取得した API Key Secret
X_ACCESS_TOKEN=取得した Access Token
X_ACCESS_TOKEN_SECRET=取得した Access Token Secret
OBSIDIAN_VAULT_PATH=/path/to/your/obsidian/vault
OBSIDIAN_OUTPUT_DIR=x-posts
CACHE_DIR=/tmp/x-importer/cache
LOG_DIR=/tmp/x-importer/logs
```

### 3. 依存関係インストール

```bash
uv sync
```

## 開発

```bash
# テスト実行
uv run pytest

# 型チェック
uv run mypy src/ tests/

# リント
uv run ruff check src/ tests/
```

## 参考 URL

- X Developer Console: https://console.x.com
- X Developer Portal: https://developer.x.com/
- X API ドキュメント: https://docs.x.com/
- OAuth 1.0a ドキュメント: https://docs.x.com/fundamentals/authentication/oauth-1-0a/api-key-and-secret
