import { act, renderHook, waitFor } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'

import { useAuth } from '../hooks/useAuth'
import { ApiError } from '../services/apiClient'
import { fetchCurrentUser } from '../services/auth'
import {
  TOKEN,
  USER,
  errorResponse,
  jsonResponse,
  loginSuccess,
  mockApi,
  storeSession,
  storedSession,
} from '../test/helpers'
import { AuthProvider, RegisteredButLoginFailedError } from './AuthContext'

function renderAuth() {
  return renderHook(() => useAuth(), { wrapper: AuthProvider })
}

const CREDENTIALS = { email: USER.email, password: 'correct horse' }

describe('initialization', () => {
  it('starts unauthenticated without a stored token', () => {
    const { fetchMock } = mockApi({})

    const { result } = renderAuth()

    expect(result.current.status).toBe('unauthenticated')
    expect(result.current.user).toBeNull()
    expect(fetchMock).not.toHaveBeenCalled()
  })

  it('restores the user from a valid stored token', async () => {
    storeSession()
    const { requests } = mockApi({ 'GET /users/me': () => jsonResponse(200, { data: USER }) })

    const { result } = renderAuth()

    expect(result.current.status).toBe('initializing')
    await waitFor(() => expect(result.current.status).toBe('authenticated'))
    expect(result.current.user).toEqual(USER)
    expect(requests[0].headers.Authorization).toBe(`Bearer ${TOKEN}`)
  })

  it('clears an expired token without calling the backend', async () => {
    storeSession(-1)
    const { fetchMock } = mockApi({})

    const { result } = renderAuth()

    await waitFor(() => expect(result.current.status).toBe('unauthenticated'))
    expect(result.current.sessionExpired).toBe(true)
    expect(storedSession()).toBeNull()
    expect(fetchMock).not.toHaveBeenCalled()
  })

  it('clears a token the backend rejects', async () => {
    storeSession()
    mockApi({ 'GET /users/me': () => errorResponse(401, 'UNAUTHORIZED') })

    const { result } = renderAuth()

    await waitFor(() => expect(result.current.status).toBe('unauthenticated'))
    expect(result.current.sessionExpired).toBe(true)
    expect(storedSession()).toBeNull()
  })

  it('keeps the token and offers a retry when the backend is unreachable', async () => {
    storeSession()
    let online = false
    mockApi({
      'GET /users/me': () => {
        if (!online) throw new TypeError('Failed to fetch')
        return jsonResponse(200, { data: USER })
      },
    })

    const { result } = renderAuth()

    await waitFor(() => expect(result.current.status).toBe('error'))
    expect(result.current.initError?.kind).toBe('network')
    expect(storedSession()).not.toBeNull()

    online = true
    act(() => result.current.retryInitialization())

    await waitFor(() => expect(result.current.status).toBe('authenticated'))
    expect(result.current.user).toEqual(USER)
  })

  it('does not treat a server error as invalid authentication', async () => {
    storeSession()
    mockApi({ 'GET /users/me': () => errorResponse(503, 'SERVICE_UNAVAILABLE') })

    const { result } = renderAuth()

    await waitFor(() => expect(result.current.status).toBe('error'))
    expect(result.current.initError?.status).toBe(503)
    expect(storedSession()).not.toBeNull()
  })
})

describe('login', () => {
  it('stores the token with its expiry and signs the user in', async () => {
    const { requests } = mockApi({ 'POST /auth/login': () => loginSuccess(USER, 1800) })
    const { result } = renderAuth()
    const before = Date.now()

    await act(() => result.current.login(CREDENTIALS))

    expect(result.current.status).toBe('authenticated')
    expect(result.current.user).toEqual(USER)
    expect(requests[0].body).toEqual(CREDENTIALS)
    const session = storedSession() as { accessToken: string; expiresAt: number }
    expect(session.accessToken).toBe(TOKEN)
    expect(session.expiresAt).toBeGreaterThanOrEqual(before + 1800 * 1000)
    expect(session.expiresAt).toBeLessThanOrEqual(Date.now() + 1800 * 1000)
  })

  it('rejects invalid credentials without storing anything', async () => {
    mockApi({ 'POST /auth/login': () => errorResponse(401, 'INVALID_CREDENTIALS') })
    const { result } = renderAuth()

    let caught: unknown
    await act(async () => {
      await result.current.login(CREDENTIALS).catch((error: unknown) => {
        caught = error
      })
    })

    expect(caught).toBeInstanceOf(ApiError)
    expect((caught as ApiError).code).toBe('INVALID_CREDENTIALS')
    expect(result.current.status).toBe('unauthenticated')
    expect(result.current.sessionExpired).toBe(false)
    expect(storedSession()).toBeNull()
  })

  it('rejects a malformed login response', async () => {
    mockApi({ 'POST /auth/login': () => jsonResponse(200, { data: { access_token: TOKEN } }) })
    const { result } = renderAuth()

    await act(async () => {
      await expect(result.current.login(CREDENTIALS)).rejects.toMatchObject({
        kind: 'invalid_response',
      })
    })

    expect(result.current.status).toBe('unauthenticated')
    expect(storedSession()).toBeNull()
  })
})

