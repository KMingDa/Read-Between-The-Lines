// The rules and wording of the profile pages, kept out of the components so they can be unit-tested.
import { isConflict, isNotFound, requestErrorMessage } from './api/errors.ts'
import { getProfile, refreshMeasuredFacts } from './api/profiles.ts'
import type { FactCategory, FactSetting, Measurement, Metric, NoteFields, Participant, Profile, ProfileFact } from './api/types.ts'
import { formatCount, formatInstant } from './format.ts'
import type { FormatOptions, InstantFormatOptions } from './format.ts'

export const STATEMENT_MAX_LENGTH = 500 // characters (code points), as the backend counts them
export const STALE_NOTE_MESSAGE = 'This note was changed or deleted in another tab.'
export const GONE_MESSAGE = 'This conversation no longer exists. It may have been deleted.'
export const SELF_CHANGED_MESSAGE = 'Your choice was changed at the same time. Reload the page to see it.'
export const RETIRED_TEXT = 'No longer shown: not enough data under the current method.'
export const NO_MEASURED_FACTS = 'Not enough messages yet for any measured fact.'
export const CLOCK_NOTE =
  'Times are the clock times written in the export, without time zones: daylight-saving and time-zone changes are not corrected.'

export const CATEGORY_LABELS: Record<FactCategory, string> = {
  communication_preference: 'Communication preference',
  interaction_pattern: 'Interaction pattern',
  background: 'Background',
  relationship_context: 'Relationship context',
}

export const SETTING_LABELS: Record<FactSetting, string> = {
  online: 'Online',
  in_person: 'In person',
  general: 'General',
}

export const METRIC_LABELS: Record<Metric, string> = {
  message_share: 'Message share',
  typical_length: 'Typical message length',
  sessions_started: 'Interaction sessions started',
  reply_time: 'Median reply time',
}

export type ProfileOutcome =
  | { kind: 'loaded'; profile: Profile }
  | { kind: 'not-found' } // missing, deleted, or another account's: the backend makes them look the same
  | { kind: 'failed'; message: string }
  | { kind: 'cancelled' } // aborted, e.g. the page was left

/** The id in the URL, or null unless it is a plain positive whole number, as the backend's ids are. */
export function parseId(param: string | undefined): number | null {
  if (param === undefined || !/^[1-9]\d*$/.test(param)) return null
  const id = Number(param)
  return Number.isSafeInteger(id) ? id : null
}

export function participantPath(conversationId: number, participantId: number): string {
  return `/conversations/${conversationId}/participants/${participantId}`
}

export function relationshipPath(conversationId: number): string {
  return `/conversations/${conversationId}/profile`
}

/** The participants that have a profile, so can be opened or chosen as "You are": not those listed
 * with id null, whose names are over 2,000 bytes and treated as malformed for profile creation. */
export function withProfiles(participants: Participant[]): (Participant & { id: number })[] {
  return participants.filter((participant): participant is Participant & { id: number } => participant.id !== null)
}

export type SelfChange = { participantId: number; isSelf: boolean }

/** What choosing `value` in the "You are" picker saves: a participant's id, or '' for "Not chosen".
 * null when nothing changes: the current choice again, or "Not chosen" while nobody is chosen. */
export function selfChange(participants: Participant[], value: string): SelfChange | null {
  const choosable = withProfiles(participants)
  const me = choosable.find((participant) => participant.is_self) ?? null
  const chosen = choosable.find((participant) => String(participant.id) === value) ?? null
  if (chosen === null) return me === null ? null : { participantId: me.id, isSelf: false } // "Not chosen" clears
  return chosen === me ? null : { participantId: chosen.id, isSelf: true }
}

/** "About you" for the participant saved as "You are", their name otherwise, or "Relationship". */
export function profileHeading(participant: Participant | null): string {
  if (participant === null) return 'Relationship'
  return participant.is_self ? 'About you' : participant.name
}

/** The profile, or why it could not be loaded. Never throws. */
export async function loadProfile(
  conversationId: number,
  participantId: number | null,
  signal: AbortSignal,
): Promise<ProfileOutcome> {
  try {
    const profile = await getProfile(conversationId, participantId, { signal })
    return signal.aborted ? { kind: 'cancelled' } : { kind: 'loaded', profile }
  } catch (error) {
    if (signal.aborted) return { kind: 'cancelled' }
    if (isNotFound(error)) return { kind: 'not-found' }
    return { kind: 'failed', message: requestErrorMessage(error) }
  }
}

/** Brings the measured facts up to date, then loads the profile again. Never throws. */
export async function refreshThenLoad(
  conversationId: number,
  participantId: number | null,
  signal: AbortSignal,
): Promise<ProfileOutcome> {
  try {
    await refreshMeasuredFacts(conversationId, { signal })
  } catch (error) {
    if (signal.aborted) return { kind: 'cancelled' }
    if (isNotFound(error)) return { kind: 'not-found' }
    return { kind: 'failed', message: requestErrorMessage(error) }
  }
  return loadProfile(conversationId, participantId, signal)
}

/** Why the measured facts are out of date, or null when they are up to date. */
export function measurementNotice(measurement: Measurement, options: FormatOptions = {}): string | null {
  if (!measurement.out_of_date) return null
  const covered = measurement.measured_message_count
  if (covered === null) return 'Not measured yet.'
  const added = measurement.message_count - covered
  return added > 0
    ? `${formatCount(added, 'new message', options)} since this was measured.`
    : 'Measured with an earlier method.'
}

