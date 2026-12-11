// F5: the signed-in pages working together — deep links through login, session
// expiry and network failures on any page, page titles, keyboard support, and
// changes made on one page showing on the next.

import { fireEvent, screen, waitFor, within } from '@testing-library/react'
import { describe, expect, it } from 'vitest'

import {
  CATEGORIES,
  USER,
  errorResponse,
  feedResponse,
  jsonResponse,
  loginSuccess,
  makeArticle,
  makeBookmarkedArticle,
  makeFollowedSource,
  mockApi,
  pageResponse,
  renderApp,
  storeSession,
  storedSession,
} from './test/helpers'

type Routes = Parameters<typeof mockApi>[0]

function signedIn(routes: Routes, path: string) {
  storeSession()
  const api = mockApi({
    'GET /users/me': () => jsonResponse(200, { data: USER }),
    'GET /categories': () => jsonResponse(200, { data: CATEGORIES }),
    ...routes,
  })
  renderApp(path)
  return api
}

function logIn() {
  fireEvent.change(screen.getByLabelText('Email'), { target: { value: USER.email } })
  fireEvent.change(screen.getByLabelText('Password'), { target: { value: 'secret' } })
  fireEvent.click(screen.getByRole('button', { name: 'Log in' }))
}

describe('deep links and sessions', () => {
  it.each([
    ['/bookmarks', 'Bookmarks'],
    ['/following', 'Following'],
    ['/preferences', 'Category preferences'],
  ])('returns to %s after logging in', async (path, heading) => {
    mockApi({
      'POST /auth/login': () => loginSuccess(),
      'GET /categories': () => jsonResponse(200, { data: CATEGORIES }),
      'GET /users/me/bookmarks': () => pageResponse([]),
      'GET /users/me/sources': () => pageResponse([]),
      'GET /users/me/preferences': () => jsonResponse(200, { data: { categories: [] } }),
    })
    renderApp(path)

    await screen.findByRole('heading', { name: 'Log in' })
    logIn()

    expect(await screen.findByRole('heading', { level: 1, name: heading })).toBeInTheDocument()
  })

  it('returns to the page after the session is rejected and the user logs in again', async () => {
    let sessionValid = true
    signedIn(
      {
        'GET /users/me/history': () =>
          sessionValid ? pageResponse([]) : errorResponse(401, 'UNAUTHORIZED'),
        'GET /users/me/bookmarks': () => errorResponse(401, 'UNAUTHORIZED'),
        'POST /auth/login': () => {
          sessionValid = true
          return loginSuccess()
        },
      },
      '/history',
    )
    await screen.findByText('No reading history yet.')
    sessionValid = false

    fireEvent.click(within(screen.getByRole('navigation', { name: 'Main' })).getByRole('link', { name: 'Bookmarks' }))

    expect(await screen.findByRole('heading', { name: 'Log in' })).toBeInTheDocument()
    expect(screen.getByRole('status')).toHaveTextContent('Your session has ended')
    expect(storedSession()).toBeNull()

    logIn()
    // Back on the page the user was trying to open (bookmarks now 401s again in
    // this mock, so stop at the heading).
    expect(await screen.findByRole('heading', { level: 1, name: 'Bookmarks' })).toBeInTheDocument()
  })

  it('keeps the user signed in when a page cannot reach the server', async () => {
    let online = false
    signedIn(
      {
        'GET /users/me/bookmarks': () => {
          if (!online) throw new TypeError('Failed to fetch')
          return pageResponse([makeBookmarkedArticle(1)])
        },
      },
      '/bookmarks',
    )

    expect(await screen.findByRole('alert')).toHaveTextContent('Cannot reach the FeedMind server')
    expect(storedSession()).not.toBeNull()
    expect(screen.getByRole('button', { name: 'Log out' })).toBeInTheDocument()

    online = true
    fireEvent.click(screen.getByRole('button', { name: 'Try again' }))
    expect(await screen.findByRole('article', { name: /^Article 1(?!\d)/ })).toBeInTheDocument()
  })
})

describe('page titles', () => {
  it('names the browser tab after the current page', async () => {
    signedIn(
      {
        'GET /feed': () => feedResponse([]),
        'GET /users/me/history': () => pageResponse([]),
        'GET /sources/4': () =>
          jsonResponse(200, {
            data: { ...makeFollowedSource(4, { name: 'NASA News' }), is_followed: true },
          }),
      },
      '/',
    )
    await waitFor(() => expect(document.title).toBe('Your feed · FeedMind'))

    fireEvent.click(within(screen.getByRole('navigation', { name: 'Main' })).getByRole('link', { name: 'History' }))
    await waitFor(() => expect(document.title).toBe('Reading history · FeedMind'))
  })

  it('uses the source name on its details page and the form title on login', async () => {
    signedIn(
      {
        'GET /sources/4': () =>
          jsonResponse(200, {
            data: {
              id: 4,
              name: 'NASA News',
              feed_url: 'https://nasa.example/feed',
              website_url: null,
              description: null,
              category: { id: 5, name: 'Science', slug: 'science' },
              is_followed: false,
            },
          }),
      },
      '/sources/4',
    )
    await waitFor(() => expect(document.title).toBe('NASA News · FeedMind'))

    fireEvent.click(screen.getByRole('button', { name: 'Log out' }))
    await waitFor(() => expect(document.title).toBe('Log in · FeedMind'))
  })
})

