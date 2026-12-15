import Foundation

public enum ActionTarget: Sendable, Equatable, Codable {
    case elementID(String)
    case point(x: Double, y: Double)
    case rect(x: Double, y: Double, width: Double, height: Double)

    public var canonicalString: String {
        switch self {
        case .elementID(let id):
            return "#\(id)"
        case .point(let x, let y):
            return "\(ActionGrammar.formatNumber(x)) \(ActionGrammar.formatNumber(y))"
        case .rect(let x, let y, let width, let height):
            return [x, y, width, height].map(ActionGrammar.formatNumber).joined(separator: " ")
        }
    }
}

public enum ClickButton: String, Sendable, Equatable, Codable, CaseIterable {
    case left
    case right
    case double
}

public enum ScrollDirection: String, Sendable, Equatable, Codable, CaseIterable {
    case up
    case down
    case left
    case right

    public var opposite: ScrollDirection {
        switch self {
        case .up: return .down
        case .down: return .up
        case .left: return .right
        case .right: return .left
        }
    }
}

public indirect enum ActionCommand: Sendable, Equatable, Codable {
    case point(target: ActionTarget, label: String?)
    case highlight(target: ActionTarget, label: String?)
    case click(target: ActionTarget, button: ClickButton)
    case type(text: String)
    case press(chord: String)
    case scroll(direction: ScrollDirection, pixels: Int?, at: ActionTarget?)
    case open(appName: String)
    case wait(milliseconds: Int)
    case say(text: String)
    case confirm(reason: String, command: ActionCommand)
    case done(summary: String)

    public var verbName: String {
        switch self {
        case .point: return "point"
        case .highlight: return "highlight"
        case .click: return "click"
        case .type: return "type"
        case .press: return "press"
        case .scroll: return "scroll"
        case .open: return "open"
        case .wait: return "wait"
        case .say: return "say"
        case .confirm: return "confirm"
        case .done: return "done"
        }
    }

    public var innerCommand: ActionCommand {
        if case .confirm(_, let inner) = self {
            return inner
        }
        return self
    }

    /// True when the action (or wrapped confirm command) sends input or opens an application.
    public var isActuating: Bool {
        switch innerCommand {
        case .point, .highlight, .say, .wait, .done:
            return false
        case .click, .type, .press, .scroll, .open, .confirm:
            return true
        }
    }

    public var canonicalString: String {
        ActionGrammar.format(self)
    }
}

public enum ActionGrammarError: Error, LocalizedError, Sendable, Equatable {
    case emptyAction
    case multilineAction
    case unterminatedString
    case invalidStringEscape(String)
    case unknownVerb(String)
    case missingTarget
    case invalidElementID(String)
    case expectedNumber(String)
    case invalidRectDimensions
    case missingQuotedString(verb: String)
    case emptyAppName
    case invalidChord(String)
    case invalidScrollDirection(String)
    case invalidScrollPixels
    case invalidWaitMilliseconds
    case invalidConfirmSyntax
    case nestedConfirm
    case trailingTokens(String)

    public var errorDescription: String? {
        switch self {
        case .emptyAction: return "empty action"
        case .multilineAction: return "action must be a single line"
        case .unterminatedString: return "unterminated string"
        case .invalidStringEscape(let detail): return "bad string escape: \(detail)"
        case .unknownVerb(let verb): return "unknown verb '\(verb)'"
        case .missingTarget: return "missing target"
        case .invalidElementID(let id): return "bad element id '\(id)'"
        case .expectedNumber(let tok): return "expected number, got '\(tok)'"
        case .invalidRectDimensions: return "rect needs positive w h"
        case .missingQuotedString(let verb): return "\(verb) needs a quoted string"
        case .emptyAppName: return "open needs an app name"
        case .invalidChord(let chord): return "bad chord '\(chord)'"
        case .invalidScrollDirection(let dir): return "scroll needs up|down|left|right, got '\(dir)'"
        case .invalidScrollPixels: return "scroll px must be positive"
        case .invalidWaitMilliseconds: return "wait needs non-negative integer ms"
        case .invalidConfirmSyntax: return "confirm needs: confirm \"reason\" :: <command>"
        case .nestedConfirm: return "nested confirm is not allowed"
        case .trailingTokens(let rest): return "trailing tokens: \(rest)"
        }
    }
}

