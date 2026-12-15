# 課題2：Socket APIで簡易HTTPサーバーを実装する

## 課題の要件との対応

| 要件 | 対応箇所 | 確認 |
| --- | --- | --- |
| 低水準ネットワークAPI（Socket API）で実装する | [`server.py`](server.py)。Python標準ライブラリの `socket` のみで、`http.server` のようなHTTP実装は使わない | — |
| `GET /ping` に `pong` を返す | `handle()` の `/ping` の分岐 | 手順2 |
| それ以外のパスはカレントディレクトリのファイルを返し、なければ404 | `ROOT = Path.cwd()` を起点にパスを解決 | 手順2 |
| html、jpeg、pngに適切な `Content-Type` を設定する | `CONTENT_TYPES` | 手順2 |
| Chromeで動作確認できる | `public/` に確認用のHTMLと画像を同梱 | 手順2 |
| `compose.yml` と手順書 | [`compose.yml`](compose.yml) と、このREADMEの[実行確認手順](#実行確認手順) | 手順1 |

課題に指定がなく、こちらで決めた点は次のとおりです。

- `/ping` の本文は改行なしの `pong` で、`Content-Type` は `text/plain; charset=utf-8`。同名のファイルがあっても `/ping` を優先します。
- `.html` / `.htm` は `text/html; charset=utf-8`、`.jpg` / `.jpeg` は `image/jpeg`、`.png` は `image/png`。その他は `application/octet-stream`。
- クエリ文字列は無視します（`/ping?a=1` も `pong`）。

## ファイル構成

```txt
task2/
├── compose.yml
├── server.py
├── verify.sh        # ステータスとContent-Typeの一括確認
└── public/          # 配信対象。コンテナのカレントディレクトリになる
    ├── index.html
    ├── sample.jpg   # 確認用のJPEG画像
    └── sample.png   # 確認用のPNG画像
```

## 実装：[`server.py`](server.py)

### 1リクエストの流れ

1. **受付**：`socket → bind → listen → accept` でTCP接続を受けます。
2. **読み取り**：TCPはバイトストリームなので、1回の `recv` でリクエスト全体が届くとは限りません。ヘッダーの終端 `\r\n\r\n` まで読み続けます。上限は8KB（超えたら431）、読み始めからの総期限は5秒です。
3. **解析**：リクエストラインからメソッドとパスを取り出します。不正なリクエストは400、GET以外は405を返します。
4. **ファイルの特定**：URLデコード後にパスを解決し、カレントディレクトリ配下にあることを確認します。`../` やシンボリックリンクで配信範囲の外へは出られません。
5. **応答**：ステータスライン、`Content-Type`、`Content-Length`、`Connection: close`、空行、本文の順に送ります。ファイルはサイズを `Content-Length` に入れ、本文をチャンクで送ります。
6. **切断**：1接続につき1リクエストで、応答後に切断します。

### 同時接続の扱い

| 状態 | 動作 |
| --- | --- |
| 同時8接続まで | すぐに処理する。ChromeがHTMLと画像を並行取得するため |
| ワーカーに空きがない | 32本まで順番待ちにする |
| 順番待ちも埋まった | ワーカーを使わず `503 Service Unavailable` と `Retry-After: 1` を返して閉じる |

何も送ってこない接続がワーカーを占有していても、後続は断られず、最大5秒（ヘッダーの総期限）待って処理されます。

### ログと終了

- レスポンスごとに、リクエスト行と返したヘッダーを1回の出力にまとめてログへ出します。並行リクエストでも行は混ざりません。
- タイムアウトやクライアント切断は `!!! <接続元> <例外>` の行で記録します。
- SIGTERMを受けると新規の受付を止め、処理中の応答が終わってから終了します。順番待ちの接続は処理せずに閉じます。

## 意図的に省いたもの

課題の「完全なHTTPサーバーは不要」に沿って、Chromeでの動作確認に必要な範囲に絞っています。

| 省いたもの | 現在の動作 | 本番で必要な場合 |
| --- | --- | --- |
| 永続接続（keep-alive） | 毎回 `Connection: close` で切断 | Nginxなどの既製サーバーに任せる |
| GET以外のメソッド（HEAD、POSTなど） | `405` と `Allow: GET` | 同上 |
| リクエスト本文、分割転送（chunked） | 読まない | 同上 |
| 条件付き・範囲リクエスト、キャッシュ用ヘッダー | 常に全体を `200` で返す | 同上 |
| TLS、HTTP/2 | 平文のHTTP/1.1のみ | 前段のロードバランサーやNginxで終端する |
| ディレクトリ一覧、`/` → `/index.html` の変換 | `404` | 静的ファイル配信はNginxやCDNに任せる |
| html・jpeg・png以外のContent-Type | `application/octet-stream` | 同上 |

## 実行環境：[`compose.yml`](compose.yml)

- `python:3.15-alpine` で `/app/server.py` を実行します。
- `public/` を読み取り専用で `/www` にマウントし、そこをカレントディレクトリ（`working_dir`）にします。ソースコードは `/app` に分けるため、配信対象にはなりません。
- ポートはホストのループバック（`127.0.0.1:8080`）にだけ公開します。
- 配信専用なので、非rootユーザー（`nobody`）、読み取り専用のルートファイルシステム、ケーパビリティなしで動かします。
- `healthcheck` で30秒ごとに `/ping` を確認します。

## 実行確認手順

### 1. 起動する

[ルートREADMEの前提環境](../README.md#前提環境の準備macos)を準備してDocker Desktopを起動し、`compose.yml` があるこのディレクトリから実行します。

```bash
docker compose up -d --wait
docker compose ps
```

`--wait` はヘルスチェックが通るまで待ちます。`docker compose ps` の `STATUS` が `healthy` であれば起動しています。ホスト側で8080番が使用済みなら、Composeのポート指定を `127.0.0.1:18080:8080` に変え、以降のURLも18080番に読み替えます。

ログは別ターミナルで開いたままにしておきます。先頭に `Serving /www on 0.0.0.0:8080` が出て、以降はリクエスト行と返したレスポンスヘッダー（`Content-Type` / `Content-Length` など）がそのまま出ます。

```bash
docker compose logs -f http
```

### 2. Chromeで確認する

Chromeの開発者ツールで **Network** タブを開き、以下のURLにアクセスします。ステータスは一覧の **Status**、`Content-Type` は対象リクエストを開いた **Headers → Response Headers**、またはログの出力で確認します。

| URL | 期待する結果 | Content-Type |
| --- | --- | --- |
| `http://127.0.0.1:8080/ping` | `200`。`pong` が表示される | `text/plain; charset=utf-8` |
| `http://127.0.0.1:8080/index.html` | `200`。見出しと2枚の画像が表示される | `text/html; charset=utf-8` |
| `http://127.0.0.1:8080/sample.jpg` | `200`。JPEG画像が表示される | `image/jpeg` |
| `http://127.0.0.1:8080/sample.png` | `200`。PNG画像が表示される | `image/png` |
| `http://127.0.0.1:8080/missing.html` | `404`。`Not Found` が表示される | `text/plain; charset=utf-8` |

ログ例（`/ping`）:

```txt
>>> GET /ping HTTP/1.1
HTTP/1.1 200 OK
Content-Type: text/plain; charset=utf-8
Content-Length: 4
Connection: close
---
```

確認中、次の3つもログに出ますが、いずれも問題ありません。

| ログに出るもの | 理由 |
| --- | --- |
| `/favicon.ico` の `404` | Chromeが自動で取得する。ファイルを置いていないための結果で、仕様どおり |
| `!!! <接続元> TimeoutError: timed out` | Chromeは使わない接続を先に開いておくことがある。5秒間何も送られなかった接続を閉じた記録 |
| 30秒ごとの `GET /ping` | Composeのヘルスチェック |

### 3. コマンドでまとめて確認する（任意）

[`verify.sh`](verify.sh) は、上の表の5件に加えて、配信範囲の外を指すパス（404）とGET以外のメソッド（405）を `curl` で確認します。

```bash
./verify.sh
```

すべての行が `OK` で、終了コードが0になります。ポートを変えた場合は `./verify.sh http://127.0.0.1:18080` のようにURLを渡します。

### 4. 停止する

```bash
docker compose down
```
