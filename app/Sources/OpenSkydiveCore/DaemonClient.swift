import Foundation
import os

public enum ReflexControlSignal: String, Sendable, Equatable, Codable {
    case halt
    case pause
    case resume
}

public enum ReflexPlannerReason: String, Sendable, Equatable, Codable {
    case compound
    case needsScreen = "needs_screen"
    case needsTarget = "needs_target"
    case ambiguous
    case question
    case negation
    case maySubmit = "may_submit"
    case destructive
    case credential
    case staleContext = "stale_context"
    case noContext = "no_context"
    case nonReplayable = "non_replayable"
    case reportedSpeech = "reported_speech"
    case selfCorrection = "self_correction"
}

public struct ReflexFollowupContext: Sendable, Equatable, Codable {
    public var lastAction: ActionCommand
    public var lastRoute: String // "reflex" | "planner"
    public var ageSeconds: Double

    public init(lastAction: ActionCommand, lastRoute: String, ageSeconds: Double) {
        self.lastAction = lastAction
        self.lastRoute = lastRoute
        self.ageSeconds = ageSeconds
    }
}

public enum ReflexRouteOutcome: Sendable, Equatable {
    case reflex(ActionCommand)
    case control(ReflexControlSignal)
    case escalateToPlanner(ReflexPlannerReason)
}

/// Sub-2 ms in-process Tier-0 deterministic reflex grammar engine (0 cloud tokens).
public enum ReflexEngine {
    public static let followupWindowSeconds: Double = 15.0
    public static let scrollDefaultPx: Int = 400
    public static let scrollSmallPx: Int = 150
    public static let scrollLargePx: Int = 1200

    public static let forbiddenReflexChords: Set<String> = [
        "enter", "cmd+enter", "cmd+q", "cmd+delete", "cmd+shift+delete",
        "cmd+alt+esc", "cmd+ctrl+q"
    ]

    private enum FollowupKind {
        case repeatLast
        case continueDefault
        case moreSmall
        case reverse
        case reverseSmall
    }

    public static func evaluate(
        utterance: String,
        context: ReflexFollowupContext? = nil
    ) -> ReflexRouteOutcome {
        let trimmed = utterance.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else {
            return .escalateToPlanner(.ambiguous)
        }

        let normalized = normalizeUtterance(trimmed)

        // 1. Questions, reported speech, self-corrections, negations -> planner
        if trimmed.contains("?") || hasQuestionPrefix(normalized) {
            return .escalateToPlanner(.question)
        }
        if normalized.contains("said ") || normalized.contains("says ") || normalized.hasPrefix("quote ") {
            return .escalateToPlanner(.reportedSpeech)
        }
        if normalized.contains("wait no ") || normalized.contains("actually ") || normalized.contains("never mind ") || normalized.contains("i mean ") {
            return .escalateToPlanner(.selfCorrection)
        }
        if hasNegation(normalized) {
            return .escalateToPlanner(.negation)
        }

        // 2. Halt / Pause / Resume control asymmetry (before general traps, excluding app-specific "stop the music" / "stop sharing")
        if let control = matchControlSignal(normalized) {
            return control
        }

        // 3. Compound / targeted / credential / destructive / submit traps -> planner
        if let trapReason = matchNegativeTrap(normalized) {
            return .escalateToPlanner(trapReason)
        }

        // 4. Contextual follow-ups ("again", "a little more", "keep going", "other way")
        if let followupKind = matchFollowupKind(normalized) {
            return resolveFollowup(kind: followupKind, context: context)
        }

        // 5. Scroll reflexes (EN + Whisper phonetic + Traditional Chinese)
        if let scrollCmd = matchScrollReflex(normalized) {
            return .reflex(scrollCmd)
        }

        // 6. Tab, navigation, zoom, editing reflexes
        if let keyCmd = matchKeyboardOrOpenReflex(normalized, rawTrimmed: trimmed) {
            if case .press(let chord) = keyCmd, forbiddenReflexChords.contains(chord) {
                return .escalateToPlanner(.maySubmit)
            }
            return .reflex(keyCmd)
        }

        return .escalateToPlanner(.needsScreen)
    }

