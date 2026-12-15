import AppKit
@preconcurrency import ApplicationServices
import AVFoundation
import CoreGraphics
import Foundation
import OpenSkydiveCore
import os
@preconcurrency import ScreenCaptureKit
@preconcurrency import Speech

public enum PassivePermissionState: String, Sendable, Equatable, Codable {
    case granted
    case denied
    case notDetermined = "not_determined"
    case fixtureSimulated = "fixture_simulated"

    public var badgeLabel: String {
        switch self {
        case .granted: return "Granted"
        case .denied: return "Not Granted"
        case .notDetermined: return "Not Requested"
        case .fixtureSimulated: return "Sandbox Mode (0 TCC)"
        }
    }

    public var isGranted: Bool {
        self == .granted
    }
}

public enum SystemPrivacyPane: String, Sendable {
    case screenRecording = "Privacy_ScreenCapture"
    case accessibility = "Privacy_Accessibility"
    case microphone = "Privacy_Microphone"
    case speechRecognition = "Privacy_SpeechRecognition"

    public var settingsURL: URL? {
        URL(string: "x-apple.systempreferences:com.apple.preference.security?\(rawValue)")
    }
}

public struct PassivePermissionsSnapshot: Sendable, Equatable {
    public var screenRecording: PassivePermissionState
    public var accessibility: PassivePermissionState
    public var microphone: PassivePermissionState
    public var speechRecognition: PassivePermissionState

    public init(
        screenRecording: PassivePermissionState,
        accessibility: PassivePermissionState,
        microphone: PassivePermissionState,
        speechRecognition: PassivePermissionState
    ) {
        self.screenRecording = screenRecording
        self.accessibility = accessibility
        self.microphone = microphone
        self.speechRecognition = speechRecognition
    }

    public static let fixtureDefault = PassivePermissionsSnapshot(
        screenRecording: .fixtureSimulated,
        accessibility: .fixtureSimulated,
        microphone: .fixtureSimulated,
        speechRecognition: .fixtureSimulated
    )
}

/// Passive-only permission status inspector.
/// Never triggers an OS prompt during startup or tests; grant requests execute ONLY on explicit human button clicks.
public enum PassivePermissionsController {
    public static func checkPassively() -> PassivePermissionsSnapshot {
        guard !ProcessInfo.isFixtureOrSelfTestMode else {
            return .fixtureDefault
        }

        let screenGranted = CGPreflightScreenCaptureAccess()
        let axGranted = AXIsProcessTrusted()

        let micState: PassivePermissionState
        switch AVCaptureDevice.authorizationStatus(for: .audio) {
        case .authorized:
            micState = .granted
        case .denied, .restricted:
            micState = .denied
        case .notDetermined:
            micState = .notDetermined
        @unknown default:
            micState = .notDetermined
        }

        let speechState: PassivePermissionState
        switch SFSpeechRecognizer.authorizationStatus() {
        case .authorized:
            speechState = .granted
        case .denied, .restricted:
            speechState = .denied
        case .notDetermined:
            speechState = .notDetermined
        @unknown default:
            speechState = .notDetermined
        }

        return PassivePermissionsSnapshot(
            screenRecording: screenGranted ? .granted : .notDetermined,
            accessibility: axGranted ? .granted : .notDetermined,
            microphone: micState,
            speechRecognition: speechState
        )
    }

    /// Invoked ONLY when a human explicitly clicks "Grant Screen Recording" in Onboarding.
    @MainActor
    public static func requestScreenRecordingOnExplicitUserClick() {
        guard !ProcessInfo.isFixtureOrSelfTestMode else { return }
        if !CGPreflightScreenCaptureAccess() {
            _ = CGRequestScreenCaptureAccess()
        }
        openSystemSettings(pane: .screenRecording)
    }

    /// Invoked ONLY when a human explicitly clicks "Grant Accessibility" in Onboarding.
    @MainActor
    public static func requestAccessibilityOnExplicitUserClick() {
        guard !ProcessInfo.isFixtureOrSelfTestMode else { return }
        let promptKey = "AXTrustedCheckOptionPrompt" as CFString
        let options = [promptKey: kCFBooleanTrue as Any] as CFDictionary
        _ = AXIsProcessTrustedWithOptions(options)
        openSystemSettings(pane: .accessibility)
    }

