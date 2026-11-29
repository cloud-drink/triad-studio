import Cocoa
import WebKit
import WidgetKit
import Darwin

final class StudioAppDelegate: NSObject, NSApplicationDelegate, NSWindowDelegate, WKNavigationDelegate, WKUIDelegate {
    private var window: NSWindow!
    private var webView: WKWebView!
    private var backend: Process?
    private var backendPGID: pid_t = 0
    private var stdoutPipe: Pipe?
    private var stderrPipe: Pipe?
    private var stderrBuffer = ""
    private var readyURL: URL?
    private var isShuttingDown = false
    private var sigIntSource: DispatchSourceSignal?
    private var sigTermSource: DispatchSourceSignal?

    func applicationDidFinishLaunching(_ notification: Notification) {
        setupSignalTraps()
        setupMainMenu()
        setupWindow()
        showLoadingScreen()
        WidgetCenter.shared.reloadAllTimelines()
        startBackend()
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool {
        return true
    }

    func applicationWillTerminate(_ notification: Notification) {
        stopBackend()
    }

    // MARK: - Window & WebView

    private func setupWindow() {
        let frame = NSRect(x: 0, y: 0, width: 1380, height: 860)
        window = NSWindow(
            contentRect: frame,
            styleMask: [.titled, .closable, .miniaturizable, .resizable],
            backing: .buffered,
            defer: false
        )
        window.title = "AI 脑力工作室"
        window.minSize = NSSize(width: 900, height: 600)
        window.center()
        window.setFrameAutosaveName("AIStudioMainWindow")
        window.delegate = self

        let cfg = WKWebViewConfiguration()
        cfg.websiteDataStore = .default()
        cfg.preferences.setValue(true, forKey: "developerExtrasEnabled")

        webView = WKWebView(frame: window.contentView!.bounds, configuration: cfg)
        webView.autoresizingMask = [.width, .height]
        webView.navigationDelegate = self
        webView.uiDelegate = self
        if #available(macOS 13.3, *) {
            webView.isInspectable = true
        }
        window.contentView?.addSubview(webView)
        window.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
    }

    private func showLoadingScreen() {
        let html = """
        <!doctype html>
        <html lang="zh-CN">
        <head>
          <meta charset="utf-8">
          <meta name="color-scheme" content="light dark">
          <style>
            :root { --bg: #f6f5f0; --text: #191816; --muted: #615e57; --ring: #2d4b5a; }
            @media (prefers-color-scheme: dark) {
              :root { --bg: #0b0f18; --text: #e8eef9; --muted: #93a2bc; --ring: #5cd4e6; }
            }
            html, body {
              margin: 0; height: 100%; display: grid; place-items: center;
              background: var(--bg); color: var(--text);
              font: 14px/1.6 -apple-system, BlinkMacSystemFont, "PingFang SC", sans-serif;
            }
            .box { display: grid; justify-items: center; gap: 14px; }
            .spin {
              width: 28px; height: 28px; border-radius: 50%;
              border: 2.5px solid color-mix(in srgb, var(--ring) 22%, transparent);
              border-top-color: var(--ring);
              animation: rot .8s linear infinite;
            }
            .title { font-weight: 650; font-size: 16px; letter-spacing: -.01em; }
            .sub { color: var(--muted); font-size: 12.5px; }
            @keyframes rot { to { transform: rotate(360deg); } }
          </style>
        </head>
        <body>
          <div class="box">
            <div class="spin"></div>
            <div class="title">AI 脑力工作室</div>
            <div class="sub">正在启动本地工作区服务…</div>
          </div>
        </body>
        </html>
        """
        webView.loadHTMLString(html, baseURL: nil)
    }

    // MARK: - Native Menu Bar (Copy / Paste / Reload / Zoom / Quit)

