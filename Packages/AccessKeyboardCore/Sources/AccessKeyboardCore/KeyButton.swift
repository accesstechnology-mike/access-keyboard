import UIKit

final class KeyButton: UIControl {
    var spec: KeySpec
    var appearance: KeyboardAppearance
    var metrics: LayoutMetrics
    var shift: ShiftState
    var isModifierHighlighted: Bool

    var onPress: ((KeySpec) -> Void)?
    var onRelease: ((KeySpec) -> Void)?
    var onLongPress: ((KeySpec) -> Void)?
    var onRepeat: ((KeySpec, KeyRepeatPhase) -> Void)?
    var onDrag: ((KeySpec, CGPoint) -> Void)?
    var onFinishLongPress: ((KeySpec) -> Void)?
    /// VoiceOver accent actions insert here. Nil for keys with no accents.
    var onAccessibilityInsert: ((String) -> Void)?

    private let label = UILabel()
    private let secondaryLabel = UILabel()
    private let symbolView = UIImageView()
    private var longPressTimer: Timer?
    private var repeatTimer: Timer?
    private var didLongPress = false
    /// Set when a space-bar cursor drag claims the touch, so releasing the
    /// finger does not also insert a space. Switch Control never sets this:
    /// it calls `accessibilityActivate`, which inserts the key directly.
    private var releaseSuppressed = false
    private var backspaceLetterRepeats = 0
    private var backspacePhase: KeyRepeatPhase = .character

    init(
        spec: KeySpec,
        appearance: KeyboardAppearance,
        metrics: LayoutMetrics,
        shift: ShiftState,
        isModifierHighlighted: Bool
    ) {
        self.spec = spec
        self.appearance = appearance
        self.metrics = metrics
        self.shift = shift
        self.isModifierHighlighted = isModifierHighlighted
        super.init(frame: .zero)
        // No key is exclusive-touch. An exclusive-touch control blocks the
        // delivery of a second concurrent touch to everything else in the
        // window, including the keyboard's two-finger cursor-scrub pan, so the
        // pan could only ever start on the space bar (the one key that was
        // already non-exclusive). Making every key non-exclusive lets the
        // whole-keyboard scrub begin from any key, matching the stock keyboard.
        // Single-finger typing is unaffected: one touch still tracks its key
        // normally, and an actual scrub cancels the key press once the pan
        // begins.
        isExclusiveTouch = false
        layer.cornerRadius = metrics.cornerRadius
        layer.shadowOffset = CGSize(width: 0, height: 1)
        layer.shadowRadius = 0
        layer.shadowOpacity = 1
        clipsToBounds = false

        label.textAlignment = .center
        label.adjustsFontSizeToFitWidth = true
        label.minimumScaleFactor = 0.6
        label.lineBreakMode = .byClipping
        label.numberOfLines = 1
        label.isUserInteractionEnabled = false

        secondaryLabel.textAlignment = .right
        secondaryLabel.isUserInteractionEnabled = false

        symbolView.contentMode = .scaleAspectFit
        symbolView.isUserInteractionEnabled = false
        symbolView.preferredSymbolConfiguration = UIImage.SymbolConfiguration(
            pointSize: metrics.symbolPointSize,
            weight: .medium
        )

        addSubview(label)
        addSubview(secondaryLabel)
        addSubview(symbolView)
        applyChrome()
        applyContent()
        configureAccessibility()
    }

    @available(*, unavailable)
    required init?(coder: NSCoder) {
        fatalError("init(coder:) has not been implemented")
    }

    /// Re-purposes an existing button for a new spec without recreating the view.
    /// Reusing buttons instead of tearing the whole board down on every keystroke
    /// avoids the allocation churn (and the mid-touch teardown of the backspace
    /// key) that destabilised long typing sessions in the memory-limited keyboard
    /// extension. In-flight repeat/long-press timers are preserved when the key's
    /// action is unchanged (e.g. a case flip), so held keys keep working.
    func update(
        spec: KeySpec,
        appearance: KeyboardAppearance,
        metrics: LayoutMetrics,
        shift: ShiftState,
        isModifierHighlighted: Bool
    ) {
        let actionChanged = spec.action != self.spec.action
        let contentChanged = spec != self.spec || shift != self.shift
        self.spec = spec
        self.appearance = appearance
        self.metrics = metrics
        self.shift = shift
        self.isModifierHighlighted = isModifierHighlighted
        if actionChanged {
            // The physical key now does something different; cancel any timers
            // and touch state left over from the previous action.
            cancelTimers()
            didLongPress = false
        }
        if contentChanged {
            applyContent()
            configureAccessibility()
        }
        applyChrome()
        setNeedsLayout()
    }

    deinit {
        longPressTimer?.invalidate()
        repeatTimer?.invalidate()
    }

    override var isHighlighted: Bool {
        didSet { applyChrome() }
    }

