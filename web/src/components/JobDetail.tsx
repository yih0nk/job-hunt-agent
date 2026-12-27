import { useCallback, useEffect, useState } from 'react'
import { api, type FitScore, type Job, type Profile, type Status, type Tailored } from '../api'
import Outreach from './Outreach'
import Receipts from './Receipts'
import { ago, Avatar, copy, ErrorBox, LoadError, money, ResumePreview, Spinner, StatusPill, Sticker, useToast } from '../ui'

const PARTS: [keyof FitScore, string][] = [
  ['role_fit', 'Role fit'], ['skills', 'Skills'], ['eligibility', 'Eligibility'], ['level', 'Level'], ['preferences', 'Preferences'],
]
const CURRENT_LABEL: Partial<Record<Status, string>> = {
  new: 'Unscored', scored: 'Low fit', ineligible: 'Ineligible', drafting: 'Drafting…', drafted: 'Ready to submit',
}
const COST_LABEL: Record<string, string> = { score: 'scoring', tailor: 'resume', answers: 'answers' }
// What the user can move a role to. "Applied" and later are only ever set here, by hand.
const MOVES: [Status, string][] = [
  ['review', 'In inbox'], ['applied', 'Applied'], ['interviewing', 'Interviewing'], ['offer', 'Offer'],
  ['rejected', 'Rejected'], ['archived', 'Archived'],
]

export default function JobDetail({ id, tick = 0, onChange, onDrafted }: {
  id: string; tick?: number; onChange: () => void; onDrafted?: (j: Job) => void
}) {
  const [job, setJob] = useState<Job | null>(null)
  const [busy, setBusy] = useState<'' | 'score'>('')
  const [error, setError] = useState<string | null>(null)           // the last failed action; stays until dismissed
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

  const loadFailed = loadError && <LoadError what="this role" error={loadError} onRetry={() => { setLoadError(null); void reload() }} />
  if (!job) return <div className="detail-inner">{loadFailed || <Spinner />}</div>

  const score = async () => {
    setBusy('score'); setError(null)
    try { setJob(await api.score(job.id)); onChange() } catch (e) { setError(`Couldn't score this role. ${(e as Error).message}`) } finally { setBusy('') }
  }
  const draft = async () => {
    setError(null)
    try {
      const j = await api.draftLater(job.id)
      setJob(j); onDrafted?.(j); onChange()
    } catch (e) { setError(`Couldn't start drafting. ${(e as Error).message}`) }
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
          <button className="btn small" disabled={!!busy} onClick={score}>{busy === 'score' ? <Spinner /> : 'Re-score'}</button>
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
        <button className="btn" disabled={!!busy || drafting} onClick={score}>
          {busy === 'score' ? <><Spinner /> Scoring…</> : fit ? 'Re-score' : 'Score fit'}</button>
        <button className="btn pop" disabled={drafting || job.status === 'ineligible'} onClick={draft}>
          {drafting ? <><Spinner /> Drafting…</> : job.package ? 'Redraft' : 'Draft package'}</button>
      </div>
      {loadFailed}
      <ErrorBox error={error} onDismiss={() => setError(null)} />
      {job.last_error && !drafting && <div className="note small">Last draft failed: {job.last_error}</div>}

      {job.package ? (
        <div className="pkg">
          <ResumePanel job={job} onSaved={setJob} />
          <AnswersPanel job={job} />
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
              <button className="btn pop" disabled={job.status === 'ineligible'} onClick={draft}>Draft package</button></>
          )}
        </div>
      )}

      <Outreach job={job} onUpdate={setJob} />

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

      <Notes job={job} />
      {!!job.cost?.total && (
        <p className="small muted">Spent on this role: {money(job.cost.total)} (
          {Object.entries(job.cost.by_kind).map(([k, v]) => `${COST_LABEL[k] ?? k} ${money(v)}`).join(' · ')})</p>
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
            {m === 'preview' ? 'Preview' : m === 'receipts' ? 'Receipts' : 'Edit'}</button>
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

function AnswersPanel({ job }: { job: Job }) {
  const pkg = job.package!
  const [answers, setAnswers] = useState(pkg.answers.answers.map(a => a.answer))
  const [savedQ, setSavedQ] = useState<Set<number>>(new Set())
  const [copied, setCopied] = useState<number | null>(null)
  const [error, setError] = useState<string | null>(null)
  useEffect(() => { setAnswers(pkg.answers.answers.map(a => a.answer)) }, [pkg])
  return (
    <div className="stack" style={{ gap: 10 }}>
      <div className="panel-title">
        <h2>Answers</h2>
        <span className={`chip ${pkg.questions_source === 'ats' ? 'mint' : ''}`}>
          {pkg.questions_source === 'ats' ? "posting's real questions" : 'common questions'}</span>
      </div>
      {pkg.answers.gaps.length > 0 && (
        <div className="note small"><b>Only you can answer:</b>
          <ul style={{ margin: '4px 0 0', paddingLeft: 18 }}>{pkg.answers.gaps.map((g, i) => <li key={i}>{g}</li>)}</ul></div>
      )}
      <ErrorBox error={error} onDismiss={() => setError(null)} />
      <div className="card">
        {pkg.answers.answers.length === 0 && <p className="muted">No questions to answer for this posting.</p>}
        {pkg.answers.answers.map((a, i) => (
          <div className="answer" key={i}>
            <div className="row q"><span className="grow">{a.question}</span>
              {a.source === 'learned' && <span className="chip mint">saved</span>}</div>
            <textarea rows={Math.min(8, Math.max(2, Math.ceil(answers[i].length / 70)))} value={answers[i]}
              onChange={e => { const n = [...answers]; n[i] = e.target.value; setAnswers(n) }} />
            <div className="row" style={{ marginTop: 8 }}>
              <button className="btn small" onClick={() => { copy(answers[i]); setCopied(i); window.setTimeout(() => setCopied(null), 1200) }}>
                {copied === i ? 'Copied' : 'Copy'}</button>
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
