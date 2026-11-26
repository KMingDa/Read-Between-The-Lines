import assert from 'node:assert/strict'
import { afterEach, beforeEach, test } from 'node:test'
import { ApiError, CONNECTION_FAILED_MESSAGE, setToken, setUnauthorizedHandler } from './api/client.ts'
import { UNEXPECTED_ERROR_MESSAGE } from './api/errors.ts'
import type { Measurement, NoteFields, Participant, Profile, ProfileFact } from './api/types.ts'
import {
  basisText,
  changedFields,
  draftProblem,
  GONE_MESSAGE,
  loadProfile,
  measuredDetails,
  measurementNotice,
  noteChangeError,
  noteLabels,
  parseId,
  participantPath,
  profileHeading,
  refreshThenLoad,
  relationshipPath,
  SELF_CHANGED_MESSAGE,
  selfChange,
  selfChangeError,
  STALE_NOTE_MESSAGE,
  statementLength,
  versionLabel,
  withProfiles,
} from './profileView.ts'
import { fakeApi, json, resetFakeApi } from './testing/fakeApi.ts'

const ALEX: Participant = { id: 3, name: 'Alex', message_count: 24, is_self: false }
const MEASUREMENT: Measurement = { message_count: 36, measured_message_count: 36, method: 1, out_of_date: false }
const PROFILE: Profile = {
  conversation: { id: 7, title: 'Alex' }, participant: ALEX, participants: [ALEX], measurement: MEASUREMENT,
  measured_facts: [], notes: [],
}
const NOTE: ProfileFact = {
  id: 9, participant_id: 3, source: 'user_provided', category: 'communication_preference', setting: 'online',
  statement: 'Prefers texting', status: 'active', metric: null, method: null, value: null, sample: null,
  basis_message_count: null, created_at: '2026-11-25T08:00:00Z', updated_at: '2026-11-25T08:00:00Z', has_history: false,
}

function measured(metric: ProfileFact['metric'], sample: Record<string, number>): ProfileFact {
  return { ...NOTE, source: 'chat_observed', category: 'interaction_pattern', metric, method: 1, value: 1, sample, basis_message_count: 1204 }
}

const live = () => new AbortController().signal
const conflict = new ApiError(409, 'This note was changed or deleted since it was loaded.', 'detail')

beforeEach(() => {
  resetFakeApi()
  setToken('token-1')
})

afterEach(() => setUnauthorizedHandler(null))

// ---------- addresses and headings ----------

test('ids in the address are plain positive whole numbers', () => {
  assert.equal(parseId('12'), 12)
  for (const bad of [undefined, '', '0', '-1', '1.5', '1e3', ' 1', '01', '9007199254740993']) assert.equal(parseId(bad), null, bad)
})

test('profile addresses', () => {
  assert.equal(participantPath(7, 3), '/conversations/7/participants/3')
  assert.equal(relationshipPath(7), '/conversations/7/profile')
})

test('only participants with an id have a profile to open or to choose as "You are"', () => {
  const sam: Participant = { id: 4, name: 'Sam', message_count: 12, is_self: true }
  const overLimit: Participant = { id: null, name: 'é'.repeat(1001), message_count: 1, is_self: false } // over 2,000 bytes

  assert.deepEqual(withProfiles([ALEX, overLimit, sam]), [ALEX, sam])
  assert.deepEqual(withProfiles([overLimit]), [])
})

// ---------- "You are" ----------

const SAM: Participant = { id: 4, name: 'Sam', message_count: 12, is_self: false }
const asSelf = (participant: Participant): Participant => ({ ...participant, is_self: true })

test('"You are": choosing someone while nobody is chosen saves them', () => {
  assert.deepEqual(selfChange([ALEX, SAM], '4'), { participantId: 4, isSelf: true })
})

test('"You are": switching to someone else saves the new choice', () => {
  assert.deepEqual(selfChange([ALEX, asSelf(SAM)], '3'), { participantId: 3, isSelf: true })
})

test('"You are": choosing the current choice again saves nothing', () => {
  assert.equal(selfChange([ALEX, asSelf(SAM)], '4'), null)
})

test('"You are": "Not chosen" clears the current choice', () => {
  // Regression: the page returned before sending this, so a saved choice could not be cleared.
  assert.deepEqual(selfChange([ALEX, asSelf(SAM)], ''), { participantId: 4, isSelf: false })
})

