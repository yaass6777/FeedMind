import { fireEvent, screen, waitFor, within } from '@testing-library/react'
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
import type { CatalogSource } from '../types/api'

type Routes = Parameters<typeof mockApi>[0]

function renderExplore(routes: Routes) {
  storeSession()
  const api = mockApi({ 'GET /users/me': () => jsonResponse(200, { data: USER }), ...routes })
  renderApp('/sources')
  return api
}

function card(name: string) {
  return screen.getByRole('article', { name })
}

function sources(count: number, start = 1): CatalogSource[] {
  return Array.from({ length: count }, (_, index) => makeSource(start + index))
}

describe('ExploreSourcesPage', () => {
  it('shows a loading state, then the catalog with its metadata', async () => {
    const pending = deferred<Response>()
    renderExplore({ 'GET /sources': () => pending.promise })

    expect(await screen.findByText('Loading sources…')).toBeInTheDocument()

    pending.resolve(
      pageResponse([
        makeSource(1, {
          name: 'NASA News',
          description: 'News releases from NASA.',
          category: { id: 5, name: 'Science', slug: 'science' },
        }),
        makeSource(2, { name: 'TechCrunch', website_url: null, description: null }),
      ]),
    )

    const nasa = await screen.findByRole('article', { name: 'NASA News' })
    expect(within(nasa).getByText('Science')).toBeInTheDocument()
    expect(within(nasa).getByText('News releases from NASA.')).toBeInTheDocument()
    expect(within(nasa).getByRole('link', { name: 'NASA News' })).toHaveAttribute('href', '/sources/1')
    const website = within(nasa).getByRole('link', { name: /Website/ })
    expect(website).toHaveAttribute('href', 'https://source1.example/')
    expect(website).toHaveAttribute('rel', 'noopener noreferrer')
    expect(within(card('TechCrunch')).queryByRole('link', { name: /Website/ })).not.toBeInTheDocument()
    expect(screen.getByText('Showing 2 of 2 sources')).toBeInTheDocument()
  })

  it('shows which sources the user follows', async () => {
    renderExplore({
      'GET /sources': () => pageResponse([makeSource(1), makeSource(2, { is_followed: true })]),
    })

    await screen.findByRole('article', { name: 'Source 1' })
    expect(within(card('Source 1')).getByRole('button', { name: 'Follow Source 1' })).toBeInTheDocument()
    expect(within(card('Source 1')).queryByText('Following')).not.toBeInTheDocument()
    expect(within(card('Source 2')).getByRole('button', { name: 'Unfollow Source 2' })).toBeInTheDocument()
    expect(within(card('Source 2')).getByText('Following')).toBeInTheDocument()
  })

  it('shows an empty state', async () => {
    renderExplore({ 'GET /sources': () => pageResponse([]) })

    expect(await screen.findByText('No sources are available yet.')).toBeInTheDocument()
  })

  it('shows an error with a working retry', async () => {
    let fail = true
    renderExplore({
      'GET /sources': () => (fail ? errorResponse(503, 'SERVICE_UNAVAILABLE') : pageResponse([makeSource(1)])),
    })

    expect(await screen.findByRole('alert')).toHaveTextContent('Sources could not be loaded.')
    fail = false
    fireEvent.click(screen.getByRole('button', { name: 'Try again' }))

    expect(await screen.findByRole('article', { name: 'Source 1' })).toBeInTheDocument()
  })

  it('loads more pages without duplicates', async () => {
    const { requests } = renderExplore({
      'GET /sources': ({ query }) =>
        query.get('offset') === '0' ? pageResponse(sources(20), 22) : pageResponse(sources(3, 20), 22, 20),
    })
    await screen.findByRole('article', { name: 'Source 1' })

    fireEvent.click(screen.getByRole('button', { name: 'Load more' }))

    expect(await screen.findByRole('article', { name: 'Source 22' })).toBeInTheDocument()
    expect(screen.getAllByRole('article')).toHaveLength(22)
    expect(requests.filter((r) => r.path === '/sources').map((r) => r.query.get('offset'))).toEqual(['0', '20'])
    expect(screen.queryByRole('button', { name: 'Load more' })).not.toBeInTheDocument()
  })

  it('follows a source once the backend confirms, ignoring repeat clicks', async () => {
    const follow = deferred<Response>()
    const { requests } = renderExplore({
      'GET /sources': () => pageResponse([makeSource(1)]),
      'POST /users/me/sources/1': () => follow.promise,
    })
    await screen.findByRole('article', { name: 'Source 1' })

    const button = within(card('Source 1')).getByRole('button', { name: 'Follow Source 1' })
    fireEvent.click(button)
    expect(button).toBeDisabled()
    fireEvent.click(button)
    expect(within(card('Source 1')).queryByText('Following')).not.toBeInTheDocument()

    follow.resolve(jsonResponse(201, { data: makeFollowedSource(1) }))

    expect(
      await within(card('Source 1')).findByRole('button', { name: 'Unfollow Source 1' }),
    ).toBeEnabled()
    expect(within(card('Source 1')).getByText('Following')).toBeInTheDocument()
    expect(screen.getByRole('status')).toHaveTextContent('Following Source 1.')
    expect(requests.filter((r) => r.method === 'POST')).toHaveLength(1)
  })

  it('unfollows a source', async () => {
    renderExplore({
      'GET /sources': () => pageResponse([makeSource(1, { is_followed: true })]),
      'DELETE /users/me/sources/1': () => new Response(null, { status: 204 }),
    })
    await screen.findByRole('article', { name: 'Source 1' })

    fireEvent.click(within(card('Source 1')).getByRole('button', { name: 'Unfollow Source 1' }))

    expect(await within(card('Source 1')).findByRole('button', { name: 'Follow Source 1' })).toBeEnabled()
    expect(screen.getByRole('status')).toHaveTextContent('Unfollowed Source 1.')
  })

  it('treats "already following" and "not following" as the state the user asked for', async () => {
    renderExplore({
      'GET /sources': () => pageResponse([makeSource(1), makeSource(2, { is_followed: true })]),
      'POST /users/me/sources/1': () => errorResponse(409, 'ALREADY_FOLLOWING'),
      'DELETE /users/me/sources/2': () => errorResponse(404, 'NOT_FOLLOWING'),
    })
    await screen.findByRole('article', { name: 'Source 1' })

    fireEvent.click(within(card('Source 1')).getByRole('button', { name: 'Follow Source 1' }))
    fireEvent.click(within(card('Source 2')).getByRole('button', { name: 'Unfollow Source 2' }))

    expect(await within(card('Source 1')).findByRole('button', { name: 'Unfollow Source 1' })).toBeEnabled()
    expect(await within(card('Source 2')).findByRole('button', { name: 'Follow Source 2' })).toBeEnabled()
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
  })

  it('keeps the previous state when following fails', async () => {
    renderExplore({
      'GET /sources': () => pageResponse([makeSource(1)]),
      'POST /users/me/sources/1': () => {
        throw new TypeError('Failed to fetch')
      },
    })
    await screen.findByRole('article', { name: 'Source 1' })

    fireEvent.click(within(card('Source 1')).getByRole('button', { name: 'Follow Source 1' }))

    expect(await screen.findByRole('alert')).toHaveTextContent('Cannot reach the FeedMind server')
    await waitFor(() =>
      expect(within(card('Source 1')).getByRole('button', { name: 'Follow Source 1' })).toBeEnabled(),
    )
    expect(within(card('Source 1')).queryByText('Following')).not.toBeInTheDocument()
  })
})