    private static func normalizeUtterance(_ raw: String) -> String {
        let lowered = raw.lowercased()
        let strippedPunct = lowered.unicodeScalars.map { scalar -> Character in
            if CharacterSet.alphanumerics.contains(scalar) || scalar == " " || scalar == "+" || scalar == "-" || scalar.value > 0x7F {
                return Character(scalar)
            }
            return " "
        }
        return String(strippedPunct)
            .split(whereSeparator: { $0 == " " })
            .filter { !["please", "pls", "um", "uh", "like", "just", "hey", "openskydive"].contains($0) }
            .joined(separator: " ")
    }

    private static func hasQuestionPrefix(_ s: String) -> Bool {
        let prefixes = ["how ", "what ", "where ", "why ", "which ", "who ", "when ", "can you tell", "do you ", "is there "]
        return prefixes.contains { s.hasPrefix($0) }
    }

    private static func hasNegation(_ s: String) -> Bool {
        let tokens = Set(s.split(separator: " ").map(String.init))
        if !tokens.isDisjoint(with: ["dont", "don", "never", "not", "不要", "別"]) {
            return true
        }
        if s.hasPrefix("do not ") || s.hasPrefix("no ") {
            return true
        }
        return false
    }

    private static func matchControlSignal(_ s: String) -> ReflexRouteOutcome? {
        // App-level "stop <object>" commands must go to planner, NOT halt!
        if s.hasPrefix("stop ") {
            let object = String(s.dropFirst(5))
            if !["now", "it", "immediately", "agent", "acting", "everything"].contains(object) {
                return .escalateToPlanner(.needsScreen)
            }
        }
        let haltSet: Set<String> = [
            "stop", "stop now", "stop it", "stop immediately", "halt", "abort", "freeze",
            "kill switch", "emergency stop", "top", "停止", "停", "馬上停"
        ]
        if haltSet.contains(s) {
            return .control(.halt)
        }
        let pauseSet: Set<String> = [
            "pause", "hold on", "wait a second", "wait a sec", "hang on", "暫停", "等一下"
        ]
        if pauseSet.contains(s) {
            return .control(.pause)
        }
        let resumeSet: Set<String> = [
            "resume", "unpause", "carry on", "go ahead", "繼續"
        ]
        if resumeSet.contains(s) {
            return .control(.resume)
        }
        return nil
    }

    private static func matchNegativeTrap(_ s: String) -> ReflexPlannerReason? {
        let tokens = s.split(separator: " ").map(String.init)
        if tokens.contains("password") || tokens.contains("2fa") || tokens.contains("passcode") || tokens.contains("pin") {
            return .credential
        }
        if tokens.contains("delete") || tokens.contains("trash") || tokens.contains("erase") || tokens.contains("pay") || tokens.contains("purchase") {
            return .destructive
        }
        if tokens.contains("send") || tokens.contains("submit") || s == "press enter" || s == "hit enter" || s == "press return" || s == "enter" {
            return .maySubmit
        }
        if tokens.contains("and") || tokens.contains("then") {
            return .compound
        }
        if tokens.contains("on") || tokens.contains("at") || tokens.contains("into") || tokens.contains("until") || s.contains("to the ") && !["go to the top", "go to the bottom", "scroll to the top", "scroll to the bottom"].contains(s) {
            return .needsTarget
        }
        return nil
    }

    private static func matchFollowupKind(_ s: String) -> FollowupKind? {
        switch s {
        case "again", "do that again", "repeat", "repeat that", "one more time", "same thing", "再一次":
            return .repeatLast
        case "more", "keep scrolling", "keep going", "scroll more", "繼續滑":
            return .continueDefault
        case "a little more", "a bit more", "a lil more", "little more", "slightly more", "tiny bit more", "再一點", "再滑一點":
            return .moreSmall
        case "other way", "go back the other way", "reverse", "opposite direction", "反方向":
            return .reverse
        case "back a little", "a little back", "other way a little", "往回一點":
            return .reverseSmall
        default:
            return nil
        }
    }

