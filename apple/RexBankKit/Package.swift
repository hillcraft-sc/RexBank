// swift-tools-version: 6.0
import PackageDescription

// Everything the Mac and iPhone apps need that is not a screen: talking to the server, the Keychain,
// the offline copy, and the arithmetic behind the Today page. It has no UI, so `swift test` covers it.
let package = Package(
    name: "RexBankKit",
    platforms: [.macOS(.v14), .iOS(.v17)],
    products: [.library(name: "RexBankKit", targets: ["RexBankKit"])],
    targets: [
        .target(name: "RexBankKit"),
        .testTarget(name: "RexBankKitTests", dependencies: ["RexBankKit"], resources: [.copy("Fixtures")]),
    ]
)