    private func setupMainMenu() {
        let mainMenu = NSMenu()

        // App menu
        let appItem = NSMenuItem()
        mainMenu.addItem(appItem)
        let appMenu = NSMenu(title: "AI 脑力工作室")
        appMenu.addItem(withTitle: "关于 AI 脑力工作室", action: #selector(NSApplication.orderFrontStandardAboutPanel(_:)), keyEquivalent: "")
        appMenu.addItem(.separator())
        appMenu.addItem(withTitle: "隐藏 AI 脑力工作室", action: #selector(NSApplication.hide(_:)), keyEquivalent: "h")
        let hideOthers = appMenu.addItem(withTitle: "隐藏其他", action: #selector(NSApplication.hideOtherApplications(_:)), keyEquivalent: "h")
        hideOthers.keyEquivalentModifierMask = [.command, .option]
        appMenu.addItem(withTitle: "全部显示", action: #selector(NSApplication.unhideAllApplications(_:)), keyEquivalent: "")
        appMenu.addItem(.separator())
        appMenu.addItem(withTitle: "退出 AI 脑力工作室", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
        appItem.submenu = appMenu

        // Edit menu (essential for Cmd+C/V/X/A/Z in WKWebView)
        let editItem = NSMenuItem()
        mainMenu.addItem(editItem)
        let editMenu = NSMenu(title: "编辑")
        editMenu.addItem(withTitle: "撤销", action: Selector(("undo:")), keyEquivalent: "z")
        let redo = editMenu.addItem(withTitle: "重做", action: Selector(("redo:")), keyEquivalent: "z")
        redo.keyEquivalentModifierMask = [.command, .shift]
        editMenu.addItem(.separator())
        editMenu.addItem(withTitle: "剪切", action: #selector(NSText.cut(_:)), keyEquivalent: "x")
        editMenu.addItem(withTitle: "拷贝", action: #selector(NSText.copy(_:)), keyEquivalent: "c")
        editMenu.addItem(withTitle: "粘贴", action: #selector(NSText.paste(_:)), keyEquivalent: "v")
        editMenu.addItem(withTitle: "全选", action: #selector(NSText.selectAll(_:)), keyEquivalent: "a")
        editItem.submenu = editMenu

        // View menu
        let viewItem = NSMenuItem()
        mainMenu.addItem(viewItem)
        let viewMenu = NSMenu(title: "视图")
        viewMenu.addItem(withTitle: "重新加载", action: #selector(reloadPage), keyEquivalent: "r")
        viewMenu.addItem(.separator())
        viewMenu.addItem(withTitle: "放大", action: #selector(zoomIn), keyEquivalent: "+")
        viewMenu.addItem(withTitle: "缩小", action: #selector(zoomOut), keyEquivalent: "-")
        viewMenu.addItem(withTitle: "实际大小", action: #selector(zoomReset), keyEquivalent: "0")
        viewMenu.addItem(.separator())
        let widgetItem = viewMenu.addItem(withTitle: "刷新 macOS 桌面小组件", action: #selector(reloadDesktopWidgets), keyEquivalent: "h")
        widgetItem.keyEquivalentModifierMask = [.command, .shift]
        viewMenu.addItem(.separator())
        let fs = viewMenu.addItem(withTitle: "进入全屏幕", action: #selector(NSWindow.toggleFullScreen(_:)), keyEquivalent: "f")
        fs.keyEquivalentModifierMask = [.command, .control]
        viewItem.submenu = viewMenu

        // Window menu
        let winItem = NSMenuItem()
        mainMenu.addItem(winItem)
        let winMenu = NSMenu(title: "窗口")
        winMenu.addItem(withTitle: "最小化", action: #selector(NSWindow.performMiniaturize(_:)), keyEquivalent: "m")
        winMenu.addItem(withTitle: "关闭窗口并退出", action: #selector(NSWindow.performClose(_:)), keyEquivalent: "w")
        winItem.submenu = winMenu
        NSApp.windowsMenu = winMenu

        NSApp.mainMenu = mainMenu
    }

    @objc private func reloadPage() {
        if let url = readyURL {
            webView.load(URLRequest(url: url))
        } else {
            webView.reload()
        }
    }

    @objc private func zoomIn() {
        webView.pageZoom = min(2.0, webView.pageZoom + 0.1)
    }

    @objc private func zoomOut() {
        webView.pageZoom = max(0.6, webView.pageZoom - 0.1)
    }

    @objc private func zoomReset() {
        webView.pageZoom = 1.0
    }

    // MARK: - Python Backend Lifecycle

    private func startBackend() {
        let info = Bundle.main.infoDictionary ?? [:]
        let pythonPath = (info["StudioPythonPath"] as? String) ?? "/opt/homebrew/anaconda3/envs/ai-using/bin/python"
        let projectRoot = (info["StudioProjectRoot"] as? String) ?? FileManager.default.currentDirectoryPath

        guard FileManager.default.isExecutableFile(atPath: pythonPath) else {
            showFatalAlert(title: "找不到 Python 环境", detail: "请检查路径是否存在：\(pythonPath)")
            return
        }

        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: pythonPath)
        var args = ["-u", "-m", "studio", "--no-browser", "--port", "0"]
        if let wsArg = CommandLine.arguments.dropFirst().first, !wsArg.hasPrefix("-") {
            args.append(contentsOf: ["--workspace", wsArg])
        }
        proc.arguments = args
        proc.currentDirectoryURL = URL(fileURLWithPath: projectRoot)

        // Finder 启动时 PATH 极短，补齐常用 CLI 路径以便找到 claude / codex / agy / git / node
        var env = ProcessInfo.processInfo.environment
        let home = FileManager.default.homeDirectoryForCurrentUser.path
        let extraPaths = [
            "/opt/homebrew/anaconda3/envs/ai-using/bin",
            "/opt/homebrew/bin",
            "/usr/local/bin",
            "\(home)/.local/bin",
            "/Applications/ChatGPT.app/Contents/Resources/codex-cli/bin",
            "/usr/bin",
            "/bin",
            "/usr/sbin",
            "/sbin",
        ]
        let existing = env["PATH"] ?? ""
        env["PATH"] = (extraPaths + (existing.isEmpty ? [] : [existing])).joined(separator: ":")
        env["PYTHONUNBUFFERED"] = "1"
        env["PYTHONPATH"] = projectRoot
        proc.environment = env

        let outPipe = Pipe()
        let errPipe = Pipe()
        proc.standardOutput = outPipe
        proc.standardError = errPipe
        self.stdoutPipe = outPipe
        self.stderrPipe = errPipe

        var outBuffer = ""
        outPipe.fileHandleForReading.readabilityHandler = { [weak self] handle in
            let data = handle.availableData
            guard !data.isEmpty, let chunk = String(data: data, encoding: .utf8) else { return }
            outBuffer += chunk
            while let nl = outBuffer.firstIndex(of: "\n") {
                let line = String(outBuffer[..<nl]).trimmingCharacters(in: .whitespacesAndNewlines)
                outBuffer = String(outBuffer[outBuffer.index(after: nl)...])
                if line.hasPrefix("STUDIO_READY ") {
                    let urlStr = String(line.dropFirst("STUDIO_READY ".count)).trimmingCharacters(in: .whitespaces)
                    if let url = URL(string: urlStr) {
                        DispatchQueue.main.async {
                            self?.onBackendReady(url)
                        }
                    }
                }
            }
        }

        errPipe.fileHandleForReading.readabilityHandler = { [weak self] handle in
            let data = handle.availableData
            guard !data.isEmpty, let chunk = String(data: data, encoding: .utf8) else { return }
            DispatchQueue.main.async {
                guard let self else { return }
                self.stderrBuffer += chunk
                if self.stderrBuffer.count > 4000 {
                    self.stderrBuffer = String(self.stderrBuffer.suffix(4000))
                }
            }
        }

        proc.terminationHandler = { [weak self] p in
            DispatchQueue.main.async {
                guard let self, !self.isShuttingDown else { return }
                let detail = self.stderrBuffer.trimmingCharacters(in: .whitespacesAndNewlines)
                let title = p.terminationStatus == 2 ? "工作区已被占用" : "本地服务已意外退出（退出码 \(p.terminationStatus)）"
                self.showFatalAlert(title: title, detail: detail.isEmpty ? "请检查工作区路径或终端日志后重试。" : detail)
            }
        }

        do {
            try proc.run()
            self.backend = proc
            // 放入独立进程组，便于兜底整组清理
            if setpgid(proc.processIdentifier, proc.processIdentifier) == 0 {
                self.backendPGID = proc.processIdentifier
            }
        } catch {
            showFatalAlert(title: "无法启动本地服务", detail: error.localizedDescription)
        }
    }

    private func onBackendReady(_ url: URL) {
        guard readyURL == nil else { return }
        readyURL = url
        webView.load(URLRequest(url: url))
    }

    @objc private func reloadDesktopWidgets() {
        WidgetCenter.shared.reloadAllTimelines()
    }

    private func stopBackend() {
        guard !isShuttingDown else { return }
        isShuttingDown = true
        stdoutPipe?.fileHandleForReading.readabilityHandler = nil
        stderrPipe?.fileHandleForReading.readabilityHandler = nil

        guard let proc = backend else { return }
        if proc.isRunning {
            // 先发 SIGTERM 触发 uvicorn lifespan -> studio.shutdown() 优雅结束全部 AI 进程
            kill(proc.processIdentifier, SIGTERM)
            let deadline = Date().addingTimeInterval(4.5)
            while proc.isRunning && Date() < deadline {
                usleep(50_000)
            }
            if proc.isRunning {
                if backendPGID > 0 {
                    kill(-backendPGID, SIGKILL)
                }
                kill(proc.processIdentifier, SIGKILL)
            }
        }
        backend = nil
    }

    private func setupSignalTraps() {
        signal(SIGINT, SIG_IGN)
        signal(SIGTERM, SIG_IGN)
        let intSrc = DispatchSource.makeSignalSource(signal: SIGINT, queue: .main)
        intSrc.setEventHandler { NSApp.terminate(nil) }
        intSrc.resume()
        sigIntSource = intSrc

        let termSrc = DispatchSource.makeSignalSource(signal: SIGTERM, queue: .main)
        termSrc.setEventHandler { NSApp.terminate(nil) }
        termSrc.resume()
        sigTermSource = termSrc
    }

    private func showFatalAlert(title: String, detail: String) {
        let alert = NSAlert()
        alert.alertStyle = .warning
        alert.messageText = title
        alert.informativeText = detail
        alert.addButton(withTitle: "退出")
        alert.runModal()
        NSApp.terminate(nil)
    }

    // MARK: - WKNavigationDelegate & WKUIDelegate

    func webView(_ webView: WKWebView, decidePolicyFor navigationAction: WKNavigationAction,
                 decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
        if let url = navigationAction.request.url,
           let scheme = url.scheme?.lowercased(),
           (scheme == "http" || scheme == "https"),
           let host = url.host?.lowercased(),
           host != "127.0.0.1" && host != "localhost" {
            NSWorkspace.shared.open(url)
            decisionHandler(.cancel)
            return
        }
        decisionHandler(.allow)
    }

    func webView(_ webView: WKWebView, createWebViewWith configuration: WKWebViewConfiguration,
                 for navigationAction: WKNavigationAction, windowFeatures: WKWindowFeatures) -> WKWebView? {
        if let url = navigationAction.request.url {
            NSWorkspace.shared.open(url)
        }
        return nil
    }

    func webView(_ webView: WKWebView, runJavaScriptAlertPanelWithMessage message: String,
                 initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping () -> Void) {
        let alert = NSAlert()
        alert.messageText = "AI 脑力工作室"
        alert.informativeText = message
        alert.addButton(withTitle: "确定")
        alert.runModal()
        completionHandler()
    }

    func webView(_ webView: WKWebView, runJavaScriptConfirmPanelWithMessage message: String,
                 initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping (Bool) -> Void) {
        let alert = NSAlert()
        alert.messageText = "AI 脑力工作室"
        alert.informativeText = message
        alert.addButton(withTitle: "确定")
        alert.addButton(withTitle: "取消")
        completionHandler(alert.runModal() == .alertFirstButtonReturn)
    }
}

if CommandLine.arguments.contains("--reload-widgets") {
    WidgetCenter.shared.reloadAllTimelines()
    RunLoop.current.run(until: Date().addingTimeInterval(0.35))
    exit(0)
}

let app = NSApplication.shared
app.setActivationPolicy(.regular)
let delegate = StudioAppDelegate()
app.delegate = delegate
app.run()
