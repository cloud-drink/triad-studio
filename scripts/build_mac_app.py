"""构建轻量原生 macOS 桌面应用包：dist/AI 脑力工作室.app

特点：
- 零额外第三方 GUI 依赖：直接调用 macOS 自带 swiftc + AppKit + WKWebView 编译约 200KB 原生二进制；
- 由 desktop/AppIcon.png（源稿 AppIcon.svg「三棱光核」）生成 macOS 原生 .icns 图标；
- 内置 Finder 启动环境变量补全（PATH 包含 Homebrew / conda / ~/.local/bin / Codex CLI）；
- 关窗 / Cmd+Q 自动优雅退出 Python 后端并清光全部 AI 子进程，不做后台常驻。

用法：
  /opt/homebrew/anaconda3/envs/ai-using/bin/python scripts/build_mac_app.py [--install] [--render-icon]
"""
from __future__ import annotations

import argparse
import plistlib
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APP_NAME = "AI 脑力工作室"
BUNDLE_ID = "local.ai-brain-studio.desktop"
EXEC_NAME = "AIStudio"

ICON_SVG = ROOT / "desktop" / "AppIcon.svg"  # 图标源稿（三棱光核）
ICON_PNG = ROOT / "desktop" / "AppIcon.png"  # 1024×1024 透明底主图，由源稿渲染后入库
CHROME = Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")


def render_icon_png() -> None:
    """改了 AppIcon.svg 之后用无头 Chrome 重新渲染 1024 主图（仅设计时需要，打包本身不依赖 Chrome）。
    SVG 用到了滤镜与混合模式，系统自带的 sips / qlmanage 渲染不完整，因此借用 Chrome。"""
    if not CHROME.exists():
        raise SystemExit("需要 Google Chrome 才能从 SVG 渲染图标")
    with tempfile.TemporaryDirectory(prefix="studio-icon-") as td:
        src = Path(td) / "icon.svg"  # 复制到 ASCII 路径，避免 file:// 中文路径编码问题
        shutil.copyfile(ICON_SVG, src)
        subprocess.run([str(CHROME), "--headless=new", "--disable-gpu", "--hide-scrollbars",
                        "--default-background-color=00000000", "--force-device-scale-factor=1",
                        "--window-size=1024,1024", f"--screenshot={ICON_PNG}", src.as_uri()],
                       check=True, capture_output=True)
    print(f"已渲染：{ICON_PNG}")


def build_icns(dest_icns: Path) -> None:
    """用系统自带 sips 把 1024 主图缩放成 iconset 各尺寸，再用 iconutil 打包成 .icns。"""
    with tempfile.TemporaryDirectory(prefix="studio-icon-") as td:
        iconset = Path(td) / "AppIcon.iconset"
        iconset.mkdir()
        for sz in (16, 32, 128, 256, 512):
            for scale, suffix in ((1, ""), (2, "@2x")):
                px = sz * scale
                out = iconset / f"icon_{sz}x{sz}{suffix}.png"
                subprocess.run(["sips", "-z", str(px), str(px), str(ICON_PNG), "--out", str(out)],
                               check=True, capture_output=True)
        subprocess.run(["iconutil", "-c", "icns", str(iconset), "-o", str(dest_icns)], check=True)


def build_app(python_path: str, install: bool = False, sign_identity: str = "-") -> Path:
    dist_dir = ROOT / "dist"
    dist_dir.mkdir(exist_ok=True)
    app_bundle = dist_dir / f"{APP_NAME}.app"
    if app_bundle.exists():
        shutil.rmtree(app_bundle)

    contents = app_bundle / "Contents"
    macos = contents / "MacOS"
    resources = contents / "Resources"
    macos.mkdir(parents=True)
    resources.mkdir(parents=True)

    # 1. 编译主应用 Swift Cocoa + WKWebView
    swift_src = ROOT / "desktop" / "StudioApp.swift"
    bin_path = macos / EXEC_NAME
    subprocess.run(
        [
            "swiftc", "-O",
            "-framework", "Cocoa", "-framework", "WebKit",
            str(swift_src), "-o", str(bin_path),
        ],
        check=True,
    )

    # 2. 生成原生 .icns 应用图标
    icon_file = resources / "AppIcon.icns"
    build_icns(icon_file)

    # 3. 写入主应用 Info.plist 与 PkgInfo
    plist: dict = {
        "CFBundleDevelopmentRegion": "zh_CN",
        "CFBundleDisplayName": APP_NAME,
        "CFBundleName": APP_NAME,
        "CFBundleExecutable": EXEC_NAME,
        "CFBundleIdentifier": BUNDLE_ID,
        "CFBundleInfoDictionaryVersion": "6.0",
        "CFBundlePackageType": "APPL",
        "CFBundleShortVersionString": "1.0.0",
        "CFBundleVersion": "1",
        "CFBundleIconFile": "AppIcon",
        "LSMinimumSystemVersion": "13.0",
        "NSHighResolutionCapable": True,
        "NSAppTransportSecurity": {
            "NSAllowsLocalNetworking": True,
        },
        "StudioPythonPath": str(Path(python_path).resolve()),
        "StudioProjectRoot": str(ROOT.resolve()),
    }
    with open(contents / "Info.plist", "wb") as f:
        plistlib.dump(plist, f)
    (contents / "PkgInfo").write_text("APPL????", encoding="ascii")

    # 4. 签名
    subprocess.run(["codesign", "--force", "--sign", sign_identity, str(app_bundle)], check=True, capture_output=True)

    if install:
        target = Path("/Applications") / f"{APP_NAME}.app"
        if target.exists():
            shutil.rmtree(target)
        # 移动而不是复制：dist/ 里留一份已登记的副本会让启动台 / Spotlight 出现两个同名应用
        shutil.move(str(app_bundle), str(target))
        lsregister = "/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister"
        subprocess.run([lsregister, "-u", str(app_bundle)], check=False, capture_output=True)
        subprocess.run([lsregister, "-f", str(target)], check=False, capture_output=True)
        print(f"已安装至：{target}")
        return target
    print(f"已构建：{app_bundle}")
    return app_bundle


def main() -> None:
    p = argparse.ArgumentParser(description="构建 AI 脑力工作室 macOS 桌面应用")
    p.add_argument("--python", default=sys.executable, help="后端 Python 解释器路径")
    p.add_argument("--install", action="store_true", help="同时安装到 /Applications/")
    p.add_argument("--sign", default="-", help="codesign 签名身份（默认 ad-hoc '-'）")
    p.add_argument("--render-icon", action="store_true", help="先从 desktop/AppIcon.svg 重新渲染 AppIcon.png（需要 Chrome）")
    args = p.parse_args()
    if args.render_icon:
        render_icon_png()
    build_app(args.python, install=args.install, sign_identity=args.sign)


if __name__ == "__main__":
    main()
