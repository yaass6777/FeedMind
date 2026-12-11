import { describe, expect, it } from 'vitest'

import {
  TOKEN,
  errorResponse,
  jsonResponse,
  makeFollowedSource,
  makeSource,
  mockApi,
  pageResponse,
  storeSession,
} from '../test/helpers'
import {
  fetchFollowedSources,
  fetchSource,
  fetchSources,
  followSource,
  unfollowSource,
} from './sources'

describe('fetchSources', () => {
  it('requests a page of the catalog with the session token', async () => {
    storeSession()
    const { requests } = mockApi({
      'GET /sources': () => pageResponse([makeSource(1), makeSource(2, { is_followed: true })], 24),
    })

    const page = await fetchSources()

    expect(Object.fromEntries(requests[0].query)).toEqual({ limit: '20', offset: '0' })
    expect(requests[0].headers.Authorization).toBe(`Bearer ${TOKEN}`)
    expect(page.total).toBe(24)
    expect(page.items.map((source) => [source.name, source.is_followed])).toEqual([
      ['Source 1', false],
      ['Source 2', true],
    ])
  })

  it('requests later pages by offset', async () => {
    storeSession()
    const { requests } = mockApi({ 'GET /sources': () => pageResponse([], 24, 20) })

    await fetchSources(20)

    expect(requests[0].query.get('offset')).toBe('20')
  })

  it('rejects a malformed page', async () => {
    storeSession()
    mockApi({ 'GET /sources': () => pageResponse([{ id: 1, name: 'No category' }]) })

    await expect(fetchSources()).rejects.toMatchObject({ kind: 'invalid_response' })
  })

  it('passes API errors through', async () => {
    storeSession()
    mockApi({ 'GET /sources': () => errorResponse(500, 'INTERNAL_SERVER_ERROR') })

    await expect(fetchSources()).rejects.toMatchObject({ kind: 'http', status: 500 })
  })
})

describe('fetchSource', () => {
  it('returns one source', async () => {
    storeSession()
    mockApi({ 'GET /sources/7': () => jsonResponse(200, { data: makeSource(7, { description: null }) }) })

    await expect(fetchSource(7)).resolves.toEqual(makeSource(7, { description: null }))
  })

  it('reports an unknown source as SOURCE_NOT_FOUND', async () => {
    storeSession()
    mockApi({ 'GET /sources/99': () => errorResponse(404, 'SOURCE_NOT_FOUND') })

    await expect(fetchSource(99)).rejects.toMatchObject({ status: 404, code: 'SOURCE_NOT_FOUND' })
  })
})

describe('followed sources', () => {
  it('lists the followed sources', async () => {
    storeSession()
    const followed = [makeFollowedSource(3), makeFollowedSource(4, { is_active: false })]
    const { requests } = mockApi({ 'GET /users/me/sources': () => pageResponse(followed) })

    await expect(fetchFollowedSources()).resolves.toMatchObject({ items: followed, total: 2 })
    expect(Object.fromEntries(requests[0].query)).toEqual({ limit: '20', offset: '0' })
  })

  it('follows and unfollows with POST and DELETE', async () => {
    storeSession()
    const { requests } = mockApi({
      'POST /users/me/sources/5': () => jsonResponse(201, { data: makeFollowedSource(5) }),
      'DELETE /users/me/sources/5': () => new Response(null, { status: 204 }),
    })

    await expect(followSource(5)).resolves.toMatchObject({ id: 5, is_active: true })
    await expect(unfollowSource(5)).resolves.toBeUndefined()
    expect(requests.map((r) => `${r.method} ${r.path}`)).toEqual([
      'POST /users/me/sources/5',
      'DELETE /users/me/sources/5',
    ])
  })

  it('passes follow conflicts and unfollow misses through with their codes', async () => {
    storeSession()
    mockApi({
      'POST /users/me/sources/5': () => errorResponse(409, 'ALREADY_FOLLOWING'),
      'DELETE /users/me/sources/5': () => errorResponse(404, 'NOT_FOLLOWING'),
    })

    await expect(followSource(5)).rejects.toMatchObject({ code: 'ALREADY_FOLLOWING' })
    await expect(unfollowSource(5)).rejects.toMatchObject({ code: 'NOT_FOLLOWING' })
  })
})
