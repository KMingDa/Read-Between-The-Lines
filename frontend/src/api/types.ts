// Response types of the FastAPI backend.

export type AuthUser = {
  id: number
  email: string
  username: string
}

export type LoginResponse = {
  access_token: string
  token_type: string
  message: string
  user: AuthUser
}

export type RegisterResponse = {
  message: string
  user: AuthUser
}

export type ReplyDetail = {
  from: string
  to: string
  minutes: number
}

export type AnalysisResult = {
  observation: string
  interpretation: string
  suggested_next_step: string
  is_demo: boolean
  parsed_message_count: number
  reply_details: ReplyDetail[]
  reply_times: number[]
  average_reply_time_minutes: number | null
}

// ---------- conversations ----------

/** Clock time exactly as written in the export, e.g. "2026-10-10T21:00:00". It has no time zone:
 *  never read it as UTC or as the viewer's local time (use formatWallClock). */
export type WallClock = string

/** A real point in time, e.g. "2026-11-19T06:00:00Z" (use formatInstant). */
export type Instant = string

export type DateOrder = 'day_first' | 'month_first'

export type ConversationSummary = {
  id: number
  title: string
  source: string
  original_filename: string
  message_count: number // every stored message, system messages included
  first_message_at: WallClock // earliest message time
  last_message_at: WallClock // latest message time
  date_order: DateOrder
  date_order_ambiguous: boolean
  imported_at: Instant
}

export type Participant = {
  id: number | null // null: no profile and cannot be "You are"; the name is over 2,000 bytes, treated as malformed
  name: string
  message_count: number // system messages are not counted
  is_self: boolean // saved as "You are"; at most one per conversation
}

export type ConversationDetail = ConversationSummary & {
  participants: Participant[]
}

export type ChatMessage = {
  position: number // 0-based export order
  sent_at: WallClock
  sender: string | null // null for a system message
  content: string
}

export type MessagePage = {
  items: ChatMessage[]
  total: number
  offset: number
  limit: number
}

export type ImportStatus = 'created' | 'appended' | 'unchanged' | 'needs_confirmation'

/** Why an import was unchanged or asks first. A confirmed import repeats the reason it confirmed. */
export type ImportReason =
  | 'no_new_messages' // unchanged: the export ends where the conversation ends
  | 'older_export' // unchanged: the export ends inside the conversation's history
  | 'identical_looking'
  | 'one_sided'
  | 'ambiguous_position'
  | 'multiple_conversations'
  | 'history_differs'
  | 'no_safe_boundary'
  | 'date_order_differs'
  | 'possible_match'

export type ImportAction = 'append' | 'append_including_identical' | 'create_new'

export type ConversationRef = {
  id: number
  title: string
}

export type ImportCounts = {
  parsed: number // messages in the export
  already_imported: number | null // export messages up to the end of the part already stored
  changed_in_history: number | null // stored messages whose text differs in the export; the stored text is kept
  safe: number | null // new messages added, or that "append" would add
  skipped: number | null // new messages that look identical to stored ones, left out
}

export type MessagePreview = {
  sent_at: WallClock
  sender: string | null
  content: string
}

/** One way to answer a needs_confirmation result, offered by the server. Cancelling is not one. */
export type ImportChoice = {
  action: ImportAction
  conversation: ConversationRef | null // what an append adds to; null for create_new
  date_order: DateOrder | null // how the added messages' dates are read; shown only, never sent back
  new_count: number | null // append actions: how many messages it adds
  skipped_count: number | null // identical-looking messages it leaves out
}

export type ImportResult = {
  status: ImportStatus
  reason: ImportReason | null
  file_hash: string // sent back with a confirmation
  conversation: ConversationSummary | null // created, appended to, unchanged, or the one candidate
  counts: ImportCounts
  identical_examples: MessagePreview[] // at most 5
  choices: ImportChoice[] // needs_confirmation only
  detected_date_order: DateOrder
  date_order_ambiguous: boolean
  skipped_line_count: number
  warnings: string[]
}

export type ImportRecordStatus = ImportStatus | 'rejected' | 'failed'

/** One import attempt, from the import history. It holds no message text. */
export type ImportRecord = {
  id: number
  created_at: Instant
  original_filename: string | null
  conversation: ConversationRef | null
  status: ImportRecordStatus
  reason: string | null // an ImportReason, or why it was rejected or failed
  parsed_count: number | null
  added_count: number | null
  skipped_count: number | null
  changed_count: number | null
}

export type ImportHistoryPage = {
  items: ImportRecord[] // newest first
  total: number
  offset: number
  limit: number
}

// ---------- profiles ----------

export type FactCategory = 'communication_preference' | 'interaction_pattern' | 'background' | 'relationship_context'

export type FactSetting = 'online' | 'in_person' | 'general'

export type Metric = 'message_share' | 'typical_length' | 'sessions_started' | 'reply_time'

/** One version of a fact. A measured fact (chat_observed) also has a metric, method, value, sample
 *  and basis; the user's own notes (user_provided) have none of them. */
export type ProfileFact = {
  id: number
  participant_id: number | null // null: about the relationship
  source: 'chat_observed' | 'user_provided'
  category: FactCategory
  setting: FactSetting
  statement: string
  status: 'active' | 'superseded' | 'retired' // a profile shows active ones; history shows all
  metric: Metric | null
  method: number | null // the method version that produced the value
  value: number | null // whole percent, characters or minutes
  sample: Record<string, number> | null // the counts behind the value
  basis_message_count: number | null // the conversation's messages when it was last confirmed
  created_at: Instant
  updated_at: Instant // last change of status or, for a measured fact, last confirmation
  has_history: boolean // older versions exist
}

export type Measurement = {
  message_count: number // the conversation's messages now
  measured_message_count: number | null // what the measured facts cover; null until measured
  method: number
  out_of_date: boolean // true: refresh them
}

export type Profile = {
  conversation: ConversationRef
  participant: Participant | null // null: the relationship profile
  participants: Participant[] // everyone in the conversation, most messages first
  measurement: Measurement
  measured_facts: ProfileFact[] // participant profiles only
  notes: ProfileFact[] // the user's own, newest first
}

/** What the user writes for a note. */
export type NoteFields = {
  category: FactCategory
  setting: FactSetting
  statement: string
}
