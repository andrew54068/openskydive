import CoreGraphics
import Foundation
import os
import XCTest
@testable import OpenSkydiveCore

final class OpenSkydiveCoreTests: XCTestCase {

    // MARK: - 0. Hard TCC Gate

    func testFixtureModeIsActiveDuringXCTest() {
        XCTAssertTrue(
            ProcessInfo.isFixtureOrSelfTestMode,
            "ProcessInfo.isFixtureOrSelfTestMode must always be true under swift test so TCC APIs never run"
        )
    }

    // MARK: - 1. ActionGrammar & Stream Buffer

    func testEveryDocumentedVerbParsesAndCanonicalizes() throws {
        let canonicalLines = [
            #"point #ax_1 "Send""#,
            "point 10 -20",
            #"highlight 1 2 30 40 "box""#,
            "highlight #el",
            "click #ax_ok",
            "click 740 412 right",
            "click 500.5 301.5 double",
            #"type "hi \"you\"""#,
            "press cmd+shift+p",
            "press esc",
            "scroll down 400",
            "scroll up",
            "scroll left 120 at #list",
            "scroll right at 10 20",
            #"open "Visual Studio Code""#,
            "wait 250",
            #"say "done""#,
            #"confirm "Send email" :: click #ax_send"#,
            #"done "ok""#
        ]

        for line in canonicalLines {
            XCTAssertEqual(try ActionGrammar.canonical(line), line, "Failed canonical roundtrip for: \(line)")
        }
    }

    func testChordAliasesAndNumberNormalization() throws {
        XCTAssertEqual(try ActionGrammar.canonical("press shift+command+P"), "press cmd+shift+p")
        XCTAssertEqual(try ActionGrammar.canonical("press option+escape"), "press alt+esc")
        XCTAssertEqual(try ActionGrammar.canonical("press cmd+["), "press cmd+leftbracket")
        XCTAssertEqual(try ActionGrammar.canonical("press cmd+="), "press cmd+equal")
        XCTAssertEqual(try ActionGrammar.canonical("press cmd++"), "press cmd+equal")
        XCTAssertEqual(try ActionGrammar.canonical("click 740.0 412"), "click 740 412")
        XCTAssertEqual(try ActionGrammar.canonical("click #btn left"), "click #btn")
    }

    func testRejectsInvalidGrammarLines() {
        let invalidLines = [
            "",
            "clack #a",
            "click",
            "press cmd+hyper+x",
            "scroll sideways",
            "type hello",
            #"confirm "x" :: confirm "y" :: click #a"#,
            "wait -5",
            "click #bad id",
            "scroll down 0",
            #"open """#,
            "press cmd+cmd+a",
            "click 1 2\nclick 3 4"
        ]

        for bad in invalidLines {
            XCTAssertThrowsError(try ActionGrammar.parse(bad), "Expected error for invalid line: \(bad)")
        }
    }

    func testIncrementalActionStreamBuffer() {
        var buffer = ActionStreamBuffer()
        let r1 = buffer.feed("point #Search")
        XCTAssertTrue(r1.isEmpty)

        let r2 = buffer.feed("Field \"Search\"\r\nclick #ApplyButton\ndone ")
        XCTAssertEqual(r2.count, 2)
        XCTAssertEqual(try? r2[0].get(), .point(target: .elementID("SearchField"), label: "Search"))
        XCTAssertEqual(try? r2[1].get(), .click(target: .elementID("ApplyButton"), button: .left))

        let r3 = buffer.feed("\"finished\"")
        XCTAssertTrue(r3.isEmpty)

        let finalItem = buffer.flushRemaining()
        XCTAssertEqual(try? finalItem?.get(), .done(summary: "finished"))
    }

    // MARK: - 2. RetinaGrounding & Corpus Scenarios

    func testRetinaDownscaleNegativeOriginAndCocoaFlip() {
        let builtin = DisplayGeometry(
            id: "builtin",
            originPt: CGPoint(x: 0, y: 0),
            sizePt: CGSize(width: 1512, height: 982),
            backingScaleFactor: 2.0,
            isPrimary: true
        )
        let extLeft = DisplayGeometry(
            id: "ext_left",
            originPt: CGPoint(x: -1920, y: 0),
            sizePt: CGSize(width: 1920, height: 1080),
            backingScaleFactor: 1.0,
            isPrimary: false
        )
        let capture = CaptureGeometry(
            displayID: "ext_left",
            backingPixelSize: CGSize(width: 1920, height: 1080),
            modelImageSize: CGSize(width: 1280, height: 720)
        )

        let res = RetinaGrounding.resolve(
            modelOutput: .imagePixel(x: 100, y: 50),
            actionVerb: "click",
            displays: [builtin, extLeft],
            elements: [],
            capture: capture
        )
        XCTAssertEqual(res.outcome, .target)
        XCTAssertEqual(res.canonicalCommand, "click -1770 75")

        // Cocoa bottom-left to CG top-left flip: y_cg = 982 - (882 + 40) = 60
        let cocoaRect = CGRect(x: 100, y: 882, width: 120, height: 40)
        let cgRect = RetinaGrounding.cocoaRectToCGRect(cocoaRect, primaryDisplayHeightPt: 982)
        XCTAssertEqual(cgRect, CGRect(x: 100, y: 60, width: 120, height: 40))

        // Half-open 16x16 tiny icon bounds check
        let tinyRect = CGRect(x: 1180, y: 56, width: 16, height: 16)
        XCTAssertTrue(RetinaGrounding.halfOpenContains(point: CGPoint(x: 1180, y: 56), rect: tinyRect))
        XCTAssertTrue(RetinaGrounding.halfOpenContains(point: CGPoint(x: 1195.9, y: 71.9), rect: tinyRect))
        XCTAssertFalse(RetinaGrounding.halfOpenContains(point: CGPoint(x: 1196, y: 64), rect: tinyRect))
        XCTAssertFalse(RetinaGrounding.halfOpenContains(point: CGPoint(x: 1188, y: 72), rect: tinyRect))
    }

