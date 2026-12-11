import { describe, expect, it, vi } from 'vitest'

import {
  CATEGORIES,
  TOKEN,
  errorResponse,
  feedResponse,
  jsonResponse,
  makeArticle,
  mockApi,
  storeSession,
} from '../test/helpers'
import { ApiError } from './apiClient'
import {
  fetchCategories,
  fetchFeed,
  markArticleRead,
  markArticleUnread,
  recordArticleOpen,
  removeArticleFeedback,
  setArticleFeedback,
} from './articles'

describe('fetchFeed', () => {
  it('requests the recommended feed with pagination and the session token', async () => {
    storeSession()
    const { requests } = mockApi({ 'GET /feed': () => feedResponse([makeArticle(1)], 41) })

    const page = await fetchFeed({ sort: 'recommended', categoryId: null })

    expect(requests[0].query.get('sort')).toBe('recommended')
    expect(requests[0].query.get('limit')).toBe('20')
    expect(requests[0].query.get('offset')).toBe('0')
    expect(requests[0].query.has('category_id')).toBe(false)
    expect(requests[0].headers.Authorization).toBe(`Bearer ${TOKEN}`)
    expect(page).toEqual({ items: [makeArticle(1)], total: 41, limit: 20, offset: 0 })
  })

  it('requests the latest feed for a category and offset', async () => {
    storeSession()
    const { requests } = mockApi({ 'GET /feed': () => feedResponse([], 0, 40) })

    await fetchFeed({ sort: 'latest', categoryId: 5, offset: 40 })

    expect(Object.fromEntries(requests[0].query)).toEqual({
      sort: 'latest',
      limit: '20',
      offset: '40',
      category_id: '5',
    })
  })

  it('rejects a response that is not a page of articles', async () => {
    storeSession()
    mockApi({ 'GET /feed': () => jsonResponse(200, { data: { items: [{ id: 1 }], total: 1 } }) })

    await expect(fetchFeed({ sort: 'latest', categoryId: null })).rejects.toMatchObject({
      kind: 'invalid_response',
    })
  })

  it('passes API errors and network failures through as ApiError', async () => {
    storeSession()
    mockApi({ 'GET /feed': () => errorResponse(422, 'VALIDATION_ERROR') })
    await expect(fetchFeed({ sort: 'latest', categoryId: null })).rejects.toMatchObject({
      kind: 'http',
      status: 422,
    })

    vi.stubGlobal('fetch', vi.fn().mockRejectedValue(new TypeError('Failed to fetch')))
    const failure = fetchFeed({ sort: 'latest', categoryId: null })
    await expect(failure).rejects.toBeInstanceOf(ApiError)
    await expect(failure).rejects.toMatchObject({ kind: 'network' })
  })
})

describe('fetchCategories', () => {
  it('returns the category list', async () => {
    storeSession()
    mockApi({ 'GET /categories': () => jsonResponse(200, { data: CATEGORIES }) })

    await expect(fetchCategories()).resolves.toEqual(CATEGORIES)
  })

  it('rejects a malformed list', async () => {
    storeSession()
    mockApi({ 'GET /categories': () => jsonResponse(200, { data: { items: [] } }) })

    await expect(fetchCategories()).rejects.toMatchObject({ kind: 'invalid_response' })
  })
})

describe('article interactions', () => {
  it('uses the backend endpoints and bodies', async () => {
    storeSession()
    const { requests } = mockApi({
      'POST /articles/9/open': () =>
        jsonResponse(200, {
          data: {
            article_id: 9,
            original_url: 'https://publisher.example/articles/9',
            first_opened_at: '2026-12-11T10:00:00Z',
            last_opened_at: '2026-12-11T10:00:00Z',
          },
        }),
      'PUT /articles/9/read': () => new Response(null, { status: 204 }),
      'DELETE /articles/9/read': () => new Response(null, { status: 204 }),
      'PUT /articles/9/feedback': () =>
        jsonResponse(200, {
          data: {
            article_id: 9,
            feedback_type: 'LIKE',
            created_at: '2026-12-11T10:00:00Z',
            updated_at: '2026-12-11T10:00:00Z',
          },
        }),
      'DELETE /articles/9/feedback': () => new Response(null, { status: 204 }),
    })

    await expect(recordArticleOpen(9)).resolves.toMatchObject({ article_id: 9 })
    await expect(markArticleRead(9)).resolves.toBeUndefined()
    await expect(markArticleUnread(9)).resolves.toBeUndefined()
    await expect(setArticleFeedback(9, 'LIKE')).resolves.toMatchObject({ feedback_type: 'LIKE' })
    await expect(removeArticleFeedback(9)).resolves.toBeUndefined()

    expect(requests.map((r) => `${r.method} ${r.path}`)).toEqual([
      'POST /articles/9/open',
      'PUT /articles/9/read',
      'DELETE /articles/9/read',
      'PUT /articles/9/feedback',
      'DELETE /articles/9/feedback',
    ])
    expect(requests[3].body).toEqual({ feedback_type: 'LIKE' })
  })
})
