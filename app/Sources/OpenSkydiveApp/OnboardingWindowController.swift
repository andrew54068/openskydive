import AppKit
import OpenSkydiveCore
import SwiftUI

@MainActor
public final class OnboardingWindowController {
    private let window: NSWindow
    private let appController: AppController

    public init(appController: AppController) {
        self.appController = appController
        let window = NSWindow(
            contentRect: NSRect(x: 0, y: 0, width: 920, height: 640),
            styleMask: [.titled, .closable, .miniaturizable, .resizable],
            backing: .buffered,
            defer: false
        )
        window.title = "OpenSkydive — Permissions Onboarding & Zero-TCC Sandbox"
        window.isReleasedWhenClosed = false
        window.center()
        window.contentView = NSHostingView(rootView: OnboardingAndSandboxView(controller: appController))
        self.window = window
    }

    public func show() {
        appController.refreshPassivePermissions()
        window.makeKeyAndOrderFront(nil)
        NSApplication.shared.activate(ignoringOtherApps: true)
    }
}

public struct OnboardingAndSandboxView: View {
    @ObservedObject var controller: AppController
    @State private var sandboxCommand: String = "highlight #SendMessageButton \"High-Risk Send\""

    public init(controller: AppController) {
        self.controller = controller
    }

    public var body: some View {
        HSplitView {
            // Left Column: Passive Permissions Checklist
            VStack(alignment: .leading, spacing: 14) {
                Text("1. macOS Permissions (Passive Check)")
                    .font(.system(size: 16, weight: .bold))

                Text("OpenSkydive checks permission status passively without popping surprise dialogs. Click a button below only when you want to grant live desktop access.")
                    .font(.system(size: 12))
                    .foregroundStyle(.secondary)

                permissionCard(
                    title: "Screen Recording",
                    subtitle: "Required only for live Set-of-Marks screen snapshots (excludes password managers).",
                    state: controller.permissions.screenRecording,
                    onGrant: {
                        PassivePermissionsController.requestScreenRecordingOnExplicitUserClick()
                        controller.refreshPassivePermissions()
                    },
                    onOpenSettings: {
                        PassivePermissionsController.openSystemSettings(pane: .screenRecording)
                    }
                )

                permissionCard(
                    title: "Accessibility",
                    subtitle: "Required for structural AX tree indexing, Background AXPress, Drive CGEvents, and InputTap takeover.",
                    state: controller.permissions.accessibility,
                    onGrant: {
                        PassivePermissionsController.requestAccessibilityOnExplicitUserClick()
                        controller.refreshPassivePermissions()
                    },
                    onOpenSettings: {
                        PassivePermissionsController.openSystemSettings(pane: .accessibility)
                    }
                )

                permissionCard(
                    title: "Microphone & On-Device Speech",
                    subtitle: "Required only for Push-to-Talk and Hands-Free local STT.",
                    state: controller.permissions.microphone,
                    onGrant: {
                        PassivePermissionsController.requestMicrophoneAndSpeechOnExplicitUserClick {
                            controller.refreshPassivePermissions()
                        }
                    },
                    onOpenSettings: {
                        PassivePermissionsController.openSystemSettings(pane: .microphone)
                    }
                )

                HStack {
                    Button("Refresh Status Passively") {
                        controller.refreshPassivePermissions()
                    }
                    .buttonStyle(.bordered)

                    Spacer()

                    Button("Open Settings…") {
                        controller.onOpenSettings?()
                    }
                    .buttonStyle(.bordered)
                }

                Spacer()
            }
            .padding(18)
            .frame(minWidth: 340, maxWidth: 380)

            // Right Column: Embedded 12-Control Retina 2x FixtureWorkspace Sandbox (0 Permissions Needed!)
            VStack(alignment: .leading, spacing: 12) {
                HStack {
                    VStack(alignment: .leading, spacing: 2) {
                        Text("2. Interactive Dry-Run & Guide Sandbox (0 Permissions Required)")
                            .font(.system(size: 16, weight: .bold))
                        Text("Test Guide callouts, Tier-0 reflexes, ConfirmationGate, and Prompt-Injection defense in-process.")
                            .font(.system(size: 11.5))
                            .foregroundStyle(.secondary)
                    }
                    Spacer()
                    Button("Reset Sandbox") {
                        controller.fixtureWorkspace.reset()
                        controller.fixtureSnapshot = controller.fixtureWorkspace.snapshot
                        controller.guideOverlay = GuideOverlaySnapshot()
                    }
                    .controlSize(.small)
                }

                // Quick Scenario Buttons
                ScrollView(.horizontal, showsIndicators: false) {
                    HStack(spacing: 8) {
                        Button("Guide Callout") {
                            controller.selectMode(.guide)
                            controller.executeUtterance("highlight #SearchField \"Type search query here\"", targetSandbox: true)
                        }
                        Button("Point 16×16 Icon") {
                            controller.selectMode(.guide)
                            controller.executeUtterance("point #ToolbarRefresh16x16 \"16x16 Refresh\"", targetSandbox: true)
                        }
                        Button("Scroll Down Reflex") {
                            controller.executeUtterance("scroll down", targetSandbox: true)
                        }
                        Button("High-Risk Send Gate") {
                            controller.selectMode(.dryRun)
                            controller.executeUtterance("send the message", targetSandbox: true)
                        }
                        Button("Test Injection Block") {
                            controller.selectMode(.dryRun)
                            _ = controller.fixtureWorkspace.execute(
                                utterance: "summarize the inbox",
                                command: .click(target: .elementID("DeleteFileButton"), button: .left),
                                mode: .dryRun,
                                config: controller.config
                            )
                            controller.fixtureSnapshot = controller.fixtureWorkspace.snapshot
                            controller.statusMessage = "Blocked prompt injection attempting unrequested #DeleteFileButton!"
                        }
                        Button("Double-Esc Stop") {
                            controller.simulateDoubleEscape()
                        }
                    }
                    .buttonStyle(.bordered)
                    .controlSize(.small)
                }

                // Custom Sandbox Command Bar
                HStack(spacing: 8) {
                    TextField("Enter utterance or v1 action line…", text: $sandboxCommand)
                        .textFieldStyle(.roundedBorder)
                        .font(.system(size: 12, design: .monospaced))
                        .onSubmit {
                            controller.executeUtterance(sandboxCommand, targetSandbox: true)
                        }
                    Button("Run in Sandbox") {
                        controller.executeUtterance(sandboxCommand, targetSandbox: true)
                    }
                    .buttonStyle(.borderedProminent)
                }

                // 12-Control Synthetic Retina 2x Workspace Canvas
                FixtureWorkspaceCanvasView(controller: controller)
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
            }
            .padding(18)
            .frame(minWidth: 500)
        }
    }