    /// Invoked ONLY when a human explicitly clicks "Grant Microphone & Speech" in Onboarding.
    @MainActor
    public static func requestMicrophoneAndSpeechOnExplicitUserClick(
        onComplete: @escaping @MainActor @Sendable () -> Void
    ) {
        guard !ProcessInfo.isFixtureOrSelfTestMode else { return }
        AVCaptureDevice.requestAccess(for: .audio) { _ in
            SFSpeechRecognizer.requestAuthorization { _ in
                Task { @MainActor in
                    onComplete()
                }
            }
        }
    }

    @MainActor
    public static func openSystemSettings(pane: SystemPrivacyPane) {
        guard !ProcessInfo.isFixtureOrSelfTestMode else { return }
        if let url = pane.settingsURL {
            NSWorkspace.shared.open(url)
        }
    }
}

// MARK: - Live ScreenCaptureKit Capturer + 64-bit Perceptual dHash

public struct CapturedFrameSnapshot: Sendable {
    public let image: CGImage
    public let displayGeometry: DisplayGeometry
    public let captureGeometry: CaptureGeometry
    public let dHash: UInt64
}

public final class LiveScreenCaptureController: Sendable {
    public init() {}

    public func capturePrimaryDisplay(privacyFilter: PrivacyFilter) async -> CapturedFrameSnapshot? {
        guard !ProcessInfo.isFixtureOrSelfTestMode else { return nil }
        guard CGPreflightScreenCaptureAccess() else { return nil }

        do {
            let shareable = try await SCShareableContent.excludingDesktopWindows(false, onScreenWindowsOnly: true)
            guard let scDisplay = shareable.displays.first else { return nil }

            let excludedWindows = shareable.windows.filter { win in
                let bundleID = win.owningApplication?.bundleIdentifier
                return privacyFilter.isBundleExcluded(bundleID)
            }

            let filter = SCContentFilter(display: scDisplay, excludingWindows: excludedWindows)
            let scale: Double = await MainActor.run {
                Double(NSScreen.main?.backingScaleFactor ?? 2.0)
            }
            let backingW = Int(Double(scDisplay.width) * scale)
            let backingH = Int(Double(scDisplay.height) * scale)
            // Downscale large Retina captures by 2x for fast multimodal IPC transport
            let targetW = max(640, scDisplay.width)
            let targetH = max(400, scDisplay.height)

            let config = SCStreamConfiguration()
            config.width = targetW
            config.height = targetH
            config.showsCursor = false

            let cgImage = try await SCScreenshotManager.captureImage(contentFilter: filter, configuration: config)
            let hash = Self.computeDifferenceHash64(image: cgImage)
            let displayGeom = DisplayGeometry(
                id: "\(scDisplay.displayID)",
                name: "Primary Display",
                originPt: CGPoint(x: scDisplay.frame.origin.x, y: scDisplay.frame.origin.y),
                sizePt: CGSize(width: scDisplay.width, height: scDisplay.height),
                backingScaleFactor: scale,
                isPrimary: true
            )
            let captureGeom = CaptureGeometry(
                displayID: displayGeom.id,
                backingPixelSize: CGSize(width: backingW, height: backingH),
                modelImageSize: CGSize(width: cgImage.width, height: cgImage.height)
            )
            return CapturedFrameSnapshot(
                image: cgImage,
                displayGeometry: displayGeom,
                captureGeometry: captureGeom,
                dHash: hash
            )
        } catch {
            return nil
        }
    }

    /// Computes a 9x8 grayscale perceptual difference hash (`dHash`) for fast delta frame gating.
    public static func computeDifferenceHash64(image: CGImage) -> UInt64 {
        let width = 9
        let height = 8
        var pixels = [UInt8](repeating: 0, count: width * height)
        let colorSpace = CGColorSpaceCreateDeviceGray()
        guard let ctx = CGContext(
            data: &pixels,
            width: width,
            height: height,
            bitsPerComponent: 8,
            bytesPerRow: width,
            space: colorSpace,
            bitmapInfo: CGImageAlphaInfo.none.rawValue
        ) else {
            return 0
        }
        ctx.interpolationQuality = .low
        ctx.draw(image, in: CGRect(x: 0, y: 0, width: width, height: height))

        var hash: UInt64 = 0
        var bitIndex: UInt64 = 0
        for row in 0..<height {
            let rowOffset = row * width
            for col in 0..<(width - 1) {
                if pixels[rowOffset + col] > pixels[rowOffset + col + 1] {
                    hash |= (1 << bitIndex)
                }
                bitIndex += 1
            }
        }
        return hash
    }
}

