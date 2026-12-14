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
└── public/
    ├── index.html
    ├── sample.jpg   # 確認用のJPEG画像
    └── sample.png   # 確認用のPNG画像
```

Composeは `public/` をコンテナのカレントディレクトリに設定します。サーバーのソースコードは別の場所に置くため、配信対象にはなりません。

## 実装：[`server.py`](server.py)

ネットワーク処理はPython標準ライブラリの `socket` のみで、`http.server` のようなHTTP実装は使っていません。

- `socket → bind → listen → accept` でTCP接続を受け、同時に処理するのは8接続までです。ChromeがHTMLと画像を並行取得するためです。上限を超えた接続はワーカーを使わず `503 Service Unavailable` と `Retry-After: 1` を返して閉じます。
- TCPはバイトストリームなので、1回の `recv` でリクエスト全体が届くとは限りません。ヘッダーの終端 `\r\n\r\n` まで読み続け、上限は8KB、読み始めからの総期限は5秒です。
- リクエストラインからメソッドとパスを取り出し、GET以外は405、不正なリクエストは400を返します。
- レスポンスは、ステータスライン、`Content-Type`、本文のバイト数である `Content-Length`、`Connection: close`、空行、本文の順に組み立てます。1接続につき1リクエストで、永続接続は扱いません。
- ファイルはURLデコード後にパスを解決し、カレントディレクトリ配下にあることを確認してから、`Content-Length` にファイルサイズを入れて本文をチャンクで送ります。`../` やシンボリックリンクで配信範囲の外へは出られません。

ディレクトリ一覧や `/` から `/index.html` への自動変換は行いません。SIGTERM を受けると新規の受付を止め、処理中の応答が終わってから終了します。ローカル学習用の実装で、TLSや永続接続には対応していません。

## 実行環境：[`compose.yml`](compose.yml)

- `python:3.15-alpine` で `/app/server.py` を実行します。
- `public/` を読み取り専用で `/www` にマウントし、そこをカレントディレクトリ（`working_dir`）にします。ソースコードは `/app` に分けるため、配信対象にはなりません。
- ポートはホストのループバック（`127.0.0.1:8080`）にだけ公開します。

確認用のHTML、JPEG画像、PNG画像は `public/index.html`、`public/sample.jpg`、`public/sample.png` として同梱しています。

## 実行確認手順

### 1. 起動する

[ルートREADMEの前提環境](../README.md#前提環境の準備macos)を準備してDocker Desktopを起動し、`compose.yml` があるこのディレクトリから実行します。

```bash
docker compose up -d
docker compose ps
docker compose logs -f http
```

ログに `Serving /www on 0.0.0.0:8080` が表示されれば起動しています。ホスト側で8080番が使用済みなら、Composeのポート指定を `127.0.0.1:18080:8080` に変え、以降のURLも18080番に読み替えます。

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

### 3. 停止する

```bash
docker compose down
```
