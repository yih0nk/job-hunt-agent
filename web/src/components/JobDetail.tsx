import { useCallback, useEffect, useRef, useState } from 'react'
import { api, explain, type ApiError, type AppState, type FitScore, type Job, type Profile, type RunEvent, type Status, type Tailored } from '../api'
import Outreach from './Outreach'
import Receipts from './Receipts'
import Trace from './Trace'
import { addEvents } from '../agents'
import { needsModel } from '../setup'
import { ago, Avatar, copy, Cost, ErrorBox, LoadError, ResumePreview, Spinner, StatusPill, Sticker, useToast } from '../ui'

const PARTS: [keyof FitScore, string][] = [
  ['role_fit', 'Role fit'], ['skills', 'Skills'], ['eligibility', 'Eligibility'], ['level', 'Level'], ['preferences', 'Preferences'],
]
const CURRENT_LABEL: Partial<Record<Status, string>> = {
  new: 'Unscored', scored: 'Low fit', ineligible: 'Ineligible', drafting: 'Drafting…', drafted: 'Ready to submit',
}
const COST_LABEL: Record<string, string> = {
  score: 'scoring', tailor: 'resume', answers: 'answers', 'agent:matcher': 'Matcher', 'agent:applier': 'Applier',
}
// What the user can move a role to. "Applied" and later are only ever set here, by hand.
const MOVES: [Status, string][] = [
  ['review', 'In inbox'], ['applied', 'Applied'], ['interviewing', 'Interviewing'], ['offer', 'Offer'],
  ['rejected', 'Rejected'], ['archived', 'Archived'],
]

