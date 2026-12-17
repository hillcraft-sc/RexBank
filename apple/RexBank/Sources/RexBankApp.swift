import SwiftUI
import RexBankKit

@main
struct RexBankApp: App {
    @State private var model = AppModel.forLaunch()
    @State private var lock = AppLock.forLaunch()
    @Environment(\.scenePhase) private var scenePhase

    var body: some Scene {
        WindowGroup {
            RootView()
                .environment(model)
                .environment(lock)
                .onOpenURL { model.handle(url: $0) }
                .task { await model.start() }
                .onChange(of: scenePhase) { _, phase in
                    switch phase {
                    case .background: lock.lockNow()
                    case .active: if model.phase == .ready { Task { await model.refresh() } }
                    default: break
                    }
                }
        }
        #if os(macOS)
        .defaultSize(width: 900, height: 700)
        #endif
    }
}