// MARK: - Live AXUIElement Structural Reader & Background Cursorless Actuator

public final class LiveAccessibilityController: Sendable {
    private struct IndexedElements: @unchecked Sendable {
        var byID: [String: AXUIElement] = [:]
        var rolesByID: [String: String] = [:]
    }

    private let lock = OSAllocatedUnfairLock(initialState: IndexedElements())

    public init() {}

    /// Reads frontmost application's `AXUIElement` tree passively when Accessibility is already trusted.
    /// Never reads `AXSecureTextField` values and blocks privacy-excluded bundle IDs.
    @MainActor
    public func snapshotFrontmostApp(
        privacyFilter: PrivacyFilter,
        maxElements: Int = 64
    ) -> (bundleID: String, elements: [GroundableElement])? {
        guard !ProcessInfo.isFixtureOrSelfTestMode else { return nil }
        guard AXIsProcessTrusted() else { return nil }
        guard let frontApp = NSWorkspace.shared.frontmostApplication else { return nil }
        let bundleID = frontApp.bundleIdentifier ?? ""
        guard privacyFilter.allowsAXInspection(bundleID: bundleID) else {
            return (bundleID, [])
        }

        let appElement = AXUIElementCreateApplication(frontApp.processIdentifier)
        var collected: [GroundableElement] = []
        var axMap: [String: AXUIElement] = [:]
        var roleMap: [String: String] = [:]
        var counter = 1

        func traverse(_ element: AXUIElement, depth: Int) {
            guard depth <= 6, collected.count < maxElements else { return }

            let role = Self.copyStringAttribute(element, kAXRoleAttribute as CFString) ?? "AXUnknown"
            // Never read AXValue on AXSecureTextField!
            let title = Self.copyStringAttribute(element, kAXTitleAttribute as CFString)
                ?? Self.copyStringAttribute(element, kAXDescriptionAttribute as CFString)
            let enabled = Self.copyBoolAttribute(element, kAXEnabledAttribute as CFString) ?? true

            if let frame = Self.copyFrameAttribute(element),
               frame.width >= 8, frame.height >= 8,
               Self.isInteractiveAXRole(role) {
                let id = "ax_\(counter)"
                counter += 1
                axMap[id] = element
                roleMap[id] = role
                collected.append(
                    GroundableElement(
                        id: id,
                        hasAX: true,
                        role: role,
                        label: title,
                        frame: frame,
                        zIndex: depth,
                        isEnabled: enabled,
                        isBlocker: role == "AXSheet"
                    )
                )
            }

            var childrenRef: CFTypeRef?
            if AXUIElementCopyAttributeValue(element, kAXChildrenAttribute as CFString, &childrenRef) == .success,
               let children = childrenRef as? [AXUIElement] {
                for child in children.prefix(24) {
                    traverse(child, depth: depth + 1)
                    if collected.count >= maxElements { break }
                }
            }
        }

        traverse(appElement, depth: 1)
        lock.withLockUnchecked { s in
            s.byID = axMap
            s.rolesByID = roleMap
        }
        return (bundleID, collected)
    }

    /// Cursorless Background-mode actuation (`AXPress`, `AXFocused`, `AXValue`). Never moves the user's cursor!
    public func performBackgroundActuation(
        command: ActionCommand,
        privacyFilter: PrivacyFilter,
        frontmostBundleID: String?
    ) -> Bool {
        guard !ProcessInfo.isFixtureOrSelfTestMode else { return false }
        guard AXIsProcessTrusted() else { return false }
        guard privacyFilter.allowsActuation(bundleID: frontmostBundleID) else { return false }

        switch command {
        case .click(let target, _):
            guard case .elementID(let id) = target else { return false }
            let element = lock.withLockUnchecked { $0.byID[id] }
            guard let element else { return false }
            return AXUIElementPerformAction(element, kAXPressAction as CFString) == .success

        case .type(let text):
            let systemWide = AXUIElementCreateSystemWide()
            var focusedRef: CFTypeRef?
            guard AXUIElementCopyAttributeValue(systemWide, kAXFocusedUIElementAttribute as CFString, &focusedRef) == .success,
                  let focusedObj = focusedRef,
                  CFGetTypeID(focusedObj) == AXUIElementGetTypeID() else {
                return false
            }
            let focusedElement = unsafeDowncast(focusedObj, to: AXUIElement.self)
            let role = Self.copyStringAttribute(focusedElement, kAXRoleAttribute as CFString)
            guard !privacyFilter.isSecureField(role: role) else {
                return false
            }
            return AXUIElementSetAttributeValue(focusedElement, kAXValueAttribute as CFString, text as CFTypeRef) == .success

        default:
            return false
        }
    }

