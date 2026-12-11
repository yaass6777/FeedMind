import { fireEvent, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'

import { redirectTarget } from './components/RouteGuards'
import {
  USER,
  appRoutes,
  deferred,
  errorResponse,
  jsonResponse,
  mockApi,
  renderApp,
  storeSession,
  storedSession,
} from './test/helpers'

function signedIn() {
  storeSession()
  return mockApi({ 'GET /users/me': () => jsonResponse(200, { data: USER }), ...appRoutes() })
}

describe('routing', () => {
  it('sends unauthenticated users from a protected route to login', async () => {
    mockApi({})
    renderApp('/')

    expect(await screen.findByRole('heading', { name: 'Log in' })).toBeInTheDocument()
    expect(screen.queryByRole('heading', { name: 'Your feed' })).not.toBeInTheDocument()
  })

  it('sends unknown paths into the app (and so to login when signed out)', async () => {
    mockApi({})
    renderApp('/no-such-page')

    expect(await screen.findByRole('heading', { name: 'Log in' })).toBeInTheDocument()
  })

  it('shows the protected landing page to an authenticated user', async () => {
    signedIn()
    renderApp('/')

    expect(await screen.findByRole('heading', { name: 'Your feed' })).toBeInTheDocument()
    expect(screen.getByText(USER.email)).toBeInTheDocument()
  })

  it.each(['/login', '/register'])('redirects an authenticated user away from %s', async (path) => {
    signedIn()
    renderApp(path)

    expect(await screen.findByRole('heading', { name: 'Your feed' })).toBeInTheDocument()
  })

  it('renders nothing protected until the session has been checked', async () => {
    storeSession()
    const pending = deferred<Response>()
    mockApi({ 'GET /users/me': () => pending.promise, ...appRoutes() })
    renderApp('/')

    expect(screen.getByRole('status')).toHaveTextContent('Checking your session')
    expect(screen.queryByRole('heading', { name: 'Your feed' })).not.toBeInTheDocument()
    expect(screen.queryByRole('heading', { name: 'Log in' })).not.toBeInTheDocument()

    pending.resolve(jsonResponse(200, { data: USER }))
    expect(await screen.findByRole('heading', { name: 'Your feed' })).toBeInTheDocument()
  })

  it('offers a retry when the session cannot be checked', async () => {
    storeSession()
    let online = false
    mockApi({
      ...appRoutes(),
      'GET /users/me': () => {
        if (!online) throw new TypeError('Failed to fetch')
        return jsonResponse(200, { data: USER })
      },
    })
    renderApp('/')

    expect(await screen.findByRole('alert')).toHaveTextContent('Cannot reach the FeedMind server')
    online = true
    fireEvent.click(screen.getByRole('button', { name: 'Try again' }))

    expect(await screen.findByRole('heading', { name: 'Your feed' })).toBeInTheDocument()
  })

  it('returns to login with a notice when the stored session is rejected', async () => {
    storeSession()
    mockApi({ 'GET /users/me': () => errorResponse(401, 'UNAUTHORIZED') })
    renderApp('/')

    expect(await screen.findByRole('heading', { name: 'Log in' })).toBeInTheDocument()
    expect(screen.getByRole('status')).toHaveTextContent('Your session has ended')
  })

  it('logs out to the login page and clears the session', async () => {
    signedIn()
    renderApp('/')

    fireEvent.click(await screen.findByRole('button', { name: 'Log out' }))

    expect(await screen.findByRole('heading', { name: 'Log in' })).toBeInTheDocument()
    expect(screen.queryByText('Your session has ended. Please log in again.')).not.toBeInTheDocument()
    expect(storedSession()).toBeNull()
  })
})

describe('redirectTarget', () => {
  it('accepts in-app paths only', () => {
    expect(redirectTarget({ from: '/somewhere?x=1' })).toBe('/somewhere?x=1')
    expect(redirectTarget({ from: '//evil.example' })).toBe('/')
    expect(redirectTarget({ from: 'https://evil.example' })).toBe('/')
    expect(redirectTarget(null)).toBe('/')
  })
})
