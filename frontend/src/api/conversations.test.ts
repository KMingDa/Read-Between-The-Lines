import assert from 'node:assert/strict'
import { afterEach, beforeEach, test } from 'node:test'
import { ApiError, SESSION_EXPIRED_MESSAGE, setToken, setUnauthorizedHandler } from './client.ts'
import {
  deleteConversation,
  getConversation,
  getImportHistory,
  getMessages,
  IMPORT_HISTORY_PAGE_SIZE,
  importChat,
  listConversations,
  MESSAGE_PAGE_SIZE,
} from './conversations.ts'
import type { ConversationSummary, ImportHistoryPage, ImportResult } from './types.ts'
import { fakeApi, headersOf, json, resetFakeApi } from '../testing/fakeApi.ts'

const BASE = 'http://127.0.0.1:8000'

const SUMMARY: ConversationSummary = {
  id: 7,
  title: 'Alex',
  source: 'whatsapp',
  original_filename: 'WhatsApp Chat with Alex.txt',
  message_count: 3,
  first_message_at: '2026-10-10T21:00:00',
  last_message_at: '2026-10-10T21:05:00',
  date_order: 'day_first',
  date_order_ambiguous: false,
  imported_at: '2026-11-19T06:00:00Z',
}

const IMPORT_RESULT: ImportResult = {
  status: 'created',
  reason: null,
  file_hash: 'a'.repeat(64),
  conversation: SUMMARY,
  counts: { parsed: 3, already_imported: null, changed_in_history: null, safe: null, skipped: null },
  identical_examples: [],
  choices: [],
  detected_date_order: 'day_first',
  date_order_ambiguous: false,
  skipped_line_count: 0,
  warnings: [],
}

const HISTORY_PAGE: ImportHistoryPage = {
  items: [
    {
      id: 3,
      created_at: '2026-11-24T07:00:00Z',
      original_filename: 'WhatsApp Chat with Alex.txt',
      conversation: { id: 7, title: 'Alex' },
      status: 'appended',
      reason: null,
      parsed_count: 33,
      added_count: 3,
      skipped_count: 0,
      changed_count: 0,
    },
  ],
  total: 1,
  offset: 0,
  limit: 50,
}

function sentFields(): [string, FormDataEntryValue][] {
  return [...(lastCall().init.body as FormData).entries()].filter(([name]) => name !== 'file')
}

function chatFile(): File {
  return new File(['10/10/2026, 21:01 - Alex: hi\n'], 'WhatsApp Chat with Alex.txt', { type: 'text/plain' })
}

function lastCall() {
  const call = fakeApi.calls.at(-1)
  assert.ok(call, 'no request was sent')
  return call
}

beforeEach(() => {
  resetFakeApi()
  setToken('token-1')
})
afterEach(() => setUnauthorizedHandler(null))

// ---------- import ----------

test('importChat posts the file as multipart field "file" and returns the nested result', async () => {
  fakeApi.respond = () => json(201, IMPORT_RESULT)

  const result = await importChat(chatFile())

  assert.deepEqual(result, IMPORT_RESULT)
  const call = lastCall()
  assert.equal(call.url, `${BASE}/api/conversations/import`)
  assert.equal(call.init.method, 'POST')
  assert.ok(call.init.body instanceof FormData)
  const sent = call.init.body.get('file')
  assert.ok(sent instanceof File)
  assert.equal(sent.name, 'WhatsApp Chat with Alex.txt')
  assert.equal(await sent.text(), '10/10/2026, 21:01 - Alex: hi\n')
  assert.deepEqual(headersOf(call), { Authorization: 'Bearer token-1' }) // no Content-Type: the browser sets it
})

test('importChat leaves out date_order unless one is chosen', async () => {
  fakeApi.respond = () => json(201, IMPORT_RESULT)

  for (const options of [{}, { dateOrder: undefined }, { dateOrder: null }]) {
    await importChat(chatFile(), options)
    assert.equal((lastCall().init.body as FormData).has('date_order'), false)
  }

  await importChat(chatFile(), { dateOrder: 'month_first' })
  assert.equal((lastCall().init.body as FormData).get('date_order'), 'month_first')
})

test('importChat sends a confirmation as the fields the server checks it with', async () => {
  fakeApi.respond = () => json(200, IMPORT_RESULT)
  const hash = 'b'.repeat(64)

  await importChat(chatFile(), {
    dateOrder: 'day_first',
    confirmation: { action: 'append', fileHash: hash, reason: 'identical_looking', conversationId: 7, newCount: 3 },
  })

  assert.deepEqual(sentFields(), [
    ['date_order', 'day_first'],
    ['action', 'append'],
    ['expected_file_hash', hash],
    ['expected_reason', 'identical_looking'],
    ['conversation_id', '7'],
    ['expected_new_count', '3'],
  ])
})

test('a create_new confirmation names no conversation and no count; an automatic import sends none of it', async () => {
  fakeApi.respond = () => json(201, IMPORT_RESULT)

  await importChat(chatFile(), { confirmation: { action: 'create_new', fileHash: 'c'.repeat(64), reason: 'possible_match' } })
  assert.deepEqual(sentFields(), [
    ['action', 'create_new'],
    ['expected_file_hash', 'c'.repeat(64)],
    ['expected_reason', 'possible_match'],
  ])

  await importChat(chatFile())
  assert.deepEqual(sentFields(), [])
})

