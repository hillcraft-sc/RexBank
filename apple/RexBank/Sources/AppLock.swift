import LocalAuthentication
import Observation
import SwiftUI

/// Optional lock: with it on, the app asks for Face ID, Touch ID or the device passcode each time it comes back
/// from the background, and hides its contents in the app switcher.
@MainActor @Observable
final class AppLock {
    var enabled: Bool { didSet { defaults.set(enabled, forKey: "appLock"); locked = enabled } }
    var locked: Bool
    /// Bumped whenever the app leaves the front, so the screen is rebuilt and nothing (an open menu, a sheet) stays
    /// on show above the lock screen.
    private(set) var epoch = 0
    private(set) var failure: String?

    private let defaults: UserDefaults

    init(defaults: UserDefaults = .standard) {
        self.defaults = defaults
        let on = defaults.bool(forKey: "appLock")
        enabled = on; locked = on
    }

    /// The lock for this launch: a UI test keeps its setting with the test's own settings (AppModel.forLaunch),
    /// so a lock someone turned on in their real copy of the app doesn't lock the test copy.
    static func forLaunch() -> AppLock { AppLock(defaults: AppModel.uiTestDefaults ?? .standard) }

    var available: Bool { LAContext().canEvaluatePolicy(.deviceOwnerAuthentication, error: nil) }

    func lockNow() { if enabled { locked = true } }

    /// The app is no longer in front (inactive or in the background): close whatever is open on top of the contents.
    /// Not while locked, which is also when the Face ID sheet itself makes the app inactive.
    func closeOpenMenus() { if enabled && !locked { epoch += 1 } }

    func unlock() async {
        guard enabled, locked else { return }
        let context = LAContext()
        do {
            let ok = try await context.evaluatePolicy(.deviceOwnerAuthentication, localizedReason: "Show your balances")
            if ok { locked = false; failure = nil }
        } catch {
            failure = "Couldn't unlock. Try again."
        }
    }
}

struct LockScreen: View {
    let lock: AppLock
    var body: some View {
        VStack(spacing: 16) {
            Image(systemName: "lock.fill").font(.system(size: 44)).foregroundStyle(.secondary)
            Text("RexBank is locked").font(.title3.bold())
            if let f = lock.failure { Text(f).foregroundStyle(.secondary) }
            Button("Unlock") { Task { await lock.unlock() } }.buttonStyle(.borderedProminent).controlSize(.large)
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .background(.background)
        .task { await lock.unlock() }
    }
}
