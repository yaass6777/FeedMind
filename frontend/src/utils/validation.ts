// Client-side form validation mirroring the backend rules (app/schemas/auth.py).
// Lengths count Unicode code points, as Python's len() does.

export const NAME_MAX_LENGTH = 100
export const EMAIL_MAX_LENGTH = 255
export const PASSWORD_MIN_LENGTH = 8
export const PASSWORD_MAX_LENGTH = 128

// A practical check (something@domain.tld, no spaces or angle brackets); the
// backend's EmailStr remains the authority.
const EMAIL_PATTERN = /^[^\s@<>]+@[^\s@<>]+\.[^\s@<>]+$/

function codePointLength(value: string): number {
  return [...value].length
}

export function validateName(name: string): string | null {
  const trimmed = name.trim()
  if (trimmed === '') return 'Enter your name.'
  if (codePointLength(trimmed) > NAME_MAX_LENGTH) {
    return `Name must be at most ${NAME_MAX_LENGTH} characters.`
  }
  return null
}

export function validateEmail(email: string): string | null {
  const trimmed = email.trim()
  if (trimmed === '') return 'Enter your email address.'
  if (codePointLength(trimmed) > EMAIL_MAX_LENGTH || !EMAIL_PATTERN.test(trimmed)) {
    return 'Enter a valid email address.'
  }
  return null
}

/** Registration password: 8–128 characters, used exactly as typed. */
export function validateNewPassword(password: string): string | null {
  if (password === '') return 'Enter a password.'
  const length = codePointLength(password)
  if (length < PASSWORD_MIN_LENGTH) {
    return `Password must be at least ${PASSWORD_MIN_LENGTH} characters.`
  }
  if (length > PASSWORD_MAX_LENGTH) {
    return `Password must be at most ${PASSWORD_MAX_LENGTH} characters.`
  }
  return null
}

/** Login password: required; no minimum, so existing passwords are never refused here. */
export function validateLoginPassword(password: string): string | null {
  if (password === '') return 'Enter your password.'
  if (codePointLength(password) > PASSWORD_MAX_LENGTH) {
    return `Password must be at most ${PASSWORD_MAX_LENGTH} characters.`
  }
  return null
}

export function validatePasswordConfirmation(password: string, confirmation: string): string | null {
  if (confirmation === '') return 'Confirm your password.'
  if (confirmation !== password) return 'Passwords do not match.'
  return null
}
