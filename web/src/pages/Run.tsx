import { useCallback, useContext, useEffect, useLayoutEffect, useRef, useState, type ReactNode } from 'react'
import {
  api, ApiError, EVENT_PAGE, uid, type AgentView, type AppState, type ReportRole, type RunEvent, type RunReport,
  type RunView, type Source, type SuggestedSource,
} from '../api'
import JobDetail from '../components/JobDetail'
import Trace from '../components/Trace'
import { addEvents, agentInfo, day, modeName, stageLabel, took } from '../agents'
import { needsModel, OpenSettings } from '../setup'
import { Avatar, ErrorBox, LoadError, money, Spinner, Sticker } from '../ui'
import { useLoad } from '../useLoad'

const RUN_STATUS: Record<Exclude<RunView['status'], 'none'>, [string, string]> = {
  running: ['Running', 'pink'], done: ['Finished', 'mint'], capped: ['Stopped at the spend cap', 'orange'],
  failed: ['Stopped early', 'red'], interrupted: ['Interrupted', 'orange'],
}
const KIND: Record<string, string> = { full: 'Find, score and draft', scan: 'Find and score, no packages', apply: 'One role' }
const AGENT_STATUS: Record<AgentView['status'], [string, string]> = {
  idle: ['Waiting', ''], running: ['Working', 'pink'], done: ['Done', 'mint'], failed: ['Failed', 'red'], interrupted: ['Cut off', 'orange'],
}
// "2026-12-27" as a local date; anything else is shown as it came.
function reportDay(date: string): string {
  const [y, m, d] = date.split('-').map(Number)
  return y && m && d ? new Date(y, m - 1, d).toLocaleDateString([], { month: 'short', day: 'numeric', year: 'numeric' }) : date
}
const plural = (n: number, one: string, many = one + 's') => `${n} ${n === 1 ? one : many}`

