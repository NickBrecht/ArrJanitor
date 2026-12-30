// SPEC 5.7 U5: torrents held back because of a suspected outage, and the way out of it.
import { useState } from 'react'
import { api } from '../api/endpoints'
import type { TrackerHold } from '../api/types'
import { useApp, useFeedback } from '../lib/ctx'
import { plural } from '../lib/format'
import { HOLD_RELEASED, holdEnd, releaseHelp } from '../lib/unregistered'
import { Callout, Spinner } from './ui'

export function ReleaseButton({ host, held, onDone }: { host: string; held: number; onDone: () => void }) {
  const { confirm, toast } = useFeedback()
  const [busy, setBusy] = useState(false)
  const release = async () => {
    const ok = await confirm({
      title: `Release the hold on ${host}?`,
      body: (
        <>
          <p>Do this only if you know that {host} really deleted {held === 1 ? 'this torrent' : 'these torrents'}, for example because you saw it on its website.</p>
          <p>{releaseHelp(held)} Torrents that are reported later are held again.</p>
        </>
      ),
      confirmLabel: 'Release hold',
    })
    if (!ok) return
    setBusy(true)
    try {
      const r = await api.unregistered.releaseHold(host)
      toast(`Hold released for ${plural(r.released, 'torrent')}. It counts from the next scan.`)
    } catch (e) {
      toast((e as Error).message, 'danger')
    } finally {
      setBusy(false)
      onDone()
    }
  }
  return (
    <button type="button" className="btn sm" disabled={busy} onClick={() => void release()}>
      {busy && <Spinner small />} Release hold
    </button>
  )
}

/** On a torrent that is held back: until when, and the button. */
export function HoldNote({ hold, onDone }: { hold: TrackerHold; onDone?: () => void }) {
  const { refreshDashboard } = useApp()
  const done = () => {
    refreshDashboard()
    onDone?.()
  }
  if (hold.released)
    return (
      <Callout tone="info" title={`On hold: ${hold.tracker_host}.`}>
        {HOLD_RELEASED}
      </Callout>
    )
  return (
    <Callout tone="warn" title={`On hold: ${hold.tracker_host}.`}>
      <p>The tracker may only have a problem, so this torrent is held {holdEnd(hold.until)}.</p>
      {hold.can_release && (
        <>
          <p>Releasing removes nothing. It is for all {plural(hold.held, 'torrent')} on hold there.</p>
          <ReleaseButton host={hold.tracker_host} held={hold.held} onDone={done} />
        </>
      )}
    </Callout>
  )
}
