# 課題1：NginxでRedisのTCP接続を8:2に負荷分散する

## 構成

`クライアント → nginx:6379 → redis1:6379（重み8） / redis2:6379（重み2）`

Nginxの `stream` でRedisのTCP接続を転送します。振り分けの単位は**コマンドではなくTCP接続**です。`redis1` と `redis2` はそれぞれ独立したServiceとDeploymentで、クラスタリングやデータ同期は行いません。片方に書き込んだキーを、別の接続で必ず読める構成ではありません。

## Nginx設定：[`nginx.conf`](nginx.conf)

要点は、`http` ではなく `stream` でTCP接続を転送し、upstreamに重みを付けているところです。

```nginx
stream {
    upstream redis_backend {
        server redis1:6379 weight=8 max_fails=1 fail_timeout=10s;
        server redis2:6379 weight=2 max_fails=1 fail_timeout=10s;
    }

    server {
        listen 6379;
        proxy_pass redis_backend;
        proxy_connect_timeout 1s;
        proxy_next_upstream on;
        proxy_next_upstream_tries 2;
    }
}
```

`weight` で重み付きラウンドロビンの比率を指定します。検証時に振り分け状態が複数ワーカーに分かれないよう、ワーカー数は1に固定しています。`redis1` と `redis2` は同じNamespace内のService名です。

両方のRedisが応答しているときの比率は変わりません。変わるのは、片方に接続できないときです。PodがReadyでなくなるとServiceのエンドポイントが空き、そのClusterIP宛てのパケットは捨てられます。接続の確立は `proxy_connect_timeout 1s` で打ち切り、`proxy_next_upstream` でもう一方へ回します。試行は最初の1回を含めて2回までです。接続に失敗したサーバーは `max_fails=1` と `fail_timeout=10s` により、10秒間は振り分け先から外れます。TCP接続が確立したあとの通信は、別のRedisへ送り直しません。コマンドが二重に実行されうるためです。無通信の接続を切る `proxy_timeout` は既定の10分のままです。

## Kubernetesマニフェスト：[`redis-lb.yaml`](redis-lb.yaml) / [`kustomization.yaml`](kustomization.yaml)

二重管理を避けるため、`nginx.conf` を単一の正とし、`kustomization.yaml` の `configMapGenerator` で ConfigMap を生成します。`kubectl apply -k .` で作成されるリソースは次の7つです。

| リソース | 名前 | 役割 |
| --- | --- | --- |
| ConfigMap | `nginx-redis-config-<hash>` | `nginx.conf` から自動生成されるNginxの `stream` 設定 |
| Service | `redis1` / `redis2` | Redisを個別に指定できる接続先（各6379） |
| Deployment | `redis1` / `redis2` | Redis各1 Pod。`redis-cli ping` のreadinessProbe付き |
| Service | `nginx` | クライアントからの接続先（6379） |
| Deployment | `nginx` | ConfigMapを `/etc/nginx/nginx.conf` にマウント。6379番ポートのreadinessProbe付き |

NginxとRedisはDocker Hubの公式イメージ（`nginx:1.30-alpine`、`redis:8.12-alpine`）を使います。各Serviceはクラスター内向けの `ClusterIP` で、selectorのラベルで対応するDeploymentのPodだけを選びます。

## 実行確認手順

### 1. Kubernetesクラスターを作成する

[ルートREADMEの前提環境](../README.md#前提環境の準備macos)のとおりツールをインストールし、Docker Desktopを起動してから、kindで検証用クラスターを作成します。kubectlの接続先（コンテキスト）は、クラスター作成時に登録されます。

```bash
kind create cluster --name redis-lb --wait 120s
kubectl config current-context
kubectl cluster-info
```

`kubectl config current-context` の結果が `kind-redis-lb` であることを確認してから次へ進みます。本番など、別のクラスターを指した状態で実行しないでください。

すでに同名のクラスターがある場合は、作成せずに接続設定を戻します。

```bash
kind export kubeconfig --name redis-lb
kubectl config current-context
```

### 2. 起動する

このディレクトリで実行します。

```bash
kubectl create namespace redis-lb-demo
kubectl -n redis-lb-demo apply -k .

for name in redis1 redis2 nginx; do
  kubectl -n redis-lb-demo rollout status deployment/$name --timeout=120s || break
done

kubectl -n redis-lb-demo get pods,svc
kubectl -n redis-lb-demo exec deployment/nginx -- nginx -t
```

3つのPodが `Running` かつ `READY 1/1` になり、`nginx -t` が成功してから次へ進みます。

### 3. Nginxの6379番ポートと振り分けを確認する

同梱の検証スクリプト [`verify.sh`](verify.sh) を一時クライアントPodに渡して実行します。スクリプト内では各Redisに直接接続して `INFO server` の `run_id` を控え、Nginx経由で20回の独立したTCP接続を照合します。実行終了後、クライアントPodは `--rm` で自動削除されます。

```bash
kubectl -n redis-lb-demo run redis-lb-check --rm -i --restart=Never \
  --image=docker.io/library/redis:8.12-alpine -- sh < verify.sh
```

期待結果は `PONG` と `redis1=16 redis2=4 other=0` です。接続エラーが出る場合や比率が合わない場合は、両方のRedisがReadyであることを確認し、ほかのクライアントが接続していない状態で再実行します（`nginx` の `readinessProbe` が20回テストの途中に割り込んだ場合は比率がわずかにずれることがあります）。必要に応じて `kubectl -n redis-lb-demo logs deployment/nginx` でログを確認します。

### 4. 後片付け

作成したリソースを削除します。Namespaceもあわせて消す場合は `delete namespace` も実行します。

```bash
kubectl -n redis-lb-demo delete -k .
kubectl delete namespace redis-lb-demo
```

検証用クラスターごと削除する場合は、次も実行します。

```bash
kind delete cluster --name redis-lb
```

## 検証用構成の注意点

- Redisの認証、TLS、永続化は設定していません。検証用クラスター内で使い、外部には公開しないでください。
- `kustomization.yaml` の `configMapGenerator` が内容ハッシュ付きのConfigMap名を生成するため、`nginx.conf` を変更して `kubectl -n redis-lb-demo apply -k .` を再実行すると、Nginx Podも自動で再作成されます。
