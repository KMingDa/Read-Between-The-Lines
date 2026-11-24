import { useEffect, useRef, useState } from 'react'
import type { FormEvent, RefObject } from 'react'
import { flushSync } from 'react-dom'
import { Link } from 'react-router'
import type { ImportChoice, ImportResult } from '../api/types'
import { chatFileProblem, confirmationFor, fileAfter, uploadChat } from '../chatImport'
import type { DateOrderChoice, ImportOutcome } from '../chatImport'
import { dateOrderLabel, formatCount, formatDateRange, formatFileSize, formatWallClock, sourceLabel } from '../format'
import { appendedNotes, choiceLabel, questionCounts, questionText, questionTitle, resultTitle } from '../importText'

type Problem = Extract<ImportOutcome, { kind: 'duplicate' | 'rejected' | 'unreadable' | 'failed' }>

type Question = {
  status: 'question'
  result: ImportResult // the server's question and its choices
  choice: DateOrderChoice // the date order it was asked with; a confirmation sends the same again
  sending: ImportChoice | null // the choice being confirmed
}

type Phase =
  | { status: 'editing' }
  | { status: 'uploading' }
  | { status: 'problem'; problem: Problem }
  | { status: 'imported'; result: ImportResult; choice: DateOrderChoice }
  | Question
  | { status: 'stale'; message: string } // a confirmation came too late: check the file again

const DATE_ORDER_CHOICES: { value: DateOrderChoice; label: string }[] = [
  { value: 'auto', label: 'Detect automatically (recommended)' },
  { value: 'day_first', label: dateOrderLabel('day_first') },
  { value: 'month_first', label: dateOrderLabel('month_first') },
]

const NO_FILE_MESSAGE = 'Choose your WhatsApp .txt export first.'

