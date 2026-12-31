// Note.swift
import Foundation
import SwiftData

@Model
final class Note {
    @Attribute(.unique) var id: UUID = UUID()
    var title: String
    var content: String
    @Attribute(.externalStorage) var richTextContentData: Data?
    // Change only through the pin methods below, so a pin can never be saved
    // with a revision that belongs to a different change.
    private(set) var isPinned: Bool?
    // Orders whole-note pin changes across devices. Both are absent until the
    // pin is changed by a version that records revisions. Read `pinRevision`.
    private(set) var pinRevisionCounter: Int64?
    private(set) var pinRevisionDeviceID: String?
    var createdAt: Date
    var modifiedAt: Date
    var deletedAt: Date?
    // Once body and pinned text have moved atomically, a body-only bootstrap
    // must never again represent this note (including after delivery dequeue).
    // Optional for stores written before atomic transfers existed.
    var requiresAtomicPinnedTextBootstrap: Bool?
    var folder: Folder?
    @Relationship(deleteRule: .cascade, inverse: \NotePhotoAttachment.note)
    var photoAttachments: [NotePhotoAttachment] = []
    @Relationship(deleteRule: .cascade, inverse: \PinnedThought.note)
    var pinnedThoughts: [PinnedThought] = []

    init(title: String = "", content: String = "", folder: Folder? = nil) {
        self.title = title
        self.content = content
        self.richTextContentData = nil
        self.isPinned = false
        self.createdAt = .now
        self.modifiedAt = .now
        self.deletedAt = nil
        self.folder = folder
    }

    /// Replace the pin and the revision that belongs to it together.
    fileprivate func setPin(_ state: NotePinState) {
        isPinned = state.isPinned
        pinRevisionCounter = state.revision?.counter
        pinRevisionDeviceID = state.revision?.deviceID
    }
}

/// Orders pin changes to one note. A change always follows the revision it
/// replaced, and the device ID settles changes made without seeing each other,
/// so every device picks the same winner without comparing clocks.
struct NotePinRevision: Codable, Equatable, Comparable, Sendable {
    let counter: Int64
    let deviceID: String

    init?(counter: Int64, deviceID: String) {
        guard counter > 0, !deviceID.isEmpty else { return nil }
        self.counter = counter
        self.deviceID = deviceID
    }

    init(following previous: NotePinRevision?, deviceID: String) {
        counter = min(previous?.counter ?? 0, .max - 1) + 1
        self.deviceID = deviceID
    }

    init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        guard let revision = Self(
            counter: try container.decode(Int64.self, forKey: .counter),
            deviceID: try container.decode(String.self, forKey: .deviceID)
        ) else {
            throw DecodingError.dataCorruptedError(
                forKey: .counter, in: container, debugDescription: "Invalid note pin revision"
            )
        }
        self = revision
    }

    static func < (lhs: Self, rhs: Self) -> Bool {
        (lhs.counter, lhs.deviceID) < (rhs.counter, rhs.deviceID)
    }
}

/// A note's pin together with the change that set it. The revision is absent
/// for pins set by versions that did not record one.
struct NotePinState: Equatable, Sendable {
    let isPinned: Bool
    let revision: NotePinRevision?

    /// The pin that remains after another device's pin is received. A recorded
    /// change always outranks an unrecorded one; when neither side recorded
    /// one, the received pin is taken as it was before revisions existed.
    func accepting(_ incoming: NotePinState) -> NotePinState {
        guard let incomingRevision = incoming.revision else {
            return revision == nil ? incoming : self
        }
        guard let revision else { return incoming }
        if revision == incomingRevision { return isPinned ? self : incoming }
        return revision < incomingRevision ? incoming : self
    }
}

extension Note {
    var pinState: NotePinState {
        NotePinState(isPinned: isPinned ?? false, revision: pinRevision)
    }

    var pinRevision: NotePinRevision? {
        guard let pinRevisionCounter, let pinRevisionDeviceID else { return nil }
        return NotePinRevision(counter: pinRevisionCounter, deviceID: pinRevisionDeviceID)
    }

    /// Pin or unpin on this device. The note's content and modified date are
    /// not involved, so a pin never competes with an edit.
    @discardableResult
    func changePin(to isPinned: Bool, deviceID: String) -> Bool {
        guard (self.isPinned ?? false) != isPinned else { return false }
        setPin(NotePinState(
            isPinned: isPinned,
            revision: NotePinRevision(following: pinRevision, deviceID: deviceID)
        ))
        return true
    }

    /// Adopt another device's recorded pin change when it is the later one.
    @discardableResult
    func adoptPin(_ incoming: NotePinState) -> Bool {
        guard incoming.revision != nil else { return false }
        return replacePin(with: pinState.accepting(incoming))
    }

    /// A connection snapshot can repair a pin the peer never received. Neither
    /// side of a revisionless difference is known to be later, so keep the pin.
    @discardableResult
    func adoptSnapshotPin(_ incoming: NotePinState) -> Bool {
        if incoming.revision == nil, isPinned == true { return false }
        return replacePin(with: pinState.accepting(incoming))
    }

    @discardableResult
    func replacePin(with state: NotePinState) -> Bool {
        guard pinState != state else { return false }
        setPin(state)
        return true
    }
}

@Model
final class PinnedThought {
    @Attribute(.unique) var id: UUID = UUID()
    /// Change only through `setText(_:formatting:)`, so formatting can never
    /// outlive the text it was authored for.
    private(set) var text: String
    var order: Int
    var isCollapsed: Bool
    var createdAt: Date
    var modifiedAt: Date
    var note: Note?
    /// Encoded `PinnedTextFormatting`, bound to `text`. Read it through
    /// `formatting`, which ignores formatting authored for any other text.
    var formattingData: Data?

    init(text: String, order: Int, note: Note? = nil) {
        self.text = text
        self.order = order
        self.isCollapsed = false
        self.createdAt = .now
        self.modifiedAt = .now
        self.note = note
    }

    /// Replace the text together with the formatting that belongs to it.
    /// Passing the current `formatting` keeps it only if the characters are
    /// unchanged, since it is bound to its exact text.
    func setText(_ newText: String, formatting newFormatting: PinnedTextFormatting?) {
        if !text.utf16.elementsEqual(newText.utf16) { text = newText }
        adoptFormatting(newFormatting)
    }
}

@Model
final class NotePhotoAttachment {
    @Attribute(.unique) var id: UUID = UUID()
    @Attribute(.externalStorage) var imageData: Data
    var createdAt: Date
    var note: Note?

    init(imageData: Data, note: Note? = nil) {
        self.imageData = imageData
        self.createdAt = .now
        self.note = note
    }
}
