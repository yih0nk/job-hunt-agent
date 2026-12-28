// Typed client for the local backend. Types mirror jobhunt/models.py.

export type Link = { label: string; url: string }
export type Bullet = { id: string; text: string }
export type EntryKind = 'work' | 'project' | 'leadership' | 'research' | 'other'
export type Entry = {
  id: string; kind: EntryKind; title: string; org: string; location: string
  start: string; end: string; url: string; tech: string[]; bullets: Bullet[]
}
export type Education = {
  id: string; school: string; degree: string; location: string
  start: string; end: string; gpa: string; details: string[]
}
export type SkillGroup = { name: string; items: string[] }
export type LearnedAnswer = { question: string; answer: string }
export type Profile = {
  name: string; email: string; phone: string; location: string; links: Link[]
  headline: string; work_authorization: string; needs_sponsorship: 'no' | 'yes' | 'depends'
  sponsorship_note: string; education: Education[]; skills: SkillGroup[]
  experience: Entry[]; voice: string; resume_rules: string; learned_answers: LearnedAnswer[]
}

export type SourceKind = 'listing_repo' | 'github_issues' | 'greenhouse' | 'lever' | 'ashby' | 'workday' | 'smartrecruiters'
  | 'workable' | 'bamboohr' | 'recruitee' | 'careers_page' | 'early_career_radar'
export type Source = {
  id?: string; kind: SourceKind; name: string; enabled: boolean
  repo?: string; branch?: string; file?: string; title_prefix?: string; term?: string
  board?: string; url?: string; accept_tracks?: string[]
}
export type Level = 'internship' | 'new_grad' | 'entry' | 'mid' | 'senior' | 'any'
export type Preferences = {
  level: Level; target_term: string; role_keywords: string[]; exclude_title_keywords: string[]
  exclude_companies: string[]; locations: string[]; countries: string[]; remote_ok: boolean
  max_age_days: number | null; dealbreakers: string; priorities: string; sources: Source[]
  weights: { role_fit: number; skills: number; eligibility: number; level: number; preferences: number }
  thresholds: { auto_draft: number; review: number }
  auto_draft: boolean
}
export type SettingsView = {
  has_key: boolean; key_hint: string; key_in_keychain: boolean
  model: string; score_model: string; effort: string; auto_run_hours: number; logos: boolean
  score_provider: 'claude' | 'local'; draft_provider: 'claude' | 'local'; local_url: string; local_model: string
  spend_cap_usd: number; spend_cap_per: 'run' | 'day'
  run_mode: RunMode   // the saved choice; AppState.run_mode is the mode a run would use now
}
export type SettingsPatch = Partial<Pick<SettingsView, 'model' | 'score_model' | 'effort' | 'auto_run_hours' | 'logos' | 'score_provider' | 'draft_provider' | 'local_url' | 'local_model' | 'spend_cap_usd' | 'spend_cap_per' | 'run_mode'>> & { api_key?: string }
// estimated: some call used a model with no listed price, so its cost was counted at the highest listed price.
export type JobCost = { total: number; by_kind: Record<string, number>; estimated: boolean }
export type Usage = {
  today: number; last_30_days: number; all_time: number
  by_kind_30d: Record<string, { calls: number; cost: number }>
  estimated: boolean
  cap: { usd: number; per: 'run' | 'day'; spent: number }   // usd 0 = no cap
}

export type SubScore = { score: number; reason: string }
export type FitScore = {
  ineligible: boolean; gate: string; role_fit: SubScore; skills: SubScore; eligibility: SubScore
  level: SubScore; preferences: SubScore; summary: string; missing: string[]; no_jd?: boolean
}
export type TailoredEntry = { entry_id: string; bullets: string[]; source_bullet_ids: string[] }
// warnings: what the no-fabrication check replaced or dropped; absent on packages drafted before the check existed.
export type Tailored = { headline: string; entries: TailoredEntry[]; skills: SkillGroup[]; notes: string[]; warnings?: string[] }
export type DraftAnswer = { question: string; answer: string; source: 'learned' | 'drafted' }
export type AnswerSet = { answers: DraftAnswer[]; gaps: string[] }
export type Package = {
  created: number; resolved_url: string; pdf: string; pages: number; tailored: Tailored
  answers: AnswerSet; questions_source: 'ats' | 'generic'
}
export type Status = 'new' | 'scored' | 'review' | 'ineligible' | 'drafting' | 'drafted' | 'applied'
  | 'interviewing' | 'offer' | 'rejected' | 'archived'
