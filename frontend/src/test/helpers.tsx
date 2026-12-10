// Shared test helpers: a routed fetch mock, response builders and an app renderer.
// Tests never talk to a real backend.

import { render } from '@testing-library/react'
import { MemoryRouter } from 'react-router'
import { vi } from 'vitest'

import App from '../App'
import { AuthProvider } from '../context/AuthContext'
import { API_BASE_URL } from '../services/apiClient'
import type { UserPublic } from '../types/api'

export const USER: UserPublic = {
  id: 7,
  name: 'Ada Lovelace',
  email: 'ada@example.com',
  created_at: '2026-11-20T10:00:00Z',
}

export const TOKEN = 'header.payload.signature'

export function jsonResponse(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

export function errorResponse(status: number, code: string, message = 'Error.'): Response {
  return jsonResponse(status, { error: { code, message } })
}

export function loginSuccess(user: UserPublic = USER, expiresIn = 1800): Response {
  return jsonResponse(200, {
    data: { access_token: TOKEN, token_type: 'Bearer', expires_in: expiresIn, user },
  })
}

export interface RecordedRequest {
  method: string
  path: string
  headers: Record<string, string>
  body: unknown
}

type RouteHandler = (request: RecordedRequest) => Response | Promise<Response>

/**
 * Replace fetch with a mock answering "METHOD /path" routes (paths relative to
 * the API base). An unexpected request fails the test.
 */
export function mockApi(routes: Record<string, RouteHandler>) {
  const requests: RecordedRequest[] = []
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input)
    if (!url.startsWith(API_BASE_URL)) throw new Error(`Unexpected URL ${url}`)
    const method = init?.method ?? 'GET'
    const path = url.slice(API_BASE_URL.length)
    const request: RecordedRequest = {
      method,
      path,
      headers: { ...(init?.headers as Record<string, string> | undefined) },
      body: typeof init?.body === 'string' ? JSON.parse(init.body) : undefined,
    }
    requests.push(request)
    const handler = routes[`${method} ${path}`]
    if (!handler) throw new Error(`Unexpected request ${method} ${path}`)
    return handler(request)
  })
  vi.stubGlobal('fetch', fetchMock)
  return { fetchMock, requests }
}

/** Store a session the way a login would (expiry relative to now). */
export function storeSession(expiresInSeconds = 1800, token = TOKEN): void {
  window.sessionStorage.setItem(
    'feedmind.session',
    JSON.stringify({ accessToken: token, expiresAt: Date.now() + expiresInSeconds * 1000 }),
  )
}

export function storedSession(): unknown {
  const raw = window.sessionStorage.getItem('feedmind.session')
  return raw === null ? null : JSON.parse(raw)
}

export function deferred<T>() {
  let resolve!: (value: T) => void
  let reject!: (reason: unknown) => void
  const promise = new Promise<T>((res, rej) => {
    resolve = res
    reject = rej
  })
  return { promise, resolve, reject }
}

/** Render the whole app (router + auth) at `path`. */
export function renderApp(path = '/') {
  return render(
    <MemoryRouter initialEntries={[path]}>
      <AuthProvider>
        <App />
      </AuthProvider>
    </MemoryRouter>,
  )
}
