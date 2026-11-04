import AppKit
import WebKit

// A native macOS host for the real local application. The existing Linux
// execution backend runs in its isolated Lima VM; no browser window is opened.
@MainActor final class HaskapApp: NSObject, NSApplicationDelegate, WKNavigationDelegate, WKUIDelegate, WKDownloadDelegate, NSMenuItemValidation {
    var window: NSWindow!
    var web: WKWebView!
    let setup = NSStackView()
    let status = NSTextField(wrappingLabelWithString: "")
    let log = NSTextView()
    var process: Process?
    var pending = ""
    var bootURL: URL?
    var logWindow: NSWindow?
    var logChunks: [String] = []
    var logFlushScheduled = false
    var workspaceFailureVisible = false
    var quitAfterStop = false
    let lightweight = NSButton(checkboxWithTitle: "Lightweight setup: skip optional toolchains, browser, CAD and document tools", target: nil, action: nil)
    let install = "brew install lima python"
    var source: URL { Bundle.main.resourceURL!.appendingPathComponent("Haskap", isDirectory: true) }

    func applicationDidFinishLaunching(_ notification: Notification) {
        NSApp.setActivationPolicy(.regular)
        makeMenu()
        window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 1180, height: 820),
            styleMask: [.titled, .closable, .miniaturizable, .resizable], backing: .buffered, defer: false)
        window.title = "Haskap"
        window.isReleasedWhenClosed = false
        window.minSize = NSSize(width: 720, height: 560)
        window.center()
        window.setFrameAutosaveName("HaskapWorkspaceWindow")
        _ = window.setFrameUsingName("HaskapWorkspaceWindow")
        let config = WKWebViewConfiguration()
        config.websiteDataStore = .default()
        web = WKWebView(frame: .zero, configuration: config)
        web.navigationDelegate = self
        web.uiDelegate = self
        web.autoresizingMask = [.width, .height]
        buildSetup()
        window.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
        checkPrerequisites()
    }
    func makeMenu() {
        let menu = NSMenu()
        func addMenu(_ title: String) -> NSMenu {
            let item = NSMenuItem(title: title, action: nil, keyEquivalent: "")
            let submenu = NSMenu(title: title); item.submenu = submenu; menu.addItem(item)
            return submenu
        }
        func command(_ parent: NSMenu, _ title: String, _ action: Selector, _ key: String = "", target: AnyObject? = nil) {
            let item = NSMenuItem(title: title, action: action, keyEquivalent: key)
            item.target = target; parent.addItem(item)
        }
        let appMenu = addMenu("Haskap")
        command(appMenu, "About Haskap", #selector(NSApplication.orderFrontStandardAboutPanel(_:)), target: NSApp)
        appMenu.addItem(.separator())
        command(appMenu, "Settings…", #selector(openSettings), ",", target: self)
        appMenu.addItem(.separator())
        command(appMenu, "Hide Haskap", #selector(NSApplication.hide(_:)), "h", target: NSApp)
        let others = NSMenuItem(title: "Hide Others", action: #selector(NSApplication.hideOtherApplications(_:)), keyEquivalent: "h")
        others.keyEquivalentModifierMask = [.command, .option]; others.target = NSApp; appMenu.addItem(others)
        command(appMenu, "Show All", #selector(NSApplication.unhideAllApplications(_:)), target: NSApp)
        appMenu.addItem(.separator())
        command(appMenu, "Quit Haskap", #selector(NSApplication.terminate(_:)), "q", target: NSApp)
        let file = addMenu("File")
        command(file, "New Conversation", #selector(newConversation), "n", target: self)
        file.addItem(.separator())
        command(file, "Close Window", #selector(NSWindow.performClose(_:)), "w")
        let edit = addMenu("Edit")
        command(edit, "Undo", Selector(("undo:")), "z")
        let redo = NSMenuItem(title: "Redo", action: Selector(("redo:")), keyEquivalent: "z")
        redo.keyEquivalentModifierMask = [.command, .shift]; edit.addItem(redo)
        edit.addItem(.separator())
        command(edit, "Cut", #selector(NSText.cut(_:)), "x")
        command(edit, "Copy", #selector(NSText.copy(_:)), "c")
        command(edit, "Paste", #selector(NSText.paste(_:)), "v")
        command(edit, "Select All", #selector(NSText.selectAll(_:)), "a")
        let view = addMenu("View")
        command(view, "Home", #selector(openHome), target: self)
        let windows = addMenu("Window")
        command(windows, "Minimize", #selector(NSWindow.performMiniaturize(_:)), "m")
        command(windows, "Zoom", #selector(NSWindow.performZoom(_:)))
        NSApp.windowsMenu = windows
        let backend = addMenu("Runtime")
        for (title, action) in [("Start / Reconnect", #selector(start)), ("Startup Log", #selector(showLog)),
            ("Stop Backend and VM…", #selector(stopBackend)), ("Rebuild Backend…", #selector(rebuildBackend)),
            ("Owner Recovery", #selector(recoverOwner)), ("Sign in to Claude in Terminal…", #selector(claudeSignIn)),
            ("Copy Prerequisite Command", #selector(copyInstall))] {
            command(backend, title, action, target: self)
        }
        NSApp.mainMenu = menu
    }
    // Native menu actions can only operate on the loaded, checked workspace.
    // They expose no native API to page content and do not start the runtime.
    static func workspaceScript(_ command: String) -> String? {
        let target: String
        switch command {
        case "new": target = "#newchat"
        case "settings": target = "#nav-settings"
        case "home": target = "#brand-home"
        default: return nil
        }
        return """
        (() => {
          const app = document.querySelector('.app');
          const target = document.querySelector('\(target)');
          if (!app || app.inert || app.hasAttribute('inert') || document.querySelector('.modal') || !target || target.disabled || target.getAttribute('aria-disabled') === 'true' || target.closest('[inert]')) return false;
          target.click(); return true;
        })()
        """
    }
    func workspaceAvailable() -> Bool {
        guard let web = web, window.contentView === web, let current = web.url, let base = bootURL else { return false }
        return current.scheme == "http" && current.host == "127.0.0.1" && current.port == base.port
    }
    func workspaceCommand(_ command: String) {
        guard workspaceAvailable(), let script = Self.workspaceScript(command) else { return }
        window.makeKeyAndOrderFront(nil)
        web.evaluateJavaScript(script, completionHandler: nil)
    }
    @objc func newConversation() { workspaceCommand("new") }
    @objc func openSettings() { workspaceCommand("settings") }
    @objc func openHome() { workspaceCommand("home") }
    func validateMenuItem(_ item: NSMenuItem) -> Bool {
        if [#selector(newConversation), #selector(openSettings), #selector(openHome)].contains(item.action) { return workspaceAvailable() }
        if [#selector(start), #selector(stopBackend), #selector(rebuildBackend), #selector(recoverOwner)].contains(item.action) { return process == nil }
        return true
    }
    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows flag: Bool) -> Bool {
        window.deminiaturize(nil)
        window.makeKeyAndOrderFront(nil)
        return true
    }
    func buildSetup() {
        for view in setup.arrangedSubviews { setup.removeArrangedSubview(view); view.removeFromSuperview() }
        let host = NSView(frame: window.contentView!.bounds)
        host.autoresizingMask = [.width, .height]
        setup.orientation = .vertical; setup.alignment = .leading; setup.spacing = 20
        setup.translatesAutoresizingMaskIntoConstraints = false
        let title = NSTextField(labelWithString: "Haskap")
        title.font = NSFont.systemFont(ofSize: 44, weight: .medium)
        let intro = NSTextField(wrappingLabelWithString: "Your workspace, in its own Mac app.\nHaskap's agents run in a private Linux VM on this Mac.")
        intro.font = NSFont.systemFont(ofSize: 16)
        status.font = NSFont.systemFont(ofSize: 14); status.textColor = .secondaryLabelColor
        let actions = NSStackView(); actions.spacing = 12
        actions.addArrangedSubview(NSButton(title: "Start Haskap", target: self, action: #selector(start)))
        actions.addArrangedSubview(NSButton(title: "Copy install command", target: self, action: #selector(copyInstall)))
        actions.addArrangedSubview(NSButton(title: "Startup log", target: self, action: #selector(showLog)))
        let note = NSTextField(wrappingLabelWithString: "First start downloads Linux and builds the backend. The VM runs natively on this Mac's chip with Apple's Virtualization framework, without CPU emulation. Your data stays in Haskap's private VM. New VMs use 4 CPU / 4 GiB RAM; heavy tools may need more. Nothing starts at login. This app is not Developer ID signed or notarized.")
        note.textColor = .secondaryLabelColor; note.font = NSFont.systemFont(ofSize: 12)
        [title, intro, status, lightweight, actions, note].forEach(setup.addArrangedSubview)
        host.addSubview(setup)
        NSLayoutConstraint.activate([setup.centerXAnchor.constraint(equalTo: host.centerXAnchor),
            setup.centerYAnchor.constraint(equalTo: host.centerYAnchor), setup.widthAnchor.constraint(equalToConstant: 620)])
        window.contentView = host
    }
    func tool(_ name: String) -> Bool {
        ["/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin"].contains {
            FileManager.default.isExecutableFile(atPath: $0 + "/" + name)
        }
    }
    func checkPrerequisites() {
        let missing = ["python3", "limactl"].filter { !tool($0) }
        status.stringValue = missing.isEmpty
            ? "Ready to start. No account or model calls occur until you configure Haskap."
            : "Install the prerequisites once in Terminal, then return here:\n\n" + install + "\n\nMissing: " + missing.joined(separator: ", ")
    }
    // Claude Code's own sign-in, in the person's Terminal, so the command need not be copied
    // from the page. It is the command harness/subscription/claude_signin.py shows for the
    // Lima VM (desktop_terminal_command); nothing is relayed through Haskap, and the person
    // pastes Anthropic's code at Claude Code's own prompt. Fixed text only: nothing from
    // the page, the VM or the environment is placed in the script. `open` with Terminal's
    // URL needs no Automation permission, unlike Terminal's AppleScript `do script`.
    static func claudeSignInScript(directory: String) -> String {
        let quoted = "'" + directory.replacingOccurrences(of: "'", with: "'\\''") + "'"
        return """
        #!/bin/bash
        export PATH="/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
        cleanup() { rm -rf -- \(quoted); }
        trap cleanup EXIT
        echo "Haskap: signing in to Claude with Claude Code's own sign-in, inside Haskap's VM."
        echo "Paste the code Anthropic's page shows at Claude Code's prompt here, not into Haskap."
        echo
        LIMA_HOME="$HOME/Library/Application Support/Haskap/lima" limactl shell haskap -- sudo docker exec -it haskap-desktop /opt/haskap/.venv/bin/python /opt/haskap/desktop/entrypoint.py claude-signin
        status=$?
        echo; echo "Finished (exit $status). You can close this window and return to Haskap."
        exit "$status"

        """
    }
    @objc func claudeSignIn() {
        do {
            let directory = try FileManager.default.url(for: .itemReplacementDirectory, in: .userDomainMask,
                appropriateFor: FileManager.default.temporaryDirectory, create: true)
            try FileManager.default.setAttributes([.posixPermissions: 0o700], ofItemAtPath: directory.path)
            let file = directory.appendingPathComponent("Claude sign-in.command")
            try Self.claudeSignInScript(directory: directory.path).write(to: file, atomically: false, encoding: .utf8)
            try FileManager.default.setAttributes([.posixPermissions: 0o700], ofItemAtPath: file.path)
            guard let terminal = NSWorkspace.shared.urlForApplication(withBundleIdentifier: "com.apple.Terminal") else {
                try? FileManager.default.removeItem(at: directory)
                status.stringValue = "Terminal.app was not found."; return
            }
            NSWorkspace.shared.open([file], withApplicationAt: terminal, configuration: NSWorkspace.OpenConfiguration()) { [weak self] _, error in
                guard let error = error else { return }
                try? FileManager.default.removeItem(at: directory)
                DispatchQueue.main.async { self?.status.stringValue = "Could not open Terminal: " + error.localizedDescription }
            }
        } catch { status.stringValue = "Could not prepare the Claude sign-in: " + error.localizedDescription }
    }
    @objc func copyInstall() {
        NSPasteboard.general.clearContents(); NSPasteboard.general.setString(install, forType: .string)
        status.stringValue = "Copied. Open Terminal, paste and run the command, then click Start Haskap. Homebrew is required; installation is not run automatically."
    }
    @objc func start() {
        guard process == nil else { showLog(); return }
        if !["python3", "limactl"].allSatisfy({ tool($0) }) { checkPrerequisites(); return }
        status.stringValue = "Starting Haskap's private backend… First setup may take a while. Open Startup log for progress."
        run("run", args: ["--no-browser"] + (lightweight.state == .on ? ["--required-only"] : []))
    }
    @objc func stopBackend() {
        guard process == nil else { status.stringValue = "Startup is still running; wait for it to finish before stopping."; showLog(); return }
        let alert = NSAlert(); alert.messageText = "Stop Haskap and release VM memory?"
        alert.informativeText = "Active agent runs will be interrupted. Repositories, conversations and settings are preserved. The VM will remain stopped until you click Start Haskap."
        alert.addButton(withTitle: "Stop backend and VM"); alert.addButton(withTitle: "Cancel")
        alert.beginSheetModal(for: window) { result in
            if result == .alertFirstButtonReturn { self.run("stop-vm") }
        }
    }
    // The in-app replacement for `./setup.sh recover-owner`: the running backend prints a
    // recovery link (#setup=...) that receive() picks up and the window opens. Nothing is
    // started; a stopped backend reports that in the startup log.
    @objc func recoverOwner() {
        guard process == nil else { showLog(); return }
        status.stringValue = "Opening an owner recovery link. It sets a new password after a code emailed to the owner's address. Start Haskap first if it is stopped."
        run("recover-owner")
    }
    @objc func rebuildBackend() {
        guard process == nil else { showLog(); return }
        let alert = NSAlert()
        alert.messageText = "Rebuild Haskap's backend?"
        alert.informativeText = "Finish all active agent runs first. This stops the existing backend, builds this app's bundled UI, and starts it again. Your repositories, conversations and settings are preserved in the VM."
        alert.addButton(withTitle: "Stop and rebuild"); alert.addButton(withTitle: "Cancel")
        alert.beginSheetModal(for: window) { result in
            if result == .alertFirstButtonReturn {
                self.status.stringValue = "Rebuilding the bundled backend. Your VM data is preserved."
                self.run("update", args: ["--confirmed-no-active-runs"] + (self.lightweight.state == .on ? ["--required-only"] : []))
                self.showLog()
            }
        }
    }
    func run(_ command: String, args: [String] = []) {
        let job = Process(); let pipe = Pipe()
        job.executableURL = URL(fileURLWithPath: "/bin/bash")
        if command == "update" { job.arguments = [source.appendingPathComponent("update-macos.sh").path] + args }
        else if command == "stop-vm" { job.arguments = [source.appendingPathComponent("stop-macos.sh").path] }
        else { job.arguments = [source.appendingPathComponent("setup-macos.sh").path, command] + args }
        job.currentDirectoryURL = source
        var env = ProcessInfo.processInfo.environment
        env["PATH"] = "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
        env["PYTHONUNBUFFERED"] = "1"
        // Keep the app's VM private; Finder must not inherit an unrelated Lima configuration.
        env["LIMA_HOME"] = FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("Library/Application Support/Haskap/lima").path
        job.environment = env; job.standardOutput = pipe; job.standardError = pipe
        pending = ""; bootURL = nil; process = job
        pipe.fileHandleForReading.readabilityHandler = { [weak self] handle in
            let bytes = handle.availableData
            guard !bytes.isEmpty, let text = String(data: bytes, encoding: .utf8) else { return }
            DispatchQueue.main.async { self?.receive(text) }
        }
        job.terminationHandler = { [weak self] finished in
            pipe.fileHandleForReading.readabilityHandler = nil
            let remaining = pipe.fileHandleForReading.readDataToEndOfFile()
            DispatchQueue.main.async {
                guard let self = self else { return }
                self.receive(String(data: remaining, encoding: .utf8) ?? "")
                self.receive("\n")
                self.process = nil
                if finished.terminationStatus != 0 {
                    self.status.stringValue = "Haskap could not start. Open Startup log for the error. If an older bundled backend is reported, finish active runs and choose Runtime → Rebuild Backend. Your VM data is kept."
                    self.showLog()
                    if self.quitAfterStop { self.quitAfterStop = false; NSApp.reply(toApplicationShouldTerminate: false) }
                } else if self.quitAfterStop {
                    self.quitAfterStop = false; NSApp.reply(toApplicationShouldTerminate: true)
                } else if let url = self.bootURL {
                    self.web.frame = self.window.contentView!.bounds
                    self.window.contentView = self.web
                    self.web.load(URLRequest(url: url))
                } else {
                    if command == "stop-vm" { self.buildSetup() }
                    self.status.stringValue = command == "stop-vm" ? "Backend and VM stopped. RAM released; data preserved. Click Start when you want to work." : "Startup finished without an app address. Check Startup log."
                }
            }
        }
        do { try job.run() } catch {
            process = nil; status.stringValue = "Could not launch Haskap: " + error.localizedDescription
        }
    }
    func receive(_ chunk: String) {
        pending += chunk
        while let range = pending.range(of: "\n") {
            let line = String(pending[..<range.lowerBound]); pending.removeSubrange(...range.lowerBound)
            if let url = Self.appURL(line) { bootURL = url; append("Haskap is ready. Opening its native window.\n") }
            else { append(Self.safeLog(line) + "\n") }
        }
    }
    nonisolated static func safeLog(_ line: String) -> String {
        line.replacingOccurrences(of: #"#setup=[^\s]+"#, with: "#setup=[private]", options: .regularExpression)
    }
    nonisolated static func appURL(_ line: String) -> URL? {
        guard let parts = URLComponents(string: line.trimmingCharacters(in: .whitespaces)),
              parts.scheme == "http", parts.host == "127.0.0.1", let port = parts.port,
              (1024...65535).contains(port), parts.user == nil, parts.password == nil,
              parts.query == nil, parts.path == "/" || parts.path.isEmpty else { return nil }
        return parts.url
    }
    // Build output can arrive in thousands of short lines. Batch UI updates
    // instead of laying out and scrolling NSTextView for every line, and keep
    // a bounded recent tail even when the startup log has never been opened.
    func append(_ text: String) {
        logChunks.append(text)
        guard !logFlushScheduled else { return }
        logFlushScheduled = true
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.1) { [weak self] in self?.flushLog() }
    }
    nonisolated static func retainedLog(_ text: String, limit: Int = 200_000) -> String {
        let source = text as NSString
        guard source.length > limit else { return text }
        let start = source.length - limit
        let newline = source.range(of: "\n", options: [], range: NSRange(location: start, length: limit))
        if newline.location != NSNotFound { return source.substring(from: NSMaxRange(newline)) }
        // A single long line is unusual but still bounded. Preserve Unicode
        // character boundaries if the cut falls inside a composed character.
        let character = source.rangeOfComposedCharacterSequence(at: start)
        let boundary = character.location == start ? start : NSMaxRange(character)
        return source.substring(from: boundary)
    }
    func flushLog() {
        logFlushScheduled = false
        guard !logChunks.isEmpty else { return }
        let text = logChunks.joined(); logChunks.removeAll(keepingCapacity: true)
        guard let storage = log.textStorage else { return }
        storage.beginEditing()
        storage.append(NSAttributedString(string: text))
        if storage.length > 200_000 {
            storage.replaceCharacters(in: NSRange(location: 0, length: storage.length), with: Self.retainedLog(storage.string))
        }
        storage.endEditing()
        if logWindow?.isVisible == true { log.scrollToEndOfDocument(nil) }
    }
    @objc func showLog() {
        flushLog()
        if logWindow == nil {
            let w = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 840, height: 520), styleMask: [.titled, .closable, .resizable], backing: .buffered, defer: false)
            w.title = "Haskap startup log"; w.isReleasedWhenClosed = false
            let scroll = NSScrollView(frame: w.contentView!.bounds); scroll.autoresizingMask = [.width, .height]; scroll.hasVerticalScroller = true
            log.isEditable = false; log.font = NSFont.monospacedSystemFont(ofSize: 12, weight: .regular)
            log.autoresizingMask = [.width]; log.isVerticallyResizable = true
            scroll.documentView = log; w.contentView = scroll; logWindow = w
        }
        logWindow?.makeKeyAndOrderFront(nil)
    }
    func reportWorkspaceFailure(_ message: String) {
        append(Self.safeLog(message) + "\n")
        guard window.contentView === web, !workspaceFailureVisible else { return }
        workspaceFailureVisible = true
        let alert = NSAlert()
        alert.messageText = "Haskap's workspace connection was interrupted"
        alert.informativeText = message + "\n\nThe backend has not been restarted or stopped. When ready, choose Runtime → Start / Reconnect. The app will not reload your workspace automatically."
        alert.addButton(withTitle: "OK")
        alert.beginSheetModal(for: window) { _ in self.workspaceFailureVisible = false }
    }
    func webViewWebContentProcessDidTerminate(_ webView: WKWebView) {
        reportWorkspaceFailure("The Mac web content process ended.")
    }
    func webView(_ webView: WKWebView, didFailProvisionalNavigation navigation: WKNavigation!, withError error: Error) {
        guard (error as NSError).code != NSURLErrorCancelled else { return }
        reportWorkspaceFailure("The local workspace could not load: " + error.localizedDescription)
    }
    func webView(_ webView: WKWebView, didFail navigation: WKNavigation!, withError error: Error) {
        guard (error as NSError).code != NSURLErrorCancelled else { return }
        reportWorkspaceFailure("The local workspace connection failed: " + error.localizedDescription)
    }
    func webView(_ webView: WKWebView, decidePolicyFor action: WKNavigationAction, decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
        guard let url = action.request.url else { decisionHandler(.cancel); return }
        if url.scheme == "blob" { decisionHandler(action.shouldPerformDownload ? .download : .allow); return }
        if let base = bootURL, url.scheme == "http", url.host == "127.0.0.1", url.port == base.port { decisionHandler(action.shouldPerformDownload ? .download : .allow); return }
        if action.navigationType == .linkActivated, ["https", "http"].contains(url.scheme ?? "") { NSWorkspace.shared.open(url) }
        else if action.navigationType != .linkActivated, HaskapApp.isScriptExternalNavigation(url, mainFrame: action.targetFrame?.isMainFrame ?? false) { askToOpenExternally(url) }
        decisionHandler(.cancel)
    }
    /// A top-level navigation that page script started (not a click) to an outside http(s) site. Never loaded in the web view.
    static func isScriptExternalNavigation(_ url: URL, mainFrame: Bool) -> Bool {
        mainFrame && ["https", "http"].contains(url.scheme ?? "") && url.host != nil
    }
    /// Script, not the user, started this navigation, so the browser opens only after the user confirms. Shows the host only (the URL may carry secrets).
    var externalPromptOpen = false
    func askToOpenExternally(_ url: URL) {
        guard !externalPromptOpen else { return }
        externalPromptOpen = true
        let alert = NSAlert(); alert.messageText = "Open this site in your browser?"
        alert.informativeText = "The page asked to open " + (url.host ?? "an outside site") + ". Haskap never shows outside sites inside its own window."
        alert.addButton(withTitle: "Open in Browser"); alert.addButton(withTitle: "Cancel")
        alert.beginSheetModal(for: window) { [weak self] result in
            self?.externalPromptOpen = false
            if result == .alertFirstButtonReturn { NSWorkspace.shared.open(url) }
        }
    }
    func webView(_ webView: WKWebView, createWebViewWith configuration: WKWebViewConfiguration, for action: WKNavigationAction, windowFeatures: WKWindowFeatures) -> WKWebView? {
        if let url = action.request.url {
            if let base = bootURL, url.scheme == "http", url.host == "127.0.0.1", url.port == base.port { webView.load(action.request) }
            else if ["https", "http"].contains(url.scheme ?? "") { NSWorkspace.shared.open(url) }
        }
        return nil
    }
    func webView(_ webView: WKWebView, runOpenPanelWith parameters: WKOpenPanelParameters,
                 initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping ([URL]?) -> Void) {
        let panel = NSOpenPanel()
        panel.allowsMultipleSelection = parameters.allowsMultipleSelection
        panel.canChooseDirectories = parameters.allowsDirectories
        panel.canChooseFiles = true
        panel.beginSheetModal(for: window) { result in completionHandler(result == .OK ? panel.urls : nil) }
    }
    func webView(_ webView: WKWebView, runJavaScriptAlertPanelWithMessage message: String,
                 initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping () -> Void) {
        let alert = NSAlert(); alert.messageText = "Haskap"; alert.informativeText = message
        alert.addButton(withTitle: "OK")
        alert.beginSheetModal(for: window) { _ in completionHandler() }
    }
    func webView(_ webView: WKWebView, runJavaScriptConfirmPanelWithMessage message: String,
                 initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping (Bool) -> Void) {
        let alert = NSAlert(); alert.messageText = "Haskap"; alert.informativeText = message
        alert.addButton(withTitle: "Continue"); alert.addButton(withTitle: "Cancel")
        alert.beginSheetModal(for: window) { result in completionHandler(result == .alertFirstButtonReturn) }
    }
    func webView(_ webView: WKWebView, runJavaScriptTextInputPanelWithPrompt prompt: String,
                 defaultText: String?, initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping (String?) -> Void) {
        let alert = NSAlert(); alert.messageText = "Haskap"; alert.informativeText = prompt
        let input = NSTextField(string: defaultText ?? ""); input.frame = NSRect(x: 0, y: 0, width: 320, height: 24)
        alert.accessoryView = input; alert.addButton(withTitle: "Continue"); alert.addButton(withTitle: "Cancel")
        alert.beginSheetModal(for: window) { result in completionHandler(result == .alertFirstButtonReturn ? input.stringValue : nil) }
    }
    func webView(_ webView: WKWebView, navigationAction: WKNavigationAction, didBecome download: WKDownload) { download.delegate = self }
    func webView(_ webView: WKWebView, navigationResponse: WKNavigationResponse, didBecome download: WKDownload) { download.delegate = self }
    func webView(_ webView: WKWebView, decidePolicyFor response: WKNavigationResponse,
                 decisionHandler: @escaping (WKNavigationResponsePolicy) -> Void) {
        decisionHandler(response.canShowMIMEType ? .allow : .download)
    }
    func download(_ download: WKDownload, decideDestinationUsing response: URLResponse,
                  suggestedFilename: String, completionHandler: @escaping (URL?) -> Void) {
        let panel = NSSavePanel(); panel.nameFieldStringValue = suggestedFilename
        panel.beginSheetModal(for: window) { result in completionHandler(result == .OK ? panel.url : nil) }
    }
    func vmIsRunning() -> Bool {
        let job = Process(), pipe = Pipe()
        job.executableURL = URL(fileURLWithPath: "/usr/bin/env")
        job.arguments = ["limactl", "list", "--format", "{{.Name}}|{{.Status}}"]
        var env = ProcessInfo.processInfo.environment
        env["PATH"] = "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"
        env["LIMA_HOME"] = FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("Library/Application Support/Haskap/lima").path
        job.environment = env; job.standardOutput = pipe; job.standardError = FileHandle.nullDevice
        do { try job.run(); let data = pipe.fileHandleForReading.readDataToEndOfFile(); job.waitUntilExit()
            return String(data: data, encoding: .utf8)?.split(separator: "\n").contains("haskap|Running") == true
        } catch { return false }
    }
    func applicationShouldTerminate(_ sender: NSApplication) -> NSApplication.TerminateReply {
        guard process != nil || vmIsRunning() else { return .terminateNow }
        let alert = NSAlert(); alert.messageText = "Stop Haskap's VM before quitting?"
        alert.informativeText = process != nil ? "Startup or another backend operation is still running. Wait for it to finish before stopping, or leave it running and quit the window." : "Stopping releases VM memory and interrupts active runs. Your data is preserved."
        alert.addButton(withTitle: process == nil ? "Stop VM and quit" : "Wait")
        alert.addButton(withTitle: "Leave running and quit"); alert.addButton(withTitle: "Cancel")
        let answer = alert.runModal()
        if answer == .alertSecondButtonReturn { return .terminateNow }
        if answer == .alertFirstButtonReturn && process == nil {
            quitAfterStop = true; run("stop-vm"); return .terminateLater
        }
        return .terminateCancel
    }
    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { false }
}
@main struct HaskapMain {
    @MainActor static func main() {
        if CommandLine.arguments.count == 3 && CommandLine.arguments[1] == "--workspace-script" {
            guard let script = HaskapApp.workspaceScript(CommandLine.arguments[2]) else { exit(2) }
            print(script); return
        }
        if CommandLine.arguments.count == 3 && CommandLine.arguments[1] == "--signin-script" {
            print(HaskapApp.claudeSignInScript(directory: CommandLine.arguments[2])); return
        }
        if CommandLine.arguments.contains("--self-test") {
            let accepted = ["http://127.0.0.1:8765/", "http://127.0.0.1:8765/#setup=private"]
            let rejected = ["https://evil.example/", "http://127.0.0.1:80/", "http://user@127.0.0.1:8765/", "http://127.0.0.1:8765/?token=x", "http://127.0.0.1:8765/path", "file:///tmp/index.html"]
            precondition(accepted.allSatisfy { HaskapApp.appURL($0) != nil })
            precondition(rejected.allSatisfy { HaskapApp.appURL($0) == nil })
            precondition(HaskapApp.safeLog("Grant: http://127.0.0.1:8765/#setup=secret-token") == "Grant: http://127.0.0.1:8765/#setup=[private]")
            precondition(HaskapApp.workspaceScript("new")?.contains("#newchat") == true)
            precondition(HaskapApp.workspaceScript("settings")?.contains("#nav-settings") == true)
            precondition(HaskapApp.workspaceScript("home")?.contains("#brand-home") == true)
            precondition(HaskapApp.workspaceScript("shell") == nil)
            precondition(HaskapApp.isScriptExternalNavigation(URL(string: "https://evil.example/x")!, mainFrame: true))
            precondition(!HaskapApp.isScriptExternalNavigation(URL(string: "https://evil.example/x")!, mainFrame: false))
            precondition(!HaskapApp.isScriptExternalNavigation(URL(string: "file:///tmp/a")!, mainFrame: true))
            precondition(!HaskapApp.isScriptExternalNavigation(URL(string: "javascript:alert(1)")!, mainFrame: true))
            let longLog = String(repeating: "old build output\n", count: 20_000) + "latest failure\n"
            let keptLog = HaskapApp.retainedLog(longLog)
            precondition(keptLog.utf16.count <= 200_000 && keptLog.hasSuffix("latest failure\n"))
            let unicodeLog = HaskapApp.retainedLog(String(repeating: "👩🏽‍💻", count: 50_000), limit: 31)
            precondition(unicodeLog == String(repeating: "👩🏽‍💻", count: unicodeLog.count))
            precondition(unicodeLog.utf16.count <= 31)
            let combiningLog = "a" + String(repeating: "\u{0301}", count: 250_000)
            precondition(HaskapApp.retainedLog(combiningLog, limit: 31).utf16.count <= 31)
            precondition(HaskapApp.retainedLog("short output\n") == "short output\n")
            print("Native URL, log privacy, workspace allowlist and bounded Unicode log checks passed.")
            return
        }
        let app = NSApplication.shared
        let delegate = HaskapApp()
        app.delegate = delegate
        app.run()
    }
}