describe('registration', () => {
  const REGISTRATION = { name: USER.name, ...CREDENTIALS }

  it('registers, then logs in with the submitted credentials', async () => {
    const { requests } = mockApi({
      'POST /auth/register': () => jsonResponse(201, { data: USER }),
      'POST /auth/login': () => loginSuccess(),
    })
    const onAccountCreated = vi.fn()
    const { result } = renderAuth()

    await act(() => result.current.register(REGISTRATION, { onAccountCreated }))

    expect(requests.map((r) => `${r.method} ${r.path}`)).toEqual([
      'POST /auth/register',
      'POST /auth/login',
    ])
    expect(requests[0].body).toEqual(REGISTRATION)
    expect(requests[1].body).toEqual(CREDENTIALS)
    expect(onAccountCreated).toHaveBeenCalledTimes(1)
    expect(result.current.status).toBe('authenticated')
    expect(storedSession()).not.toBeNull()
  })

  it('does not log in when registration fails', async () => {
    const { requests } = mockApi({
      'POST /auth/register': () => errorResponse(409, 'EMAIL_ALREADY_REGISTERED'),
    })
    const { result } = renderAuth()

    await act(async () => {
      await expect(result.current.register(REGISTRATION)).rejects.toMatchObject({
        code: 'EMAIL_ALREADY_REGISTERED',
      })
    })

    expect(requests).toHaveLength(1)
    expect(result.current.status).toBe('unauthenticated')
  })

  it('reports when the account was created but the login after it failed', async () => {
    mockApi({
      'POST /auth/register': () => jsonResponse(201, { data: USER }),
      'POST /auth/login': () => {
        throw new TypeError('Failed to fetch')
      },
    })
    const { result } = renderAuth()

    let caught: unknown
    await act(async () => {
      await result.current.register(REGISTRATION).catch((error: unknown) => {
        caught = error
      })
    })

    expect(caught).toBeInstanceOf(RegisteredButLoginFailedError)
    expect((caught as RegisteredButLoginFailedError).cause).toMatchObject({ kind: 'network' })
    expect(result.current.status).toBe('unauthenticated')
  })
})

describe('ending the session', () => {
  it('logs out locally, even with the backend unreachable', async () => {
    storeSession()
    mockApi({ 'GET /users/me': () => jsonResponse(200, { data: USER }) })
    const { result } = renderAuth()
    await waitFor(() => expect(result.current.status).toBe('authenticated'))
    vi.stubGlobal('fetch', vi.fn().mockRejectedValue(new TypeError('Failed to fetch')))

    act(() => result.current.logout())

    expect(result.current.status).toBe('unauthenticated')
    expect(result.current.user).toBeNull()
    expect(result.current.sessionExpired).toBe(false)
    expect(storedSession()).toBeNull()
    expect(fetch).not.toHaveBeenCalled()
  })

  it('ends the session when a protected request gets a 401', async () => {
    storeSession()
    let valid = true
    mockApi({
      'GET /users/me': () =>
        valid ? jsonResponse(200, { data: USER }) : errorResponse(401, 'UNAUTHORIZED'),
    })
    const { result } = renderAuth()
    await waitFor(() => expect(result.current.status).toBe('authenticated'))

    valid = false
    await act(async () => {
      await fetchCurrentUser().catch(() => undefined)
    })

    expect(result.current.status).toBe('unauthenticated')
    expect(result.current.sessionExpired).toBe(true)
    expect(storedSession()).toBeNull()
  })

  it('ends the session when the token expires while signed in', async () => {
    mockApi({ 'POST /auth/login': () => loginSuccess(USER, 0.2) })
    const { result } = renderAuth()

    await act(() => result.current.login(CREDENTIALS))
    expect(result.current.status).toBe('authenticated')

    await waitFor(() => expect(result.current.status).toBe('unauthenticated'), { timeout: 2000 })
    expect(result.current.sessionExpired).toBe(true)
    expect(storedSession()).toBeNull()
  })
})
