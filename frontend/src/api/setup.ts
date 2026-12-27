// Chooses the transport once at startup.
//   VITE_API_MOCK unset    -> real backend only (production builds; the mock code is not bundled).
//   VITE_API_MOCK=on       -> in-memory mock for every endpoint (npm run dev:mock).
//   VITE_API_MOCK=fallback -> real backend; endpoints that answer 501 not_implemented, or a missing
//                             backend, are served by the mock (npm run dev:hybrid).
import { fetchTransport, setTransport, type Transport } from './client'

export const MOCK_MODE: '' | 'on' | 'fallback' = (import.meta.env.VITE_API_MOCK ?? '') as '' | 'on' | 'fallback'

export async function setupTransport(): Promise<void> {
  if (!MOCK_MODE) return
  const { mockTransport } = await import('../mock/server')
  if (MOCK_MODE === 'on') {
    setTransport(mockTransport)
    return
  }
  const hybrid: Transport = async (req) => {
    try {
      const res = await fetchTransport(req)
      if (res.status === 501 || res.status === 502 || res.status === 504) return mockTransport(req)
      return res
    } catch {
      return mockTransport(req)
    }
  }
  setTransport(hybrid)
}