export type Job = {
  id: string; company: string; title: string; location: string; url: string; source: string
  age_days: number | null; first_seen: number; description?: string; resolved_url: string
  status: Status; score: number | null; score_detail: FitScore | null; package: Package | null
  notes: string; applied_at: number | null; cost?: JobCost; last_error?: string; outreach?: Outreach | null
  score_attempts: number
}
export type Channel = { kind: string; value: string; source: string }
export type Contact = { name: string; role: string; why: string; source_url: string; channels: Channel[] }
export type Outreach = {
  contacts: Contact[]; email_subject: string; email_body: string; linkedin_note: string; x_dm: string
  notes: string[]; created: number
}
export type Recap = {
  since: number | null; roles_found: number; scored: number; good_fits: number; packages: number
  applied: number; interviews: number; offers: number; spend: number
  best: { company: string; title: string; score: number } | null; companies_applied: string[]
}
// capped: the spend-cap sentence, present only when the cap stopped the run.
export type RunSummary = {
  scan?: Record<string, unknown>; drafted?: number; capped?: string; cost?: number; error?: string
  score?: { scored: number; review: number; ineligible: number; failed: number; capped: number }
}
// agents: a lead and four role agents do the run; quick: the fixed pipeline.
export type RunMode = 'agents' | 'quick'
export type AgentName = 'lead' | 'scout' | 'matcher' | 'applier' | 'tracker'
// started/running/done/failed count agent instances, e.g. one Matcher per role.
export type AgentView = {
  agent: AgentName; status: 'idle' | 'running' | 'done' | 'failed' | 'interrupted'
  started: number; running: number; done: number; failed: number; cost: number
}
export type ReportRole = { job_id: string; company: string; role: string }
export type SuggestedSource = {
  kind: SourceKind; name: string; board: string; repo: string; url: string
  open_roles: number | null; company: string; why: string
}
export type RunReport = {
  date: string; mode: string; scanned: number; passed_filters: number; new: number; scored: number
  auto_drafted: (ReportRole & { score: number | null })[]; review_manually: (ReportRole & { score: number | null })[]
  ineligible: (ReportRole & { gate: string })[]; below_review_line: number
  not_drafted: (ReportRole & { reason: string })[]; handoffs: (ReportRole & { items: string[] })[]
  suggested_sources: SuggestedSource[]; source_errors: number; failed_to_score: number; errors: string[]
  capped: string; patterns: string[]; action_needed: string[]; summary: string
}
// status "none" (with id null) means no run has happened yet; report is null until an agents run finishes.
export type RunView = {
  id: number | null; mode: RunMode | ''; kind: 'full' | 'scan' | 'apply' | ''
  status: 'running' | 'done' | 'capped' | 'failed' | 'interrupted' | 'none'
  started: number | null; finished: number | null; cost: number; agents: AgentView[]
  report: RunReport | null; summary: RunSummary | null; error: string; capped: string
}
// summary is one short line written for the user; cost is that agent instance's spend so far.
export type RunEvent = {
  id: number; run_id: number; seq: number; ts: number; agent: AgentName; job_id: string | null
  type: 'agent_start' | 'tool_call' | 'tool_result' | 'note' | 'agent_finish' | 'error'; summary: string; cost: number
}
export type Progress = {
  running: boolean; stage: string; done: number; total: number; message: string
  errors: string[]; summary: RunSummary
}
export type DocError = { doc: string; detail: string }
export type AppState = {
  has_key: boolean; has_profile: boolean; has_sources: boolean
  can_score: boolean; can_draft: boolean   // true with an Anthropic key, or with a local model picked for that step
  can_agents: boolean                      // a key is set and both steps use Claude
  run_mode: RunMode                        // the mode a run started now would use
  counts: Partial<Record<Status, number>>
  last_run: { id: number; mode: RunMode; started: number; finished: number | null; summary: RunSummary | null } | null
  progress: Progress; data_dir: string
  doc_errors: DocError[]   // saved documents this version of the app can't read; normally empty
}
export type Preset = Source & { for: Level[] }
export type Detected = Source & { count: number | null; probe_error: string }
export type TrackerRow = {
  company: string; title: string; location: string; url: string; status: Status; raw_status: string
  applied_at: number | null; action: 'new' | 'update' | 'same' | 'keep'
  existing_id: string | null; existing_status: Status | null
}
export type TrackerPreview = { rows: TrackerRow[]; counts: Partial<Record<TrackerRow['action'], number>>; total: number
  mapping: Record<string, string> }