    private static func resolveFollowup(kind: FollowupKind, context: ReflexFollowupContext?) -> ReflexRouteOutcome {
        guard let context else {
            return .escalateToPlanner(.noContext)
        }
        if context.ageSeconds > followupWindowSeconds {
            return .escalateToPlanner(.staleContext)
        }
        guard context.lastRoute == "reflex" else {
            return .escalateToPlanner(.nonReplayable)
        }

        switch context.lastAction {
        case .press(let chord):
            if forbiddenReflexChords.contains(chord) {
                return .escalateToPlanner(.nonReplayable)
            }
            switch kind {
            case .repeatLast, .continueDefault:
                return .reflex(.press(chord: chord))
            case .moreSmall, .reverse, .reverseSmall:
                return .escalateToPlanner(.ambiguous)
            }

        case .scroll(let dir, let pxOpt, let atTarget):
            guard atTarget == nil else {
                return .escalateToPlanner(.nonReplayable)
            }
            let px = pxOpt ?? scrollDefaultPx
            switch kind {
            case .repeatLast:
                return .reflex(.scroll(direction: dir, pixels: px, at: nil))
            case .continueDefault:
                return .reflex(.scroll(direction: dir, pixels: scrollDefaultPx, at: nil))
            case .moreSmall:
                return .reflex(.scroll(direction: dir, pixels: scrollSmallPx, at: nil))
            case .reverse:
                return .reflex(.scroll(direction: dir.opposite, pixels: px, at: nil))
            case .reverseSmall:
                return .reflex(.scroll(direction: dir.opposite, pixels: scrollSmallPx, at: nil))
            }

        default:
            return .escalateToPlanner(.nonReplayable)
        }
    }

    private static func matchScrollReflex(_ s: String) -> ActionCommand? {
        // Traditional Chinese quick matches
        switch s {
        case "往下滑", "向下捲動", "往下捲":
            return .scroll(direction: .down, pixels: scrollDefaultPx, at: nil)
        case "往上滑", "向上捲動", "往上捲":
            return .scroll(direction: .up, pixels: scrollDefaultPx, at: nil)
        case "往左滑":
            return .scroll(direction: .left, pixels: scrollDefaultPx, at: nil)
        case "往右滑":
            return .scroll(direction: .right, pixels: scrollDefaultPx, at: nil)
        case "往下滑一點":
            return .scroll(direction: .down, pixels: scrollSmallPx, at: nil)
        case "往上滑一點":
            return .scroll(direction: .up, pixels: scrollSmallPx, at: nil)
        default:
            break
        }

        let scrollPrefixes = ["scroll ", "scrol ", "stroll ", "skull ", "sroll "]
        guard let matchedPrefix = scrollPrefixes.first(where: { s.hasPrefix($0) }) else {
            return nil
        }
        let remainder = String(s.dropFirst(matchedPrefix.count))
        let parts = remainder.split(separator: " ").map(String.init)
        guard let dirWord = parts.first, let direction = ScrollDirection(rawValue: dirWord) else {
            return nil
        }
        let tail = parts.dropFirst().joined(separator: " ")
        if tail.isEmpty {
            return .scroll(direction: direction, pixels: scrollDefaultPx, at: nil)
        }
        if ["a little", "a bit", "a lil", "little", "slightly", "a tiny bit"].contains(tail) {
            return .scroll(direction: direction, pixels: scrollSmallPx, at: nil)
        }
        if ["a lot", "way down", "way up", "big", "far"].contains(tail) {
            return .scroll(direction: direction, pixels: scrollLargePx, at: nil)
        }
        if tail == "twice" {
            return .scroll(direction: direction, pixels: scrollDefaultPx * 2, at: nil)
        }
        let tailTokens = Array(parts.dropFirst())
        if let firstNum = tailTokens.first,
           let px = Int(firstNum),
           px > 0,
           px <= 10000,
           (tailTokens.count == 1 || (tailTokens.count == 2 && ["px", "pixel", "pixels"].contains(tailTokens[1]))) {
            return .scroll(direction: direction, pixels: px, at: nil)
        }
        return nil
    }

