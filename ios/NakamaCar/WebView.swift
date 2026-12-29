import SwiftUI
import UIKit
import WebKit

let productionURL = URL(string: "https://nakama-car-web-production.up.railway.app")!

final class WebModel: ObservableObject {
    @Published var isLoading = true
    @Published var failed = false
    weak var webView: WKWebView?

    func reload() {
        failed = false
        isLoading = true
        if let webView, webView.url != nil {
            webView.reload()
        } else {
            webView?.load(URLRequest(url: productionURL))
        }
    }
}

struct WebView: UIViewRepresentable {
    let model: WebModel

    func makeCoordinator() -> Coordinator { Coordinator(model: model) }

    func makeUIView(context: Context) -> WKWebView {
        let configuration = WKWebViewConfiguration()
        configuration.allowsInlineMediaPlayback = true
        configuration.mediaTypesRequiringUserActionForPlayback = []
        if let path = Bundle.main.path(forResource: "native", ofType: "js"),
           let source = try? String(contentsOfFile: path, encoding: .utf8) {
            configuration.userContentController.addUserScript(
                WKUserScript(source: source, injectionTime: .atDocumentStart, forMainFrameOnly: true))
        }
        configuration.userContentController.add(context.coordinator, name: "nakamaPdf")

        let webView = WKWebView(frame: .zero, configuration: configuration)
        webView.navigationDelegate = context.coordinator
        webView.uiDelegate = context.coordinator
        webView.allowsBackForwardNavigationGestures = true
        // The page handles notches and the home indicator itself.
        webView.scrollView.contentInsetAdjustmentBehavior = .never
        webView.isOpaque = false
        webView.backgroundColor = .clear
        webView.scrollView.backgroundColor = .clear
        webView.customUserAgent = nil
        model.webView = webView
        webView.load(URLRequest(url: productionURL))
        return webView
    }

    func updateUIView(_ webView: WKWebView, context: Context) {}

    final class Coordinator: NSObject, WKNavigationDelegate, WKUIDelegate, WKScriptMessageHandler {
        let model: WebModel
        init(model: WebModel) { self.model = model }

        private func isInApp(_ url: URL) -> Bool {
            url.scheme == "https" && url.host == productionURL.host
        }

        // MARK: Navigation

        func webView(_ webView: WKWebView, decidePolicyFor navigationAction: WKNavigationAction,
                     decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
            guard let url = navigationAction.request.url else { decisionHandler(.cancel); return }
            let scheme = url.scheme ?? ""
            if scheme == "about" { decisionHandler(.allow); return }
            if scheme == "blob" {
                // Documents (PDF) opened by the page: hand them to the share sheet.
                decisionHandler(.cancel)
                if navigationAction.targetFrame?.isMainFrame ?? true {
                    let escaped = url.absoluteString.replacingOccurrences(of: "'", with: "\\'")
                    webView.evaluateJavaScript("window.__nakamaReadBlob && window.__nakamaReadBlob('\(escaped)')")
                }
                return
            }
            if isInApp(url) { decisionHandler(.allow); return }
            // Everything else (other sites, phone, mail, WhatsApp) opens in its own app.
            decisionHandler(.cancel)
            if ["https", "http", "tel", "mailto", "sms", "whatsapp"].contains(scheme) {
                UIApplication.shared.open(url)
            }
        }

        func webView(_ webView: WKWebView, didStartProvisionalNavigation navigation: WKNavigation!) {
            model.isLoading = true
        }

        func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
            model.isLoading = false
            model.failed = false
        }

        func webView(_ webView: WKWebView, didFail navigation: WKNavigation!, withError error: Error) {
            handle(error)
        }

        func webView(_ webView: WKWebView, didFailProvisionalNavigation navigation: WKNavigation!, withError error: Error) {
            handle(error)
        }

        private func handle(_ error: Error) {
            if (error as NSError).code == NSURLErrorCancelled { return }
            model.isLoading = false
            model.failed = true
        }

        func webViewWebContentProcessDidTerminate(_ webView: WKWebView) {
            webView.reload()
        }

