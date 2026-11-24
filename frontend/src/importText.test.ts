import assert from 'node:assert/strict'
import { test } from 'node:test'
import type { ImportChoice, ImportReason, ImportRecord, ImportResult } from './api/types.ts'
import {
  appendedNotes,
  choiceLabel,
  historyReason,
  historyStatusLabel,
  questionCounts,
  questionText,
  questionTitle,
  resultTitle,
} from './importText.ts'

const ALEX = {
  id: 7,
  title: 'Alex',
  source: 'whatsapp',
  original_filename: 'WhatsApp Chat with Alex.txt',
  message_count: 30,
  first_message_at: '2026-10-10T00:00:00',
  last_message_at: '2026-10-10T00:29:00',
  date_order: 'month_first',
  date_order_ambiguous: false,
  imported_at: '2026-11-19T06:00:00Z',
} as const

function result(changes: Partial<ImportResult>): ImportResult {
  return {
    status: 'needs_confirmation',
    reason: 'identical_looking',
    file_hash: 'b'.repeat(64),
    conversation: ALEX,
    counts: { parsed: 32, already_imported: 30, changed_in_history: 0, safe: 1, skipped: 1 },
    identical_examples: [],
    choices: [],
    detected_date_order: 'day_first',
    date_order_ambiguous: false,
    skipped_line_count: 0,
    warnings: [],
    ...changes,
  }
}

const REASONS: ImportReason[] = [
  'identical_looking', 'one_sided', 'ambiguous_position', 'multiple_conversations', 'history_differs',
  'no_safe_boundary', 'date_order_differs', 'possible_match',
]

test('every question has its own title and explanation', () => {
  const titles = REASONS.map((reason) => questionTitle(result({ reason })))
  const texts = REASONS.map((reason) => questionText(result({ reason })))

  assert.equal(new Set(titles).size, REASONS.length)
  assert.equal(new Set(texts).size, REASONS.length)
  assert.equal(questionTitle(result({ reason: 'possible_match' })), 'You may already have this chat')
})

test('explanations name the conversation and count what they talk about', () => {
  assert.equal(
    questionText(result({ reason: 'identical_looking', counts: { ...result({}).counts, skipped: 2 } })),
    'This export continues “Alex”. 2 of its new messages look exactly like messages already there (same minute, sender and text), so they are left out unless you choose to add them.',
  )
  assert.match(questionText(result({ reason: 'identical_looking' })), /1 of its new messages looks exactly like a message/)
  assert.match(
    questionText(result({ reason: 'history_differs', counts: { ...result({}).counts, changed_in_history: 1 } })),
    /1 earlier message reads differently, .* Your stored version is kept\./,
  )
  assert.match(questionText(result({ reason: 'date_order_differs' })), /Month first \(mm\/dd\)/)
  assert.match(questionText(result({ reason: 'possible_match', conversation: null })), /^Some of your conversations have/)
})

test('choice buttons say what they add, and where when there is more than one place', () => {
  const append: ImportChoice = { action: 'append', conversation: { id: 7, title: 'Alex' }, date_order: 'day_first', new_count: 1, skipped_count: 1 }
  const including: ImportChoice = { ...append, action: 'append_including_identical', new_count: 3, skipped_count: 0 }
  const createNew: ImportChoice = { action: 'create_new', conversation: null, date_order: null, new_count: null, skipped_count: null }
  const question = result({ counts: { ...result({}).counts, skipped: 2 } })

  assert.equal(choiceLabel(append, question), 'Add 1 new message')
  assert.equal(choiceLabel({ ...append, new_count: 12 }, question), 'Add 12 new messages')
  assert.equal(choiceLabel(including, question), 'Add all 3, including 2 possible duplicates')
  assert.equal(choiceLabel(createNew, question), 'Import as a separate conversation')
  assert.equal(choiceLabel(append, result({ reason: 'multiple_conversations' })), 'Add 1 new message to “Alex”')
})

test('a question lists only the counts that apply', () => {
  assert.deepEqual(questionCounts(result({})), [
    '32 messages in this export',
    '30 already imported',
    '1 new message can be added',
    '1 left out: looks identical to one you have',
  ])
  assert.deepEqual(questionCounts(result({ counts: { parsed: 5, already_imported: null, changed_in_history: null, safe: null, skipped: null } })), [
    '5 messages in this export',
  ])
  assert.deepEqual(questionCounts(result({ counts: { parsed: 9, already_imported: 9, changed_in_history: 2, safe: 0, skipped: 0 } })), [
    '9 messages in this export',
    '9 already imported',
    'No new messages to add',
    '2 earlier messages read differently; yours are kept',
  ])
})

test('results without a question say what happened', () => {
  assert.equal(resultTitle(result({ status: 'created', reason: null })), 'Imported “Alex”')
  assert.equal(resultTitle(result({ status: 'appended', counts: { ...result({}).counts, safe: 3 } })), 'Added 3 new messages to “Alex”')
  assert.equal(resultTitle(result({ status: 'unchanged', reason: 'no_new_messages' })), '“Alex” is already up to date')
  assert.equal(resultTitle(result({ status: 'unchanged', reason: 'older_export' })), 'This export is older than “Alex”')
  assert.deepEqual(appendedNotes(result({ status: 'appended', counts: { parsed: 9, already_imported: 5, changed_in_history: 1, safe: 2, skipped: 2 } })), [
    '2 messages that looked identical to ones you have were left out.',
    '1 earlier message reads differently in this export; your stored version is kept.',
  ])
})

test('the history names statuses and reasons in words, and passes unknown reasons through', () => {
  const record = (status: ImportRecord['status'], reason: string | null): ImportRecord => ({
    id: 1, created_at: '2026-11-24T07:00:00Z', original_filename: 'chat.txt', conversation: null, status, reason,
    parsed_count: null, added_count: null, skipped_count: null, changed_count: null,
  })

  assert.deepEqual(
    (['created', 'appended', 'unchanged', 'needs_confirmation', 'rejected', 'failed'] as const).map(historyStatusLabel),
    ['Imported', 'Messages added', 'Nothing new', 'Waiting for your choice', 'Not imported', 'Failed'],
  )
  assert.equal(historyReason(record('created', null)), null)
  assert.equal(historyReason(record('appended', 'identical_looking')), 'After you chose: identical-looking messages')
  assert.equal(historyReason(record('rejected', 'already_imported')), 'Already imported')
  assert.equal(historyReason(record('rejected', 'file_too_large')), 'Larger than 5 MB')
  assert.equal(historyReason(record('failed', 'error')), 'Something went wrong on the server')
  assert.equal(historyReason(record('rejected', 'something_new')), 'something_new')
})
