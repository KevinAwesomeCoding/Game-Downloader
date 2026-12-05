import SwiftUI

@main
struct GameDownloaderMacApp: App {
    @StateObject private var model = AppModel()

    init() {
        _ = DownloadCompletionNotifier.shared
    }

    var body: some Scene {
        WindowGroup("Game Installer") {
            ContentView(model: model)
                .frame(minWidth: 900, minHeight: 620)
                .preferredColorScheme(.dark)
        }
        .windowResizability(.contentSize)

        Window("Mac Remote Assistance", id: "mac-remote-support") {
            MacRemoteSupportWindow(model: model)
                .frame(minWidth: 560, minHeight: 560)
                .preferredColorScheme(.dark)
        }
        .defaultSize(width: 620, height: 720)
        .windowResizability(.contentSize)
        .windowLevel(.floating)
    }
}
