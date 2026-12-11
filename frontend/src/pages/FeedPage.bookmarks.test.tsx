// Bookmarking from the feed (F4). The other feed behaviour is in FeedPage.test.tsx.

import { fireEvent, screen, waitFor, within } from '@testing-library/react'
import { describe, expect, it } from 'vitest'

import {
  CATEGORIES,
  USER,
  deferred,
  errorResponse,
  feedResponse,
  jsonResponse,
  makeArticle,
  mockApi,
  renderApp,
  storeSession,
} from '../test/helpers'

type Routes = Parameters<typeof mockApi>[0]

const created = (id: number) =>
  jsonResponse(201, { data: { article_id: id, bookmarked_at: '2026-12-11T09:00:00Z' } })

function renderFeed(routes: Routes) {
  storeSession()
  const api = mockApi({
    'GET /users/me': () => jsonResponse(200, { data: USER }),
    'GET /categories': () => jsonResponse(200, { data: CATEGORIES }),
    ...routes,
  })
  renderApp('/')
  return api
}

function card(title: string) {
  return screen.getByRole('article', { name: new RegExp(`^${title}(?!\\d)`) })
}

describe('bookmarking from the feed', () => {
  it('shows the backend bookmark state on each card', async () => {
    renderFeed({ 'GET /feed': () => feedResponse([makeArticle(1), makeArticle(2, { is_bookmarked: true })]) })
    await screen.findByRole('article', { name: /^Article 1(?!\d)/ })

    expect(within(card('Article 1')).getByRole('button', { name: 'Bookmark' })).toBeInTheDocument()
    expect(within(card('Article 2')).getByRole('button', { name: 'Remove bookmark' })).toBeInTheDocument()
  })

  it('bookmarks once the backend confirms, disabling the card while pending', async () => {
    const pending = deferred<Response>()
    const { requests } = renderFeed({
      'GET /feed': () => feedResponse([makeArticle(1)]),
      'POST /articles/1/bookmark': () => pending.promise,
    })
    await screen.findByRole('article', { name: /^Article 1(?!\d)/ })

    const button = within(card('Article 1')).getByRole('button', { name: 'Bookmark' })
    fireEvent.click(button)
    expect(button).toBeDisabled()
    expect(within(card('Article 1')).getByRole('button', { name: 'Like' })).toBeDisabled()
    fireEvent.click(button)

    pending.resolve(created(1))

    expect(await within(card('Article 1')).findByRole('button', { name: 'Remove bookmark' })).toBeEnabled()
    expect(screen.getByRole('status')).toHaveTextContent('Bookmarked.')
    expect(requests.filter((r) => r.path === '/articles/1/bookmark')).toHaveLength(1)
  })

  it('removes a bookmark without removing the article from the feed', async () => {
    renderFeed({
      'GET /feed': () => feedResponse([makeArticle(1, { is_bookmarked: true })]),
      'DELETE /articles/1/bookmark': () => new Response(null, { status: 204 }),
    })
    await screen.findByRole('article', { name: /^Article 1(?!\d)/ })

    fireEvent.click(within(card('Article 1')).getByRole('button', { name: 'Remove bookmark' }))

    expect(await within(card('Article 1')).findByRole('button', { name: 'Bookmark' })).toBeEnabled()
    expect(screen.getByRole('status')).toHaveTextContent('Bookmark removed.')
  })

  it('treats ALREADY_BOOKMARKED and NOT_BOOKMARKED as the state the user asked for', async () => {
    renderFeed({
      'GET /feed': () => feedResponse([makeArticle(1), makeArticle(2, { is_bookmarked: true })]),
      'POST /articles/1/bookmark': () => errorResponse(409, 'ALREADY_BOOKMARKED'),
      'DELETE /articles/2/bookmark': () => errorResponse(404, 'NOT_BOOKMARKED'),
    })
    await screen.findByRole('article', { name: /^Article 1(?!\d)/ })

    fireEvent.click(within(card('Article 1')).getByRole('button', { name: 'Bookmark' }))
    fireEvent.click(within(card('Article 2')).getByRole('button', { name: 'Remove bookmark' }))

    expect(await within(card('Article 1')).findByRole('button', { name: 'Remove bookmark' })).toBeEnabled()
    expect(await within(card('Article 2')).findByRole('button', { name: 'Bookmark' })).toBeEnabled()
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
  })

  it('keeps the previous state when bookmarking fails', async () => {
    renderFeed({
      'GET /feed': () => feedResponse([makeArticle(1)]),
      'POST /articles/1/bookmark': () => {
        throw new TypeError('Failed to fetch')
      },
    })
    await screen.findByRole('article', { name: /^Article 1(?!\d)/ })

    fireEvent.click(within(card('Article 1')).getByRole('button', { name: 'Bookmark' }))

    expect(await screen.findByRole('alert')).toHaveTextContent('Cannot reach the FeedMind server')
    await waitFor(() =>
      expect(within(card('Article 1')).getByRole('button', { name: 'Bookmark' })).toBeEnabled(),
    )
  })

  it('shows one notice at a time across bookmark and other actions', async () => {
    renderFeed({
      'GET /feed': () => feedResponse([makeArticle(1)]),
      'POST /articles/1/bookmark': () => created(1),
      'PUT /articles/1/read': () => new Response(null, { status: 204 }),
    })
    await screen.findByRole('article', { name: /^Article 1(?!\d)/ })

    fireEvent.click(within(card('Article 1')).getByRole('button', { name: 'Bookmark' }))
    expect(await screen.findByText('Bookmarked.')).toBeInTheDocument()
    await waitFor(() =>
      expect(within(card('Article 1')).getByRole('button', { name: 'Mark as read' })).toBeEnabled(),
    )

    fireEvent.click(within(card('Article 1')).getByRole('button', { name: 'Mark as read' }))
    expect(await screen.findByText('Marked as read.')).toBeInTheDocument()
    expect(screen.queryByText('Bookmarked.')).not.toBeInTheDocument()
    expect(screen.getAllByRole('status').filter((el) => el.textContent?.includes('Close'))).toHaveLength(1)
  })
})