test('"You are": "Not chosen" while nobody is chosen saves nothing', () => {
  assert.equal(selfChange([ALEX, SAM], ''), null)
})

test('the heading is "About you" for the saved "You are", the name otherwise, or the relationship', () => {
  assert.equal(profileHeading({ ...ALEX, is_self: true }), 'About you')
  assert.equal(profileHeading(ALEX), 'Alex')
  assert.equal(profileHeading(null), 'Relationship')
})

// ---------- loading and refreshing ----------

test('loadProfile returns the profile', async () => {
  fakeApi.respond = () => json(200, PROFILE)

  assert.deepEqual(await loadProfile(7, 3, live()), { kind: 'loaded', profile: PROFILE })
})

test('loadProfile turns a 404 into not-found and other failures into a message', async () => {
  fakeApi.respond = () => json(404, { detail: 'Participant not found.' })
  assert.deepEqual(await loadProfile(7, 3, live()), { kind: 'not-found' })

  fakeApi.respond = () => Promise.reject(new TypeError('network down'))
  assert.deepEqual(await loadProfile(7, 3, live()), { kind: 'failed', message: CONNECTION_FAILED_MESSAGE })
})

test('loadProfile reports nothing once cancelled, whatever came back', async () => {
  const controller = new AbortController()
  fakeApi.respond = () => {
    controller.abort()
    return json(200, PROFILE)
  }

  assert.deepEqual(await loadProfile(7, 3, controller.signal), { kind: 'cancelled' })
})

test('refreshThenLoad refreshes, then loads the profile again', async () => {
  fakeApi.respond = (call) => (call.init.method === 'POST' ? json(200, MEASUREMENT) : json(200, PROFILE))

  assert.deepEqual(await refreshThenLoad(7, 3, live()), { kind: 'loaded', profile: PROFILE })
  assert.deepEqual(fakeApi.calls.map((c) => [c.init.method ?? 'GET', new URL(c.url).pathname]), [
    ['POST', '/api/conversations/7/profile/measured-facts/refresh'],
    ['GET', '/api/conversations/7/participants/3/profile'],
  ])
})

test('refreshThenLoad stops when the refresh fails', async () => {
  fakeApi.respond = () => json(404, { detail: 'Conversation not found.' })
  assert.deepEqual(await refreshThenLoad(7, 3, live()), { kind: 'not-found' })
  assert.equal(fakeApi.calls.length, 1)

  fakeApi.respond = () => json(500, { detail: 'Server error.' })
  assert.deepEqual(await refreshThenLoad(7, 3, live()), { kind: 'failed', message: 'Server error.' })
})

test('the notice says why measured facts are out of date', () => {
  assert.equal(measurementNotice(MEASUREMENT), null)
  assert.equal(measurementNotice({ ...MEASUREMENT, out_of_date: true, measured_message_count: null }), 'Not measured yet.')
  assert.equal(measurementNotice({ ...MEASUREMENT, out_of_date: true, measured_message_count: 35 }, { locale: 'en' }),
    '1 new message since this was measured.')
  assert.equal(measurementNotice({ ...MEASUREMENT, out_of_date: true, message_count: 1240 }, { locale: 'en' }),
    '1,204 new messages since this was measured.')
  assert.equal(measurementNotice({ ...MEASUREMENT, out_of_date: true }), 'Measured with an earlier method.')
})

// ---------- measured facts in words ----------

test('each metric explains its sample', () => {
  const en = { locale: 'en' }
  assert.deepEqual(measuredDetails(measured('message_share', { participant_messages: 612, total_messages: 1204 }), en), [
    '612 of 1,204 messages.',
  ])
  assert.deepEqual(measuredDetails(measured('typical_length', { messages: 612, median_characters: 17.5 }), en), [
    'The median of 612 messages, in characters as stored (Unicode code points): emoji and accents can count as more than one.',
  ])
  assert.deepEqual(measuredDetails(measured('sessions_started', { sessions_started: 9, total_sessions: 104, gap_minutes: 360 }), en), [
    '9 of 104 sessions.',
    "A session begins with the first message after at least 6 hours without messages. This counts who wrote first; it doesn't measure interest or effort.",
  ])
  assert.deepEqual(
    measuredDetails(measured('reply_time', {
      valid_replies: 87, median_seconds: 660, excluded_over_limit: 3, excluded_negative: 1, limit_seconds: 43200,
    }), en),
    [
      "The median of 87 replies within 12 hours of the other person's last message.",
      'Left out: 3 replies after more than 12 hours; 1 reply timed before the message they answer.',
    ],
  )
})