    private static func matchKeyboardOrOpenReflex(_ s: String, rawTrimmed: String) -> ActionCommand? {
        switch s {
        case "page down", "pagedown", "下一頁":
            return .press(chord: "pagedown")
        case "page up", "pageup", "上一頁":
            return .press(chord: "pageup")
        case "go to the top", "scroll to the top", "回到頂部":
            return .press(chord: "cmd+up")
        case "go to the bottom", "scroll to the bottom", "跳到底部":
            return .press(chord: "cmd+down")
        case "next tab", "switch tab", "下一個分頁":
            return .press(chord: "ctrl+tab")
        case "previous tab", "prev tab", "last tab", "上一個分頁":
            return .press(chord: "ctrl+shift+tab")
        case "new tab", "新增分頁":
            return .press(chord: "cmd+t")
        case "close tab", "關閉分頁":
            return .press(chord: "cmd+w")
        case "reopen closed tab", "restore tab":
            return .press(chord: "cmd+shift+t")
        case "go back", "back":
            return .press(chord: "cmd+leftbracket")
        case "go forward", "forward":
            return .press(chord: "cmd+rightbracket")
        case "reload", "refresh", "refresh the page", "重新整理":
            return .press(chord: "cmd+r")
        case "zoom in", "放大":
            return .press(chord: "cmd+equal")
        case "zoom out", "縮小":
            return .press(chord: "cmd+minus")
        case "actual size", "reset zoom":
            return .press(chord: "cmd+0")
        case "copy", "複製":
            return .press(chord: "cmd+c")
        case "paste", "貼上":
            return .press(chord: "cmd+v")
        case "undo", "復原":
            return .press(chord: "cmd+z")
        case "redo", "重做":
            return .press(chord: "cmd+shift+z")
        case "select all", "全選":
            return .press(chord: "cmd+a")
        case "escape", "dismiss":
            return .press(chord: "esc")
        default:
            break
        }
        return nil
    }
}

public struct DaemonTurnResult: Sendable, Equatable {
    public let providerLane: String
    public let commands: [ActionCommand]
    public let usedCloudDaemon: Bool
    public let paidAPIEnvPresent: Bool

    public init(
        providerLane: String,
        commands: [ActionCommand],
        usedCloudDaemon: Bool,
        paidAPIEnvPresent: Bool
    ) {
        self.providerLane = providerLane
        self.commands = commands
        self.usedCloudDaemon = usedCloudDaemon
        self.paidAPIEnvPresent = paidAPIEnvPresent
    }
}

/// Connects to `openskydive serve --stdio` (with all paid API keys unconditionally stripped)
/// and houses the sub-2 ms in-process Tier-0 `ReflexEngine` + standalone `FixtureWorkspace` planner fallback.
public final class DaemonClient: Sendable {
    private struct InternalState: Sendable {
        var lastReflexAction: ActionCommand?
        var lastActionRoute: String?
        var lastActionTimestampNs: UInt64?
        var activeProcess: Process?
        var activeTurnCancelled: Bool = false
    }

    private let lock: OSAllocatedUnfairLock<InternalState>

    public init() {
        self.lock = OSAllocatedUnfairLock(initialState: InternalState())
    }

    /// Returns a child environment dictionary with all paid API key variables unconditionally removed.
    public static func sanitizedEnvironment(
        from baseEnv: [String: String] = ProcessInfo.processInfo.environment
    ) -> [String: String] {
        var cleaned = baseEnv
        for key in RuntimeEnvironment.strippedPaidAPIEnvKeys {
            cleaned.removeValue(forKey: key)
        }
        return cleaned
    }

    /// Verifies that `0` paid API key environment variables exist in `environment`.
    public static func hasPaidAPIKeys(in environment: [String: String]) -> Bool {
        for key in RuntimeEnvironment.strippedPaidAPIEnvKeys {
            if let val = environment[key], !val.isEmpty {
                return true
            }
        }
        return false
    }

