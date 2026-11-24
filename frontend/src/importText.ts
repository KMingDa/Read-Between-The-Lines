// What the import page and the import history say about an import, as plain text that can be tested.
import type { ImportChoice, ImportRecord, ImportRecordStatus, ImportResult } from './api/types.ts'
import { dateOrderLabel, formatCount } from './format.ts'

const quoted = (title: string) => `“${title}”`
const number = (count: number) => count.toLocaleString()

function one<T>(count: number, singular: T, plural: T): T {
  return count === 1 ? singular : plural
}

/** The heading of the card that asks before importing. */
export function questionTitle(result: ImportResult): string {
  switch (result.reason) {
    case 'identical_looking':
      return 'Some new messages look like ones you already have'
    case 'one_sided':
      return 'Only one person wrote the messages it matches on'
    case 'ambiguous_position':
      return 'It is not clear where the new messages start'
    case 'multiple_conversations':
      return 'This chat matches more than one conversation'
    case 'history_differs':
      return 'Some earlier messages read differently'
    case 'no_safe_boundary':
      return 'This chat cannot be continued safely'
    case 'date_order_differs':
      return 'The dates are read differently'
    case 'possible_match':
      return 'You may already have this chat'
    default:
      return 'Choose how to import this chat'
  }
}

/** What was found, in a sentence or two, for the card that asks. */
export function questionText(result: ImportResult): string {
  const title = result.conversation ? quoted(result.conversation.title) : 'a conversation you already have'
  const skipped = result.counts.skipped ?? 0
  const changed = result.counts.changed_in_history ?? 0
  switch (result.reason) {
    case 'identical_looking':
      return (
        `This export continues ${title}. ${number(skipped)} of its new messages ` +
        `${one(skipped, 'looks exactly like a message', 'look exactly like messages')} already there (same minute, ` +
        `sender and text), so ${one(skipped, 'it is', 'they are')} left out unless you choose to add ${one(skipped, 'it', 'them')}.`
      )
    case 'one_sided':
      return `This export seems to continue ${title}, but every message it matches on was written by one person, so the match is not certain.`
    case 'ambiguous_position':
      return `The last messages of ${title} appear more than once in this export, so it is not clear which of its messages are new.`
    case 'multiple_conversations':
      return (
        'The last messages of more than one of your conversations appear in this export, for example because the ' +
        'same chat was imported twice. Choose where to add the new messages, or import it as a separate conversation.'
      )
    case 'history_differs':
      return (
        `This export continues ${title}, but ${formatCount(changed, 'earlier message')} ${one(changed, 'reads', 'read')} ` +
        `differently, for example because ${one(changed, 'it was', 'they were')} edited or deleted. ` +
        `Your stored ${one(changed, 'version is', 'versions are')} kept.`
      )
    case 'no_safe_boundary':
      return 'Parts of this export match a conversation you already have, but not closely enough to tell where its new messages start.'
    case 'date_order_differs': {
      const order = result.conversation ? `: ${dateOrderLabel(result.conversation.date_order)}` : ''
      return `This export matches ${title} only when its dates are read the way that conversation reads them${order}.`
    }
    case 'possible_match':
      return `${result.conversation ? quoted(result.conversation.title) : 'Some of your conversations'} ${
        result.conversation ? 'has' : 'have'
      } the same name and people as this export, but no messages in common with it to continue from.`
    default:
      return 'Choose how to import this chat.'
  }
}

/** The text of a choice's button. */
export function choiceLabel(choice: ImportChoice, result: ImportResult): string {
  const count = choice.new_count ?? 0
  switch (choice.action) {
    case 'append': {
      const where = result.reason === 'multiple_conversations' && choice.conversation ? ` to ${quoted(choice.conversation.title)}` : ''
      return `Add ${formatCount(count, 'new message')}${where}`
    }
    case 'append_including_identical':
      return `Add all ${number(count)}, including ${formatCount(result.counts.skipped ?? 0, 'possible duplicate')}`
    case 'create_new':
      return 'Import as a separate conversation'
  }
}