    private static func isInteractiveAXRole(_ role: String) -> Bool {
        let roles: Set<String> = [
            "AXButton", "AXTextField", "AXTextArea", "AXSecureTextField",
            "AXCheckBox", "AXRadioButton", "AXPopUpButton", "AXMenuItem",
            "AXLink", "AXTab", "AXRow", "AXScrollArea", "AXSheet"
        ]
        return roles.contains(role)
    }

    private static func copyStringAttribute(_ element: AXUIElement, _ attr: CFString) -> String? {
        var valueRef: CFTypeRef?
        guard AXUIElementCopyAttributeValue(element, attr, &valueRef) == .success else { return nil }
        return valueRef as? String
    }

    private static func copyBoolAttribute(_ element: AXUIElement, _ attr: CFString) -> Bool? {
        var valueRef: CFTypeRef?
        guard AXUIElementCopyAttributeValue(element, attr, &valueRef) == .success else { return nil }
        return valueRef as? Bool
    }

    private static func copyFrameAttribute(_ element: AXUIElement) -> CGRect? {
        var posRef: CFTypeRef?
        var sizeRef: CFTypeRef?
        guard AXUIElementCopyAttributeValue(element, kAXPositionAttribute as CFString, &posRef) == .success,
              AXUIElementCopyAttributeValue(element, kAXSizeAttribute as CFString, &sizeRef) == .success,
              let posObj = posRef,
              let sizeObj = sizeRef,
              CFGetTypeID(posObj) == AXValueGetTypeID(),
              CFGetTypeID(sizeObj) == AXValueGetTypeID() else {
            return nil
        }
        let posVal = unsafeDowncast(posObj, to: AXValue.self)
        let sizeVal = unsafeDowncast(sizeObj, to: AXValue.self)
        var pt = CGPoint.zero
        var sz = CGSize.zero
        guard AXValueGetValue(posVal, .cgPoint, &pt),
              AXValueGetValue(sizeVal, .cgSize, &sz) else {
            return nil
        }
        return CGRect(origin: pt, size: sz)
    }
}

// MARK: - Live CGEvent Drive-Mode Actuator (Tagged & TakeoverGuard-Fenced)

public final class LiveCGEventDriveActuator: Sendable {
    public init() {}

    /// Releases any held modifier keys immediately on physical human takeover or Double-Esc.
    public func releaseHeldModifiersImmediate(_ modifiers: [HeldModifierKey]) {
        guard !ProcessInfo.isFixtureOrSelfTestMode else { return }
        guard AXIsProcessTrusted() else { return }
        guard let src = CGEventSource(stateID: .hidSystemState) else { return }
        for mod in modifiers {
            if let keyCode = Self.modifierVirtualKeyCode(mod),
               let keyUp = CGEvent(keyboardEventSource: src, virtualKey: keyCode, keyDown: false) {
                keyUp.setIntegerValueField(.eventSourceUserData, value: TakeoverGuard.syntheticEventUserDataTag)
                keyUp.post(tap: .cghidEventTap)
            }
        }
    }

