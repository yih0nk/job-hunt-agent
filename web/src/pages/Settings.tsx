import { useEffect, useRef, useState } from 'react'
import { api, type AppState, type SettingsPatch, type SettingsView } from '../api'
import { copy, Cost, ErrorBox, Field, LoadError, money, Spinner } from '../ui'
import { useLoad } from '../useLoad'
import { agentsBlocked } from '../agents'
import { MODELS } from './Onboarding'

const KIND_LABEL: Record<string, string> = {
  score: 'Scoring roles', tailor: 'Tailoring resumes', answers: 'Drafting answers', parse: 'Importing resumes',
  'agent:lead': 'Lead agent: planning runs', 'agent:scout': 'Scout agent: finding roles', 'agent:matcher': 'Matcher agent: scoring roles',
  'agent:applier': 'Applier agent: drafting packages', 'agent:tracker': 'Tracker agent: daily reports',
}

function ModelSelect({ value, onChange }: { value: string; onChange: (v: string) => void }) {
  return (
    <select value={value} onChange={e => onChange(e.target.value)}>
      {MODELS.map(m => <option key={m.id} value={m.id}>{m.label}</option>)}
      {!MODELS.some(m => m.id === value) && <option value={value}>{value}</option>}
    </select>
  )
}

export default function SettingsPage({ state, onChange, onRerunSetup }: {
  state: AppState; onChange: () => void; onRerunSetup: () => void
}) {
  const { data: s, setData: setS, error: loadError, retry } = useLoad(api.settings)
  const { data: usage, error: usageError, retry: retryUsage } = useLoad(api.usage)
  const [key, setKey] = useState('')
  const [msg, setMsg] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [copied, setCopied] = useState(false)                       // the diagnostics report is on the clipboard
  const [diagError, setDiagError] = useState<string | null>(null)
  const errorRef = useRef<HTMLDivElement>(null)
  // Saves happen in every card, but the error shows in the first one: bring it into view.
  useEffect(() => { if (error) errorRef.current?.scrollIntoView({ block: 'nearest', behavior: 'smooth' }) }, [error])
  if (!s) return <div className="page">{loadError ? <LoadError what="your settings" error={loadError} onRetry={retry} /> : <Spinner />}</div>

  const save = async (patch: SettingsPatch) => {
    setBusy(true); setError(null); setMsg(null)
    let stored = false
    try {
      const next = await api.saveSettings(patch)
      setS(next); stored = true
      onChange()
      // The key check needs a key: with none saved (local model only) a model change is just saved.
      if (next.has_key && (patch.api_key !== undefined || patch.model || patch.score_model)) { await api.testKey(); setMsg('Key and models work.') }
      else setMsg('Saved.')
      setKey('')
    } catch (e) {
      setError(`${stored ? 'Saved, but the key check failed.' : "Couldn't save that setting."} ${(e as Error).message}`)
    } finally { setBusy(false) }
  }
  // Spend-cap changes move the progress figures, which come with the usage numbers.
  const saveCap = (patch: SettingsPatch) => save(patch).then(retryUsage)
  const diagnostics = async (deliver: (text: string) => void | Promise<void>) => {
    setCopied(false); setDiagError(null)
    try { await deliver(await api.diagnostics()) } catch (e) { setDiagError(`Couldn't get the diagnostics report. ${(e as Error).message}`) }
  }
  const saveDiagnostics = (text: string) => {
    const a = document.createElement('a')
    a.href = URL.createObjectURL(new Blob([text], { type: 'text/plain' }))
    a.download = 'job-hunt-agent-diagnostics.txt'; a.click()
    URL.revokeObjectURL(a.href)
  }
  const copyDiagnostics = async (text: string) => {
    if (await copy(text)) setCopied(true)
    else setDiagError("Couldn't copy the report to the clipboard. Use Save report instead.")
  }
  const cap = usage?.cap
  const blocked = state.can_agents ? '' : agentsBlocked(s) || 'it needs Claude for both scoring and drafting.'

  return (
    <div className="page">
      <div className="page-head"><div><h1>Settings</h1></div></div>
      <div className="card stack">
        <h2>Claude</h2>
        <Field label={`API key ${s.has_key ? `(saved, ${s.key_hint})` : '(not set)'}`}
          hint={s.has_key ? (s.key_in_keychain ? 'Stored in your system keychain.'
            : 'No system keychain available, so it is stored in the local app database.') : undefined}>
          <div className="row">
            <input className="grow" style={{ width: 'auto' }} type="password" value={key} autoComplete="off"
              onChange={e => setKey(e.target.value)} placeholder="Paste a new key to replace" />
            <button className="btn" disabled={!key || busy} onClick={() => save({ api_key: key })}>Save key</button>
          </div>
        </Field>
        <div className="grid2">
          <Field label="Scoring model" hint="Runs on every new role, so a cheaper model saves the most here.">
            <ModelSelect value={s.score_model} onChange={v => save({ score_model: v })} />
          </Field>
          <Field label="Drafting model" hint="Writes tailored resumes and answers, and imports your resume.">
            <ModelSelect value={s.model} onChange={v => save({ model: v })} />
          </Field>
          <Field label="Effort" hint="Higher effort thinks longer: more careful, costs more.">
            <select value={s.effort} onChange={e => save({ effort: e.target.value })}>
              <option value="low">Low</option><option value="medium">Medium</option><option value="high">High</option>
            </select>
          </Field>
        </div>
        {busy && <Spinner />}
        {msg && <div className="ok">{msg}</div>}
        {error && <div ref={errorRef}><ErrorBox error={error} onDismiss={() => setError(null)} /></div>}
      </div>

      <LocalModel s={s} save={save} />

      <div className="card stack">
        <div className="card-head"><h2>Run mode</h2><p>How Find &amp; score does its work.</p></div>
        <div className="stack" style={{ gap: 10 }} role="radiogroup" aria-label="Run mode">
          <label className="check top" style={state.can_agents ? undefined : { cursor: 'default' }}>
            <input type="radio" name="run-mode" checked={s.run_mode === 'agents'} disabled={busy || !state.can_agents}
              onChange={() => save({ run_mode: 'agents' })} />
            <span><b>Agents</b> <span className="muted">A lead agent and four helpers find roles, score each one, draft packages
              for the best fits and write a daily report, and you can follow every step. Costs more per run than quick mode.</span></span>
          </label>
          <label className="check top">
            <input type="radio" name="run-mode" checked={s.run_mode === 'quick'} disabled={busy}
              onChange={() => save({ run_mode: 'quick' })} />
            <span><b>Quick</b> <span className="muted">One fixed pass that scans, scores and drafts, with no step-by-step view and
              no daily report. Costs less, and it is the only mode a local model can use.</span></span>
          </label>
        </div>
        {blocked && (
          <div className="note small">Agents mode isn't available: {blocked}
            {s.run_mode === 'agents' && ' Until then, runs use quick mode.'}</div>
        )}
      </div>

      <div className="card stack">
        <h2>Automatic runs</h2>
        <Field label="Find & score new roles" hint="Only while the app is open. Each run scores up to 60 new roles.">
          <select value={s.auto_run_hours} onChange={e => save({ auto_run_hours: Number(e.target.value) })}>
            <option value={0}>Only when I click the button</option>
            <option value={3}>Every 3 hours</option>
            <option value={6}>Every 6 hours</option>
            <option value={12}>Every 12 hours</option>
            <option value={24}>Once a day</option>
          </select>
        </Field>
      </div>

      <div className="card stack">
        <h2>Spend</h2>
        {usageError ? <LoadError what="your spend" error={usageError} onRetry={retryUsage} /> : !usage ? <Spinner /> : (
          <>
            <div className="grid3">
              <div><div className="small muted">Today</div><div className="score" style={{ textAlign: 'left' }}><Cost usd={usage.today} approx={usage.estimated} /></div></div>
              <div><div className="small muted">Last 30 days</div><div className="score" style={{ textAlign: 'left' }}><Cost usd={usage.last_30_days} approx={usage.estimated} /></div></div>
              <div><div className="small muted">All time</div><div className="score" style={{ textAlign: 'left' }}><Cost usd={usage.all_time} approx={usage.estimated} /></div></div>
            </div>
            {Object.keys(usage.by_kind_30d).length > 0 && (
              <div className="bars" style={{ gridTemplateColumns: 'minmax(160px, auto) 1fr 70px' }}>
                {Object.entries(usage.by_kind_30d).map(([k, v]) => (
                  <div key={k} style={{ display: 'contents' }}>
                    <span className="small">{KIND_LABEL[k] ?? k}</span>
                    <span className="small muted">{v.calls} call{v.calls === 1 ? '' : 's'}</span>
                    <span className="small" style={{ textAlign: 'right' }}><Cost usd={v.cost} approx={usage.estimated} /></span>
                  </div>
                ))}
              </div>
            )}
            <p className="small muted">Estimated from token counts at list prices. Your Anthropic Console has the exact bill.
              {usage.estimated && ' Amounts marked "~" are approximate: at least one call used a model with no listed price, so it was counted at the highest listed price.'}</p>
          </>
        )}
        <div className="row" style={{ alignItems: 'center' }}>
          <b>Spend cap</b>
          <span className="small muted">$</span>
          <input type="number" min={0} step={0.5} style={{ width: 90 }} key={s.spend_cap_usd} defaultValue={s.spend_cap_usd || ''}
            placeholder="no cap" disabled={busy} aria-label="Spend cap in dollars"
            onBlur={e => { const n = Number(e.target.value) || 0; if (n !== s.spend_cap_usd) void saveCap({ spend_cap_usd: n }) }}
            onKeyDown={e => e.key === 'Enter' && (e.target as HTMLInputElement).blur()} />
          <select style={{ width: 110 }} value={s.spend_cap_per} disabled={busy} aria-label="Spend cap period"
            onChange={e => saveCap({ spend_cap_per: e.target.value as 'run' | 'day' })}>
            <option value="day">per day</option>
            <option value="run">per run</option>
          </select>
        </div>
        {cap && (cap.usd > 0 ? (
          <div className="stack" style={{ gap: 5 }}>
            <div className="progress" role="progressbar" aria-label="Spend against the cap" aria-valuemin={0} aria-valuemax={cap.usd}
              aria-valuenow={Math.min(cap.spent, cap.usd)}><div style={{ width: `${Math.min(100, (100 * cap.spent) / cap.usd)}%` }} /></div>
            <span className="small muted"><Cost usd={cap.spent} approx={usage.estimated} /> of {money(cap.usd)} used{' '}
              {cap.per === 'day' ? 'today' : 'since the latest run started (since midnight if there has been none today)'}.
              {cap.spent >= cap.usd && ' The cap is reached: paid actions are stopped until you raise it' + (cap.per === 'day' ? ' or the day ends.' : ' or the next run starts.')}</span>
          </div>
        ) : <span className="small muted">No cap is set: paid actions are never stopped.</span>)}
        <p className="small muted">Every paid action stops at the cap: Find &amp; score, auto-drafting, and what you start
          yourself (Score, Draft package, Find people, importing a resume file, adding a role by link, Roast me). Roles a run
          leaves unscored are scored on a later run. A new install starts at $5 per day. Enter 0, or leave the box
          empty, for no cap. Per day counts from midnight; per run counts from the start of the latest run. Local models
          cost nothing and are never stopped.</p>
      </div>

      <div className="card stack">
        <h2>Your data</h2>
        <p>Your profile, jobs, and packages live in <code>{state.data_dir}</code>.{' '}
          {!s.has_key ? '' : s.key_in_keychain ? 'Your API key is in the system keychain. '
            : 'Your API key is in that folder too, because this computer has no system keychain. '}
          Nothing leaves this computer except the text sent to Claude for scoring and drafting, and company names if
          logos are on.</p>
        <label className="check">
          <input type="checkbox" checked={s.logos} onChange={e => save({ logos: e.target.checked })} />
          Show company logos
        </label>
        <p className="small muted" style={{ marginTop: -6 }}>Looks up each company's logo once by name (Clearbit) and
          domain (Google), then keeps it on this computer. Only company names are sent.</p>
        <div className="row" style={{ alignItems: 'center' }}>
          <b>Diagnostics</b>
          <button className="btn small" onClick={() => diagnostics(saveDiagnostics)}>Save report</button>
          <button className="btn small" onClick={() => diagnostics(copyDiagnostics)}>Copy report</button>
          {copied && <span className="small muted" role="status">Copied the report to the clipboard.</span>}
        </div>
        <ErrorBox error={diagError} onDismiss={() => setDiagError(null)} />
        <p className="small muted" style={{ marginTop: -6 }}>A text report to attach to a bug report: app version, operating system,
          your settings without the API key, row counts, and recent log lines. It has no resume text and no API key.</p>
        <div><button className="btn" onClick={onRerunSetup}>Run setup again</button></div>
      </div>
      <div className="card stack">
        <h2>What this app will never do</h2>
        <p className="muted">Submit an application, create accounts, enter passwords, solve CAPTCHAs, or invent
          experience. It prepares everything up to the submit button, and you take it from there.</p>
      </div>
    </div>
  )
}