public enum ActionGrammar {
    public static let canonicalModifiers: [String] = ["cmd", "ctrl", "alt", "shift", "fn"]

    private static let modifierAliases: [String: String] = [
        "command": "cmd", "⌘": "cmd",
        "control": "ctrl", "⌃": "ctrl",
        "option": "alt", "opt": "alt", "⌥": "alt",
        "⇧": "shift"
    ]

    public static let namedKeys: Set<String> = {
        var keys: Set<String> = [
            "enter", "esc", "tab", "space", "delete", "forwarddelete",
            "up", "down", "left", "right", "home", "end",
            "pageup", "pagedown", "minus", "equal",
            "leftbracket", "rightbracket", "comma", "period",
            "slash", "backslash", "semicolon", "quote", "grave"
        ]
        for idx in 1...20 {
            keys.insert("f\(idx)")
        }
        return keys
    }()

    private static let keyAliases: [String: String] = [
        "return": "enter",
        "escape": "esc",
        "backspace": "delete",
        "del": "delete",
        "pgdn": "pagedown",
        "pgup": "pageup",
        "page_down": "pagedown",
        "page_up": "pageup",
        "-": "minus",
        "=": "equal",
        "+": "equal",
        "[": "leftbracket",
        "]": "rightbracket",
        ",": "comma",
        ".": "period",
        "/": "slash",
        "\\": "backslash",
        ";": "semicolon",
        "'": "quote",
        "`": "grave",
        "arrowup": "up",
        "arrowdown": "down",
        "arrowleft": "left",
        "arrowright": "right",
        "spacebar": "space"
    ]

    private static let supportedVerbs: Set<String> = [
        "point", "highlight", "click", "type", "press", "scroll",
        "open", "wait", "say", "confirm", "done"
    ]

    private enum Token: Equatable {
        case word(String)
        case string(String)
    }

    public static func formatNumber(_ value: Double) -> String {
        var rounded = (value * 10.0).rounded() / 10.0
        if rounded == 0 {
            rounded = 0.0
        }
        let intValue = Int(rounded)
        if Double(intValue) == rounded {
            return String(intValue)
        }
        return String(format: "%.1f", rounded)
    }

    public static func escapeJSONString(_ text: String) -> String {
        var out = "\""
        out.reserveCapacity(text.utf8.count + 2)
        for scalar in text.unicodeScalars {
            switch scalar.value {
            case 0x22: out.append("\\\"")
            case 0x5C: out.append("\\\\")
            case 0x08: out.append("\\b")
            case 0x0C: out.append("\\f")
            case 0x0A: out.append("\\n")
            case 0x0D: out.append("\\r")
            case 0x09: out.append("\\t")
            case 0x00..<0x20:
                out.append(String(format: "\\u%04x", scalar.value))
            default:
                out.unicodeScalars.append(scalar)
            }
        }
        out.append("\"")
        return out
    }