export type TrackerApplied = { added: number; updated: number; skipped: number }

function token(): string {
  const meta = document.querySelector('meta[name="jobhunt-token"]') as HTMLMetaElement | null
  return meta?.content || import.meta.env.VITE_JOBHUNT_TOKEN || 'dev'
}

/** A failed request. status: HTTP status (0 = backend unreachable); code: server error code, e.g. "spend_cap"; detail: parsed error body. */
export class ApiError extends Error {
  status: number
  code: string
  detail: unknown
  constructor(message: string, status = 0, code = '', detail: unknown = null) {
    super(message)
    this.name = 'ApiError'
    this.status = status
    this.code = code
    this.detail = detail
  }
}

const str = (v: unknown) => (typeof v === 'string' ? v : '')

/** Builds the error for a non-2xx response; its message is plain enough to show as is. */
async function failure(r: Response): Promise<ApiError> {
  let body: unknown = null
  try { body = await r.json() } catch { /* not json */ }
  const top = (body && typeof body === 'object' ? body : {}) as Record<string, unknown>
  const d = top.detail
  // FastAPI nests a custom error body under "detail"; accept it at the top level too.
  const inner = (d && typeof d === 'object' && !Array.isArray(d) ? d : top) as Record<string, unknown>
  const code = str(inner.error)
  const invalid = Array.isArray(d) ? d.map(x => str((x as { msg?: unknown } | null)?.msg)).filter(Boolean).join('; ') : ''
  const said = str(d) || invalid || str(inner.message) || str(inner.msg)
  const http = `HTTP ${r.status}${r.statusText ? ` ${r.statusText}` : ''}`
  let msg = said || `The request failed (${http}).`
  if (r.status === 401) msg = `The app did not accept this window's session (${http}). Reload the window, or restart the app.`
  else if (!said && code === 'spend_cap') msg = 'Your spend cap has been reached. Raise it in Settings to keep going.'
  else if (!said && r.status >= 500) msg = `The app's backend hit an error (${http}).`
  return new ApiError(msg, r.status, code, body)
}

/** The same failure behind a lead-in such as "Couldn't score this role.", keeping its status and code. */
export function explain(lead: string, e: unknown): ApiError {
  const a = e instanceof ApiError ? e : new ApiError(e instanceof Error ? e.message : String(e))
  return new ApiError(`${lead} ${a.message}`, a.status, a.code, a.detail)
}

async function send(path: string, init: RequestInit): Promise<Response> {
  let r: Response
  try { r = await fetch(path, init) } catch {
    throw new ApiError("Can't reach the app's backend. It may have stopped: restart the app, then retry.")
  }
  if (!r.ok) throw await failure(r)
  return r
}

async function req<T>(method: string, path: string, body?: unknown): Promise<T> {
  const init: RequestInit = { method, headers: { 'x-jobhunt-token': token() } }
  if (body instanceof FormData) {
    init.body = body
  } else if (body !== undefined) {
    init.body = JSON.stringify(body)
    ;(init.headers as Record<string, string>)['content-type'] = 'application/json'
  }
  return (await send(path, init)).json() as Promise<T>
}

// Events per request; a full page means there may be more to fetch.
export const EVENT_PAGE = 500

