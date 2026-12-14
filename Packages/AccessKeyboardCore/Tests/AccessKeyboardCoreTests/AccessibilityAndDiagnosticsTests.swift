import XCTest
@testable import AccessKeyboardCore

final class AccessibilityAndDiagnosticsTests: XCTestCase {
    func testVoiceOverActivateInsertsTheLetterAndOffersAccents() {
        let button = makeButton(spec: .letter("a"))
        var released: String?
        button.onRelease = { spec in
            if case .character(let text) = spec.action {
                released = text
            }
        }
        XCTAssertTrue(button.accessibilityActivate())
        XCTAssertEqual(released, "a")
        XCTAssertEqual(button.accessibilityLabel, "a")
        let names = button.accessibilityCustomActions?.map(\.name) ?? []
        XCTAssertTrue(names.contains("à"), "accents should be VoiceOver actions, got \(names)")
    }

    func testVoiceOverActivateDeletesOnce() {
        let button = makeButton(spec: KeySpec(action: .backspace, display: .symbol("delete.left"), style: .modifier))
        var presses = 0
        var releases = 0
        button.onPress = { _ in presses += 1 }
        button.onRelease = { _ in releases += 1 }
        XCTAssertTrue(button.accessibilityActivate())
        XCTAssertEqual(presses, 1)
        XCTAssertEqual(releases, 0)
        XCTAssertEqual(button.accessibilityLabel, "Delete")
        XCTAssertNil(button.accessibilityCustomActions)
    }

    func testSwitchControlActivatesSpaceWithoutADrag() {
        let button = makeButton(spec: KeySpec(action: .space, display: .blank, style: .space))
        var releases = 0
        button.onRelease = { spec in
            XCTAssertEqual(spec.action, .space)
            releases += 1
        }
        XCTAssertFalse(button.isExclusiveTouch)
        XCTAssertEqual(button.accessibilityLabel, "Space")
        XCTAssertTrue(button.accessibilityActivate())
        XCTAssertEqual(releases, 1, "Switch Control must insert a space without a drag")
    }

    func testSpaceBarDragClaimDoesNotInsertOnRelease() {
        let button = makeButton(spec: KeySpec(action: .space, display: .text("Space"), style: .space))
        var releases = 0
        button.onRelease = { _ in releases += 1 }
        button.onFinishLongPress = { _ in releases += 1 }
        button.suppressReleaseForCursorDrag()
        button.endTracking(nil, with: nil)
        XCTAssertEqual(releases, 0, "a cursor drag must not also type a space")
        button.endTracking(nil, with: nil)
        XCTAssertEqual(releases, 1, "the next tap still types a space")
    }

    func testResidentMemoryReadsWithoutCrashing() {
        XCTAssertGreaterThanOrEqual(ResidentMemory.megabytes, -1)
        XCTAssertGreaterThan(ResidentMemory.keyboardWarningMegabytes, 0)
    }

    private func makeButton(spec: KeySpec) -> KeyButton {
        KeyButton(
            spec: spec,
            appearance: .system(for: .light),
            metrics: LayoutMetrics.metrics(for: .compact, bounds: CGSize(width: 390, height: 300), safeBottom: 0),
            shift: .off,
            isModifierHighlighted: false
        )
    }
}