    public func executeDriveCommand(
        _ command: ActionCommand,
        resolvedPoint: CGPoint?,
        takeoverGuard: TakeoverGuard,
        generation: UInt64
    ) -> Bool {
        guard !ProcessInfo.isFixtureOrSelfTestMode else { return false }
        guard AXIsProcessTrusted() else { return false }
        guard takeoverGuard.shouldDispatch(generation: generation) else { return false }
        guard let src = CGEventSource(stateID: .hidSystemState) else { return false }

        switch command {
        case .click(_, let button):
            guard let pt = resolvedPoint else { return false }
            return takeoverGuard.dispatchSyntheticStepIfCurrent(generation: generation) {
                let mouseTypeDown: CGEventType = (button == .right) ? .rightMouseDown : .leftMouseDown
                let mouseTypeUp: CGEventType = (button == .right) ? .rightMouseUp : .leftMouseUp
                let cgButton: CGMouseButton = (button == .right) ? .right : .left
                let clickCount = (button == .double) ? 2 : 1

                for clickIdx in 1...clickCount {
                    if let down = CGEvent(mouseEventSource: src, mouseType: mouseTypeDown, mouseCursorPosition: pt, mouseButton: cgButton),
                       let up = CGEvent(mouseEventSource: src, mouseType: mouseTypeUp, mouseCursorPosition: pt, mouseButton: cgButton) {
                        down.setIntegerValueField(.eventSourceUserData, value: TakeoverGuard.syntheticEventUserDataTag)
                        up.setIntegerValueField(.eventSourceUserData, value: TakeoverGuard.syntheticEventUserDataTag)
                        down.setIntegerValueField(.mouseEventClickState, value: Int64(clickIdx))
                        up.setIntegerValueField(.mouseEventClickState, value: Int64(clickIdx))
                        down.post(tap: .cghidEventTap)
                        up.post(tap: .cghidEventTap)
                    }
                }
            }

        case .scroll(let dir, let pxOpt, _):
            let px = Int32(pxOpt ?? 400)
            let dy: Int32 = (dir == .up) ? px : ((dir == .down) ? -px : 0)
            let dx: Int32 = (dir == .left) ? px : ((dir == .right) ? -px : 0)
            return takeoverGuard.dispatchSyntheticStepIfCurrent(generation: generation) {
                if let pt = resolvedPoint,
                   let move = CGEvent(mouseEventSource: src, mouseType: .mouseMoved, mouseCursorPosition: pt, mouseButton: .left) {
                    move.setIntegerValueField(.eventSourceUserData, value: TakeoverGuard.syntheticEventUserDataTag)
                    move.post(tap: .cghidEventTap)
                }
                if let scrollEvt = CGEvent(
                    scrollWheelEvent2Source: src,
                    units: .pixel,
                    wheelCount: 2,
                    wheel1: dy,
                    wheel2: dx,
                    wheel3: 0
                ) {
                    scrollEvt.setIntegerValueField(.eventSourceUserData, value: TakeoverGuard.syntheticEventUserDataTag)
                    scrollEvt.post(tap: .cghidEventTap)
                }
            }

        case .press(let chord):
            let parts = chord.split(separator: "+").map(String.init)
            guard let keyName = parts.last, let keyCode = Self.virtualKeyCode(for: keyName) else {
                return false
            }
            let heldMods = parts.dropLast().compactMap(HeldModifierKey.init(rawValue:))
            var flags: CGEventFlags = []
            for mod in heldMods {
                flags.insert(Self.eventFlag(for: mod))
            }
            guard takeoverGuard.registerHeldModifiers(heldMods, generation: generation) else {
                return false
            }
            defer {
                takeoverGuard.clearHeldModifiers(heldMods, generation: generation)
            }
            return takeoverGuard.dispatchSyntheticStepIfCurrent(generation: generation) {
                if let down = CGEvent(keyboardEventSource: src, virtualKey: keyCode, keyDown: true),
                   let up = CGEvent(keyboardEventSource: src, virtualKey: keyCode, keyDown: false) {
                    down.flags = flags
                    up.flags = flags
                    down.setIntegerValueField(.eventSourceUserData, value: TakeoverGuard.syntheticEventUserDataTag)
                    up.setIntegerValueField(.eventSourceUserData, value: TakeoverGuard.syntheticEventUserDataTag)
                    down.post(tap: .cghidEventTap)
                    up.post(tap: .cghidEventTap)
                }
            }

        case .type(let text):
            for ch in text {
                let utf16Units = Array(String(ch).utf16)
                let ok = takeoverGuard.dispatchSyntheticStepIfCurrent(generation: generation) {
                    if let down = CGEvent(keyboardEventSource: src, virtualKey: 0, keyDown: true),
                       let up = CGEvent(keyboardEventSource: src, virtualKey: 0, keyDown: false) {
                        down.keyboardSetUnicodeString(stringLength: utf16Units.count, unicodeString: utf16Units)
                        up.keyboardSetUnicodeString(stringLength: utf16Units.count, unicodeString: utf16Units)
                        down.setIntegerValueField(.eventSourceUserData, value: TakeoverGuard.syntheticEventUserDataTag)
                        up.setIntegerValueField(.eventSourceUserData, value: TakeoverGuard.syntheticEventUserDataTag)
                        down.post(tap: .cghidEventTap)
                        up.post(tap: .cghidEventTap)
                    }
                }
                if !ok { return false }
            }
            return true

        case .open(let appName):
            return takeoverGuard.dispatchSyntheticStepIfCurrent(generation: generation) {
                if let appURL = NSWorkspace.shared.urlForApplication(withBundleIdentifier: appName)
                    ?? URL(fileURLWithPath: "/Applications/\(appName).app") as URL?,
                   FileManager.default.fileExists(atPath: appURL.path) {
                    NSWorkspace.shared.openApplication(at: appURL, configuration: NSWorkspace.OpenConfiguration())
                }
            }

        default:
            return false
        }
    }

