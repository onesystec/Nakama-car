import SwiftUI

@main
struct NakamaCarApp: App {
    var body: some Scene {
        WindowGroup {
            RootView()
        }
    }
}

struct RootView: View {
    @StateObject private var model = WebModel()

    var body: some View {
        ZStack {
            Color("LaunchBackground").ignoresSafeArea()
            // The web app already pads itself for the notch and the home indicator
            // (viewport-fit=cover + env(safe-area-inset-*)), so it fills the whole screen.
            WebView(model: model).ignoresSafeArea()
            if model.isLoading && !model.failed {
                ProgressView().controlSize(.large)
            }
            if model.failed {
                VStack(spacing: 16) {
                    Image(systemName: "wifi.slash").font(.system(size: 40)).foregroundStyle(.secondary)
                    Text("Nessuna connessione").font(.headline)
                    Text("Controlla internet e riprova.").font(.subheadline).foregroundStyle(.secondary)
                    Button("Riprova") { model.reload() }
                        .buttonStyle(.borderedProminent)
                }
                .padding(24)
                .frame(maxWidth: .infinity, maxHeight: .infinity)
                .background(Color("LaunchBackground").ignoresSafeArea())
            }
        }
    }
}