    override func layoutSubviews() {
        super.layoutSubviews()
        let inset: CGFloat = 2
        if spec.secondary != nil {
            let secondaryHeight: CGFloat = 13
            secondaryLabel.frame = CGRect(x: inset, y: 2, width: bounds.width - inset * 2, height: secondaryHeight)
            let labelTop = secondaryLabel.frame.maxY
            label.frame = CGRect(
                x: inset,
                y: labelTop,
                width: bounds.width - inset * 2,
                height: max(0, bounds.height - labelTop - 2)
            )
        } else {
            secondaryLabel.frame = .zero
            label.frame = bounds.insetBy(dx: 4, dy: 2)
        }
        symbolView.frame = bounds.insetBy(dx: 8, dy: 8)
        applyUniformLetterSize()
        layer.shadowPath = UIBezierPath(roundedRect: bounds, cornerRadius: metrics.cornerRadius).cgPath
        layer.shadowColor = appearance.shadowColor.cgColor
    }

    /// Single-character letters share one size. A wide W must not shrink on
    /// its own. Multi-character labels (shift, return) may still scale down
    /// to fit their key.
    private func applyUniformLetterSize() {
        guard case .text(let value) = display, spec.style == .letter, value.count == 1 else {
            label.adjustsFontSizeToFitWidth = true
            label.minimumScaleFactor = 0.6
            return
        }
        label.adjustsFontSizeToFitWidth = false
        label.minimumScaleFactor = 1
        let size = KeyLetterSizing.uniformSize(
            intended: metrics.letterFontSize,
            availableWidth: label.bounds.width
        )
        if let literacy = LiteracyFont.uiFont(ofSize: size) {
            label.font = literacy
        } else {
            label.font = .systemFont(ofSize: size, weight: .light)
        }
    }

    /// Expands the touchable area into the dead space between keys so imprecise
    /// pointing and switch-scanning land on the intended key. Each key claims
    /// half of the surrounding gap, so neighbouring hit areas meet exactly at
    /// the midline without overlapping. The visible key does not move.
    override func point(inside point: CGPoint, with event: UIEvent?) -> Bool {
        bounds.inset(by: hitSlop).contains(point)
    }

    private var hitSlop: UIEdgeInsets {
        UIEdgeInsets(
            top: -metrics.rowSpacing / 2,
            left: -metrics.keySpacing / 2,
            bottom: -metrics.rowSpacing / 2,
            right: -metrics.keySpacing / 2
        )
    }

    override func beginTracking(_ touch: UITouch, with event: UIEvent?) -> Bool {
        isHighlighted = true
        didLongPress = false
        releaseSuppressed = false
        onPress?(spec)
        if spec.action == .backspace {
            scheduleRepeat()
        } else {
            scheduleLongPress()
        }
        return true
    }

    override func continueTracking(_ touch: UITouch, with event: UIEvent?) -> Bool {
        if releaseSuppressed {
            isHighlighted = false
            return true
        }
        let locationInSelf = touch.location(in: self)
        let inside = bounds.insetBy(dx: -20, dy: -20).contains(locationInSelf)
        isHighlighted = inside && !didLongPress
        if didLongPress, let parent = superview {
            onDrag?(spec, touch.location(in: parent))
        }
        return true
    }

    /// Drops this press without inserting the key. Used when a space-bar drag
    /// has moved far enough to be a cursor move rather than a tap.
    func suppressReleaseForCursorDrag() {
        cancelTimers()
        didLongPress = false
        releaseSuppressed = true
        isHighlighted = false
    }

    override func endTracking(_ touch: UITouch?, with event: UIEvent?) {
        cancelTimers()
        if releaseSuppressed {
            releaseSuppressed = false
            isHighlighted = false
            return
        }
        let inside = bounds.insetBy(dx: -20, dy: -20).contains(touch?.location(in: self) ?? .zero)
        isHighlighted = false
        if didLongPress {
            onFinishLongPress?(spec)
        } else if inside {
            onRelease?(spec)
        }
    }

    override func cancelTracking(with event: UIEvent?) {
        cancelTimers()
        isHighlighted = false
        releaseSuppressed = false
    }

    /// `UIControl` does not activate on VoiceOver or Switch Control by itself.
    /// Letters commit on release, matching a tap. Delete commits once, matching
    /// a press, and does not start auto-repeat.
    override func accessibilityActivate() -> Bool {
        if spec.action == .backspace {
            onPress?(spec)
        } else {
            onPress?(spec)
            onRelease?(spec)
        }
        return true
    }

    private func scheduleLongPress() {
        longPressTimer = Timer.scheduledTimer(withTimeInterval: spec.action == .capsLock ? 0.35 : 0.45, repeats: false) { [weak self] _ in
            Task { @MainActor in
                guard let self else { return }
                self.didLongPress = true
                self.onLongPress?(self.spec)
            }
        }
    }