    public static func normalizeChord(_ rawChord: String) throws -> String {
        let trimmed = rawChord.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        guard !trimmed.isEmpty else {
            throw ActionGrammarError.invalidChord(rawChord)
        }

        var parts = trimmed.split(separator: "+", omittingEmptySubsequences: false).map(String.init)
        if trimmed.hasSuffix("++"), parts.count >= 2 {
            parts.removeLast(2)
            parts.append("+")
        }
        if parts.isEmpty || parts.contains(where: { $0.isEmpty }) {
            throw ActionGrammarError.invalidChord(rawChord)
        }

        let rawMods = Array(parts.dropLast())
        let rawKey = parts[parts.count - 1]

        var normalizedMods: [String] = []
        var seenMods: Set<String> = []
        for mod in rawMods {
            let canonicalMod = modifierAliases[mod] ?? mod
            guard canonicalModifiers.contains(canonicalMod) else {
                throw ActionGrammarError.invalidChord(rawChord)
            }
            guard seenMods.insert(canonicalMod).inserted else {
                throw ActionGrammarError.invalidChord(rawChord)
            }
            normalizedMods.append(canonicalMod)
        }

        let canonicalKey = keyAliases[rawKey] ?? rawKey
        let isSingleAlphaNum: Bool = {
            guard canonicalKey.count == 1, let scalar = canonicalKey.unicodeScalars.first else { return false }
            return (scalar.value >= 0x61 && scalar.value <= 0x7A) || (scalar.value >= 0x30 && scalar.value <= 0x39)
        }()
        guard namedKeys.contains(canonicalKey) || isSingleAlphaNum else {
            throw ActionGrammarError.invalidChord(rawChord)
        }

        normalizedMods.sort {
            (canonicalModifiers.firstIndex(of: $0) ?? 0) < (canonicalModifiers.firstIndex(of: $1) ?? 0)
        }
        return (normalizedMods + [canonicalKey]).joined(separator: "+")
    }

    public static func parse(_ line: String) throws -> ActionCommand {
        if line.unicodeScalars.contains("\n") || line.unicodeScalars.contains("\r") {
            throw ActionGrammarError.multilineAction
        }
        let trimmedStart = line.drop(while: { $0 == " " || $0 == "\t" })
        guard !trimmedStart.isEmpty, !line.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else {
            throw ActionGrammarError.emptyAction
        }

        if trimmedStart.hasPrefix("confirm") {
            let afterConfirm = trimmedStart.dropFirst("confirm".count)
            if afterConfirm.isEmpty || afterConfirm.first == " " || afterConfirm.first == "\t" {
                return try parseConfirm(String(trimmedStart))
            }
        }

        let tokens = try tokenize(line)
        guard let first = tokens.first, case .word(let verb) = first else {
            throw ActionGrammarError.unknownVerb("")
        }
        guard supportedVerbs.contains(verb) else {
            throw ActionGrammarError.unknownVerb(verb)
        }

        let rest = Array(tokens.dropFirst())
        var idx = 0
        let command: ActionCommand

        switch verb {
        case "point":
            let (target, nextIdx) = try parseTarget(rest, start: 0, allowRect: false)
            idx = nextIdx
            var label: String?
            if idx < rest.count, case .string(let s) = rest[idx] {
                label = s
                idx += 1
            }
            command = .point(target: target, label: label)

        case "highlight":
            let (target, nextIdx) = try parseTarget(rest, start: 0, allowRect: true)
            idx = nextIdx
            var label: String?
            if idx < rest.count, case .string(let s) = rest[idx] {
                label = s
                idx += 1
            }
            command = .highlight(target: target, label: label)

        case "click":
            let (target, nextIdx) = try parseTarget(rest, start: 0, allowRect: false)
            idx = nextIdx
            var button: ClickButton = .left
            if idx < rest.count, case .word(let word) = rest[idx], let btn = ClickButton(rawValue: word) {
                button = btn
                idx += 1
            }
            command = .click(target: target, button: button)

        case "type":
            guard idx < rest.count, case .string(let text) = rest[idx] else {
                throw ActionGrammarError.missingQuotedString(verb: verb)
            }
            idx += 1
            command = .type(text: text)

        case "open":
            guard idx < rest.count, case .string(let appName) = rest[idx] else {
                throw ActionGrammarError.missingQuotedString(verb: verb)
            }
            guard !appName.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else {
                throw ActionGrammarError.emptyAppName
            }
            idx += 1
            command = .open(appName: appName)

        case "say":
            guard idx < rest.count, case .string(let text) = rest[idx] else {
                throw ActionGrammarError.missingQuotedString(verb: verb)
            }
            idx += 1
            command = .say(text: text)

        case "done":
            guard idx < rest.count, case .string(let summary) = rest[idx] else {
                throw ActionGrammarError.missingQuotedString(verb: verb)
            }
            idx += 1
            command = .done(summary: summary)

        case "press":
            guard idx < rest.count, case .word(let rawChord) = rest[idx] else {
                throw ActionGrammarError.invalidChord("")
            }
            let normalized = try normalizeChord(rawChord)
            idx += 1
            command = .press(chord: normalized)

        case "scroll":
            guard idx < rest.count, case .word(let dirWord) = rest[idx] else {
                throw ActionGrammarError.invalidScrollDirection("")
            }
            guard let direction = ScrollDirection(rawValue: dirWord) else {
                throw ActionGrammarError.invalidScrollDirection(dirWord)
            }
            idx += 1
            var pixels: Int?
            if idx < rest.count, case .word(let pxWord) = rest[idx], isUnsignedDigits(pxWord) {
                guard let px = Int(pxWord), px > 0 else {
                    throw ActionGrammarError.invalidScrollPixels
                }
                pixels = px
                idx += 1
            }
            var atTarget: ActionTarget?
            if idx < rest.count, rest[idx] == .word("at") {
                let (target, nextIdx) = try parseTarget(rest, start: idx + 1, allowRect: false)
                atTarget = target
                idx = nextIdx
            }
            command = .scroll(direction: direction, pixels: pixels, at: atTarget)

        case "wait":
            guard idx < rest.count, case .word(let msWord) = rest[idx], isUnsignedDigits(msWord), let ms = Int(msWord) else {
                throw ActionGrammarError.invalidWaitMilliseconds
            }
            idx += 1
            command = .wait(milliseconds: ms)

        default:
            throw ActionGrammarError.unknownVerb(verb)
        }

        if idx != rest.count {
            throw ActionGrammarError.trailingTokens("\(rest[idx...])")
        }
        return command
    }