export default function JobDetail({ id, tick = 0, state, onChange, onDrafted }: {
  id: string; tick?: number; state: AppState; onChange: () => void; onDrafted?: (j: Job) => void
}) {
  const [job, setJob] = useState<Job | null>(null)
  const [busy, setBusy] = useState<'' | 'score'>('')
  const [error, setError] = useState<string | ApiError | null>(null)   // the last failed action; stays until dismissed
  const [loadError, setLoadError] = useState<string | null>(null)   // the last fetch of this role failed
  const [toast, showToast] = useToast()

  const reload = useCallback(() => api.job(id).then(j => { setJob(j); setLoadError(null) })
    .catch(e => setLoadError((e as Error).message)), [id])
  useEffect(() => { setJob(null); setError(null); setLoadError(null); void reload() }, [id, reload])
  useEffect(() => { if (tick) void reload() }, [tick, reload])
  // Poll while a background draft is running.
  useEffect(() => {
    if (job?.status !== 'drafting') return
    const t = window.setInterval(async () => {
      try {
        const j = await api.job(id)
        setJob(j); setLoadError(null)
        if (j.status !== 'drafting') { onChange(); if (j.package) showToast('Package ready') }
      } catch (e) { setLoadError((e as Error).message) }
    }, 3000)
    return () => window.clearInterval(t)
  }, [job?.status, id, onChange, showToast])
  // A late answer to a save must not replace the role now on screen.
  const put = useCallback((j: Job) => setJob(cur => (cur?.id === j.id ? j : cur)), [])

  const loadFailed = loadError && <LoadError what="this role" error={loadError} onRetry={() => { setLoadError(null); void reload() }} />
  if (!job) return <div className="detail-inner">{loadFailed || <Spinner />}</div>

  const score = async () => {
    setBusy('score'); setError(null)
    try { setJob(await api.score(job.id)); onChange() } catch (e) { setError(explain("Couldn't score this role.", e)) } finally { setBusy('') }
  }
  const draft = async () => {
    setError(null)
    try {
      const j = await api.draftLater(job.id)
      setJob(j); onDrafted?.(j); onChange()
    } catch (e) { setError(explain("Couldn't start drafting.", e)) }
  }
  const setStatus = async (status: Status) => {
    setError(null)
    try {
      setJob(await api.patchJob(job.id, { status })); onChange()
      showToast(status === 'applied' ? 'Marked applied. Nice.' : 'Moved')
    } catch (e) { setError(`Couldn't move this role. ${(e as Error).message}`) }
  }
  const link = job.resolved_url || job.url
  const fit = job.score_detail
  const drafting = job.status === 'drafting'
  const off = !state.can_score && !state.can_draft ? 'scoring and drafting' : !state.can_score ? 'scoring' : !state.can_draft ? 'drafting' : ''
  const statusOptions = MOVES.some(([s]) => s === job.status) ? MOVES
    : [[job.status, CURRENT_LABEL[job.status] ?? job.status] as [Status, string], ...MOVES]

  return (
    <div className="detail-inner stack" style={{ gap: 18 }}>
      <div className="hero">
        <Avatar name={job.company} url={job.resolved_url || job.url} size="lg" />
        <div className="grow" style={{ minWidth: 0 }}>
          <h1>{job.title}</h1>
          <div className="muted" style={{ marginTop: 3 }}>
            <b style={{ color: 'var(--text)' }}>{job.company}</b>
            {' · '}{[job.location, ago(job.age_days), job.source].filter(Boolean).join(' · ')}
          </div>
        </div>
        <Sticker score={job.score} ineligible={job.status === 'ineligible'} size="lg" />
      </div>

      {fit && <p className="summary">{fit.ineligible ? `Ineligible: ${fit.gate}` : fit.summary}</p>}
      {fit?.no_jd && (
        <div className="note small row">
          <span className="grow">This score came from the job title alone; the description couldn't be fetched at the time.
            {(job.description?.length ?? 0) > 200 ? ' It has the description now.' : ''}</span>
          <button className="btn small" disabled={!!busy || !state.can_score} onClick={score}>{busy === 'score' ? <Spinner /> : 'Re-score'}</button>
        </div>
      )}

      <div className="statusbar">
        <StatusPill status={job.status} />
        <select value={job.status} onChange={e => setStatus(e.target.value as Status)} aria-label="Move to">
          {statusOptions.map(([s, label]) => <option key={s} value={s}>{label}</option>)}
        </select>
        <span className="grow" />
        {link && <a className="btn" href={link} target="_blank" rel="noreferrer">Posting ↗</a>}
        <button className="btn" onClick={() => document.querySelector('.outreach')?.scrollIntoView({ behavior: 'smooth', block: 'start' })}>
          Reach out</button>
        <button className="btn" disabled={!!busy || drafting || !state.can_score} onClick={score}>
          {busy === 'score' ? <><Spinner /> Scoring…</> : fit ? 'Re-score' : 'Score fit'}</button>
        <button className="btn pop" disabled={drafting || job.status === 'ineligible' || !state.can_draft} onClick={draft}>
          {drafting ? <><Spinner /> Drafting…</> : job.package ? 'Redraft' : 'Draft package'}</button>
      </div>
      {off && <div className="small muted">{needsModel(off)}</div>}
      {loadFailed}
      <ErrorBox error={error} onDismiss={() => setError(null)} />
      {job.last_error && !drafting && <div className="note small">Last error: {job.last_error}</div>}

      {job.package ? (
        <div className="pkg">
          <ResumePanel job={job} onSaved={setJob} />
          <AnswersPanel job={job} onSaved={put} />
        </div>
      ) : (
        <div className="empty-card">
          {drafting ? (
            <><h2><Spinner /> Drafting your package</h2>
              <p className="muted">Tailoring a one-page resume and drafting answers. About a minute or two. You can keep browsing.</p></>
          ) : (
            <><h2>No package yet</h2>
              <p className="muted" style={{ marginBottom: 14 }}>Draft a one-page resume tailored to this role, plus answers to its
                application questions. Every line comes from your real experience, and nothing is submitted.</p>
              <button className="btn pop" disabled={job.status === 'ineligible' || !state.can_draft} onClick={draft}>Draft package</button></>
          )}
        </div>
      )}

      <Outreach job={job} hasKey={state.has_key} onUpdate={setJob} />

      {fit && (
        <details className="fold" open={!job.package}>
          <summary>Why it scored {job.score ?? '–'}</summary>
          <div className="fold-body">
            <div className="bars">
              {PARTS.map(([k, label]) => {
                const s = fit[k] as { score: number; reason: string }
                return (
                  <div key={k} style={{ display: 'contents' }}>
                    <span className="small" style={{ fontWeight: 700 }}>{label}</span>
                    <div className="bar"><div className={s.score >= 75 ? '' : s.score >= 55 ? 'mid' : 'lo'} style={{ width: `${s.score}%` }} /></div>
                    <span className="small mono" style={{ textAlign: 'right' }}>{s.score}</span>
                    <div className="reason">{s.reason}</div>
                  </div>
                )
              })}
            </div>
            {fit.missing.length > 0 && (
              <div className="row" style={{ marginTop: 8, gap: 5 }}>
                <span className="small" style={{ fontWeight: 700 }}>Missing</span>
                {fit.missing.map(m => <span key={m} className="chip orange">{m}</span>)}
              </div>
            )}
          </div>
        </details>
      )}

      <details className="fold">
        <summary>Job description</summary>
        <div className="fold-body">
          {(job.description?.trim().length ?? 0) > 200 ? <div className="jd">{job.description}</div>
            : <p className="muted">Couldn't fetch this posting's description{link ? <>. <a href={link} target="_blank" rel="noreferrer">Read it on the posting ↗</a></> : '.'}</p>}
        </div>
      </details>

      <RoleActivity key={job.id} id={job.id} live={drafting || state.progress.running} tick={tick} open={drafting} />

      <Notes job={job} />
      {!!job.cost?.total && (
        <p className="small muted">Spent on this role: <Cost usd={job.cost.total} approx={job.cost.estimated} /> (
          {Object.entries(job.cost.by_kind).map(([k, v], i) => (
            <span key={k}>{i > 0 && ' · '}{COST_LABEL[k] ?? k} <Cost usd={v} approx={job.cost!.estimated} /></span>))})
          {job.cost.estimated && ' "~" marks an approximate amount: a model with no listed price was counted at the highest listed price.'}</p>
      )}
      {toast}
    </div>
  )
}

