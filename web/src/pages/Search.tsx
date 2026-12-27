import { useState } from 'react'
import { api, uid, type Detected, type Level, type Preferences, type Preset, type Source, type SourceKind } from '../api'
import { ErrorBox, Field, LoadError, Spinner, TagInput } from '../ui'
import { useLoad } from '../useLoad'

const LEVELS: [Level, string][] = [
  ['internship', 'Internship / co-op'], ['new_grad', 'New grad'], ['entry', 'Entry level'],
  ['mid', 'Mid level'], ['senior', 'Senior+'], ['any', 'Any level'],
]

export function SearchForm({ prefs, onChange }: { prefs: Preferences; onChange: (p: Preferences) => void }) {
  const set = <K extends keyof Preferences>(k: K, v: Preferences[K]) => onChange({ ...prefs, [k]: v })
  return (
    <div className="stack">
      <div className="grid2">
        <Field label="Level">
          <select value={prefs.level} onChange={e => set('level', e.target.value as Level)}>
            {LEVELS.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
          </select>
        </Field>
        <Field label="Target term (optional)" hint='e.g. "Summer 2027". Roles for other terms are gated.'>
          <input value={prefs.target_term} onChange={e => set('target_term', e.target.value)} />
        </Field>
      </div>
      <Field label="Role keywords" hint="A title must contain one of these to be considered.">
        <TagInput value={prefs.role_keywords} onChange={v => set('role_keywords', v)} />
      </Field>
      <Field label="Exclude titles containing">
        <TagInput value={prefs.exclude_title_keywords} onChange={v => set('exclude_title_keywords', v)} />
      </Field>
      <div className="grid2">
        <Field label="Preferred locations" hint="Leave empty to accept anywhere in the countries below.">
          <TagInput value={prefs.locations} onChange={v => set('locations', v)} placeholder="San Francisco, NYC, …" />
        </Field>
        <Field label="Countries you can work in">
          <TagInput value={prefs.countries} onChange={v => set('countries', v)} />
        </Field>
      </div>
      <div className="row">
        <label className="check"><input type="checkbox" checked={prefs.remote_ok}
          onChange={e => set('remote_ok', e.target.checked)} /> Remote is fine</label>
        <span className="grow" />
        <label className="check small">Only roles posted in the last
          <input type="number" style={{ width: 64 }} min={1} value={prefs.max_age_days ?? ''}
            onChange={e => set('max_age_days', e.target.value ? Number(e.target.value) : null)} /> days</label>
      </div>
      <Field label="Exclude companies">
        <TagInput value={prefs.exclude_companies} onChange={v => set('exclude_companies', v)} />
      </Field>
      <Field label="Dealbreakers" hint="Plain English. Roles that hit these are marked ineligible, e.g. 'no defense or gambling companies', 'must be hybrid at most'.">
        <textarea value={prefs.dealbreakers} onChange={e => set('dealbreakers', e.target.value)} />
      </Field>
      <Field label="What you care about" hint="Used for the preferences score, e.g. 'early-stage startups, developer tools, strong mentorship'.">
        <textarea value={prefs.priorities} onChange={e => set('priorities', e.target.value)} />
      </Field>
    </div>
  )
}

const KIND_LABEL: Record<SourceKind, string> = {
  listing_repo: 'GitHub listing repo', github_issues: 'GitHub pending submissions',
  greenhouse: 'Greenhouse board', lever: 'Lever board', ashby: 'Ashby board', workday: 'Workday',
  smartrecruiters: 'SmartRecruiters', workable: 'Workable', bamboohr: 'BambooHR', recruitee: 'Recruitee',
  careers_page: 'Careers page (JSON-LD)', early_career_radar: 'Early Career Radar',
}
const MANUAL_KINDS: SourceKind[] = ['greenhouse', 'lever', 'ashby', 'workday', 'smartrecruiters', 'workable', 'bamboohr', 'recruitee', 'listing_repo']

export function SourceList({ prefs, presets, onChange }: {
  prefs: Preferences; presets: Preset[]; onChange: (p: Preferences) => void
}) {
  const [kind, setKind] = useState<SourceKind>('greenhouse')
  const [value, setValue] = useState('')
  const [paste, setPaste] = useState('')
  const [detected, setDetected] = useState<Detected | null>(null)
  const [detecting, setDetecting] = useState(false)
  const [detectError, setDetectError] = useState<string | null>(null)
  const setSources = (s: Source[]) => onChange({ ...prefs, sources: s })
  const has = (p: Preset) => prefs.sources.some(s => s.kind === p.kind && (s.repo ?? '') === (p.repo ?? '') && (s.url ?? '') === (p.url ?? ''))
  const already = (s: Source) => prefs.sources.some(x => x.kind === s.kind && (x.board ?? '') === (s.board ?? '')
    && (x.repo ?? '') === (s.repo ?? '') && (x.url ?? '') === (s.url ?? ''))

  // Paste any careers URL; the server works out the ATS and board, the user confirms.
  const detect = async () => {
    const t = paste.trim()
    if (!t) return
    setDetecting(true); setDetected(null); setDetectError(null)
    try { setDetected(await api.detectSource(t)) } catch (e) { setDetectError((e as Error).message) } finally { setDetecting(false) }
  }
  const confirmDetected = () => {
    if (!detected) return
    const { count: _c, probe_error: _e, ...src } = detected
    void _c; void _e
    setSources([...prefs.sources, { ...src, id: uid(), enabled: true }])
    setDetected(null); setPaste('')
  }
  const add = () => {
    const v = value.trim()
    if (!v) return
    const src: Source = kind === 'listing_repo'
      ? { id: uid(), kind, name: v, enabled: true, repo: v.replace(/^https?:\/\/github\.com\//, '').replace(/\/$/, ''), branch: 'main', file: 'README.md' }
      : { id: uid(), kind, name: v, enabled: true, board: kind === 'workday' ? v.replace(/\s+/g, '') : v.replace(/\s+/g, '') }
    setSources([...prefs.sources, src])
    setValue('')
  }

  return (
    <div className="stack">
      <div className="stack" style={{ gap: 6 }}>
        {prefs.sources.length === 0 && <p className="muted">No sources yet. Add a suggested list below, or a company's job board.</p>}
        {prefs.sources.map((s, i) => (
          <div className="row" key={s.id ?? i}>
            <label className="check grow">
              <input type="checkbox" checked={s.enabled} onChange={e => {
                const next = [...prefs.sources]; next[i] = { ...s, enabled: e.target.checked }; setSources(next)
              }} />
              <span><b>{s.name || s.repo || s.board}</b> <span className="muted small">{KIND_LABEL[s.kind]}</span></span>
            </label>
            {s.kind === 'listing_repo' && (
              <span className="small muted">branch <input style={{ width: 70, padding: '2px 4px' }} value={s.branch ?? 'main'}
                onChange={e => { const next = [...prefs.sources]; next[i] = { ...s, branch: e.target.value }; setSources(next) }} /></span>
            )}
            <button className="btn small danger" onClick={() => setSources(prefs.sources.filter((_, j) => j !== i))}>Remove</button>
          </div>
        ))}
      </div>
      {presets.some(p => !has(p)) && (
        <div>
          <div className="small muted" style={{ marginBottom: 6 }}>Suggested lists</div>
          <div className="row">
            {presets.filter(p => !has(p)).map(p => (
              <button key={p.name} className="btn small" onClick={() => {
                const { for: _for, ...src } = p
                void _for
                setSources([...prefs.sources, { ...src, id: uid(), enabled: true }])
              }}>+ {p.name}{p.for.includes(prefs.level) ? '' : ' (other level)'}</button>
            ))}
          </div>
        </div>
      )}
      <div>
        <div className="small muted" style={{ marginBottom: 6 }}>Watch a company — paste its careers page or job board link</div>
        <div className="row">
          <input className="grow" style={{ width: 'auto' }} value={paste} onChange={e => { setPaste(e.target.value); setDetected(null); setDetectError(null) }}
            onKeyDown={e => e.key === 'Enter' && detect()}
            placeholder="https://boards.greenhouse.io/stripe · jobs.lever.co/ramp · acme.wd5.myworkdayjobs.com/External · acme.com/careers" />
          <button className="btn" disabled={detecting || !paste.trim()} onClick={detect}>{detecting ? <Spinner /> : 'Detect'}</button>
        </div>
        {detected && (
          <div className="row" style={{ marginTop: 8 }}>
            <span className={detected.probe_error || detected.count === 0 ? 'note' : 'ok'} style={{ padding: '6px 10px' }}>
              Detected <b>{detected.name}</b> · {KIND_LABEL[detected.kind]}
              <span className="muted small"> {detected.board || detected.repo || detected.url}</span>
              {detected.count != null && <> · <b>{detected.count.toLocaleString()}</b> open role{detected.count === 1 ? '' : 's'}</>}
              {detected.count === 0 && <span className="small"> — double-check the board id</span>}
              {detected.probe_error && <span className="small"> — {detected.probe_error}</span>}
            </span>
            {already(detected)
              ? <span className="small muted">Already in your sources.</span>
              : <button className="btn small pop" onClick={confirmDetected}>Add source</button>}
          </div>
        )}
        {detectError && <div className="small" style={{ marginTop: 8 }}><ErrorBox error={detectError} /></div>}
        <div className="small muted" style={{ marginBottom: 6, marginTop: 14 }}>Or add a board by its token</div>
        <div className="row">
          <select style={{ width: 190 }} value={kind} onChange={e => setKind(e.target.value as SourceKind)}>
            {MANUAL_KINDS.map(k => <option key={k} value={k}>{KIND_LABEL[k]}</option>)}
          </select>
          <input className="grow" style={{ width: 'auto' }} value={value} onChange={e => setValue(e.target.value)}
            onKeyDown={e => e.key === 'Enter' && add()}
            placeholder={kind === 'listing_repo' ? 'owner/repo'
              : kind === 'workday' ? 'tenant|wd5|site  (from tenant.wd5.myworkdayjobs.com/site)'
                : kind === 'smartrecruiters' ? 'company id, e.g. Visa (from jobs.smartrecruiters.com/Visa)'
                  : kind === 'greenhouse' ? 'board token, e.g. stripe (from boards.greenhouse.io/stripe)'
                    : 'subdomain or board name'} />
          <button className="btn" onClick={add}>Add</button>
        </div>
      </div>
    </div>
  )
}

export default function SearchPage() {
  const { data, setData, error: loadError, retry } = useLoad(() => Promise.all([api.prefs(), api.presets()]))
  const [saved, setSaved] = useState(false)
  const [error, setError] = useState<string | null>(null)
  if (!data) return <div className="page">{loadError ? <LoadError what="your search settings" error={loadError} onRetry={retry} /> : <Spinner />}</div>
  const [prefs, presets] = data
  const change = (p: Preferences) => { setData([p, presets]); setSaved(false) }
  const save = async () => {
    try { setData([await api.savePrefs(prefs), presets]); setSaved(true); setError(null) }
    catch (e) { setError(`Couldn't save your search; your edits are still here. ${(e as Error).message}`) }
  }
  const w = prefs.weights
  const setW = (k: keyof typeof w, v: number) => change({ ...prefs, weights: { ...w, [k]: v } })
  return (
    <div className="page">
      <div className="page-head">
        <div><h1>Search &amp; sources</h1><p>What to look for and where. Changes apply to the next run.</p></div>
        <div className="row">{saved && <span className="chip mint">Saved</span>}
          <button className="btn primary" onClick={save}>Save</button></div>
      </div>
      <ErrorBox error={error} onDismiss={() => setError(null)} />
      <div className="card"><h2>Search</h2><SearchForm prefs={prefs} onChange={change} /></div>
      <div className="card"><h2>Sources</h2><SourceList prefs={prefs} presets={presets} onChange={change} /></div>
      <div className="card stack">
        <h2>Scoring</h2>
        <p className="muted small">Each role gets five sub-scores (0-100), combined with these weights into one fit score.</p>
        <div className="grid3">
          {(Object.keys(w) as (keyof typeof w)[]).map(k => (
            <Field key={k} label={k.replace('_', ' ')}>
              <input type="number" min={0} max={100} value={w[k]} onChange={e => setW(k, Number(e.target.value))} />
            </Field>
          ))}
        </div>
        <div className="grid3">
          <Field label="Show in Inbox at score ≥">
            <input type="number" value={prefs.thresholds.review}
              onChange={e => change({ ...prefs, thresholds: { ...prefs.thresholds, review: Number(e.target.value) } })} />
          </Field>
          <Field label="Auto-draft at score ≥">
            <input type="number" value={prefs.thresholds.auto_draft}
              onChange={e => change({ ...prefs, thresholds: { ...prefs.thresholds, auto_draft: Number(e.target.value) } })} />
          </Field>
          <label className="check" style={{ alignSelf: 'end', paddingBottom: 8 }}>
            <input type="checkbox" checked={prefs.auto_draft} onChange={e => change({ ...prefs, auto_draft: e.target.checked })} />
            Draft packages automatically after each run</label>
        </div>
      </div>
    </div>
  )
}