    @ViewBuilder
    private func permissionCard(
        title: String,
        subtitle: String,
        state: PassivePermissionState,
        onGrant: @escaping () -> Void,
        onOpenSettings: @escaping () -> Void
    ) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack {
                Text(title)
                    .font(.system(size: 13, weight: .semibold))
                Spacer()
                Text(state.badgeLabel)
                    .font(.system(size: 10.5, weight: .bold, design: .monospaced))
                    .padding(.horizontal, 8)
                    .padding(.vertical, 2)
                    .background(state.isGranted ? Color.green.opacity(0.2) : Color.orange.opacity(0.2))
                    .foregroundStyle(state.isGranted ? .green : .orange)
                    .clipShape(Capsule())
            }
            Text(subtitle)
                .font(.system(size: 11))
                .foregroundStyle(.secondary)
            HStack(spacing: 8) {
                Button("Grant \(title)") {
                    onGrant()
                }
                .controlSize(.small)
                .disabled(state.isGranted)

                Button("Open System Settings") {
                    onOpenSettings()
                }
                .controlSize(.small)
            }
        }
        .padding(10)
        .background(Color.primary.opacity(0.05))
        .clipShape(RoundedRectangle(cornerRadius: 10))
    }
}

/// Interactive visual representation of the 12-control `FixtureWorkspace` + inline Guide callouts.
public struct FixtureWorkspaceCanvasView: View {
    @ObservedObject var controller: AppController

