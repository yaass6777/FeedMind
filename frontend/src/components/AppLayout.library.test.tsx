// F4 navigation, route protection, and bookmark state between the feed and the
// Bookmarks page. F1–F3 navigation is covered in AppLayout.test.tsx.

import { fireEvent, screen, within } from '@testing-library/react'
import { describe, expect, it } from 'vitest'

import {
  CATEGORIES,
  USER,
  feedResponse,
  jsonResponse,
  makeArticle,
  makeBookmarkedArticle,
  mockApi,
  pageResponse,
  renderApp,
  storeSession,
} from '../test/helpers'

function nav() {
  return within(screen.getByRole('navigation', { name: 'Main' }))
}

/** A tiny in-memory backend: articles 1 and 2 in the feed, with bookmarks. */
function libraryBackend() {
  const bookmarked = new Set<number>()
  const article = (id: number) => makeArticle(id, { is_bookmarked: bookmarked.has(id) })
  const routes: Parameters<typeof mockApi>[0] = {
    'GET /users/me': () => jsonResponse(200, { data: USER }),
    'GET /categories': () => jsonResponse(200, { data: CATEGORIES }),
    'GET /feed': () => feedResponse([article(1), article(2)]),
    'GET /users/me/bookmarks': () => pageResponse([...bookmarked].map((id) => makeBookmarkedArticle(id))),
    'GET /users/me/history': () => pageResponse([]),
    'GET /users/me/preferences': () => jsonResponse(200, { data: { categories: [] } }),
    'GET /sources': () => pageResponse([]),
    'GET /users/me/sources': () => pageResponse([]),
  }
  for (const id of [1, 2]) {
    routes[`POST /articles/${id}/bookmark`] = () => {
      bookmarked.add(id)
      return jsonResponse(201, { data: { article_id: id, bookmarked_at: '2026-12-11T09:00:00Z' } })
    }
    routes[`DELETE /articles/${id}/bookmark`] = () => {
      bookmarked.delete(id)
      return new Response(null, { status: 204 })
    }
  }
  return routes
}

describe('F4 navigation', () => {
  it('moves between all signed-in pages', async () => {
    storeSession()
    mockApi(libraryBackend())
    renderApp('/')
    await screen.findByRole('heading', { name: 'Your feed' })

    const pages: [string, string][] = [
      ['Bookmarks', 'Bookmarks'],
      ['History', 'Reading history'],
      ['Preferences', 'Category preferences'],
      ['Explore', 'Explore sources'],
      ['Following', 'Following'],
      ['Feed', 'Your feed'],
    ]
    for (const [link, heading] of pages) {
      fireEvent.click(nav().getByRole('link', { name: link }))
      expect(await screen.findByRole('heading', { level: 1, name: heading })).toBeInTheDocument()
      expect(nav().getByRole('link', { name: link })).toHaveAttribute('aria-current', 'page')
    }
  })

  it.each(['/bookmarks', '/history', '/preferences'])('keeps %s behind login', async (path) => {
    mockApi({})
    renderApp(path)

    expect(await screen.findByRole('heading', { name: 'Log in' })).toBeInTheDocument()
  })

  it('reflects bookmarks made in the feed on the Bookmarks page, and back', async () => {
    storeSession()
    mockApi(libraryBackend())
    renderApp('/')

    const first = await screen.findByRole('article', { name: /^Article 1(?!\d)/ })
    fireEvent.click(within(first).getByRole('button', { name: 'Bookmark' }))
    await within(first).findByRole('button', { name: 'Remove bookmark' })

    fireEvent.click(nav().getByRole('link', { name: 'Bookmarks' }))
    const saved = await screen.findByRole('article', { name: /^Article 1(?!\d)/ })
    expect(screen.getAllByRole('article')).toHaveLength(1)

    fireEvent.click(within(saved).getByRole('button', { name: 'Remove bookmark' }))
    expect(await screen.findByText('No bookmarks yet.')).toBeInTheDocument()

    fireEvent.click(nav().getByRole('link', { name: 'Feed' }))
    const again = await screen.findByRole('article', { name: /^Article 1(?!\d)/ })
    // Still in the feed (removing a bookmark never deletes the article), not bookmarked.
    expect(within(again).getByRole('button', { name: 'Bookmark' })).toBeInTheDocument()
  })
})