    private static func modifierVirtualKeyCode(_ mod: HeldModifierKey) -> CGKeyCode? {
        switch mod {
        case .cmd: return 0x37
        case .shift: return 0x38
        case .alt: return 0x3A
        case .ctrl: return 0x3B
        case .fn: return 0x3F
        }
    }

    private static func eventFlag(for mod: HeldModifierKey) -> CGEventFlags {
        switch mod {
        case .cmd: return .maskCommand
        case .ctrl: return .maskControl
        case .alt: return .maskAlternate
        case .shift: return .maskShift
        case .fn: return .maskSecondaryFn
        }
    }

    private static func virtualKeyCode(for key: String) -> CGKeyCode? {
        let table: [String: CGKeyCode] = [
            "a": 0x00, "s": 0x01, "d": 0x02, "f": 0x03, "h": 0x04, "g": 0x05, "z": 0x06, "x": 0x07,
            "c": 0x08, "v": 0x09, "b": 0x0B, "q": 0x0C, "w": 0x0D, "e": 0x0E, "r": 0x0F, "y": 0x10,
            "t": 0x11, "1": 0x12, "2": 0x13, "3": 0x14, "4": 0x15, "6": 0x16, "5": 0x17, "equal": 0x18,
            "9": 0x19, "7": 0x1A, "minus": 0x1B, "8": 0x1C, "0": 0x1D, "rightbracket": 0x1E, "o": 0x1F,
            "u": 0x20, "leftbracket": 0x21, "i": 0x22, "p": 0x23, "enter": 0x24, "l": 0x25, "j": 0x26,
            "quote": 0x27, "k": 0x28, "semicolon": 0x29, "backslash": 0x2A, "comma": 0x2B, "slash": 0x2C,
            "n": 0x2D, "m": 0x2E, "period": 0x2F, "tab": 0x30, "space": 0x31, "grave": 0x32,
            "delete": 0x33, "esc": 0x35, "f1": 0x7A, "f2": 0x78, "f3": 0x63, "f4": 0x76, "f5": 0x60,
            "f6": 0x61, "f7": 0x62, "f8": 0x64, "f9": 0x65, "f10": 0x6D, "f11": 0x67, "f12": 0x6F,
            "home": 0x73, "pageup": 0x74, "forwarddelete": 0x75, "end": 0x77, "pagedown": 0x79,
            "left": 0x7B, "right": 0x7C, "down": 0x7D, "up": 0x7E
        ]
        return table[key]
    }
}

// MARK: - Listen-Only CGEventTap Human Takeover & Double-Esc Monitor

public final class LiveInputTapMonitor: @unchecked Sendable {
    private let takeoverGuard: TakeoverGuard
    private var eventTap: CFMachPort?
    private var runLoopSource: CFRunLoopSource?

    public init(takeoverGuard: TakeoverGuard) {
        self.takeoverGuard = takeoverGuard
    }

