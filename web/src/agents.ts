import { useEffect, useSyncExternalStore } from 'react'
import { api, ApiError, type AgentName, type RunEvent, type RunMode } from './api'

// The team in run order. perRole: one copy of the agent works on each role.
export const AGENTS: { id: AgentName; name: string; does: string; colour: string; perRole: boolean }[] = [
  { id: 'lead', name: 'Lead', does: 'Plans the run and hands out the work', colour: 'lilac', perRole: false },
  { id: 'scout', name: 'Scout', does: 'Finds new roles in your sources', colour: 'blue', perRole: false },
  { id: 'matcher', name: 'Matcher', does: 'Scores each role against your profile', colour: 'yellow', perRole: true },
  { id: 'applier', name: 'Applier', does: 'Drafts a tailored resume and answers', colour: 'pink', perRole: true },
  { id: 'tracker', name: 'Tracker', does: 'Writes the daily report', colour: 'mint', perRole: false },
]
export const agentInfo = (id: string) => AGENTS.find(a => a.id === id) ?? { id, name: id, does: '', colour: '', perRole: false }

const STAGES: Record<string, string> = {
  plan: 'Planning', scan: 'Scanning', score: 'Scoring', draft: 'Drafting', report: 'Writing the report',
}
export const stageLabel = (stage: string) => STAGES[stage] ?? 'Starting'
export const modeName = (mode: RunMode | '') => (mode === 'agents' ? 'agents' : 'quick')

/** Why agents mode can't be used, as the end of "Agents mode isn't available: …"; '' when it can. */
export function agentsBlocked(s: { has_key: boolean; score_provider: string; draft_provider: string }): string {
  if (!s.has_key) return 'it needs an Anthropic API key. Add one under Claude above.'
  const local = [s.score_provider === 'local' && 'scoring', s.draft_provider === 'local' && 'drafting'].filter(Boolean)
  if (!local.length) return ''
  return `it runs on Claude only, and ${local.join(' and ')} is set to the local model. Switch ${local.length > 1 ? 'both' : 'it'} to Claude under Local model above.`
}

type Role = { company: string; title: string }
// Names of roles seen in a trace, kept for the session; null = the role no longer exists.
const roles = new Map<string, Role | null>()
const pending = new Set<string>()
const listeners = new Set<() => void>()
let version = 0
const subscribe = (fn: () => void) => { listeners.add(fn); return () => { listeners.delete(fn) } }

function lookUp(id: string) {
  if (roles.has(id) || pending.has(id)) return
  pending.add(id)
  api.job(id).then(j => roles.set(id, { company: j.company, title: j.title }),
    e => { if (e instanceof ApiError && e.status === 404) roles.set(id, null) })   // other failures are retried later
    .finally(() => { pending.delete(id); version++; listeners.forEach(fn => fn()) })
}

/** Company and title for the roles a trace mentions, fetched once each. */
export function useRoleNames(events: RunEvent[]): (id: string | null) => Role | null {
  useSyncExternalStore(subscribe, () => version)
  useEffect(() => { for (const e of events) if (e.job_id) lookUp(e.job_id) }, [events])
  return id => (id ? roles.get(id) ?? null : null)
}

/** Appends a page of events, dropping any already held; `key` is the field the cursor counts in. */
export function addEvents(held: RunEvent[], page: RunEvent[], key: 'seq' | 'id'): RunEvent[] {
  const last = held.length ? held[held.length - 1][key] : 0
  const fresh = page.filter(e => e[key] > last)
  return fresh.length ? [...held, ...fresh] : held
}

export const clock = (ts: number) => new Date(ts * 1000).toLocaleTimeString([], { hour: 'numeric', minute: '2-digit', second: '2-digit' })
export const day = (ts: number) => new Date(ts * 1000).toLocaleString([], { month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' })

/** "42 s", "3 min 5 s". */
export function took(seconds: number): string {
  const s = Math.max(0, Math.round(seconds))
  return s < 60 ? `${s} s` : `${Math.floor(s / 60)} min ${s % 60} s`
}
