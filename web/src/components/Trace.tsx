import { useLayoutEffect, useRef, useState } from 'react'
import { type AgentName, type RunEvent } from '../api'
import { agentInfo, AGENTS, clock, day, useRoleNames } from '../agents'

/** An agent's name on its own colour. */
export function AgentChip({ agent }: { agent: string }) {
  const a = agentInfo(agent)
  return <span className={`chip ${a.colour}`}>{a.name}</span>
}

// How each kind of line reads: a step just begun is quiet, a finished piece of work is bold, a problem is marked.
const KIND: Record<RunEvent['type'], string> = {
  agent_start: 'step', tool_call: 'step', tool_result: '', note: '', agent_finish: 'end', error: 'bad',
}

const NONE: RunEvent[] = []

/** What the agents did, oldest first, with a filter by agent. byRole adds the role each line is about; dates adds the day. */
export default function Trace({ events, live = false, byRole = false, dates = false, label }: {
  events: RunEvent[]; live?: boolean; byRole?: boolean; dates?: boolean; label: string
}) {
  const [only, setOnly] = useState<AgentName | null>(null)
  const role = useRoleNames(byRole ? events : NONE)
  const box = useRef<HTMLDivElement>(null)
  const pinned = useRef(true)   // while live, follow new lines only if the reader is at the bottom; a finished trace opens at its first line
  const count = (a: AgentName) => events.reduce((n, e) => n + (e.agent === a ? 1 : 0), 0)
  // A run lists the whole team; one role's trace lists only the agents that worked on it.
  const team = AGENTS.filter(a => byRole || count(a.id) > 0)
  const shown = only ? events.filter(e => e.agent === only) : events
  useLayoutEffect(() => {
    const b = box.current
    if (b && live && pinned.current) b.scrollTop = b.scrollHeight
  }, [shown.length, only, live])

  const tab = (id: AgentName | null, name: string, n: number) => (
    <button key={name} className={only === id ? 'on' : ''} aria-pressed={only === id}
      onClick={() => { pinned.current = true; if (!live && box.current) box.current.scrollTop = 0; setOnly(id) }}>{name}<span className="n">{n}</span></button>
  )
  return (
    <div className="stack" style={{ gap: 10 }}>
      {team.length > 1 && (
        <div className="tabs" style={{ marginTop: 0 }} role="group" aria-label="Show activity from">
          {tab(null, 'Everyone', events.length)}
          {team.map(a => tab(a.id, a.name, count(a.id)))}
        </div>
      )}
      <div className={`trace ${byRole ? 'by-role' : ''}`} ref={box} role="log" aria-label={label} tabIndex={0}
        onScroll={e => { const b = e.currentTarget; pinned.current = b.scrollHeight - b.scrollTop - b.clientHeight < 40 }}>
        {shown.length === 0 && (
          <div className="trace-none muted">
            {only ? `Nothing from the ${agentInfo(only).name}${live ? ' yet' : ''}.` : live ? 'Waiting for the first step…' : 'Nothing was recorded.'}
          </div>
        )}
        {shown.map(e => {
          const r = role(e.job_id)
          return (
            <div key={e.id} className={`trace-row ${KIND[e.type] ?? ''}`}>
              <span className="when">{dates ? day(e.ts) : clock(e.ts)}</span>
              <span><AgentChip agent={e.agent} /></span>
              {byRole && (
                <span className="about" title={r ? `${r.company} — ${r.title}` : undefined}>
                  {r && <><b>{r.company}</b> <span className="muted">{r.title}</span></>}
                </span>
              )}
              <span className="what">
                {e.type === 'error' && <b>Problem: </b>}
                {e.type === 'agent_finish' && <span aria-hidden="true">✓ </span>}
                {e.summary}{e.type === 'tool_call' && '…'}
              </span>
            </div>
          )
        })}
      </div>
    </div>
  )
}