test('reply details leave out the "left out" sentence when nothing was left out, and say "1 reply"', () => {
  const sample = { valid_replies: 1, median_seconds: 60, excluded_over_limit: 0, excluded_negative: 0, limit_seconds: 43200 }

  assert.deepEqual(measuredDetails(measured('reply_time', sample), { locale: 'en' }), [
    "The median of 1 reply within 12 hours of the other person's last message.",
  ])
})

test('an unreadable sample or a note has no details', () => {
  assert.deepEqual(measuredDetails(measured('message_share', { participant_messages: 3 })), [])
  assert.deepEqual(measuredDetails(measured('sessions_started', { sessions_started: -1, total_sessions: 5, gap_minutes: 360 })), [])
  assert.deepEqual(measuredDetails({ ...measured('reply_time', {}), sample: null }), [])
  assert.deepEqual(measuredDetails(NOTE), [])
})

test('the basis says how many messages a measured fact covers and when it was last confirmed', () => {
  const fact = measured('message_share', {})

  assert.equal(basisText(fact, { locale: 'en-GB', timeZone: 'UTC' }), 'Based on 1,204 messages; last confirmed 25 Nov 2026, 08:00.')
  assert.equal(basisText(NOTE), null)
})

test('versions are labelled current, earlier or retired', () => {
  assert.equal(versionLabel(NOTE), 'Current')
  assert.equal(versionLabel({ ...NOTE, status: 'superseded' }), 'Earlier version')
  assert.equal(versionLabel({ ...NOTE, status: 'retired' }), 'Retired')
})

test('a note shows its category and setting, unknown values as sent', () => {
  assert.equal(noteLabels(NOTE), 'Communication preference · Online')
  assert.equal(noteLabels({ category: 'toString' as never, setting: 'phone' as never }), 'toString · phone')
})

// ---------- writing and editing notes ----------

const draft = (statement: string, rest: Partial<NoteFields> = {}): NoteFields => ({
  category: 'communication_preference', setting: 'online', statement, ...rest,
})

test('a statement is counted in code points after trimming, as the backend counts it', () => {
  assert.equal(statementLength('  hi \n'), 2)
  assert.equal(statementLength(String.fromCodePoint(0x1f600).repeat(500)), 500) // 1,000 UTF-16 units
})

test('a draft needs 1 to 500 characters', () => {
  assert.equal(draftProblem(draft('   ')), 'Write the note first.')
  assert.equal(draftProblem(draft('x'.repeat(500))), null)
  assert.equal(draftProblem(draft(String.fromCodePoint(0x1f600).repeat(500))), null)
  assert.equal(draftProblem(draft('x'.repeat(501))), 'A note can have at most 500 characters; this one has 501.')
})

test('an edit sends only what changed, with the statement trimmed', () => {
  assert.deepEqual(changedFields(NOTE, draft(' Prefers texting ')), {})
  assert.deepEqual(changedFields(NOTE, draft('Prefers calls ', { setting: 'general' })), {
    statement: 'Prefers calls', setting: 'general',
  })
  assert.deepEqual(changedFields(NOTE, draft('Prefers texting', { category: 'background' })), { category: 'background' })
})

test('a stale or deleted note needs a reload; other failures just say what went wrong', () => {
  assert.deepEqual(noteChangeError(conflict), { message: STALE_NOTE_MESSAGE, reload: true })
  assert.deepEqual(noteChangeError(new ApiError(404, 'Conversation not found.')), { message: GONE_MESSAGE, reload: true })
  assert.deepEqual(noteChangeError(new ApiError(422, 'Measured facts are calculated from the chat.')), {
    message: 'Measured facts are calculated from the chat.', reload: false,
  })
  assert.deepEqual(noteChangeError(new SyntaxError('not JSON')), { message: UNEXPECTED_ERROR_MESSAGE, reload: false })
})

test('a "You are" saved at the same time elsewhere asks for a reload', () => {
  assert.equal(selfChangeError(conflict), SELF_CHANGED_MESSAGE)
  assert.equal(selfChangeError(new ApiError(0, CONNECTION_FAILED_MESSAGE)), CONNECTION_FAILED_MESSAGE)
})