/** The latest run: live while it is going, then the daily report (agents mode) or its numbers (quick mode). */
export default function RunPage({ state, onChange }: { state: AppState; onChange: () => Promise<unknown> }) {
  const runId = state.last_run?.id ?? null
  const [view, setView] = useState<RunView | null>(null)
  const [events, setEvents] = useState<RunEvent[]>([])
  const [loadError, setLoadError] = useState<string | null>(null)     // the run couldn't be loaded
  const [traceError, setTraceError] = useState<string | null>(null)   // the run loaded, its activity didn't
  const [liveError, setLiveError] = useState<string | null>(null)     // an update failed; the page may be behind
  const [gone, setGone] = useState<number | null>(null)               // a run the app has no record of
  const [open, setOpen] = useState<string | null>(null)               // a role opened from the report
  const [attempt, setAttempt] = useState(0)
  const [now, setNow] = useState(0)                                   // when the run was last read, for "so far"
  const follow = useRef({ id: null as number | null, last: 0 })       // the run on screen, and how far its events are read
  const openSettings = useContext(OpenSettings)
  // Coming back from a role returns to the same place in the report.
  const place = useRef(0)
  const openRole = (job: string) => { place.current = document.querySelector('.main')?.scrollTop ?? 0; setOpen(job) }
  useLayoutEffect(() => { if (!open) document.querySelector('.main')?.scrollTo(0, place.current) }, [open])

  // Reads this run's events from where the last read stopped, a page at a time.
  const pull = useCallback(async (id: number) => {
    for (;;) {
      const r = await api.runEvents(id, follow.current.last)
      if (follow.current.id !== id) return
      follow.current.last = r.last
      setEvents(held => addEvents(held, r.events, 'seq'))
      if (r.events.length < EVENT_PAGE) return
    }
  }, [])

  useEffect(() => {
    let live = true
    const load = async () => {
      try {
        const v = runId === null ? await api.latestRun() : await api.runView(runId)
        if (!live) return
        follow.current = { id: v.id, last: 0 }
        setEvents([]); setView(v); setNow(Date.now() / 1000)
        setLoadError(null); setTraceError(null); setLiveError(null); setGone(null)
        // A run still going is read by the poll below.
        if (v.id !== null && v.mode === 'agents' && v.status !== 'running') {
          pull(v.id).catch(e => { if (live) setTraceError((e as Error).message) })
        }
      } catch (e) {
        if (!live) return
        if (e instanceof ApiError && e.status === 404 && runId !== null) setGone(runId)
        else setLoadError((e as Error).message)
      }
    }
    void load()
    return () => { live = false }
  }, [runId, attempt, pull])

  const id = view?.id ?? null
  const running = view?.status === 'running'
  const team = view?.mode === 'agents'
  // About once a second while the run is going and the window is visible; stops when the run does.
  useEffect(() => {
    if (!running || id === null) return
    let stop = false, busy = false
    const step = async () => {
      if (stop || busy || document.hidden) return
      busy = true
      try {
        const v = await api.runView(id)
        if (team) await pull(id)   // read after the run itself, so a finished run has its last lines
        if (stop) return
        setView(v); setNow(Date.now() / 1000); setLiveError(null)
      } catch (e) {
        if (!stop) setLiveError((e as Error).message)
      } finally { busy = false }
    }
    const timer = window.setInterval(step, 1000)
    document.addEventListener('visibilitychange', step)
    void step()
    return () => { stop = true; window.clearInterval(timer); document.removeEventListener('visibilitychange', step) }
  }, [running, id, team, pull])

  if (open) {
    return (
      <div>
        <div style={{ padding: '18px 30px 0' }}><button className="btn small" onClick={() => setOpen(null)}>← Latest run</button></div>
        <JobDetail id={open} state={state} onChange={() => { void onChange() }} />
      </div>
    )
  }

  const page = (body: ReactNode) => (
    <div className="page">
      <div className="page-head"><div><h1>Latest run</h1>
        <p>What the last run did, and what it left for you.</p></div></div>
      {body}
    </div>
  )
  const retry = () => { setLoadError(null); setAttempt(a => a + 1) }

  if (gone !== null) {
    return page(
      <div className="note row" role="alert">
        <span className="grow">Run {gone} isn't in the app's records any more.</span>
        <button className="btn small" onClick={async () => { await onChange(); setAttempt(a => a + 1) }}>Show the latest run</button>
      </div>,
    )
  }
  if (!view) return page(loadError ? <LoadError what="the latest run" error={loadError} onRetry={retry} /> : <Spinner />)
  if (view.status === 'none' || view.started === null) {
    return page(
      <div className="empty-card">
        <h2>No runs yet</h2>
        <p className="muted">{state.can_score ? `Press Find & score in the sidebar to start one. It will use ${modeName(state.run_mode)} mode.`
          : needsModel('Find & score')}</p>
      </div>,
    )
  }

  const [statusLabel, statusColour] = RUN_STATUS[view.status]
  const p = state.progress
  return page(
    <>
      <ErrorBox error={loadError && `Couldn't load the newest run, so this may be an older one. ${loadError}`} onRetry={retry} />
      <div className="card stack">
        <div className="row">
          <span className={`chip ${statusColour}`}>{statusLabel}</span>
          <h2 style={{ margin: 0 }}>{team ? 'Agents run' : 'Quick run'}</h2>
          {KIND[view.kind] && <span className="muted">{KIND[view.kind]}</span>}
          <span className="grow" />
          <span className="row">
            <span className="small muted">Started {day(view.started)}
              {running ? ` · ${took(now - view.started)} so far` : view.finished ? ` · took ${took(view.finished - view.started)}` : ''}</span>
            <span><b>{money(view.cost)}</b> <span className="small muted">{running ? 'spent so far' : 'spent'}</span></span>
          </span>
        </div>
        {running && p.running && (
          <div className="stack" style={{ gap: 6 }}>
            <div className="row"><Spinner /> <b>{stageLabel(p.stage)}</b>
              {p.total > 0 && <span className="muted mono">{p.done}/{p.total}</span>}
              <span className="muted">{p.message}</span></div>
            <div className="progress"><div style={{ width: `${p.total ? (100 * p.done) / p.total : 5}%` }} /></div>
          </div>
        )}
        {liveError && <div className="note small" role="status">Couldn't get the latest update, so this may be a few seconds behind. Trying again. {liveError}</div>}
        {view.error && <div className="error" role="alert">This run stopped before it finished. {view.error}</div>}
        {view.capped && (
          <div className="note row">
            <span className="grow">This run stopped early. {view.capped}</span>
            {openSettings && <button className="btn small" onClick={openSettings}>Open Settings</button>}
          </div>
        )}
        {view.status === 'interrupted' && (
          <div className="note">This run was cut off before it finished, most likely because the app was closed. What it found,
            scored and drafted before that is kept. Press Find &amp; score to start a new one.</div>
        )}
        {!team && (
          <p className="small muted">Quick mode does one fixed pass, so there are no agents to follow and no daily report.
            {state.can_agents ? ' Agents mode has both; you can switch to it in Settings.'
              : ' Agents mode has both, and needs an Anthropic API key with Claude doing the scoring and drafting.'}{' '}
            {openSettings && <button className="btn link small" onClick={openSettings}>Open Settings</button>}</p>
        )}
      </div>

      {!team && !running && <QuickNumbers view={view} />}
      {view.report && <Report r={view.report} onOpen={openRole} />}

      {team && (
        <div className="card">
          <div className="card-head"><h2>The team</h2><p>A lead and four agents, each with one job.</p></div>
          <div className="agents">{view.agents.map(a => <AgentTile key={a.agent} a={a} over={!running} capped={!!view.capped} />)}</div>
        </div>
      )}
      {team && (
        <div className="card">
          <div className="card-head"><h2>{running ? 'What they are doing' : 'What they did'}</h2>
            <p>{running ? 'New steps appear as they happen.' : 'Every step of this run, oldest first.'}</p></div>
          {traceError ? <LoadError what="this run's steps" error={traceError} onRetry={retry} />
            : <Trace events={events} live={running} byRole label="Steps of this run" />}
        </div>
      )}
    </>,
  )
}

function AgentTile({ a, over, capped }: { a: AgentView; over: boolean; capped: boolean }) {
  const info = agentInfo(a.agent)
  // Nothing is still working once the run has ended, whatever the last status said.
  const status = over && a.status === 'running' ? 'interrupted' : a.status
  // The spend cap ends an agent with an error, which would otherwise read as a failure of its own.
  const [label, colour] = status === 'idle' && over ? ['Not used', '']
    : status === 'failed' && capped ? ['Stopped at the cap', 'orange']
      : status === 'done' && a.failed > 0 ? [`Done, ${a.failed} failed`, 'orange'] : AGENT_STATUS[status]
  // One Matcher or Applier works on each role, so those two are counted in roles.
  const counts = info.perRole && a.started > 0
    ? [plural(a.started, 'role'), a.running > 0 && `${a.running} ${over ? 'unfinished' : 'in progress'}`, `${a.done} done`, a.failed > 0 && `${a.failed} failed`]
    : []
  return (
    <div className={`agent ${status === 'running' ? 'on' : ''}`}>
      <div className="row" style={{ justifyContent: 'space-between', flexWrap: 'nowrap' }}>
        <b>{info.name}</b>
        <span className={`chip ${colour}`}>{status === 'running' && <Spinner />}{label}</span>
      </div>
      <div className="small muted">{info.does}</div>
      {counts.length > 0 && <div className="small">{counts.filter(Boolean).join(' · ')}</div>}
      <div className="small"><b>{money(a.cost)}</b> <span className="muted">spent</span></div>
    </div>
  )
}

function Stats({ items }: { items: [string, number][] }) {
  return (
    <div className="stats">
      {items.map(([label, n]) => <div key={label} className="stat"><b>{n.toLocaleString()}</b><span className="small muted">{label}</span></div>)}
    </div>
  )
}

/** A quick run has no report: its counts come from the run's own summary. */
function QuickNumbers({ view }: { view: RunView }) {
  const s = view.summary
  const scan = (k: string) => { const v = s?.scan?.[k]; return typeof v === 'number' ? v : 0 }
  const items: [string, number][] = [
    ...(s?.scan ? [['Roles scanned', scan('scanned')], ['New', scan('new')]] as [string, number][] : []),
    ...(s?.score ? [['Scored', s.score.scored], ['Good fits', s.score.review], ['Ineligible', s.score.ineligible]] as [string, number][] : []),
    ...(typeof s?.drafted === 'number' ? [['Packages drafted', s.drafted]] as [string, number][] : []),
  ]
  if (!items.length) return null
  return (
    <div className="card stack">
      <h2 style={{ margin: 0 }}>What it did</h2>
      <Stats items={items} />
      {!!s?.score?.failed && <p className="small muted">{plural(s.score.failed, 'role')} couldn't be scored this time.</p>}
      <p className="small muted">Good fits are in your Inbox, and drafted packages are under Ready to submit.</p>
    </div>
  )
}

function RoleRow({ r, score, ineligible, note, action, onOpen }: {
  r: ReportRole; score?: number | null; ineligible?: boolean; note?: ReactNode; action: string; onOpen: (id: string) => void
}) {
  return (
    <div className="role-row">
      <Avatar name={r.company} />
      <div className="grow" style={{ minWidth: 0 }}>
        <div><b>{r.company}</b> <span className="muted">{r.role}</span></div>
        {note && <div className="small">{note}</div>}
      </div>
      {(score !== undefined || ineligible) && <Sticker score={score ?? null} ineligible={ineligible} />}
      <button className="btn small" onClick={() => onOpen(r.job_id)} aria-label={`${action}: ${r.company}, ${r.role}`}>{action}</button>
    </div>
  )
}

function Section({ title, hint, children }: { title: string; hint?: string; children: ReactNode }) {
  return (
    <div className="card">
      <div className="card-head"><h2>{title}</h2>{hint && <p>{hint}</p>}</div>
      {children}
    </div>
  )
}

/** The daily report of an agents run. A section with nothing in it is left out. */
function Report({ r, onOpen }: { r: RunReport; onOpen: (id: string) => void }) {
  const one = r.mode === 'apply'   // a run for one role scans and scores nothing
  const all: [string, number, boolean][] = [
    ['Roles scanned', r.scanned, !one], ['Passed your filters', r.passed_filters, !one], ['New', r.new, !one], ['Scored', r.scored, !one],
    ['Packages drafted', r.auto_drafted.length, true], ['To review yourself', r.review_manually.length, false],
    ['Ineligible', r.ineligible.length, false], ['Below your review line', r.below_review_line, false],
  ]
  const stats = all.filter(([, n, always]) => always || n > 0).map(([label, n]) => [label, n] as [string, number])
  return (
    <>
      <div className="card stack">
        <div className="card-head" style={{ marginBottom: 0 }}><h2>Daily report</h2><p>{reportDay(r.date)}</p></div>
        {r.summary && <p className="summary">{r.summary}</p>}
        <Stats items={stats} />
        {r.source_errors > 0 && <p className="small muted">{plural(r.source_errors, 'source')} couldn't be read.</p>}
        {r.failed_to_score > 0 && <p className="small muted">{plural(r.failed_to_score, 'role')} couldn't be scored this time.</p>}
      </div>

      {(r.action_needed.length > 0 || r.handoffs.length > 0) && (
        <Section title="For you to do" hint="Things only you can do. The app never submits anything.">
          {r.action_needed.length > 0 && <ul className="plain-list">{r.action_needed.map((a, i) => <li key={i}>{a}</li>)}</ul>}
          {r.handoffs.map(h => (
            <RoleRow key={h.job_id} r={h} action="Open role" onOpen={onOpen}
              note={<ul className="plain-list">{h.items.map((x, i) => <li key={i}>{x}</li>)}</ul>} />
          ))}
        </Section>
      )}
      {r.auto_drafted.length > 0 && (
        <Section title="Packages ready to review" hint="A tailored resume and answers for each. Check them, then submit yourself.">
          {r.auto_drafted.map(j => <RoleRow key={j.job_id} r={j} score={j.score} action="Review package" onOpen={onOpen} />)}
        </Section>
      )}
      {r.review_manually.length > 0 && (
        <Section title="Worth a look" hint="Good fits with no package yet. Open one to draft it.">
          {r.review_manually.map(j => <RoleRow key={j.job_id} r={j} score={j.score} action="Open role" onOpen={onOpen} />)}
        </Section>
      )}
      {r.ineligible.length > 0 && (
        <Section title="Ineligible" hint="Roles you can't apply to, and the reason.">
          {r.ineligible.map(j => <RoleRow key={j.job_id} r={j} ineligible note={j.gate} action="Open role" onOpen={onOpen} />)}
        </Section>
      )}
      {r.not_drafted.length > 0 && (
        <Section title="No package drafted" hint="Roles that qualified for a package but didn't get one.">
          {r.not_drafted.map(j => <RoleRow key={j.job_id} r={j} note={j.reason} action="Open role" onOpen={onOpen} />)}
        </Section>
      )}
      {r.patterns.length > 0 && (
        <Section title="Patterns" hint="What stood out across your roles and applications.">
          <ul className="plain-list">{r.patterns.map((x, i) => <li key={i}>{x}</li>)}</ul>
        </Section>
      )}
      {r.suggested_sources.length > 0 && <Suggested sources={r.suggested_sources} />}
      {r.errors.length > 0 && (
        <Section title="Problems in this run" hint="The run carried on past these.">
          <ul className="plain-list">{r.errors.map((x, i) => <li key={i}>{x}</li>)}</ul>
        </Section>
      )}
    </>
  )
}

const where = (s: { board?: string; repo?: string; url?: string }) => s.board || s.repo || s.url || ''
const sameSource = (a: Source | SuggestedSource, b: Source | SuggestedSource) =>
  a.kind === b.kind && where(a).toLowerCase() === where(b).toLowerCase()

/** Job boards the Scout found behind new roles; each can be added to the user's sources. */
function Suggested({ sources }: { sources: SuggestedSource[] }) {
  const { data: prefs, setData: setPrefs, error: loadError, retry } = useLoad(api.prefs)
  const [busy, setBusy] = useState('')
  const [error, setError] = useState<string | null>(null)
  const add = async (s: SuggestedSource) => {
    setBusy(where(s)); setError(null)
    try {
      const now = await api.prefs()   // read again, so a change made on another page isn't written over
      const next: Source = { id: uid(), kind: s.kind, name: s.name, enabled: true, board: s.board, repo: s.repo, url: s.url }
      setPrefs(now.sources.some(x => sameSource(x, s)) ? now : await api.savePrefs({ ...now, sources: [...now.sources, next] }))
    } catch (e) { setError(`Couldn't add ${s.name} to your sources. ${(e as Error).message}`) } finally { setBusy('') }
  }
  return (
    <Section title="Sources worth adding" hint="Job boards behind this run's new roles. Later runs check the ones you add.">
      {loadError && <LoadError what="your sources, so these can't be added yet" error={loadError} onRetry={retry} />}
      <ErrorBox error={error} onDismiss={() => setError(null)} />
      {sources.map(s => (
        <div className="role-row" key={`${s.kind}:${where(s)}`}>
          <Avatar name={s.company || s.name} />
          <div className="grow" style={{ minWidth: 0 }}>
            <div><b>{s.name}</b>{s.open_roles !== null && <span className="muted"> {plural(s.open_roles, 'open role')}</span>}</div>
            {s.why && <div className="small">{s.why}</div>}
          </div>
          {prefs?.sources.some(x => sameSource(x, s)) ? <span className="chip mint">In your sources</span>
            : <button className="btn small" disabled={!prefs || !!busy} onClick={() => add(s)}
              aria-label={`Add ${s.name} to your sources`}>{busy === where(s) ? <Spinner /> : 'Add source'}</button>}
        </div>
      ))}
    </Section>
  )
}