function ResumePanel({ job, onSaved }: { job: Job; onSaved: (j: Job) => void }) {
  const pkg = job.package!
  const [t, setT] = useState<Tailored>(pkg.tailored)
  const [bank, setBank] = useState<Profile | null>(null)
  const [mode, setMode] = useState<'preview' | 'receipts' | 'edit'>('preview')
  const editing = mode === 'edit'
  const [bust, setBust] = useState(pkg.created)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [bankError, setBankError] = useState<string | null>(null)
  useEffect(() => { setT(pkg.tailored); setBust(pkg.created) }, [pkg])
  useEffect(() => {
    if (editing && !bank && !bankError) api.profile().then(setBank, e => setBankError((e as Error).message))
  }, [editing, bank, bankError])
  const title = (entryId: string) => bank?.experience.find(e => e.id === entryId)?.title ?? entryId
  const changed = pkg.tailored.warnings?.length ?? 0

  const save = async () => {
    setBusy(true); setError(null)
    try { const j = await api.saveTailored(job.id, t); onSaved(j); setBust(Date.now()); setMode('preview') }
    catch (e) { setError(`Couldn't re-render the resume; your edits are still here. ${(e as Error).message}`) } finally { setBusy(false) }
  }
  const fill = async () => {
    setBusy(true); setError(null)
    try { const j = await api.fill(job.id); onSaved(j); setBust(Date.now()) }
    catch (e) { setError(`Couldn't fill the page. ${(e as Error).message}`) } finally { setBusy(false) }
  }
  return (
    <div className="stack" style={{ gap: 10 }}>
      <div className="panel-title">
        <h2>Resume</h2>
        {pkg.pages > 1 ? <span className="chip red">{pkg.pages} pages</span> : <span className="chip mint">1 page</span>}
        <span className="grow" />
        <button className="btn small" disabled={busy} title="Add back unused lines from your profile until the page is full. Free, no AI call."
          onClick={fill}>
          {busy ? <Spinner /> : 'Fill page'}</button>
        <a className="btn small" href={api.pdfUrl(job.id, bust)} target="_blank" rel="noreferrer">PDF ↗</a>
      </div>
      <ErrorBox error={error} onDismiss={() => setError(null)} />
      <div className="tabs" style={{ marginTop: 0 }}>
        {(['preview', 'receipts', 'edit'] as const).map(m => (
          <button key={m} className={mode === m ? 'on' : ''} onClick={() => { if (m === 'edit') setT(pkg.tailored); setMode(m) }}>
            {m === 'preview' ? 'Preview' : m === 'receipts' ? 'Receipts' : 'Edit'}
            {m === 'receipts' && changed > 0 && (
              <span className="chip orange" style={{ marginLeft: 6 }}
                title="The no-fabrication check replaced or dropped something the model wrote. Receipts lists each change.">{changed} changed by check</span>
            )}</button>
        ))}
      </div>
      {pkg.tailored.notes.length > 0 && (
        <div className="note small">
          <ul style={{ margin: 0, paddingLeft: 18 }}>{pkg.tailored.notes.map((n, i) => <li key={i}>{n}</li>)}</ul></div>
      )}
      {editing && bankError && (
        <LoadError what="your profile, so entries below show ids instead of titles" error={bankError} onRetry={() => setBankError(null)} />
      )}
      {mode === 'receipts' ? <Receipts tailored={pkg.tailored} /> : editing ? (
        <div className="card stack">
          <label className="field">Headline<input value={t.headline} onChange={e => setT({ ...t, headline: e.target.value })} /></label>
          {t.entries.map((en, i) => (
            <div key={en.entry_id}>
              <b>{title(en.entry_id)}</b>
              {en.bullets.map((b, k) => (
                <div className="bullet-edit" key={k} style={{ marginTop: 6 }}>
                  <textarea rows={2} style={{ minHeight: 0 }} value={b} onChange={e => {
                    const entries = [...t.entries]
                    const bullets = [...en.bullets]; bullets[k] = e.target.value
                    entries[i] = { ...en, bullets }; setT({ ...t, entries })
                  }} />
                  <button className="btn small" aria-label="Remove bullet" onClick={() => {
                    const entries = [...t.entries]
                    entries[i] = { ...en, bullets: en.bullets.filter((_, x) => x !== k), source_bullet_ids: en.source_bullet_ids.filter((_, x) => x !== k) }
                    setT({ ...t, entries: entries.filter(e => e.bullets.length) })
                  }}>×</button>
                </div>
              ))}
            </div>
          ))}
          <div><button className="btn primary" disabled={busy} onClick={save}>{busy ? <Spinner /> : 'Re-render'}</button></div>
        </div>
      ) : (
        <ResumePreview pages={pkg.pages} src={page => api.pngUrl(job.id, page, bust)} />
      )}
    </div>
  )
}

