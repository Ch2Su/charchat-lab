"""charchat-lab.exe의 진입점.

서버를 켜고 준비되면 기본 브라우저로 화면을 연다. 이미 같은 주소에서 돌고 있으면 새로 켜지 않고 브라우저만 연다.
콘솔 창을 닫거나 Ctrl+C를 누르면 서버가 꺼진다.
"""
from __future__ import annotations

import os
import socket
import sys
import threading
import time
import traceback
import webbrowser


def _port_open(host: str, port: int) -> bool:
    try:
        with socket.create_connection((host, port), timeout=0.3):
            return True
    except OSError:
        return False


def _open_when_ready(host: str, port: int, url: str) -> None:
    for _ in range(300):  # 최대 30초
        if _port_open(host, port):
            webbrowser.open(url)
            return
        time.sleep(0.1)


def _pause_on_error() -> None:
    # 더블클릭으로 켰을 때 오류 메시지를 읽기 전에 창이 닫히지 않게 한다
    if sys.stdin and sys.stdin.isatty():
        try:
            input("\n엔터를 누르면 창을 닫아요.")
        except EOFError:
            pass


def main() -> int:
    from app import config

    host = config.HOST
    port = config.PORT
    browse_host = "127.0.0.1" if host in ("0.0.0.0", "::") else host
    url = f"http://{browse_host}:{port}"

    if _port_open(browse_host, port):
        print(f"charchat-lab이 이미 실행 중이에요. 브라우저로 엽니다: {url}")
        webbrowser.open(url)
        time.sleep(1.5)
        return 0

    import uvicorn

    from app.main import create_app

    print("charchat-lab")
    print(f"  주소: {url}")
    print(f"  데이터와 설정: {config.ROOT}")
    print(f"  제공사: {os.getenv('PROVIDER', 'mock')}  (.env에서 바꿔요)")
    print("  이 창을 닫으면 서버가 꺼져요.\n")
    if os.getenv("CHARCHAT_NO_BROWSER") != "1":
        threading.Thread(target=_open_when_ready, args=(browse_host, port, url), daemon=True).start()
    # 콘솔 없는 빌드(sys.stdout이 None)에서도 uvicorn 로그 설정이 깨지지 않게 한다
    log_config = None if sys.stdout is None else uvicorn.config.LOGGING_CONFIG
    uvicorn.run(create_app(), host=host, port=port, log_config=log_config)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(0)
    except Exception:
        traceback.print_exc()
        _pause_on_error()
        sys.exit(1)
