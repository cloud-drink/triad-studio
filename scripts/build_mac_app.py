"""构建轻量原生 macOS 桌面应用包：dist/AI 脑力工作室.app

特点：
- 零额外第三方 GUI 依赖：直接调用 macOS 自带 swiftc + AppKit + WKWebView 编译约 200KB 原生二进制；
- 自动生成 macOS 原生 .icns 图标（与工作室 Logo 一致）；
- 内置 Finder 启动环境变量补全（PATH 包含 Homebrew / conda / ~/.local/bin / Codex CLI）；
- 关窗 / Cmd+Q 自动优雅退出 Python 后端并清光全部 AI 子进程，不做后台常驻。

用法：
  /opt/homebrew/anaconda3/envs/ai-using/bin/python scripts/build_mac_app.py [--install]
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

WIDGET_EXT_NAME = "AIBusWidgetExtension"
WIDGET_BUNDLE_ID = f"{BUNDLE_ID}.widget"

WIDGET_ENTITLEMENTS = """<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>com.apple.security.app-sandbox</key>
    <true/>
</dict>
</plist>
"""

ICON_SWIFT = r"""
import Cocoa

let outPath = CommandLine.arguments[1]
let size = CGFloat(Int(CommandLine.arguments[2]) ?? 1024)
let rep = NSBitmapImageRep(
    bitmapDataPlanes: nil,
    pixelsWide: Int(size),
    pixelsHigh: Int(size),
    bitsPerSample: 8,
    samplesPerPixel: 4,
    hasAlpha: true,
    isPlanar: false,
    colorSpaceName: .deviceRGB,
    bytesPerRow: 0,
    bitsPerPixel: 0
)!
NSGraphicsContext.saveGraphicsState()
NSGraphicsContext.current = NSGraphicsContext(bitmapImageRep: rep)
let ctx = NSGraphicsContext.current!.cgContext

// macOS squircle rounded background (Obsidian Prism dark graphite gradient)
let pad = size * 0.08
let rect = CGRect(x: pad, y: pad, width: size - pad * 2, height: size - pad * 2)
let radius = rect.width * 0.225
let bgPath = CGPath(roundedRect: rect, cornerWidth: radius, cornerHeight: radius, transform: nil)
ctx.saveGState()
ctx.addPath(bgPath)
ctx.clip()

let colors = [
    CGColor(red: 0.13, green: 0.16, blue: 0.23, alpha: 1.0),
    CGColor(red: 0.05, green: 0.07, blue: 0.11, alpha: 1.0),
] as CFArray
let grad = CGGradient(colorsSpace: CGColorSpaceCreateDeviceRGB(), colors: colors, locations: [0.0, 1.0])!
ctx.drawLinearGradient(grad, start: CGPoint(x: size * 0.2, y: size), end: CGPoint(x: size * 0.8, y: 0), options: [])

// Subtle top optical rim glow
ctx.setStrokeColor(CGColor(red: 0.45, green: 0.85, blue: 0.92, alpha: 0.28))
ctx.setLineWidth(size * 0.012)
ctx.addPath(bgPath)
ctx.strokePath()
ctx.restoreGState()

// Twin studio conversation bubbles (matches web/assets/icons.svg#studio)
let s = size / 44.0
let ox = size * 0.14
let oy = size * 0.14
func p(_ x: CGFloat, _ y: CGFloat) -> CGPoint {
    // Flip Y for AppKit bottom-left origin
    return CGPoint(x: ox + x * s, y: size - (oy + y * s))
}

// Back bubble (translucent cool titanium/cyan)
let back = CGMutablePath()
back.addRoundedRect(in: CGRect(x: ox + 2 * s, y: size - (oy + 20 * s), width: 19 * s, height: 15 * s), cornerWidth: 4.5 * s, cornerHeight: 4.5 * s)
ctx.setFillColor(CGColor(red: 0.36, green: 0.83, blue: 0.90, alpha: 0.48))
ctx.addPath(back)
ctx.fillPath()

