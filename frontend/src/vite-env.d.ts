/// <reference types="vite/client" />

interface ImportMetaEnv {
  /** FeedMind API base URL; `/api/v1` is appended if missing. */
  readonly VITE_API_BASE_URL?: string
}

interface ImportMeta {
  readonly env: ImportMetaEnv
}
