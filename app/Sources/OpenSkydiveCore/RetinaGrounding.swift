import CoreGraphics
import Foundation

public enum ElementCoordinateSpace: String, Sendable, Equatable, Codable {
    case cgGlobalPoints = "cg_global_pt"
    case cocoaGlobalPoints = "cocoa_global_pt"
}

public struct DisplayGeometry: Sendable, Equatable, Codable, Identifiable {
    public var id: String
    public var name: String?
    public var originPt: CGPoint
    public var sizePt: CGSize
    public var backingScaleFactor: Double
    public var isPrimary: Bool

    public init(
        id: String,
        name: String? = nil,
        originPt: CGPoint,
        sizePt: CGSize,
        backingScaleFactor: Double = 2.0,
        isPrimary: Bool
    ) {
        self.id = id
        self.name = name
        self.originPt = originPt
        self.sizePt = sizePt
        self.backingScaleFactor = backingScaleFactor
        self.isPrimary = isPrimary
    }

    public var framePt: CGRect {
        CGRect(origin: originPt, size: sizePt)
    }

    public var pixelWidth: Int {
        Int((Double(sizePt.width) * backingScaleFactor).rounded())
    }

    public var pixelHeight: Int {
        Int((Double(sizePt.height) * backingScaleFactor).rounded())
    }
}

public struct CaptureGeometry: Sendable, Equatable, Codable {
    public var displayID: String
    public var backingPixelSize: CGSize
    public var modelImageSize: CGSize

    public init(displayID: String, backingPixelSize: CGSize, modelImageSize: CGSize) {
        self.displayID = displayID
        self.backingPixelSize = backingPixelSize
        self.modelImageSize = modelImageSize
    }
}

public struct GroundableElement: Sendable, Equatable, Codable, Identifiable {
    public var id: String
    public var hasAX: Bool
    public var role: String
    public var label: String?
    public var frame: CGRect
    public var zIndex: Int
    public var isEnabled: Bool
    public var isBlocker: Bool

    public init(
        id: String,
        hasAX: Bool = true,
        role: String,
        label: String? = nil,
        frame: CGRect,
        zIndex: Int = 0,
        isEnabled: Bool = true,
        isBlocker: Bool = false
    ) {
        self.id = id
        self.hasAX = hasAX
        self.role = role
        self.label = label
        self.frame = frame
        self.zIndex = zIndex
        self.isEnabled = isEnabled
        self.isBlocker = isBlocker
    }
}

public struct SetOfMarksAnnotation: Sendable, Equatable, Codable {
    public var mark: Int
    public var bboxImagePx: CGRect
    public var elementID: String?

    public init(mark: Int, bboxImagePx: CGRect, elementID: String? = nil) {
        self.mark = mark
        self.bboxImagePx = bboxImagePx
        self.elementID = elementID
    }
}

public enum ModelGroundingOutput: Sendable, Equatable {
    case imagePixel(x: Double, y: Double)
    case somMark(Int)
    case axID(String)
    case label(text: String, role: String?)
}

public enum GroundingOutcomeKind: String, Sendable, Equatable, Codable {
    case target
    case occluded
    case notVisible = "not_visible"
    case notFound = "not_found"
}

public struct GroundingResolution: Sendable, Equatable {
    public let outcome: GroundingOutcomeKind
    public let canonicalCommand: String?
    public let command: ActionCommand?
    public let targetID: String?
    public let pointLogicalPt: CGPoint?

    public init(
        outcome: GroundingOutcomeKind,
        canonicalCommand: String? = nil,
        command: ActionCommand? = nil,
        targetID: String? = nil,
        pointLogicalPt: CGPoint? = nil
    ) {
        self.outcome = outcome
        self.canonicalCommand = canonicalCommand
        self.command = command
        self.targetID = targetID
        self.pointLogicalPt = pointLogicalPt
    }
}

/// Multi-display Retina (`backingScaleFactor`), capture downscale ratio, negative origin,
/// Cocoa bottom-left -> CG top-left coordinate converter, and Set-of-Marks (`#id`) grounder.
public enum RetinaGrounding {
    private static let epsilon: Double = 1e-6

    /// Converts an AppKit/Cocoa global frame (origin bottom-left of primary screen)
    /// into CoreGraphics/Quartz global top-left logical points (`y_cg = primary_height - (y + h)`).
    public static func cocoaRectToCGRect(_ cocoaRect: CGRect, primaryDisplayHeightPt: Double) -> CGRect {
        let yCG = primaryDisplayHeightPt - (Double(cocoaRect.origin.y) + Double(cocoaRect.size.height))
        return CGRect(
            x: cocoaRect.origin.x,
            y: CGFloat(yCG),
            width: cocoaRect.size.width,
            height: cocoaRect.size.height
        )
    }