// Front bubble (crisp warm ivory)
let front = CGMutablePath()
front.addRoundedRect(in: CGRect(x: ox + 11 * s, y: size - (oy + 29 * s), width: 19 * s, height: 15 * s), cornerWidth: 4.5 * s, cornerHeight: 4.5 * s)
ctx.setFillColor(CGColor(red: 0.96, green: 0.96, blue: 0.94, alpha: 0.97))
ctx.addPath(front)
ctx.fillPath()

// Three AI mineral dots inside front bubble (Claude / Codex / Antigravity)
let dotR = 1.65 * s
let dotY = size - (oy + 21.5 * s)
let dotColors: [(CGFloat, CGFloat, CGFloat)] = [
    (0.84, 0.45, 0.32),
    (0.36, 0.44, 0.78),
    (0.14, 0.56, 0.62),
]
for (idx, c) in dotColors.enumerated() {
    let cx = ox + (16.5 + CGFloat(idx) * 4.0) * s
    ctx.setFillColor(CGColor(red: c.0, green: c.1, blue: c.2, alpha: 1.0))
    ctx.fillEllipse(in: CGRect(x: cx - dotR, y: dotY - dotR, width: dotR * 2, height: dotR * 2))
}

NSGraphicsContext.restoreGraphicsState()
let png = rep.representation(using: .png, properties: [:])!
try png.write(to: URL(fileURLWithPath: outPath))
"""


def build_icns(dest_icns: Path) -> None:
    with tempfile.TemporaryDirectory(prefix="studio-icon-") as td:
        tdir = Path(td)
        swift_src = tdir / "gen_icon.swift"
        swift_src.write_text(ICON_SWIFT, encoding="utf-8")
        gen_bin = tdir / "gen_icon"
        subprocess.run(["swiftc", "-O", str(swift_src), "-o", str(gen_bin)], check=True)
        iconset = tdir / "AppIcon.iconset"
        iconset.mkdir()
        for sz in (16, 32, 128, 256, 512):
            subprocess.run([str(gen_bin), str(iconset / f"icon_{sz}x{sz}.png"), str(sz)], check=True)
            subprocess.run([str(gen_bin), str(iconset / f"icon_{sz}x{sz}@2x.png"), str(sz * 2)], check=True)
        subprocess.run(["iconutil", "-c", "icns", str(iconset), "-o", str(dest_icns)], check=True)


def _sdk_path() -> str:
    return subprocess.check_output(["xcrun", "--show-sdk-path"], text=True).strip()


def _build_widget_extension(plugins_dir: Path, icon_path: Path) -> Path:
    """编译原生 macOS WidgetKit 扩展 (.appex)，支持「右键桌面 → 编辑小组件」添加。"""
    appex = plugins_dir / f"{WIDGET_EXT_NAME}.appex"
    contents = appex / "Contents"
    macos = contents / "MacOS"
    resources = contents / "Resources"
    macos.mkdir(parents=True)
    resources.mkdir(parents=True)

    sdk = _sdk_path()
    widget_src = ROOT / "desktop" / f"{WIDGET_EXT_NAME}.swift"
    widget_bin = macos / WIDGET_EXT_NAME
    subprocess.run(
        [
            "swiftc", "-O", "-parse-as-library",
            "-target", "arm64-apple-macos14.0",
            "-sdk", sdk,
            "-framework", "WidgetKit",
            "-framework", "SwiftUI",
            "-framework", "AppIntents",
            "-Xlinker", "-e", "-Xlinker", "_NSExtensionMain",
            str(widget_src), "-o", str(widget_bin),
        ],
        check=True,
    )
    shutil.copy2(icon_path, resources / "AppIcon.icns")

    ext_plist = {
        "CFBundleDevelopmentRegion": "zh_CN",
        "CFBundleDisplayName": "AI 总线小组件",
        "CFBundleName": "AI 总线小组件",
        "CFBundleExecutable": WIDGET_EXT_NAME,
        "CFBundleIdentifier": WIDGET_BUNDLE_ID,
        "CFBundleInfoDictionaryVersion": "6.0",
        "CFBundlePackageType": "XPC!",
        "CFBundleShortVersionString": "1.0.0",
        "CFBundleVersion": "1",
        "CFBundleIconFile": "AppIcon",
        "CFBundleSupportedPlatforms": ["MacOSX"],
        "LSMinimumSystemVersion": "14.0",
        "NSExtension": {
            "NSExtensionPointIdentifier": "com.apple.widgetkit-extension",
        },
    }
    with open(contents / "Info.plist", "wb") as f:
        plistlib.dump(ext_plist, f)
    return appex


def build_app(python_path: str, install: bool = False, sign_identity: str = "-") -> Path:
    dist_dir = ROOT / "dist"
    dist_dir.mkdir(exist_ok=True)
    app_bundle = dist_dir / f"{APP_NAME}.app"
    if app_bundle.exists():
        shutil.rmtree(app_bundle)

    contents = app_bundle / "Contents"
    macos = contents / "MacOS"
    resources = contents / "Resources"
    plugins = contents / "PlugIns"
    macos.mkdir(parents=True)
    resources.mkdir(parents=True)
    plugins.mkdir(parents=True)

    sdk = _sdk_path()

    # 1. 编译主应用 Swift Cocoa + WKWebView + WidgetKit
    swift_src = ROOT / "desktop" / "StudioApp.swift"
    bin_path = macos / EXEC_NAME
    subprocess.run(
        [
            "swiftc", "-O",
            "-target", "arm64-apple-macos14.0",
            "-sdk", sdk,
            "-framework", "Cocoa", "-framework", "WebKit", "-framework", "WidgetKit",
            str(swift_src), "-o", str(bin_path),
        ],
        check=True,
    )

    # 2. 生成原生 .icns 应用图标
    icon_file = resources / "AppIcon.icns"
    build_icns(icon_file)

    # 3. 编译并嵌入原生 macOS WidgetKit 桌面小组件扩展 (.appex)
    appex = _build_widget_extension(plugins, icon_file)

    # 4. 写入主应用 Info.plist 与 PkgInfo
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
        "LSMinimumSystemVersion": "14.0",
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

    # 5. 由内向外签名（WidgetKit 扩展必须带 app-sandbox entitlements）
    with tempfile.NamedTemporaryFile("w", suffix=".entitlements", delete=False) as ef:
        ef.write(WIDGET_ENTITLEMENTS)
        ent_path = Path(ef.name)
    try:
        subprocess.run(
            ["codesign", "--force", "--sign", sign_identity, "--entitlements", str(ent_path), str(appex)],
            check=True, capture_output=True,
        )
        subprocess.run(["codesign", "--force", "--sign", sign_identity, str(app_bundle)], check=True, capture_output=True)
    finally:
        ent_path.unlink(missing_ok=True)

    if install:
        target = Path("/Applications") / f"{APP_NAME}.app"
        if target.exists():
            shutil.rmtree(target)
        shutil.copytree(app_bundle, target)
        # 清理旧的独立应用版小组件（已升级为原生 macOS WidgetKit 扩展）
        old_widget = Path("/Applications") / "AI 总线小组件.app"
        if old_widget.exists():
            shutil.rmtree(old_widget)
        # 向 macOS LaunchServices 与 PlugInKit 注册原生桌面小组件扩展
        lsregister = "/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister"
        subprocess.run([lsregister, "-f", str(target)], check=False, capture_output=True)
        target_appex = target / "Contents" / "PlugIns" / f"{WIDGET_EXT_NAME}.appex"
        subprocess.run(["pluginkit", "-a", str(target_appex)], check=False, capture_output=True)
        subprocess.run(["pluginkit", "-e", "use", "-i", WIDGET_BUNDLE_ID], check=False, capture_output=True)
        print(f"已安装主应用与原生 macOS 桌面小组件扩展至：{target}")
        return target
    print(f"已构建：{app_bundle}")
    return app_bundle


def main() -> None:
    p = argparse.ArgumentParser(description="构建 AI 脑力工作室 macOS 桌面应用与原生 WidgetKit 桌面小组件")
    p.add_argument("--python", default=sys.executable, help="后端 Python 解释器路径")
    p.add_argument("--install", action="store_true", help="同时安装到 /Applications/ 并注册小组件扩展")
    p.add_argument("--sign", default="-", help="codesign 签名身份（默认 ad-hoc '-'，若有免费 Apple Development 证书可传入）")
    args = p.parse_args()
    build_app(args.python, install=args.install, sign_identity=args.sign)


if __name__ == "__main__":
    main()