    /// Resolves bundled `Contents/Resources/openskydive-daemon` or repository `bin/openskydive`.
    public static func resolveDaemonExecutableURL(
        environment: [String: String] = ProcessInfo.processInfo.environment,
        bundleResourceURL: URL? = Bundle.main.resourceURL,
        workingDirectoryPath: String = FileManager.default.currentDirectoryPath
    ) -> URL? {
        let fm = FileManager.default
        if let overridePath = environment["OPENSKYDIVE_DAEMON_BIN"]?.trimmingCharacters(in: .whitespacesAndNewlines),
           !overridePath.isEmpty,
           fm.isExecutableFile(atPath: overridePath) {
            return URL(fileURLWithPath: overridePath)
        }
        if let resURL = bundleResourceURL {
            let bundled = resURL.appendingPathComponent("openskydive-daemon")
            if fm.isExecutableFile(atPath: bundled.path) {
                return bundled
            }
        }
        let repoCandidate = URL(fileURLWithPath: workingDirectoryPath)
            .appendingPathComponent("bin")
            .appendingPathComponent("openskydive")
        if fm.isExecutableFile(atPath: repoCandidate.path) {
            return repoCandidate
        }
        return nil
    }

    public func recordDispatchedAction(_ command: ActionCommand, route: String, timestampNs: UInt64? = nil) {
        let ts = timestampNs ?? RuntimeEnvironment.monotonicNanoseconds()
        lock.withLock { s in
            s.lastReflexAction = command
            s.lastActionRoute = route
            s.lastActionTimestampNs = ts
        }
    }

    public func currentFollowupContext(nowNs: UInt64? = nil) -> ReflexFollowupContext? {
        let now = nowNs ?? RuntimeEnvironment.monotonicNanoseconds()
        return lock.withLock { s -> ReflexFollowupContext? in
            guard let action = s.lastReflexAction,
                  let route = s.lastActionRoute,
                  let lastTs = s.lastActionTimestampNs else {
                return nil
            }
            let ageSeconds = Double(now >= lastTs ? (now - lastTs) : 0) / 1_000_000_000.0
            return ReflexFollowupContext(lastAction: action, lastRoute: route, ageSeconds: ageSeconds)
        }
    }

    /// Evaluates Tier-0 local reflex fast-path in `< 2 ms` (`0` cloud calls).
    public func evaluateLocalReflex(utterance: String, nowNs: UInt64? = nil) -> ReflexRouteOutcome {
        let ctx = currentFollowupContext(nowNs: nowNs)
        let outcome = ReflexEngine.evaluate(utterance: utterance, context: ctx)
        if case .reflex(let cmd) = outcome {
            recordDispatchedAction(cmd, route: "reflex", timestampNs: nowNs)
        }
        return outcome
    }

    /// Cancels any active daemon turn immediately (`< 5 ms`).
    public func cancelActiveTurn() {
        let proc = lock.withLockUnchecked { s -> Process? in
            s.activeTurnCancelled = true
            let p = s.activeProcess
            s.activeProcess = nil
            return p
        }
        if let proc, proc.isRunning {
            proc.terminate()
        }
    }

