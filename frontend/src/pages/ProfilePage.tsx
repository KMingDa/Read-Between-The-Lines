import { useCallback, useEffect, useId, useRef, useState } from 'react'
import type { FormEvent, RefObject } from 'react'
import { flushSync } from 'react-dom'
import { Link, useParams } from 'react-router'
import { addNote, deleteNote, editNote, getFactHistory } from '../api/profiles'
import { requestErrorMessage } from '../api/errors'
import type { FactCategory, FactSetting, NoteFields, Participant, Profile, ProfileFact } from '../api/types'
import { ConfirmDialog } from '../components/ConfirmDialog'
import { formatCount, formatInstant } from '../format'
import {
  basisText,
  CATEGORY_LABELS,
  changedFields,
  CLOCK_NOTE,
  draftProblem,
  loadProfile,
  measuredDetails,
  measurementNotice,
  METRIC_LABELS,
  NO_MEASURED_FACTS,
  noteChangeError,
  noteLabels,
  parseId,
  participantPath,
  profileHeading,
  refreshThenLoad,
  relationshipPath,
  RETIRED_TEXT,
  SETTING_LABELS,
  STATEMENT_MAX_LENGTH,
  statementLength,
  versionLabel,
} from '../profileView'
import type { ProfileOutcome } from '../profileView'

type View = { kind: 'loading' } | Exclude<ProfileOutcome, { kind: 'cancelled' }>

type Updating = { status: 'idle' } | { status: 'updating' } | { status: 'failed'; message: string }

type SaveResult = { ok: true } | { ok: false; message: string; reload: boolean }

const CATEGORIES = Object.keys(CATEGORY_LABELS) as FactCategory[]
const SETTINGS = Object.keys(SETTING_LABELS) as FactSetting[]

/** No element has focus, e.g. because the link that led here has gone. */
function nothingFocused(): boolean {
  return document.activeElement === null || document.activeElement === document.body
}

/** /conversations/:conversationId/profile (the relationship) or …/participants/:participantId. */
export function ProfilePage() {
  const params = useParams()
  const conversationId = parseId(params.conversationId)
  const participantId = params.participantId === undefined ? null : parseId(params.participantId)
  if (conversationId === null || (params.participantId !== undefined && participantId === null)) {
    return <ProfileNotFound conversationId={conversationId} />
  }
  // The key gives every profile a fresh view, so nothing of the previous one is shown or still loading.
  return (
    <ProfileView key={`${conversationId}:${participantId}`} conversationId={conversationId} participantId={participantId} />
  )
}