    @MainActor
    public func startIfPermitted() {
        guard !ProcessInfo.isFixtureOrSelfTestMode else { return }
        guard eventTap == nil else { return }
        // Only install listen-only tap when Accessibility is already trusted passively
        guard AXIsProcessTrusted() else { return }

        let mask: CGEventMask =
            (1 << CGEventType.mouseMoved.rawValue) |
            (1 << CGEventType.leftMouseDown.rawValue) |
            (1 << CGEventType.rightMouseDown.rawValue) |
            (1 << CGEventType.scrollWheel.rawValue) |
            (1 << CGEventType.keyDown.rawValue)

        let refcon = Unmanaged.passUnretained(takeoverGuard).toOpaque()

        guard let tap = CGEvent.tapCreate(
            tap: .cgSessionEventTap,
            place: .headInsertEventTap,
            options: .listenOnly,
            eventsOfInterest: mask,
            callback: { _, type, event, userInfo in
                guard let userInfo else { return Unmanaged.passUnretained(event) }
                let guardInstance = Unmanaged<TakeoverGuard>.fromOpaque(userInfo).takeUnretainedValue()
                let userData = event.getIntegerValueField(.eventSourceUserData)
                if userData == TakeoverGuard.syntheticEventUserDataTag {
                    return Unmanaged.passUnretained(event)
                }

                switch type {
                case .keyDown:
                    let keyCode = event.getIntegerValueField(.keyboardEventKeycode)
                    if keyCode == 53 { // Escape key
                        _ = guardInstance.notifyEscapeKeyPress(eventUserData: userData)
                    } else {
                        _ = guardInstance.notifyPhysicalInput(kind: .keyDown, eventUserData: userData)
                    }
                case .mouseMoved:
                    _ = guardInstance.notifyPhysicalInput(kind: .mouseMoved, eventUserData: userData)
                case .leftMouseDown, .rightMouseDown:
                    _ = guardInstance.notifyPhysicalInput(kind: .mouseDown, eventUserData: userData)
                case .scrollWheel:
                    _ = guardInstance.notifyPhysicalInput(kind: .scrollWheel, eventUserData: userData)
                default:
                    break
                }
                return Unmanaged.passUnretained(event)
            },
            userInfo: refcon
        ) else {
            return
        }

        let source = CFMachPortCreateRunLoopSource(kCFAllocatorDefault, tap, 0)
        CFRunLoopAddSource(CFRunLoopGetMain(), source, .commonModes)
        CGEvent.tapEnable(tap: tap, enable: true)
        self.eventTap = tap
        self.runLoopSource = source
    }

    @MainActor
    public func stop() {
        if let tap = eventTap {
            CGEvent.tapEnable(tap: tap, enable: false)
        }
        if let src = runLoopSource {
            CFRunLoopRemoveSource(CFRunLoopGetMain(), src, .commonModes)
        }
        eventTap = nil
        runLoopSource = nil
    }
}

// MARK: - Zero-Cost Local AVSpeechSynthesizer TTS & On-Device SFSpeechRecognizer

public final class LiveLocalSpeechController: NSObject, @unchecked Sendable {
    private let synthesizerLock = OSAllocatedUnfairLock(initialState: false)
    private var synthesizer: AVSpeechSynthesizer?
    private var audioEngine: AVAudioEngine?
    private var recognitionRequest: SFSpeechAudioBufferRecognitionRequest?
    private var recognitionTask: SFSpeechRecognitionTask?
    private var silenceWorkItem: DispatchWorkItem?

    public override init() {
        super.init()
    }

    public func speak(_ text: String, voiceName: String = "Samantha", enabled: Bool = true) {
        guard enabled, !text.isEmpty else { return }
        guard !ProcessInfo.isFixtureOrSelfTestMode else { return }

        DispatchQueue.main.async { [weak self] in
            guard let self else { return }
            if self.synthesizer == nil {
                self.synthesizer = AVSpeechSynthesizer()
            }
            if self.synthesizer?.isSpeaking == true {
                self.synthesizer?.stopSpeaking(at: .immediate)
            }
            let utterance = AVSpeechUtterance(string: text)
            if let matchedVoice = AVSpeechSynthesisVoice.speechVoices().first(where: {
                $0.name.caseInsensitiveCompare(voiceName) == .orderedSame || $0.identifier == voiceName
            }) {
                utterance.voice = matchedVoice
            } else {
                utterance.voice = AVSpeechSynthesisVoice(language: "en-US")
            }
            utterance.rate = 0.52
            self.synthesizerLock.withLock { $0 = true }
            self.synthesizer?.speak(utterance)
        }
    }