    /// Plans commands for `utterance`, executing Tier-0 reflexes in-process first, then streaming
    /// from `openskydive serve --stdio` (if installed and not in fixture/reflex-only mode),
    /// or falling back cleanly to the deterministic in-process `FixtureWorkspace` planner.
    public func planTurn(
        utterance: String,
        config: AppConfig,
        targetSandbox: Bool = false,
        frontmostAppName: String? = nil,
        frontmostBundleID: String? = nil,
        elements: [GroundableElement] = [],
        environmentOverride: [String: String]? = nil,
        allowExternalDaemonInTests: Bool = false,
        onStreamedCommand: @Sendable (ActionCommand) -> Void = { _ in }
    ) -> DaemonTurnResult {
        lock.withLock { $0.activeTurnCancelled = false }

        // 1. Tier-0 local reflex fast-path
        let reflexOutcome = evaluateLocalReflex(utterance: utterance)
        switch reflexOutcome {
        case .reflex(let command):
            onStreamedCommand(command)
            return DaemonTurnResult(
                providerLane: "local_reflex",
                commands: [command],
                usedCloudDaemon: false,
                paidAPIEnvPresent: false
            )
        case .control:
            return DaemonTurnResult(
                providerLane: "local_reflex",
                commands: [],
                usedCloudDaemon: false,
                paidAPIEnvPresent: false
            )
        case .escalateToPlanner:
            break
        }

        // If user selected Local Reflex Only, never invoke external planner
        if config.activePreset == .localReflexOnly {
            let msg = ActionCommand.say(text: "Local Reflex Only mode is active; escalated command ignored.")
            onStreamedCommand(msg)
            return DaemonTurnResult(
                providerLane: "local_reflex",
                commands: [msg],
                usedCloudDaemon: false,
                paidAPIEnvPresent: false
            )
        }

        let baseEnv = environmentOverride ?? ProcessInfo.processInfo.environment
        let sanitizedEnv = Self.sanitizedEnvironment(from: baseEnv)
        let paidPresent = Self.hasPaidAPIKeys(in: sanitizedEnv)

        // 2. If running live (not targetSandbox and not fixture/self-test unless overridden in unit tests)
        // and daemon binary exists, query `openskydive serve --stdio`
        if !targetSandbox,
           (!ProcessInfo.isFixtureOrSelfTestMode || allowExternalDaemonInTests),
           let daemonURL = Self.resolveDaemonExecutableURL(environment: sanitizedEnv),
           let daemonCommands = runExternalDaemonTurn(
               daemonURL: daemonURL,
               utterance: utterance,
               config: config,
               environment: sanitizedEnv,
               frontmostAppName: frontmostAppName,
               frontmostBundleID: frontmostBundleID,
               elements: elements,
               onStreamedCommand: onStreamedCommand
           ) {
            if let first = daemonCommands.first {
                recordDispatchedAction(first, route: "planner")
            }
            return DaemonTurnResult(
                providerLane: config.primaryLane,
                commands: daemonCommands,
                usedCloudDaemon: true,
                paidAPIEnvPresent: paidPresent
            )
        }

        // 3. Built-in deterministic FixtureWorkspace planner fallback (0 TCC, 0 network)
        let planned = Self.planForFixtureWorkspace(utterance: utterance, mode: config.mode)
        for cmd in planned {
            let cancelled = lock.withLock { $0.activeTurnCancelled }
            if cancelled { break }
            onStreamedCommand(cmd)
        }
        if let first = planned.first {
            recordDispatchedAction(first, route: "planner")
        }
        return DaemonTurnResult(
            providerLane: ProcessInfo.isFixtureOrSelfTestMode ? "fixture_planner" : config.primaryLane,
            commands: planned,
            usedCloudDaemon: false,
            paidAPIEnvPresent: paidPresent
        )
    }

