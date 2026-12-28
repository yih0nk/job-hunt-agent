import { useCallback, useEffect, useRef, useState } from 'react'
import { api, type AppState } from './api'
import Onboarding from './pages/Onboarding'
import Inbox from './pages/Inbox'
import Review from './pages/Review'
import Board from './pages/Board'
import RecapPage from './pages/Recap'
import ProfilePage from './pages/Profile'
import SearchPage from './pages/Search'
import SettingsPage from './pages/Settings'
import RunPage from './pages/Run'
import { ErrorBox, LoadError, money, Spinner } from './ui'
import { needsModel, OpenSettings } from './setup'
import { modeName, stageLabel } from './agents'
import Logo from './Logo'

type Page = 'inbox' | 'ready' | 'review' | 'board' | 'run' | 'recap' | 'profile' | 'search' | 'settings'

export default function App() {
  const [state, setState] = useState<AppState | null>(null)
  const [page, setPage] = useState<Page>('inbox')
  const [onboarding, setOnboarding] = useState<false | 'first' | 'restart'>(false)
  const [error, setError] = useState<string | null>(null)        // the state poll failing; clears when it recovers
  const [runError, setRunError] = useState<string | null>(null)  // a run that failed to start; stays until dismissed
  const [tick, setTick] = useState(0)   // bumps when a run finishes, so lists reload
  const loaded = useRef(false)

  const refresh = useCallback(async () => {
    try {
      const s = await api.state()
      setState(prev => {
        if (prev?.progress.running && !s.progress.running) setTick(t => t + 1)
        return s
      })
      setError(null)
      // On the first load that succeeds (it may be a retry), send an unfinished setup to onboarding.
      // Not when a saved document is unreadable: setup would write over it.
      if (!loaded.current && !s.doc_errors.length && (!s.can_score || !s.has_profile || !s.has_sources)) setOnboarding('first')
      loaded.current = true
      return s
    } catch (e) {
      setError(String((e as Error).message))
      return null
    }
  }, [])

  useEffect(() => { void refresh() }, [refresh])

  // Poll quickly while a run is going, slowly otherwise.
  useEffect(() => {
    const id = setInterval(refresh, state?.progress.running ? 1500 : 10000)
    return () => clearInterval(id)
  }, [refresh, state?.progress.running])

  const startRun = async () => {
    try {
      await api.run(true, true)
      setRunError(null)
      await refresh()
    } catch (e) {
      setRunError(`Couldn't start the run. ${(e as Error).message}`)
    }
  }

  const openSettings = useCallback(() => setPage('settings'), [])

  if (!state) {
    return (
      <div className="empty">
        {error ? <LoadError what="the app" error={error} onRetry={() => { setError(null); void refresh() }} /> : <Spinner />}
      </div>
    )
  }

  // Stays up for as long as a saved document can't be read.
  const docErrors = state.doc_errors.map(d => <ErrorBox key={d.doc} error={d.detail} />)

  if (onboarding) {
    return (
      <>
        {docErrors}
        <Onboarding state={state} restart={onboarding === 'restart'} onDone={async () => { setOnboarding(false); await refresh() }}
          onRun={startRun} />
      </>
    )
  }

  if (page === 'review') {
    return (
      <OpenSettings.Provider value={openSettings}>
        {docErrors}
        <Review canDraft={state.can_draft} onChange={refresh} onExit={() => { setPage('inbox'); setTick(t => t + 1) }} />
      </OpenSettings.Provider>
    )
  }

  const c = state.counts
  const ready = (c.drafted ?? 0) + (c.drafting ?? 0)
  const tracked = (c.applied ?? 0) + (c.interviewing ?? 0) + (c.offer ?? 0)
  const p = state.progress
  const capped = p.summary.capped ?? state.last_run?.summary?.capped
  const last = state.last_run
  const nav = (id: Page, label: string, count?: number) => (
    <button className={page === id ? 'on' : ''} onClick={() => setPage(id)}>
      {label}{!!count && <span className="count">{count}</span>}</button>
  )

  return (
    <div className="app">
      <nav className="nav">
        <div className="brand">
          <Logo />
          <div><b>Job Hunt Agent</b><small>You review. You submit.</small></div>
        </div>
        {nav('inbox', 'Inbox', c.review)}
        {nav('ready', 'Ready to submit', ready)}
        {nav('board', 'Tracker', tracked)}
        {nav('run', 'Latest run')}
        {nav('recap', 'Season recap')}
        {nav('profile', 'Profile')}
        {nav('search', 'Search & sources')}
        {nav('settings', 'Settings')}
        <div className="spacer" />
        <div className="runbar">
          {p.running ? (
            <>
              <div className="row"><Spinner /> <b>{stageLabel(p.stage)}</b>
                {p.total > 0 && <span className="muted mono">{p.done}/{p.total}</span>}</div>
              <div className="progress"><div style={{ width: `${p.total ? (100 * p.done) / p.total : 5}%` }} /></div>
              <div className="muted" style={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{p.message}</div>
              <span className="muted">{last && !last.finished ? `Running in ${modeName(last.mode)} mode. ` : ''}
                <button className="btn link small" onClick={() => setPage('run')}>{last?.mode === 'agents' ? 'Watch it work' : 'See the run'}</button></span>
            </>
          ) : (
            <>
              <button className="btn primary" onClick={startRun} disabled={!state.can_score}>Find &amp; score</button>
              {!state.can_score ? <span className="muted">{needsModel('scoring')}</span> : (
                <span className="muted">Runs in {modeName(state.run_mode)} mode.{' '}
                  <button className="btn link small" onClick={openSettings}>Change</button></span>
              )}
              {(c.new ?? 0) > 0 && <span className="muted">{c.new} found, not yet scored</span>}
              {last?.finished && (
                <span className="muted">Last run {new Date(last.finished * 1000).toLocaleString([], { month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' })}
                  {` · ${modeName(last.mode)} mode`}{typeof last.summary?.cost === 'number' && ` · ${money(last.summary.cost)}`}{' '}
                  <button className="btn link small" onClick={() => setPage('run')}>{last.mode === 'agents' ? 'See the report' : 'See what it did'}</button></span>
              )}
              {capped && (
                <div className="note">Last run stopped early. {capped}{' '}
                  <button className="btn link small" onClick={openSettings}>Open Settings</button></div>
              )}
            </>
          )}
          {!p.running && p.errors.length > 0 && (
            <details><summary className="muted">{p.errors.length} issue(s) last run</summary>
              <ul className="small" style={{ paddingLeft: 16 }}>{p.errors.map((e, i) => <li key={i}>{e}</li>)}</ul>
            </details>
          )}
        </div>
      </nav>
      <main className="main">
        <OpenSettings.Provider value={openSettings}>
          {(error || runError || docErrors.length > 0) && (
            <div className="stack" style={{ padding: 12, gap: 8 }}>
              {docErrors}
              <ErrorBox error={error} />
              <ErrorBox error={runError} onDismiss={() => setRunError(null)} />
            </div>
          )}
          {(page === 'inbox' || page === 'ready') && (
            <Inbox tick={tick} state={state} onChange={refresh} onReview={() => setPage('review')} startTab={page === 'ready' ? 1 : 0} />
          )}
          {page === 'board' && <Board tick={tick} state={state} onChange={refresh} />}
          {page === 'run' && <RunPage state={state} onChange={refresh} />}
          {page === 'recap' && <RecapPage canScore={state.can_score} />}
          {page === 'profile' && <ProfilePage hasKey={state.has_key} />}
          {page === 'search' && <SearchPage />}
          {page === 'settings' && <SettingsPage state={state} onChange={refresh} onRerunSetup={() => setOnboarding('restart')} />}
        </OpenSettings.Provider>
      </main>
    </div>
  )
}