function ProfileView({ conversationId, participantId }: { conversationId: number; participantId: number | null }) {
  const [view, setView] = useState<View>({ kind: 'loading' })
  const [updating, setUpdating] = useState<Updating>({ status: 'idle' })
  const [announcement, setAnnouncement] = useState('')
  const [deleting, setDeleting] = useState<{ fact: ProfileFact; busy: boolean; error: string | null } | null>(null)
  const [stale, setStale] = useState<string | null>(null) // a change failed because the page is out of date
  const headingRef = useRef<HTMLHeadingElement>(null)
  const notesHeadingRef = useRef<HTMLHeadingElement>(null)
  const request = useRef<AbortController | null>(null)
  const deleteRequest = useRef<AbortController | null>(null)
  const refreshed = useRef(false) // measured facts are refreshed automatically once per visit, never in a loop

  // Only the newest load or refresh may update the page: starting one cancels the one before.
  const run = useCallback(async (work: (signal: AbortSignal) => Promise<ProfileOutcome>) => {
    request.current?.abort()
    const controller = new AbortController()
    request.current = controller
    const outcome = await work(controller.signal)
    return outcome.kind === 'cancelled' || request.current !== controller ? null : outcome
  }, [])

  const update = useCallback(async () => {
    setUpdating({ status: 'updating' })
    const outcome = await run((signal) => refreshThenLoad(conversationId, participantId, signal))
    if (outcome === null) return
    if (outcome.kind === 'failed') {
      setUpdating({ status: 'failed', message: outcome.message })
      return
    }
    setUpdating({ status: 'idle' })
    // Notes changed on this page while the refresh ran are kept; the rest comes from the server.
    setView((current) =>
      current.kind === 'loaded' && outcome.kind === 'loaded'
        ? { kind: 'loaded', profile: { ...outcome.profile, notes: current.profile.notes } }
        : outcome,
    )
    if (outcome.kind === 'loaded') setAnnouncement('Measured facts updated.')
  }, [conversationId, participantId, run])

  const load = useCallback(() => {
    void run((signal) => loadProfile(conversationId, participantId, signal)).then((outcome) => {
      if (outcome === null) return
      setView(outcome)
      if (outcome.kind === 'loaded' && outcome.profile.measurement.out_of_date && !refreshed.current) {
        refreshed.current = true
        void update()
      }
    })
  }, [conversationId, participantId, run, update])

  useEffect(() => {
    load()
    return () => {
      request.current?.abort()
      deleteRequest.current?.abort()
    }
  }, [load])

  // Coming from a link that is now gone, focus the title once it is known.
  useEffect(() => {
    if (view.kind === 'loaded' && nothingFocused()) headingRef.current?.focus()
  }, [view.kind])

  function reload() {
    headingRef.current?.focus() // the button that asked for this is about to go
    setStale(null)
    setUpdating({ status: 'idle' })
    setView({ kind: 'loading' })
    load()
  }

  const setNotes = useCallback((change: (notes: ProfileFact[]) => ProfileFact[]) => {
    setView((current) =>
      current.kind === 'loaded' ? { kind: 'loaded', profile: { ...current.profile, notes: change(current.profile.notes) } } : current,
    )
  }, [])

  async function confirmDelete() {
    if (!deleting || deleting.busy) return // one delete at a time
    const controller = new AbortController()
    deleteRequest.current = controller
    const { fact } = deleting
    setDeleting({ fact, busy: true, error: null })
    try {
      await deleteNote(conversationId, fact.id, { signal: controller.signal })
      if (controller.signal.aborted) return
      // One synchronous update removes the note and the dialog, so the page behind it is no longer
      // inert when focus moves. The dialog was rendered with restoreFocus off while the delete ran.
      flushSync(() => {
        setNotes((notes) => notes.filter((note) => note.id !== fact.id))
        setDeleting(null)
      })
      notesHeadingRef.current?.focus() // the note and its Delete button are gone
      setAnnouncement('Note deleted.')
    } catch (error) {
      if (controller.signal.aborted) return
      const { message, reload: needsReload } = noteChangeError(error)
      if (needsReload) {
        setDeleting(null)
        setStale(message)
      } else {
        setDeleting({ fact, busy: false, error: message })
      }
    }
  }

  if (view.kind === 'not-found') return <ProfileNotFound conversationId={conversationId} />

  const profile = view.kind === 'loaded' ? view.profile : null
  const heading = profile ? profileHeading(profile.participant) : 'Profile'

  return (
    <section className="workspace conversation-page profile-page" aria-labelledby="profile-title">
      <Link className="conversation-back" to={`/conversations/${conversationId}`}>
        <span aria-hidden="true">← </span>
        {profile ? profile.conversation.title : 'The conversation'}
      </Link>
      <p className="eyebrow">{participantId === null ? 'RELATIONSHIP PROFILE' : 'PROFILE'}</p>
      <h1 id="profile-title" ref={headingRef} tabIndex={-1}>
        {heading}
      </h1>
      {/* One live region for what happened after an action; errors use role="alert" where they appear */}
      <p className="visually-hidden" role="status">
        {updating.status === 'updating' ? 'Updating measured facts...' : announcement}
      </p>

      {view.kind === 'loading' && (
        <p className="status-card conversation-status" role="status">
          Loading profile...
        </p>
      )}

      {view.kind === 'failed' && (
        <div className="status-card status-card-error conversation-status" role="alert">
          <p>
            <strong>This profile could not be loaded.</strong>
          </p>
          <p>{view.message}</p>
          <button type="button" className="secondary-button" onClick={reload}>
            Try again
          </button>
        </div>
      )}

      {stale && (
        <div className="status-card status-card-error conversation-status" role="alert">
          <p>
            <strong>{stale}</strong>
          </p>
          <p>Reload to see the current notes. Nothing was changed.</p>
          <button type="button" className="secondary-button" onClick={reload}>
            Reload
          </button>
        </div>
      )}

      {profile && (
        <>
          {profile.participant === null ? (
            <ParticipantLinks conversationId={conversationId} participants={profile.participants} />
          ) : (
            <p className="conversation-muted">
              {profile.participant.is_self ? `You are ${profile.participant.name}. ` : ''}
              {formatCount(profile.participant.message_count, 'message')} in this conversation.{' '}
              <Link to={relationshipPath(conversationId)}>Relationship profile</Link>
            </p>
          )}

          {profile.participant !== null && (
            <MeasuredFacts
              conversationId={conversationId}
              profile={profile}
              updating={updating}
              onUpdate={() => void update()}
            />
          )}

          <Notes
            conversationId={conversationId}
            participant={profile.participant}
            notes={profile.notes}
            headingRef={notesHeadingRef}
            onAdded={(fact) => {
              setNotes((notes) => [fact, ...notes])
              setAnnouncement('Note added.')
            }}
            onEdited={(previous, fact) => {
              setNotes((notes) => notes.map((note) => (note.id === previous.id ? fact : note)))
              setAnnouncement('Note saved.')
            }}
            onDelete={(fact) => setDeleting({ fact, busy: false, error: null })}
            onStale={setStale}
          />
        </>
      )}

      {deleting && (
        <ConfirmDialog
          title="Delete this note?"
          confirmLabel="Delete"
          busyLabel="Deleting..."
          busy={deleting.busy}
          error={deleting.error}
          restoreFocus={!deleting.busy}
          onConfirm={() => void confirmDelete()}
          onCancel={() => setDeleting(null)}
        >
          <p>{`“${deleting.fact.statement}”`}</p>
          <p>The note and all its earlier versions will be deleted permanently.</p>
          <p className="visually-hidden" role="status">
            {deleting.busy ? 'Deleting the note...' : ''}
          </p>
        </ConfirmDialog>
      )}
    </section>
  )
}

