import AppKit
import OpenSkydiveCore
import SwiftUI

@MainActor
public final class GuideOverlayController {
    private let panel: NSPanel

    public init(appController: AppController) {
        let screenFrame = NSScreen.main?.frame ?? NSRect(x: 0, y: 0, width: 1440, height: 900)
        let panel = NSPanel(
            contentRect: screenFrame,
            styleMask: [.nonactivatingPanel, .borderless],
            backing: .buffered,
            defer: false
        )
        panel.level = .statusBar
        panel.isFloatingPanel = true
        panel.ignoresMouseEvents = true
        panel.isOpaque = false
        panel.backgroundColor = .clear
        panel.hasShadow = false
        panel.hidesOnDeactivate = false
        panel.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .stationary, .ignoresCycle]
        panel.contentView = NSHostingView(rootView: GuideOverlayCanvasView(controller: appController))
        self.panel = panel
    }

    public func update(with snapshot: GuideOverlaySnapshot) {
        if snapshot.pointerBeacon == nil && snapshot.highlightCallout == nil {
            panel.orderOut(nil)
            return
        }
        if let screenFrame = NSScreen.main?.frame {
            panel.setFrame(screenFrame, display: true)
        }
        panel.orderFrontRegardless()
    }

    public func hide() {
        panel.orderOut(nil)
    }
}

public struct GuideOverlayCanvasView: View {
    @ObservedObject var controller: AppController
    @State private var pulseScale: CGFloat = 0.85

    public init(controller: AppController) {
        self.controller = controller
    }

    public var body: some View {
        GeometryReader { _ in
            ZStack(alignment: .topLeading) {
                Color.clear

                // Glowing Rounded Callout Frame (`highlight <target> ["label"]`)
                if let callout = controller.guideOverlay.highlightCallout {
                    ZStack(alignment: .topLeading) {
                        RoundedRectangle(cornerRadius: 10, style: .continuous)
                            .stroke(Color.cyan, lineWidth: 3)
                            .background(
                                RoundedRectangle(cornerRadius: 10, style: .continuous)
                                    .fill(Color.cyan.opacity(0.10))
                            )
                            .shadow(color: Color.cyan.opacity(0.8), radius: 10)
                            .frame(width: max(24, callout.rect.width), height: max(24, callout.rect.height))
                            .position(x: callout.rect.midX, y: callout.rect.midY)

                        if let label = callout.label, !label.isEmpty {
                            Text(label)
                                .font(.system(size: 12, weight: .bold))
                                .foregroundStyle(.white)
                                .padding(.horizontal, 10)
                                .padding(.vertical, 4)
                                .background(Color(red: 0.05, green: 0.45, blue: 0.65))
                                .clipShape(Capsule())
                                .shadow(radius: 6)
                                .position(x: callout.rect.midX, y: max(18, callout.rect.minY - 16))
                        }
                    }
                }

                // Animated Pointer Beacon (`point <target> ["label"]`)
                if let beacon = controller.guideOverlay.pointerBeacon {
                    ZStack {
                        Circle()
                            .stroke(Color(red: 0.86, green: 0.15, blue: 0.15).opacity(0.65), lineWidth: 2.5)
                            .frame(width: 48, height: 48)
                            .scaleEffect(pulseScale)

                        Circle()
                            .fill(Color(red: 0.86, green: 0.15, blue: 0.15))
                            .frame(width: 14, height: 14)
                            .overlay(Circle().stroke(Color.white, lineWidth: 2))
                            .shadow(color: .black.opacity(0.45), radius: 4)

                        if let label = beacon.label, !label.isEmpty {
                            Text(label)
                                .font(.system(size: 11.5, weight: .semibold))
                                .foregroundStyle(.white)
                                .padding(.horizontal, 9)
                                .padding(.vertical, 4)
                                .background(Color.black.opacity(0.82))
                                .clipShape(Capsule())
                                .offset(y: 32)
                        }
                    }
                    .position(x: beacon.point.x, y: beacon.point.y)
                    .onAppear {
                        withAnimation(.easeInOut(duration: 0.9).repeatForever(autoreverses: true)) {
                            pulseScale = 1.25
                        }
                    }
                }
            }
        }
        .ignoresSafeArea()
        .allowsHitTesting(false)
    }
}