/** Run scoring and/or drafting on a model on this computer via Ollama: free and private.
 *  Resume import and outreach still need Claude (they read PDFs and search the web). */
function LocalModel({ s, save }: { s: SettingsView; save: (p: SettingsPatch) => Promise<void> }) {
  const [models, setModels] = useState<string[] | null>(null)
  const [err, setErr] = useState<string | null>(null)
  const [url, setUrl] = useState(s.local_url)
  const check = async () => {
    setErr(null)
    try { setModels((await api.localModels()).models) } catch (e) { setModels(null); setErr((e as Error).message) }
  }
  useEffect(() => { void check() }, [s.local_url])
  const usingLocal = s.score_provider === 'local' || s.draft_provider === 'local'
  return (
    <div className="card stack">
      <div className="card-head"><h2>Local model</h2><p>Free and private: runs on this computer with Ollama.</p></div>
      <div className="grid2">
        <Field label="Score roles with">
          <select value={s.score_provider} onChange={e => save({ score_provider: e.target.value as 'claude' | 'local' })}>
            <option value="claude">Claude (scoring model above)</option><option value="local">Local model, $0</option>
          </select>
        </Field>
        <Field label="Draft packages with" hint="Smaller local models write noticeably weaker resumes. Claude is recommended here.">
          <select value={s.draft_provider} onChange={e => save({ draft_provider: e.target.value as 'claude' | 'local' })}>
            <option value="claude">Claude (drafting model above)</option><option value="local">Local model, $0</option>
          </select>
        </Field>
      </div>
      <div className="grid2">
        <Field label="Model">
          <div className="row">
            <select className="grow" style={{ width: 'auto' }} value={s.local_model} onChange={e => save({ local_model: e.target.value })}>
              <option value="">{models?.length ? 'Pick a model' : 'No models found'}</option>
              {(models ?? []).map(m => <option key={m} value={m}>{m}</option>)}
            </select>
            <button className="btn small" onClick={check}>Refresh</button>
          </div>
        </Field>
        <Field label="Ollama address">
          <input value={url} onChange={e => setUrl(e.target.value)} onBlur={() => url !== s.local_url && save({ local_url: url })} />
        </Field>
      </div>
      {err && (
        <div className={usingLocal ? 'note small' : 'small muted'}>
          {err} To set it up: install Ollama from <a href="https://ollama.com" target="_blank" rel="noreferrer">ollama.com</a>,
          then run <code>ollama pull qwen3:14b</code> (or any model your machine can hold) and press Refresh.
        </div>
      )}
      <p className="small muted">With both choices above set to the local model and a model picked, scoring and drafting run
        on this computer and need no Anthropic API key. Scanning for roles never uses a model. Two things always use Claude
        and need an Anthropic API key: importing a resume file (it reads PDFs) and outreach (it searches the web).</p>
    </div>
  )
}
