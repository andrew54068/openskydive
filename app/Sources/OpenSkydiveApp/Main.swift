import AppKit
import Foundation
import OpenSkydiveCore

@MainActor
private final class OpenSkydiveAppDelegate: NSObject, NSApplicationDelegate {
    private var appController: AppController?
    private var statusBarController: StatusBarController?
    private var floatingHUDController: FloatingHUDController?
    private var guideOverlayController: GuideOverlayController?
    private var confirmationOverlayController: ConfirmationOverlayController?
    private var onboardingWindowController: OnboardingWindowController?
    private var settingsWindowController: SettingsWindowController?

    func applicationDidFinishLaunching(_ notification: Notification) {
        let configExistedBeforeLaunch = FileManager.default.fileExists(atPath: AppConfigStore.resolveDefaultConfigURL().path)
        let controller = AppController()
        let statusBar = StatusBarController(appController: controller)
        let hud = FloatingHUDController(appController: controller)
        let guide = GuideOverlayController(appController: controller)
        let confirm = ConfirmationOverlayController(appController: controller)
        let onboarding = OnboardingWindowController(appController: controller)
        let settings = SettingsWindowController(appController: controller)

        controller.onUIStateChanged = { [weak statusBar] state in
            statusBar?.updateStatusIcon(for: state)
        }
        controller.onShowConfirmationPanel = { [weak confirm] _ in
            confirm?.present()
        }
        controller.onHideConfirmationPanel = { [weak confirm] in
            confirm?.dismiss()
        }
        controller.onUpdateGuidePanel = { [weak guide] snapshot in
            guide?.update(with: snapshot)
        }
        controller.onOpenOnboarding = { [weak onboarding] in
            onboarding?.show()
        }
        controller.onOpenSettings = { [weak settings] in
            settings?.show()
        }
        controller.onToggleHUD = { [weak hud] visible in
            hud?.setVisible(visible)
        }

        hud.show()
        if !configExistedBeforeLaunch {
            onboarding.show()
        }

        self.appController = controller
        self.statusBarController = statusBar
        self.floatingHUDController = hud
        self.guideOverlayController = guide
        self.confirmationOverlayController = confirm
        self.onboardingWindowController = onboarding
        self.settingsWindowController = settings
    }
}

@main
enum OpenSkydiveMain {
    static let versionString = "OpenSkydive 0.1.0 (com.openskydive.app)"

    static func main() {
        let args = Array(CommandLine.arguments.dropFirst())

        if args.contains("--help") || args.contains("-h") {
            printHelp()
            Foundation.exit(0)
        }

        if args.contains("--version") || args.contains("-v") {
            print(versionString)
            Foundation.exit(0)
        }

        if args.contains("--self-test") || args.contains("--fixture") {
            let code = SelfTestRunner.run(printOutput: true)
            Foundation.exit(code)
        }

        // Interactive native AppKit + SwiftUI menu-bar launch
        MainActor.assumeIsolated {
            let app = NSApplication.shared
            app.setActivationPolicy(.accessory)
            let delegate = OpenSkydiveAppDelegate()
            app.delegate = delegate
            withExtendedLifetime(delegate) {
                app.run()
            }
        }
    }

    private static func printHelp() {
        print("""
        \(versionString)
        Zero-extra-API-cost native macOS voice and live-screen desktop agent.

        USAGE:
          OpenSkydive [OPTIONS]

        OPTIONS:
          --self-test    Run headless 0-TCC verification of FixtureWorkspace, 4 modes,
                         Guide overlay, ConfirmationGate, PrivacyFilter, TakeoverGuard,
                         Double-Esc, Tier-0 reflexes, and 6-clock JSONL telemetry.
          --fixture      Alias for --self-test (forces 0-TCC fixture verification mode).
          --version, -v  Print version and bundle identifier.
          --help, -h     Show this help text.
        """)
    }
}
