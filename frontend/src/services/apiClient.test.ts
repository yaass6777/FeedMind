import { afterEach, describe, expect, it, vi } from 'vitest'

import { TOKEN, errorResponse, jsonResponse, mockApi, storeSession } from '../test/helpers'
import {
  API_BASE_URL,
  ApiError,
  DEFAULT_API_BASE_URL,
  apiRequest,
  resolveApiBaseUrl,
  setUnauthorizedHandler,
} from './apiClient'

afterEach(() => setUnauthorizedHandler(null))

async function captureError(promise: Promise<unknown>): Promise<ApiError> {
  try {
    await promise
  } catch (error) {
    if (error instanceof ApiError) return error
    throw error
  }
  throw new Error('Expected the request to fail')
}

describe('resolveApiBaseUrl', () => {
  it('uses the local default when nothing is configured', () => {
    expect(resolveApiBaseUrl(undefined)).toBe('http://localhost:8000/api/v1')
    expect(resolveApiBaseUrl('  ')).toBe(DEFAULT_API_BASE_URL)
  })

  it('includes /api/v1 exactly once', () => {
    expect(resolveApiBaseUrl('http://api.test:8000')).toBe('http://api.test:8000/api/v1')
    expect(resolveApiBaseUrl('http://api.test:8000/')).toBe('http://api.test:8000/api/v1')
    expect(resolveApiBaseUrl('http://api.test:8000/api/v1')).toBe('http://api.test:8000/api/v1')
    expect(resolveApiBaseUrl('https://api.test/api/v1//')).toBe('https://api.test/api/v1')
    expect(resolveApiBaseUrl('/api/v1')).toBe('/api/v1')
  })

  it('is built from VITE_API_BASE_URL', () => {
    expect(API_BASE_URL).toBe(resolveApiBaseUrl(import.meta.env.VITE_API_BASE_URL))
  })
})

describe('apiRequest', () => {
  it('sends JSON to the base URL and returns the data envelope', async () => {
    const { fetchMock, requests } = mockApi({
      'POST /auth/login': () => jsonResponse(200, { data: { ok: true } }),
    })

    const data = await apiRequest('/auth/login', {
      method: 'POST',
      body: { email: 'a@b.co', password: 'secret' },
      auth: false,
    })

    expect(data).toEqual({ ok: true })
    expect(fetchMock).toHaveBeenCalledWith(
      `${API_BASE_URL}/auth/login`,
      expect.objectContaining({ method: 'POST', body: '{"email":"a@b.co","password":"secret"}' }),
    )
    expect(requests[0].headers['Content-Type']).toBe('application/json')
    expect(requests[0].headers.Authorization).toBeUndefined()
  })

  it('attaches the stored Bearer token to authenticated requests', async () => {
    storeSession()
    const { requests } = mockApi({ 'GET /users/me': () => jsonResponse(200, { data: 1 }) })

    await apiRequest('/users/me')

    expect(requests[0].headers.Authorization).toBe(`Bearer ${TOKEN}`)
    expect(requests[0].headers['Content-Type']).toBeUndefined()
  })

  it('never attaches the token to public requests', async () => {
    storeSession()
    const { requests } = mockApi({
      'POST /auth/register': () => jsonResponse(201, { data: {} }),
    })

    await apiRequest('/auth/register', { method: 'POST', body: {}, auth: false })

    expect(requests[0].headers.Authorization).toBeUndefined()
  })

  it('resolves 204 responses to undefined', async () => {
    storeSession()
    mockApi({ 'DELETE /things/1': () => new Response(null, { status: 204 }) })

    await expect(apiRequest<void>('/things/1', { method: 'DELETE' })).resolves.toBeUndefined()
  })

  it('parses the error envelope', async () => {
    mockApi({
      'POST /auth/register': () =>
        errorResponse(409, 'EMAIL_ALREADY_REGISTERED', 'An account with this email already exists.'),
    })

    const error = await captureError(
      apiRequest('/auth/register', { method: 'POST', body: {}, auth: false }),
    )

    expect(error).toMatchObject({
      kind: 'http',
      status: 409,
      code: 'EMAIL_ALREADY_REGISTERED',
      message: 'An account with this email already exists.',
    })
  })

  it('handles error responses that are not FeedMind envelopes', async () => {
    mockApi({
      'POST /auth/login': () => new Response('<html>Bad Gateway</html>', { status: 502 }),
    })

    const error = await captureError(
      apiRequest('/auth/login', { method: 'POST', body: {}, auth: false }),
    )

    expect(error).toMatchObject({ kind: 'http', status: 502, code: 'HTTP_502' })
  })

  it('reports network failures separately from HTTP errors', async () => {
    vi.stubGlobal('fetch', vi.fn().mockRejectedValue(new TypeError('Failed to fetch')))

    const error = await captureError(
      apiRequest('/auth/login', { method: 'POST', body: {}, auth: false }),
    )

    expect(error).toMatchObject({ kind: 'network', status: null, code: 'NETWORK_ERROR' })
  })

  it.each([
    ['a non-JSON body', () => new Response('not json', { status: 200 })],
    ['JSON without a data envelope', () => jsonResponse(200, { id: 1 })],
    ['an empty body', () => new Response('', { status: 200 })],
  ])('rejects a successful response with %s', async (_label, respond) => {
    mockApi({ 'POST /auth/login': respond })

    const error = await captureError(
      apiRequest('/auth/login', { method: 'POST', body: {}, auth: false }),
    )

    expect(error).toMatchObject({ kind: 'invalid_response', code: 'INVALID_RESPONSE' })
  })
})