    public static func format(_ command: ActionCommand) -> String {
        switch command {
        case .confirm(let reason, let inner):
            return "confirm \(escapeJSONString(reason)) :: \(format(inner))"
        case .point(let target, let label):
            if let label {
                return "point \(target.canonicalString) \(escapeJSONString(label))"
            }
            return "point \(target.canonicalString)"
        case .highlight(let target, let label):
            if let label {
                return "highlight \(target.canonicalString) \(escapeJSONString(label))"
            }
            return "highlight \(target.canonicalString)"
        case .click(let target, let button):
            if button == .left {
                return "click \(target.canonicalString)"
            }
            return "click \(target.canonicalString) \(button.rawValue)"
        case .type(let text):
            return "type \(escapeJSONString(text))"
        case .open(let appName):
            return "open \(escapeJSONString(appName))"
        case .say(let text):
            return "say \(escapeJSONString(text))"
        case .done(let summary):
            return "done \(escapeJSONString(summary))"
        case .press(let chord):
            let normalized = (try? normalizeChord(chord)) ?? chord
            return "press \(normalized)"
        case .scroll(let direction, let pixels, let atTarget):
            var parts = ["scroll \(direction.rawValue)"]
            if let pixels {
                parts.append("\(pixels)")
            }
            if let atTarget {
                parts.append("at \(atTarget.canonicalString)")
            }
            return parts.joined(separator: " ")
        case .wait(let milliseconds):
            return "wait \(milliseconds)"
        }
    }

    public static func canonical(_ line: String) throws -> String {
        try format(parse(line))
    }

    public static func canonicalOrNil(_ line: String) -> String? {
        try? canonical(line)
    }

    // MARK: - Internal Tokenization & Helpers