const isCount = (value: unknown): value is number => typeof value === 'number' && Number.isFinite(value) && value >= 0

function number(value: number, { locale }: FormatOptions): string {
  try {
    return new Intl.NumberFormat(locale).format(value)
  } catch {
    return String(value)
  }
}

function duration(minutes: number): string {
  const hours = minutes / 60
  return Number.isInteger(hours) ? formatCount(hours, 'hour') : formatCount(minutes, 'minute')
}

const replies = (count: number, options: FormatOptions) => `${number(count, options)} ${count === 1 ? 'reply' : 'replies'}`

/** The counts behind a measured value, as sentences; [] for a note or an unreadable sample. */
export function measuredDetails(fact: ProfileFact, options: FormatOptions = {}): string[] {
  const sample = fact.sample ?? {}
  switch (fact.metric) {
    case 'message_share': {
      const { participant_messages: mine, total_messages: total } = sample
      return isCount(mine) && isCount(total)
        ? [`${number(mine, options)} of ${formatCount(total, 'message', options)}.`]
        : []
    }
    case 'typical_length': {
      const { messages } = sample
      return isCount(messages)
        ? [
            `The median of ${formatCount(messages, 'message', options)}, in characters as stored (Unicode code ` +
              'points): emoji and accents can count as more than one.',
          ]
        : []
    }
    case 'sessions_started': {
      const { sessions_started: started, total_sessions: total, gap_minutes: gap } = sample
      if (!isCount(started) || !isCount(total) || !isCount(gap)) return []
      return [
        `${number(started, options)} of ${formatCount(total, 'session', options)}.`,
        `A session begins with the first message after at least ${duration(gap)} without messages. ` +
          "This counts who wrote first; it doesn't measure interest or effort.",
      ]
    }
    case 'reply_time': {
      const { valid_replies: valid, excluded_over_limit: slow, excluded_negative: negative, limit_seconds: limit } = sample
      if (!isCount(valid) || !isCount(limit)) return []
      const details = [`The median of ${replies(valid, options)} within ${duration(limit / 60)} of the other person's last message.`]
      const left = [
        isCount(slow) && slow > 0 ? `${replies(slow, options)} after more than ${duration(limit / 60)}` : null,
        isCount(negative) && negative > 0 ? `${replies(negative, options)} timed before the message they answer` : null,
      ].filter((text): text is string => text !== null)
      if (left.length > 0) details.push(`Left out: ${left.join('; ')}.`)
      return details
    }
    default:
      return []
  }
}

/** "Based on 1,204 messages; last confirmed …", for a measured fact; null for a note. */
export function basisText(fact: ProfileFact, options: InstantFormatOptions = {}): string | null {
  if (fact.source !== 'chat_observed' || !isCount(fact.basis_message_count)) return null
  const confirmed = formatInstant(fact.updated_at, options)
  return `Based on ${formatCount(fact.basis_message_count, 'message', options)}; last confirmed ${confirmed}.`
}

/** How a version is labelled in a history, newest first. */
export function versionLabel(fact: ProfileFact): string {
  if (fact.status === 'retired') return 'Retired'
  return fact.status === 'active' ? 'Current' : 'Earlier version'
}

export function noteLabels(fact: Pick<ProfileFact, 'category' | 'setting'>): string {
  const category = Object.hasOwn(CATEGORY_LABELS, fact.category) ? CATEGORY_LABELS[fact.category] : fact.category
  const setting = Object.hasOwn(SETTING_LABELS, fact.setting) ? SETTING_LABELS[fact.setting] : fact.setting
  return `${category} · ${setting}`
}

/** Characters as the backend counts them: Unicode code points, after trimming. */
export function statementLength(statement: string): number {
  return [...statement.trim()].length
}

/** Why a draft cannot be saved yet, or null. */
export function draftProblem(draft: NoteFields): string | null {
  const length = statementLength(draft.statement)
  if (length === 0) return 'Write the note first.'
  if (length > STATEMENT_MAX_LENGTH) {
    return `A note can have at most ${STATEMENT_MAX_LENGTH} characters; this one has ${length}.`
  }
  return null
}

/** Only the fields an edit changes, the statement trimmed as the backend stores it. */
export function changedFields(fact: ProfileFact, draft: NoteFields): Partial<NoteFields> {
  const changes: Partial<NoteFields> = {}
  const statement = draft.statement.trim()
  if (statement !== fact.statement) changes.statement = statement
  if (draft.category !== fact.category) changes.category = draft.category
  if (draft.setting !== fact.setting) changes.setting = draft.setting
  return changes
}

/** What a failed note change shows, and whether only a reload can help (the note or page changed). */
export function noteChangeError(error: unknown): { message: string; reload: boolean } {
  if (isConflict(error)) return { message: STALE_NOTE_MESSAGE, reload: true }
  if (isNotFound(error)) return { message: GONE_MESSAGE, reload: true }
  return { message: requestErrorMessage(error), reload: false }
}

/** What a failed "You are" change shows. */
export function selfChangeError(error: unknown): string {
  return isConflict(error) ? SELF_CHANGED_MESSAGE : requestErrorMessage(error)
}
