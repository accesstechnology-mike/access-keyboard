import CoreGraphics

/// Shared distance-to-cursor math for the two-finger scrub and the space-bar drag.
/// Both call `KeyboardEngine.moveCursor`, so a point of travel moves the caret by
/// the same number of characters either way.
enum CursorMovement {
    static func characterStep(keyHeight: CGFloat) -> CGFloat {
        max(1, (keyHeight / 8).rounded())
    }

    static func lineStep(keyHeight: CGFloat) -> CGFloat {
        max(1, (keyHeight / 4).rounded())
    }

    /// Folds a pan translation into leftover sub-character distance and returns
    /// how many characters and lines the cursor should move. A missing key
    /// height keeps the leftover so the movement applies once the board is measured.
    static func consume(
        remainder: inout CGPoint,
        translation: CGPoint,
        keyHeight: CGFloat?
    ) -> (horizontal: Int, vertical: Int) {
        remainder.x += translation.x
        remainder.y += translation.y
        guard let keyHeight, keyHeight > 0 else { return (0, 0) }
        let characterStep = characterStep(keyHeight: keyHeight)
        let lineStep = lineStep(keyHeight: keyHeight)
        let horizontal = Int((remainder.x / characterStep).rounded(.towardZero))
        let vertical = Int((remainder.y / lineStep).rounded(.towardZero))
        if horizontal != 0 {
            remainder.x -= CGFloat(horizontal) * characterStep
        }
        if vertical != 0 {
            remainder.y -= CGFloat(vertical) * lineStep
        }
        return (horizontal, vertical)
    }
}

/// One-finger drag along the space bar. The finger must travel
/// `movementThreshold` points before the cursor moves, so a shaky tap still
/// inserts a space. After that, horizontal travel uses `CursorMovement`.
struct SpaceBarCursorDrag {
    /// Points of horizontal travel before the drag claims the touch. Large
    /// enough that a wobble during a tap does not move the cursor, small
    /// enough that an intentional slide starts quickly.
    static let movementThreshold: CGFloat = 28

    private(set) var claimed = false
    private var arming: CGFloat = 0
    private var remainder = CGPoint.zero

    mutating func reset() {
        claimed = false
        arming = 0
        remainder = .zero
    }

    /// `deltaX` is the horizontal movement since the last sample, in points.
    /// Vertical movement is not part of this gesture: the space bar moves the
    /// cursor left and right only. Returns the character offset to pass to
    /// `KeyboardEngine.moveCursor`, or zero while the drag is still a tap.
    mutating func consume(deltaX: CGFloat, keyHeight: CGFloat?) -> Int {
        if !claimed {
            arming += deltaX
            guard abs(arming) >= Self.movementThreshold else { return 0 }
            claimed = true
            let direction: CGFloat = arming < 0 ? -1 : 1
            let overflow = arming - (Self.movementThreshold * direction)
            arming = 0
            remainder = .zero
            guard overflow != 0 else { return 0 }
            let (horizontal, _) = CursorMovement.consume(
                remainder: &remainder,
                translation: CGPoint(x: overflow, y: 0),
                keyHeight: keyHeight
            )
            return horizontal
        }
        let (horizontal, _) = CursorMovement.consume(
            remainder: &remainder,
            translation: CGPoint(x: deltaX, y: 0),
            keyHeight: keyHeight
        )
        return horizontal
    }
}
