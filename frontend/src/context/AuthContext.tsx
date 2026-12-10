// Authentication state for the whole app.
//
// Lifecycle:
// - Start: no stored token → unauthenticated. Expired token → cleared,
//   unauthenticated. Otherwise GET /users/me: success → authenticated; 401 →
//   cleared, unauthenticated; any other failure (network, server) → "error",
//   keeping the stored token so the user can retry.
// - Login stores the token and its expiry in sessionStorage; registration then
//   logs in with the same credentials. Logout only clears local state: there is
//   no backend logout and no refresh token.
// - The session ends when the token expires, or when an authenticated request
//   gets a 401 (through the API client's unauthorized handler).

import { createContext, useCallback, useEffect, useMemo, useRef, useState } from 'react'
import type { ReactNode } from 'react'

import { ApiError, isUnauthorizedError, setUnauthorizedHandler } from '../services/apiClient'
import { fetchCurrentUser, loginUser, registerUser } from '../services/auth'
import { clearSession, isSessionExpired, readSession, saveSession } from '../services/session'
import type { LoginRequest, RegisterRequest, UserPublic } from '../types/api'

export type AuthStatus = 'initializing' | 'authenticated' | 'unauthenticated' | 'error'

/** Registration succeeded but the automatic login after it did not. */
export class RegisteredButLoginFailedError extends Error {
  constructor(cause: unknown) {
    super('The account was created, but signing in failed.', { cause })
    this.name = 'RegisteredButLoginFailedError'
  }
}

export interface RegisterOptions {
  /** Called once the account exists, before the automatic login. */
  onAccountCreated?: () => void
}

export interface AuthContextValue {
  status: AuthStatus
  user: UserPublic | null
  /** Why the stored session could not be checked (only when status is "error"). */
  initError: ApiError | null
  /** The previous session ended because the token expired or was rejected. */
  sessionExpired: boolean
  login: (credentials: LoginRequest) => Promise<void>
  register: (request: RegisterRequest, options?: RegisterOptions) => Promise<void>
  logout: () => void
  retryInitialization: () => void
}

export const AuthContext = createContext<AuthContextValue | null>(null)

interface AuthState {
  status: AuthStatus
  user: UserPublic | null
  initError: ApiError | null
  sessionExpired: boolean
}

function signedOut(sessionExpired: boolean): AuthState {
  return { status: 'unauthenticated', user: null, initError: null, sessionExpired }
}

// setTimeout's maximum delay (~24.8 days); tokens live at most 7 days.
const MAX_TIMER_DELAY_MS = 2 ** 31 - 1

export function AuthProvider({ children }: { children: ReactNode }) {
  const [state, setState] = useState<AuthState>(() =>
    readSession() === null
      ? signedOut(false)
      : { status: 'initializing', user: null, initError: null, sessionExpired: false },
  )
  // Incremented whenever the session changes, so a stale /users/me answer from
  // an earlier initialization attempt is ignored.
  const generation = useRef(0)

  const endSession = useCallback((expired: boolean) => {
    generation.current += 1
    clearSession()
    setState(signedOut(expired))
  }, [])

  useEffect(() => {
    setUnauthorizedHandler(() => endSession(true))
    return () => setUnauthorizedHandler(null)
  }, [endSession])

  const initialize = useCallback(async () => {
    const attempt = ++generation.current
    const session = readSession()
    if (session === null) {
      setState(signedOut(false))
      return
    }
    if (isSessionExpired(session)) {
      endSession(true)
      return
    }
    setState({ status: 'initializing', user: null, initError: null, sessionExpired: false })
    try {
      const user = await fetchCurrentUser()
      if (attempt !== generation.current) return
      setState({ status: 'authenticated', user, initError: null, sessionExpired: false })
    } catch (error) {
      if (attempt !== generation.current) return
      if (isUnauthorizedError(error)) {
        endSession(true)
        return
      }
      setState({
        status: 'error',
        user: null,
        initError:
          error instanceof ApiError
            ? error
            : new ApiError('invalid_response', null, 'UNKNOWN_ERROR', String(error)),
        sessionExpired: false,
      })
    }
  }, [endSession])

  useEffect(() => {
    void initialize()
  }, [initialize])

  // End the session when the token expires while the app is open.
  useEffect(() => {
    if (state.status !== 'authenticated') return
    const session = readSession()
    if (session === null) return
    const delay = Math.max(session.expiresAt - Date.now(), 0)
    if (delay > MAX_TIMER_DELAY_MS) return
    const timer = window.setTimeout(() => endSession(true), delay)
    return () => window.clearTimeout(timer)
  }, [state.status, endSession])

  const login = useCallback(async (credentials: LoginRequest) => {
    const result = await loginUser(credentials)
    generation.current += 1
    saveSession(result.access_token, result.expires_in)
    setState({ status: 'authenticated', user: result.user, initError: null, sessionExpired: false })
  }, [])

  const register = useCallback(
    async (request: RegisterRequest, options?: RegisterOptions) => {
      await registerUser(request)
      options?.onAccountCreated?.()
      try {
        await login({ email: request.email, password: request.password })
      } catch (error) {
        throw new RegisteredButLoginFailedError(error)
      }
    },
    [login],
  )

  const logout = useCallback(() => endSession(false), [endSession])

  const retryInitialization = useCallback(() => {
    void initialize()
  }, [initialize])

  const value = useMemo<AuthContextValue>(
    () => ({ ...state, login, register, logout, retryInitialization }),
    [state, login, register, logout, retryInitialization],
  )

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>
}
