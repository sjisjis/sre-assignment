# SRE Assignment

- [課題1：NginxでRedisのTCP接続を8:2に負荷分散する](task1/README.md)
- [課題2：Socket APIで簡易HTTPサーバーを実装する](task2/README.md)

各課題の実行確認手順は、それぞれのREADMEに記載しています。

同じ確認は、GitHub Actions（[`.github/workflows/verify.yml`](.github/workflows/verify.yml)）でもpull requestと `main` へのpushのたびに実行します。課題1はkind上で8:2の振り分けと片方停止時の動作を、課題2はComposeで起動して各レスポンスを確認します。

## 前提環境の準備（macOS）

macOSで、課題1はkind上のKubernetesクラスター、課題2はDocker Composeで実行する想定です。コンテナイメージを取得するため、インターネット接続も必要です。

| ツール | 用途 |
| --- | --- |
| Homebrew | 下記ツールのインストール |
| Docker Desktop | Docker Engine、Docker CLI、Docker Compose。kindの実行基盤でもある |
| kubectl | Kubernetesクラスターの操作（課題1） |
| kind | Docker上に検証用Kubernetesクラスターを作成（課題1） |
| Chrome | HTTPサーバーの動作確認（課題2） |

### 1. ツールをインストールする

Homebrewが入っていない場合は、先に[Homebrew公式サイト](https://brew.sh/)の手順でインストールします。

```bash
brew install --cask docker-desktop
brew install kubectl kind
```

Chromeが入っていない場合だけ、追加でインストールします。

```bash
brew install --cask google-chrome
```

Docker ComposeはDocker Desktopに含まれているため、個別のインストールは不要です。

### 2. Docker Desktopを起動して確認する

Docker Desktopを起動し、Engineの起動が完了してから確認します。

```bash
open -a Docker

docker version
docker compose version
kubectl version --client
kind version
```

`docker version` でClientだけでなくServerの情報も表示されれば、Engineに接続できています。

