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
                    case .inactive: lock.closeOpenMenus()
                    case .background: lock.closeOpenMenus(); lock.lockNow()
                    case .active: if model.phase == .ready { Task { await model.refresh(); await WalletSync.shared.syncIfDue(model: model) } }
                    default: break
                    }
                }
        }
        #if os(macOS)
        .defaultSize(width: Self.windowSize.width, height: Self.windowSize.height)
        .handlesExternalEvents(matching: ["*"])   // a rexbank:// link goes to this window, never a second one
        #endif
    }

    #if os(macOS)
    /// 900 x 700; a debug run can ask for another size (REXBANK_WINDOW=1440x900) for store pictures.
    private static var windowSize: (width: CGFloat, height: CGFloat) {
        #if DEBUG
        let p = (ProcessInfo.processInfo.environment["REXBANK_WINDOW"] ?? "").split(separator: "x").compactMap { Double($0) }
        if p.count == 2 { return (p[0], p[1]) }
        #endif
        return (900, 700)
    }
    #endif
}
