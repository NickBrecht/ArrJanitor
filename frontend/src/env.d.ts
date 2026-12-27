/// <reference types="vite/client" />
interface ImportMetaEnv {
  readonly VITE_API_MOCK?: 'on' | 'fallback'
}
interface ImportMeta {
  readonly env: ImportMetaEnv
}