    /// Converts a CG global top-left logical rect back into AppKit/Cocoa global bottom-left points.
    public static func cgRectToCocoaRect(_ cgRect: CGRect, primaryDisplayHeightPt: Double) -> CGRect {
        let yCocoa = primaryDisplayHeightPt - (Double(cgRect.origin.y) + Double(cgRect.size.height))
        return CGRect(
            x: cgRect.origin.x,
            y: CGFloat(yCocoa),
            width: cgRect.size.width,
            height: cgRect.size.height
        )
    }

    /// Converts a CG global top-left logical point into an AppKit/Cocoa global bottom-left point.
    public static func cgPointToCocoaPoint(_ cgPoint: CGPoint, primaryDisplayHeightPt: Double) -> CGPoint {
        CGPoint(x: cgPoint.x, y: CGFloat(primaryDisplayHeightPt - Double(cgPoint.y)))
    }

    /// Converts model image pixel coordinates -> backing pixels -> display-local logical points -> CG global logical points.
    public static func imagePixelToCGGlobalPoint(
        imageX: Double,
        imageY: Double,
        capture: CaptureGeometry,
        displays: [DisplayGeometry]
    ) -> CGPoint? {
        guard let display = displays.first(where: { $0.id == capture.displayID }),
              capture.modelImageSize.width > 0,
              capture.modelImageSize.height > 0,
              display.backingScaleFactor > 0 else {
            return nil
        }
        let downscaleX = Double(capture.backingPixelSize.width) / Double(capture.modelImageSize.width)
        let downscaleY = Double(capture.backingPixelSize.height) / Double(capture.modelImageSize.height)
        let backingX = imageX * downscaleX
        let backingY = imageY * downscaleY
        let globalX = Double(display.originPt.x) + (backingX / display.backingScaleFactor)
        let globalY = Double(display.originPt.y) + (backingY / display.backingScaleFactor)
        return CGPoint(x: globalX, y: globalY)
    }

    /// Half-open rectangle containment (`x <= px < x + w`, `y <= py < y + h` with floating-point tolerance).
    public static func halfOpenContains(point: CGPoint, rect: CGRect) -> Bool {
        let px = Double(point.x)
        let py = Double(point.y)
        let rx = Double(rect.origin.x)
        let ry = Double(rect.origin.y)
        let rw = Double(rect.size.width)
        let rh = Double(rect.size.height)
        return (rx - epsilon) <= px && px < (rx + rw - epsilon)
            && (ry - epsilon) <= py && py < (ry + rh - epsilon)
    }

    public static func isOnAnyDisplay(point: CGPoint, displays: [DisplayGeometry]) -> Bool {
        displays.contains { halfOpenContains(point: point, rect: $0.framePt) }
    }

    public static func normalizeElementFrames(
        elements: [GroundableElement],
        elementSpace: ElementCoordinateSpace,
        displays: [DisplayGeometry]
    ) -> [String: CGRect] {
        let primaryHeight = Double(displays.first(where: \.isPrimary)?.sizePt.height ?? displays.first?.sizePt.height ?? 900)
        var out: [String: CGRect] = [:]
        out.reserveCapacity(elements.count)
        for el in elements {
            switch elementSpace {
            case .cgGlobalPoints:
                out[el.id] = el.frame
            case .cocoaGlobalPoints:
                out[el.id] = cocoaRectToCGRect(el.frame, primaryDisplayHeightPt: primaryHeight)
            }
        }
        return out
    }

    public static func hitTestTopmost(
        point: CGPoint,
        elements: [GroundableElement],
        cgFrames: [String: CGRect]
    ) -> GroundableElement? {
        var best: GroundableElement?
        for el in elements {
            guard let frame = cgFrames[el.id], halfOpenContains(point: point, rect: frame) else {
                continue
            }
            if let currentBest = best {
                if el.zIndex > currentBest.zIndex {
                    best = el
                }
            } else {
                best = el
            }
        }
        return best
    }

