import { useRef, useState } from 'react'
import { Link, useLocation } from 'react-router'

import { AuthLayout } from '../components/AuthLayout'
import { FormField, FormMessage, SubmitButton } from '../components/FormControls'
import { RegisteredButLoginFailedError } from '../context/AuthContext'
import { useAuth } from '../hooks/useAuth'
import { ApiError } from '../services/apiClient'
import { describeError } from '../utils/errorMessages'
import {
  validateEmail,
  validateName,
  validateNewPassword,
  validatePasswordConfirmation,
} from '../utils/validation'

type Field = 'name' | 'email' | 'password' | 'confirmPassword'
type FieldErrors = Record<Field, string | null>

const NO_ERRORS: FieldErrors = { name: null, email: null, password: null, confirmPassword: null }
const FIELD_ORDER: Field[] = ['name', 'email', 'password', 'confirmPassword']

type Phase = 'idle' | 'creating' | 'signing-in' | 'created-not-signed-in'

const linkClass =
  'font-medium text-indigo-700 underline-offset-2 hover:underline focus-visible:outline-2 focus-visible:outline-indigo-600'

export default function RegisterPage() {
  const { register } = useAuth()
  const location = useLocation()
  const [values, setValues] = useState<Record<Field, string>>({
    name: '',
    email: '',
    password: '',
    confirmPassword: '',
  })
  const [errors, setErrors] = useState<FieldErrors>(NO_ERRORS)
  const [formError, setFormError] = useState<string | null>(null)
  const [phase, setPhase] = useState<Phase>('idle')
  const refs = {
    name: useRef<HTMLInputElement>(null),
    email: useRef<HTMLInputElement>(null),
    password: useRef<HTMLInputElement>(null),
    confirmPassword: useRef<HTMLInputElement>(null),
  }
  const submitting = phase === 'creating' || phase === 'signing-in'

  function update(field: Field, value: string) {
    setValues((current) => ({ ...current, [field]: value }))
    setErrors((current) => ({ ...current, [field]: null }))
  }

  async function submit() {
    if (submitting) return
    const nextErrors: FieldErrors = {
      name: validateName(values.name),
      email: validateEmail(values.email),
      password: validateNewPassword(values.password),
      confirmPassword: validatePasswordConfirmation(values.password, values.confirmPassword),
    }
    setErrors(nextErrors)
    setFormError(null)
    const firstInvalid = FIELD_ORDER.find((field) => nextErrors[field] !== null)
    if (firstInvalid) return refs[firstInvalid].current?.focus()

    setPhase('creating')
    try {
      // The password is sent exactly as typed; name and email are trimmed, as
      // the backend would do anyway.
      await register(
        { name: values.name.trim(), email: values.email.trim(), password: values.password },
        { onAccountCreated: () => setPhase('signing-in') },
      )
      // Signed in: PublicOnlyRoute redirects into the app.
    } catch (error) {
      if (error instanceof RegisteredButLoginFailedError) {
        setFormError(describeError(error.cause))
        setPhase('created-not-signed-in')
        return
      }
      if (error instanceof ApiError && error.code === 'EMAIL_ALREADY_REGISTERED') {
        setErrors((current) => ({ ...current, email: describeError(error) }))
        setPhase('idle')
        refs.email.current?.focus()
        return
      }
      setFormError(describeError(error))
      setPhase('idle')
    }
  }

  if (phase === 'created-not-signed-in') {
    return (
      <AuthLayout title="Account created">
        <div className="space-y-4">
          <FormMessage tone="success">Your account was created.</FormMessage>
          <FormMessage tone="error">
            We couldn’t sign you in automatically. {formError}
          </FormMessage>
          <p className="text-sm text-slate-600">
            <Link to="/login" state={location.state} className={linkClass}>
              Go to log in
            </Link>
          </p>
        </div>
      </AuthLayout>
    )
  }

  return (
    <AuthLayout title="Create your account">
      <form
        noValidate
        onSubmit={(event) => {
          event.preventDefault()
          void submit()
        }}
        className="space-y-4"
      >
        {phase === 'signing-in' ? (
          <FormMessage tone="success">Account created. Signing you in…</FormMessage>
        ) : formError ? (
          <FormMessage tone="error">{formError}</FormMessage>
        ) : null}

        <FormField
          ref={refs.name}
          label="Name"
          name="name"
          autoComplete="name"
          value={values.name}
          error={errors.name}
          readOnly={submitting}
          onChange={(event) => update('name', event.target.value)}
        />
        <FormField
          ref={refs.email}
          label="Email"
          type="email"
          name="email"
          autoComplete="email"
          value={values.email}
          error={errors.email}
          readOnly={submitting}
          onChange={(event) => update('email', event.target.value)}
        />
        <FormField
          ref={refs.password}
          label="Password"
          type="password"
          name="password"
          autoComplete="new-password"
          value={values.password}
          error={errors.password}
          readOnly={submitting}
          onChange={(event) => update('password', event.target.value)}
        />
        <FormField
          ref={refs.confirmPassword}
          label="Confirm password"
          type="password"
          name="confirmPassword"
          autoComplete="new-password"
          value={values.confirmPassword}
          error={errors.confirmPassword}
          readOnly={submitting}
          onChange={(event) => update('confirmPassword', event.target.value)}
        />
        <p className="text-xs text-slate-500">Use 8 to 128 characters for your password.</p>

        <SubmitButton
          loading={submitting}
          loadingText={phase === 'signing-in' ? 'Signing in…' : 'Creating account…'}
        >
          Create account
        </SubmitButton>
      </form>

      <p className="mt-6 text-center text-sm text-slate-600">
        Already have an account?{' '}
        <Link to="/login" state={location.state} className={linkClass}>
          Log in
        </Link>
      </p>
    </AuthLayout>
  )
}
