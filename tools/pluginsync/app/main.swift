// PluginSync.app — fenêtre Mac native autour du moteur PluginSync (pluginsync.py).
//
// L'app lance le moteur embarqué (Contents/Resources/pluginsync.py) avec le Python
// d'Apple, attend la ligne « PLUGINSYNC_READY <url> », puis affiche l'interface dans
// sa propre fenêtre. Les données restent dans iCloud Drive/PluginSync.
//
// Compilation : voir build-app.sh (outils de ligne de commande d'Apple suffisent).

import Cocoa
import WebKit

let python = "/usr/bin/python3"

final class AppDelegate: NSObject, NSApplicationDelegate, WKUIDelegate, WKNavigationDelegate {
    var window: NSWindow!
    var webView: WKWebView!
    var server: Process?
    var log = ""
    var serverURL: URL?
    var quitting = false

    // MARK: - Cycle de vie

    func applicationDidFinishLaunching(_ notification: Notification) {
        buildMenu()
        buildWindow()
        NSApp.activate(ignoringOtherApps: true)
        if developerToolsInstalled() {
            startServer()
        } else {
            askForDeveloperTools()
        }
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { true }

    func applicationWillTerminate(_ notification: Notification) {
        quitting = true
        if let s = server, s.isRunning { s.terminate() }
    }

    // MARK: - Fenêtre

    func buildWindow() {
        let config = WKWebViewConfiguration()
        config.websiteDataStore = .nonPersistent()
        webView = WKWebView(frame: .zero, configuration: config)
        webView.uiDelegate = self
        webView.navigationDelegate = self

        window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 1280, height: 820),
                          styleMask: [.titled, .closable, .miniaturizable, .resizable],
                          backing: .buffered, defer: false)
        window.title = "PluginSync"
        window.minSize = NSSize(width: 760, height: 480)
        window.contentView = webView
        window.center()
        window.setFrameAutosaveName("PluginSyncMain")
        window.makeKeyAndOrderFront(nil)
        showMessage("Analyse des plug-ins…", detail: "Scan de ce Mac et lecture d'iCloud Drive.")
    }

    func showMessage(_ title: String, detail: String) {
        let html = """
        <!doctype html><meta charset="utf-8"><style>
        :root{color-scheme:light dark}
        body{font:14px -apple-system,sans-serif;display:flex;height:100vh;margin:0;align-items:center;
             justify-content:center;flex-direction:column;color:#6e6e73;background:transparent}
        h2{font-weight:600;color:CanvasText;margin:0 0 6px;font-size:17px}
        .s{width:22px;height:22px;border:3px solid #8884;border-top-color:#2f6fde;border-radius:50%;
           animation:r .8s linear infinite;margin-bottom:16px}@keyframes r{to{transform:rotate(1turn)}}
        </style><div class="s"></div><h2>\(title)</h2><div>\(detail)</div>
        """
        webView.loadHTMLString(html, baseURL: nil)
    }

    // MARK: - Moteur Python

    func developerToolsInstalled() -> Bool {
        let p = Process()
        p.executableURL = URL(fileURLWithPath: "/usr/bin/xcode-select")
        p.arguments = ["-p"]
        p.standardOutput = FileHandle.nullDevice
        p.standardError = FileHandle.nullDevice
        do { try p.run(); p.waitUntilExit() } catch { return false }
        return p.terminationStatus == 0
    }

    func askForDeveloperTools() {
        let a = NSAlert()
        a.messageText = "PluginSync a besoin des outils de ligne de commande d'Apple"
        a.informativeText = "C'est gratuit et officiel (quelques minutes). Clique sur « Installer », "
            + "suis l'installation, puis rouvre PluginSync."
        a.addButton(withTitle: "Installer")
        a.addButton(withTitle: "Quitter")
        a.beginSheetModal(for: window) { response in
            if response == .alertFirstButtonReturn {
                let p = Process()
                p.executableURL = URL(fileURLWithPath: "/usr/bin/xcode-select")
                p.arguments = ["--install"]
                try? p.run()
            }
            NSApp.terminate(nil)
        }
    }

    func startServer() {
        guard let script = Bundle.main.url(forResource: "pluginsync", withExtension: "py") else {
            fatal("Le moteur pluginsync.py est introuvable dans l'app.")
            return
        }
        let p = Process()
        p.executableURL = URL(fileURLWithPath: python)
        p.arguments = ["-u", script.path, "ui", "--no-browser", "--exit-with-parent"]
        var env = ProcessInfo.processInfo.environment
        env["PYTHONIOENCODING"] = "utf-8"
        env["PYTHONUTF8"] = "1"
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        p.environment = env

        let pipe = Pipe()
        p.standardOutput = pipe
        p.standardError = pipe
        pipe.fileHandleForReading.readabilityHandler = { [weak self] handle in
            let data = handle.availableData
            if data.isEmpty { handle.readabilityHandler = nil; return }
            let text = String(decoding: data, as: UTF8.self)
            DispatchQueue.main.async { self?.consume(text) }
        }
        p.terminationHandler = { [weak self] proc in
            DispatchQueue.main.async { self?.serverEnded(status: proc.terminationStatus) }
        }
        do {
            try p.run()
            server = p
        } catch {
            fatal("Impossible de lancer Python : \(error.localizedDescription)")
        }
    }

    func consume(_ text: String) {
        log += text
        guard serverURL == nil else { return }
        for line in log.components(separatedBy: "\n") where line.hasPrefix("PLUGINSYNC_READY ") {
            let raw = line.dropFirst("PLUGINSYNC_READY ".count).trimmingCharacters(in: .whitespaces)
            if let url = URL(string: raw + "?app=1") {
                serverURL = url
                webView.load(URLRequest(url: url))
            }
            return
        }
    }

    func serverEnded(status: Int32) {
        if quitting { return }
        if serverURL == nil || status != 0 {
            let lines = log.split(separator: "\n").suffix(12).joined(separator: "\n")
            fatal(lines.isEmpty ? "Le moteur s'est arrêté (code \(status))." : lines)
        } else {
            NSApp.terminate(nil)
        }
    }

    func fatal(_ message: String) {
        let a = NSAlert()
        a.alertStyle = .critical
        a.messageText = "PluginSync n'a pas pu démarrer"
        a.informativeText = message
        a.addButton(withTitle: "Quitter")
        a.beginSheetModal(for: window) { _ in NSApp.terminate(nil) }
    }

    // MARK: - Dialogues JavaScript (confirm / prompt / alert) en feuilles natives

    func makeAlert(_ message: String) -> NSAlert {
        let a = NSAlert()
        let parts = message.components(separatedBy: "\n")
        a.messageText = parts.first ?? message
        a.informativeText = parts.dropFirst().joined(separator: "\n")
            .trimmingCharacters(in: .whitespacesAndNewlines)
        return a
    }

    func webView(_ webView: WKWebView, runJavaScriptAlertPanelWithMessage message: String,
                 initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping () -> Void) {
        let a = makeAlert(message)
        a.addButton(withTitle: "OK")
        a.beginSheetModal(for: window) { _ in completionHandler() }
    }

    func webView(_ webView: WKWebView, runJavaScriptConfirmPanelWithMessage message: String,
                 initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping (Bool) -> Void) {
        let a = makeAlert(message)
        a.addButton(withTitle: "OK")
        a.addButton(withTitle: "Annuler")
        a.beginSheetModal(for: window) { r in completionHandler(r == .alertFirstButtonReturn) }
    }

    func webView(_ webView: WKWebView, runJavaScriptTextInputPanelWithPrompt prompt: String,
                 defaultText: String?, initiatedByFrame frame: WKFrameInfo,
                 completionHandler: @escaping (String?) -> Void) {
        let a = makeAlert(prompt)
        a.addButton(withTitle: "OK")
        a.addButton(withTitle: "Annuler")
        let field = NSTextField(frame: NSRect(x: 0, y: 0, width: 360, height: 24))
        field.stringValue = defaultText ?? ""
        a.accessoryView = field
        a.window.initialFirstResponder = field
        a.beginSheetModal(for: window) { r in
            completionHandler(r == .alertFirstButtonReturn ? field.stringValue : nil)
        }
    }

    // Les liens externes s'ouvrent dans le navigateur, pas dans l'app.
    func webView(_ webView: WKWebView, decidePolicyFor action: WKNavigationAction,
                 decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
        if let url = action.request.url, let scheme = url.scheme,
           scheme.hasPrefix("http"), url.host != "127.0.0.1" {
            NSWorkspace.shared.open(url)
            decisionHandler(.cancel)
            return
        }
        decisionHandler(.allow)
    }

    // Si la vue web plante (rare), on recharge.
    func webViewWebContentProcessDidTerminate(_ webView: WKWebView) {
        if let url = serverURL { webView.load(URLRequest(url: url)) }
    }

    // MARK: - Menus

    @objc func rescan(_ sender: Any?) {
        webView.evaluateJavaScript("document.getElementById('b-scan')?.click()", completionHandler: nil)
    }

    @objc func focusSearch(_ sender: Any?) {
        webView.evaluateJavaScript("document.getElementById('q')?.focus()", completionHandler: nil)
    }

    @objc func openSyncFolder(_ sender: Any?) {
        let icloud = FileManager.default.homeDirectoryForCurrentUser
            .appendingPathComponent("Library/Mobile Documents/com~apple~CloudDocs/PluginSync")
        NSWorkspace.shared.open(icloud)
    }

    func buildMenu() {
        let main = NSMenu()

        let appMenu = NSMenu()
        appMenu.addItem(withTitle: "À propos de PluginSync",
                        action: #selector(NSApplication.orderFrontStandardAboutPanel(_:)), keyEquivalent: "")
        appMenu.addItem(.separator())
        appMenu.addItem(withTitle: "Masquer PluginSync", action: #selector(NSApplication.hide(_:)), keyEquivalent: "h")
        let others = appMenu.addItem(withTitle: "Masquer les autres",
                                     action: #selector(NSApplication.hideOtherApplications(_:)), keyEquivalent: "h")
        others.keyEquivalentModifierMask = [.command, .option]
        appMenu.addItem(.separator())
        appMenu.addItem(withTitle: "Quitter PluginSync", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
        main.addItem(submenu(appMenu))

        let file = NSMenu(title: "Fichier")
        file.addItem(withTitle: "Rescanner", action: #selector(rescan(_:)), keyEquivalent: "r")
        file.addItem(withTitle: "Ouvrir le dossier iCloud", action: #selector(openSyncFolder(_:)), keyEquivalent: "")
        file.addItem(.separator())
        file.addItem(withTitle: "Fermer", action: #selector(NSWindow.performClose(_:)), keyEquivalent: "w")
        main.addItem(submenu(file))

        let edit = NSMenu(title: "Édition")
        edit.addItem(withTitle: "Annuler", action: Selector(("undo:")), keyEquivalent: "z")
        edit.addItem(withTitle: "Rétablir", action: Selector(("redo:")), keyEquivalent: "Z")
        edit.addItem(.separator())
        edit.addItem(withTitle: "Couper", action: #selector(NSText.cut(_:)), keyEquivalent: "x")
        edit.addItem(withTitle: "Copier", action: #selector(NSText.copy(_:)), keyEquivalent: "c")
        edit.addItem(withTitle: "Coller", action: #selector(NSText.paste(_:)), keyEquivalent: "v")
        edit.addItem(withTitle: "Tout sélectionner", action: #selector(NSText.selectAll(_:)), keyEquivalent: "a")
        edit.addItem(.separator())
        edit.addItem(withTitle: "Rechercher", action: #selector(focusSearch(_:)), keyEquivalent: "f")
        main.addItem(submenu(edit))

        let win = NSMenu(title: "Fenêtre")
        win.addItem(withTitle: "Réduire", action: #selector(NSWindow.performMiniaturize(_:)), keyEquivalent: "m")
        win.addItem(withTitle: "Zoom", action: #selector(NSWindow.performZoom(_:)), keyEquivalent: "")
        main.addItem(submenu(win))
        NSApp.windowsMenu = win

        NSApp.mainMenu = main
    }

    func submenu(_ menu: NSMenu) -> NSMenuItem {
        let item = NSMenuItem()
        item.submenu = menu
        return item
    }
}

let app = NSApplication.shared
let delegate = AppDelegate()
app.delegate = delegate
app.setActivationPolicy(.regular)
app.run()