export const api = {
  state: () => req<AppState>('GET', '/api/state'),
  profile: () => req<Profile>('GET', '/api/profile'),
  saveProfile: (p: Profile) => req<Profile>('PUT', '/api/profile', p),
  importResume: (f: File) => {
    const fd = new FormData()
    fd.append('file', f)
    return req<Profile>('POST', '/api/profile/import', fd)
  },
  prefs: () => req<Preferences>('GET', '/api/preferences'),
  savePrefs: (p: Preferences) => req<Preferences>('PUT', '/api/preferences', p),
  presets: () => req<Preset[]>('GET', '/api/presets'),
  detectSource: (text: string) => req<Detected>('POST', '/api/sources/detect', { text }),
  importTracker: (f: File) => {
    const fd = new FormData()
    fd.append('file', f)
    return req<TrackerPreview>('POST', '/api/tracker/import', fd)
  },
  applyTrackerImport: (rows: TrackerRow[]) => req<TrackerApplied>('POST', '/api/tracker/import/apply', { rows }),
  exportTracker: async (format: 'csv' | 'md') => {
    const r = await send(`/api/tracker/export?format=${format}`, { headers: { 'x-jobhunt-token': token() } })
    return r.text()
  },
  settings: () => req<SettingsView>('GET', '/api/settings'),
  saveSettings: (s: SettingsPatch) => req<SettingsView>('PUT', '/api/settings', s),
  usage: () => req<Usage>('GET', '/api/usage'),
  diagnostics: async () => (await send('/api/diagnostics', { headers: { 'x-jobhunt-token': token() } })).text(),
  recap: () => req<Recap>('GET', '/api/recap'),
  roast: () => req<{ roast: string }>('POST', '/api/recap/roast'),
  testKey: () => req<{ ok: boolean }>('POST', '/api/settings/test'),
  run: (scan = true, score = true) =>
    req<{ started: boolean; mode: RunMode; run_id: number | null; progress: Progress }>('POST', '/api/run', { scan, score }),
  latestRun: () => req<RunView>('GET', '/api/runs/latest'),
  runView: (id: number) => req<RunView>('GET', `/api/runs/${id}`),
  runEvents: (id: number, after = 0) =>
    req<{ run_id: number; events: RunEvent[]; last: number; running: boolean }>('GET', `/api/runs/${id}/events?after=${after}&limit=${EVENT_PAGE}`),
  jobEvents: (id: string, after = 0) =>
    req<{ job_id: string; events: RunEvent[]; last: number }>('GET', `/api/jobs/${id}/events?after=${after}&limit=${EVENT_PAGE}`),
  progress: () => req<Progress>('GET', '/api/progress'),
  jobs: (statuses: Status[] = []) => req<Job[]>('GET', `/api/jobs?status=${statuses.join(',')}`),
  job: (id: string) => req<Job>('GET', `/api/jobs/${id}`),
  addFromUrl: (url: string) => req<Job>('POST', '/api/jobs/from-url', { url }),
  addJob: (j: { company: string; title: string; url: string; location: string; description: string }) =>
    req<Job>('POST', '/api/jobs', j),
  patchJob: (id: string, p: { status?: Status; notes?: string }) => req<Job>('PATCH', `/api/jobs/${id}`, p),
  score: (id: string) => req<Job>('POST', `/api/jobs/${id}/score`),
  draft: (id: string) => req<Job>('POST', `/api/jobs/${id}/draft`),
  draftLater: (id: string) => req<Job>('POST', `/api/jobs/${id}/draft?background=true`),
  saveTailored: (id: string, t: Tailored) => req<Job>('PUT', `/api/jobs/${id}/tailored`, t),
  saveAnswers: (id: string, a: AnswerSet) => req<Job>('PUT', `/api/jobs/${id}/answers`, a),
  fill: (id: string) => req<Job>('POST', `/api/jobs/${id}/fill`),
  refetchDescriptions: () => req<{ checked: number; fixed: number; rescore: string[] }>('POST', '/api/jobs/refetch-descriptions'),
  rescore: (ids: string[]) => req<{ started: number }>('POST', '/api/jobs/rescore', { ids }),
  outreach: (id: string) => req<Job>('POST', `/api/jobs/${id}/outreach`),
  localModels: () => req<{ models: string[] }>('GET', '/api/local/models'),
  learn: (a: LearnedAnswer) => req<LearnedAnswer[]>('POST', '/api/learned', a),
  pdfUrl: (id: string, bust = 0) => `/api/jobs/${id}/resume.pdf?t=${encodeURIComponent(token())}&v=${bust}`,
  pngUrl: (id: string, page: number, bust = 0) => `/api/jobs/${id}/resume.png?page=${page}&t=${encodeURIComponent(token())}&v=${bust}`,
  logoUrl: (company: string, url = '') =>
    `/api/logo?company=${encodeURIComponent(company)}&url=${encodeURIComponent(url)}&t=${encodeURIComponent(token())}`,
  basePngUrl: (page: number, bust = 0) => `/api/profile/resume.png?page=${page}&t=${encodeURIComponent(token())}&v=${bust}`,
  baseResumeUrl: (bust = 0) => `/api/profile/resume.pdf?t=${encodeURIComponent(token())}&v=${bust}`,
}

export const uid = () => Math.random().toString(16).slice(2, 10)
