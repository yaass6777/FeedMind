// Shared test helpers: a routed fetch mock, response builders and an app renderer.
// Tests never talk to a real backend.

import { render } from '@testing-library/react'
import { MemoryRouter } from 'react-router'
import { vi } from 'vitest'

import App from '../App'
import { AuthProvider } from '../context/AuthContext'
import { API_BASE_URL } from '../services/apiClient'
import type {
  Article,
  BookmarkedArticle,
  CatalogSource,
  Category,
  FollowedSource,
  HistoryArticle,
  UserPublic,
} from '../types/api'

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
  /** Path relative to the API base, without the query string. */
  path: string
  query: URLSearchParams
  headers: Record<string, string>
  body: unknown
}

type RouteHandler = (request: RecordedRequest) => Response | Promise<Response>

/**
 * Replace fetch with a mock answering "METHOD /path" routes (paths relative to
 * the API base, query string excluded). An unexpected request fails the test.
 */
export function mockApi(routes: Record<string, RouteHandler>) {
  const requests: RecordedRequest[] = []
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input)
    if (!url.startsWith(API_BASE_URL)) throw new Error(`Unexpected URL ${url}`)
    const method = init?.method ?? 'GET'
    const [path, query = ''] = url.slice(API_BASE_URL.length).split('?')
    const request: RecordedRequest = {
      method,
      path,
      query: new URLSearchParams(query),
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

// --- Feed fixtures --------------------------------------------------------------------

export const CATEGORIES: Category[] = [
  { id: 1, name: 'Technology', slug: 'technology', description: null },
  { id: 5, name: 'Science', slug: 'science', description: 'Research and discoveries.' },
]

/** An article as `GET /feed` returns it; override any field. */
export function makeArticle(id: number, overrides: Partial<Article> = {}): Article {
  return {
    id,
    title: `Article ${id}`,
    description: `Summary of article ${id}.`,
    original_url: `https://publisher.example/articles/${id}`,
    canonical_url: `https://publisher.example/articles/${id}`,
    author: null,
    image_url: null,
    published_at: '2026-12-10T08:30:00Z',
    sources: [{ id: 3, name: 'Example Times' }],
    categories: [{ id: 1, name: 'Technology', slug: 'technology' }],
    is_bookmarked: false,
    is_read: false,
    feedback: null,
    ...overrides,
  }
}

export function feedResponse(items: Article[], total = items.length, offset = 0): Response {
  return jsonResponse(200, { data: { items, total, limit: 20, offset } })
}

/** Routes for the signed-in app's first screen: an empty feed and the categories. */
export function appRoutes(items: Article[] = []) {
  return {
    'GET /feed': () => feedResponse(items),
    'GET /categories': () => jsonResponse(200, { data: CATEGORIES }),
  }
}

// --- Library fixtures -----------------------------------------------------------------

/** A bookmarked article as `GET /users/me/bookmarks` returns it. */
export function makeBookmarkedArticle(
  id: number,
  overrides: Partial<BookmarkedArticle> = {},
): BookmarkedArticle {
  return { ...makeArticle(id, { is_bookmarked: true }), bookmarked_at: '2026-12-11T09:00:00Z', ...overrides }
}

/** An opened article as `GET /users/me/history` returns it. */
export function makeHistoryArticle(id: number, overrides: Partial<HistoryArticle> = {}): HistoryArticle {
  return {
    ...makeArticle(id),
    first_opened_at: '2026-12-09T10:00:00Z',
    last_opened_at: '2026-12-11T10:00:00Z',
    ...overrides,
  }
}

// --- Source fixtures ------------------------------------------------------------------

/** A catalog source as `GET /sources` returns it; override any field. */
export function makeSource(id: number, overrides: Partial<CatalogSource> = {}): CatalogSource {
  return {
    id,
    name: `Source ${id}`,
    feed_url: `https://source${id}.example/feed.xml`,
    website_url: `https://source${id}.example/`,
    description: `About source ${id}.`,
    category: { id: 1, name: 'Technology', slug: 'technology' },
    is_followed: false,
    ...overrides,
  }
}

/** A followed source as `GET /users/me/sources` returns it; override any field. */
export function makeFollowedSource(id: number, overrides: Partial<FollowedSource> = {}): FollowedSource {
  const { is_followed: _ignored, ...base } = makeSource(id)
  return { ...base, is_active: true, followed_at: '2026-12-01T09:00:00Z', ...overrides }
}

/** A `{items, total, limit, offset}` page response. */
export function pageResponse<T>(items: T[], total = items.length, offset = 0): Response {
  return jsonResponse(200, { data: { items, total, limit: 20, offset } })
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