        // target="_blank" and window.open with a real address stay in this view when internal.
        func webView(_ webView: WKWebView, createWebViewWith configuration: WKWebViewConfiguration,
                     for navigationAction: WKNavigationAction, windowFeatures: WKWindowFeatures) -> WKWebView? {
            if let url = navigationAction.request.url {
                if isInApp(url) { webView.load(navigationAction.request) }
                else if ["https", "http", "tel", "mailto"].contains(url.scheme ?? "") { UIApplication.shared.open(url) }
            }
            return nil
        }

        // MARK: Camera

        func webView(_ webView: WKWebView, requestMediaCapturePermissionFor origin: WKSecurityOrigin,
                     initiatedByFrame frame: WKFrameInfo, type: WKMediaCaptureType,
                     decisionHandler: @escaping (WKPermissionDecision) -> Void) {
            decisionHandler(origin.host == productionURL.host ? .grant : .deny)
        }

        // MARK: JavaScript dialogs (the page uses alert, confirm and prompt)

        private func present(_ alert: UIAlertController) {
            let scenes = UIApplication.shared.connectedScenes.compactMap { $0 as? UIWindowScene }
            var top = scenes.flatMap { $0.windows }.first(where: { $0.isKeyWindow })?.rootViewController
            while let next = top?.presentedViewController { top = next }
            top?.present(alert, animated: true)
        }

        func webView(_ webView: WKWebView, runJavaScriptAlertPanelWithMessage message: String,
                     initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping () -> Void) {
            let alert = UIAlertController(title: nil, message: message, preferredStyle: .alert)
            alert.addAction(UIAlertAction(title: "OK", style: .default) { _ in completionHandler() })
            present(alert)
        }

        func webView(_ webView: WKWebView, runJavaScriptConfirmPanelWithMessage message: String,
                     initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping (Bool) -> Void) {
            let alert = UIAlertController(title: nil, message: message, preferredStyle: .alert)
            alert.addAction(UIAlertAction(title: "Annulla", style: .cancel) { _ in completionHandler(false) })
            alert.addAction(UIAlertAction(title: "OK", style: .default) { _ in completionHandler(true) })
            present(alert)
        }

        func webView(_ webView: WKWebView, runJavaScriptTextInputPanelWithPrompt prompt: String,
                     defaultText: String?, initiatedByFrame frame: WKFrameInfo,
                     completionHandler: @escaping (String?) -> Void) {
            let alert = UIAlertController(title: nil, message: prompt, preferredStyle: .alert)
            alert.addTextField { $0.text = defaultText }
            alert.addAction(UIAlertAction(title: "Annulla", style: .cancel) { _ in completionHandler(nil) })
            alert.addAction(UIAlertAction(title: "OK", style: .default) { _ in completionHandler(alert.textFields?.first?.text) })
            present(alert)
        }

        // MARK: PDF to the share sheet

        func userContentController(_ userContentController: WKUserContentController, didReceive message: WKScriptMessage) {
            guard message.name == "nakamaPdf",
                  let body = message.body as? [String: Any],
                  let base64 = body["data"] as? String,
                  let data = Data(base64Encoded: base64),
                  data.count <= 16 * 1024 * 1024,
                  data.prefix(4) == Data("%PDF".utf8) else { return }
            let file = FileManager.default.temporaryDirectory.appendingPathComponent("NAKAMA-CAR.pdf")
            do { try data.write(to: file, options: .atomic) } catch { return }
            let sheet = UIActivityViewController(activityItems: [file], applicationActivities: nil)
            let scenes = UIApplication.shared.connectedScenes.compactMap { $0 as? UIWindowScene }
            guard let window = scenes.flatMap({ $0.windows }).first(where: { $0.isKeyWindow }),
                  var top = window.rootViewController else { return }
            while let next = top.presentedViewController { top = next }
            // iPad needs an anchor for the pop-over.
            sheet.popoverPresentationController?.sourceView = window
            sheet.popoverPresentationController?.sourceRect = CGRect(x: window.bounds.midX, y: window.bounds.midY, width: 0, height: 0)
            sheet.popoverPresentationController?.permittedArrowDirections = []
            top.present(sheet, animated: true)
        }
    }
}
