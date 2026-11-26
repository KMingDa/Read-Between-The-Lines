// Profile endpoints: participants' "You are", profiles, the user's notes and measured facts. Every
// call goes through apiRequest, like the conversation endpoints.
import { apiRequest } from './client.ts'
import type { Measurement, NoteFields, Participant, Profile, ProfileFact } from './types.ts'

type Options = { signal?: AbortSignal }

const conversationPath = (conversationId: number) => `/api/conversations/${conversationId}`

/** The profile of a participant, or of the relationship when participantId is null. */
function profilePath(conversationId: number, participantId: number | null): string {
  const base = conversationPath(conversationId)
  return participantId === null ? `${base}/profile` : `${base}/participants/${participantId}/profile`
}

/** Save (true) or clear (false) "You are". Resolves to the participants as the change left them. */
export function setSelf(
  conversationId: number,
  participantId: number,
  isSelf: boolean,
  { signal }: Options = {},
): Promise<Participant[]> {
  return apiRequest<Participant[]>(`${conversationPath(conversationId)}/participants/${participantId}`, {
    method: 'PATCH',
    json: { is_self: isSelf },
    signal,
  })
}

export function getProfile(conversationId: number, participantId: number | null, { signal }: Options = {}): Promise<Profile> {
  return apiRequest<Profile>(profilePath(conversationId, participantId), { signal })
}

/** Recalculate the measured facts; writes nothing when they are already up to date. */
export function refreshMeasuredFacts(conversationId: number, { signal }: Options = {}): Promise<Measurement> {
  return apiRequest<Measurement>(`${conversationPath(conversationId)}/profile/measured-facts/refresh`, {
    method: 'POST',
    signal,
  })
}

/** A new note about a participant, or about the relationship when participantId is null. */
export function addNote(
  conversationId: number,
  participantId: number | null,
  fields: NoteFields,
  { signal }: Options = {},
): Promise<ProfileFact> {
  return apiRequest<ProfileFact>(`${profilePath(conversationId, participantId)}/facts`, {
    method: 'POST',
    json: fields,
    signal,
  })
}

/** Edit the current version of a note: send only the fields that change. Resolves to the new version
 *  (the same one when nothing changed); 409 when the note changed or was deleted meanwhile. */
export function editNote(
  conversationId: number,
  factId: number,
  changes: Partial<NoteFields>,
  { signal }: Options = {},
): Promise<ProfileFact> {
  return apiRequest<ProfileFact>(`${conversationPath(conversationId)}/profile-facts/${factId}`, {
    method: 'PATCH',
    json: changes,
    signal,
  })
}

/** Delete the current version of a note with its whole history (HTTP 204). */
export function deleteNote(conversationId: number, factId: number, { signal }: Options = {}): Promise<void> {
  return apiRequest<void>(`${conversationPath(conversationId)}/profile-facts/${factId}`, { method: 'DELETE', signal })
}

/** Every version of a fact, newest first. */
export function getFactHistory(conversationId: number, factId: number, { signal }: Options = {}): Promise<ProfileFact[]> {
  return apiRequest<ProfileFact[]>(`${conversationPath(conversationId)}/profile-facts/${factId}/history`, { signal })
}
