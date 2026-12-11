// User-facing text for API failures. Messages never reveal more than the
// backend does (e.g. login never says whether the email exists).

import { ApiError } from '../services/apiClient'

export function describeError(error: unknown): string {
  if (!(error instanceof ApiError)) return 'Something went wrong. Please try again.'

  switch (error.kind) {
    case 'network':
      return 'Cannot reach the FeedMind server. Check your connection and try again.'
    case 'invalid_response':
      return 'The server returned an unexpected response. Please try again.'
    case 'http':
      break
  }

  switch (error.code) {
    case 'INVALID_CREDENTIALS':
      return 'Invalid email or password.'
    case 'EMAIL_ALREADY_REGISTERED':
      return 'An account with this email already exists.'
    case 'VALIDATION_ERROR':
      return 'Some of the details were not accepted. Please check them and try again.'
    case 'ARTICLE_NOT_FOUND':
      return 'This article is no longer available.'
    case 'SOURCE_NOT_FOUND':
      return 'This source is no longer available.'
    case 'UNKNOWN_CATEGORY':
      return 'Some of the selected categories no longer exist. Reload the page and try again.'
  }

  const status = error.status ?? 0
  if (status === 401) return 'Your session has expired. Please sign in again.'
  if (status === 429) return 'Too many attempts. Please wait a moment and try again.'
  if (status >= 500) return 'The server is unavailable right now. Please try again shortly.'
  return 'Something went wrong. Please try again.'
}