export function ImportPage() {
  const [file, setFile] = useState<File | null>(null)
  const [fileProblem, setFileProblem] = useState<string | null>(null) // from the browser's own checks
  const [choice, setChoice] = useState<DateOrderChoice>('auto')
  const [phase, setPhase] = useState<Phase>({ status: 'editing' })
  const inputRef = useRef<HTMLInputElement>(null)
  const headingRef = useRef<HTMLHeadingElement>(null) // the answer's heading: focused when it appears
  const statusRef = useRef<HTMLDivElement>(null) // "Importing…", what went wrong or what changed; focused too
  const uploadRequest = useRef<AbortController | null>(null)

  // Leaving the page cancels an upload that is still running.
  useEffect(() => () => uploadRequest.current?.abort(), [])

  const uploading = phase.status === 'uploading'
  const problem = phase.status === 'problem' ? phase.problem : null

  // Without this, choosing the same file again would not fire "change".
  function clearFileInput() {
    if (inputRef.current) inputRef.current.value = ''
  }

  function chooseFile(chosen: File) {
    setFile(chosen)
    setFileProblem(chatFileProblem(chosen))
    setPhase({ status: 'editing' })
  }

  function removeFile() {
    setFile(null)
    setFileProblem(null)
    setPhase({ status: 'editing' })
    clearFileInput()
    inputRef.current?.focus()
  }

  function chooseDateOrder(value: DateOrderChoice) {
    setChoice(value)
    if (problem) setPhase({ status: 'editing' }) // that message was about the previous attempt
  }

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (uploading) return // one upload at a time
    if (!file || fileProblem) {
      if (!file) setFileProblem(NO_FILE_MESSAGE)
      inputRef.current?.focus()
      return
    }
    void check(file, choice)
  }

  /** Upload the file and let the server decide: it imports, or asks first. */
  async function check(chosen: File, dateChoice: DateOrderChoice) {
    const controller = new AbortController()
    uploadRequest.current = controller
    // The Import button is disabled while uploading, so focus moves to the message saying so.
    flushSync(() => setPhase({ status: 'uploading' }))
    statusRef.current?.focus()

    const outcome = await uploadChat(chosen, dateChoice, controller.signal)
    if (outcome.kind === 'cancelled' || uploadRequest.current !== controller) return // nobody is waiting
    show(outcome, chosen, dateChoice)
  }

  /** Answer the server's question with one of its own choices: the same file and date order again. */
  async function confirm(question: Question, picked: ImportChoice) {
    if (!file || question.sending) return // one confirmation at a time
    const controller = new AbortController()
    uploadRequest.current = controller
    // The choices are disabled while it is sent, so focus moves to the message saying so.
    flushSync(() => setPhase({ ...question, sending: picked }))
    statusRef.current?.focus()

    const outcome = await uploadChat(file, question.choice, controller.signal, confirmationFor(question.result, picked))
    if (outcome.kind === 'cancelled' || uploadRequest.current !== controller) return
    show(outcome, file, question.choice)
  }

  function show(outcome: Exclude<ImportOutcome, { kind: 'cancelled' }>, sent: File, dateChoice: DateOrderChoice) {
    const kept = fileAfter(outcome, sent)
    if (!kept) clearFileInput()
    flushSync(() => {
      setFile(kept)
      setPhase(phaseFor(outcome, dateChoice))
    })
    // What was there has just been replaced: focus the new answer's heading, or the message.
    if (outcome.kind === 'imported' || outcome.kind === 'question') headingRef.current?.focus()
    else statusRef.current?.focus()
  }

  /** Cancel a question: nothing is imported, and the file and date order stay chosen. */
  function backToForm() {
    flushSync(() => setPhase({ status: 'editing' }))
    inputRef.current?.focus()
  }

  function checkAgain() {
    if (file) void check(file, choice)
    else backToForm()
  }

  function startOver() {
    flushSync(() => {
      setFile(null)
      setFileProblem(null)
      setChoice('auto')
      setPhase({ status: 'editing' })
    })
    inputRef.current?.focus()
  }

  return (
    <section className="workspace import-page" aria-labelledby="import-title">
      <div className="section-heading">
        <div>
          <p className="eyebrow">IMPORT</p>
          <h1 id="import-title">Import a WhatsApp chat</h1>
          <p>
            The chat is read once and saved as messages. The file itself is not kept. To bring a chat up to date,
            import its latest export: only the new messages are added.
          </p>
        </div>
        <div className="conversation-header-actions">
          <Link className="secondary-button" to="/imports">
            Import history
          </Link>
        </div>
      </div>

      {phase.status === 'imported' ? (
        <ImportSummary result={phase.result} choice={phase.choice} headingRef={headingRef} onStartOver={startOver} />
      ) : phase.status === 'question' ? (
        <ImportQuestion
          question={phase}
          fileName={file?.name ?? ''}
          headingRef={headingRef}
          statusRef={statusRef}
          onChoose={(picked) => void confirm(phase, picked)}
          onCancel={backToForm}
        />
      ) : phase.status === 'stale' ? (
        <div ref={statusRef} className="status-card status-card-error import-outcome" tabIndex={-1}>
          <p>
            <strong>Nothing was imported.</strong>
          </p>
          <p>{phase.message}</p>
          <div className="import-actions">
            <button type="button" className="analyze-button" onClick={checkAgain}>
              Check again
            </button>
            <button type="button" className="secondary-button" onClick={backToForm}>
              Cancel
            </button>
          </div>
        </div>
      ) : (
        <form className="import-form" onSubmit={submit}>
          <p className="input-label">WhatsApp export</p>
          <p id="import-file-hint" className="import-hint">
            In WhatsApp, open the chat and choose Export chat, then Without media. Choose the .txt file it
            creates (up to 5 MB).
          </p>
          <div className="import-picker">
            <input
              ref={inputRef}
              id="import-file"
              className="visually-hidden import-file-input"
              type="file"
              accept=".txt,text/plain"
              disabled={uploading}
              aria-describedby={fileProblem ? 'import-file-hint import-file-problem' : 'import-file-hint'}
              aria-invalid={fileProblem ? true : undefined}
              onClick={(event) => {
                event.currentTarget.value = '' // choosing the same file again (e.g. once it changed) still counts
              }}
              onChange={(event) => {
                const chosen = event.currentTarget.files?.[0]
                if (chosen) chooseFile(chosen) // nothing chosen (the dialog was cancelled): keep the current file
              }}
            />
            <label htmlFor="import-file" className="secondary-button import-file-button">
              {file ? 'Choose a different file' : 'Choose a .txt file'}
            </label>
            {file && (
              <p className="import-chosen">
                <span className="import-chosen-name">{file.name}</span>
                <span className="import-chosen-size">{formatFileSize(file.size)}</span>
                <button
                  type="button"
                  className="text-button"
                  aria-label={`Remove ${file.name}`}
                  disabled={uploading}
                  onClick={removeFile}
                >
                  Remove
                </button>
              </p>
            )}
          </div>
          {fileProblem && (
            <p id="import-file-problem" className="import-problem" role="alert">
              {fileProblem}
            </p>
          )}

          <fieldset className="import-order" disabled={uploading} aria-describedby="import-order-hint">
            <legend className="input-label">Date order</legend>
            <p id="import-order-hint" className="import-hint">
              Leave this on automatic unless the dates come out wrong.
            </p>
            {DATE_ORDER_CHOICES.map(({ value, label }) => (
              <label key={value} className="import-order-option">
                <input
                  type="radio"
                  name="date-order"
                  value={value}
                  checked={choice === value}
                  onChange={() => chooseDateOrder(value)}
                />
                {label}
              </label>
            ))}
          </fieldset>

          {/* No live region or role="alert" on these: focus moves to them, and screen readers read them then */}
          {uploading && file && (
            <div ref={statusRef} className="status-card import-outcome" tabIndex={-1}>
              {`Importing “${file.name}”...`}
            </div>
          )}
          {problem && <ImportProblem problem={problem} messageRef={statusRef} />}

          <button type="submit" className="analyze-button" disabled={uploading}>
            {uploading ? 'Importing...' : problem?.kind === 'failed' ? 'Try again' : 'Import chat'}
          </button>
        </form>
      )}
    </section>
  )
}