function ProfileNotFound({ conversationId }: { conversationId: number | null }) {
  const headingRef = useRef<HTMLHeadingElement>(null)

  useEffect(() => {
    if (nothingFocused()) headingRef.current?.focus()
  }, [])

  return (
    <section className="workspace conversation-page profile-page" aria-labelledby="profile-title">
      <Link className="conversation-back" to={conversationId === null ? '/conversations' : `/conversations/${conversationId}`}>
        <span aria-hidden="true">← </span>
        {conversationId === null ? 'Your conversations' : 'The conversation'}
      </Link>
      <h1 id="profile-title" ref={headingRef} tabIndex={-1}>
        Profile not found
      </h1>
      <p className="conversation-muted">The conversation or the participant may have been deleted, or the address is not right.</p>
    </section>
  )
}

function ParticipantLinks({ conversationId, participants }: { conversationId: number; participants: Participant[] }) {
  return (
    <section className="conversation-section" aria-labelledby="people-title">
      <h2 id="people-title">People in this conversation</h2>
      {participants.length === 0 ? (
        <p className="conversation-muted">No participants: this chat has only system messages.</p>
      ) : (
        <ul className="participant-list">
          {participants.map((participant) => (
            <li key={participant.name}>
              {participant.id === null ? (
                participant.name // no profile to open
              ) : (
                <Link to={participantPath(conversationId, participant.id)}>
                  {participant.is_self ? `About you (${participant.name})` : participant.name}
                </Link>
              )}
            </li>
          ))}
        </ul>
      )}
    </section>
  )
}

