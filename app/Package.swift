// swift-tools-version: 6.0
import PackageDescription

let package = Package(
    name: "OpenSkydive",
    platforms: [
        .macOS(.v14)
    ],
    products: [
        .library(
            name: "OpenSkydiveCore",
            targets: ["OpenSkydiveCore"]
        ),
        .executable(
            name: "OpenSkydive",
            targets: ["OpenSkydive"]
        )
    ],
    targets: [
        .target(
            name: "OpenSkydiveCore",
            path: "Sources/OpenSkydiveCore"
        ),
        .executableTarget(
            name: "OpenSkydive",
            dependencies: ["OpenSkydiveCore"],
            path: "Sources/OpenSkydiveApp"
        ),
        .testTarget(
            name: "OpenSkydiveTests",
            dependencies: ["OpenSkydiveCore"],
            path: "Tests/OpenSkydiveTests"
        )
    ]
)
