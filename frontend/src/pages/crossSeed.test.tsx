import { afterEach, describe, expect, it } from 'vitest'
import { CrossSeedBadge } from '../components/ui'
import { render } from '../test/render'
import { CrossSeedParents } from './CandidateDetail'

afterEach(() => {
  document.body.innerHTML = ''
})

const parent = (name: string, superseded: boolean, present = true) => ({ client_id: 1, client_name: 'Deluge', hash: 'ab'.repeat(20), name, present, superseded })

describe('cross-seed UI (SPEC 5.6)', () => {
  it('shows the badge with its explanation', async () => {
    const { container, unmount } = await render(<CrossSeedBadge />)
    const b = container.querySelector('.badge')!
    expect(b.textContent).toBe('Cross-seed')
    expect(b.getAttribute('title')).toContain('Not grabbed by Sonarr/Radarr')
    await unmount()
  })
  it('lists the originals with superseded and removed state', async () => {
    const c = { cross_seed_parents: [parent('Show.S01E01-GRP', true, false), parent('Show.S01E02-GRP', true)] }
    const { container, unmount } = await render(<CrossSeedParents c={c} />)
    const rows = [...container.querySelectorAll('.parent-list li')].map((li) => li.textContent)
    expect(rows).toEqual(['Show.S01E01-GRP · Deluge Superseded Removed', 'Show.S01E02-GRP · Deluge Superseded'])
    expect(container.textContent).toContain('all of them are superseded')
    const one = await render(<CrossSeedParents c={{ cross_seed_parents: [parent('A-GRP', true)] }} />)
    expect(one.container.textContent).toContain('it is superseded')
    await one.unmount()
    await unmount()
  })
  it('says which original blocks an unproven cross-seed', async () => {
    const c = { cross_seed_parents: [parent('Movie.2020-GRP', false)] }
    const { container, unmount } = await render(<CrossSeedParents c={c} />)
    expect(container.textContent).toContain('Not superseded')
    expect(container.textContent).toContain('only when every one of them is superseded (1 is not)')
    await unmount()
  })
})