function AnswersPanel({ job, onSaved }: { job: Job; onSaved: (j: Job) => void }) {
  const pkg = job.package!
  const [answers, setAnswers] = useState(pkg.answers.answers.map(a => a.answer))
  const [savedQ, setSavedQ] = useState<Set<number>>(new Set())
  const [copied, setCopied] = useState<number | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [saving, setSaving] = useState<'' | 'saving' | 'saved' | 'failed'>('')
  const [saveError, setSaveError] = useState<string | null>(null)
  // A refreshed copy from the server replaces a box's text only where that box has no unsaved edit.
  const [seen, setSeen] = useState(pkg)
  if (seen !== pkg) {
    setSeen(pkg)
    const was = seen.answers.answers, now = pkg.answers.answers
    const same = seen.created === pkg.created && was.length === now.length && now.every((a, i) => a.question === was[i].question)
    setAnswers(now.map((a, i) => (same && answers[i] !== was[i].answer ? answers[i] : a.answer)))
    if (!same) { setSaving(''); setSaveError(null) }   // a new draft: the old edits belong to answers that are gone
  }
  // What a save needs, read when it runs: it may be queued behind another, or run as this panel closes.
  const latest = useRef({ answers, pkg, id: job.id, onSaved })
  useEffect(() => { latest.current = { answers, pkg, id: job.id, onSaved } })
  const queue = useRef(Promise.resolve())
  const save = useCallback(() => {
    // One request at a time: each sends the whole set, so two in flight could land out of order.
    queue.current = queue.current.then(async () => {
      const { answers, pkg, id, onSaved } = latest.current
      const set = pkg.answers
      if (set.answers.every((a, i) => a.answer === answers[i])) return
      setSaving('saving'); setSaveError(null)
      try {
        const j = await api.saveAnswers(id, { answers: set.answers.map((a, i) => ({ ...a, answer: answers[i] })), gaps: set.gaps })
        if (j.package) latest.current = { ...latest.current, pkg: j.package }
        onSaved(j); setSaving('saved')
      } catch (e) {
        setSaving('failed')
        setSaveError(`Couldn't save your edits to these answers; they are still in the boxes. ${(e as Error).message}`)
      }
    })
  }, [])
  useEffect(() => save, [save])   // on leaving this role, save what a blur hasn't
  const dirty = pkg.answers.answers.some((a, i) => a.answer !== answers[i])
  return (
    <div className="stack" style={{ gap: 10 }}>
      <div className="panel-title">
        <h2>Answers</h2>
        <span className={`chip ${pkg.questions_source === 'ats' ? 'mint' : ''}`}>
          {pkg.questions_source === 'ats' ? "posting's real questions" : 'common questions'}</span>
        <span className="grow" />
        <span className="saved-note" role="status">
          {saving === 'saving' ? 'Saving…' : saving === 'failed' ? 'Edits not saved' : dirty ? 'Edits not saved yet' : saving === 'saved' ? 'Edits saved' : ''}</span>
      </div>
      {pkg.answers.gaps.length > 0 && (
        <div className="note small"><b>Only you can answer:</b>
          <ul style={{ margin: '4px 0 0', paddingLeft: 18 }}>{pkg.answers.gaps.map((g, i) => <li key={i}>{g}</li>)}</ul></div>
      )}
      <ErrorBox error={saveError} onRetry={save} onDismiss={() => setSaveError(null)} />
      <ErrorBox error={error} onDismiss={() => setError(null)} />
      <div className="card">
        {pkg.answers.answers.length === 0 && <p className="muted">No questions to answer for this posting.</p>}
        {pkg.answers.answers.map((a, i) => (
          <div className="answer" key={i}>
            <div className="row q"><span className="grow">{a.question}</span>
              {a.source === 'learned' && <span className="chip mint">saved</span>}</div>
            <textarea rows={Math.min(8, Math.max(2, Math.ceil(answers[i].length / 70)))} value={answers[i]}
              onChange={e => { const n = [...answers]; n[i] = e.target.value; setAnswers(n) }} onBlur={save} />
            <div className="row" style={{ marginTop: 8 }}>
              <button className="btn small" onClick={async () => {
                if (await copy(answers[i])) { setCopied(i); setError(null); window.setTimeout(() => setCopied(null), 1200) }
                else setError("Couldn't copy that answer to the clipboard. Select the text in the box and copy it by hand.")
              }}>{copied === i ? 'Copied' : 'Copy'}</button>
              {a.source !== 'learned' && (
                <button className="btn small ghost" disabled={savedQ.has(i)} onClick={async () => {
                  try {
                    await api.learn({ question: a.question, answer: answers[i] })
                    setSavedQ(new Set(savedQ).add(i)); setError(null)
                  } catch (e) { setError(`Couldn't save that answer for reuse. ${(e as Error).message}`) }
                }}>{savedQ.has(i) ? 'Saved for reuse' : 'Save for reuse'}</button>
              )}
            </div>
          </div>
        ))}
      </div>
    </div>
  )
}