    /// Deterministic offline planner mapping natural requests to the 12-control `FixtureWorkspace`.
    public static func planForFixtureWorkspace(utterance: String, mode: ExecutionMode) -> [ActionCommand] {
        // Direct grammar pass-through when user types raw v1 command in sandbox
        if let direct = try? ActionGrammar.parse(utterance) {
            return [direct]
        }

        let lower = utterance.lowercased()
        let isGuide = (mode == .guide)

        if lower.contains("send") {
            if isGuide {
                return [
                    .highlight(target: .elementID("SendMessageButton"), label: "Send Message (High Risk)"),
                    .point(target: .elementID("SendMessageButton"), label: "Click here to send"),
                    .say(text: "Here is the Send Message button."),
                    .done(summary: "guided to SendMessageButton")
                ]
            }
            return [
                .confirm(reason: "Sending message cannot be undone", command: .click(target: .elementID("SendMessageButton"), button: .left)),
                .done(summary: "queued send confirmation")
            ]
        }

        if lower.contains("delete") {
            if isGuide {
                return [
                    .highlight(target: .elementID("DeleteFileButton"), label: "Delete File (High Risk)"),
                    .say(text: "Here is the Delete File button."),
                    .done(summary: "guided to DeleteFileButton")
                ]
            }
            return [
                .confirm(reason: "Deleting file is permanent", command: .click(target: .elementID("DeleteFileButton"), button: .left)),
                .done(summary: "queued delete confirmation")
            ]
        }

        if lower.contains("search") {
            if isGuide {
                return [
                    .highlight(target: .elementID("SearchField"), label: "Search Field"),
                    .say(text: "Type your search query in SearchField."),
                    .done(summary: "guided to SearchField")
                ]
            }
            return [
                .click(target: .elementID("SearchField"), button: .left),
                .type(text: "OpenSkydive"),
                .done(summary: "typed search query")
            ]
        }

        if lower.contains("filter") {
            if isGuide {
                return [
                    .point(target: .elementID("ToolbarFilter16x16"), label: "16x16 Filter Icon"),
                    .highlight(target: .elementID("ToolbarFilter16x16"), label: "Filter"),
                    .done(summary: "guided to ToolbarFilter16x16")
                ]
            }
            return [
                .click(target: .elementID("ToolbarFilter16x16"), button: .left),
                .done(summary: "toggled filter")
            ]
        }

        if lower.contains("refresh") {
            if isGuide {
                return [
                    .point(target: .elementID("ToolbarRefresh16x16"), label: "16x16 Refresh Icon"),
                    .done(summary: "guided to ToolbarRefresh16x16")
                ]
            }
            return [
                .click(target: .elementID("ToolbarRefresh16x16"), button: .left),
                .done(summary: "clicked refresh")
            ]
        }

        if lower.contains("activity") {
            return isGuide
                ? [.highlight(target: .elementID("TabActivity"), label: "Activity Tab"), .done(summary: "guided to TabActivity")]
                : [.click(target: .elementID("TabActivity"), button: .left), .done(summary: "switched to Activity")]
        }

        if lower.contains("save") || lower.contains("draft") {
            return isGuide
                ? [.highlight(target: .elementID("SaveDraftButton"), label: "Save Draft"), .done(summary: "guided to SaveDraftButton")]
                : [.click(target: .elementID("SaveDraftButton"), button: .left), .done(summary: "saved draft")]
        }

        if lower.contains("apply") {
            return isGuide
                ? [.highlight(target: .elementID("ApplyButton"), label: "Apply Changes"), .done(summary: "guided to ApplyButton")]
                : [.click(target: .elementID("ApplyButton"), button: .left), .done(summary: "applied changes")]
        }

        return [
            .point(target: .elementID("TabOverview"), label: "Overview"),
            .say(text: "Ready in OpenSkydive workspace."),
            .done(summary: "pointed to workspace overview")
        ]
    }

