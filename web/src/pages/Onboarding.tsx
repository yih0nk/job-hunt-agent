import { useState } from 'react'
import { api, explain, type ApiError, type AppState, type Preferences } from '../api'
import { ErrorBox, LoadError, Spinner } from '../ui'
import { useLoad } from '../useLoad'
import Logo from '../Logo'
import { SearchForm, SourceList } from './Search'
import { WorkAuthFields } from './Profile'

// Per million tokens, input / output. Shown so the cost tradeoff is visible when picking.
const MODELS = [
  { id: 'claude-opus-5', label: 'Claude Opus 5 · most careful · $5 / $25' },
  { id: 'claude-sonnet-5', label: 'Claude Sonnet 5 · balanced · $2 / $10' },
  { id: 'claude-haiku-4-5', label: 'Claude Haiku 4.5 · cheapest · $1 / $5' },
]
export { MODELS }

export default function Onboarding({ state, restart, onDone, onRun }: {
  state: AppState; restart?: boolean; onDone: () => void; onRun: () => Promise<void>
}) {
  const first = restart || !state.can_score ? 0 : !state.has_profile ? 1 : !state.has_sources ? 2 : 3
  const [step, setStep] = useState(first)
  const [hasKey, setHasKey] = useState(state.has_key)   // kept here because state is only polled every few seconds
  return (
    <div className="onboard">
      <div className="row" style={{ gap: 14, marginBottom: 6 }}><Logo size={56} /><h1>Set up your job search</h1></div>
      <p className="muted">Everything stays on this computer. The app finds roles, scores them against your
        background, and drafts tailored resumes and answers. You review and submit every application yourself.</p>
      <div className="steps">{[0, 1, 2, 3].map(i => <div key={i} className={i <= step ? 'on' : ''} />)}</div>
      {step === 0 && <KeyStep next={k => { setHasKey(k); setStep(1) }} />}
      {step === 1 && <ResumeStep hasKey={hasKey} next={() => setStep(2)} back={() => setStep(0)} skip={onDone} />}
      {step === 2 && <SearchStep next={() => setStep(3)} back={() => setStep(1)} />}
      {step === 3 && (
        <div className="card stack">
          <h2>You're set</h2>
          <p>The first run scans your sources and scores the newest matches. It can take a few minutes. Roles
            scoring {'>='}55 show up in your Inbox. Open one to draft a tailored package.</p>
          <div className="row">
            <button className="btn primary" onClick={async () => { await onRun(); onDone() }}>Run first scan</button>
            <button className="btn" onClick={onDone}>Skip for now</button>
          </div>
        </div>
      )}
    </div>
  )
}

function KeyStep({ next }: { next: (hasKey: boolean) => void }) {
  const [key, setKey] = useState('')
  const [model, setModel] = useState('claude-opus-5')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [hasKey, setHasKey] = useState(false)
  const [canSkip, setCanSkip] = useState(false)   // scoring runs on a local model, so setup can go on with no key
  const { error: loadError, retry } = useLoad(() => api.settings().then(s => {
    setHasKey(s.has_key); setModel(s.model); setCanSkip(s.score_provider === 'local' && !!s.local_model); return s
  }))
  const save = async () => {
    setBusy(true); setError(null)
    try {
      await api.saveSettings({ ...(key ? { api_key: key } : {}), model })
    } catch (e) { setError(`Couldn't save that. ${(e as Error).message}`); setBusy(false); return }
    try { await api.testKey(); next(true) } catch (e) {
      const why = (e as Error).message
      if (!key) { setError(`The saved key didn't pass the check. ${why}`); return }
      // Only a key that passed the check stays saved. Clearing it also clears any key it replaced.
      try {
        await api.saveSettings({ api_key: '' })
        setError(`That key didn't pass the check, so it was not kept. ${why}${hasKey ? ' The key that was saved earlier was overwritten by it and is gone too.' : ''}`)
        setHasKey(false)
      } catch (e2) {
        setError(`That key didn't pass the check, but it is still saved because removing it failed. ${why} ${(e2 as Error).message}`)
      }
    } finally { setBusy(false) }
  }
  return (
    <div className="card stack">
      <h2>1. Connect Claude</h2>
      <p className="muted">The app calls Claude with your own Anthropic API key. Create one at{' '}
        <a href="https://console.anthropic.com/settings/keys" target="_blank" rel="noreferrer">console.anthropic.com</a>.
        It's kept on this computer, in your system keychain when there is one. Roles are scored with Claude Sonnet 5 (about a cent or two
        each); the model below writes your tailored resumes and answers. Both can be changed later in Settings.</p>
      <label className="field">API key
        <input type="password" value={key} onChange={e => setKey(e.target.value)}
          placeholder={hasKey ? 'Saved. Paste a new key to replace it.' : 'sk-ant-…'} autoComplete="off" />
      </label>
      <label className="field">Model for drafting packages
        <select value={model} onChange={e => setModel(e.target.value)}>
          {MODELS.map(m => <option key={m.id} value={m.id}>{m.label}</option>)}
        </select>
      </label>
      {loadError && <LoadError what="your saved settings, so a key saved earlier doesn't show" error={loadError} onRetry={retry} />}
      <ErrorBox error={error} onDismiss={() => setError(null)} />
      {canSkip && !hasKey && (
        <p className="small muted">Scoring is set to a local model, so a key is optional. Without one, importing a
          resume file and searching for people to contact are unavailable.</p>
      )}
      <div className="row">
        <button className="btn primary" disabled={busy || (!key && !hasKey)} onClick={save}>
          {busy ? <><Spinner /> Checking…</> : 'Save & continue'}</button>
        {canSkip && !hasKey && <button className="btn" disabled={busy} onClick={() => next(false)}>Continue without a key</button>}
      </div>
    </div>
  )
}

