import { useCallback, useEffect, useRef, useState } from 'react'
import { api, explain, type ApiError, type AppState, type Job, type Status } from '../api'
import JobDetail from '../components/JobDetail'
import { needsModel } from '../setup'
import { Avatar, CapLink, ErrorBox, Field, JobChips, Kbd, LoadError, Spinner, Sticker, useHotkeys, useToast } from '../ui'

const TABS: [string, Status[]][] = [
  ['Good fit', ['review']],
  ['Ready', ['drafted', 'drafting']],
  ['Unscored', ['new']],
  ['Low fit', ['scored']],
  ['Ineligible', ['ineligible']],
  ['Archived', ['archived']],
]

export default function Inbox({ tick, state, onChange, onReview, startTab = 0 }: {
  tick: number; state: AppState; onChange: () => void; onReview: () => void; startTab?: number
}) {
  const counts = state.counts
  const [tab, setTab] = useState(startTab)
  const [jobs, setJobs] = useState<Job[] | null>(null)
  const [sel, setSel] = useState<string | null>(null)
  const [q, setQ] = useState('')
  const [adding, setAdding] = useState(false)
  const [loadError, setLoadError] = useState<string | null>(null)
  const [error, setError] = useState<string | ApiError | null>(null)   // the last failed action; stays until dismissed
  const [moved, setMoved] = useState<{ id: string; company: string } | null>(null)   // a role just sent to drafting
  const [toast, showToast] = useToast()
  const filterRef = useRef<HTMLInputElement>(null)
  const listRef = useRef<HTMLDivElement>(null)

  useEffect(() => setTab(startTab), [startTab])

  const load = useCallback(async () => {
    try {
      const js = await api.jobs(TABS[tab][1])
      setJobs(js); setLoadError(null)
      setSel(s => (s && js.some(j => j.id === s)) ? s : js[0]?.id ?? null)
    } catch (e) { setLoadError((e as Error).message) }
  }, [tab])
  useEffect(() => { void load() }, [load, tick])
  // Keep "drafting" rows fresh while something is drafting.
  useEffect(() => {
    if (!jobs?.some(j => j.status === 'drafting')) return
    const t = window.setInterval(load, 4000)
    return () => window.clearInterval(t)
  }, [jobs, load])

  const [rescoring, setRescoring] = useState(false)
  const noJd = (jobs ?? []).filter(j => j.score_detail?.no_jd && (j.description?.length ?? 1000) > 0)
  const shown = (jobs ?? []).filter(j => !q || `${j.company} ${j.title} ${j.location}`.toLowerCase().includes(q.toLowerCase()))
  const idx = shown.findIndex(j => j.id === sel)
  const current = idx >= 0 ? shown[idx] : null

  const move = (d: number) => {
    if (!shown.length) return
    const n = Math.max(0, Math.min(shown.length - 1, (idx < 0 ? 0 : idx) + d))
    setSel(shown[n].id); setAdding(false)
    listRef.current?.querySelectorAll('.item')[n]?.scrollIntoView({ block: 'nearest' })
  }
  // A role sent to drafting leaves every tab but Ready, so say where it went.
  const drafted = (j: Job) => {
    setError(null)
    if (TABS[tab][1].includes('drafting')) showToast(`Drafting ${j.company} in the background`)
    else setMoved({ id: j.id, company: j.company })
  }
  const draft = async () => {
    if (!current || current.status === 'drafting') return
    if (!state.can_draft) { setError(needsModel('drafting')); return }
    try {
      await api.draftLater(current.id)
      drafted(current)
      await load(); onChange()
    } catch (e) { setError(explain(`Couldn't start drafting ${current.company}.`, e)) }
  }
  const [link, setLink] = useState('')
  const [importing, setImporting] = useState(false)
  const [importError, setImportError] = useState<Error | null>(null)
  const importLink = useCallback(async (raw: string) => {
    const url = raw.trim()
    if (!url || importing) return
    setImporting(true); setImportError(null)
    try {
      const j = await api.addFromUrl(url)
      setLink('')
      showToast(`Added ${j.company}. Scoring…`)
      setTab(2); setSel(j.id); onChange()
      api.score(j.id).then(() => { void load(); onChange() })
        .catch(e => setError(explain(`Added ${j.company}, but couldn't score it.`, e)))
    } catch (e) { setImportError(e as Error) } finally { setImporting(false) }
  }, [importing, onChange, showToast, load])
  // Paste a job URL anywhere in the inbox (outside a text field) to add it.
  useEffect(() => {
    const onPaste = (e: ClipboardEvent) => {
      const t = e.target as HTMLElement
      if (t && (t.tagName === 'INPUT' || t.tagName === 'TEXTAREA')) return
      const text = e.clipboardData?.getData('text') ?? ''
      if (/^https?:\/\/\S+$/.test(text.trim())) { e.preventDefault(); void importLink(text) }
    }
    window.addEventListener('paste', onPaste)
    return () => window.removeEventListener('paste', onPaste)
  }, [importLink])

  // Deliberately few: arrows to move, d to draft, r for review mode.
  useHotkeys({ ArrowDown: () => move(1), ArrowUp: () => move(-1), d: draft, r: onReview }, !adding)

  const reviewCount = counts.review ?? 0
  return (
    <div className="split">
      <div className="list" ref={listRef}>
        <div className="list-head">
          <form className="paste-link" onSubmit={e => { e.preventDefault(); void importLink(link) }}>
            <input value={link} onChange={e => { setLink(e.target.value); setImportError(null) }}
              placeholder="Paste any job link: Greenhouse, Workday, LinkedIn…" aria-label="Job link" />
            <button className="btn small pop" disabled={importing || !link.trim()}>{importing ? <Spinner /> : 'Add'}</button>
          </form>
          {importError && <div className="small" style={{ color: 'var(--red)', marginTop: 6 }}>{importError.message}{' '}
            <button className="btn link small" onClick={() => setAdding(true)}>Add by hand</button> <CapLink error={importError} link /></div>}
          {error && <div className="small" style={{ marginTop: 8 }}><ErrorBox error={error} onDismiss={() => setError(null)} /></div>}
          {moved && tab !== 1 && (
            <div className="ok small row" style={{ marginTop: 8 }} role="status">
              <span className="grow">Drafting {moved.company} in the background. It moved to the Ready tab.</span>
              <button className="btn link small" onClick={() => { setTab(1); setSel(moved.id); setAdding(false); setMoved(null) }}>Show it</button>
              <button className="btn small ghost" aria-label="Dismiss" onClick={() => setMoved(null)}>×</button>
            </div>
          )}
          <input ref={filterRef} style={{ marginTop: 8 }} placeholder="Filter roles" value={q}
            onChange={e => setQ(e.target.value)} onKeyDown={e => e.key === 'Escape' && (e.currentTarget.blur())} />
          {noJd.length > 0 && (
            <div className="note small" style={{ marginTop: 10 }}>
              {noJd.length} role{noJd.length > 1 ? 's were' : ' was'} scored from the title alone.{' '}
              <button className="btn link small" disabled={rescoring || !state.can_score}
                title={state.can_score ? undefined : needsModel('scoring')} onClick={async () => {
                setRescoring(true)
                try {
                  await api.rescore(noJd.map(j => j.id))
                  setError(null); showToast(`Re-scoring ${noJd.length} roles in the background`)
                } catch (e) { setError(explain("Couldn't start re-scoring.", e)) } finally { setRescoring(false) }
              }}>Re-score them</button>
            </div>
          )}
          {reviewCount > 0 && (
            <button className="btn pop" style={{ width: '100%', justifyContent: 'center', marginTop: 12 }} onClick={onReview}>
              Review {reviewCount} good fit{reviewCount === 1 ? '' : 's'} one by one <Kbd>r</Kbd></button>
          )}
          <div className="tabs">
            {TABS.map(([label, sts], i) => {
              const n = sts.reduce((acc, s) => acc + (counts[s] ?? 0), 0)
              return <button key={label} className={i === tab ? 'on' : ''} onClick={() => { setTab(i); setMoved(null) }}>
                {label}{n > 0 && <span className="n">{n}</span>}</button>
            })}
          </div>
        </div>
        {loadError && (
          <div style={{ padding: 14 }}>
            <LoadError what="your roles" error={loadError} onRetry={() => { setLoadError(null); void load() }} />
          </div>
        )}
        {jobs === null && !loadError && <div className="empty"><Spinner /></div>}
        {jobs !== null && !loadError && shown.length === 0 && (
          <div className="empty">{q ? 'No roles match that filter.'
            : tab === 0 ? 'No good fits waiting. Run "Find & score" in the sidebar.'
              : tab === 1 ? 'No packages yet. Press d on a role to draft one.' : 'Nothing here.'}</div>
        )}
        {!loadError && shown.map(j => (
          <div key={j.id} className={`item ${sel === j.id && !adding ? 'on' : ''}`}
            onClick={() => { setSel(j.id); setAdding(false) }}>
            <Avatar name={j.company} url={j.resolved_url || j.url} />
            <div className="grow" style={{ minWidth: 0 }}>
              <div className="t">{j.company}</div>
              <div style={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{j.title}</div>
              <JobChips job={j} />
            </div>
            <Sticker score={j.score} ineligible={j.status === 'ineligible'} />
          </div>
        ))}
        {!loadError && shown.length > 0 && (
          <div className="small muted" style={{ padding: 14, lineHeight: 2 }}>
            <Kbd>↑</Kbd> <Kbd>↓</Kbd> move · <Kbd>d</Kbd> draft · <Kbd>r</Kbd> review
          </div>
        )}
      </div>
      <div className="detail">
        {adding ? <AddJob onAdded={id => { setAdding(false); setTab(2); setSel(id); onChange() }} onCancel={() => setAdding(false)} />
          : sel ? <JobDetail id={sel} tick={tick} state={state} onChange={() => { void load(); onChange() }} onDrafted={drafted} />
            : <div className="empty">{loadError ? '' : 'Pick a role on the left.'}</div>}
      </div>
      {toast}
    </div>
  )
}

function AddJob({ onAdded, onCancel }: { onAdded: (id: string) => void; onCancel: () => void }) {
  const [f, setF] = useState({ company: '', title: '', url: '', location: '', description: '' })
  const [error, setError] = useState<string | null>(null)
  const set = (k: keyof typeof f, v: string) => setF({ ...f, [k]: v })
  const add = async () => {
    try { const j = await api.addJob(f); onAdded(j.id) } catch (e) { setError(`Couldn't add the role. ${(e as Error).message}`) }
  }
  return (
    <div className="detail-inner stack">
      <h1>Add a role</h1>
      <p className="muted">Found something outside your sources? Add it here, then score or draft it like any other role.</p>
      <div className="grid2">
        <Field label="Company"><input value={f.company} onChange={e => set('company', e.target.value)} /></Field>
        <Field label="Title"><input value={f.title} onChange={e => set('title', e.target.value)} /></Field>
        <Field label="Posting URL"><input value={f.url} onChange={e => set('url', e.target.value)} /></Field>
        <Field label="Location"><input value={f.location} onChange={e => set('location', e.target.value)} /></Field>
      </div>
      <Field label="Job description (optional)" hint="Paste it if the posting page can't be fetched, like LinkedIn.">
        <textarea rows={8} value={f.description} onChange={e => set('description', e.target.value)} />
      </Field>
      <ErrorBox error={error} onDismiss={() => setError(null)} />
      <div className="row">
        <button className="btn primary" disabled={!f.company || !f.title} onClick={add}>Add role</button>
        <button className="btn" onClick={onCancel}>Cancel</button>
      </div>
    </div>
  )
}