/** The counts that apply to a question, as short lines. */
export function questionCounts(result: ImportResult): string[] {
  const { parsed, already_imported: already, safe, skipped, changed_in_history: changed } = result.counts
  const lines = [`${formatCount(parsed, 'message')} in this export`]
  if (already !== null) lines.push(`${number(already)} already imported`)
  if (safe !== null) lines.push(safe > 0 ? `${formatCount(safe, 'new message')} can be added` : 'No new messages to add')
  if (skipped) {
    lines.push(`${number(skipped)} left out: ${one(skipped, 'looks identical to one you have', 'look identical to ones you have')}`)
  }
  if (changed) {
    lines.push(`${formatCount(changed, 'earlier message')} ${one(changed, 'reads', 'read')} differently; yours ${one(changed, 'is', 'are')} kept`)
  }
  return lines
}

/** The heading for an answer: what was imported, or the question. */
export function resultTitle(result: ImportResult): string {
  const title = quoted(result.conversation?.title ?? 'your conversation')
  switch (result.status) {
    case 'created':
      return `Imported ${title}`
    case 'appended':
      return `Added ${formatCount(result.counts.safe ?? 0, 'new message')} to ${title}`
    case 'unchanged':
      return result.reason === 'older_export' ? `This export is older than ${title}` : `${title} is already up to date`
    case 'needs_confirmation':
      return questionTitle(result)
  }
}

/** What else happened when messages were added. */
export function appendedNotes(result: ImportResult): string[] {
  const skipped = result.counts.skipped ?? 0
  const changed = result.counts.changed_in_history ?? 0
  const notes = []
  if (skipped) {
    notes.push(`${formatCount(skipped, 'message')} that looked identical to ones you have ${one(skipped, 'was', 'were')} left out.`)
  }
  if (changed) {
    notes.push(
      `${formatCount(changed, 'earlier message')} ${one(changed, 'reads', 'read')} differently in this export; ` +
        `your stored ${one(changed, 'version is', 'versions are')} kept.`,
    )
  }
  return notes
}

const STATUS_LABELS: Record<ImportRecordStatus, string> = {
  created: 'Imported',
  appended: 'Messages added',
  unchanged: 'Nothing new',
  needs_confirmation: 'Waiting for your choice',
  rejected: 'Not imported',
  failed: 'Failed',
}

export function historyStatusLabel(status: ImportRecordStatus): string {
  return Object.hasOwn(STATUS_LABELS, status) ? STATUS_LABELS[status] : status
}

const REASON_LABELS: Record<string, string> = {
  no_new_messages: 'No new messages',
  older_export: 'Older than the conversation',
  identical_looking: 'Identical-looking messages',
  one_sided: 'Matched on one sender only',
  ambiguous_position: 'Unclear where new messages start',
  multiple_conversations: 'Matched several conversations',
  history_differs: 'Earlier messages read differently',
  no_safe_boundary: 'No safe place to continue',
  date_order_differs: 'Dates read differently',
  possible_match: 'Possible match',
  invalid_request: 'Invalid request',
  invalid_file: 'Not a usable chat export',
  file_too_large: 'Larger than 5 MB',
  file_changed: 'The file changed before it was confirmed',
  already_imported: 'Already imported',
  conversation_not_found: 'The conversation no longer exists',
  situation_changed: 'Your conversations changed while you were deciding',
  error: 'Something went wrong on the server',
}

/** Why an attempt ended as it did, in words; an unknown reason is shown as stored. */
export function historyReason(record: ImportRecord): string | null {
  if (record.reason === null) return null
  const label = Object.hasOwn(REASON_LABELS, record.reason) ? REASON_LABELS[record.reason] : record.reason
  const confirmed = record.status === 'created' || record.status === 'appended'
  return confirmed ? `After you chose: ${label.charAt(0).toLowerCase()}${label.slice(1)}` : label
}
