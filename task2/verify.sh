#!/bin/sh
# 起動中のサーバーに対して、ステータスとContent-Typeをまとめて確認する。
# 使い方: ./verify.sh [ベースURL]
set -eu

base=${1:-http://127.0.0.1:8080}
failed=0

check() {
  method=$1 path=$2 want_status=$3 want_type=$4
  got=$(curl -s -o /dev/null --path-as-is -X "$method" \
    -w '%{http_code} %{content_type}' "$base$path") || got="接続失敗"
  if [ "$got" = "$want_status $want_type" ]; then
    printf 'OK   %-4s %-22s %s\n' "$method" "$path" "$got"
  else
    printf 'FAIL %-4s %-22s %s（期待: %s %s）\n' "$method" "$path" "$got" "$want_status" "$want_type"
    failed=1
  fi
}

text='text/plain; charset=utf-8'
check GET  /ping              200 "$text"
check GET  /index.html        200 'text/html; charset=utf-8'
check GET  /sample.jpg        200 image/jpeg
check GET  /sample.png        200 image/png
check GET  /missing.html      404 "$text"
check GET  /../server.py      404 "$text"
check GET  /%2e%2e/server.py  404 "$text"
check POST /ping              405 "$text"

body=$(curl -s "$base/ping") || body=""
if [ "$body" = "pong" ]; then
  echo 'OK   /ping の本文は pong'
else
  echo "FAIL /ping の本文: $body"
  failed=1
fi

exit "$failed"
