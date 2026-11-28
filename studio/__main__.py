from __future__ import annotations

import argparse
import sys
import threading
import webbrowser
from pathlib import Path

import uvicorn

from .room import WorkspaceLocked
from .server import create_app
from .workspaces import load_recent


class _Server(uvicorn.Server):
    """开始监听之后再打开浏览器（而不是盲等一个定时器）。"""

    def __init__(self, config: uvicorn.Config, open_url: str | None):
        super().__init__(config)
        self.open_url = open_url

    async def startup(self, sockets=None) -> None:
        await super().startup(sockets)
        bound_port = self.config.port
        if self.servers:
            for srv in self.servers:
                if srv.sockets:
                    bound_port = srv.sockets[0].getsockname()[1]
                    break
        ready_url = f"http://127.0.0.1:{bound_port}"
        print(f"STUDIO_READY {ready_url}", flush=True)
        if self.open_url and self.started and not self.should_exit:
            threading.Thread(target=webbrowser.open, args=[ready_url], daemon=True).start()


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="studio", description="AI 脑力工作室")
    p.add_argument("--workspace", default=None,
                   help="工作区文件夹（三个 AI 在这里工作）；不填则打开最近一个，没有就用当前目录")
    p.add_argument("--port", type=int, default=8765,
                   help="监听端口（传 0 自动分配空闲端口）")
    p.add_argument("--no-browser", action="store_true")
    args = p.parse_args(argv)
    workspace = Path(args.workspace or next(iter(load_recent()), ".")).expanduser().resolve()
    if not workspace.is_dir():
        p.error(f"工作区不存在：{workspace}")
    try:
        app = create_app(workspace)
    except WorkspaceLocked as e:
        print(f"启动失败：{e}", file=sys.stderr, flush=True)
        sys.exit(2)
    url = f"http://127.0.0.1:{args.port}" if args.port else "http://127.0.0.1:<auto>"
    print(f"AI 脑力工作室：{url}  工作区：{workspace}", flush=True)
    if not args.no_browser:
        print("关闭网页不会结束 AI 进程，请在终端按 Ctrl+C 退出（所有 AI 进程会一并结束）", flush=True)
    config = uvicorn.Config(app, host="127.0.0.1", port=args.port, log_level="warning",
                            timeout_graceful_shutdown=3)
    _Server(config, None if args.no_browser else url).run()


if __name__ == "__main__":
    main()