function phaseFor(outcome: Exclude<ImportOutcome, { kind: 'cancelled' }>, choice: DateOrderChoice): Phase {
  switch (outcome.kind) {
    case 'imported':
      return { status: 'imported', result: outcome.result, choice }
    case 'question':
      return { status: 'question', result: outcome.result, choice, sending: null }
    case 'stale':
      return { status: 'stale', message: outcome.message }
    default:
      return { status: 'problem', problem: outcome }
  }
}

function ImportProblem({ problem, messageRef }: { problem: Problem; messageRef: RefObject<HTMLDivElement | null> }) {
  return (
    <div ref={messageRef} className="status-card status-card-error import-outcome" tabIndex={-1}>
      <p>{problem.message}</p>
      {problem.kind === 'duplicate' && (
        <p>
          <Link to="/conversations">Go to your conversations</Link>
        </p>
      )}
    </div>
  )
}

type ImportQuestionProps = {
  question: Question
  fileName: string
  headingRef: RefObject<HTMLHeadingElement | null>
  statusRef: RefObject<HTMLDivElement | null>
  onChoose: (choice: ImportChoice) => void
  onCancel: () => void
}

/** The server's question. Only the server's own choices are offered; Cancel sends nothing. */
function ImportQuestion({ question, fileName, headingRef, statusRef, onChoose, onCancel }: ImportQuestionProps) {
  const { result, sending } = question
  const examples = result.identical_examples
  const skipped = result.counts.skipped ?? 0
  const mayDuplicate = result.choices.some((choice) => choice.action === 'append_including_identical')

  return (
    <div className="import-summary import-question">
      <h2 ref={headingRef} tabIndex={-1}>
        {questionTitle(result)}
      </h2>
      <p className="import-summary-text">{questionText(result)}</p>
      <ul className="conversation-stats import-question-counts">
        {questionCounts(result).map((line) => (
          <li key={line}>{line}</li>
        ))}
      </ul>
      {examples.length > 0 && (
        <div className="import-examples">
          <h3>{skipped > examples.length ? `The first ${examples.length} that look identical` : 'What looks identical'}</h3>
          <ul>
            {examples.map((message, index) => (
              <li key={index}>
                <span className="import-example-meta">{`${formatWallClock(message.sent_at)} · ${message.sender ?? 'System message'}`}</span>
                <span className="import-example-text">{message.content}</span>
              </li>
            ))}
          </ul>
        </div>
      )}
      {mayDuplicate && (
        <p className="conversation-warning">
          <span aria-hidden="true">⚠ </span>
          If they are the same messages, adding them makes them appear twice. Duplicates can only be removed by
          deleting the conversation and importing it again.
        </p>
      )}
      <div className="import-actions">
        {result.choices.map((choice, index) => (
          <button
            key={`${choice.action}-${choice.conversation?.id ?? 'new'}`}
            type="button"
            className={index === 0 ? 'analyze-button' : 'secondary-button'}
            disabled={sending !== null}
            onClick={() => onChoose(choice)}
          >
            {choiceLabel(choice, result)}
          </button>
        ))}
        <button type="button" className="secondary-button" disabled={sending !== null} onClick={onCancel}>
          Cancel
        </button>
      </div>
      {sending && (
        <div ref={statusRef} className="status-card import-outcome" tabIndex={-1}>
          {`Importing “${fileName}”...`}
        </div>
      )}
    </div>
  )
}