// ---------- import history ----------

test('getImportHistory asks for the newest 50 by default, or a chosen page', async () => {
  fakeApi.respond = () => json(200, HISTORY_PAGE)

  assert.deepEqual(await getImportHistory(), HISTORY_PAGE)
  assert.equal(lastCall().url, `${BASE}/api/imports?offset=0&limit=${IMPORT_HISTORY_PAGE_SIZE}`)
  assert.equal(IMPORT_HISTORY_PAGE_SIZE, 50)

  await getImportHistory({ offset: 50, limit: 10 })
  assert.equal(lastCall().url, `${BASE}/api/imports?offset=50&limit=10`)
  assert.deepEqual(headersOf(lastCall()), { Authorization: 'Bearer token-1' })
})

// ---------- reading ----------

test('listConversations gets the list, which may be empty', async () => {
  fakeApi.respond = () => json(200, [SUMMARY])
  assert.deepEqual(await listConversations(), [SUMMARY])
  assert.equal(lastCall().url, `${BASE}/api/conversations`)
  assert.equal(lastCall().init.method, 'GET')

  fakeApi.respond = () => json(200, [])
  assert.deepEqual(await listConversations(), [])
})

test('getConversation gets one conversation by id', async () => {
  const detail = { ...SUMMARY, participants: [{ name: 'Alex', message_count: 2 }] }
  fakeApi.respond = () => json(200, detail)

  assert.deepEqual(await getConversation(7), detail)
  assert.equal(lastCall().url, `${BASE}/api/conversations/7`)
  assert.equal(lastCall().init.method, 'GET')
})

test('getMessages asks for offset 0 and the default page size of 200', async () => {
  fakeApi.respond = () => json(200, { items: [], total: 0, offset: 0, limit: 200 })

  await getMessages(7)

  assert.equal(MESSAGE_PAGE_SIZE, 200)
  const url = new URL(lastCall().url)
  assert.equal(url.pathname, '/api/conversations/7/messages')
  assert.deepEqual(Object.fromEntries(url.searchParams), { offset: '0', limit: '200' })
})

test('getMessages passes a chosen page through', async () => {
  const page = {
    items: [{ position: 200, sent_at: '2026-10-10T21:00:00', sender: null, content: 'Alex left' }],
    total: 201,
    offset: 200,
    limit: 50,
  }
  fakeApi.respond = () => json(200, page)

  assert.deepEqual(await getMessages(7, { offset: 200, limit: 50 }), page)
  assert.deepEqual(Object.fromEntries(new URL(lastCall().url).searchParams), { offset: '200', limit: '50' })
})

test('every call sends the bearer token and passes the AbortSignal', async () => {
  const controller = new AbortController()
  fakeApi.respond = () => json(200, [])

  await importChat(chatFile(), { signal: controller.signal })
  await listConversations({ signal: controller.signal })
  await getConversation(7, { signal: controller.signal })
  await getMessages(7, { signal: controller.signal })
  await deleteConversation(7, { signal: controller.signal })

  assert.equal(fakeApi.calls.length, 5)
  for (const call of fakeApi.calls) {
    assert.equal(headersOf(call).Authorization, 'Bearer token-1')
    assert.equal(call.init.signal, controller.signal)
  }
})

// ---------- deleting ----------

test('deleteConversation sends DELETE and resolves on 204', async () => {
  fakeApi.respond = () => new Response(null, { status: 204 })

  assert.equal(await deleteConversation(7), undefined)
  assert.equal(lastCall().url, `${BASE}/api/conversations/7`)
  assert.equal(lastCall().init.method, 'DELETE')
})

// ---------- errors ----------

test('backend errors arrive as ApiError with the server message', async () => {
  const cases: [() => Promise<unknown>, number, string][] = [
    [() => importChat(chatFile()), 409, 'This chat has already been imported.'],
    [() => importChat(chatFile()), 413, 'The file is larger than 5 MB.'],
    [() => getConversation(999), 404, 'Conversation not found.'],
    [() => getMessages(999), 404, 'Conversation not found.'],
    [() => deleteConversation(999), 404, 'Conversation not found.'],
  ]
  for (const [call, status, detail] of cases) {
    fakeApi.respond = () => json(status, { detail })
    await assert.rejects(call(), (error: unknown) => {
      assert.ok(error instanceof ApiError)
      assert.deepEqual([error.status, error.message, error.detail], [status, detail, detail])
      return true
    })
  }
})

test('a 401 from a conversation call ends the session through the shared client', async () => {
  let handled = 0
  setUnauthorizedHandler(() => {
    handled += 1
    setToken(null)
  })
  fakeApi.respond = () => json(401, { detail: 'Invalid or expired token.' })

  await assert.rejects(listConversations(), { status: 401, message: SESSION_EXPIRED_MESSAGE })
  assert.equal(handled, 1)
})