describe('401 handling', () => {
  it('ends the session when an authenticated request is rejected', async () => {
    storeSession()
    const onUnauthorized = vi.fn()
    setUnauthorizedHandler(onUnauthorized)
    mockApi({ 'GET /users/me': () => errorResponse(401, 'UNAUTHORIZED') })

    const error = await captureError(apiRequest('/users/me'))

    expect(error.status).toBe(401)
    expect(onUnauthorized).toHaveBeenCalledTimes(1)
  })

  it('treats a 401 from login as invalid credentials, not as a lost session', async () => {
    storeSession()
    const onUnauthorized = vi.fn()
    setUnauthorizedHandler(onUnauthorized)
    mockApi({
      'POST /auth/login': () => errorResponse(401, 'INVALID_CREDENTIALS', 'Invalid email or password.'),
    })

    const error = await captureError(
      apiRequest('/auth/login', { method: 'POST', body: {}, auth: false }),
    )

    expect(error).toMatchObject({ status: 401, code: 'INVALID_CREDENTIALS' })
    expect(onUnauthorized).not.toHaveBeenCalled()
  })

  it('ignores a 401 for a token that is no longer the current session', async () => {
    storeSession(1800, 'old-token')
    const onUnauthorized = vi.fn()
    setUnauthorizedHandler(onUnauthorized)
    mockApi({
      'GET /users/me': () => {
        storeSession(1800, 'new-token') // a new login happened meanwhile
        return errorResponse(401, 'UNAUTHORIZED')
      },
    })

    await captureError(apiRequest('/users/me'))

    expect(onUnauthorized).not.toHaveBeenCalled()
  })

  it('does not send an authenticated request without a session', async () => {
    const onUnauthorized = vi.fn()
    setUnauthorizedHandler(onUnauthorized)
    const { fetchMock } = mockApi({})

    const error = await captureError(apiRequest('/users/me'))

    expect(error).toMatchObject({ status: 401, code: 'NOT_AUTHENTICATED' })
    expect(fetchMock).not.toHaveBeenCalled()
    expect(onUnauthorized).not.toHaveBeenCalled()
  })

  it('ends an expired session without sending the request', async () => {
    storeSession(-60)
    const onUnauthorized = vi.fn()
    setUnauthorizedHandler(onUnauthorized)
    const { fetchMock } = mockApi({})

    const error = await captureError(apiRequest('/users/me'))

    expect(error).toMatchObject({ status: 401, code: 'SESSION_EXPIRED' })
    expect(fetchMock).not.toHaveBeenCalled()
    expect(onUnauthorized).toHaveBeenCalledTimes(1)
  })
})