type ImportSummaryProps = {
  result: ImportResult
  choice: DateOrderChoice
  headingRef: RefObject<HTMLHeadingElement | null>
  onStartOver: () => void
}

function ImportSummary({ result, choice, headingRef, onStartOver }: ImportSummaryProps) {
  const { conversation, detected_date_order: order, date_order_ambiguous: ambiguous, warnings } = result
  const skipped = result.skipped_line_count
  const created = result.status === 'created'
  const how =
    choice !== 'auto'
      ? 'as you chose'
      : ambiguous
        ? 'assumed, because the dates fit either order'
        : 'detected from the dates'
  const otherOrder = order === 'day_first' ? 'month_first' : 'day_first'

  return (
    <div className="import-summary">
      <h2 ref={headingRef} tabIndex={-1}>
        {resultTitle(result)}
      </h2>
      {conversation && (
        <ul className="conversation-stats">
          <li>{formatCount(conversation.message_count, 'message')}</li>
          <li>{formatDateRange(conversation.first_message_at, conversation.last_message_at)}</li>
          <li>{`${sourceLabel(conversation.source)}: ${conversation.original_filename}`}</li>
        </ul>
      )}
      {result.status === 'unchanged' && (
        <p className="import-summary-text">
          {result.reason === 'older_export'
            ? 'This export ends before the conversation does, so it has nothing new to add.'
            : 'Every message in this export is already in the conversation, so nothing was added.'}
        </p>
      )}
      {appendedNotes(result).map((note) => (
        <p key={note} className="import-summary-text">
          {note}
        </p>
      ))}
      {created && (
        <p className="import-summary-text">
          Date order: {dateOrderLabel(order)}, {how}.
        </p>
      )}
      {created && ambiguous && (
        <p className="conversation-warning">
          <span aria-hidden="true">⚠ </span>
          If the dates look wrong, delete this conversation first, then import the file again choosing{' '}
          {dateOrderLabel(otherOrder)}.
        </p>
      )}
      {skipped > 0 && (
        <p className="import-summary-text">
          {formatCount(skipped, 'line')} could not be read as messages and {skipped === 1 ? 'was' : 'were'}{' '}
          skipped.
        </p>
      )}
      {warnings.length > 0 && (
        <div className="import-warnings">
          <h3>Notes from the import</h3>
          <ul>
            {warnings.map((warning, index) => (
              <li key={index}>{warning}</li>
            ))}
          </ul>
        </div>
      )}
      <div className="import-actions">
        {conversation && (
          <Link className="analyze-button" to={`/conversations/${conversation.id}`}>
            Open conversation
          </Link>
        )}
        <Link className="secondary-button" to="/conversations">
          View your conversations
        </Link>
        <button type="button" className="secondary-button" onClick={onStartOver}>
          Import another chat
        </button>
      </div>
    </div>
  )
}