    private static func parseConfirm(_ line: String) throws -> ActionCommand {
        let chars = Array(line)
        var i = "confirm".count
        while i < chars.count && (chars[i] == " " || chars[i] == "\t") {
            i += 1
        }
        guard i < chars.count, chars[i] == "\"" else {
            throw ActionGrammarError.invalidConfirmSyntax
        }
        let (reason, afterQuote) = try decodeQuotedString(chars, start: i)
        i = afterQuote
        while i < chars.count && (chars[i] == " " || chars[i] == "\t") {
            i += 1
        }
        guard i + 1 < chars.count, chars[i] == ":", chars[i + 1] == ":" else {
            throw ActionGrammarError.invalidConfirmSyntax
        }
        i += 2
        while i < chars.count && (chars[i] == " " || chars[i] == "\t") {
            i += 1
        }
        guard i < chars.count else {
            throw ActionGrammarError.invalidConfirmSyntax
        }
        let innerRaw = String(chars[i...])
        let inner = try parse(innerRaw)
        if case .confirm = inner {
            throw ActionGrammarError.nestedConfirm
        }
        return .confirm(reason: reason, command: inner)
    }

    private static func tokenize(_ line: String) throws -> [Token] {
        var tokens: [Token] = []
        let chars = Array(line)
        var i = 0
        let n = chars.count

        while i < n {
            let c = chars[i]
            if c == " " || c == "\t" {
                i += 1
                continue
            }
            if c == "\"" {
                let (decoded, nextIdx) = try decodeQuotedString(chars, start: i)
                tokens.append(.string(decoded))
                i = nextIdx
                continue
            }
            var j = i
            while j < n && chars[j] != " " && chars[j] != "\t" && chars[j] != "\"" {
                j += 1
            }
            tokens.append(.word(String(chars[i..<j])))
            i = j
        }
        return tokens
    }

    private static func decodeQuotedString(_ chars: [Character], start: Int) throws -> (String, Int) {
        var j = start + 1
        let n = chars.count
        while j < n {
            if chars[j] == "\\" {
                j += 2
                continue
            }
            if chars[j] == "\"" {
                break
            }
            j += 1
        }
        guard j < n else {
            throw ActionGrammarError.unterminatedString
        }
        let rawLiteral = String(chars[start...j])
        do {
            let decoded = try JSONDecoder().decode(String.self, from: Data(rawLiteral.utf8))
            return (decoded, j + 1)
        } catch {
            throw ActionGrammarError.invalidStringEscape(error.localizedDescription)
        }
    }

    private static func parseTarget(
        _ tokens: [Token],
        start: Int,
        allowRect: Bool
    ) throws -> (ActionTarget, Int) {
        guard start < tokens.count else {
            throw ActionGrammarError.missingTarget
        }
        if case .word(let val) = tokens[start], val.hasPrefix("#") {
            guard isValidElementID(val) else {
                throw ActionGrammarError.invalidElementID(val)
            }
            return (.elementID(String(val.dropFirst())), start + 1)
        }
        guard start + 1 < tokens.count else {
            throw ActionGrammarError.missingTarget
        }
        let x = try parseNumberToken(tokens[start])
        let y = try parseNumberToken(tokens[start + 1])

        if allowRect,
           start + 3 < tokens.count,
           case .word(let wStr) = tokens[start + 2], isValidNumberLiteral(wStr),
           case .word(let hStr) = tokens[start + 3], isValidNumberLiteral(hStr) {
            let w = try parseNumberToken(tokens[start + 2])
            let h = try parseNumberToken(tokens[start + 3])
            guard w > 0, h > 0 else {
                throw ActionGrammarError.invalidRectDimensions
            }
            return (.rect(x: x, y: y, width: w, height: h), start + 4)
        }
        return (.point(x: x, y: y), start + 2)
    }

    private static func parseNumberToken(_ token: Token) throws -> Double {
        guard case .word(let text) = token, isValidNumberLiteral(text), let val = Double(text) else {
            switch token {
            case .word(let text): throw ActionGrammarError.expectedNumber(text)
            case .string(let text): throw ActionGrammarError.expectedNumber(text)
            }
        }
        return val
    }