type MeasuredFactsProps = {
  conversationId: number
  profile: Profile
  updating: Updating
  onUpdate: () => void
}

function MeasuredFacts({ conversationId, profile, updating, onUpdate }: MeasuredFactsProps) {
  const notice = measurementNotice(profile.measurement)

  return (
    <section className="conversation-section" aria-labelledby="measured-title">
      <h2 id="measured-title">Measured from the chat</h2>
      <p className="conversation-hint">Calculated from the messages; you cannot edit these.</p>
      {updating.status === 'updating' && <p className="conversation-muted">Updating measured facts...</p>}
      {updating.status === 'failed' && (
        <div className="status-card status-card-error profile-update" role="alert">
          <p>
            <strong>The measured facts could not be updated.</strong>
          </p>
          <p>{updating.message}</p>
          <button type="button" className="secondary-button" onClick={onUpdate}>
            Try again
          </button>
        </div>
      )}
      {updating.status === 'idle' && notice && (
        <p className="conversation-warning">
          <span aria-hidden="true">⚠ </span>
          {notice}{' '}
          <button type="button" className="text-button" onClick={onUpdate}>
            Update now
          </button>
        </p>
      )}
      {profile.measured_facts.length === 0 ? (
        <p className="conversation-muted">{NO_MEASURED_FACTS}</p>
      ) : (
        <ul className="profile-facts">
          {profile.measured_facts.map((fact) => (
            <li key={fact.id} className="profile-fact">
              <p className="profile-fact-label">{fact.metric ? METRIC_LABELS[fact.metric] : 'Measured fact'}</p>
              <p className="profile-fact-statement">{fact.statement}</p>
              {measuredDetails(fact).map((detail) => (
                <p key={detail} className="conversation-hint">
                  {detail}
                </p>
              ))}
              <p className="conversation-hint">{basisText(fact)}</p>
              {fact.has_history && <HistoryToggle conversationId={conversationId} fact={fact} />}
            </li>
          ))}
        </ul>
      )}
      <p className="conversation-hint">{CLOCK_NOTE}</p>
    </section>
  )
}

type NotesProps = {
  conversationId: number
  participant: Participant | null
  notes: ProfileFact[]
  headingRef: RefObject<HTMLHeadingElement | null>
  onAdded: (fact: ProfileFact) => void
  onEdited: (previous: ProfileFact, fact: ProfileFact) => void
  onDelete: (fact: ProfileFact) => void
  onStale: (message: string) => void
}

