import Foundation

public enum ExecutionMode: String, Codable, CaseIterable, Sendable, Identifiable {
    case dryRun = "dry_run"
    case guide = "guide"
    case background = "background"
    case drive = "drive"

    public var id: String { rawValue }

    public var displayName: String {
        switch self {
        case .dryRun: return "Dry-Run"
        case .guide: return "Guide"
        case .background: return "Background"
        case .drive: return "Drive"
        }
    }

    public var badgeText: String {
        switch self {
        case .dryRun: return "DRY-RUN"
        case .guide: return "GUIDE"
        case .background: return "BACKGROUND"
        case .drive: return "DRIVE"
        }
    }

    public var summaryDescription: String {
        switch self {
        case .dryRun:
            return "Simulates actions in sandbox + overlay + telemetry. Posts 0 OS input events."
        case .guide:
            return "Visual pointer, highlight callouts, and spoken feedback only. Refuses all clicks and keystrokes."
        case .background:
            return "Cursorless targeted AX actuation (AXPress / AXFocused / AXValue) without moving your pointer."
        case .drive:
            return "Full CGEvent cursor and keyboard actuation (requires explicit Allow Drive Mode opt-in)."
        }
    }

    public static let guidePermittedVerbs: Set<String> = [
        "point", "highlight", "say", "wait", "done"
    ]
}

public enum ModeRefusalReason: Sendable, Equatable {
    case guideRefusesActuation(verb: String)
    case driveModeDisabled
}

public enum ModeDispatchMechanism: String, Sendable, Equatable, Codable {
    case simulatedDryRun = "simulated_dry_run"
    case guideOverlay = "guide_overlay"
    case backgroundAX = "background_ax"
    case driveCGEvent = "drive_cgevent"
}

public enum ModePolicyDecision: Sendable, Equatable {
    case dispatch(command: ActionCommand, mechanism: ModeDispatchMechanism, postsOSEvents: Bool)
    case requireConfirmation(reason: String, command: ActionCommand, mechanism: ModeDispatchMechanism)
    case refused(reason: ModeRefusalReason, message: String)
}

public enum ModePolicyEvaluator {
    /// Evaluates whether an `ActionCommand` is permitted in the active `ExecutionMode`.
    public static func evaluate(
        command: ActionCommand,
        mode: ExecutionMode,
        driveEnabled: Bool,
        confirmHighRisk: Bool = true
    ) -> ModePolicyDecision {
        let core = command.innerCommand

        switch mode {
        case .guide:
            guard ExecutionMode.guidePermittedVerbs.contains(core.verbName) else {
                return .refused(
                    reason: .guideRefusesActuation(verb: core.verbName),
                    message: "Guide mode permits only point, highlight, say, wait, and done (refused '\(core.verbName)')."
                )
            }
            if case .confirm(let reason, let inner) = command, confirmHighRisk {
                return .requireConfirmation(reason: reason, command: inner, mechanism: .guideOverlay)
            }
            return .dispatch(command: core, mechanism: .guideOverlay, postsOSEvents: false)

        case .dryRun:
            if case .confirm(let reason, let inner) = command, confirmHighRisk {
                return .requireConfirmation(reason: reason, command: inner, mechanism: .simulatedDryRun)
            }
            return .dispatch(command: core, mechanism: .simulatedDryRun, postsOSEvents: false)

        case .background:
            let mechanism: ModeDispatchMechanism = core.isActuating ? .backgroundAX : .guideOverlay
            if case .confirm(let reason, let inner) = command, confirmHighRisk {
                return .requireConfirmation(reason: reason, command: inner, mechanism: mechanism)
            }
            return .dispatch(command: core, mechanism: mechanism, postsOSEvents: core.isActuating)

        case .drive:
            if core.isActuating && !driveEnabled {
                return .refused(
                    reason: .driveModeDisabled,
                    message: "Drive mode requires explicit 'Allow Drive Mode' opt-in in Settings."
                )
            }
            let mechanism: ModeDispatchMechanism = core.isActuating ? .driveCGEvent : .guideOverlay
            if case .confirm(let reason, let inner) = command, confirmHighRisk {
                return .requireConfirmation(reason: reason, command: inner, mechanism: mechanism)
            }
            return .dispatch(command: core, mechanism: mechanism, postsOSEvents: core.isActuating)
        }
    }
}
