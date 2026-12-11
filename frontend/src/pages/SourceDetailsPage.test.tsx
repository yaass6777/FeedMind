import { fireEvent, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'

import {
  USER,
  deferred,
  errorResponse,
  jsonResponse,
  makeFollowedSource,
  makeSource,
  mockApi,
  pageResponse,
  renderApp,
  storeSession,
} from '../test/helpers'

type Routes = Parameters<typeof mockApi>[0]

function renderDetails(path: string, routes: Routes) {
  storeSession()
  const api = mockApi({
    'GET /users/me': () => jsonResponse(200, { data: USER }),
    'GET /sources': () => pageResponse([makeSource(7)]),
    ...routes,
  })
  renderApp(path)
  return api
}

describe('SourceDetailsPage', () => {
  it('shows a loading state, then the source information', async () => {
    const pending = deferred<Response>()
    renderDetails('/sources/7', { 'GET /sources/7': () => pending.promise })

    expect(await screen.findByText('Loading source…')).toBeInTheDocument()
    pending.resolve(
      jsonResponse(200, {
        data: makeSource(7, {
          name: 'NASA News',
          description: 'News releases from NASA.',
          category: { id: 5, name: 'Science', slug: 'science' },
        }),
      }),
    )

    expect(await screen.findByRole('heading', { level: 1, name: 'NASA News' })).toBeInTheDocument()
    expect(screen.getByText('News releases from NASA.')).toBeInTheDocument()
    expect(screen.getByText('Science')).toBeInTheDocument()
    const website = screen.getByRole('link', { name: /source7\.example\/(?!feed)/ })
    expect(website).toHaveAttribute('href', 'https://source7.example/')
    expect(website).toHaveAttribute('target', '_blank')
    expect(website).toHaveAttribute('rel', 'noopener noreferrer')
    expect(screen.getByRole('link', { name: /feed\.xml/ })).toHaveAttribute(
      'href',
      'https://source7.example/feed.xml',
    )
    expect(screen.getByRole('button', { name: 'Follow' })).toBeInTheDocument()
  })

  it('follows and unfollows from the details view', async () => {
    const { requests } = renderDetails('/sources/7', {
      'GET /sources/7': () => jsonResponse(200, { data: makeSource(7) }),
      'POST /users/me/sources/7': () => jsonResponse(201, { data: makeFollowedSource(7) }),
      'DELETE /users/me/sources/7': () => new Response(null, { status: 204 }),
    })
    fireEvent.click(await screen.findByRole('button', { name: 'Follow' }))

    expect(await screen.findByRole('button', { name: 'Unfollow' })).toBeEnabled()
    expect(screen.getByText('Articles from this source appear in your feed.')).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: 'Unfollow' }))
    expect(await screen.findByRole('button', { name: 'Follow' })).toBeEnabled()
    expect(requests.filter((r) => r.path === '/users/me/sources/7').map((r) => r.method)).toEqual([
      'POST',
      'DELETE',
    ])
  })

  it('keeps the follow state when the request fails', async () => {
    renderDetails('/sources/7', {
      'GET /sources/7': () => jsonResponse(200, { data: makeSource(7, { is_followed: true }) }),
      'DELETE /users/me/sources/7': () => errorResponse(500, 'INTERNAL_SERVER_ERROR'),
    })
    fireEvent.click(await screen.findByRole('button', { name: 'Unfollow' }))

    expect(await screen.findByRole('alert')).toHaveTextContent('The server is unavailable')
    expect(screen.getByRole('button', { name: 'Unfollow' })).toBeEnabled()
  })

  it('shows "not found" for an unknown source', async () => {
    renderDetails('/sources/99', { 'GET /sources/99': () => errorResponse(404, 'SOURCE_NOT_FOUND') })

    expect(await screen.findByText('Source not found.')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('link', { name: 'Browse all sources' }))
    expect(await screen.findByRole('heading', { name: 'Explore sources' })).toBeInTheDocument()
  })

  it.each(['/sources/abc', '/sources/0', '/sources/-3'])(
    'shows "not found" for the invalid id in %s without calling the API',
    async (path) => {
      const { requests } = renderDetails(path, {})

      expect(await screen.findByText('Source not found.')).toBeInTheDocument()
      expect(requests.some((r) => r.path.startsWith('/sources/'))).toBe(false)
    },
  )

  it('shows other errors with a working retry', async () => {
    let fail = true
    renderDetails('/sources/7', {
      'GET /sources/7': () =>
        fail ? errorResponse(503, 'SERVICE_UNAVAILABLE') : jsonResponse(200, { data: makeSource(7) }),
    })

    expect(await screen.findByRole('alert')).toHaveTextContent('This source could not be loaded.')
    fail = false
    fireEvent.click(screen.getByRole('button', { name: 'Try again' }))

    expect(await screen.findByRole('heading', { level: 1, name: 'Source 7' })).toBeInTheDocument()
  })

  it('links back to the catalog', async () => {
    renderDetails('/sources/7', { 'GET /sources/7': () => jsonResponse(200, { data: makeSource(7) }) })
    await screen.findByRole('heading', { level: 1, name: 'Source 7' })

    fireEvent.click(screen.getByRole('link', { name: '← All sources' }))

    expect(await screen.findByRole('heading', { name: 'Explore sources' })).toBeInTheDocument()
  })
})