function Notes({ conversationId, participant, notes, headingRef, onAdded, onEdited, onDelete, onStale }: NotesProps) {
  const [editing, setEditing] = useState<number | null>(null) // the note being edited
  const itemRefs = useRef(new Map<number, HTMLLIElement>())
  const about = participant === null ? 'the relationship' : participant.is_self ? 'yourself' : participant.name
  const empty: NoteFields = {
    category: participant === null ? 'relationship_context' : 'communication_preference',
    setting: 'general',
    statement: '',
  }

  async function add(draft: NoteFields, signal: AbortSignal): Promise<SaveResult> {
    try {
      const fact = await addNote(conversationId, participant?.id ?? null, { ...draft, statement: draft.statement.trim() }, { signal })
      onAdded(fact)
      return { ok: true }
    } catch (error) {
      return { ok: false, ...noteChangeError(error) }
    }
  }

  async function save(fact: ProfileFact, draft: NoteFields, signal: AbortSignal): Promise<SaveResult> {
    const changes = changedFields(fact, draft)
    try {
      const newer = Object.keys(changes).length === 0 ? fact : await editNote(conversationId, fact.id, changes, { signal })
      onEdited(fact, newer)
      setEditing(null)
      // After React shows the saved note, reading goes on there (the form and its buttons are gone).
      requestAnimationFrame(() => itemRefs.current.get(newer.id)?.focus())
      return { ok: true }
    } catch (error) {
      const result = noteChangeError(error)
      if (result.reload) {
        setEditing(null)
        onStale(result.message)
      }
      return { ok: false, ...result }
    }
  }

  return (
    <section className="conversation-section" aria-labelledby="notes-title">
      <h2 id="notes-title" ref={headingRef} tabIndex={-1}>
        Your notes about {about}
      </h2>
      <p className="conversation-hint">Only you can see these. Editing keeps the earlier version in the history.</p>
      {notes.length === 0 ? (
        <p className="conversation-muted">No notes yet.</p>
      ) : (
        <ul className="profile-facts">
          {notes.map((fact) => (
            <li
              key={fact.id}
              className="profile-fact"
              tabIndex={-1}
              ref={(element) => {
                if (element) itemRefs.current.set(fact.id, element)
                else itemRefs.current.delete(fact.id)
              }}
            >
              {editing === fact.id ? (
                <NoteForm
                  initial={{ category: fact.category, setting: fact.setting, statement: fact.statement }}
                  legend="Edit the note"
                  submitLabel="Save"
                  busyLabel="Saving..."
                  autoFocus
                  onSave={(draft, signal) => save(fact, draft, signal)}
                  onCancel={() => {
                    setEditing(null)
                    requestAnimationFrame(() => itemRefs.current.get(fact.id)?.focus())
                  }}
                />
              ) : (
                <>
                  <p className="profile-fact-statement">{fact.statement}</p>
                  <p className="conversation-hint">
                    {noteLabels(fact)} · {fact.has_history ? 'edited' : 'added'} {formatInstant(fact.created_at)}
                  </p>
                  <div className="profile-fact-actions">
                    <button type="button" className="text-button" onClick={() => setEditing(fact.id)}>
                      Edit
                    </button>
                    <button type="button" className="text-button" onClick={() => onDelete(fact)}>
                      Delete
                    </button>
                  </div>
                  {fact.has_history && <HistoryToggle conversationId={conversationId} fact={fact} />}
                </>
              )}
            </li>
          ))}
        </ul>
      )}
      <NoteForm initial={empty} legend="Add a note" submitLabel="Add note" busyLabel="Adding..." clearOnSuccess onSave={add} />
    </section>
  )
}

type NoteFormProps = {
  initial: NoteFields
  legend: string
  submitLabel: string
  busyLabel: string
  clearOnSuccess?: boolean
  autoFocus?: boolean
  onSave: (draft: NoteFields, signal: AbortSignal) => Promise<SaveResult>
  onCancel?: () => void
}

function NoteForm({ initial, legend, submitLabel, busyLabel, clearOnSuccess, autoFocus, onSave, onCancel }: NoteFormProps) {
  const [draft, setDraft] = useState(initial)
  const [busy, setBusy] = useState(false)
  const [problem, setProblem] = useState<string | null>(null)
  const textRef = useRef<HTMLTextAreaElement>(null)
  const request = useRef<AbortController | null>(null)
  const id = useId()

  useEffect(() => {
    if (autoFocus) textRef.current?.focus()
    return () => request.current?.abort() // leaving cancels a save still waiting for its answer
  }, [autoFocus])

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (busy) return // one save at a time
    const invalid = draftProblem(draft)
    if (invalid) {
      setProblem(invalid)
      textRef.current?.focus()
      return
    }
    const controller = new AbortController()
    request.current = controller
    setBusy(true)
    setProblem(null)
    const result = await onSave(draft, controller.signal)
    if (controller.signal.aborted) return
    setBusy(false)
    if (result.ok) {
      if (clearOnSuccess) setDraft({ ...draft, statement: '' })
    } else {
      setProblem(result.message)
    }
  }

  const length = statementLength(draft.statement)

  return (
    <form className="note-form" onSubmit={(event) => void submit(event)} aria-labelledby={`${id}-legend`}>
      <p id={`${id}-legend`} className="note-form-legend">
        {legend}
      </p>
      <label className="note-form-field">
        Note
        <textarea
          ref={textRef}
          rows={3}
          value={draft.statement}
          aria-describedby={`${id}-count`}
          aria-invalid={problem !== null && length === 0 ? true : undefined}
          onChange={(event) => setDraft({ ...draft, statement: event.target.value })}
        />
      </label>
      <p id={`${id}-count`} className={length > STATEMENT_MAX_LENGTH ? 'conversation-warning' : 'conversation-hint'}>
        {length} of {STATEMENT_MAX_LENGTH} characters
      </p>
      <div className="note-form-row">
        <label className="note-form-field">
          Category
          <select value={draft.category} onChange={(event) => setDraft({ ...draft, category: event.target.value as FactCategory })}>
            {CATEGORIES.map((category) => (
              <option key={category} value={category}>
                {CATEGORY_LABELS[category]}
              </option>
            ))}
          </select>
        </label>
        <label className="note-form-field">
          Setting
          <select value={draft.setting} onChange={(event) => setDraft({ ...draft, setting: event.target.value as FactSetting })}>
            {SETTINGS.map((setting) => (
              <option key={setting} value={setting}>
                {SETTING_LABELS[setting]}
              </option>
            ))}
          </select>
        </label>
      </div>
      {problem && (
        <p className="conversation-warning" role="alert">
          {problem}
        </p>
      )}
      <div className="note-form-actions">
        {/* aria-disabled, not disabled: a disabled button would drop the focus while saving */}
        <button type="submit" className="secondary-button" aria-disabled={busy}>
          {busy ? busyLabel : submitLabel}
        </button>
        {onCancel && (
          <button type="button" className="text-button" onClick={onCancel}>
            Cancel
          </button>
        )}
      </div>
    </form>
  )
}

