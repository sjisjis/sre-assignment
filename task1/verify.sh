#!/bin/sh
set -eu

redis-cli -h nginx -p 6379 PING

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