    private static func isValidElementID(_ raw: String) -> Bool {
        guard raw.count >= 2, raw.first == "#" else { return false }
        for scalar in raw.dropFirst().unicodeScalars {
            let v = scalar.value
            let isUpper = v >= 0x41 && v <= 0x5A
            let isLower = v >= 0x61 && v <= 0x7A
            let isDigit = v >= 0x30 && v <= 0x39
            let isPunct = v == 0x5F || v == 0x2E || v == 0x3A || v == 0x2D // _ . : -
            if !(isUpper || isLower || isDigit || isPunct) {
                return false
            }
        }
        return true
    }

    private static func isValidNumberLiteral(_ raw: String) -> Bool {
        guard !raw.isEmpty else { return false }
        var scalars = raw.unicodeScalars[...]
        if scalars.first == "-" {
            scalars = scalars.dropFirst()
        }
        guard !scalars.isEmpty else { return false }

        var sawDigitsBeforeDot = false
        while let first = scalars.first, first.value >= 0x30 && first.value <= 0x39 {
            sawDigitsBeforeDot = true
            scalars = scalars.dropFirst()
        }
        guard sawDigitsBeforeDot else { return false }
        if scalars.isEmpty { return true }
        guard scalars.first == "." else { return false }
        scalars = scalars.dropFirst()
        guard !scalars.isEmpty else { return false }
        for scalar in scalars {
            if scalar.value < 0x30 || scalar.value > 0x39 {
                return false
            }
        }
        return true
    }

    private static func isUnsignedDigits(_ raw: String) -> Bool {
        guard !raw.isEmpty else { return false }
        return raw.unicodeScalars.allSatisfy { $0.value >= 0x30 && $0.value <= 0x39 }
    }
}

/// Incremental `\n`-delimited streaming buffer so line 1 dispatches immediately while line 2 streams.
public struct ActionStreamBuffer: Sendable {
    private var partialLine: String = ""

    public init() {}

    public var pendingFragment: String {
        partialLine
    }

    public mutating func reset() {
        partialLine.removeAll(keepingCapacity: false)
    }

    public mutating func feed(_ chunk: String) -> [Result<ActionCommand, ActionGrammarError>] {
        guard !chunk.isEmpty else { return [] }
        partialLine.append(chunk)
        var results: [Result<ActionCommand, ActionGrammarError>] = []

        while let nlScalarIndex = partialLine.unicodeScalars.firstIndex(of: "\n") {
            var line = String(partialLine.unicodeScalars[..<nlScalarIndex])
            let afterNewline = partialLine.unicodeScalars.index(after: nlScalarIndex)
            partialLine = String(partialLine.unicodeScalars[afterNewline...])
            if line.unicodeScalars.last == "\r" {
                line = String(line.unicodeScalars.dropLast())
            }
            let trimmed = line.trimmingCharacters(in: .whitespaces)
            if trimmed.isEmpty || trimmed.hasPrefix("```") {
                continue
            }
            do {
                results.append(.success(try ActionGrammar.parse(line)))
            } catch let grammarError as ActionGrammarError {
                results.append(.failure(grammarError))
            } catch {
                results.append(.failure(.unknownVerb(line)))
            }
        }
        return results
    }

    public mutating func flushRemaining() -> Result<ActionCommand, ActionGrammarError>? {
        defer { partialLine.removeAll(keepingCapacity: false) }
        var line = partialLine
        if line.unicodeScalars.last == "\r" {
            line = String(line.unicodeScalars.dropLast())
        }
        let trimmed = line.trimmingCharacters(in: .whitespaces)
        guard !trimmed.isEmpty, !trimmed.hasPrefix("```") else {
            return nil
        }
        do {
            return .success(try ActionGrammar.parse(line))
        } catch let grammarError as ActionGrammarError {
            return .failure(grammarError)
        } catch {
            return .failure(.unknownVerb(line))
        }
    }
}
