import AppKit
import OpenSkydiveCore
import SwiftUI

@MainActor
public final class FloatingHUDController {
    private let panel: NSPanel

    public init(appController: AppController) {
        let contentRect = NSRect(x: 0, y: 0, width: 640, height: 74)
        let panel = NSPanel(
            contentRect: contentRect,
            styleMask: [.nonactivatingPanel, .borderless, .fullSizeContentView],
            backing: .buffered,
            defer: false
        )
        panel.level = .floating
        panel.isFloatingPanel = true
        panel.hidesOnDeactivate = false
        panel.isOpaque = false
        panel.backgroundColor = .clear
        panel.hasShadow = true
        panel.isMovableByWindowBackground = true
        panel.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .stationary]
        panel.contentView = NSHostingView(rootView: FloatingHUDView(controller: appController))

        if let screenFrame = NSScreen.main?.visibleFrame {
            let originX = screenFrame.midX - (contentRect.width / 2.0)
            let originY = screenFrame.minY + 28.0
            panel.setFrameOrigin(NSPoint(x: originX, y: originY))
        }
        self.panel = panel
    }

    public func show() {
        panel.orderFrontRegardless()
    }

    public func hide() {
        panel.orderOut(nil)
    }

    public func setVisible(_ visible: Bool) {
        if visible {
            show()
        } else {
            hide()
        }
    }
}

public struct FloatingHUDView: View {
    @ObservedObject var controller: AppController

    public init(controller: AppController) {
        self.controller = controller
    }

    public var body: some View {
        HStack(spacing: 12) {
            // Pulsing State Indicator + Mode Badge
            VStack(alignment: .leading, spacing: 4) {
                HStack(spacing: 6) {
                    Circle()
                        .fill(statusDotColor)
                        .frame(width: 8, height: 8)
                    Text(controller.config.mode.badgeText)
                        .font(.system(size: 10, weight: .bold, design: .monospaced))
                        .foregroundStyle(.white)
                        .padding(.horizontal, 6)
                        .padding(.vertical, 2)
                        .background(modeBadgeBackground)
                        .clipShape(Capsule())

                    // Active Model Lane Pill
                    Text(controller.config.activePreset.hudBadge)
                        .font(.system(size: 10, weight: .medium, design: .monospaced))
                        .foregroundStyle(.white.opacity(0.9))
                        .padding(.horizontal, 7)
                        .padding(.vertical, 2)
                        .background(Color.white.opacity(0.12))
                        .clipShape(Capsule())
                }

                // Live / Partial Transcript
                Text(controller.liveTranscript)
                    .font(.system(size: 12.5, weight: .medium))
                    .foregroundStyle(.white)
                    .lineLimit(1)

                // Live 6-Clock Latency Badge (`obs · ipc · ttfa · act · app · hud`)
                Text(controller.latestClocks.hudBadgeString)
                    .font(.system(size: 9.5, weight: .regular, design: .monospaced))
                    .foregroundStyle(.white.opacity(0.68))
                    .lineLimit(1)
            }

            Spacer(minLength: 8)

            // 1-Click Stop Button
            Button {
                controller.triggerEmergencyStop()
            } label: {
                HStack(spacing: 4) {
                    Image(systemName: "stop.fill")
                        .font(.system(size: 10, weight: .bold))
                    Text("Stop")
                        .font(.system(size: 11, weight: .bold))
                }
                .foregroundStyle(.white)
                .padding(.horizontal, 12)
                .padding(.vertical, 7)
                .background(Color(red: 0.86, green: 0.15, blue: 0.15))
                .clipShape(Capsule())
            }
            .buttonStyle(.plain)
        }
        .padding(.horizontal, 16)
        .padding(.vertical, 10)
        .frame(width: 640, height: 74)
        .background(
            RoundedRectangle(cornerRadius: 18, style: .continuous)
                .fill(.ultraThinMaterial)
                .environment(\.colorScheme, .dark)
        )
        .overlay(
            RoundedRectangle(cornerRadius: 18, style: .continuous)
                .strokeBorder(Color.white.opacity(0.18), lineWidth: 1)
        )
        .preferredColorScheme(.dark)
    }

    private var statusDotColor: Color {
        switch controller.uiState {
        case .idle: return .green
        case .listening: return .red
        case .thinking: return .cyan
        case .acting: return .blue
        case .paused: return .orange
        case .confirming: return .yellow
        }
    }

    private var modeBadgeBackground: Color {
        switch controller.config.mode {
        case .dryRun: return Color.purple.opacity(0.75)
        case .guide: return Color.cyan.opacity(0.75)
        case .background: return Color.indigo.opacity(0.8)
        case .drive: return Color.red.opacity(0.8)
        }
    }
}
