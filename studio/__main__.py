from __future__ import annotations

import argparse
import threading
import webbrowser
from pathlib import Path

import uvicorn

from .server import create_app


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="studio", description="AI 脑力工作室")
    p.add_argument("--workspace", default=".", help="工作区文件夹（三个 AI 在这里工作）")
    p.add_argument("--port", type=int, default=8765)
    p.add_argument("--no-browser", action="store_true")
    args = p.parse_args(argv)
    workspace = Path(args.workspace).expanduser().resolve()
    if not workspace.is_dir():
        p.error(f"工作区不存在：{workspace}")
    app = create_app(workspace)
    url = f"http://127.0.0.1:{args.port}"
    print(f"AI 脑力工作室：{url}  工作区：{workspace}  （Ctrl+C 退出，所有 AI 进程会一并结束）")
    if not args.no_browser:
        threading.Timer(1.0, webbrowser.open, args=[url]).start()
    uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
