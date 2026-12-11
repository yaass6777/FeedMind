import { describe, expect, it } from 'vitest'

import {
  CATEGORIES,
  TOKEN,
  errorResponse,
  jsonResponse,
  makeArticle,
  makeBookmarkedArticle,
  makeHistoryArticle,
  mockApi,
  pageResponse,
  storeSession,
} from '../test/helpers'
import { addBookmark, fetchBookmarks, fetchHistory, removeBookmark } from './library'
import { fetchPreferences, replacePreferences } from './preferences'

const noContent = () => new Response(null, { status: 204 })

describe('bookmarks', () => {
  it('lists a page of bookmarks with the session token', async () => {
    storeSession()
    const items = [makeBookmarkedArticle(1), makeBookmarkedArticle(2)]
    const { requests } = mockApi({ 'GET /users/me/bookmarks': () => pageResponse(items, 30) })

    await expect(fetchBookmarks()).resolves.toEqual({ items, total: 30, limit: 20, offset: 0 })
    expect(Object.fromEntries(requests[0].query)).toEqual({ limit: '20', offset: '0' })
    expect(requests[0].headers.Authorization).toBe(`Bearer ${TOKEN}`)
  })

  it('requests later pages by offset', async () => {
    storeSession()
    const { requests } = mockApi({ 'GET /users/me/bookmarks': () => pageResponse([], 30, 20) })

    await fetchBookmarks(20)

    expect(requests[0].query.get('offset')).toBe('20')
  })

  it('rejects items without bookmarked_at', async () => {
    storeSession()
    mockApi({ 'GET /users/me/bookmarks': () => pageResponse([makeArticle(1)]) })

    await expect(fetchBookmarks()).rejects.toMatchObject({ kind: 'invalid_response' })
  })

  it('adds and removes a bookmark with POST and DELETE, without a body', async () => {
    storeSession()
    const { requests } = mockApi({
      'POST /articles/4/bookmark': () =>
        jsonResponse(201, { data: { article_id: 4, bookmarked_at: '2026-12-11T09:00:00Z' } }),
      'DELETE /articles/4/bookmark': noContent,
    })

    await expect(addBookmark(4)).resolves.toEqual({ article_id: 4, bookmarked_at: '2026-12-11T09:00:00Z' })
    await expect(removeBookmark(4)).resolves.toBeUndefined()
    expect(requests.map((r) => [r.method, r.path, r.body])).toEqual([
      ['POST', '/articles/4/bookmark', undefined],
      ['DELETE', '/articles/4/bookmark', undefined],
    ])
  })

  it('passes ALREADY_BOOKMARKED, NOT_BOOKMARKED and other failures through', async () => {
    storeSession()
    mockApi({
      'POST /articles/4/bookmark': () => errorResponse(409, 'ALREADY_BOOKMARKED'),
      'DELETE /articles/4/bookmark': () => errorResponse(404, 'NOT_BOOKMARKED'),
      'POST /articles/5/bookmark': () => errorResponse(500, 'INTERNAL_SERVER_ERROR'),
    })

    await expect(addBookmark(4)).rejects.toMatchObject({ status: 409, code: 'ALREADY_BOOKMARKED' })
    await expect(removeBookmark(4)).rejects.toMatchObject({ status: 404, code: 'NOT_BOOKMARKED' })
    await expect(addBookmark(5)).rejects.toMatchObject({ kind: 'http', status: 500 })
  })
})

describe('reading history', () => {
  it('lists a page of opened articles', async () => {
    storeSession()
    const items = [makeHistoryArticle(1), makeHistoryArticle(2, { is_read: true })]
    const { requests } = mockApi({ 'GET /users/me/history': () => pageResponse(items, 2) })

    await expect(fetchHistory()).resolves.toMatchObject({ items, total: 2 })
    expect(Object.fromEntries(requests[0].query)).toEqual({ limit: '20', offset: '0' })
  })

  it('rejects items without open times', async () => {
    storeSession()
    mockApi({ 'GET /users/me/history': () => pageResponse([makeArticle(1)]) })

    await expect(fetchHistory()).rejects.toMatchObject({ kind: 'invalid_response' })
  })
})

describe('preferences', () => {
  it('reads the selected categories', async () => {
    storeSession()
    const selected = [{ id: 5, name: 'Science', slug: 'science' }]
    mockApi({ 'GET /users/me/preferences': () => jsonResponse(200, { data: { categories: selected } }) })

    await expect(fetchPreferences()).resolves.toEqual(selected)
  })

  it('replaces the whole selection, including with an empty list', async () => {
    storeSession()
    const { requests } = mockApi({
      'PUT /users/me/preferences': ({ body }) => {
        const ids = (body as { category_ids: number[] }).category_ids
        const categories = CATEGORIES.filter((c) => ids.includes(c.id)).map(({ id, name, slug }) => ({
          id,
          name,
          slug,
        }))
        return jsonResponse(200, { data: { categories } })
      },
    })

    await expect(replacePreferences([1, 5])).resolves.toHaveLength(2)
    await expect(replacePreferences([])).resolves.toEqual([])
    expect(requests.map((r) => r.body)).toEqual([{ category_ids: [1, 5] }, { category_ids: [] }])
  })

  it('passes UNKNOWN_CATEGORY through and rejects a malformed response', async () => {
    storeSession()
    mockApi({
      'PUT /users/me/preferences': () => errorResponse(422, 'UNKNOWN_CATEGORY'),
      'GET /users/me/preferences': () => jsonResponse(200, { data: [1, 2] }),
    })

    await expect(replacePreferences([99])).rejects.toMatchObject({ code: 'UNKNOWN_CATEGORY' })
    await expect(fetchPreferences()).rejects.toMatchObject({ kind: 'invalid_response' })
  })
})
