import XCTest
@testable import AccessKeyboardCore

final class SpaceBarCursorDragTests: XCTestCase {
    func testSmallMovementStaysATap() {
        var drag = SpaceBarCursorDrag()
        let keyHeight: CGFloat = 52
        XCTAssertEqual(drag.consume(deltaX: SpaceBarCursorDrag.movementThreshold - 1, keyHeight: keyHeight), 0)
        XCTAssertFalse(drag.claimed)
    }

    func testAWobbleThatReturnsDoesNotClaim() {
        var drag = SpaceBarCursorDrag()
        _ = drag.consume(deltaX: 20, keyHeight: 52)
        _ = drag.consume(deltaX: -20, keyHeight: 52)
        XCTAssertFalse(drag.claimed, "a wobble that returns must not claim the touch")
    }

    func testCrossingTheThresholdClaimsWithoutJumping() {
        var drag = SpaceBarCursorDrag()
        let keyHeight: CGFloat = 82
        XCTAssertEqual(drag.consume(deltaX: SpaceBarCursorDrag.movementThreshold, keyHeight: keyHeight), 0)
        XCTAssertTrue(drag.claimed, "the arming distance itself must not leap the cursor")
    }

    func testAFlickPastTheThresholdMovesOnlyTheOverflow() {
        let keyHeight: CGFloat = 80
        let step = CursorMovement.characterStep(keyHeight: keyHeight)
        var drag = SpaceBarCursorDrag()
        XCTAssertEqual(
            drag.consume(deltaX: SpaceBarCursorDrag.movementThreshold + step, keyHeight: keyHeight),
            1
        )
        var back = SpaceBarCursorDrag()
        XCTAssertEqual(
            back.consume(deltaX: -(SpaceBarCursorDrag.movementThreshold + step * 2), keyHeight: keyHeight),
            -2
        )
    }

    func testDragUsesTheTwoFingerCharacterStep() {
        let keyHeight: CGFloat = 82
        let step = CursorMovement.characterStep(keyHeight: keyHeight)
        var remainder = CGPoint.zero
        let scrub = CursorMovement.consume(
            remainder: &remainder,
            translation: CGPoint(x: step, y: 0),
            keyHeight: keyHeight
        )
        XCTAssertEqual(scrub.horizontal, 1)
        XCTAssertEqual(scrub.vertical, 0)

        var drag = SpaceBarCursorDrag()
        _ = drag.consume(deltaX: SpaceBarCursorDrag.movementThreshold, keyHeight: keyHeight)
        XCTAssertEqual(drag.consume(deltaX: step, keyHeight: keyHeight), 1)
        XCTAssertEqual(drag.consume(deltaX: -step * 2, keyHeight: keyHeight), -2)
        XCTAssertEqual(drag.consume(deltaX: step / 2, keyHeight: keyHeight), 0)
        XCTAssertEqual(drag.consume(deltaX: step / 2, keyHeight: keyHeight), 1)
    }

    func testVerticalScrubStillMovesByLines() {
        let keyHeight: CGFloat = 76
        let line = CursorMovement.lineStep(keyHeight: keyHeight)
        var remainder = CGPoint.zero
        let moved = CursorMovement.consume(
            remainder: &remainder,
            translation: CGPoint(x: 0, y: -line),
            keyHeight: keyHeight
        )
        XCTAssertEqual(moved.horizontal, 0)
        XCTAssertEqual(moved.vertical, -1)
    }

    func testResetLetsTheNextTouchStartAsATap() {
        var drag = SpaceBarCursorDrag()
        _ = drag.consume(deltaX: SpaceBarCursorDrag.movementThreshold, keyHeight: 52)
        XCTAssertTrue(drag.claimed)
        drag.reset()
        XCTAssertFalse(drag.claimed)
        XCTAssertEqual(drag.consume(deltaX: 4, keyHeight: 52), 0)
        XCTAssertFalse(drag.claimed)
    }

    func testEveryLetterLayoutHasOneSpaceKey() {
        for letterLayout in [LetterLayout.qwerty, .abc, .frequency] {
            for layoutClass in [LayoutClass.compact, .iPad, .iPadPro] {
                for mode in [KeyboardMode.alphabetic, .numeric, .symbols] {
                    let board = LayoutFactory.layout(
                        mode: mode,
                        shift: .off,
                        layoutClass: layoutClass,
                        needsInputModeSwitchKey: true,
                        returnKeyType: .default,
                        letterLayout: letterLayout
                    )
                    let spaces = board.rows.flatMap(\.keys).filter { $0.action == .space }
                    XCTAssertEqual(
                        spaces.count,
                        1,
                        "one space key so the drag can find it: \(letterLayout) \(layoutClass) \(mode)"
                    )
                    XCTAssertEqual(spaces[0].style, .space)
                }
            }
        }
    }
}