    private func scheduleRepeat() {
        backspaceLetterRepeats = 0
        backspacePhase = .character
        repeatTimer = Timer.scheduledTimer(withTimeInterval: 0.4, repeats: false) { [weak self] _ in
            Task { @MainActor in
                guard let self else { return }
                self.startRepeating(phase: .character, interval: 0.08)
            }
        }
    }

    private func startRepeating(phase: KeyRepeatPhase, interval: TimeInterval) {
        backspacePhase = phase
        repeatTimer?.invalidate()
        fireRepeat()
        repeatTimer = Timer.scheduledTimer(withTimeInterval: interval, repeats: true) { [weak self] _ in
            Task { @MainActor in
                self?.fireRepeat()
            }
        }
    }

    private func fireRepeat() {
        if backspacePhase == .character, backspaceLetterRepeats >= 8 {
            startRepeating(phase: .word, interval: 0.14)
            return
        }
        if backspacePhase == .character {
            backspaceLetterRepeats += 1
        }
        onRepeat?(spec, backspacePhase)
    }

    private func cancelTimers() {
        longPressTimer?.invalidate()
        longPressTimer = nil
        repeatTimer?.invalidate()
        repeatTimer = nil
    }

    private func applyChrome() {
        backgroundColor = appearance.fill(
            for: spec.style,
            character: letterCharacter,
            pressed: isHighlighted,
            highlightedModifier: isModifierHighlighted
        )
        let color = spec.style == .primary && !isHighlighted
            ? appearance.primaryTextColor
            : appearance.foreground(
                for: spec.style == .primary && isHighlighted ? .letter : spec.style,
                character: letterCharacter
            )
        label.textColor = color
        symbolView.tintColor = color
        secondaryLabel.textColor = appearance.secondaryTextColor
        layer.cornerRadius = metrics.cornerRadius
    }

    private func applyContent() {
        secondaryLabel.font = .systemFont(ofSize: 10, weight: .regular)
        secondaryLabel.text = spec.secondary

        switch display {
        case .text(let value):
            label.isHidden = false
            symbolView.isHidden = true
            label.text = value
            let isModifier = spec.style != .letter
            if spec.style == .letter,
               let literacy = LiteracyFont.uiFont(ofSize: metrics.letterFontSize) {
                label.font = literacy
            } else {
                label.font = .systemFont(
                    ofSize: isModifier ? metrics.modifierFontSize : metrics.letterFontSize,
                    weight: .regular
                )
                if spec.style == .letter, value.count == 1 {
                    label.font = .systemFont(ofSize: metrics.letterFontSize, weight: .light)
                }
            }
        case .symbol(let name):
            label.isHidden = true
            symbolView.isHidden = false
            symbolView.image = UIImage(systemName: name)
        case .blank:
            label.isHidden = true
            symbolView.isHidden = true
        }
    }

    private var display: KeyDisplay {
        if shift.affectsSymbolKeys, let shifted = spec.shiftedDisplay {
            return shifted
        }
        return spec.display
    }

    private var letterCharacter: String? {
        if case .character(let text) = spec.action {
            return text
        }
        return nil
    }

    private func configureAccessibility() {
        isAccessibilityElement = true
        accessibilityTraits = .keyboardKey
        accessibilityLabel = accessibilityTitle
        accessibilityCustomActions = accentActions
    }

    private var accentActions: [UIAccessibilityCustomAction]? {
        guard case .character = spec.action else { return nil }
        let base: String
        if case .text(let value) = display {
            base = value
        } else if case .character(let text) = spec.action {
            base = text
        } else {
            return nil
        }
        let accents = AccentMap.displaying(AccentMap.accents(for: base), uppercase: shift.isUppercase)
        guard !accents.isEmpty else { return nil }
        return accents.map { accent in
            UIAccessibilityCustomAction(name: accent) { [weak self] _ in
                self?.onAccessibilityInsert?(accent)
                return true
            }
        }
    }

    private var accessibilityTitle: String {
        switch spec.action {
        case .character(let text):
            if shift.affectsSymbolKeys, let shifted = spec.shiftedDisplay, case .text(let value) = shifted {
                return value
            }
            return text
        case .shift:
            switch shift {
            case .off: return "Shift"
            case .shifted, .autoShifted: return "Shifted"
            case .capsLock: return "Caps Lock"
            }
        case .capsLock: return "Caps Lock"
        case .backspace: return "Delete"
        case .space: return "Space"
        case .returnKey: return "Return"
        case .tab: return "Tab"
        case .setMode(let mode):
            switch mode {
            case .alphabetic: return "Letters"
            case .numeric: return "Numbers"
            case .symbols: return "Symbols"
            }
        case .nextKeyboard: return "Next Keyboard"
        case .dismissKeyboard: return "Hide Keyboard"
        case .undo: return "Undo"
        case .redo: return "Redo"
        }
    }
}