describe('keyboard support', () => {
  it('offers a skip link that moves focus to the page content', async () => {
    signedIn({ 'GET /feed': () => feedResponse([]) }, '/')
    await screen.findByRole('heading', { name: 'Your feed' })

    fireEvent.click(screen.getByRole('link', { name: 'Skip to main content' }))

    expect(document.activeElement).toBe(screen.getByRole('main'))
  })

  it('keeps focus in the list when the focused article is dismissed', async () => {
    signedIn(
      {
        'GET /feed': () => feedResponse([makeArticle(1), makeArticle(2), makeArticle(3)]),
        'PUT /articles/2/feedback': () =>
          jsonResponse(200, {
            data: {
              article_id: 2,
              feedback_type: 'DISMISS',
              created_at: '2026-12-11T10:00:00Z',
              updated_at: '2026-12-11T10:00:00Z',
            },
          }),
      },
      '/',
    )
    const second = await screen.findByRole('article', { name: /^Article 2(?!\d)/ })
    const dismiss = within(second).getByRole('button', { name: 'Dismiss' })
    dismiss.focus()
    fireEvent.click(dismiss)

    await waitFor(() =>
      expect(screen.queryByRole('article', { name: /^Article 2(?!\d)/ })).not.toBeInTheDocument(),
    )
    // Focus moves to the article that took its place, not to <body>.
    await waitFor(() =>
      expect(screen.getByRole('article', { name: /^Article 3(?!\d)/ })).toContainElement(
        document.activeElement as HTMLElement,
      ),
    )
  })

  it('keeps focus in the list when the last followed source is unfollowed', async () => {
    signedIn(
      {
        'GET /users/me/sources': () => pageResponse([makeFollowedSource(1), makeFollowedSource(2)]),
        'DELETE /users/me/sources/2': () => new Response(null, { status: 204 }),
      },
      '/following',
    )
    const last = await screen.findByRole('article', { name: 'Source 2' })
    const unfollow = within(last).getByRole('button', { name: 'Unfollow Source 2' })
    unfollow.focus()
    fireEvent.click(unfollow)

    await waitFor(() => expect(screen.queryByRole('article', { name: 'Source 2' })).not.toBeInTheDocument())
    await waitFor(() =>
      expect(screen.getByRole('article', { name: 'Source 1' })).toContainElement(
        document.activeElement as HTMLElement,
      ),
    )
  })
})

describe('changes carried between pages', () => {
  it('points an empty feed to Explore', async () => {
    signedIn({ 'GET /feed': () => feedResponse([]), 'GET /sources': () => pageResponse([]) }, '/')

    fireEvent.click(await screen.findByRole('link', { name: 'Explore sources' }))

    expect(await screen.findByRole('heading', { name: 'Explore sources' })).toBeInTheDocument()
  })

  it('reloads the feed after preferences are saved, so the new ranking is shown', async () => {
    let preferred: number[] = []
    const { requests } = signedIn(
      {
        'GET /feed': () =>
          // The backend ranks Science first once Science is preferred.
          feedResponse(
            preferred.includes(5)
              ? [makeArticle(2, { title: 'Science story' }), makeArticle(1, { title: 'Tech story' })]
              : [makeArticle(1, { title: 'Tech story' }), makeArticle(2, { title: 'Science story' })],
          ),
        'GET /users/me/preferences': () => jsonResponse(200, { data: { categories: [] } }),
        'PUT /users/me/preferences': ({ body }) => {
          preferred = (body as { category_ids: number[] }).category_ids
          return jsonResponse(200, {
            data: { categories: CATEGORIES.filter((c) => preferred.includes(c.id)) },
          })
        },
      },
      '/',
    )
    const titles = () => screen.getAllByRole('heading', { level: 2 }).map((h) => h.textContent)
    await screen.findByText('Tech story')
    expect(titles()[0]).toMatch(/^Tech story/)

    const nav = within(screen.getByRole('navigation', { name: 'Main' }))
    fireEvent.click(nav.getByRole('link', { name: 'Preferences' }))
    fireEvent.click(await screen.findByRole('checkbox', { name: /^Science/ }))
    fireEvent.click(screen.getByRole('button', { name: 'Save changes' }))
    await screen.findByText('Preferences saved.')

    fireEvent.click(nav.getByRole('link', { name: 'Feed' }))
    await screen.findByText('Science story')
    await waitFor(() => expect(titles()[0]).toMatch(/^Science story/))
    expect(requests.filter((r) => r.path === '/feed')).toHaveLength(2)
  })
})
