import { useEffect, useState } from 'react'
import { api } from '../api/endpoints'
import type { Run } from '../api/types'
import { RUN_STATUS_LABEL, RUN_STATUS_TONE } from '../lib/labels'
import { useLatest } from '../lib/useApi'
import { Badge } from './ui'

/** Polls a run until it finishes; renders an indeterminate bar while running. */
export function RunProgress({ runId, onDone }: { runId: number; onDone: (run: Run) => void }) {
  const [run, setRun] = useState<Run | null>(null)
  const [err, setErr] = useState<string | null>(null)
  const doneRef = useLatest(onDone)

  useEffect(() => {
    let alive = true
    let timer = 0
    const tick = () => {
      api.runs
        .get(runId)
        .then((r) => {
          if (!alive) return
          setRun(r)
          setErr(null)
          if (r.status === 'running') timer = window.setTimeout(tick, 2000)
          else doneRef.current(r)
        })
        .catch((e: Error) => {
          if (!alive) return
          setErr(e.message)
          timer = window.setTimeout(tick, 5000)
        })
    }
    tick()
    return () => {
      alive = false
      window.clearTimeout(timer)
    }
  }, [runId, doneRef])

  if (run && run.status !== 'running') return null
  return (
    <div className="stack" role="status" aria-live="polite" style={{ gap: 6 }}>
      <div className="row small">
        <Badge tone="info">Run #{runId} running</Badge>
        {run?.dry_run && <Badge tone="muted">Dry run</Badge>}
        {err && <span className="text-warn">Status check failed: {err}</span>}
      </div>
      <div className="progress" aria-hidden="true" />
    </div>
  )
}


export function RunStatusBadge({ run }: { run: Run }) {
  return <Badge tone={RUN_STATUS_TONE[run.status]}>{RUN_STATUS_LABEL[run.status]}</Badge>
}