/** What the agents did for this role, in runs and from the Draft button. Not shown when they did nothing. */
function RoleActivity({ id, live, tick, open }: { id: string; live: boolean; tick: number; open: boolean }) {
  const [events, setEvents] = useState<RunEvent[]>([])
  const [error, setError] = useState<string | null>(null)
  const last = useRef(0)
  const pull = useCallback(async () => {
    try {
      const r = await api.jobEvents(id, last.current)
      last.current = Math.max(last.current, r.last)
      setEvents(held => addEvents(held, r.events, 'id')); setError(null)
    } catch (e) { setError((e as Error).message) }
  }, [id])
  useEffect(() => { void pull() }, [pull, tick, live])   // also once more when work on it stops
  useEffect(() => {
    if (!live) return
    const t = window.setInterval(() => { if (!document.hidden) void pull() }, 1500)
    return () => window.clearInterval(t)
  }, [live, pull])
  if (!events.length) {
    return error ? <LoadError what="what the agents did for this role" error={error} onRetry={() => { setError(null); void pull() }} /> : null
  }
  return (
    <details className="fold" open={open}>
      <summary>What the agents did for this role</summary>
      <div className="fold-body stack" style={{ gap: 10 }}>
        {error && <div className="note small" role="status">Couldn't get the latest steps, so this may be behind. {error}</div>}
        <Trace events={events} live={live} dates label="What the agents did for this role" />
      </div>
    </details>
  )
}

function Notes({ job }: { job: Job }) {
  const [notes, setNotes] = useState(job.notes)
  const [error, setError] = useState<string | null>(null)
  useEffect(() => setNotes(job.notes), [job.id, job.notes])
  const save = () => {
    if (notes === job.notes) return
    api.patchJob(job.id, { notes }).then(() => setError(null))
      .catch(e => setError(`Couldn't save your notes (they are still in the box). ${(e as Error).message}`))
  }
  return (
    <>
      <label className="field">Notes
        <textarea value={notes} placeholder="Referral, recruiter name, OA deadline…" onChange={e => setNotes(e.target.value)} onBlur={save} />
      </label>
      <ErrorBox error={error} onDismiss={() => setError(null)} />
    </>
  )
}
