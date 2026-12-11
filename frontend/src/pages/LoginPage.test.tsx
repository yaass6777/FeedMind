import { fireEvent, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'

import {
  USER,
  appRoutes,
  deferred,
  errorResponse,
  loginSuccess,
  mockApi,
  renderApp,
  storedSession,
} from '../test/helpers'

function fillIn(email: string, password: string) {
  fireEvent.change(screen.getByLabelText('Email'), { target: { value: email } })
  fireEvent.change(screen.getByLabelText('Password'), { target: { value: password } })
}

function submit() {
  fireEvent.click(screen.getByRole('button', { name: 'Log in' }))
}

describe('LoginPage', () => {
  it('requires an email and a password', () => {
    const { fetchMock } = mockApi({})
    renderApp('/login')

    submit()

    expect(screen.getByText('Enter your email address.')).toBeInTheDocument()
    expect(screen.getByText('Enter your password.')).toBeInTheDocument()
    expect(screen.getByLabelText('Email')).toHaveAttribute('aria-invalid', 'true')
    expect(screen.getByLabelText('Email')).toHaveFocus()
    expect(fetchMock).not.toHaveBeenCalled()
  })

  it('rejects an invalid email address', () => {
    const { fetchMock } = mockApi({})
    renderApp('/login')

    fillIn('not-an-email', 'whatever')
    submit()

    expect(screen.getByText('Enter a valid email address.')).toBeInTheDocument()
    expect(fetchMock).not.toHaveBeenCalled()
  })

  it('logs in and opens the app', async () => {
    const { requests } = mockApi({ 'POST /auth/login': () => loginSuccess(), ...appRoutes() })
    renderApp('/login')

    fillIn(`  ${USER.email} `, ' pass word ')
    submit()

    expect(await screen.findByRole('heading', { name: 'Your feed' })).toBeInTheDocument()
    // Email trimmed; password sent exactly as typed.
    expect(requests[0].body).toEqual({ email: USER.email, password: ' pass word ' })
  })

  it('disables the button while logging in', async () => {
    const pending = deferred<Response>()
    mockApi({ 'POST /auth/login': () => pending.promise, ...appRoutes() })
    renderApp('/login')

    fillIn(USER.email, 'secret')
    submit()

    const button = screen.getByRole('button', { name: 'Logging in…' })
    expect(button).toBeDisabled()
    fireEvent.click(button)

    pending.resolve(loginSuccess())
    expect(await screen.findByRole('heading', { name: 'Your feed' })).toBeInTheDocument()
  })

  it('shows invalid credentials without leaving the page', async () => {
    mockApi({
      'POST /auth/login': () => errorResponse(401, 'INVALID_CREDENTIALS', 'Invalid email or password.'),
    })
    renderApp('/login')

    fillIn(USER.email, 'wrong password')
    submit()

    expect(await screen.findByRole('alert')).toHaveTextContent('Invalid email or password.')
    expect(screen.getByRole('heading', { name: 'Log in' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Log in' })).toBeEnabled()
    expect(screen.queryByText(/session has ended/)).not.toBeInTheDocument()
    expect(storedSession()).toBeNull()
  })

  it.each([
    [() => errorResponse(422, 'VALIDATION_ERROR'), 'Some of the details were not accepted'],
    [() => errorResponse(500, 'INTERNAL_SERVER_ERROR'), 'The server is unavailable'],
    [
      () => {
        throw new TypeError('Failed to fetch')
      },
      'Cannot reach the FeedMind server',
    ],
  ])('explains other failures (%#)', async (respond, message) => {
    mockApi({ 'POST /auth/login': respond })
    renderApp('/login')

    fillIn(USER.email, 'secret')
    submit()

    expect(await screen.findByRole('alert')).toHaveTextContent(message)
  })
})
