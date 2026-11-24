import { useCallback, useEffect, useRef, useState } from 'react'
import { flushSync } from 'react-dom'
import { Link } from 'react-router'
import { getImportHistory } from '../api/conversations'
import { requestErrorMessage } from '../api/errors'
import type { ImportRecord } from '../api/types'
import { appendRecords } from '../chatImport'
import { formatCount, formatInstant } from '../format'
import { historyReason, historyStatusLabel } from '../importText'

type HistoryState =
  | { status: 'loading' }
  | { status: 'error'; message: string }
  | { status: 'loaded'; records: ImportRecord[]; total: number }

type More = { status: 'idle' } | { status: 'loading' } | { status: 'failed'; message: string }

export function ImportHistoryPage() {
  const [history, setHistory] = useState<HistoryState>({ status: 'loading' })
  const [more, setMore] = useState<More>({ status: 'idle' })
  const headingRef = useRef<HTMLHeadingElement>(null)
  const listRef = useRef<HTMLOListElement>(null)
  const statusRef = useRef<HTMLDivElement>(null) // loading or failing older imports; focused when it appears
  const request = useRef<AbortController | null>(null)

  // Only the newest request may update the page: starting one cancels the one before.
  const load = useCallback(() => {
    request.current?.abort()
    const controller = new AbortController()
    request.current = controller
    getImportHistory({ signal: controller.signal }).then(
      (page) => {
        if (!controller.signal.aborted) setHistory({ status: 'loaded', records: page.items, total: page.total })
      },
      (error: unknown) => {
        // After a normal 401 the page is replaced by /login; this is seen only if the page stays.
        if (!controller.signal.aborted) setHistory({ status: 'error', message: requestErrorMessage(error) })
      },
    )
  }, [])

  useEffect(() => {
    load()
    return () => request.current?.abort()
  }, [load])

  function retry() {
    headingRef.current?.focus() // the Try again button is about to be replaced
    setHistory({ status: 'loading' })
    load()
  }

  async function loadOlder(shown: ImportRecord[]) {
    if (more.status === 'loading') return // one page at a time
    const controller = new AbortController()
    request.current = controller
    // The button is disabled while loading, so focus moves to the message saying so.
    flushSync(() => setMore({ status: 'loading' }))
    statusRef.current?.focus()
    try {
      const page = await getImportHistory({ offset: shown.length, signal: controller.signal })
      if (controller.signal.aborted) return
      flushSync(() => {
        setHistory({ status: 'loaded', records: appendRecords(shown, page.items), total: page.total })
        setMore({ status: 'idle' })
      })
      // Reading goes on at the first older import.
      const firstNew = listRef.current?.children[shown.length]
      if (firstNew instanceof HTMLElement) firstNew.focus()
      else listRef.current?.focus() // the page added nothing new
    } catch (error) {
      if (controller.signal.aborted) return
      flushSync(() => setMore({ status: 'failed', message: requestErrorMessage(error) }))
      statusRef.current?.focus() // the message says what went wrong; the next Tab is Try again
    }
  }

  const records = history.status === 'loaded' ? history.records : null

  return (
    <section className="workspace conversations-page" aria-labelledby="imports-title">
      <div className="section-heading">
        <div>
          <p className="eyebrow">IMPORT HISTORY</p>
          <h1 id="imports-title" ref={headingRef} tabIndex={-1}>
            Import history
          </h1>
          <p>Every chat file you uploaded and what became of it, newest first. The files themselves are not kept.</p>
        </div>
        <div className="conversation-header-actions">
          <Link className="secondary-button" to="/conversations/import">
            Import a chat
          </Link>
        </div>
      </div>

      {history.status === 'loading' && (
        <p className="status-card" role="status">
          Loading your import history...
        </p>
      )}

      {history.status === 'error' && (
        <div className="status-card status-card-error" role="alert">
          <p>
            <strong>Your import history could not be loaded.</strong>
          </p>
          <p>{history.message}</p>
          <button type="button" className="secondary-button" onClick={retry}>
            Try again
          </button>
        </div>
      )}

      {records?.length === 0 && (
        <div className="status-card">
          <p>
            <strong>No imports yet.</strong>
          </p>
          <p>Every chat file you upload is listed here, with what was added from it.</p>
          <Link className="secondary-button" to="/conversations/import">
            Import a chat
          </Link>
        </div>
      )}

      {history.status === 'loaded' && records && records.length > 0 && (
        <>
          <ol ref={listRef} className="conversation-list import-history" tabIndex={-1}>
            {records.map((record) => (
              <HistoryItem key={record.id} record={record} />
            ))}
          </ol>
          {/* No live region or role="alert" here: focus moves to these messages, and screen readers read them then */}
          <div className="message-more">
            {more.status === 'loading' && (
              <div ref={statusRef} className="status-card message-more-status" tabIndex={-1}>
                Loading older imports...
              </div>
            )}
            {more.status === 'failed' && (
              <div ref={statusRef} className="status-card status-card-error message-more-status" tabIndex={-1}>
                <p>
                  <strong>Older imports could not be loaded.</strong>
                </p>
                <p>{more.message}</p>
              </div>
            )}
            {records.length < history.total && (
              <>
                <p className="message-count">
                  Showing {records.length.toLocaleString()} of {formatCount(history.total, 'import')}.
                </p>
                <button
                  type="button"
                  className="secondary-button"
                  disabled={more.status === 'loading'}
                  onClick={() => void loadOlder(records)}
                >
                  {more.status === 'failed' ? 'Try again' : 'Show older imports'}
                </button>
              </>
            )}
          </div>
        </>
      )}
    </section>
  )
}

function HistoryItem({ record }: { record: ImportRecord }) {
  const reason = historyReason(record)
  const counts = [
    record.parsed_count !== null ? `${formatCount(record.parsed_count, 'message')} in the file` : null,
    record.added_count ? `${record.added_count.toLocaleString()} added` : null,
    record.skipped_count ? `${record.skipped_count.toLocaleString()} left out as identical-looking` : null,
    record.changed_count ? `${record.changed_count.toLocaleString()} read differently, stored version kept` : null,
  ].filter((line) => line !== null)

  return (
    <li className="conversation-item import-record" tabIndex={-1}>
      <div className="conversation-details">
        <h2 className="conversation-title">
          <span className={`import-status import-status-${record.status}`}>{historyStatusLabel(record.status)}</span>
          {record.conversation && (
            <>
              {' · '}
              <Link to={`/conversations/${record.conversation.id}`}>{record.conversation.title}</Link>
            </>
          )}
        </h2>
        <p className="conversation-meta">
          <span className="conversation-file">{record.original_filename ?? 'A file without a usable name'}</span>
          <span>{formatInstant(record.created_at)}</span>
        </p>
        {reason && <p className="import-history-reason">{reason}</p>}
        {counts.length > 0 && (
          <ul className="conversation-stats">
            {counts.map((line) => (
              <li key={line}>{line}</li>
            ))}
          </ul>
        )}
      </div>
    </li>
  )
}
