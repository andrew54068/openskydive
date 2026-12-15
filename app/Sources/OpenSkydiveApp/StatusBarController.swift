import AppKit
import OpenSkydiveCore
import SwiftUI

@MainActor
public final class StatusBarController: NSObject {
    private let appController: AppController
    private let statusItem: NSStatusItem
    private let popover: NSPopover

    public init(appController: AppController) {
        self.appController = appController
        self.statusItem = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
        self.popover = NSPopover()
        super.init()

        popover.behavior = .transient
        popover.animates = true
        popover.contentSize = NSSize(width: 400, height: 470)
        popover.contentViewController = NSHostingController(rootView: MenuBarPopoverView(controller: appController))

        if let button = statusItem.button {
            button.image = Self.makeStatusIcon(for: appController.uiState)
            button.imagePosition = .imageLeading
            button.toolTip = "OpenSkydive (\(appController.uiState.rawValue))"
            button.target = self
            button.action = #selector(togglePopover(_:))
        }
    }

    public func updateStatusIcon(for state: AgentUIState) {
        guard let button = statusItem.button else { return }
        button.image = Self.makeStatusIcon(for: state)
        button.toolTip = "OpenSkydive — \(state.rawValue)"
    }

    @objc private func togglePopover(_ sender: AnyObject?) {
        guard let button = statusItem.button else { return }
        if popover.isShown {
            popover.performClose(sender)
        } else {
            popover.show(relativeTo: button.bounds, of: button, preferredEdge: .minY)
            popover.contentViewController?.view.window?.makeKey()
        }
    }

    /// Crisp 18x18 vector template status icon reflecting each `AgentUIState`.
    public static func makeStatusIcon(for state: AgentUIState) -> NSImage {
        let size = NSSize(width: 18, height: 18)
        let img = NSImage(size: size, flipped: false) { rect in
            NSColor.black.setStroke()
            NSColor.black.setFill()

            let ringRect = rect.insetBy(dx: 2.0, dy: 2.0)
            let ring = NSBezierPath(ovalIn: ringRect)
            ring.lineWidth = 1.6
            ring.stroke()

            switch state {
            case .idle:
                let innerDot = NSBezierPath(ovalIn: CGRect(x: 7.2, y: 7.2, width: 3.6, height: 3.6))
                innerDot.fill()

            case .listening:
                // 3 crisp audio waveform bars
                for (x, h): (CGFloat, CGFloat) in [(6.0, 4.5), (8.4, 7.6), (10.8, 5.2)] {
                    let bar = NSBezierPath(roundedRect: CGRect(x: x, y: 9.0 - h / 2.0, width: 1.3, height: h), xRadius: 0.6, yRadius: 0.6)
                    bar.fill()
                }

            case .thinking:
                // 3 orbital thinking dots
                for x: CGFloat in [5.6, 8.2, 10.8] {
                    NSBezierPath(ovalIn: CGRect(x: x, y: 8.2, width: 1.6, height: 1.6)).fill()
                }

            case .acting:
                // Crisp north-east pointer arrow
                let arrow = NSBezierPath()
                arrow.move(to: CGPoint(x: 6.0, y: 5.8))
                arrow.line(to: CGPoint(x: 12.2, y: 9.4))
                arrow.line(to: CGPoint(x: 9.4, y: 9.8))
                arrow.line(to: CGPoint(x: 8.6, y: 12.4))
                arrow.close()
                arrow.fill()

            case .paused:
                // Dual pause bars
                NSBezierPath(rect: CGRect(x: 6.4, y: 6.0, width: 1.8, height: 6.0)).fill()
                NSBezierPath(rect: CGRect(x: 9.8, y: 6.0, width: 1.8, height: 6.0)).fill()

            case .confirming:
                // Exclamation mark inside ring
                NSBezierPath(roundedRect: CGRect(x: 8.2, y: 8.2, width: 1.6, height: 4.4), xRadius: 0.8, yRadius: 0.8).fill()
                NSBezierPath(ovalIn: CGRect(x: 8.1, y: 5.4, width: 1.8, height: 1.8)).fill()
            }
            return true
        }
        img.isTemplate = true
        return img
    }
}

public struct MenuBarPopoverView: View {
    @ObservedObject var controller: AppController

    public init(controller: AppController) {
        self.controller = controller
    }

    public var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            // Header
            HStack {
                Circle()
                    .fill(stateColor)
                    .frame(width: 9, height: 9)
                Text("OpenSkydive")
                    .font(.system(size: 14, weight: .bold))
                Text(controller.uiState.rawValue.uppercased())
                    .font(.system(size: 10, weight: .semibold, design: .monospaced))
                    .padding(.horizontal, 6)
                    .padding(.vertical, 2)
                    .background(stateColor.opacity(0.16))
                    .clipShape(Capsule())
                Spacer()
                Button(role: .destructive) {
                    controller.triggerEmergencyStop()
                } label: {
                    Label("Stop (Esc×2)", systemImage: "stop.fill")
                        .font(.system(size: 11, weight: .semibold))
                }
                .buttonStyle(.borderedProminent)
                .tint(.red)
                .controlSize(.small)
            }