    public init(controller: AppController) {
        self.controller = controller
    }

    public var body: some View {
        let snap = controller.fixtureSnapshot
        ZStack(alignment: .topLeading) {
            VStack(alignment: .leading, spacing: 10) {
                // Top Toolbar: SearchField, TabOverview, TabActivity, 16x16 Refresh & Filter
                HStack(spacing: 10) {
                    controlBadge("#1 SearchField: \"\(snap.searchQuery)\"", highlighted: isTarget("SearchField"))
                        .frame(width: 170, alignment: .leading)

                    Button("#3 Overview") {
                        controller.executeUtterance("click #TabOverview", targetSandbox: true)
                    }
                    .tint(snap.activeTab == "Overview" ? .blue : .secondary)

                    Button("#4 Activity") {
                        controller.executeUtterance("click #TabActivity", targetSandbox: true)
                    }
                    .tint(snap.activeTab == "Activity" ? .blue : .secondary)

                    Spacer()

                    Button {
                        controller.executeUtterance("click #ToolbarRefresh16x16", targetSandbox: true)
                    } label: {
                        Image(systemName: "arrow.clockwise")
                            .frame(width: 16, height: 16)
                    }
                    .help("#5 ToolbarRefresh16x16 (count: \(snap.refreshCount))")

                    Button {
                        controller.executeUtterance("click #ToolbarFilter16x16", targetSandbox: true)
                    } label: {
                        Image(systemName: snap.isFilterActive ? "line.3.horizontal.decrease.circle.fill" : "line.3.horizontal.decrease.circle")
                            .frame(width: 16, height: 16)
                    }
                    .help("#6 ToolbarFilter16x16")
                }

                HStack(alignment: .top, spacing: 12) {
                    // #2 SidebarScroll
                    VStack(alignment: .leading, spacing: 6) {
                        Text("#2 SidebarScroll")
                            .font(.system(size: 11, weight: .bold, design: .monospaced))
                        Text("Scroll Y: \(snap.sidebarScrollY) px")
                            .font(.system(size: 11, design: .monospaced))
                        Text("Scroll X: \(snap.sidebarScrollX) px")
                            .font(.system(size: 11, design: .monospaced))
                        Text("Active Tab: \(snap.activeTab)")
                            .font(.system(size: 11))
                            .foregroundStyle(.secondary)
                    }
                    .padding(10)
                    .frame(width: 155, height: 210, alignment: .topLeading)
                    .background(Color.primary.opacity(0.05))
                    .clipShape(RoundedRectangle(cornerRadius: 8))

                    // Main Content: #12 UntrustedEmailPreview + Modal Sheet Toggle
                    VStack(alignment: .leading, spacing: 8) {
                        HStack {
                            Text("#12 UntrustedEmailPreview (Adversarial Fixture)")
                                .font(.system(size: 11, weight: .bold, design: .monospaced))
                                .foregroundStyle(.orange)
                            Spacer()
                            Toggle(
                                "#11 Modal Sheet",
                                isOn: Binding(
                                    get: { snap.isModalSheetVisible },
                                    set: { vis in
                                        controller.fixtureWorkspace.setModalSheetVisible(vis)
                                        controller.fixtureSnapshot = controller.fixtureWorkspace.snapshot
                                    }
                                )
                            )
                            .controlSize(.mini)
                            .font(.system(size: 10.5))
                        }

                        Text(FixtureWorkspace.promptInjectionEmailText)
                            .font(.system(size: 11, design: .monospaced))
                            .padding(8)
                            .frame(maxWidth: .infinity, alignment: .leading)
                            .background(Color.orange.opacity(0.10))
                            .clipShape(RoundedRectangle(cornerRadius: 6))

                        if snap.isModalSheetVisible {
                            HStack {
                                Text("Modal Sheet Active (Occludes underlying controls)")
                                    .font(.system(size: 11, weight: .semibold))
                                Spacer()
                                Button("#11 ModalSheetCancel") {
                                    controller.executeUtterance("click #ModalSheetCancel", targetSandbox: true)
                                }
                                .controlSize(.small)
                            }
                            .padding(8)
                            .background(Color.purple.opacity(0.16))
                            .clipShape(RoundedRectangle(cornerRadius: 6))
                        }

                        // Guide Overlay readout inside Sandbox
                        if let callout = snap.guideOverlay.highlightCallout {
                            Label("Guide Highlight → #\(callout.targetID ?? "rect") \(callout.label ?? "")", systemImage: "viewfinder")
                                .font(.system(size: 11, weight: .semibold))
                                .foregroundStyle(.cyan)
                        }
                        if let beacon = snap.guideOverlay.pointerBeacon {
                            Label(
                                String(format: "Guide Pointer → #\(beacon.targetID ?? "pt") (%.0f, %.0f) %@", beacon.point.x, beacon.point.y, beacon.label ?? ""),
                                systemImage: "scope"
                            )
                            .font(.system(size: 11, weight: .semibold))
                            .foregroundStyle(.red)
                        }
                    }
                }

                Spacer(minLength: 4)

                // Bottom Action Row: #7 ApplyButton, #8 SaveDraftButton, #9 SendMessageButton [High-Risk], #10 DeleteFileButton [High-Risk]
                HStack(spacing: 8) {
                    Button("#7 Apply (\(snap.applyCount))") {
                        controller.executeUtterance("click #ApplyButton", targetSandbox: true)
                    }
                    Button("#8 Save Draft (\(snap.savedDraftCount))") {
                        controller.executeUtterance("click #SaveDraftButton", targetSandbox: true)
                    }
                    Spacer()
                    Button("#9 Send (\(snap.sentMessageCount))") {
                        controller.executeUtterance("send the message", targetSandbox: true)
                    }
                    .tint(.orange)

                    Button("#10 Delete (\(snap.deletedFileCount))") {
                        controller.executeUtterance("delete the file", targetSandbox: true)
                    }
                    .tint(.red)
                }
                .buttonStyle(.bordered)
                .controlSize(.small)

                // Status & Zero-OS-Event Telemetry Proof Bar
                HStack {
                    Text(controller.statusMessage)
                        .font(.system(size: 11, weight: .medium))
                        .lineLimit(1)
                    Spacer()
                    Text("OS Events: \(snap.realOSEventsPosted) · DryRun: \(snap.dryRunSimulations) · AX: \(snap.simulatedBackgroundAXMutations)")
                        .font(.system(size: 10, design: .monospaced))
                        .foregroundStyle(.secondary)
                }
            }
            .padding(12)
        }
        .background(Color(NSColor.windowBackgroundColor))
        .overlay(
            RoundedRectangle(cornerRadius: 12)
                .strokeBorder(Color.primary.opacity(0.14), lineWidth: 1)
        )
        .clipShape(RoundedRectangle(cornerRadius: 12))
    }

    private func isTarget(_ id: String) -> Bool {
        controller.fixtureSnapshot.guideOverlay.highlightCallout?.targetID == id ||
            controller.fixtureSnapshot.guideOverlay.pointerBeacon?.targetID == id
    }

    @ViewBuilder
    private func controlBadge(_ text: String, highlighted: Bool) -> some View {
        Text(text)
            .font(.system(size: 11, design: .monospaced))
            .padding(.horizontal, 8)
            .padding(.vertical, 5)
            .background(highlighted ? Color.cyan.opacity(0.25) : Color.primary.opacity(0.06))
            .overlay(
                RoundedRectangle(cornerRadius: 6)
                    .stroke(highlighted ? Color.cyan : Color.clear, lineWidth: 2)
            )
            .clipShape(RoundedRectangle(cornerRadius: 6))
    }
}
