# 課題1：NginxでRedisのTCP接続を8:2に負荷分散する

## 課題の要件との対応

| 要件 | 対応箇所 | 確認 |
| --- | --- | --- |
| Nginxで2台のRedisへTCP接続をロードバランスする | [`nginx.conf`](nginx.conf) の `stream` と `upstream` | 手順3 |
| `redis1` と `redis2` に8:2でコネクションを割り振る | `weight=8` / `weight=2` | 手順3で `redis1=16 redis2=4` |
| クライアントはNginxコンテナの6379番ポートでアクセスする | `listen 6379` とService `nginx` | 手順3で `PONG` |
| 設定が適用された状態で立ち上がるManifest | [`redis-lb.yaml`](redis-lb.yaml) と [`kustomization.yaml`](kustomization.yaml) | 手順2 |
| `redis1` と `redis2` は異なるService | Service `redis1` / `redis2` | 手順2の `get pods,svc` |
| クラスタリング不要、Docker Hubの公式イメージ | `nginx:1.30-alpine`、`redis:8.12-alpine` | — |
| 実行確認の手順書 | このREADMEの[実行確認手順](#実行確認手順) | — |

## 構成

`クライアント → nginx:6379 → redis1:6379（重み8） / redis2:6379（重み2）`

Nginxの `stream` でRedisのTCP接続を転送します。振り分けの単位は**コマンドではなくTCP接続**です。接続プールで長く使われる接続では、コマンド数や負荷は8:2になりません。

`redis1` と `redis2` はそれぞれ独立したServiceとDeploymentで、クラスタリングやデータ同期は行いません。片方に書き込んだキーを、別の接続で必ず読める構成ではありません。

```txt
task1/
├── nginx.conf           # Nginxの設定（単一の正）
├── redis-lb.yaml        # Namespace、Service、Deployment
├── kustomization.yaml   # nginx.conf からConfigMapを生成
└── verify.sh            # 8:2の振り分けを確認するスクリプト
```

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

### 設定と理由

| 設定 | 理由 |
| --- | --- |
| `weight=8` / `weight=2` | 重み付きラウンドロビンで、接続を8:2に振り分ける |
| `zone redis_backend 64k` | 振り分け状態は既定ではワーカープロセスごとに持つ。共有メモリに置き、ワーカー数（ここでは2）によらず全体で8:2にする |
| `server redis1:6379` | 同じNamespace内のService名。名前解決はNginxの起動時だけ行われる |
| `access_log /dev/stdout proxy` | `stream` はアクセスログが既定でオフ。接続ごとに振り分け先（`upstream=`）、転送バイト数、接続時間を出し、`kubectl logs` で追えるようにする |
| `listen 8081` | Kubernetesのプローブ専用。Redisへ接続せずに応答し、Nginx自体の生死だけを表す |
| `proxy_connect_timeout` / `proxy_next_upstream` / `max_fails` | 片方のRedisに接続できないときの動作を決める（次項） |

プローブを6379番へ向けない理由は2つあります。プローブのたびにRedisへの接続が1本作られ、振り分けの順番を消費します。また、Redisの起動前であれば上流の失敗として記録され、起動直後の比率がずれます。

### 片方のRedisに接続できないとき

両方のRedisが応答しているあいだ、比率は8:2のままです。接続の確立に失敗したときだけ、`proxy_next_upstream` でもう一方へ回します。試行は最初の1回を含めて2回までです。

| 状況 | 動作 |
| --- | --- |
| PodがなくなりServiceのエンドポイントが空いた | ClusterIP宛ての接続が即座に拒否される（`Connection refused`）。待ち時間なしでもう一方へ回る |
| Podはあるが応答しない | `proxy_connect_timeout 1s` で打ち切ってから、もう一方へ回る |
| 接続に失敗したサーバー | `max_fails=1` と `fail_timeout=10s` により、10秒間は振り分け先から外れる |
| 復旧した直後 | 重みが段階的に戻るため、しばらくは8:2にならない |
| TCP接続が確立したあとの切断 | 別のRedisへ送り直さない。コマンドが二重に実行されうるため |

## Kubernetesマニフェスト：[`redis-lb.yaml`](redis-lb.yaml) / [`kustomization.yaml`](kustomization.yaml)

`kubectl apply -k .` で作成されるリソースは次の8つです。

| リソース | 名前 | 役割 |
| --- | --- | --- |
| Namespace | `redis-lb-demo` | 以下のリソースをまとめる検証用Namespace |
| ConfigMap | `nginx-redis-config-<hash>` | `nginx.conf` から自動生成されるNginxの `stream` 設定 |
| Service | `redis1` / `redis2` | Redisを個別に指定できる接続先（各6379） |
| Deployment | `redis1` / `redis2` | Redis各1 Pod。`redis-cli ping` のreadinessProbeと、6379番のlivenessProbe付き |
| Service | `nginx` | クライアントからの接続先（6379） |
| Deployment | `nginx` | ConfigMapを `/etc/nginx/nginx.conf` にマウント。プローブは専用の8081番ポートへ向ける |

- **設定の管理**：二重管理を避けるため `nginx.conf` を単一の正とし、`kustomization.yaml` の `configMapGenerator` でConfigMapを生成します。ConfigMap名に内容のハッシュが付くため、`nginx.conf` を変更して `kubectl apply -k .` を再実行すると、NginxのPodも自動で再作成されます。
- **Service**：すべてクラスター内向けの `ClusterIP` で、selectorのラベルで対応するDeploymentのPodだけを選びます。
- **リソース**：各コンテナにCPU・メモリの `requests` とメモリの `limits` を設定しています。
- **権限**：`securityContext` で権限昇格を禁止し、ケーパビリティは起動時のユーザー切り替えに必要な3つ（`CHOWN` / `SETGID` / `SETUID`）だけを残しています。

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

`PONG` が10回返ります。Nginxのログには、`redis2` への `connect() failed (111: Connection refused)` が出たあと、`redis1` のClusterIPへ転送した行が並びます。コマンド先頭の `sleep 2` は、Podの起動直後に出力した行が端末に届かないことがあるために入れています。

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

## 意図的に省いたもの

動作確認用の構成に絞っています。検証用クラスター内で使い、外部には公開しないでください。

| 省いたもの | 現在の構成 | 本番で必要な場合 |
| --- | --- | --- |
| Redisの認証、TLS、永続化 | いずれも未設定 | 認証とTLSを有効にし、データは永続ボリュームに置く |
| Nginxの冗長化 | 1 Pod。再作成のあいだは接続できず、既存のTCP接続も切れる | 複数レプリカにし、同時に止まらないようにする |
| クラスター外への公開 | `ClusterIP` のみ | 公開範囲を決めたうえでServiceの種類と通信制限を設計する |
| イメージの固定 | タグ指定。同じタグでもパッチ更新で中身が変わる | ダイジェストで固定する |
| 無通信の接続の扱い | `proxy_timeout` は既定の10分。それ以上使われない接続は切れる | クライアントの接続プールの設定に合わせて調整する |
| 接続先の名前解決 | Nginxの起動時だけ。ClusterIPが変わらない前提 | Serviceを作り直したときはNginxを再起動する |
| 完全な非root実行 | コンテナはrootで起動し、公式イメージが専用ユーザーへ切り替える | 最初から非rootで動く構成にする |