            // Command Input Field
            HStack(spacing: 6) {
                TextField("Ask OpenSkydive or hold ⌃Space to talk...", text: $controller.commandInput)
                    .textFieldStyle(.roundedBorder)
                    .onSubmit {
                        controller.submitTypedCommand()
                    }
                Button("Run") {
                    controller.submitTypedCommand()
                }
                .buttonStyle(.borderedProminent)
                .disabled(controller.commandInput.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
            }

            // Voice Controls: Push-to-Talk + Hands-Free VAD Toggle
            HStack(spacing: 10) {
                Button {
                    controller.togglePushToTalk()
                } label: {
                    Label(
                        controller.uiState == .listening ? "Listening…" : "Push-to-Talk (\(controller.config.pushToTalkShortcut))",
                        systemImage: controller.uiState == .listening ? "waveform.circle.fill" : "mic.fill"
                    )
                    .font(.system(size: 11, weight: .medium))
                }
                .buttonStyle(.bordered)
                .tint(controller.uiState == .listening ? .red : .accentColor)

                Spacer()

                Toggle(
                    "Hands-Free VAD",
                    isOn: Binding(
                        get: { controller.config.handsFreeVad },
                        set: { enabled in controller.saveConfigChanges { $0.handsFreeVad = enabled } }
                    )
                )
                .toggleStyle(.switch)
                .controlSize(.small)
                .font(.system(size: 11))
            }

            Divider()

            // 4-Segment Execution Mode Picker
            VStack(alignment: .leading, spacing: 4) {
                HStack {
                    Text("Execution Mode")
                        .font(.system(size: 11, weight: .semibold))
                        .foregroundStyle(.secondary)
                    Spacer()
                    if !controller.config.driveEnabled {
                        Text("Drive locked in Settings")
                            .font(.system(size: 10))
                            .foregroundStyle(.orange)
                    }
                }
                Picker(
                    "",
                    selection: Binding(
                        get: { controller.config.mode },
                        set: { controller.selectMode($0) }
                    )
                ) {
                    ForEach(ExecutionMode.allCases) { mode in
                        Text(mode.displayName).tag(mode)
                    }
                }
                .pickerStyle(.segmented)
                .labelsHidden()

                Text(controller.config.mode.summaryDescription)
                    .font(.system(size: 10.5))
                    .foregroundStyle(.secondary)
                    .lineLimit(2)
            }

            // Model & Cross-Family Synergy Selector
            VStack(alignment: .leading, spacing: 4) {
                Text("Subscription Model & Synergy")
                    .font(.system(size: 11, weight: .semibold))
                    .foregroundStyle(.secondary)

                Picker(
                    "",
                    selection: Binding(
                        get: { controller.config.activePreset },
                        set: { controller.selectPreset($0) }
                    )
                ) {
                    ForEach(ModelSynergyPreset.allCases) { preset in
                        Text(preset.displayTitle).tag(preset)
                    }
                }
                .labelsHidden()
            }

            // Live 6-Clock Telemetry Summary Box
            VStack(alignment: .leading, spacing: 3) {
                Text(controller.statusMessage)
                    .font(.system(size: 11, weight: .medium))
                    .lineLimit(2)
                Text(controller.latestClocks.hudBadgeString)
                    .font(.system(size: 10, design: .monospaced))
                    .foregroundStyle(.secondary)
                if controller.telemetryStats.count > 0 {
                    Text(
                        String(
                            format: "Trials: %d · p50 %.1f ms · p95 %.1f ms · $0.00 API",
                            controller.telemetryStats.count,
                            controller.telemetryStats.p50EndToEndMs,
                            controller.telemetryStats.p95EndToEndMs
                        )
                    )
                    .font(.system(size: 10, design: .monospaced))
                    .foregroundStyle(.secondary)
                }
            }
            .padding(8)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(Color.primary.opacity(0.05))
            .clipShape(RoundedRectangle(cornerRadius: 8))

            Divider()

            // Footer Actions: HUD, Onboarding/Permissions, Settings, Quit
            HStack(spacing: 8) {
                Button {
                    controller.isHUDVisible.toggle()
                    controller.onToggleHUD?(controller.isHUDVisible)
                } label: {
                    Label(controller.isHUDVisible ? "Hide HUD" : "Show HUD", systemImage: "rectangle.inset.bottomleading.filled")
                        .font(.system(size: 11))
                }
                .buttonStyle(.bordered)
                .controlSize(.small)

                Button {
                    controller.refreshPassivePermissions()
                    controller.onOpenOnboarding?()
                } label: {
                    Label("Onboarding & Sandbox", systemImage: "checkmark.shield")
                        .font(.system(size: 11))
                }
                .buttonStyle(.bordered)
                .controlSize(.small)

                Button {
                    controller.onOpenSettings?()
                } label: {
                    Label("Settings", systemImage: "gearshape")
                        .font(.system(size: 11))
                }
                .buttonStyle(.bordered)
                .controlSize(.small)

                Spacer()

                Button("Quit") {
                    NSApplication.shared.terminate(nil)
                }
                .buttonStyle(.plain)
                .font(.system(size: 11))
                .foregroundStyle(.secondary)
            }
        }
        .padding(14)
        .frame(width: 400)
    }

    private var stateColor: Color {
        switch controller.uiState {
        case .idle: return .green
        case .listening: return .red
        case .thinking: return .cyan
        case .acting: return .blue
        case .paused: return .orange
        case .confirming: return .yellow
        }
    }
}
