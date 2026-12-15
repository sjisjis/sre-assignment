# 課題2：Socket APIで簡易HTTPサーバーを実装する

## 仕様

- `GET /ping` → `200 OK` と本文 `pong`（改行なし）。
- それ以外の `GET` → カレントディレクトリ内に対象ファイルがあれば `200 OK` で返し、なければ `404 Not Found`。
- `.html` / `.htm` は `text/html; charset=utf-8`、`.jpg` / `.jpeg` は `image/jpeg`、`.png` は `image/png`。その他は `application/octet-stream`。
- Python標準ライブラリの `socket` でTCP接続を受け付け、HTTPリクエストの読み取りとレスポンスの組み立てを行います。1接続につき1リクエストを処理し、レスポンス後に切断します。

## ファイル構成

```txt
task2/
├── compose.yml
├── server.py
├── verify.sh        # ステータスとContent-Typeの一括確認
└── public/
    ├── index.html
    ├── sample.jpg   # 確認用のJPEG画像
    └── sample.png   # 確認用のPNG画像
```

Composeは `public/` をコンテナのカレントディレクトリに設定します。サーバーのソースコードは別の場所に置くため、配信対象にはなりません。

## 実装：[`server.py`](server.py)

ネットワーク処理はPython標準ライブラリの `socket` のみで、`http.server` のようなHTTP実装は使っていません。

- `socket → bind → listen → accept` でTCP接続を受け、同時に処理するのは8接続までです。ChromeがHTMLと画像を並行取得するためです。ワーカーに空きがない接続は32本まで順番待ちにし、それも埋まったときだけ、ワーカーを使わず `503 Service Unavailable` と `Retry-After: 1` を返して閉じます。何も送ってこない接続がワーカーを占有していても、後続は断られず、最大5秒（ヘッダーの総期限）待って処理されます。
- TCPはバイトストリームなので、1回の `recv` でリクエスト全体が届くとは限りません。ヘッダーの終端 `\r\n\r\n` まで読み続け、上限は8KB、読み始めからの総期限は5秒です。
- リクエストラインからメソッドとパスを取り出し、GET以外は405、不正なリクエストは400を返します。
- レスポンスは、ステータスライン、`Content-Type`、本文のバイト数である `Content-Length`、`Connection: close`、空行、本文の順に組み立てます。1接続につき1リクエストで、永続接続は扱いません。
- ファイルはURLデコード後にパスを解決し、カレントディレクトリ配下にあることを確認してから、`Content-Length` にファイルサイズを入れて本文をチャンクで送ります。`../` やシンボリックリンクで配信範囲の外へは出られません。

- レスポンスごとに、リクエスト行と返したヘッダーを1回の出力にまとめてログへ出します。並行リクエストでも行は混ざりません。タイムアウトやクライアント切断は `!!! <接続元> <例外>` の行で記録します。

SIGTERM を受けると新規の受付を止め、処理中の応答が終わってから終了します。順番待ちの接続は処理せずに閉じます。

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
- `healthcheck` で30秒ごとに `/ping` を確認します。このリクエストもログに出ます。

確認用のHTML、JPEG画像、PNG画像は `public/index.html`、`public/sample.jpg`、`public/sample.png` として同梱しています。

## 実行確認手順

### 1. 起動する

[ルートREADMEの前提環境](../README.md#前提環境の準備macos)を準備してDocker Desktopを起動し、`compose.yml` があるこのディレクトリから実行します。

```bash
docker compose up -d --wait
docker compose ps
docker compose logs -f http
```

`--wait` はヘルスチェックが通るまで待ちます。`docker compose ps` の `STATUS` が `healthy` で、ログに `Serving /www on 0.0.0.0:8080` が表示されれば起動しています。ホスト側で8080番が使用済みなら、Composeのポート指定を `127.0.0.1:18080:8080` に変え、以降のURLも18080番に読み替えます。

別ターミナルで `docker compose logs -f http` を開いたまま次の確認をすると、リクエスト行と返したレスポンスヘッダー（`Content-Type` / `Content-Length` など）がそのまま出ます。

### 2. Chromeで確認する

Chromeの開発者ツールで **Network** タブを開き、以下のURLにアクセスします。ステータスは一覧の **Status**、`Content-Type` は対象リクエストを開いた **Headers → Response Headers**、または `docker compose logs -f http` の出力で確認します。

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

Chromeは `/favicon.ico` を自動で取得するため、Networkタブとログに `404` が1件出ます。ファイルを置いていないための結果で、仕様どおりです。

Chromeは使わない接続を先に開いておくことがあり、5秒間何も送られなかった接続は `!!! <接続元> TimeoutError: timed out` とログに出ます。動作上の問題はありません。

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
