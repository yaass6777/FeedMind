// Thin wrapper around fetch for the FeedMind API.
//
// - Builds URLs from VITE_API_BASE_URL (which always ends in exactly one /api/v1).
// - Sends and parses JSON, unwraps the `{"data": ...}` envelope and turns every
//   failure into an ApiError (HTTP error, network failure or unexpected response).
// - Attaches the stored Bearer token to authenticated requests (the default).
//
// 401 handling: only a request that was sent WITH the current session's token can
// invalidate the session (through the handler AuthProvider registers). Public
// requests such as POST /auth/login are sent without a token, so their 401
// (INVALID_CREDENTIALS) is an ordinary error for the caller to show.

import type { ApiErrorBody } from '../types/api'
import { isSessionExpired, readSession } from './session'

export const API_PREFIX = '/api/v1'
export const DEFAULT_API_BASE_URL = `http://localhost:8000${API_PREFIX}`

/**
 * Normalize a configured base URL so it ends in `/api/v1` exactly once:
 * `http://host:8000`, `http://host:8000/` and `http://host:8000/api/v1/` all
 * become `http://host:8000/api/v1`. Empty or missing values use the default.
 */
export function resolveApiBaseUrl(configured: string | undefined): string {
  const trimmed = (configured ?? '').trim().replace(/\/+$/, '')
  if (trimmed === '') return DEFAULT_API_BASE_URL
  return trimmed.endsWith(API_PREFIX) ? trimmed : `${trimmed}${API_PREFIX}`
}

export const API_BASE_URL = resolveApiBaseUrl(import.meta.env.VITE_API_BASE_URL)

export type ApiErrorKind =
  /** The server answered with an error status. */
  | 'http'
  /** The request never got an answer (offline, DNS, CORS, server down). */
  | 'network'
  /** The server answered, but not with the expected FeedMind response. */
  | 'invalid_response'

export class ApiError extends Error {
  readonly kind: ApiErrorKind
  /** HTTP status, or null when no response was received. */
  readonly status: number | null
  /** The backend's error code (e.g. INVALID_CREDENTIALS), or a client-side one. */
  readonly code: string

  constructor(kind: ApiErrorKind, status: number | null, code: string, message: string) {
    super(message)
    this.name = 'ApiError'
    this.kind = kind
    this.status = status
    this.code = code
  }
}

/** The error for a response whose content is not what the endpoint promises. */
export function invalidResponseError(): ApiError {
  return new ApiError(
    'invalid_response',
    null,
    'INVALID_RESPONSE',
    'The server returned an unexpected response.',
  )
}

/** True for a 401 answer or a missing/expired session on an authenticated request. */
export function isUnauthorizedError(error: unknown): error is ApiError {
  return error instanceof ApiError && error.status === 401
}

type UnauthorizedHandler = () => void
let unauthorizedHandler: UnauthorizedHandler | null = null

/** Register the callback that ends the session when an authenticated request gets a 401. */
export function setUnauthorizedHandler(handler: UnauthorizedHandler | null): void {
  unauthorizedHandler = handler
}

export interface RequestOptions {
  method?: 'GET' | 'POST' | 'PUT' | 'PATCH' | 'DELETE'
  /** Serialized as JSON. */
  body?: unknown
  /** Attach the stored Bearer token (default true). Public endpoints pass false. */
  auth?: boolean
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function parseErrorBody(payload: unknown): ApiErrorBody | null {
  if (!isRecord(payload) || !isRecord(payload.error)) return null
  const { code, message } = payload.error
  return typeof code === 'string' && typeof message === 'string' ? { code, message } : null
}

async function readJson(response: Response): Promise<unknown> {
  const text = await response.text()
  if (text === '') return undefined
  return JSON.parse(text) // SyntaxError for a non-JSON body
}

/**
 * Send a request to `path` (relative to the API base, starting with "/") and
 * return the response's `data`. A 204 response resolves to `undefined`, so call
 * such endpoints as `apiRequest<void>(...)`.
 *
 * @throws ApiError for every failure.
 */
export async function apiRequest<T = unknown>(
  path: string,
  { method = 'GET', body, auth = true }: RequestOptions = {},
): Promise<T> {
  const headers: Record<string, string> = { Accept: 'application/json' }
  if (body !== undefined) headers['Content-Type'] = 'application/json'

  let token: string | null = null
  if (auth) {
    const session = readSession()
    if (session === null) {
      throw new ApiError('http', 401, 'NOT_AUTHENTICATED', 'You are not signed in.')
    }
    if (isSessionExpired(session)) {
      unauthorizedHandler?.()
      throw new ApiError('http', 401, 'SESSION_EXPIRED', 'Your session has expired.')
    }
    token = session.accessToken
    headers.Authorization = `Bearer ${token}`
  }

  let response: Response
  try {
    response = await fetch(`${API_BASE_URL}${path}`, {
      method,
      headers,
      body: body === undefined ? undefined : JSON.stringify(body),
    })
  } catch {
    throw new ApiError('network', null, 'NETWORK_ERROR', 'Could not reach the server.')
  }

  if (response.status === 204) return undefined as T

  let payload: unknown
  try {
    payload = await readJson(response)
  } catch {
    payload = undefined
    if (response.ok) {
      throw new ApiError(
        'invalid_response',
        response.status,
        'INVALID_RESPONSE',
        'The server returned an unexpected response.',
      )
    }
  }

  if (!response.ok) {
    // Only the session that sent this request may be ended by its 401: a request
    // still in flight from an earlier session (logged out, or replaced by a new
    // login) must not end the current one.
    if (response.status === 401 && token !== null && readSession()?.accessToken === token) {
      unauthorizedHandler?.()
    }
    const errorBody = parseErrorBody(payload)
    throw new ApiError(
      'http',
      response.status,
      errorBody?.code ?? `HTTP_${response.status}`,
      errorBody?.message ?? `Request failed with status ${response.status}.`,
    )
  }

  if (!isRecord(payload) || !('data' in payload)) {
    throw new ApiError(
      'invalid_response',
      response.status,
      'INVALID_RESPONSE',
      'The server returned an unexpected response.',
    )
  }
  return payload.data as T
}
