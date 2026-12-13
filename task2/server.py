import socket
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import unquote

ROOT = Path.cwd().resolve()
HOST, PORT = "0.0.0.0", 8080
MAX_HEADER = 8192
TEXT = "text/plain; charset=utf-8"
CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".htm": "text/html; charset=utf-8",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
}


def respond(conn, status, body, content_type=TEXT, extra=()):
    headers = [
        f"HTTP/1.1 {status}",
        f"Content-Type: {content_type}",
        f"Content-Length: {len(body)}",
        "Connection: close",
        *extra,
    ]
    conn.sendall(("\r\n".join(headers) + "\r\n\r\n").encode("ascii"))
    conn.sendall(body)


def handle(conn):
    with conn:
        conn.settimeout(5)
        try:
            request = bytearray()
            while b"\r\n\r\n" not in request:
                chunk = conn.recv(min(4096, MAX_HEADER - len(request)))
                if not chunk:
                    return
                request.extend(chunk)
                if len(request) == MAX_HEADER and b"\r\n\r\n" not in request:
                    respond(conn, "431 Request Header Fields Too Large", b"Headers too large")
                    return

            try:
                line = request.split(b"\r\n", 1)[0].decode("ascii")
                method, target, version = line.split(" ")
                if version not in ("HTTP/1.0", "HTTP/1.1"):
                    raise ValueError
                if not target.startswith("/") or target.startswith("//"):
                    raise ValueError
                path = unquote(target.split("?", 1)[0], errors="strict")
                if "\x00" in path:
                    raise ValueError
            except ValueError:
                respond(conn, "400 Bad Request", b"Bad Request")
                return

            if method != "GET":
                respond(conn, "405 Method Not Allowed", b"Method Not Allowed", extra=("Allow: GET",))
                return
            if path == "/ping":
                respond(conn, "200 OK", b"pong")
                return

            # URLデコード・パス解決の後に、配信範囲の内側か確認する。
            relative_path = path.lstrip("/")
            try:
                file = (ROOT / relative_path).resolve()
                if not file.is_relative_to(ROOT) or not file.is_file():
                    respond(conn, "404 Not Found", b"Not Found")
                    return
                body = file.read_bytes()
            except (OSError, RuntimeError):
                respond(conn, "404 Not Found", b"Not Found")
                return
            suffix = Path(relative_path).suffix.lower()
            content_type = CONTENT_TYPES.get(suffix, "application/octet-stream")
            respond(conn, "200 OK", body, content_type)
        except OSError:
            # タイムアウトやクライアント切断。別の接続の受付は継続する。
            return


def main():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as server:
        server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        server.bind((HOST, PORT))
        server.listen(64)
        print(f"Serving {ROOT} on {HOST}:{PORT}", flush=True)
        with ThreadPoolExecutor(max_workers=8) as pool:
            while True:
                conn, _ = server.accept()
                pool.submit(handle, conn)


if __name__ == "__main__":
    main()
