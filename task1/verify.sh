#!/bin/sh
set -eu

# Nginxの6379番ポート経由でRedisに届くことを確認する。
redis-cli -h nginx -p 6379 PING

# run_id はRedisが起動ごとに生成する識別子。応答したのがどちらのRedisかを見分けるのに使う。
run_id() {
  redis-cli -h "$1" -p 6379 --raw INFO server \
    | tr -d '\r' | sed -n 's/^run_id://p'
}

id1=$(run_id redis1)
id2=$(run_id redis2)
if [ -z "$id1" ] || [ -z "$id2" ] || [ "$id1" = "$id2" ]; then
  echo 'Redis 2台を識別できませんでした' >&2
  exit 1
fi

# redis-cli は実行のたびに新しいTCP接続を張る。重みの合計10の2周分にあたる20回を数える。
n1=0
n2=0
other=0
for i in $(seq 1 20); do
  id=$(run_id nginx)
  case "$id" in
    "$id1") n1=$((n1 + 1)) ;;
    "$id2") n2=$((n2 + 1)) ;;
    *) other=$((other + 1)) ;;
  esac
done

printf 'redis1=%s redis2=%s other=%s\n' "$n1" "$n2" "$other"