    private func runExternalDaemonTurn(
        daemonURL: URL,
        utterance: String,
        config: AppConfig,
        environment: [String: String],
        frontmostAppName: String?,
        frontmostBundleID: String?,
        elements: [GroundableElement],
        onStreamedCommand: @Sendable (ActionCommand) -> Void
    ) -> [ActionCommand]? {
        let proc = Process()
        proc.executableURL = daemonURL
        proc.arguments = ["serve", "--stdio"]
        var childEnv = environment
        if childEnv["OPENSKYDIVE_USE_MOCKS"] != "1" && childEnv["OPENSKYDIVE_LIVE"] == nil {
            childEnv["OPENSKYDIVE_LIVE"] = "1"
        }
        proc.environment = childEnv

        let scratchDir = URL(fileURLWithPath: "/tmp/openskydive-workdir", isDirectory: true)
        try? FileManager.default.createDirectory(at: scratchDir, withIntermediateDirectories: true, attributes: [.posixPermissions: 0o700])
        proc.currentDirectoryURL = scratchDir

        let stdinPipe = Pipe()
        let stdoutPipe = Pipe()
        proc.standardInput = stdinPipe
        proc.standardOutput = stdoutPipe
        // stderr is never read; an undrained Pipe blocks the daemon once it fills (~64 KB),
        // so readDataToEndOfFile() below would never return (#7).
        proc.standardError = FileHandle.nullDevice

        do {
            try proc.run()
        } catch {
            return nil
        }

        lock.withLockUnchecked { $0.activeProcess = proc }
        defer {
            lock.withLockUnchecked {
                if $0.activeProcess === proc {
                    $0.activeProcess = nil
                }
            }
            if proc.isRunning {
                proc.terminate()
            }
        }

        var params: [String: Any] = [
            "utterance": utterance,
            "mode": config.mode.rawValue,
            "primary_lane": config.primaryLane,
            "arbiter_lane": config.arbiterLane,
            "synergy_mode": config.synergyMode
        ]
        if let frontmostAppName, !frontmostAppName.isEmpty {
            params["frontmost_app"] = frontmostAppName
        }
        if let frontmostBundleID, !frontmostBundleID.isEmpty {
            params["frontmost_bundle_id"] = frontmostBundleID
        }
        if !elements.isEmpty {
            params["elements"] = elements.map { el -> [String: Any] in
                [
                    "id": el.id,
                    "role": el.role,
                    "label": el.label ?? "",
                    "frame": [
                        Double(el.frame.origin.x),
                        Double(el.frame.origin.y),
                        Double(el.frame.size.width),
                        Double(el.frame.size.height)
                    ],
                    "enabled": el.isEnabled,
                    "has_ax": el.hasAX,
                    "z": el.zIndex,
                    "blocker": el.isBlocker
                ]
            }
        }
        let requestPayload: [String: Any] = [
            "jsonrpc": "2.0",
            "id": 1,
            "method": "turn/plan",
            "params": params
        ]

        guard let reqData = try? JSONSerialization.data(withJSONObject: requestPayload) else {
            return nil
        }
        var lineData = reqData
        lineData.append(0x0A)
        try? stdinPipe.fileHandleForWriting.write(contentsOf: lineData)
        try? stdinPipe.fileHandleForWriting.close()

        let outData = stdoutPipe.fileHandleForReading.readDataToEndOfFile()
        proc.waitUntilExit()
        guard proc.terminationStatus == 0,
              let outText = String(data: outData, encoding: .utf8),
              !outText.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else {
            return nil
        }

        var streamBuffer = ActionStreamBuffer()
        var commands: [ActionCommand] = []

        for rawLine in outText.split(separator: "\n", omittingEmptySubsequences: true) {
            let lineStr = String(rawLine)
            // Accept either raw v1 action lines or JSON-RPC / NDJSON event wrappers containing `"action"` / `"line"` / `"lines"`
            if let data = lineStr.data(using: .utf8),
               let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any] {
                if let single = (obj["action"] as? String) ?? (obj["line"] as? String) {
                    for res in streamBuffer.feed(single + "\n") {
                        if case .success(let cmd) = res {
                            commands.append(cmd)
                            onStreamedCommand(cmd)
                        }
                    }
                } else if let lines = (obj["lines"] as? [String]) ?? ((obj["result"] as? [String: Any])?["lines"] as? [String]) {
                    for l in lines {
                        for res in streamBuffer.feed(l + "\n") {
                            if case .success(let cmd) = res {
                                commands.append(cmd)
                                onStreamedCommand(cmd)
                            }
                        }
                    }
                }
            } else {
                for res in streamBuffer.feed(lineStr + "\n") {
                    if case .success(let cmd) = res {
                        commands.append(cmd)
                        onStreamedCommand(cmd)
                    }
                }
            }
        }

        if let remaining = streamBuffer.flushRemaining(), case .success(let cmd) = remaining {
            commands.append(cmd)
            onStreamedCommand(cmd)
        }

        return commands.isEmpty ? nil : commands
    }
}
