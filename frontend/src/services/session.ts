// The stored access token and its expiry, kept in sessionStorage so a session
// survives reloads within the tab but not the tab itself. There is no refresh
// token: when the token expires the user logs in again.

const STORAGE_KEY = 'feedmind.session'

export interface StoredSession {
  accessToken: string
  /** Expiry as epoch milliseconds, computed from the login's `expires_in`. */
  expiresAt: number
}

function isStoredSession(value: unknown): value is StoredSession {
  if (typeof value !== 'object' || value === null) return false
  const candidate = value as Record<string, unknown>
  return (
    typeof candidate.accessToken === 'string' &&
    candidate.accessToken.length > 0 &&
    typeof candidate.expiresAt === 'number' &&
    Number.isFinite(candidate.expiresAt)
  )
}

/** The stored session, or null if there is none or it is unreadable. */
export function readSession(): StoredSession | null {
  let raw: string | null
  try {
    raw = window.sessionStorage.getItem(STORAGE_KEY)
  } catch {
    return null // storage unavailable (e.g. blocked by the browser)
  }
  if (raw === null) return null
  try {
    const parsed: unknown = JSON.parse(raw)
    if (isStoredSession(parsed)) return parsed
  } catch {
    // fall through: corrupt value
  }
  clearSession()
  return null
}

/** Store a new session; `expiresInSeconds` is the login response's `expires_in`. */
export function saveSession(accessToken: string, expiresInSeconds: number): StoredSession {
  const session: StoredSession = {
    accessToken,
    expiresAt: Date.now() + expiresInSeconds * 1000,
  }
  window.sessionStorage.setItem(STORAGE_KEY, JSON.stringify(session))
  return session
}

export function clearSession(): void {
  try {
    window.sessionStorage.removeItem(STORAGE_KEY)
  } catch {
    // storage unavailable: nothing is stored either
  }
}

export function isSessionExpired(session: StoredSession, now: number = Date.now()): boolean {
  return session.expiresAt <= now
}
