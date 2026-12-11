import { fireEvent, screen, waitFor, within } from '@testing-library/react'
import { describe, expect, it } from 'vitest'

import {
  USER,
  deferred,
  errorResponse,
  jsonResponse,
  makeBookmarkedArticle,
  mockApi,
  pageResponse,
  renderApp,
  storeSession,
} from '../test/helpers'
import type { BookmarkedArticle } from '../types/api'

type Routes = Parameters<typeof mockApi>[0]

function renderBookmarks(routes: Routes) {
  storeSession()
  const api = mockApi({ 'GET /users/me': () => jsonResponse(200, { data: USER }), ...routes })
  renderApp('/bookmarks')
  return api
}

function card(title: string) {
  return screen.getByRole('article', { name: new RegExp(`^${title}(?!\\d)`) })
}

function bookmarks(count: number, start = 1): BookmarkedArticle[] {
  return Array.from({ length: count }, (_, index) => makeBookmarkedArticle(start + index))
}

describe('BookmarksPage', () => {
  it('shows a loading state, then the bookmarked articles with when they were saved', async () => {
    const pending = deferred<Response>()
    renderBookmarks({ 'GET /users/me/bookmarks': () => pending.promise })

    expect(await screen.findByText('Loading bookmarks…')).toBeInTheDocument()
    pending.resolve(
      pageResponse([
        makeBookmarkedArticle(1, { bookmarked_at: '2026-12-11T09:00:00Z' }),
        makeBookmarkedArticle(2),
      ]),
    )

    const first = await screen.findByRole('article', { name: /^Article 1(?!\d)/ })
    expect(within(first).getByText('Example Times')).toBeInTheDocument()
    expect(within(first).getByText(/^Bookmarked/)).toBeInTheDocument()
    expect(first.querySelector('time[datetime="2026-12-11T09:00:00Z"]')?.textContent).toMatch(/2026/)
    expect(within(first).getByRole('button', { name: 'Remove bookmark' })).toBeInTheDocument()
    expect(within(first).queryByRole('button', { name: 'Dismiss' })).not.toBeInTheDocument()
    expect(screen.getByText('Showing 2 of 2 bookmarks')).toBeInTheDocument()
  })

  it('shows an empty state', async () => {
    renderBookmarks({ 'GET /users/me/bookmarks': () => pageResponse([]) })

    expect(await screen.findByText('No bookmarks yet.')).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'Go to your feed' })).toHaveAttribute('href', '/')
  })

  it('shows an error with a working retry', async () => {
    let fail = true
    renderBookmarks({
      'GET /users/me/bookmarks': () =>
        fail ? errorResponse(500, 'INTERNAL_SERVER_ERROR') : pageResponse([makeBookmarkedArticle(1)]),
    })

    expect(await screen.findByRole('alert')).toHaveTextContent('Your bookmarks could not be loaded.')
    fail = false
    fireEvent.click(screen.getByRole('button', { name: 'Try again' }))

    expect(await screen.findByRole('article', { name: /^Article 1(?!\d)/ })).toBeInTheDocument()
  })

  it('removes an article from the list only after the backend confirms', async () => {
    const removal = deferred<Response>()
    const { requests } = renderBookmarks({
      'GET /users/me/bookmarks': () => pageResponse(bookmarks(2)),
      'DELETE /articles/1/bookmark': () => removal.promise,
    })
    await screen.findByRole('article', { name: /^Article 1(?!\d)/ })

    fireEvent.click(within(card('Article 1')).getByRole('button', { name: 'Remove bookmark' }))
    expect(within(card('Article 1')).getByRole('button', { name: 'Remove bookmark' })).toBeDisabled()

    removal.resolve(new Response(null, { status: 204 }))

    await waitFor(() =>
      expect(screen.queryByRole('article', { name: /^Article 1(?!\d)/ })).not.toBeInTheDocument(),
    )
    expect(card('Article 2')).toBeInTheDocument()
    expect(screen.getByRole('status')).toHaveTextContent('Bookmark removed.')
    expect(screen.getByText('Showing 1 of 1 bookmarks')).toBeInTheDocument()
    expect(requests.filter((r) => r.method === 'DELETE')).toHaveLength(1)
  })

  it('keeps an article when removal fails', async () => {
    renderBookmarks({
      'GET /users/me/bookmarks': () => pageResponse(bookmarks(1)),
      'DELETE /articles/1/bookmark': () => errorResponse(500, 'INTERNAL_SERVER_ERROR'),
    })
    await screen.findByRole('article', { name: /^Article 1(?!\d)/ })

    fireEvent.click(within(card('Article 1')).getByRole('button', { name: 'Remove bookmark' }))

    expect(await screen.findByRole('alert')).toHaveTextContent('The server is unavailable')
    expect(within(card('Article 1')).getByRole('button', { name: 'Remove bookmark' })).toBeEnabled()
  })

  it('loads more without duplicates, and continues correctly after a removal', async () => {
    const { requests } = renderBookmarks({
      'GET /users/me/bookmarks': ({ query }) =>
        query.get('offset') === '0'
          ? pageResponse(bookmarks(20), 23)
          : // Article 20 again (it moved between requests) plus the last two.
            pageResponse([makeBookmarkedArticle(20), ...bookmarks(2, 22)], 22, 19),
      'DELETE /articles/3/bookmark': () => new Response(null, { status: 204 }),
    })
    await screen.findByRole('article', { name: /^Article 3(?!\d)/ })

    fireEvent.click(within(card('Article 3')).getByRole('button', { name: 'Remove bookmark' }))
    await waitFor(() =>
      expect(screen.queryByRole('article', { name: /^Article 3(?!\d)/ })).not.toBeInTheDocument(),
    )
    expect(screen.getByText('Showing 19 of 22 bookmarks')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Load more' }))

    expect(await screen.findByRole('article', { name: /^Article 23(?!\d)/ })).toBeInTheDocument()
    // One bookmark left the backend's list, so the next page starts one earlier.
    expect(requests.filter((r) => r.path === '/users/me/bookmarks')[1].query.get('offset')).toBe('19')
    expect(screen.getAllByRole('article', { name: /^Article 20(?!\d)/ })).toHaveLength(1)
    expect(screen.getAllByRole('article')).toHaveLength(21)
  })

  it('records an open when a bookmarked article is followed', async () => {
    const { requests } = renderBookmarks({
      'GET /users/me/bookmarks': () => pageResponse(bookmarks(1)),
      'POST /articles/1/open': () =>
        jsonResponse(200, {
          data: {
            article_id: 1,
            original_url: 'https://publisher.example/articles/1',
            first_opened_at: '2026-12-11T10:00:00Z',
            last_opened_at: '2026-12-11T10:00:00Z',
          },
        }),
    })
    const link = await screen.findByRole('link', { name: /^Article 1(?!\d)/ })
    link.addEventListener('click', (event) => event.preventDefault()) // jsdom cannot navigate

    fireEvent.click(link)

    await waitFor(() => expect(requests.some((r) => r.path === '/articles/1/open')).toBe(true))
  })
})