function ResumeStep({ hasKey, next, back, skip }: { hasKey: boolean; next: () => void; back: () => void; skip: () => void }) {
  const { data: profile, setData: setProfile, error: loadError, retry } = useLoad(() => api.profile().then(p => (p.name ? p : null)))
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | ApiError | null>(null)

  const upload = async (f: File | undefined) => {
    if (!f) return
    setBusy(true); setError(null)
    try { setProfile(await api.importResume(f)) } catch (e) { setError(explain("Couldn't import that resume.", e)) } finally { setBusy(false) }
  }
  const save = async () => {
    if (!profile) return
    setError(null)
    try { await api.saveProfile(profile); next() } catch (e) { setError(`Couldn't save your profile. ${(e as Error).message}`) }
  }
  const bullets = profile?.experience.reduce((n, e) => n + e.bullets.length, 0) ?? 0
  return (
    <div className="card stack">
      <h2>2. Import your resume</h2>
      <p className="muted">Claude reads it into an experience bank: your jobs, projects, and bullets. Tailored
        resumes can only reuse and reword what's in the bank. It never invents experience. You can add more
        projects later in Profile.</p>
      {hasKey ? (
        <label className="drop">
          <input type="file" accept=".pdf,.txt,.md,.tex" onChange={e => upload(e.target.files?.[0])} />
          {busy ? <><Spinner /> Reading your resume…</> : profile ? 'Import a different resume' : 'Choose a PDF (or .txt / .md)'}
        </label>
      ) : (
        <div className="note small row">
          <span className="grow">Importing a resume file needs an Anthropic API key, and none is saved. Go back to add one
            {profile ? ', or carry on with the profile below.' : ', or leave setup and type your experience into Profile by hand.'}</span>
          {!profile && <button className="btn small" onClick={skip}>Leave setup</button>}
        </div>
      )}
      {loadError && <LoadError what="any profile you saved earlier" error={loadError} onRetry={retry} />}
      <ErrorBox error={error} onDismiss={() => setError(null)} />
      {profile && (
        <>
          <div className="ok">Found <b>{profile.name || 'no name'}</b>, {profile.education.length} school(s),{' '}
            {profile.experience.length} experience entries, {bullets} bullets.</div>
          <WorkAuthFields profile={profile} onChange={setProfile} />
        </>
      )}
      <div className="row">
        <button className="btn" onClick={back}>Back</button>
        <button className="btn primary" disabled={!profile} onClick={save}>Save & continue</button>
      </div>
    </div>
  )
}

function SearchStep({ next, back }: { next: () => void; back: () => void }) {
  const { data, setData, error: loadError, retry } = useLoad(() => Promise.all([api.prefs(), api.presets()]))
  const [error, setError] = useState<string | null>(null)
  if (!data) {
    return loadError ? (
      <div className="stack">
        <LoadError what="your search settings" error={loadError} onRetry={retry} />
        <div><button className="btn" onClick={back}>Back</button></div>
      </div>
    ) : <Spinner />
  }
  const [prefs, presets] = data
  const setPrefs = (p: Preferences) => setData([p, presets])
  const save = async () => {
    setError(null)
    try { await api.savePrefs(prefs); next() } catch (e) { setError(`Couldn't save your search. ${(e as Error).message}`) }
  }
  return (
    <div className="stack">
      <div className="card stack">
        <h2>3. What are you looking for?</h2>
        <SearchForm prefs={prefs} onChange={setPrefs} />
      </div>
      <div className="card stack">
        <h2>Where to look</h2>
        <SourceList prefs={prefs} presets={presets} onChange={setPrefs} />
      </div>
      <ErrorBox error={error} onDismiss={() => setError(null)} />
      <div className="row">
        <button className="btn" onClick={back}>Back</button>
        <button className="btn primary" disabled={!prefs.sources.some(s => s.enabled)} onClick={save}>Save & continue</button>
      </div>
    </div>
  )
}
