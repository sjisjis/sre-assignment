# 課題1：NginxでRedisのTCP接続を8:2に負荷分散する

## 構成

`クライアント → nginx:6379 → redis1:6379（重み8） / redis2:6379（重み2）`

Nginxの `stream` でRedisのTCP接続を転送します。振り分けの単位は**コマンドではなくTCP接続**です。`redis1` と `redis2` はそれぞれ独立したServiceとDeploymentで、クラスタリングやデータ同期は行いません。片方に書き込んだキーを、別の接続で必ず読める構成ではありません。

## Nginx設定：[`nginx.conf`](nginx.conf)

要点は、`http` ではなく `stream` でTCP接続を転送し、upstreamに重みを付けているところです。

```nginx
stream {
    access_log /dev/stdout proxy;   # log_format proxy に $upstream_addr を含める

    upstream redis_backend {
        zone redis_backend 64k;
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

    server {
        listen 8081;                # プローブ専用
        access_log off;
        return "ok\n";
    }
}
```

`weight` で重み付きラウンドロビンの比率を指定します。振り分け状態はワーカープロセスごとに持つのが既定ですが、`zone` で共有メモリに置くことで、ワーカー数（ここでは2）によらず全体で8:2になります。`redis1` と `redis2` は同じNamespace内のService名です。名前解決はNginxの起動時だけ行われ、ServiceのClusterIPが変わらない前提で成り立っています。

`stream` はアクセスログが既定でオフです。接続ごとに振り分け先（`upstream=`）、転送バイト数、接続時間を標準出力へ出し、`kubectl logs` で追えるようにしています。

8081番はKubernetesのプローブ専用です。6379番をプローブすると、そのたびにRedisへの接続が1本作られて振り分けの順番を消費します。Redisの起動前であれば上流の失敗として記録され、起動直後の比率もずれます。8081番はRedisへ接続せずに応答するので、Nginx自体の生死だけを表します。

両方のRedisが応答しているときの比率は変わりません。変わるのは、片方に接続できないときです。接続の確立に失敗すると、`proxy_next_upstream` でもう一方へ回します。試行は最初の1回を含めて2回までです。失敗の現れ方は2通りあります。

- PodがなくなってServiceのエンドポイントが空いた場合は、ClusterIP宛ての接続が即座に拒否されます（`Connection refused`）。待ち時間なしでもう一方へ回ります。
- Podはあるが応答しない場合は、`proxy_connect_timeout 1s` で打ち切ってからもう一方へ回ります。

接続に失敗したサーバーは `max_fails=1` と `fail_timeout=10s` により、10秒間は振り分け先から外れます。復旧直後は重みが段階的に戻るため、しばらくは8:2になりません。TCP接続が確立したあとの通信は、別のRedisへ送り直しません。コマンドが二重に実行されうるためです。無通信の接続を切る `proxy_timeout` は既定の10分のままです。

## Kubernetesマニフェスト：[`redis-lb.yaml`](redis-lb.yaml) / [`kustomization.yaml`](kustomization.yaml)

二重管理を避けるため、`nginx.conf` を単一の正とし、`kustomization.yaml` の `configMapGenerator` で ConfigMap を生成します。`kubectl apply -k .` で作成されるリソースは次の8つです。

| リソース | 名前 | 役割 |
| --- | --- | --- |
| Namespace | `redis-lb-demo` | 以下のリソースをまとめる検証用Namespace |
| ConfigMap | `nginx-redis-config-<hash>` | `nginx.conf` から自動生成されるNginxの `stream` 設定 |
| Service | `redis1` / `redis2` | Redisを個別に指定できる接続先（各6379） |
| Deployment | `redis1` / `redis2` | Redis各1 Pod。`redis-cli ping` のreadinessProbeと、6379番のlivenessProbe付き |
| Service | `nginx` | クライアントからの接続先（6379） |
| Deployment | `nginx` | ConfigMapを `/etc/nginx/nginx.conf` にマウント。プローブは専用の8081番ポートへ向ける |

NginxとRedisはDocker Hubの公式イメージ（`nginx:1.30-alpine`、`redis:8.12-alpine`）を使います。各Serviceはクラスター内向けの `ClusterIP` で、selectorのラベルで対応するDeploymentのPodだけを選びます。各コンテナにはCPU・メモリの `requests` とメモリの `limits` を設定しています。`securityContext` では権限昇格を禁止し、ケーパビリティは起動時のユーザー切り替えに必要な3つ（`CHOWN` / `SETGID` / `SETUID`）だけを残しています。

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

このディレクトリで実行します。Namespace `redis-lb-demo` もあわせて作成されます。

```bash
kubectl apply -k .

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

期待結果は `PONG` と `redis1=16 redis2=4 other=0` です。接続エラーが出る場合や比率が合わない場合は、両方のRedisがReadyであることを確認し、ほかのクライアントが接続していない状態で再実行します。

振り分け先はNginxのアクセスログでも確認できます。`upstream=` が各ServiceのClusterIPです。

```bash
kubectl -n redis-lb-demo get svc redis1 redis2
kubectl -n redis-lb-demo logs deployment/nginx --tail=20
```

```txt
2026-12-14T12:59:33+00:00 client=10.244.0.18 upstream=10.96.13.18:6379 status=200 sent=632 received=26 session_time=0.000 connect_time=0.000
```

### 4. 片方のRedisが止まったときの動作を確認する（任意）

`redis2` を止めても、Nginx経由の接続がすべて `redis1` へ回ることを確認します。

```bash
kubectl -n redis-lb-demo scale deployment redis2 --replicas=0
kubectl -n redis-lb-demo wait --for=delete pod -l app=redis2 --timeout=60s

kubectl -n redis-lb-demo run redis-lb-failover --rm -i --restart=Never \
  --image=docker.io/library/redis:8.12-alpine -- \
  sh -c 'sleep 2; for i in $(seq 1 10); do redis-cli -h nginx -p 6379 PING; done'

kubectl -n redis-lb-demo logs deployment/nginx --tail=20
```

`PONG` が10回返ります。Nginxのログには、`redis2` への `connect() failed (111: Connection refused)` が出たあと、`redis1` のClusterIPへ転送した行が並びます。

確認後は元に戻します。復旧直後は重みが段階的に戻り8:2にならないため、Nginxを再起動して振り分け状態を初期化してから、手順3を再実行します。

```bash
kubectl -n redis-lb-demo scale deployment redis2 --replicas=1
kubectl -n redis-lb-demo rollout status deployment/redis2 --timeout=120s
kubectl -n redis-lb-demo rollout restart deployment/nginx
kubectl -n redis-lb-demo rollout status deployment/nginx --timeout=120s
```

### 5. 後片付け

Namespaceごと、作成したリソースを削除します。

```bash
kubectl delete -k .
```

検証用クラスターごと削除する場合は、次も実行します。

```bash
kind delete cluster --name redis-lb
```

## 検証用構成の注意点

- Redisの認証、TLS、永続化は設定していません。検証用クラスター内で使い、外部には公開しないでください。
- `kustomization.yaml` の `configMapGenerator` が内容ハッシュ付きのConfigMap名を生成するため、`nginx.conf` を変更して `kubectl apply -k .` を再実行すると、Nginx Podも自動で再作成されます。
- 8:2になるのは接続数です。接続プールで長く使われる接続では、コマンド数や負荷は8:2になりません。
- イメージはタグ指定です。同じタグでもパッチ更新で中身が変わるため、本番ではダイジェストで固定します。
- Nginxは1 Podのため、再作成のあいだは接続できず、既存のTCP接続も切れます。
