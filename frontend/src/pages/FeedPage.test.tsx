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
  storedSession,
} from '../test/helpers'
import type { RecordedRequest } from '../test/helpers'
import type { Article } from '../types/api'

type Routes = Parameters<typeof mockApi>[0]

const noContent = () => new Response(null, { status: 204 })

function feedbackResponse(articleId: number, type: string) {
  return jsonResponse(200, {
    data: {
      article_id: articleId,
      feedback_type: type,
      created_at: '2026-12-11T10:00:00Z',
      updated_at: '2026-12-11T10:00:00Z',
    },
  })
}

/** Render the app signed in at `path`, with the given routes (feed included). */
function renderFeed(routes: Routes, path = '/') {
  storeSession()
  const api = mockApi({
    'GET /users/me': () => jsonResponse(200, { data: USER }),
    'GET /categories': () => jsonResponse(200, { data: CATEGORIES }),
    ...routes,
  })
  renderApp(path)
  return api
}

function feedRequests(requests: RecordedRequest[]) {
  return requests
    .filter((request) => request.path === '/feed')
    .map((request) => Object.fromEntries(request.query))
}

function articles(count: number, start = 1): Article[] {
  return Array.from({ length: count }, (_, index) => makeArticle(start + index))
}

/** The card for the article with this title. */
function card(title: string) {
  return screen.getByRole('article', { name: new RegExp(`^${title}(?!\\d)`) })
}

describe('FeedPage', () => {
  it('shows a loading state, then the recommended feed by default', async () => {
    const pending = deferred<Response>()
    const { requests } = renderFeed({ 'GET /feed': () => pending.promise })

    expect(await screen.findByText('Loading articles…')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Recommended' })).toHaveAttribute('aria-pressed', 'true')
    expect(screen.getByRole('button', { name: 'Latest' })).toHaveAttribute('aria-pressed', 'false')

    pending.resolve(feedResponse([makeArticle(1), makeArticle(2)]))

    expect(await screen.findByRole('article', { name: /^Article 1(?!\d)/ })).toBeInTheDocument()
    expect(screen.getByRole('article', { name: /^Article 2(?!\d)/ })).toBeInTheDocument()
    expect(feedRequests(requests)).toEqual([{ sort: 'recommended', limit: '20', offset: '0' }])
  })

  it('keeps the backend order', async () => {
    renderFeed({ 'GET /feed': () => feedResponse([makeArticle(3), makeArticle(1), makeArticle(2)]) })

    await screen.findByRole('article', { name: /^Article 3(?!\d)/ })
    const titles = screen.getAllByRole('article').map((element) => element.getAttribute('aria-labelledby'))
    expect(titles).toEqual(['article-3-title', 'article-1-title', 'article-2-title'])
  })

  it('switches between recommended and latest, keeping the category', async () => {
    const { requests } = renderFeed({ 'GET /feed': () => feedResponse([makeArticle(1)]) })
    await screen.findByRole('article', { name: /^Article 1(?!\d)/ })

    fireEvent.click(screen.getByRole('button', { name: 'Science' }))
    await waitFor(() => expect(feedRequests(requests)).toHaveLength(2))
    fireEvent.click(screen.getByRole('button', { name: 'Latest' }))
    await waitFor(() => expect(feedRequests(requests)).toHaveLength(3))

    expect(feedRequests(requests).slice(1)).toEqual([
      { sort: 'recommended', limit: '20', offset: '0', category_id: '5' },
      { sort: 'latest', limit: '20', offset: '0', category_id: '5' },
    ])
    expect(screen.getByRole('button', { name: 'Latest' })).toHaveAttribute('aria-pressed', 'true')
    expect(screen.getByRole('button', { name: 'Science' })).toHaveAttribute('aria-pressed', 'true')
    expect(await screen.findByText('Newest articles from the sources you follow.')).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: 'All' }))
    await waitFor(() => expect(feedRequests(requests)).toHaveLength(4))
    expect(feedRequests(requests)[3]).toEqual({ sort: 'latest', limit: '20', offset: '0' })
  })

  it('reads the mode and category from the URL', async () => {
    const { requests } = renderFeed({ 'GET /feed': () => feedResponse([]) }, '/?sort=latest&category=1')

    await screen.findByText('No articles in Technology yet.')
    expect(feedRequests(requests)).toEqual([
      { sort: 'latest', limit: '20', offset: '0', category_id: '1' },
    ])
  })

  it.each([
    ['/', 'No recommendations yet.'],
    ['/?sort=latest', 'No articles yet.'],
  ])('shows an empty state for %s', async (path, message) => {
    renderFeed({ 'GET /feed': () => feedResponse([]) }, path)

    expect(await screen.findByText(message)).toBeInTheDocument()
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
  })

  it('offers to clear an empty category filter', async () => {
    const { requests } = renderFeed({
      'GET /feed': ({ query }) =>
        feedResponse(query.has('category_id') ? [] : [makeArticle(1)]),
    })
    await screen.findByRole('article', { name: /^Article 1(?!\d)/ })

    fireEvent.click(screen.getByRole('button', { name: 'Science' }))
    expect(await screen.findByText('No articles in Science yet.')).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: 'Show all categories' }))
    expect(await screen.findByRole('article', { name: /^Article 1(?!\d)/ })).toBeInTheDocument()
    expect(feedRequests(requests)).toHaveLength(3)
  })

  it('shows a feed error with a working retry', async () => {
    let fail = true
    renderFeed({
      'GET /feed': () => (fail ? errorResponse(500, 'INTERNAL_SERVER_ERROR') : feedResponse([makeArticle(1)])),
    })

    expect(await screen.findByRole('alert')).toHaveTextContent('Your feed could not be loaded.')
    fail = false
    fireEvent.click(screen.getByRole('button', { name: 'Try again' }))

    expect(await screen.findByRole('article', { name: /^Article 1(?!\d)/ })).toBeInTheDocument()
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
  })

  it('still shows the feed when categories fail, and retries them', async () => {
    let fail = true
    renderFeed({
      'GET /categories': () =>
        fail ? errorResponse(503, 'SERVICE_UNAVAILABLE') : jsonResponse(200, { data: CATEGORIES }),
      'GET /feed': () => feedResponse([makeArticle(1)]),
    })

    expect(await screen.findByRole('article', { name: /^Article 1(?!\d)/ })).toBeInTheDocument()
    expect(screen.getByRole('alert')).toHaveTextContent('Categories could not be loaded.')

    fail = false
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }))
    expect(await screen.findByRole('button', { name: 'Science' })).toBeInTheDocument()
  })
})

