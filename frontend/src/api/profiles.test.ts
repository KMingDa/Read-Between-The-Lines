import assert from 'node:assert/strict'
import { afterEach, beforeEach, test } from 'node:test'
import { ApiError, setToken, setUnauthorizedHandler } from './client.ts'
import { addNote, deleteNote, editNote, getFactHistory, getProfile, refreshMeasuredFacts, setSelf } from './profiles.ts'
import type { Measurement, Participant, Profile, ProfileFact } from './types.ts'
import { fakeApi, headersOf, json, resetFakeApi } from '../testing/fakeApi.ts'

const BASE = 'http://127.0.0.1:8000'

const PARTICIPANTS: Participant[] = [
  { id: 3, name: 'Alex', message_count: 24, is_self: true },
  { id: 4, name: 'Sam', message_count: 12, is_self: false },
]
const MEASUREMENT: Measurement = { message_count: 36, measured_message_count: 36, method: 1, out_of_date: false }
const NOTE: ProfileFact = {
  id: 9, participant_id: 4, source: 'user_provided', category: 'communication_preference', setting: 'online',
  statement: 'Prefers texting', status: 'active', metric: null, method: null, value: null, sample: null,
  basis_message_count: null, created_at: '2026-11-25T08:00:00Z', updated_at: '2026-11-25T08:00:00Z', has_history: false,
}
const PROFILE: Profile = {
  conversation: { id: 7, title: 'Sam' }, participant: PARTICIPANTS[1], participants: PARTICIPANTS,
  measurement: MEASUREMENT, measured_facts: [], notes: [NOTE],
}

const call = () => fakeApi.calls[0]
const path = () => new URL(call().url).pathname
const body = () => JSON.parse(String(call().init.body))

beforeEach(() => {
  resetFakeApi()
  setToken('token-1')
})

afterEach(() => setUnauthorizedHandler(null))

test('setSelf patches is_self and returns the participants', async () => {
  fakeApi.respond = () => json(200, PARTICIPANTS)

  assert.deepEqual(await setSelf(7, 3, true), PARTICIPANTS)
  assert.equal(call().init.method, 'PATCH')
  assert.equal(call().url, `${BASE}/api/conversations/7/participants/3`)
  assert.deepEqual(body(), { is_self: true })
  assert.equal(headersOf(call())['Content-Type'], 'application/json')
  assert.equal(headersOf(call()).Authorization, 'Bearer token-1')
})

test('getProfile asks for the relationship profile or a participant profile', async () => {
  fakeApi.respond = () => json(200, PROFILE)

  assert.deepEqual(await getProfile(7, null), PROFILE)
  await getProfile(7, 4)
  assert.deepEqual(fakeApi.calls.map((c) => [c.init.method ?? 'GET', new URL(c.url).pathname]), [
    ['GET', '/api/conversations/7/profile'],
    ['GET', '/api/conversations/7/participants/4/profile'],
  ])
})

test('refreshMeasuredFacts posts without a body', async () => {
  fakeApi.respond = () => json(200, MEASUREMENT)

  assert.deepEqual(await refreshMeasuredFacts(7), MEASUREMENT)
  assert.equal(call().init.method, 'POST')
  assert.equal(path(), '/api/conversations/7/profile/measured-facts/refresh')
  assert.equal(call().init.body, undefined)
})

test('addNote posts the fields to the participant or the relationship', async () => {
  fakeApi.respond = () => json(201, NOTE)
  const fields = { category: 'background', setting: 'general', statement: 'Lives in Lisbon' } as const

  assert.deepEqual(await addNote(7, 4, fields), NOTE)
  assert.equal(path(), '/api/conversations/7/participants/4/profile/facts')
  assert.deepEqual(body(), fields)
  await addNote(7, null, fields)
  assert.equal(new URL(fakeApi.calls[1].url).pathname, '/api/conversations/7/profile/facts')
})

test('editNote patches only the given fields', async () => {
  fakeApi.respond = () => json(200, { ...NOTE, id: 10, statement: 'Prefers calls', has_history: true })

  const edited = await editNote(7, 9, { statement: 'Prefers calls' })

  assert.equal(edited.id, 10)
  assert.equal(call().init.method, 'PATCH')
  assert.equal(path(), '/api/conversations/7/profile-facts/9')
  assert.deepEqual(body(), { statement: 'Prefers calls' })
})

test('a stale edit rejects with the 409 and its detail', async () => {
  fakeApi.respond = () => json(409, { detail: 'This note was changed or deleted since it was loaded.' })

  await assert.rejects(editNote(7, 9, { statement: 'x' }), (error: unknown) => {
    assert.ok(error instanceof ApiError)
    assert.equal(error.status, 409)
    assert.equal(error.detail, 'This note was changed or deleted since it was loaded.')
    return true
  })
})

test('deleteNote sends DELETE and resolves on 204', async () => {
  fakeApi.respond = () => new Response(null, { status: 204 })

  assert.equal(await deleteNote(7, 9), undefined)
  assert.equal(call().init.method, 'DELETE')
  assert.equal(path(), '/api/conversations/7/profile-facts/9')
})

test('getFactHistory reads the versions', async () => {
  fakeApi.respond = () => json(200, [NOTE])

  assert.deepEqual(await getFactHistory(7, 9), [NOTE])
  assert.equal(path(), '/api/conversations/7/profile-facts/9/history')
})

test('a signal is passed on, so a request can be cancelled', async () => {
  const controller = new AbortController()
  fakeApi.respond = () => json(200, PROFILE)

  await getProfile(7, null, { signal: controller.signal })

  assert.equal(call().init.signal, controller.signal)
})
