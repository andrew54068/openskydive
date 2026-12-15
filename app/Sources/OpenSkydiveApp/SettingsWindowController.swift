import AppKit
import OpenSkydiveCore
import SwiftUI

@MainActor
public final class SettingsWindowController {
    private let window: NSWindow

    public init(appController: AppController) {
        let window = NSWindow(
            contentRect: NSRect(x: 0, y: 0, width: 600, height: 470),
            styleMask: [.titled, .closable, .miniaturizable],
            backing: .buffered,
            defer: false
        )
        window.title = "OpenSkydive Settings"
        window.isReleasedWhenClosed = false
        window.center()
        window.contentView = NSHostingView(rootView: SettingsTabsView(controller: appController))
        self.window = window
    }

    public func show() {
        window.makeKeyAndOrderFront(nil)
        NSApplication.shared.activate(ignoringOtherApps: true)
    }
}

public struct SettingsTabsView: View {
    @ObservedObject var controller: AppController
    @State private var newExcludedBundleID: String = ""
    @State private var fallbackLanesText: String = ""

    public init(controller: AppController) {
        self.controller = controller
    }

    public var body: some View {
        TabView {
            generalAndModesTab
                .tabItem { Label("General & Modes", systemImage: "slider.horizontal.3") }

            modelsAndSynergyTab
                .tabItem { Label("Models & Synergy", systemImage: "cpu") }

            voiceAndTTSTab
                .tabItem { Label("Voice & Local TTS", systemImage: "waveform") }

            privacyAndSafetyTab
                .tabItem { Label("Privacy & Safety", systemImage: "lock.shield") }
        }
        .padding(16)
        .frame(width: 600, height: 470)
        .onAppear {
            fallbackLanesText = controller.config.fallbackLanes.joined(separator: ", ")
        }
    }

    private var generalAndModesTab: some View {
        Form {
            Section("Execution Mode & Human Control") {
                Picker(
                    "Default Mode",
                    selection: Binding(
                        get: { controller.config.mode },
                        set: { controller.selectMode($0) }
                    )
                ) {
                    ForEach(ExecutionMode.allCases) { mode in
                        Text(mode.displayName).tag(mode)
                    }
                }

                Toggle(
                    "Allow Drive Mode (Full Cursor & Keyboard CGEvent Actuation)",
                    isOn: Binding(
                        get: { controller.config.driveEnabled },
                        set: { allowed in
                            controller.saveConfigChanges { cfg in
                                cfg.driveEnabled = allowed
                                if !allowed && cfg.mode == .drive {
                                    cfg.mode = .guide
                                }
                            }
                        }
                    )
                )

                Text("Safety guardrail: Physical mouse/keyboard movement pauses actuation in < 1 ms, and Double-Esc within 900 ms hard-stops all modes.")
                    .font(.system(size: 11))
                    .foregroundStyle(.secondary)
            }

            Section("Shortcuts & HUD") {
                TextField(
                    "Push-to-Talk Shortcut",
                    text: Binding(
                        get: { controller.config.pushToTalkShortcut },
                        set: { val in controller.saveConfigChanges { $0.pushToTalkShortcut = val } }
                    )
                )

                Toggle(
                    "Show Floating Glass HUD",
                    isOn: Binding(
                        get: { controller.isHUDVisible },
                        set: { vis in
                            controller.isHUDVisible = vis
                            controller.onToggleHUD?(vis)
                        }
                    )
                )

                LabeledContent("Config Path") {
                    Text(controller.configStore.fileURL.path)
                        .font(.system(size: 10.5, design: .monospaced))
                        .foregroundStyle(.secondary)
                }
            }
        }
        .formStyle(.grouped)
    }

    private var modelsAndSynergyTab: some View {
        Form {
            Section("Zero-Extra-API Subscription Lanes ($0.00 Paid Env Stripped)") {
                Picker(
                    "Preset",
                    selection: Binding(
                        get: { controller.config.activePreset },
                        set: { preset in
                            controller.selectPreset(preset)
                        }
                    )
                ) {
                    ForEach(ModelSynergyPreset.allCases) { preset in
                        Text(preset.displayTitle).tag(preset)
                    }
                }

                TextField(
                    "Synergy Mode",
                    text: Binding(
                        get: { controller.config.synergyMode },
                        set: { val in controller.saveConfigChanges { $0.synergyMode = val } }
                    )
                )

                TextField(
                    "Primary Planner Lane",
                    text: Binding(
                        get: { controller.config.primaryLane },
                        set: { val in controller.saveConfigChanges { $0.primaryLane = val } }
                    )
                )

                TextField(
                    "Cross-Family Arbiter Lane",
                    text: Binding(
                        get: { controller.config.arbiterLane },
                        set: { val in controller.saveConfigChanges { $0.arbiterLane = val } }
                    )
                )

                HStack {
                    TextField("Fallback Lanes (comma-separated)", text: $fallbackLanesText)
                    Button("Apply") {
                        let parsed = fallbackLanesText
                            .split(separator: ",")
                            .map { $0.trimmingCharacters(in: .whitespacesAndNewlines) }
                            .filter { !$0.isEmpty }
                        controller.saveConfigChanges { $0.fallbackLanes = parsed }
                    }
                }
            }
        }
        .formStyle(.grouped)
    }

