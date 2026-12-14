import Foundation

/// One shortcut from the user's iOS Text Replacements. `shortcut` is what they
/// type (`eml`); `phrase` is what a tap inserts (`ada@example.com`). The phrase
/// is stored as the user wrote it, including `@`, `.` and spaces.
public struct TextReplacement: Equatable {
    public var shortcut: String
    public var phrase: String

    public init(shortcut: String, phrase: String) {
        self.shortcut = shortcut
        self.phrase = phrase
    }
}

public enum TextReplacementLexicon {
    /// Builds shortcuts from supplementary-lexicon pairs (`userInput`,
    /// `documentText`). A pair whose two sides are the same word is a
    /// dictionary term, not a Text Replacement, and is left out. The phrase
    /// is kept verbatim apart from trimming outer whitespace.
    public static func replacements(
        from entries: [(shortcut: String, phrase: String)]
    ) -> [TextReplacement] {
        entries.compactMap { entry in
            let shortcut = entry.shortcut.trimmingCharacters(in: .whitespacesAndNewlines)
            let phrase = entry.phrase.trimmingCharacters(in: .whitespacesAndNewlines)
            guard !shortcut.isEmpty, !phrase.isEmpty else { return nil }
            guard shortcut.caseInsensitiveCompare(phrase) != .orderedSame else { return nil }
            return TextReplacement(shortcut: shortcut, phrase: phrase)
        }
    }

    /// The Text Replacement to offer for the word being typed. An exact
    /// shortcut wins. Otherwise the shortest shortcut that starts with the
    /// typed prefix, so the phrase appears while the shortcut is unfinished.
    public static func match(prefix: String, in replacements: [TextReplacement]) -> TextReplacement? {
        let typed = prefix.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !typed.isEmpty else { return nil }
        let needle = typed.lowercased()
        let hits = replacements.filter { replacement in
            let shortcut = replacement.shortcut.lowercased()
            return shortcut == needle || shortcut.hasPrefix(needle)
        }
        return hits.min { lhs, rhs in
            let leftExact = lhs.shortcut.lowercased() == needle
            let rightExact = rhs.shortcut.lowercased() == needle
            if leftExact != rightExact { return leftExact }
            if lhs.shortcut.count != rhs.shortcut.count {
                return lhs.shortcut.count < rhs.shortcut.count
            }
            return lhs.shortcut.lowercased() < rhs.shortcut.lowercased()
        }
    }

    public static func prediction(for replacement: TextReplacement) -> Prediction {
        Prediction(displayText: replacement.phrase, insertion: replacement.phrase, isVerbatim: false)
    }
}
