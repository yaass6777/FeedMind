import { fireEvent, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'

import {
  USER,
  appRoutes,
  deferred,
  errorResponse,
  jsonResponse,
  loginSuccess,
  mockApi,
  renderApp,
} from '../test/helpers'

interface Values {
  name?: string
  email?: string
  password?: string
  confirmPassword?: string
}

const VALID = {
  name: USER.name,
  email: USER.email,
  password: 'correct horse',
  confirmPassword: 'correct horse',
}

function fillIn(values: Values) {
  const labels: Record<keyof Values, string> = {
    name: 'Name',
    email: 'Email',
    password: 'Password',
    confirmPassword: 'Confirm password',
  }
  for (const [field, value] of Object.entries(values)) {
    fireEvent.change(screen.getByLabelText(labels[field as keyof Values]), {
      target: { value },
    })
  }
}

function submit() {
  fireEvent.click(screen.getByRole('button', { name: 'Create account' }))
}

describe('RegisterPage', () => {
  it('requires every field', () => {
    const { fetchMock } = mockApi({})
    renderApp('/register')

    submit()

    expect(screen.getByText('Enter your name.')).toBeInTheDocument()
    expect(screen.getByText('Enter your email address.')).toBeInTheDocument()
    expect(screen.getByText('Enter a password.')).toBeInTheDocument()
    expect(screen.getByText('Confirm your password.')).toBeInTheDocument()
    expect(screen.getByLabelText('Name')).toHaveFocus()
    expect(fetchMock).not.toHaveBeenCalled()
  })

  it.each([
    [{ name: '   ' }, 'Enter your name.'],
    [{ name: 'x'.repeat(101) }, 'Name must be at most 100 characters.'],
    [{ email: 'ada@example' }, 'Enter a valid email address.'],
    [{ password: 'short12', confirmPassword: 'short12' }, 'Password must be at least 8 characters.'],
    [
      { password: 'p'.repeat(129), confirmPassword: 'p'.repeat(129) },
      'Password must be at most 128 characters.',
    ],
    [{ confirmPassword: 'something else' }, 'Passwords do not match.'],
  ])('validates %o', (override, message) => {
    const { fetchMock } = mockApi({})
    renderApp('/register')

    fillIn({ ...VALID, ...override })
    submit()

    expect(screen.getByText(message)).toBeInTheDocument()
    expect(fetchMock).not.toHaveBeenCalled()
  })

  it('accepts the boundary lengths', async () => {
    const { requests } = mockApi({
      ...appRoutes(),
      'POST /auth/register': () => jsonResponse(201, { data: USER }),
      'POST /auth/login': () => loginSuccess(),
    })
    renderApp('/register')

    fillIn({ ...VALID, name: 'n'.repeat(100), password: '12345678', confirmPassword: '12345678' })
    submit()

    expect(await screen.findByRole('heading', { name: 'Your feed' })).toBeInTheDocument()
    expect(requests[0].body).toMatchObject({ name: 'n'.repeat(100), password: '12345678' })
  })

  it('creates the account, logs in and opens the app', async () => {
    const login = deferred<Response>()
    const { requests } = mockApi({
      ...appRoutes(),
      'POST /auth/register': () => jsonResponse(201, { data: USER }),
      'POST /auth/login': () => login.promise,
    })
    renderApp('/register')

    fillIn({ ...VALID, name: `  ${USER.name}  `, password: ' spaced  pw ', confirmPassword: ' spaced  pw ' })
    submit()

    expect(await screen.findByText('Account created. Signing you in…')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Signing in…' })).toBeDisabled()

    login.resolve(loginSuccess())
    expect(await screen.findByRole('heading', { name: 'Your feed' })).toBeInTheDocument()
    // Name and email trimmed; the password is never altered.
    expect(requests[0].body).toEqual({ name: USER.name, email: USER.email, password: ' spaced  pw ' })
    expect(requests[1].body).toEqual({ email: USER.email, password: ' spaced  pw ' })
  })

  it('disables the button while the account is being created', () => {
    mockApi({ 'POST /auth/register': () => new Promise<Response>(() => {}) })
    renderApp('/register')

    fillIn(VALID)
    submit()

    expect(screen.getByRole('button', { name: 'Creating account…' })).toBeDisabled()
  })

  it('marks a duplicate email on the email field', async () => {
    const { requests } = mockApi({
      'POST /auth/register': () =>
        errorResponse(409, 'EMAIL_ALREADY_REGISTERED', 'An account with this email already exists.'),
    })
    renderApp('/register')

    fillIn(VALID)
    submit()

    expect(await screen.findByText('An account with this email already exists.')).toBeInTheDocument()
    expect(screen.getByLabelText('Email')).toHaveAttribute('aria-invalid', 'true')
    expect(screen.getByLabelText('Email')).toHaveFocus()
    expect(screen.getByRole('button', { name: 'Create account' })).toBeEnabled()
    expect(requests).toHaveLength(1)
  })

  it('explains other registration failures', async () => {
    mockApi({
      'POST /auth/register': () => {
        throw new TypeError('Failed to fetch')
      },
    })
    renderApp('/register')

    fillIn(VALID)
    submit()

    expect(await screen.findByRole('alert')).toHaveTextContent('Cannot reach the FeedMind server')
  })

  it('sends the user to log in when the account exists but the login failed', async () => {
    mockApi({
      'POST /auth/register': () => jsonResponse(201, { data: USER }),
      'POST /auth/login': () => errorResponse(500, 'INTERNAL_SERVER_ERROR'),
    })
    renderApp('/register')

    fillIn(VALID)
    submit()

    expect(await screen.findByRole('heading', { name: 'Account created' })).toBeInTheDocument()
    expect(screen.getByRole('alert')).toHaveTextContent('couldn’t sign you in automatically')
    fireEvent.click(screen.getByRole('link', { name: 'Go to log in' }))
    expect(await screen.findByRole('heading', { name: 'Log in' })).toBeInTheDocument()
  })
})
