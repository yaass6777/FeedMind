// Navigation between the signed-in pages, route protection, and follow state
// staying consistent across Explore, source details and Following.

import { fireEvent, screen, within } from '@testing-library/react'
import { describe, expect, it } from 'vitest'

import {
  USER,
  appRoutes,
  jsonResponse,
  makeFollowedSource,
  makeSource,
  mockApi,
  pageResponse,
  renderApp,
  storeSession,
} from '../test/helpers'

function nav() {
  return within(screen.getByRole('navigation', { name: 'Main' }))
}

/** A tiny in-memory backend for sources 1 and 2 with follow state. */
function sourceBackend(initiallyFollowed: number[] = []) {
  const followed = new Set(initiallyFollowed)
  const catalog = () => [1, 2].map((id) => makeSource(id, { is_followed: followed.has(id) }))
  const routes: Parameters<typeof mockApi>[0] = {
    'GET /users/me': () => jsonResponse(200, { data: USER }),
    ...appRoutes(),
    'GET /sources': () => pageResponse(catalog()),
    'GET /users/me/sources': () => pageResponse([...followed].map((id) => makeFollowedSource(id))),
  }
  for (const id of [1, 2]) {
    routes[`GET /sources/${id}`] = () => jsonResponse(200, { data: catalog()[id - 1] })
    routes[`POST /users/me/sources/${id}`] = () => {
      followed.add(id)
      return jsonResponse(201, { data: makeFollowedSource(id) })
    }
    routes[`DELETE /users/me/sources/${id}`] = () => {
      followed.delete(id)
      return new Response(null, { status: 204 })
    }
  }
  return routes
}

describe('navigation', () => {
  it('moves between Feed, Explore and Following', async () => {
    storeSession()
    mockApi(sourceBackend())
    renderApp('/')
    await screen.findByRole('heading', { name: 'Your feed' })

    fireEvent.click(nav().getByRole('link', { name: 'Explore' }))
    expect(await screen.findByRole('heading', { name: 'Explore sources' })).toBeInTheDocument()
    expect(nav().getByRole('link', { name: 'Explore' })).toHaveAttribute('aria-current', 'page')

    fireEvent.click(nav().getByRole('link', { name: 'Following' }))
    expect(await screen.findByRole('heading', { name: 'Following' })).toBeInTheDocument()

    fireEvent.click(nav().getByRole('link', { name: 'Feed' }))
    expect(await screen.findByRole('heading', { name: 'Your feed' })).toBeInTheDocument()
  })

  it.each(['/sources', '/sources/1', '/following'])('keeps %s behind login', async (path) => {
    mockApi({})
    renderApp(path)

    expect(await screen.findByRole('heading', { name: 'Log in' })).toBeInTheDocument()
  })

  it('keeps follow state consistent across the source pages', async () => {
    storeSession()
    mockApi(sourceBackend())
    renderApp('/sources/1')

    fireEvent.click(await screen.findByRole('button', { name: 'Follow' }))
    await screen.findByRole('button', { name: 'Unfollow' })

    fireEvent.click(nav().getByRole('link', { name: 'Explore' }))
    const source1 = await screen.findByRole('article', { name: 'Source 1' })
    expect(within(source1).getByText('Following')).toBeInTheDocument()
    expect(within(screen.getByRole('article', { name: 'Source 2' })).queryByText('Following')).toBeNull()

    fireEvent.click(nav().getByRole('link', { name: 'Following' }))
    const followedCard = await screen.findByRole('article', { name: 'Source 1' })
    expect(screen.getAllByRole('article')).toHaveLength(1)

    fireEvent.click(within(followedCard).getByRole('button', { name: 'Unfollow Source 1' }))
    expect(await screen.findByText('You don’t follow any sources yet.')).toBeInTheDocument()

    fireEvent.click(nav().getByRole('link', { name: 'Explore' }))
    const again = await screen.findByRole('article', { name: 'Source 1' })
    expect(within(again).getByRole('button', { name: 'Follow Source 1' })).toBeInTheDocument()
  })
})
