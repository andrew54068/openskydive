import AppKit
import OpenSkydiveCore
import SwiftUI

private final class EscapableConfirmationPanel: NSPanel {
    var onEscapePressed: (() -> Void)?

    override var canBecomeKey: Bool { true }

    override func cancelOperation(_ sender: Any?) {
        onEscapePressed?()
    }

    override func keyDown(with event: NSEvent) {
        if event.keyCode == 53 { // Escape
            onEscapePressed?()
            return
        }
        super.keyDown(with: event)
    }
}

@MainActor
public final class ConfirmationOverlayController {
    private let panel: EscapableConfirmationPanel

    public init(appController: AppController) {
        let rect = NSRect(x: 0, y: 0, width: 460, height: 245)
        let panel = EscapableConfirmationPanel(
            contentRect: rect,
            styleMask: [.titled, .fullSizeContentView, .nonactivatingPanel],
            backing: .buffered,
            defer: false
        )
        panel.titleVisibility = .hidden
        panel.titlebarAppearsTransparent = true
        panel.level = .floating
        panel.isFloatingPanel = true
        panel.hidesOnDeactivate = false
        panel.isMovableByWindowBackground = true
        panel.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary]
        panel.onEscapePressed = { [weak appController] in
            appController?.cancelConfirmation(reason: "Cancelled via Esc key.")
        }
        panel.contentView = NSHostingView(rootView: ConfirmationOverlayCardView(controller: appController))
        self.panel = panel
    }

    public func present() {
        if let screenFrame = NSScreen.main?.visibleFrame {
            let x = screenFrame.midX - (panel.frame.width / 2.0)
            let y = screenFrame.midY - (panel.frame.height / 2.0) + 60.0
            panel.setFrameOrigin(NSPoint(x: x, y: y))
        }
        panel.makeKeyAndOrderFront(nil)
    }

    public func dismiss() {
        panel.orderOut(nil)
    }
}

public struct ConfirmationOverlayCardView: View {
    @ObservedObject var controller: AppController

    public init(controller: AppController) {
        self.controller = controller
    }

    public var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            HStack {
                Label("HIGH-RISK ACTION REVIEW", systemImage: "exclamationmark.shield.fill")
                    .font(.system(size: 12, weight: .bold, design: .monospaced))
                    .foregroundStyle(.white)
                    .padding(.horizontal, 10)
                    .padding(.vertical, 4)
                    .background(Color(red: 0.85, green: 0.16, blue: 0.16))
                    .clipShape(Capsule())

                Spacer()

                Text("Auto-cancel in \(controller.confirmationRemainingSeconds)s")
                    .font(.system(size: 11, weight: .semibold, design: .monospaced))
                    .foregroundStyle(.orange)
            }

            if let pending = controller.pendingConfirmation {
                Text(pending.reason)
                    .font(.system(size: 14, weight: .semibold))
                    .lineLimit(2)

                VStack(alignment: .leading, spacing: 4) {
                    Text("Command: \(pending.command.canonicalString)")
                        .font(.system(size: 12, weight: .medium, design: .monospaced))
                    Text("Target: \(pending.targetContext.appName) · \(pending.targetContext.title.isEmpty ? pending.targetContext.role : pending.targetContext.title)")
                        .font(.system(size: 11))
                        .foregroundStyle(.secondary)
                }
                .padding(10)
                .frame(maxWidth: .infinity, alignment: .leading)
                .background(Color.primary.opacity(0.06))
                .clipShape(RoundedRectangle(cornerRadius: 8))
            }

            Spacer(minLength: 4)

            HStack {
                Text("Press Esc to cancel immediately")
                    .font(.system(size: 10.5))
                    .foregroundStyle(.secondary)

                Spacer()

                Button("Cancel") {
                    controller.cancelConfirmation(reason: "Cancelled by user.")
                }
                .keyboardShortcut(.cancelAction)

                Button("Confirm & Run") {
                    controller.confirmPendingAction()
                }
                .buttonStyle(.borderedProminent)
                .tint(Color(red: 0.85, green: 0.16, blue: 0.16))
            }
        }
        .padding(18)
        .frame(width: 460, height: 245)
    }
}
