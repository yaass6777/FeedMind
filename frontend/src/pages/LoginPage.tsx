import { useRef, useState } from 'react'
import { Link, useLocation } from 'react-router'

import { AuthLayout } from '../components/AuthLayout'
import { FormField, FormMessage, SubmitButton } from '../components/FormControls'
import { useAuth } from '../hooks/useAuth'
import { describeError } from '../utils/errorMessages'
import { validateEmail, validateLoginPassword } from '../utils/validation'

interface LoginErrors {
  email: string | null
  password: string | null
}

const NO_ERRORS: LoginErrors = { email: null, password: null }

export default function LoginPage() {
  const { login, sessionExpired } = useAuth()
  const location = useLocation()
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [errors, setErrors] = useState<LoginErrors>(NO_ERRORS)
  const [formError, setFormError] = useState<string | null>(null)
  const [submitting, setSubmitting] = useState(false)
  const emailRef = useRef<HTMLInputElement>(null)
  const passwordRef = useRef<HTMLInputElement>(null)

  async function submit() {
    if (submitting) return
    const nextErrors: LoginErrors = {
      email: validateEmail(email),
      password: validateLoginPassword(password),
    }
    setErrors(nextErrors)
    setFormError(null)
    if (nextErrors.email) return emailRef.current?.focus()
    if (nextErrors.password) return passwordRef.current?.focus()

    setSubmitting(true)
    try {
      // On success the session is established and PublicOnlyRoute redirects.
      await login({ email: email.trim(), password })
    } catch (error) {
      setFormError(describeError(error))
      setSubmitting(false)
    }
  }

  return (
    <AuthLayout title="Log in">
      <form
        noValidate
        onSubmit={(event) => {
          event.preventDefault()
          void submit()
        }}
        className="space-y-4"
      >
        {formError ? (
          <FormMessage tone="error">{formError}</FormMessage>
        ) : sessionExpired ? (
          <FormMessage tone="info">Your session has ended. Please log in again.</FormMessage>
        ) : null}

        <FormField
          ref={emailRef}
          label="Email"
          type="email"
          name="email"
          autoComplete="email"
          value={email}
          error={errors.email}
          readOnly={submitting}
          onChange={(event) => {
            setEmail(event.target.value)
            setErrors((current) => ({ ...current, email: null }))
          }}
        />
        <FormField
          ref={passwordRef}
          label="Password"
          type="password"
          name="password"
          autoComplete="current-password"
          value={password}
          error={errors.password}
          readOnly={submitting}
          onChange={(event) => {
            setPassword(event.target.value)
            setErrors((current) => ({ ...current, password: null }))
          }}
        />

        <SubmitButton loading={submitting} loadingText="Logging in…">
          Log in
        </SubmitButton>
      </form>

      <p className="mt-6 text-center text-sm text-slate-600">
        New to FeedMind?{' '}
        <Link
          to="/register"
          state={location.state}
          className="font-medium text-indigo-700 underline-offset-2 hover:underline focus-visible:outline-2 focus-visible:outline-indigo-600"
        >
          Create an account
        </Link>
      </p>
    </AuthLayout>
  )
}
