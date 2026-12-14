import XCTest
@testable import AccessKeyboardCore

final class TextReplacementLexiconTests: XCTestCase {
    func testDropsEmptyAndIdenticalEntries() {
        let replacements = TextReplacementLexicon.replacements(from: [
            (shortcut: "eml", phrase: "ada@example.com"),
            (shortcut: "  ", phrase: "kept"),
            (shortcut: "same", phrase: "same"),
            (shortcut: "Same", phrase: "same"),
            (shortcut: "omw", phrase: " On my way ")
        ])
        XCTAssertEqual(replacements.map(\.shortcut), ["eml", "omw"])
        XCTAssertEqual(replacements.map(\.phrase), ["ada@example.com", "On my way"])
    }

    func testExactShortcutBeatsAPrefixAndShowsThePhrase() {
        let replacements = [
            TextReplacement(shortcut: "em", phrase: "short"),
            TextReplacement(shortcut: "eml", phrase: "ada@example.com"),
            TextReplacement(shortcut: "email", phrase: "longer@example.com")
        ]
        XCTAssertEqual(
            TextReplacementLexicon.match(prefix: "eml", in: replacements)?.phrase,
            "ada@example.com"
        )
        XCTAssertEqual(
            TextReplacementLexicon.match(prefix: "EML", in: replacements)?.phrase,
            "ada@example.com"
        )
        XCTAssertEqual(
            TextReplacementLexicon.match(prefix: "em", in: replacements)?.phrase,
            "short"
        )
        XCTAssertEqual(
            TextReplacementLexicon.match(prefix: "e", in: replacements)?.shortcut,
            "em"
        )
        XCTAssertNil(TextReplacementLexicon.match(prefix: "", in: replacements))
        XCTAssertNil(TextReplacementLexicon.match(prefix: "emlx", in: replacements))
    }
}

@MainActor
final class TextReplacementEngineTests: XCTestCase {
    func testMatchingShortcutIsTheFirstPrediction() {
        let engine = makeEngine(text: "Say eml")
        engine.setTextReplacements([
            TextReplacement(shortcut: "eml", phrase: "ada@example.com"),
            TextReplacement(shortcut: "omw", phrase: "On my way")
        ])
        let predictions = engine.predictions()
        XCTAssertEqual(predictions.first?.displayText, "ada@example.com")
        XCTAssertEqual(predictions.first?.insertion, "ada@example.com")
        XCTAssertLessThanOrEqual(predictions.count, PredictionProvider.maxSuggestions)
        XCTAssertEqual(engine.fixStatus, .idle)
    }

    func testTappingInsertsThePhraseWithAtDotAndSpaces() {
        let email = makeEngine(text: "Say eml")
        email.setTextReplacements([
            TextReplacement(shortcut: "eml", phrase: "ada@example.com")
        ])
        guard let prediction = email.predictions().first else {
            return XCTFail("expected the email expansion")
        }
        email.applyPrediction(prediction)
        XCTAssertEqual(email.documentText, "Say ada@example.com ")
        XCTAssertEqual(email.fixStatus, .idle)

        let phrase = makeEngine(text: "omw")
        phrase.setTextReplacements([
            TextReplacement(shortcut: "omw", phrase: "On my way")
        ])
        guard let expansion = phrase.predictions().first else {
            return XCTFail("expected the phrase expansion")
        }
        phrase.applyPrediction(expansion)
        XCTAssertEqual(phrase.documentText, "On my way ")
    }

    func testSettingOffHidesTheExpansion() {
        let engine = makeEngine(text: "eml")
        engine.textReplacementsEnabled = false
        engine.setTextReplacements([
            TextReplacement(shortcut: "eml", phrase: "ada@example.com")
        ])
        XCTAssertNotEqual(engine.predictions().first?.insertion, "ada@example.com")
    }

    func testUnfinishedShortcutStillOffersThePhrase() {
        let engine = makeEngine(text: "em")
        engine.setTextReplacements([
            TextReplacement(shortcut: "eml", phrase: "ada@example.com")
        ])
        XCTAssertEqual(engine.predictions().first?.insertion, "ada@example.com")
    }

    private func makeEngine(text: String) -> TextReplacementHarness {
        TextReplacementHarness(text: text)
    }
}

@MainActor
private final class TextReplacementHarness {
    let engine: KeyboardEngine
    let document: FakeDocument

    init(text: String) {
        document = FakeDocument(text: text)
        engine = KeyboardEngine(memory: PredictionMemory(table: [:]))
        engine.entitleForTests()
        engine.document = document
        engine.traits.autocapitalizationType = .none
    }

    var documentText: String { document.text }

    func setTextReplacements(_ replacements: [TextReplacement]) {
        engine.setTextReplacements(replacements)
    }

    var textReplacementsEnabled: Bool {
        get { engine.textReplacementsEnabled }
        set { engine.textReplacementsEnabled = newValue }
    }

    func predictions() -> [Prediction] {
        engine.predictions()
    }

    func applyPrediction(_ prediction: Prediction) {
        engine.applyPrediction(prediction)
    }

    var fixStatus: FixStatus { engine.fixStatus }
}
