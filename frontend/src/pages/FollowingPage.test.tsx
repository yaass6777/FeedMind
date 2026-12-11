import { fireEvent, screen, waitFor, within } from '@testing-library/react'
import { describe, expect, it } from 'vitest'

import {
  USER,
  deferred,
  errorResponse,
  jsonResponse,
  makeFollowedSource,
  mockApi,
  pageResponse,
  renderApp,
  storeSession,
} from '../test/helpers'
import type { FollowedSource } from '../types/api'

type Routes = Parameters<typeof mockApi>[0]

function renderFollowing(routes: Routes) {
  storeSession()
  const api = mockApi({ 'GET /users/me': () => jsonResponse(200, { data: USER }), ...routes })
  renderApp('/following')
  return api
}

function card(name: string) {
  return screen.getByRole('article', { name })
}

function followed(count: number, start = 1): FollowedSource[] {
  return Array.from({ length: count }, (_, index) => makeFollowedSource(start + index))
}

describe('FollowingPage', () => {
  it('shows a loading state, then the followed sources', async () => {
    const pending = deferred<Response>()
    renderFollowing({ 'GET /users/me/sources': () => pending.promise })

    expect(await screen.findByText('Loading the sources you follow…')).toBeInTheDocument()
    pending.resolve(pageResponse([makeFollowedSource(3, { name: 'NASA News' }), makeFollowedSource(4)]))

    const nasa = await screen.findByRole('article', { name: 'NASA News' })
    expect(within(nasa).getByRole('link', { name: 'NASA News' })).toHaveAttribute('href', '/sources/3')
    expect(within(nasa).getByText(/^Following since /)).toBeInTheDocument()
    expect(within(nasa).getByRole('button', { name: 'Unfollow NASA News' })).toBeInTheDocument()
    expect(screen.getAllByRole('article')).toHaveLength(2)
  })

  it('marks a deactivated source and does not link to its (unavailable) details', async () => {
    renderFollowing({
      'GET /users/me/sources': () => pageResponse([makeFollowedSource(3, { is_active: false })]),
    })

    const source = await screen.findByRole('article', { name: 'Source 3' })
    expect(within(source).getByText('No longer updated')).toBeInTheDocument()
    expect(within(source).queryByRole('link', { name: 'Source 3' })).not.toBeInTheDocument()
    expect(within(source).getByRole('button', { name: 'Unfollow Source 3' })).toBeInTheDocument()
  })

  it('shows an empty state that leads to Explore', async () => {
    renderFollowing({
      'GET /users/me/sources': () => pageResponse([]),
      'GET /sources': () => pageResponse([]),
    })

    expect(await screen.findByText('You don’t follow any sources yet.')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('link', { name: 'Explore sources' }))
    expect(await screen.findByRole('heading', { name: 'Explore sources' })).toBeInTheDocument()
  })

  it('shows an error with a working retry', async () => {
    let fail = true
    renderFollowing({
      'GET /users/me/sources': () =>
        fail ? errorResponse(500, 'INTERNAL_SERVER_ERROR') : pageResponse([makeFollowedSource(3)]),
    })

    expect(await screen.findByRole('alert')).toHaveTextContent(
      'The sources you follow could not be loaded.',
    )
    fail = false
    fireEvent.click(screen.getByRole('button', { name: 'Try again' }))

    expect(await screen.findByRole('article', { name: 'Source 3' })).toBeInTheDocument()
  })

  it('removes a source only after the unfollow succeeds', async () => {
    const unfollow = deferred<Response>()
    renderFollowing({
      'GET /users/me/sources': () => pageResponse([makeFollowedSource(3), makeFollowedSource(4)]),
      'DELETE /users/me/sources/3': () => unfollow.promise,
    })
    await screen.findByRole('article', { name: 'Source 3' })

    fireEvent.click(within(card('Source 3')).getByRole('button', { name: 'Unfollow Source 3' }))
    expect(within(card('Source 3')).getByRole('button', { name: 'Unfollow Source 3' })).toBeDisabled()

    unfollow.resolve(new Response(null, { status: 204 }))

    await waitFor(() => expect(screen.queryByRole('article', { name: 'Source 3' })).not.toBeInTheDocument())
    expect(card('Source 4')).toBeInTheDocument()
    expect(screen.getByRole('status')).toHaveTextContent('Unfollowed Source 3.')
    expect(screen.getByText('Showing 1 of 1 sources')).toBeInTheDocument()
  })

  it('keeps a source when the unfollow fails', async () => {
    renderFollowing({
      'GET /users/me/sources': () => pageResponse([makeFollowedSource(3)]),
      'DELETE /users/me/sources/3': () => errorResponse(500, 'INTERNAL_SERVER_ERROR'),
    })
    await screen.findByRole('article', { name: 'Source 3' })

    fireEvent.click(within(card('Source 3')).getByRole('button', { name: 'Unfollow Source 3' }))

    expect(await screen.findByRole('alert')).toHaveTextContent('The server is unavailable')
    expect(card('Source 3')).toBeInTheDocument()
    expect(within(card('Source 3')).getByRole('button', { name: 'Unfollow Source 3' })).toBeEnabled()
  })

  it('continues pagination without skipping after an unfollow', async () => {
    const { requests } = renderFollowing({
      'GET /users/me/sources': ({ query }) =>
        query.get('offset') === '0' ? pageResponse(followed(20), 22) : pageResponse(followed(2, 21), 21, 19),
      'DELETE /users/me/sources/2': () => new Response(null, { status: 204 }),
    })
    await screen.findByRole('article', { name: 'Source 2' })

    fireEvent.click(within(card('Source 2')).getByRole('button', { name: 'Unfollow Source 2' }))
    await waitFor(() => expect(screen.queryByRole('article', { name: 'Source 2' })).not.toBeInTheDocument())
    fireEvent.click(screen.getByRole('button', { name: 'Load more' }))

    expect(await screen.findByRole('article', { name: 'Source 22' })).toBeInTheDocument()
    // One source left the backend's list, so the next page starts one earlier.
    expect(requests.filter((r) => r.path === '/users/me/sources')[1].query.get('offset')).toBe('19')
  })
})