describe('pagination', () => {
  it('loads more pages from the backend without duplicating articles', async () => {
    const { requests } = renderFeed({
      'GET /feed': ({ query }) =>
        query.get('offset') === '0'
          ? feedResponse(articles(20), 23)
          : // Article 20 again: the ranking moved between requests.
            feedResponse([makeArticle(20), ...articles(3, 21)], 24, 20),
    })
    await screen.findByRole('article', { name: /^Article 1(?!\d)/ })
    expect(screen.getByText('Showing 20 of 23 articles')).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: 'Load more' }))

    expect(await screen.findByRole('article', { name: /^Article 23(?!\d)/ })).toBeInTheDocument()
    expect(screen.getAllByRole('article')).toHaveLength(23)
    expect(screen.getAllByRole('article', { name: /^Article 20(?!\d)/ })).toHaveLength(1)
    expect(feedRequests(requests)[1]).toEqual({ sort: 'recommended', limit: '20', offset: '20' })
    // 24 articles exist and 24 were read from the backend's list: nothing more to load.
    expect(screen.queryByRole('button', { name: 'Load more' })).not.toBeInTheDocument()
  })

  it('disables "Load more" while loading and recovers from a failure', async () => {
    let attempt = 0
    const second = deferred<Response>()
    renderFeed({
      'GET /feed': ({ query }) => {
        if (query.get('offset') === '0') return feedResponse(articles(20), 21)
        attempt += 1
        return attempt === 1 ? errorResponse(500, 'INTERNAL_SERVER_ERROR') : second.promise
      },
    })
    await screen.findByRole('article', { name: /^Article 1(?!\d)/ })

    fireEvent.click(screen.getByRole('button', { name: 'Load more' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('More articles could not be loaded.')

    fireEvent.click(screen.getByRole('button', { name: 'Try again' }))
    expect(screen.getByRole('button', { name: 'Loading…' })).toBeDisabled()

    second.resolve(feedResponse([makeArticle(21)], 21, 20))
    expect(await screen.findByRole('article', { name: /^Article 21(?!\d)/ })).toBeInTheDocument()
    expect(screen.getAllByRole('article', { name: /^Article 1(?!\d)/ })).toHaveLength(1)
  })

  it('restarts from the first page when the filters change', async () => {
    const { requests } = renderFeed({
      'GET /feed': ({ query }) =>
        query.get('offset') === '0' ? feedResponse(articles(20), 40) : feedResponse(articles(20, 21), 40, 20),
    })
    await screen.findByRole('article', { name: /^Article 1(?!\d)/ })
    fireEvent.click(screen.getByRole('button', { name: 'Load more' }))
    await screen.findByRole('article', { name: /^Article 40(?!\d)/ })

    fireEvent.click(screen.getByRole('button', { name: 'Latest' }))

    await waitFor(() => expect(feedRequests(requests)).toHaveLength(3))
    expect(feedRequests(requests)[2]).toMatchObject({ sort: 'latest', offset: '0' })
    await waitFor(() => expect(screen.getAllByRole('article')).toHaveLength(20))
  })
})

describe('article interactions', () => {
  it('marks an article read and unread', async () => {
    const readRequest = deferred<Response>()
    const { requests } = renderFeed({
      'GET /feed': () => feedResponse([makeArticle(1)]),
      'PUT /articles/1/read': () => readRequest.promise,
      'DELETE /articles/1/read': noContent,
    })
    await screen.findByRole('article', { name: /^Article 1(?!\d)/ })

    fireEvent.click(within(card('Article 1')).getByRole('button', { name: 'Mark as read' }))
    const pendingButton = within(card('Article 1')).getByRole('button', { name: 'Mark as read' })
    expect(pendingButton).toBeDisabled()
    fireEvent.click(pendingButton) // ignored while pending

    readRequest.resolve(noContent())
    expect(await within(card('Article 1')).findByRole('button', { name: 'Mark as unread' })).toBeEnabled()
    expect(within(card('Article 1')).getByText('Read')).toBeInTheDocument()
    expect(screen.getByRole('status')).toHaveTextContent('Marked as read.')

    fireEvent.click(within(card('Article 1')).getByRole('button', { name: 'Mark as unread' }))
    expect(await within(card('Article 1')).findByRole('button', { name: 'Mark as read' })).toBeEnabled()
    expect(within(card('Article 1')).getByText('Unread')).toBeInTheDocument()

    expect(requests.filter((r) => r.path.endsWith('/read')).map((r) => r.method)).toEqual(['PUT', 'DELETE'])
  })

  it('likes, replaces a like with a dislike, and removes feedback', async () => {
    const { requests } = renderFeed({
      'GET /feed': () => feedResponse([makeArticle(1)]),
      'PUT /articles/1/feedback': ({ body }) =>
        feedbackResponse(1, (body as { feedback_type: string }).feedback_type),
      'DELETE /articles/1/feedback': noContent,
    })
    await screen.findByRole('article', { name: /^Article 1(?!\d)/ })
    const like = () => within(card('Article 1')).getByRole('button', { name: 'Like' })
    const dislike = () => within(card('Article 1')).getByRole('button', { name: 'Dislike' })

    fireEvent.click(like())
    await waitFor(() => expect(like()).toHaveAttribute('aria-pressed', 'true'))
    await waitFor(() => expect(like()).toBeEnabled())

    fireEvent.click(dislike())
    await waitFor(() => expect(dislike()).toHaveAttribute('aria-pressed', 'true'))
    expect(like()).toHaveAttribute('aria-pressed', 'false')
    await waitFor(() => expect(dislike()).toBeEnabled())

    fireEvent.click(dislike())
    await waitFor(() => expect(dislike()).toHaveAttribute('aria-pressed', 'false'))
    expect(screen.getByRole('status')).toHaveTextContent('Dislike removed.')

    expect(
      requests.filter((r) => r.path.endsWith('/feedback')).map((r) => [r.method, r.body]),
    ).toEqual([
      ['PUT', { feedback_type: 'LIKE' }],
      ['PUT', { feedback_type: 'DISLIKE' }],
      ['DELETE', undefined],
    ])
  })

  it('treats removing feedback the backend no longer has as done', async () => {
    renderFeed({
      'GET /feed': () => feedResponse([makeArticle(1, { feedback: 'LIKE' })]),
      'DELETE /articles/1/feedback': () => errorResponse(404, 'FEEDBACK_NOT_FOUND'),
    })
    await screen.findByRole('article', { name: /^Article 1(?!\d)/ })

    fireEvent.click(within(card('Article 1')).getByRole('button', { name: 'Like' }))

    await waitFor(() =>
      expect(within(card('Article 1')).getByRole('button', { name: 'Like' })).toHaveAttribute(
        'aria-pressed',
        'false',
      ),
    )
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
  })

  it('removes a dismissed article and continues pagination without skipping', async () => {
    const { requests } = renderFeed({
      'GET /feed': ({ query }) =>
        query.get('offset') === '0' ? feedResponse(articles(20), 25) : feedResponse(articles(5, 21), 24, 19),
      'PUT /articles/2/feedback': () => feedbackResponse(2, 'DISMISS'),
    })
    await screen.findByRole('article', { name: /^Article 2(?!\d)/ })

    fireEvent.click(within(card('Article 2')).getByRole('button', { name: 'Dismiss' }))

    await waitFor(() =>
      expect(screen.queryByRole('article', { name: /^Article 2(?!\d)/ })).not.toBeInTheDocument(),
    )
    expect(screen.getByRole('status')).toHaveTextContent('Article dismissed.')
    expect(screen.getByText('Showing 19 of 24 articles')).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: 'Load more' }))
    await screen.findByRole('article', { name: /^Article 25(?!\d)/ })
    // The backend list lost one article, so the next page starts one earlier.
    expect(feedRequests(requests)[1]).toMatchObject({ offset: '19' })
  })

  it('keeps the previous state when an interaction fails', async () => {
    renderFeed({
      'GET /feed': () => feedResponse([makeArticle(1)]),
      'PUT /articles/1/feedback': () => {
        throw new TypeError('Failed to fetch')
      },
    })
    await screen.findByRole('article', { name: /^Article 1(?!\d)/ })

    fireEvent.click(within(card('Article 1')).getByRole('button', { name: 'Dismiss' }))

    expect(await screen.findByRole('alert')).toHaveTextContent('Cannot reach the FeedMind server')
    expect(card('Article 1')).toBeInTheDocument()
    expect(within(card('Article 1')).getByRole('button', { name: 'Dismiss' })).toBeEnabled()
  })

  it('records the open in the background when the article link is followed', async () => {
    const { requests } = renderFeed({
      'GET /feed': () => feedResponse([makeArticle(1)]),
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
    // Opening is not marking as read.
    expect(within(card('Article 1')).getByText('Unread')).toBeInTheDocument()
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
  })

  it('tells the user when an open could not be recorded', async () => {
    renderFeed({
      'GET /feed': () => feedResponse([makeArticle(1)]),
      'POST /articles/1/open': () => errorResponse(500, 'INTERNAL_SERVER_ERROR'),
    })
    const link = await screen.findByRole('link', { name: /^Article 1(?!\d)/ })
    link.addEventListener('click', (event) => event.preventDefault())

    fireEvent.click(link)

    expect(await screen.findByRole('alert')).toHaveTextContent(
      'could not be added to your reading history',
    )
  })
})

describe('app shell', () => {
  it('shows the user and logs out from the feed', async () => {
    renderFeed({ 'GET /feed': () => feedResponse([]) })
    await screen.findByRole('heading', { name: 'Your feed' })

    expect(screen.getByRole('navigation', { name: 'Main' })).toHaveTextContent('Feed')
    expect(screen.getByText(USER.name)).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: 'Log out' }))

    expect(await screen.findByRole('heading', { name: 'Log in' })).toBeInTheDocument()
    expect(storedSession()).toBeNull()
  })

  it('returns to login when the feed request finds the session invalid', async () => {
    renderFeed({ 'GET /feed': () => errorResponse(401, 'UNAUTHORIZED') })

    expect(await screen.findByRole('heading', { name: 'Log in' })).toBeInTheDocument()
    expect(screen.getByRole('status')).toHaveTextContent('Your session has ended')
    expect(storedSession()).toBeNull()
  })
})