    /// Immediate `< 10 ms` barge-in / Double-Esc local TTS cutoff.
    public func stopSpeakingImmediate() {
        guard !ProcessInfo.isFixtureOrSelfTestMode else { return }
        synthesizerLock.withLock { $0 = false }
        if Thread.isMainThread {
            synthesizer?.stopSpeaking(at: .immediate)
        } else {
            DispatchQueue.main.async { [weak self] in
                self?.synthesizer?.stopSpeaking(at: .immediate)
            }
        }
    }

    public var isListening: Bool {
        audioEngine?.isRunning == true
    }

    @MainActor
    public func startOnDeviceListening(
        vadPauseMs: Int,
        enableBargeIn: Bool,
        takeoverGuard: TakeoverGuard,
        onPartialTranscript: @escaping @MainActor @Sendable (String) -> Void,
        onFinalCommit: @escaping @MainActor @Sendable (String) -> Void
    ) -> Bool {
        guard !ProcessInfo.isFixtureOrSelfTestMode else { return false }
        guard AVCaptureDevice.authorizationStatus(for: .audio) == .authorized,
              SFSpeechRecognizer.authorizationStatus() == .authorized else {
            return false
        }
        guard let recognizer = SFSpeechRecognizer(locale: Locale(identifier: "en-US")),
              recognizer.isAvailable else {
            return false
        }

        stopListening()

        let engine = AVAudioEngine()
        let request = SFSpeechAudioBufferRecognitionRequest()
        request.shouldReportPartialResults = true
        if recognizer.supportsOnDeviceRecognition {
            request.requiresOnDeviceRecognition = true
        }

        let inputNode = engine.inputNode
        let recordingFormat = inputNode.outputFormat(forBus: 0)
        inputNode.installTap(onBus: 0, bufferSize: 1024, format: recordingFormat) { [weak self] buffer, _ in
            request.append(buffer)
            if enableBargeIn, let self, self.synthesizerLock.withLock({ $0 }) {
                if Self.rmsAmplitude(buffer: buffer) > 0.04 {
                    _ = takeoverGuard.notifySpeechBargeIn()
                }
            }
        }

        do {
            engine.prepare()
            try engine.start()
        } catch {
            inputNode.removeTap(onBus: 0)
            return false
        }

        self.audioEngine = engine
        self.recognitionRequest = request

        self.recognitionTask = recognizer.recognitionTask(with: request) { [weak self] result, error in
            guard let result else {
                if error != nil {
                    Task { @MainActor [weak self] in
                        self?.stopListening()
                    }
                }
                return
            }
            let transcript = result.bestTranscription.formattedString
            Task { @MainActor [weak self] in
                guard let self else { return }
                onPartialTranscript(transcript)
                self.silenceWorkItem?.cancel()
                if result.isFinal {
                    self.stopListening()
                    onFinalCommit(transcript)
                } else {
                    let work = DispatchWorkItem { [weak self] in
                        Task { @MainActor [weak self] in
                            self?.stopListening()
                            if !transcript.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                                onFinalCommit(transcript)
                            }
                        }
                    }
                    self.silenceWorkItem = work
                    DispatchQueue.main.asyncAfter(deadline: .now() + .milliseconds(max(120, vadPauseMs)), execute: work)
                }
            }
        }
        return true
    }

    @MainActor
    public func stopListening() {
        silenceWorkItem?.cancel()
        silenceWorkItem = nil
        if let engine = audioEngine, engine.isRunning {
            engine.stop()
            engine.inputNode.removeTap(onBus: 0)
        }
        recognitionRequest?.endAudio()
        recognitionTask?.cancel()
        audioEngine = nil
        recognitionRequest = nil
        recognitionTask = nil
    }

    private static func rmsAmplitude(buffer: AVAudioPCMBuffer) -> Float {
        guard let channelData = buffer.floatChannelData?[0] else { return 0 }
        let frameLength = Int(buffer.frameLength)
        guard frameLength > 0 else { return 0 }
        var sumSquares: Float = 0
        for i in 0..<frameLength {
            let s = channelData[i]
            sumSquares += s * s
        }
        return sqrt(sumSquares / Float(frameLength))
    }
}