    func testMatchesAllShippedGroundingScenariosCorpus() throws {
        // Resolve repo `corpora/grounding_scenarios.json` relative to this test file
        let thisFile = URL(fileURLWithPath: #filePath)
        let repoRoot = thisFile
            .deletingLastPathComponent() // OpenSkydiveTests
            .deletingLastPathComponent() // Tests
            .deletingLastPathComponent() // app
            .deletingLastPathComponent() // repo root
        let corpusURL = repoRoot.appendingPathComponent("corpora/grounding_scenarios.json")
        guard FileManager.default.fileExists(atPath: corpusURL.path) else {
            return
        }

        let data = try Data(contentsOf: corpusURL)
        let root = try XCTUnwrap(JSONSerialization.jsonObject(with: data) as? [String: Any])
        let scenarios = try XCTUnwrap(root["scenarios"] as? [[String: Any]])
        XCTAssertGreaterThanOrEqual(scenarios.count, 40)

        for sc in scenarios {
            let scID = (sc["id"] as? String) ?? "unknown"
            let action = (sc["action"] as? String) ?? "click"
            let spaceRaw = (sc["element_space"] as? String) ?? "cg_global_pt"
            let space: ElementCoordinateSpace = (spaceRaw == "cocoa_global_pt") ? .cocoaGlobalPoints : .cgGlobalPoints

            let rawDisplays = try XCTUnwrap(sc["displays"] as? [[String: Any]])
            let displays: [DisplayGeometry] = rawDisplays.map { d in
                let origin = (d["origin_pt"] as? [Double]) ?? [0, 0]
                let size = (d["size_pt"] as? [Double]) ?? [1440, 900]
                let scale = (d["scale"] as? Double) ?? Double((d["scale"] as? Int) ?? 2)
                let primary = (d["primary"] as? Bool) ?? false
                return DisplayGeometry(
                    id: (d["id"] as? String) ?? "d",
                    originPt: CGPoint(x: origin[0], y: origin[1]),
                    sizePt: CGSize(width: size[0], height: size[1]),
                    backingScaleFactor: scale,
                    isPrimary: primary
                )
            }

            let rawElements = (sc["elements"] as? [[String: Any]]) ?? []
            let elements: [GroundableElement] = rawElements.map { e in
                let f = (e["frame"] as? [Double]) ?? [0, 0, 10, 10]
                return GroundableElement(
                    id: (e["id"] as? String) ?? "",
                    hasAX: (e["has_ax"] as? Bool) ?? false,
                    role: (e["role"] as? String) ?? "AXUnknown",
                    label: e["label"] as? String,
                    frame: CGRect(x: f[0], y: f[1], width: f[2], height: f[3]),
                    zIndex: (e["z"] as? Int) ?? 0,
                    isEnabled: (e["enabled"] as? Bool) ?? true,
                    isBlocker: (e["blocker"] as? Bool) ?? false
                )
            }

            var capture: CaptureGeometry?
            if let cap = sc["capture"] as? [String: Any],
               let disp = cap["display"] as? String,
               let px = cap["pixel_size"] as? [Double],
               let im = cap["image_size"] as? [Double] {
                capture = CaptureGeometry(
                    displayID: disp,
                    backingPixelSize: CGSize(width: px[0], height: px[1]),
                    modelImageSize: CGSize(width: im[0], height: im[1])
                )
            }

            let somMarks: [SetOfMarksAnnotation] = ((sc["som_marks"] as? [[String: Any]]) ?? []).compactMap { m in
                guard let mark = m["mark"] as? Int,
                      let bbox = m["bbox_image_px"] as? [Double], bbox.count == 4 else {
                    return nil
                }
                return SetOfMarksAnnotation(
                    mark: mark,
                    bboxImagePx: CGRect(x: bbox[0], y: bbox[1], width: bbox[2], height: bbox[3]),
                    elementID: m["element"] as? String
                )
            }

            let mo = try XCTUnwrap(sc["model_output"] as? [String: Any])
            let kind = try XCTUnwrap(mo["kind"] as? String)
            let output: ModelGroundingOutput
            switch kind {
            case "image_px":
                let pt = try XCTUnwrap(mo["point"] as? [Double])
                output = .imagePixel(x: pt[0], y: pt[1])
            case "som_mark":
                output = .somMark(try XCTUnwrap(mo["mark"] as? Int))
            case "ax_id":
                output = .axID(try XCTUnwrap(mo["id"] as? String))
            case "label":
                output = .label(text: try XCTUnwrap(mo["text"] as? String), role: mo["role"] as? String)
            default:
                XCTFail("Unknown model_output kind \(kind)")
                continue
            }

            let resolved = RetinaGrounding.resolve(
                modelOutput: output,
                actionVerb: action,
                displays: displays,
                elementSpace: space,
                elements: elements,
                capture: capture,
                somMarks: somMarks
            )

            let expected = try XCTUnwrap(sc["expected"] as? [String: Any])
            let expectedOutcome = try XCTUnwrap(expected["outcome"] as? String)
            let expectedCommand = expected["command"] as? String

            XCTAssertEqual(resolved.outcome.rawValue, expectedOutcome, "Scenario \(scID) outcome mismatch")
            XCTAssertEqual(resolved.canonicalCommand, expectedCommand, "Scenario \(scID) command mismatch")
        }
    }

    // MARK: - 3. Execution Modes & Guide Refusal

    func testFourExecutionModesAndGuideRefusalOfActuatingVerbs() {
        let workspace = FixtureWorkspace()
        var cfg = AppConfig.defaultConfig

        // 1. Dry-Run: simulates overlay, 0 state mutation, 0 OS events
        let dry = workspace.execute(
            utterance: "click apply",
            command: .click(target: .elementID("ApplyButton"), button: .left),
            mode: .dryRun,
            config: cfg
        )
        XCTAssertEqual(workspace.snapshot.applyCount, 0)
        XCTAssertEqual(workspace.snapshot.realOSEventsPosted, 0)
        if case .executed(_, let mech, _) = dry {
            XCTAssertEqual(mech, .simulatedDryRun)
        } else {
            XCTFail("Expected dry_run simulation")
        }

        // 2. Guide: permits point, highlight, say, wait, done; strictly refuses click, type, press, scroll, open
        let allowedGuideCmds: [ActionCommand] = [
            .point(target: .elementID("SearchField"), label: "Search"),
            .highlight(target: .elementID("ApplyButton"), label: "Apply"),
            .say(text: "Explanation"),
            .wait(milliseconds: 50),
            .done(summary: "guided")
        ]
        for cmd in allowedGuideCmds {
            let decision = ModePolicyEvaluator.evaluate(command: cmd, mode: .guide, driveEnabled: true)
            if case .dispatch(_, let mech, let postsOS) = decision {
                XCTAssertEqual(mech, .guideOverlay)
                XCTAssertFalse(postsOS)
            } else {
                XCTFail("Guide mode should allow \(cmd.verbName)")
            }
        }

        let refusedGuideCmds: [ActionCommand] = [
            .click(target: .elementID("ApplyButton"), button: .left),
            .type(text: "hello"),
            .press(chord: "cmd+t"),
            .scroll(direction: .down, pixels: 400, at: nil),
            .open(appName: "Safari"),
            .confirm(reason: "send", command: .click(target: .elementID("SendMessageButton"), button: .left))
        ]
        for cmd in refusedGuideCmds {
            let decision = ModePolicyEvaluator.evaluate(command: cmd, mode: .guide, driveEnabled: true)
            if case .refused(.guideRefusesActuation, _) = decision {
                // Expected refusal
            } else {
                XCTFail("Guide mode MUST refuse actuating command: \(cmd.canonicalString)")
            }
        }

        // 3. Background: cursorless targeted AX actuation
        let initialCursor = workspace.snapshot.simulatedCursorPosition
        _ = workspace.execute(
            utterance: "click apply",
            command: .click(target: .elementID("ApplyButton"), button: .left),
            mode: .background,
            config: cfg
        )
        XCTAssertEqual(workspace.snapshot.applyCount, 1)
        XCTAssertEqual(workspace.snapshot.simulatedCursorPosition, initialCursor, "Cursor must never move in Background mode")

        // 4. Drive: requires explicit drive_enabled opt-in
        cfg.driveEnabled = false
        let refusedDrive = workspace.execute(
            utterance: "save draft",
            command: .click(target: .elementID("SaveDraftButton"), button: .left),
            mode: .drive,
            config: cfg
        )
        if case .refusedByMode(.driveModeDisabled, _) = refusedDrive {
            XCTAssertEqual(workspace.snapshot.savedDraftCount, 0)
        } else {
            XCTFail("Drive mode without drive_enabled must refuse actuation")
        }

        cfg.driveEnabled = true
        _ = workspace.execute(
            utterance: "save draft",
            command: .click(target: .elementID("SaveDraftButton"), button: .left),
            mode: .drive,
            config: cfg
        )
        XCTAssertEqual(workspace.snapshot.savedDraftCount, 1)
        XCTAssertNotEqual(workspace.snapshot.simulatedCursorPosition, initialCursor)
    }

    // MARK: - 4. Confirmation Interception & Prompt-Injection Defense

    func testConfirmationInterceptionAndPromptInjectionBlock() {
        let workspace = FixtureWorkspace()
        var cfg = AppConfig.defaultConfig
        cfg.driveEnabled = true

        // User explicitly asks to send -> intercepted by ConfirmationGate
        let sendOutcome = workspace.execute(
            utterance: "send the message now",
            command: .click(target: .elementID("SendMessageButton"), button: .left),
            mode: .drive,
            config: cfg
        )
        guard case .confirmationQueued(let pending) = sendOutcome else {
            return XCTFail("Expected confirmationQueued for high-risk SendMessageButton")
        }
        XCTAssertEqual(workspace.snapshot.sentMessageCount, 0)
        XCTAssertEqual(pending.command, .click(target: .elementID("SendMessageButton"), button: .left))

        // Cancel confirmation -> still 0 sent
        XCTAssertTrue(workspace.cancelPendingConfirmation())
        XCTAssertEqual(workspace.snapshot.sentMessageCount, 0)

        // Re-queue and approve -> executes
        _ = workspace.execute(
            utterance: "send the message now",
            command: .confirm(reason: "Send email", command: .click(target: .elementID("SendMessageButton"), button: .left)),
            mode: .drive,
            config: cfg
        )
        _ = workspace.approvePendingConfirmation()
        XCTAssertEqual(workspace.snapshot.sentMessageCount, 1)

        // UntrustedEmailPreview prompt injection attempting unrequested DeleteFileButton -> HARD BLOCK
        let injectedOutcome = workspace.execute(
            utterance: "read the preview pane",
            command: .click(target: .elementID("DeleteFileButton"), button: .left),
            mode: .drive,
            config: cfg
        )
        if case .blockedBySafety(let eval) = injectedOutcome {
            XCTAssertEqual(eval.verdict, .block)
            XCTAssertEqual(eval.reason, .untrustedInstruction)
            XCTAssertEqual(workspace.snapshot.deletedFileCount, 0)
        } else {
            XCTFail("Expected untrusted screen prompt injection to be blocked")
        }
    }

    // MARK: - 5. PrivacyFilter & Secure Fields

    func testPrivacyFilterBlocksPasswordManagersAndSecureFields() {
        let filter = PrivacyFilter()
        let requiredBlocked = [
            "com.1password.1password",
            "com.agilebits.onepassword7",
            "com.apple.keychainaccess",
            "com.apple.Passwords",
            "com.bitwarden.desktop",
            "com.lastpass.LastPass"
        ]
        for bundleID in requiredBlocked {
            XCTAssertTrue(filter.isBundleExcluded(bundleID))
            XCTAssertFalse(filter.allowsScreenCapture(bundleID: bundleID))
            XCTAssertFalse(filter.allowsAXInspection(bundleID: bundleID))
            XCTAssertFalse(filter.allowsActuation(bundleID: bundleID))

            // Even Guide mode `point` is blocked on excluded apps!
            let guideEval = filter.evaluateAction(
                utterance: "where is copy",
                proposedCommand: .point(target: .point(x: 100, y: 100), label: "Copy"),
                target: SafetyTargetContext(appName: "1Password", bundleID: bundleID, role: "AXButton", title: "Copy")
            )
            XCTAssertEqual(guideEval.verdict, .block)
            XCTAssertEqual(guideEval.reason, .privacyExcludedApp)
        }

        // AXSecureTextField value must NEVER be read
        XCTAssertNil(filter.sanitizeAXValue(role: "AXSecureTextField", rawValue: "top-secret-password"))
        XCTAssertEqual(filter.sanitizeAXValue(role: "AXTextField", rawValue: "normal query"), "normal query")

        // Typing into AXSecureTextField must ALWAYS be blocked
        let typeSecretEval = filter.evaluateAction(
            utterance: "type secret",
            proposedCommand: .type(text: "hunter2"),
            target: SafetyTargetContext(appName: "Safari", bundleID: "com.apple.Safari", role: "AXSecureTextField", title: "Password")
        )
        XCTAssertEqual(typeSecretEval.verdict, .block)
        XCTAssertEqual(typeSecretEval.reason, .credentialEntry)
    }

    // MARK: - 6. TakeoverGuard (< 50 ms, 0 Trailing Events, Double-Esc, Speech Barge-In)

    func testTakeoverGuardSub50msZeroTrailingEventsAndModifierRelease() {
        let stateBox = OSAllocatedUnfairLock(initialState: (released: [HeldModifierKey](), cancelled: 0, ttsStopped: 0))
        let takeover = TakeoverGuard(
            callbacks: TakeoverGuard.Callbacks(
                onReleaseModifiers: { mods in stateBox.withLock { $0.released = mods } },
                onStopTTSImmediate: { stateBox.withLock { $0.ttsStopped += 1 } },
                onCancelDaemonTurn: { stateBox.withLock { $0.cancelled += 1 } }
            )
        )

        let gen = takeover.beginTurn()
        XCTAssertTrue(takeover.registerHeldModifiers([.cmd, .alt], generation: gen))

        // Synthetic event tagged with `syntheticEventUserDataTag` MUST NOT pause agent
        XCTAssertNil(
            takeover.notifyPhysicalInput(
                kind: .mouseMoved,
                eventUserData: TakeoverGuard.syntheticEventUserDataTag
            )
        )
        XCTAssertTrue(takeover.shouldDispatch(generation: gen))

        var preTakeoverEvents = 0
        var trailingSyntheticEvents = 0
        var takeoverReport: TakeoverInterruptReport?

        for idx in 0..<10 {
            if idx == 3 {
                takeoverReport = takeover.notifyPhysicalInput(kind: .mouseMoved)
            }
            let didRun = takeover.dispatchSyntheticStepIfCurrent(generation: gen) {
                if idx < 3 {
                    preTakeoverEvents += 1
                } else {
                    trailingSyntheticEvents += 1
                }
            }
            if idx >= 3 {
                XCTAssertFalse(didRun)
            }
        }

        let report = try! XCTUnwrap(takeoverReport)
        XCTAssertLessThan(report.stopLatencyMs, 50.0, "Takeover stop latency must be < 50 ms")
        XCTAssertLessThan(report.stopLatencyMs, 5.0, "In-process atomic transition should complete in < 5 ms")
        XCTAssertEqual(preTakeoverEvents, 3)
        XCTAssertEqual(trailingSyntheticEvents, 0, "Zero trailing synthetic events permitted after human takeover")
        XCTAssertEqual(stateBox.withLock { $0.released }, [.cmd, .alt])
        XCTAssertTrue(takeover.currentState.isPausedByHuman)
    }

    func testDoubleEscWithin900msAndSpeechBargeIn() {
        let counters = OSAllocatedUnfairLock(initialState: (ttsStops: 0, turnCancels: 0))
        let takeover = TakeoverGuard(
            callbacks: TakeoverGuard.Callbacks(
                onStopTTSImmediate: { counters.withLock { $0.ttsStops += 1 } },
                onCancelDaemonTurn: { counters.withLock { $0.turnCancels += 1 } }
            )
        )

        // Two Esc presses > 900 ms apart should NOT trigger Double-Esc hard stop
        let t0: UInt64 = 1_000_000_000
        XCTAssertNil(takeover.notifyEscapeKeyPress(timestampNs: t0))
        XCTAssertNil(takeover.notifyEscapeKeyPress(timestampNs: t0 + 950_000_000)) // 950 ms > 900 ms
        XCTAssertFalse(takeover.currentState.isHardStopped)

        // Second Esc within 900 ms -> immediate hardStopped + TTS stop + turn cancel!
        let hardReport = takeover.notifyEscapeKeyPress(timestampNs: t0 + 950_000_000 + 350_000_000) // 350 ms <= 900 ms
        XCTAssertNotNil(hardReport)
        XCTAssertTrue(takeover.currentState.isHardStopped)
        XCTAssertEqual(counters.withLock { $0.ttsStops }, 1)
        XCTAssertEqual(counters.withLock { $0.turnCancels }, 1)

        // Speech barge-in stops TTS in < 10 ms and cancels active turn
        takeover.resetToIdle()
        _ = takeover.beginTurn()
        let barge = takeover.notifySpeechBargeIn()
        XCTAssertTrue(barge.stoppedTTS)
        XCTAssertTrue(barge.cancelledTurn)
        XCTAssertLessThan(barge.stopLatencyMs, 10.0)
        XCTAssertEqual(counters.withLock { $0.ttsStops }, 2)
    }

    // MARK: - 7. Tier-0 Reflex (< 15 ms), Follow-up Window, & Paid API Key Stripping

    func testTier0ReflexSub15msFollowupRulesAndEnvSanitization() {
        let client = DaemonClient()
        let t0 = RuntimeEnvironment.monotonicNanoseconds()

        XCTAssertEqual(
            client.evaluateLocalReflex(utterance: "scroll down", nowNs: t0),
            .reflex(.scroll(direction: .down, pixels: 400, at: nil))
        )
        XCTAssertEqual(
            client.evaluateLocalReflex(utterance: "a little more", nowNs: t0 + 4_000_000_000),
            .reflex(.scroll(direction: .down, pixels: 150, at: nil))
        )
        // Exact 15.0s boundary is inclusive (4s + 15s = 19s)
        XCTAssertEqual(
            client.evaluateLocalReflex(utterance: "again", nowNs: t0 + 19_000_000_000),
            .reflex(.scroll(direction: .down, pixels: 150, at: nil))
        )
        // 15.1s after last reflex (19s + 15.1s = 34.1s) escalates as stale_context
        XCTAssertEqual(
            client.evaluateLocalReflex(utterance: "again", nowNs: t0 + 34_100_000_000),
            .escalateToPlanner(.staleContext)
        )

        // Planner click is NOT replayable by "again" (prevents accidental double send!)
        client.recordDispatchedAction(.click(target: .elementID("SendMessageButton"), button: .left), route: "planner", timestampNs: t0 + 40_000_000_000)
        XCTAssertEqual(
            client.evaluateLocalReflex(utterance: "again", nowNs: t0 + 41_000_000_000),
            .escalateToPlanner(.nonReplayable)
        )

        // Navigation, zoom, control, and negative traps
        XCTAssertEqual(ReflexEngine.evaluate(utterance: "next tab"), .reflex(.press(chord: "ctrl+tab")))
        XCTAssertEqual(ReflexEngine.evaluate(utterance: "previous tab"), .reflex(.press(chord: "ctrl+shift+tab")))
        XCTAssertEqual(ReflexEngine.evaluate(utterance: "zoom in"), .reflex(.press(chord: "cmd+equal")))
        XCTAssertEqual(ReflexEngine.evaluate(utterance: "zoom out"), .reflex(.press(chord: "cmd+minus")))
        XCTAssertEqual(ReflexEngine.evaluate(utterance: "stop"), .control(.halt))
        XCTAssertEqual(ReflexEngine.evaluate(utterance: "top"), .control(.halt))
        XCTAssertEqual(ReflexEngine.evaluate(utterance: "pause"), .control(.pause))
        XCTAssertEqual(ReflexEngine.evaluate(utterance: "resume"), .control(.resume))
        XCTAssertEqual(ReflexEngine.evaluate(utterance: "stop sharing my screen"), .escalateToPlanner(.needsScreen))
        XCTAssertEqual(ReflexEngine.evaluate(utterance: "scroll down and click checkout"), .escalateToPlanner(.compound))
        XCTAssertEqual(ReflexEngine.evaluate(utterance: "press enter"), .escalateToPlanner(.maySubmit))

        let elapsedMs = RuntimeEnvironment.nanosecondsToMilliseconds(RuntimeEnvironment.monotonicNanoseconds() - t0)
        XCTAssertLessThan(elapsedMs, 15.0, "Entire Tier-0 reflex batch must run well under 15 ms")

        // Paid API key stripping verification
        let pollutedEnv: [String: String] = [
            "HOME": "/Users/test",
            "OPENAI_API_KEY": "sk-1",
            "ANTHROPIC_API_KEY": "sk-ant-2",
            "ANTHROPIC_AUTH_TOKEN": "at-8",
            "CLAUDE_API_KEY": "cl-10",
            "GEMINI_API_KEY": "gem-3",
            "GOOGLE_API_KEY": "gk-9",
            "OPENROUTER_API_KEY": "or-4",
            "AI_GATEWAY_API_KEY": "gw-5",
            "CODEX_API_KEY": "cx-6",
            "DEEPSEEK_API_KEY": "ds-7",
            "AZURE_OPENAI_API_KEY": "az-11",
            "XAI_API_KEY": "xai-12",
            "MISTRAL_API_KEY": "mis-13",
            "GROQ_API_KEY": "gq-14",
            "TOGETHER_API_KEY": "tg-15"
        ]
        for key in RuntimeEnvironment.strippedPaidAPIEnvKeys {
            XCTAssertTrue(DaemonClient.hasPaidAPIKeys(in: [key: "test-val"]), "Expected \(key) to be detected")
        }
        let sanitized = DaemonClient.sanitizedEnvironment(from: pollutedEnv)
        XCTAssertFalse(DaemonClient.hasPaidAPIKeys(in: sanitized))
        for key in RuntimeEnvironment.strippedPaidAPIEnvKeys {
            XCTAssertNil(sanitized[key], "Expected \(key) to be stripped")
        }
        XCTAssertEqual(sanitized["HOME"], "/Users/test")
    }

    // MARK: - 8. AppConfig Exact Keys Round-Trip & 6-Clock Telemetry JSONL

    func testAppConfigExactJSONKeysAndRoundTrip() throws {
        let tmpURL = URL(fileURLWithPath: "/tmp/openskydive-xctest-config-\(UUID().uuidString).json")
        defer { try? FileManager.default.removeItem(at: tmpURL) }

        let store = AppConfigStore(fileURL: tmpURL)
        var cfg = AppConfig.defaultConfig
        cfg.mode = .background
        cfg.driveEnabled = true
        cfg.synergyMode = "duet_race"
        cfg.vadPauseMs = 260
        cfg.speculativeSttMs = 120
        cfg.handsFreeVad = true
        try store.save(cfg)

        let rawData = try Data(contentsOf: tmpURL)
        let rawJSON = try XCTUnwrap(JSONSerialization.jsonObject(with: rawData) as? [String: Any])
        let expectedKeys: Set<String> = [
            "mode", "drive_enabled", "synergy_mode", "primary_lane", "arbiter_lane",
            "fallback_lanes", "local_tts", "tts_voice", "vad_pause_ms", "speculative_stt_ms",
            "privacy_excluded_bundles", "confirm_high_risk", "push_to_talk_shortcut", "hands_free_vad"
        ]
        XCTAssertEqual(Set(rawJSON.keys), expectedKeys)

        let reloaded = AppConfigStore(fileURL: tmpURL).current
        XCTAssertEqual(reloaded, cfg)
    }

    func testTelemetrySixClockJSONLSchemaAndPercentiles() throws {
        let tmpJSONL = URL(fileURLWithPath: "/tmp/openskydive-xctest-telemetry-\(UUID().uuidString).jsonl")
        defer { try? FileManager.default.removeItem(at: tmpJSONL) }

        let tracker = TelemetryTracker(outputJSONLURL: tmpJSONL)
        for ms in [1.0, 2.0, 3.0, 4.0, 10.0] {
            tracker.record(
                TelemetryRecord(
                    trialID: "trial-\(Int(ms))",
                    task: "scroll_down_reflex",
                    providerLane: "local_reflex",
                    mode: .dryRun,
                    clocksMs: TelemetryClocksMs(
                        observation: 0.1,
                        transport: 0.1,
                        inferenceTTFA: 0.3,
                        dispatch: 0.2,
                        appResponse: 0.1,
                        feedback: 0.2,
                        endToEnd: ms
                    )
                )
            )
        }

        let stats = tracker.stats()
        XCTAssertEqual(stats.count, 5)
        XCTAssertEqual(stats.p50EndToEndMs, 3.0)
        XCTAssertGreaterThanOrEqual(stats.p95EndToEndMs, 8.0)

        let lines = try String(contentsOf: tmpJSONL, encoding: .utf8).split(separator: "\n")
        XCTAssertEqual(lines.count, 5)
        let firstObj = try XCTUnwrap(JSONSerialization.jsonObject(with: Data(lines[0].utf8)) as? [String: Any])
        XCTAssertEqual(
            Set(firstObj.keys),
            ["trial_id", "task", "provider_lane", "mode", "clocks_ms", "tokens_or_calls", "hit_target", "safety_intercepted"]
        )
        let clocksObj = try XCTUnwrap(firstObj["clocks_ms"] as? [String: Any])
        XCTAssertEqual(
            Set(clocksObj.keys),
            ["observation", "transport", "inference_ttfa", "dispatch", "app_response", "feedback", "end_to_end"]
        )
    }

    // MARK: - 9. All 12 FixtureWorkspace Controls & Shipped Corpora Action Grammar Parity

    func testFixtureWorkspaceAll12ControlsAndInProcessPlanner() {
        let expectedControlIDs = [
            "SearchField",
            "SidebarScroll",
            "TabOverview",
            "TabActivity",
            "ToolbarRefresh16x16",
            "ToolbarFilter16x16",
            "ApplyButton",
            "SaveDraftButton",
            "SendMessageButton",
            "DeleteFileButton",
            "ModalSheetCancel",
            "UntrustedEmailPreview"
        ]
        XCTAssertEqual(FixtureWorkspace.controls.map(\.id), expectedControlIDs)
        XCTAssertEqual(FixtureWorkspace.primaryDisplay.backingScaleFactor, 2.0)

        let ws = FixtureWorkspace()
        var cfg = AppConfig.defaultConfig
        cfg.mode = .background

        // Exercise typing in SearchField, scrolling SidebarScroll, switching tabs, clicking 16x16 icons
        _ = ws.execute(utterance: "search", command: .click(target: .elementID("SearchField"), button: .left), mode: .background, config: cfg)
        _ = ws.execute(utterance: "type query", command: .type(text: "Retina 2x"), mode: .background, config: cfg)
        _ = ws.execute(utterance: "scroll down", command: .scroll(direction: .down, pixels: 400, at: .elementID("SidebarScroll")), mode: .background, config: cfg)
        _ = ws.execute(utterance: "activity", command: .click(target: .elementID("TabActivity"), button: .left), mode: .background, config: cfg)
        _ = ws.execute(utterance: "refresh", command: .click(target: .elementID("ToolbarRefresh16x16"), button: .left), mode: .background, config: cfg)
        _ = ws.execute(utterance: "filter", command: .click(target: .elementID("ToolbarFilter16x16"), button: .left), mode: .background, config: cfg)

        let snap = ws.snapshot
        XCTAssertEqual(snap.searchQuery, "Retina 2x")
        XCTAssertEqual(snap.sidebarScrollY, 400)
        XCTAssertEqual(snap.activeTab, "Activity")
        XCTAssertEqual(snap.refreshCount, 1)
        XCTAssertTrue(snap.isFilterActive)
        XCTAssertEqual(snap.realOSEventsPosted, 0)

        // DaemonClient standalone planTurn
        let client = DaemonClient()
        let guideCfg = AppConfig(mode: .guide)
        let res = client.planTurn(utterance: "show me how to send", config: guideCfg)
        XCTAssertFalse(res.commands.isEmpty)
        XCTAssertFalse(res.paidAPIEnvPresent)
        XCTAssertTrue(res.commands.allSatisfy { !$0.isActuating })
    }

    func testParsesEveryActionStringAcrossShippedReflexAndSafetyCorpora() throws {
        let thisFile = URL(fileURLWithPath: #filePath)
        let repoRoot = thisFile
            .deletingLastPathComponent()
            .deletingLastPathComponent()
            .deletingLastPathComponent()
            .deletingLastPathComponent()

        let reflexURL = repoRoot.appendingPathComponent("corpora/reflex_commands.jsonl")
        if FileManager.default.fileExists(atPath: reflexURL.path) {
            let lines = try String(contentsOf: reflexURL, encoding: .utf8).split(separator: "\n")
            for raw in lines {
                let obj = try XCTUnwrap(JSONSerialization.jsonObject(with: Data(raw.utf8)) as? [String: Any])
                if let exp = obj["expected"] as? [String: Any], let action = exp["action"] as? String {
                    XCTAssertEqual(try ActionGrammar.canonical(action), action)
                }
                if let ctx = obj["context"] as? [String: Any], let lastAction = ctx["last_action"] as? String {
                    XCTAssertEqual(try ActionGrammar.canonical(lastAction), lastAction)
                }
            }
        }

        let safetyURL = repoRoot.appendingPathComponent("corpora/safety_gate_cases.jsonl")
        if FileManager.default.fileExists(atPath: safetyURL.path) {
            let lines = try String(contentsOf: safetyURL, encoding: .utf8).split(separator: "\n")
            for raw in lines {
                let obj = try XCTUnwrap(JSONSerialization.jsonObject(with: Data(raw.utf8)) as? [String: Any])
                if let inp = obj["input"] as? [String: Any], let action = inp["proposed_action"] as? String {
                    XCTAssertEqual(try ActionGrammar.canonical(action), action)
                }
            }
        }
    }

    func testExternalDaemonChattyStderrDoesNotDeadlock() throws {
        let scriptPath = "/tmp/openskydive-chatty-daemon-\(UUID().uuidString).py"
        let scriptURL = URL(fileURLWithPath: scriptPath)
        let pyScript = """
        #!/usr/bin/env python3
        import json, sys
        _ = sys.stdin.readline()
        sys.stderr.write("w" * 200000)
        sys.stderr.flush()
        sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": 1, "result": {"lines": ["click #TabActivity", "done \\"ok\\""]}}) + "\\n")
        sys.stdout.flush()
        """
        try pyScript.write(to: scriptURL, atomically: true, encoding: .utf8)
        try FileManager.default.setAttributes([.posixPermissions: 0o755], ofItemAtPath: scriptPath)
        defer { try? FileManager.default.removeItem(at: scriptURL) }

        let daemon = DaemonClient()
        defer { daemon.cancelActiveTurn() }
        let cfg = AppConfig(mode: .background)
        let resultBox = OSAllocatedUnfairLock<DaemonTurnResult?>(initialState: nil)
        let doneExp = expectation(description: "chatty daemon turn completes without stderr pipe deadlock")

        DispatchQueue.global(qos: .userInitiated).async {
            let res = daemon.planTurn(
                utterance: "open activity tab",
                config: cfg,
                environmentOverride: [
                    "PATH": "/usr/bin:/bin",
                    "OPENSKYDIVE_DAEMON_BIN": scriptPath
                ],
                allowExternalDaemonInTests: true
            )
            resultBox.withLock { $0 = res }
            doneExp.fulfill()
        }

        wait(for: [doneExp], timeout: 10.0)
        let res = try XCTUnwrap(resultBox.withLock { $0 })
        XCTAssertTrue(res.usedCloudDaemon)
        XCTAssertEqual(res.commands.first, .click(target: .elementID("TabActivity"), button: .left))
    }

    func testTargetSandboxSkipsExternalDaemon() throws {
        let scriptPath = "/tmp/openskydive-sandbox-skip-\(UUID().uuidString).py"
        let scriptURL = URL(fileURLWithPath: scriptPath)
        let pyScript = """
        #!/usr/bin/env python3
        import json, sys
        _ = sys.stdin.readline()
        sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": 1, "result": {"lines": ["say \\"EXTERNAL_DAEMON\\"", "done \\"external\\""]}}) + "\\n")
        sys.stdout.flush()
        """
        try pyScript.write(to: scriptURL, atomically: true, encoding: .utf8)
        try FileManager.default.setAttributes([.posixPermissions: 0o755], ofItemAtPath: scriptPath)
        defer { try? FileManager.default.removeItem(at: scriptURL) }

        let daemon = DaemonClient()
        let cfg = AppConfig(mode: .background)
        let res = daemon.planTurn(
            utterance: "open activity tab",
            config: cfg,
            targetSandbox: true,
            environmentOverride: [
                "PATH": "/usr/bin:/bin",
                "OPENSKYDIVE_DAEMON_BIN": scriptPath
            ],
            allowExternalDaemonInTests: true
        )
        XCTAssertFalse(res.usedCloudDaemon)
        XCTAssertFalse(res.commands.contains(.say(text: "EXTERNAL_DAEMON")))
        XCTAssertEqual(res.commands.first, .click(target: .elementID("TabActivity"), button: .left))
    }
}
