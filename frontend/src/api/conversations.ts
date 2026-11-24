// Conversation endpoints. Every call goes through apiRequest, so the bearer token, readable
// errors and the session-expired (401) handling are the same as everywhere else.
import { apiRequest } from './client.ts'
import type {
  ConversationDetail,
  ConversationSummary,
  DateOrder,
  ImportAction,
  ImportHistoryPage,
  ImportReason,
  ImportResult,
  MessagePage,
} from './types.ts'

export const MESSAGE_PAGE_SIZE = 200 // the backend default; it allows at most 500
export const MAX_IMPORT_BYTES = 5 * 1024 * 1024 // the backend's limit for one upload ("5 MB")
export const IMPORT_HISTORY_PAGE_SIZE = 50 // the backend default; it allows at most 200

type Options = { signal?: AbortSignal }

/** Confirms one choice of a needs_confirmation result. The server checks it against a fresh decision
 *  and answers 409 when that decision no longer offers the same choice with the same count. */
export type ImportConfirmation = {
  action: ImportAction
  fileHash: string // the result's file_hash: the confirmation is only for that exact file
  reason: ImportReason // the result's reason
  conversationId?: number // the append actions only
  newCount?: number // the append actions only: the choice's new_count
}

/** Upload a WhatsApp .txt export. Without a dateOrder the backend detects it from the file. A
 *  confirmation re-sends the same file with the same dateOrder as the upload that asked. */
export function importChat(
  file: File,
  {
    dateOrder,
    confirmation,
    signal,
  }: Options & { dateOrder?: DateOrder | null; confirmation?: ImportConfirmation } = {},
): Promise<ImportResult> {
  const form = new FormData()
  form.append('file', file)
  if (dateOrder) {
    form.append('date_order', dateOrder)
  }
  if (confirmation) {
    form.append('action', confirmation.action)
    form.append('expected_file_hash', confirmation.fileHash)
    form.append('expected_reason', confirmation.reason)
    if (confirmation.conversationId !== undefined) form.append('conversation_id', String(confirmation.conversationId))
    if (confirmation.newCount !== undefined) form.append('expected_new_count', String(confirmation.newCount))
  }
  return apiRequest<ImportResult>('/api/conversations/import', { method: 'POST', form, signal })
}

/** The signed-in user's import attempts, newest first; an empty page when there are none. */
export function getImportHistory(
  { offset = 0, limit = IMPORT_HISTORY_PAGE_SIZE, signal }: Options & { offset?: number; limit?: number } = {},
): Promise<ImportHistoryPage> {
  const query = new URLSearchParams({ offset: String(offset), limit: String(limit) })
  return apiRequest<ImportHistoryPage>(`/api/imports?${query}`, { signal })
}

/** The signed-in user's conversations, newest import first; [] when there are none. */
export function listConversations({ signal }: Options = {}): Promise<ConversationSummary[]> {
  return apiRequest<ConversationSummary[]>('/api/conversations', { signal })
}

export function getConversation(conversationId: number, { signal }: Options = {}): Promise<ConversationDetail> {
  return apiRequest<ConversationDetail>(`/api/conversations/${conversationId}`, { signal })
}

/** A page of messages in export order. A page past the end has no items. */
export function getMessages(
  conversationId: number,
  { offset = 0, limit = MESSAGE_PAGE_SIZE, signal }: Options & { offset?: number; limit?: number } = {},
): Promise<MessagePage> {
  const query = new URLSearchParams({ offset: String(offset), limit: String(limit) })
  return apiRequest<MessagePage>(`/api/conversations/${conversationId}/messages?${query}`, { signal })
}

/** Resolves when the conversation and its messages are gone (HTTP 204). */
export function deleteConversation(conversationId: number, { signal }: Options = {}): Promise<void> {
  return apiRequest<void>(`/api/conversations/${conversationId}`, { method: 'DELETE', signal })
}