function HistoryToggle({ conversationId, fact }: { conversationId: number; fact: ProfileFact }) {
  const [open, setOpen] = useState(false)
  const id = useId()

  return (
    <div className="fact-history">
      <button type="button" className="text-button" aria-expanded={open} aria-controls={id} onClick={() => setOpen(!open)}>
        {open ? 'Hide history' : 'Show history'}
      </button>
      <div id={id}>{open && <FactHistory conversationId={conversationId} fact={fact} />}</div>
    </div>
  )
}

type HistoryState =
  | { status: 'loading' }
  | { status: 'failed'; message: string }
  | { status: 'loaded'; versions: ProfileFact[] }

function FactHistory({ conversationId, fact }: { conversationId: number; fact: ProfileFact }) {
  const [state, setState] = useState<HistoryState>({ status: 'loading' })

  useEffect(() => {
    const controller = new AbortController()
    getFactHistory(conversationId, fact.id, { signal: controller.signal }).then(
      (versions) => {
        if (!controller.signal.aborted) setState({ status: 'loaded', versions })
      },
      (error: unknown) => {
        if (!controller.signal.aborted) setState({ status: 'failed', message: requestErrorMessage(error) })
      },
    )
    return () => controller.abort()
  }, [conversationId, fact.id])

  if (state.status === 'loading') return <p className="conversation-hint">Loading the history...</p>
  if (state.status === 'failed') {
    return (
      <p className="conversation-warning" role="alert">
        The history could not be loaded. {state.message}
      </p>
    )
  }
  return (
    <ol className="fact-history-list">
      {state.versions.map((version) => (
        <li key={version.id}>
          <p className="conversation-hint">
            <strong>{versionLabel(version)}</strong> · from {formatInstant(version.created_at)}
            {version.method !== null ? ` · method ${version.method}` : ''}
          </p>
          <p>{version.statement}</p>
          {version.source === 'user_provided' && <p className="conversation-hint">{noteLabels(version)}</p>}
          {version.source === 'chat_observed' && (
            <>
              {measuredDetails(version).slice(0, 1).map((detail) => (
                <p key={detail} className="conversation-hint">
                  {detail}
                </p>
              ))}
              <p className="conversation-hint">{basisText(version)}</p>
              {version.status === 'retired' && <p className="conversation-hint">{RETIRED_TEXT}</p>}
            </>
          )}
        </li>
      ))}
    </ol>
  )
}
