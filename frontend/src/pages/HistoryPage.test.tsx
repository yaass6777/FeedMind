import { fireEvent, screen, waitFor, within } from '@testing-library/react'
import { describe, expect, it } from 'vitest'

import {
  USER,
  deferred,
  errorResponse,
  jsonResponse,
  makeHistoryArticle,
  mockApi,
  pageResponse,
  renderApp,
  storeSession,
} from '../test/helpers'
import type { HistoryArticle } from '../types/api'

type Routes = Parameters<typeof mockApi>[0]

function renderHistory(routes: Routes) {
  storeSession()
  const api = mockApi({ 'GET /users/me': () => jsonResponse(200, { data: USER }), ...routes })
  renderApp('/history')
  return api
}

function card(title: string) {
  return screen.getByRole('article', { name: new RegExp(`^${title}(?!\\d)`) })
}

function history(count: number, start = 1): HistoryArticle[] {
  return Array.from({ length: count }, (_, index) => makeHistoryArticle(start + index))
}

describe('HistoryPage', () => {
  it('shows a loading state, then opened articles with their open times and read state', async () => {
    const pending = deferred<Response>()
    renderHistory({ 'GET /users/me/history': () => pending.promise })

    expect(await screen.findByText('Loading your reading history…')).toBeInTheDocument()
    pending.resolve(
      pageResponse([
        makeHistoryArticle(1, {
          first_opened_at: '2026-12-09T10:00:00Z',
          last_opened_at: '2026-12-11T10:00:00Z',
        }),
        makeHistoryArticle(2, {
          is_read: true,
          first_opened_at: '2026-12-08T07:00:00Z',
          last_opened_at: '2026-12-08T07:00:00Z',
        }),
      ]),
    )

    const first = await screen.findByRole('article', { name: /^Article 1(?!\d)/ })
    expect(within(first).getByText(/Last opened/)).toHaveTextContent(/First opened/)
    expect(first.querySelector('time[datetime="2026-12-11T10:00:00Z"]')).not.toBeNull()
    expect(first.querySelector('time[datetime="2026-12-09T10:00:00Z"]')).not.toBeNull()
    expect(within(first).getByText('Unread')).toBeInTheDocument()

    const second = card('Article 2')
    // Opened once: a single time is shown.
    expect(within(second).getByText(/^Opened/)).toBeInTheDocument()
    expect(second.querySelectorAll('time[datetime="2026-12-08T07:00:00Z"]')).toHaveLength(1)
    expect(within(second).getByText('Read')).toBeInTheDocument()
    // History has no actions of its own (no clear-history, no read toggles).
    expect(within(screen.getByRole('region', { name: 'Opened articles' })).queryByRole('button')).toBeNull()
  })

  it('shows an empty state', async () => {
    renderHistory({ 'GET /users/me/history': () => pageResponse([]) })

    expect(await screen.findByText('No reading history yet.')).toBeInTheDocument()
  })

  it('shows an error with a working retry', async () => {
    let fail = true
    renderHistory({
      'GET /users/me/history': () =>
        fail ? errorResponse(503, 'SERVICE_UNAVAILABLE') : pageResponse([makeHistoryArticle(1)]),
    })

    expect(await screen.findByRole('alert')).toHaveTextContent('Your reading history could not be loaded.')
    fail = false
    fireEvent.click(screen.getByRole('button', { name: 'Try again' }))

    expect(await screen.findByRole('article', { name: /^Article 1(?!\d)/ })).toBeInTheDocument()
  })

  it('loads more pages without duplicates', async () => {
    const { requests } = renderHistory({
      'GET /users/me/history': ({ query }) =>
        query.get('offset') === '0'
          ? pageResponse(history(20), 22)
          : pageResponse([makeHistoryArticle(20), ...history(2, 21)], 22, 20),
    })
    await screen.findByRole('article', { name: /^Article 1(?!\d)/ })

    fireEvent.click(screen.getByRole('button', { name: 'Load more' }))

    expect(await screen.findByRole('article', { name: /^Article 22(?!\d)/ })).toBeInTheDocument()
    expect(screen.getAllByRole('article')).toHaveLength(22)
    expect(requests.filter((r) => r.path === '/users/me/history')[1].query.get('offset')).toBe('20')
  })

  it('records a new open without changing the read state', async () => {
    const { requests } = renderHistory({
      'GET /users/me/history': () => pageResponse([makeHistoryArticle(1)]),
      'POST /articles/1/open': () =>
        jsonResponse(200, {
          data: {
            article_id: 1,
            original_url: 'https://publisher.example/articles/1',
            first_opened_at: '2026-12-09T10:00:00Z',
            last_opened_at: '2026-12-11T15:45:00Z',
          },
        }),
    })
    const link = await screen.findByRole('link', { name: /^Article 1(?!\d)/ })
    expect(link).toHaveAttribute('target', '_blank')
    expect(link).toHaveAttribute('rel', 'noopener noreferrer')
    link.addEventListener('click', (event) => event.preventDefault()) // jsdom cannot navigate

    fireEvent.click(link)

    await waitFor(() =>
      expect(card('Article 1').querySelector('time[datetime="2026-12-11T15:45:00Z"]')).not.toBeNull(),
    )
    expect(within(card('Article 1')).getByText('Unread')).toBeInTheDocument()
    expect(requests.some((r) => r.path.endsWith('/read'))).toBe(false)
  })
})
