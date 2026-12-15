import signal
import socket
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import unquote

# 配信範囲は起動時のカレントディレクトリ。シンボリックリンクを解決した実体のパスで持つ。
ROOT = Path.cwd().resolve()
HOST, PORT = "0.0.0.0", 8080
MAX_HEADER = 8192  # リクエストヘッダーの上限（バイト）。超えたら431。
MAX_WORKERS = 8  # 同時に処理する接続数。
MAX_QUEUE = 32  # ワーカーの空きを待たせる接続数。超えたら503。
HEADER_DEADLINE = 5  # ヘッダーを受け取りきるまでの総期限（秒）。
IO_TIMEOUT = 5  # 応答の送信1回あたりの期限（秒）。受け取らないクライアントで止まらないようにする。
CHUNK = 65536  # ファイルを読んで送る単位（バイト）。全体をメモリに載せない。
TEXT = "text/plain; charset=utf-8"
CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".htm": "text/html; charset=utf-8",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
}


def write_response(conn, status, content_length, body, content_type=TEXT, extra=(), request_line="-"):
    headers = [
        f"HTTP/1.1 {status}",
        f"Content-Type: {content_type}",
        f"Content-Length: {content_length}",
        "Connection: close",
        *extra,
    ]
    # 課題確認用: リクエスト行と返したヘッダーを docker compose logs で見えるようにする。
    # 並行リクエストで行が混ざらないよう、1回の出力にまとめる。
    print("\n".join([f">>> {request_line}", *headers, "---"]), flush=True)
    conn.sendall(("\r\n".join(headers) + "\r\n\r\n").encode("ascii"))
    # body はバイト列か、開いたファイル。ファイルは CHUNK ずつ読んで送る。
    if isinstance(body, (bytes, bytearray)):
        conn.sendall(body)
        return
    remaining = content_length
    while remaining > 0:
        chunk = body.read(min(CHUNK, remaining))
        if not chunk:
            # 送信中にファイルが短くなった。Content-Length に足りないまま切断する。
            break
        conn.sendall(chunk)
        remaining -= len(chunk)


def respond(conn, status, body, content_type=TEXT, extra=(), request_line="-"):
    write_response(conn, status, len(body), body, content_type, extra, request_line)


def send_file(conn, path, content_type, request_line):
    try:
        file = path.open("rb")
    except OSError:
        respond(conn, "404 Not Found", b"Not Found", request_line=request_line)
        return
    with file:
        # サイズは、これから読むのと同じファイルハンドルで測る。
        # パスで調べ直すと、その間にファイルが差し替わった場合に本文と食い違う。
        file.seek(0, 2)
        size = file.tell()
        file.seek(0)
        write_response(conn, "200 OK", size, file, content_type, request_line=request_line)


def read_request(conn):
    # recv ごとのタイムアウトではなく、ヘッダー読み始めからの総期限。
    deadline = time.monotonic() + HEADER_DEADLINE
    request = bytearray()
    while b"\r\n\r\n" not in request:
        if len(request) >= MAX_HEADER:
            conn.settimeout(IO_TIMEOUT)
            respond(conn, "431 Request Header Fields Too Large", b"Headers too large")
            return None
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return None
        conn.settimeout(remaining)
        chunk = conn.recv(min(4096, MAX_HEADER - len(request)))
        if not chunk:
            # クライアントが何も送らずに閉じた。応答する相手がいないので黙って終える。
            return None
        request.extend(chunk)
    conn.settimeout(IO_TIMEOUT)
    return request


def handle(conn, client):
    with conn:
        try:
            request = read_request(conn)
            if request is None:
                return

            request_line = "-"
            try:
                request_line = request.split(b"\r\n", 1)[0].decode("ascii")
                # 空白1つ区切りでちょうど3要素。数が合わなければ ValueError で400になる。
                method, target, version = request_line.split(" ")
                if version not in ("HTTP/1.0", "HTTP/1.1"):
                    raise ValueError
                # `//` で始まるパスは、URLとしてはホスト指定と解釈されうるので受け付けない。
                if not target.startswith("/") or target.startswith("//"):
                    raise ValueError
                # クエリ文字列は使わないので捨てる。
                path = unquote(target.split("?", 1)[0], errors="strict")
                if "\x00" in path:
                    raise ValueError
            except (ValueError, UnicodeDecodeError):
                respond(conn, "400 Bad Request", b"Bad Request", request_line=request_line)
                return

            if method != "GET":
                respond(
                    conn,
                    "405 Method Not Allowed",
                    b"Method Not Allowed",
                    extra=("Allow: GET",),
                    request_line=request_line,
                )
                return
            # 同名のファイルがあっても /ping は固定の応答を優先する。
            if path == "/ping":
                respond(conn, "200 OK", b"pong", request_line=request_line)
                return

            # URLデコード・パス解決の後に、配信範囲の内側か確認する。
            relative_path = path.lstrip("/")
            try:
                file = (ROOT / relative_path).resolve()
                if not file.is_relative_to(ROOT) or not file.is_file():
                    respond(conn, "404 Not Found", b"Not Found", request_line=request_line)
                    return
            except (OSError, RuntimeError):
                respond(conn, "404 Not Found", b"Not Found", request_line=request_line)
                return
            # Content-Type は要求されたパスの拡張子で決める。
            suffix = Path(relative_path).suffix.lower()
            content_type = CONTENT_TYPES.get(suffix, "application/octet-stream")
            send_file(conn, file, content_type, request_line)
        except OSError as error:
            # タイムアウトやクライアント切断。記録だけ残し、別の接続の受付は継続する。
            print(f"!!! {client} {type(error).__name__}: {error}", flush=True)
            return


def reject_busy(conn):
    # 受付スレッド上で実行する。リクエストは読まず、短い応答を1回送るだけなので受付は止まらない。
    try:
        conn.settimeout(IO_TIMEOUT)
        respond(
            conn,
            "503 Service Unavailable",
            b"Service Unavailable",
            extra=("Retry-After: 1",),
        )
    except OSError:
        pass
    finally:
        conn.close()


def run_connection(conn, client, slots):
    try:
        handle(conn, client)
    finally:
        slots.release()


def main():
    stop = threading.Event()
    # 処理中と順番待ちの合計。ワーカーに空きがなくても、待ち行列が埋まるまでは断らない。
    slots = threading.Semaphore(MAX_WORKERS + MAX_QUEUE)
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    # 再起動直後でも同じポートをすぐ bind できるようにする。
    server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        server.bind((HOST, PORT))
        server.listen(64)
        print(f"Serving {ROOT} on {HOST}:{PORT}", flush=True)

        def stop_accepting(signum, frame):
            # listen を閉じると accept が戻る。処理中の接続はプールの終了待ちで完了させる。
            if stop.is_set():
                return
            stop.set()
            print("Shutting down", flush=True)
            server.close()

        signal.signal(signal.SIGTERM, stop_accepting)
        signal.signal(signal.SIGINT, stop_accepting)

        pool = ThreadPoolExecutor(max_workers=MAX_WORKERS)
        try:
            while not stop.is_set():
                try:
                    conn, address = server.accept()
                except OSError:
                    break
                if not slots.acquire(blocking=False):
                    reject_busy(conn)
                    continue
                try:
                    pool.submit(run_connection, conn, address[0], slots)
                except RuntimeError:
                    slots.release()
                    conn.close()
        finally:
            # 処理中の応答は待つ。順番待ちの接続は処理せず、プロセス終了時に閉じる。
            pool.shutdown(wait=True, cancel_futures=True)
    finally:
        server.close()


if __name__ == "__main__":
    main()