    private var voiceAndTTSTab: some View {
        Form {
            Section("Zero-Cost Local TTS & Barge-In") {
                Toggle(
                    "Enable Local AVSpeechSynthesizer Feedback",
                    isOn: Binding(
                        get: { controller.config.localTTS },
                        set: { val in controller.saveConfigChanges { $0.localTTS = val } }
                    )
                )

                TextField(
                    "TTS Voice Name",
                    text: Binding(
                        get: { controller.config.ttsVoice },
                        set: { val in controller.saveConfigChanges { $0.ttsVoice = val } }
                    )
                )

                Toggle("Speech Barge-In (Interrupt TTS < 10 ms on user voice)", isOn: $controller.speechBargeInEnabled)
            }

            Section("Speculative On-Device STT & VAD") {
                Toggle(
                    "Enable Hands-Free VAD Listening",
                    isOn: Binding(
                        get: { controller.config.handsFreeVad },
                        set: { val in controller.saveConfigChanges { $0.handsFreeVad = val } }
                    )
                )

                Stepper(
                    "VAD Commit Pause: \(controller.config.vadPauseMs) ms",
                    value: Binding(
                        get: { controller.config.vadPauseMs },
                        set: { val in controller.saveConfigChanges { $0.vadPauseMs = val } }
                    ),
                    in: 100...1000,
                    step: 20
                )

                Stepper(
                    "Speculative STT Start: \(controller.config.speculativeSttMs) ms",
                    value: Binding(
                        get: { controller.config.speculativeSttMs },
                        set: { val in controller.saveConfigChanges { $0.speculativeSttMs = val } }
                    ),
                    in: 60...500,
                    step: 20
                )
            }
        }
        .formStyle(.grouped)
    }

    private var privacyAndSafetyTab: some View {
        VStack(alignment: .leading, spacing: 12) {
            Toggle(
                "Mandatory Confirmation Gate for High-Risk Actions (send / delete / pay)",
                isOn: Binding(
                    get: { controller.config.confirmHighRisk },
                    set: { val in controller.saveConfigChanges { $0.confirmHighRisk = val } }
                )
            )
            .font(.system(size: 12.5, weight: .semibold))

            Text("AXSecureTextField values are never read or typed. Excluded bundle IDs below block capture, AX inspection, and actuation:")
                .font(.system(size: 11.5))
                .foregroundStyle(.secondary)

            List {
                ForEach(controller.config.privacyExcludedBundles, id: \.self) { bundleID in
                    HStack {
                        Text(bundleID)
                            .font(.system(size: 12, design: .monospaced))
                        Spacer()
                        Button(role: .destructive) {
                            controller.saveConfigChanges { cfg in
                                cfg.privacyExcludedBundles.removeAll { $0 == bundleID }
                            }
                        } label: {
                            Image(systemName: "trash")
                        }
                        .buttonStyle(.borderless)
                    }
                }
            }
            .frame(minHeight: 190)

            HStack {
                TextField("Add bundle identifier (e.g. com.example.vault)", text: $newExcludedBundleID)
                    .textFieldStyle(.roundedBorder)
                Button("Add") {
                    let trimmed = newExcludedBundleID.trimmingCharacters(in: .whitespacesAndNewlines)
                    guard !trimmed.isEmpty else { return }
                    controller.saveConfigChanges { cfg in
                        if !cfg.privacyExcludedBundles.contains(trimmed) {
                            cfg.privacyExcludedBundles.append(trimmed)
                        }
                    }
                    newExcludedBundleID = ""
                }
                Button("Restore Defaults") {
                    controller.saveConfigChanges { cfg in
                        cfg.privacyExcludedBundles = PrivacyFilter.defaultExcludedBundleIDs
                    }
                }
            }
        }
        .padding(12)
    }
}
