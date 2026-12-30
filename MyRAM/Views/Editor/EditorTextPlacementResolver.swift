import UIKit

/// Maps touches to text through `UITextInput`. Asking the editor's text view for
/// its TextKit 1 layout manager permanently moves it off TextKit 2 and leaves
/// `contentSize` too short to scroll to the end of the note.
enum EditorTextPlacementResolver {
    /// - Parameter point: A location in the text view's own coordinates.
    static func caretRange(forTapLocation point: CGPoint, in textView: UITextView) -> NSRange {
        guard let position = textView.closestPosition(to: point) else {
            return NSRange(location: 0, length: 0)
        }
        return NSRange(
            location: textView.offset(from: textView.beginningOfDocument, to: position),
            length: 0
        )
    }
}