    /// Full reference grounder matching `corpora/validate_corpora.py` (`ax_id`, `som_mark`, `image_px`, `label`).
    public static func resolve(
        modelOutput: ModelGroundingOutput,
        actionVerb: String = "click",
        displays: [DisplayGeometry],
        elementSpace: ElementCoordinateSpace = .cgGlobalPoints,
        elements: [GroundableElement],
        capture: CaptureGeometry? = nil,
        somMarks: [SetOfMarksAnnotation] = []
    ) -> GroundingResolution {
        let cgFrames = normalizeElementFrames(elements: elements, elementSpace: elementSpace, displays: displays)
        let elementsByID = Dictionary(uniqueKeysWithValues: elements.map { ($0.id, $0) })

        func makeCommand(target: ActionTarget) -> ActionCommand {
            if actionVerb == "point" {
                return .point(target: target, label: nil)
            }
            return .click(target: target, button: .left)
        }

        func round1(_ v: Double) -> Double {
            (v * 10.0).rounded() / 10.0
        }

        func resolveElement(_ element: GroundableElement) -> GroundingResolution {
            guard let rect = cgFrames[element.id] else {
                return GroundingResolution(outcome: .notFound)
            }
            let center = CGPoint(x: rect.midX, y: rect.midY)
            guard isOnAnyDisplay(point: center, displays: displays) else {
                return GroundingResolution(outcome: .notVisible)
            }
            if let top = hitTestTopmost(point: center, elements: elements, cgFrames: cgFrames),
               top.id != element.id {
                return GroundingResolution(outcome: .occluded)
            }
            let roundedPt = CGPoint(x: round1(Double(center.x)), y: round1(Double(center.y)))
            let target: ActionTarget = element.hasAX
                ? .elementID(element.id)
                : .point(x: Double(center.x), y: Double(center.y))
            let cmd = makeCommand(target: target)
            return GroundingResolution(
                outcome: .target,
                canonicalCommand: cmd.canonicalString,
                command: cmd,
                targetID: element.id,
                pointLogicalPt: roundedPt
            )
        }

        func resolvePoint(_ pt: CGPoint) -> GroundingResolution {
            guard isOnAnyDisplay(point: pt, displays: displays) else {
                return GroundingResolution(outcome: .notVisible)
            }
            guard let top = hitTestTopmost(point: pt, elements: elements, cgFrames: cgFrames) else {
                let cmd = makeCommand(target: .point(x: Double(pt.x), y: Double(pt.y)))
                return GroundingResolution(
                    outcome: .target,
                    canonicalCommand: cmd.canonicalString,
                    command: cmd,
                    targetID: nil,
                    pointLogicalPt: CGPoint(x: round1(Double(pt.x)), y: round1(Double(pt.y)))
                )
            }
            if top.isBlocker {
                return GroundingResolution(outcome: .occluded)
            }
            if top.hasAX && top.isEnabled {
                let rect = cgFrames[top.id] ?? top.frame
                let center = CGPoint(x: rect.midX, y: rect.midY)
                let cmd = makeCommand(target: .elementID(top.id))
                return GroundingResolution(
                    outcome: .target,
                    canonicalCommand: cmd.canonicalString,
                    command: cmd,
                    targetID: top.id,
                    pointLogicalPt: CGPoint(x: round1(Double(center.x)), y: round1(Double(center.y)))
                )
            }
            if !top.isEnabled {
                return GroundingResolution(outcome: .notFound)
            }
            let cmd = makeCommand(target: .point(x: Double(pt.x), y: Double(pt.y)))
            return GroundingResolution(
                outcome: .target,
                canonicalCommand: cmd.canonicalString,
                command: cmd,
                targetID: top.id,
                pointLogicalPt: CGPoint(x: round1(Double(pt.x)), y: round1(Double(pt.y)))
            )
        }

        switch modelOutput {
        case .axID(let id):
            let cleanID = id.hasPrefix("#") ? String(id.dropFirst()) : id
            guard let el = elementsByID[cleanID], el.hasAX else {
                return GroundingResolution(outcome: .notFound)
            }
            return resolveElement(el)

        case .label(let wantedText, let wantedRole):
            let folded = wantedText.lowercased()
            let candidates = elements.filter { el in
                guard el.isEnabled, !el.isBlocker else { return false }
                guard (el.label ?? "").lowercased() == folded else { return false }
                if let wantedRole, el.role != wantedRole { return false }
                return true
            }
            var visible: [(GroundableElement, GroundingResolution)] = []
            var sawOffDisplay = false
            for el in candidates {
                let res = resolveElement(el)
                if res.outcome == .target {
                    visible.append((el, res))
                } else if res.outcome == .notVisible {
                    sawOffDisplay = true
                }
            }
            guard !visible.isEmpty else {
                return GroundingResolution(outcome: sawOffDisplay ? .notVisible : .notFound)
            }
            visible.sort { $0.0.zIndex > $1.0.zIndex }
            if visible.count > 1 && visible[0].0.zIndex == visible[1].0.zIndex {
                return GroundingResolution(outcome: .notFound)
            }
            return visible[0].1

        case .somMark(let markID):
            guard let mark = somMarks.first(where: { $0.mark == markID }) else {
                return GroundingResolution(outcome: .notFound)
            }
            if let linkedID = mark.elementID, let el = elementsByID[linkedID] {
                return resolveElement(el)
            }
            guard let capture,
                  let pt = imagePixelToCGGlobalPoint(
                      imageX: Double(mark.bboxImagePx.midX),
                      imageY: Double(mark.bboxImagePx.midY),
                      capture: capture,
                      displays: displays
                  ) else {
                return GroundingResolution(outcome: .notFound)
            }
            return resolvePoint(pt)

        case .imagePixel(let ix, let iy):
            guard let capture,
                  let pt = imagePixelToCGGlobalPoint(
                      imageX: ix,
                      imageY: iy,
                      capture: capture,
                      displays: displays
                  ) else {
                return GroundingResolution(outcome: .notFound)
            }
            return resolvePoint(pt)
        }
    }
}
