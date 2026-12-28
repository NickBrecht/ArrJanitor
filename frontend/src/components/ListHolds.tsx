// SPEC 4.6: a client's torrent list that is not trusted stops everything. Shown on top of every page.
import { useState } from 'react'
import type { ApiError } from '../api/client'
import { api } from '../api/endpoints'
import type { Dashboard } from '../api/types'
import { useApp, useFeedback } from '../lib/ctx'
import { formatCount, formatDate, formatRelative } from '../lib/format'
import { acceptLabel, count, LIST_HOLD_PAUSED, listHoldCause, listHoldTitle } from '../lib/unregistered'
import { Link } from '../lib/router'
import { Callout, Spinner } from './ui'

type Hold = Dashboard['client_list_holds'][number]

export function ListHolds() {
  const { dashboard, refreshDashboard } = useApp()
  return (
    <>
      {(dashboard?.client_list_holds ?? []).map((h) => (
        <ListHoldBanner key={h.client_id} h={h} onChanged={refreshDashboard} />
      ))}
    </>
  )
}

export function ListHoldBanner({ h: { client_id, client_name, hold }, onChanged }: { h: Hold; onChanged: () => void }) {
  const { confirm, toast } = useFeedback()
  const [busy, setBusy] = useState(false)
  const accept = async () => {
    const ok = await confirm({
      title: `Accept the list of ${client_name}?`,
      body: (
        <>
          <p>
            You confirm that {count(hold.missing)} {hold.missing === 1 ? 'is' : 'are'} really gone from {client_name}, and that {hold.listed === 0 ? 'it holds no torrents now' : `the ${formatCount(hold.listed)} it lists now are all it has`}.
          </p>
          <p>If they are not gone, ArrJanitor could later delete files that they still use. Look in {client_name} first.</p>
          <p className="muted">Accepting removes nothing. It applies to the next scan and lasts 24 hours.</p>
        </>
      ),
      confirmLabel: acceptLabel(hold),
      danger: true,
      acknowledge: `I checked ${client_name}: the missing torrents are really gone.`,
    })
    if (!ok) return
    setBusy(true)
    try {
      await api.clients.acceptList(client_id, hold.listed)
      toast(`Accepted. The next scan uses the list of ${client_name}.`)
    } catch (e) {
      const conflict = (e as ApiError).code === 'conflict'
      toast(conflict ? `The numbers for ${client_name} changed. Check them again.` : (e as Error).message, conflict ? 'warn' : 'danger')
    } finally {
      setBusy(false)
      onChanged()
    }
  }
  return (
    <Callout tone={hold.accepted ? 'warn' : 'danger'} title={listHoldTitle(client_name, hold)}>
      <p className="m0">{LIST_HOLD_PAUSED}</p>
      <dl className="hold-facts">
        <div>
          <dt>Known</dt>
          <dd>{formatCount(hold.known)}</dd>
        </div>
        <div>
          <dt>Listed</dt>
          <dd>{formatCount(hold.listed)}</dd>
        </div>
        <div>
          <dt>Missing</dt>
          <dd>{formatCount(hold.missing)}</dd>
        </div>
        <div>
          <dt>Paused since</dt>
          <dd title={formatDate(hold.since)}>{formatRelative(hold.since)}</dd>
        </div>
      </dl>
      {hold.accepted ? (
        <p className="m0">
          You accepted this list. The next scan uses it. To scan now, use the button on the <Link to="/">dashboard</Link>.
        </p>
      ) : (
        <>
          <p>{listHoldCause(hold)}</p>
          {hold.can_accept && (
            <button type="button" className="btn" disabled={busy} onClick={() => void accept()}>
              {busy && <Spinner small />} {acceptLabel(hold)}
            </button>
          )}
        </>
      )}
    </Callout>
  )
}
