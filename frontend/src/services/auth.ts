// Authentication endpoints. Responses are checked before use so a malformed
// answer surfaces as an ApiError instead of a broken session.

import type { LoginRequest, LoginResponse, RegisterRequest, UserPublic } from '../types/api'
import { ApiError, apiRequest } from './apiClient'

function invalidResponse(): ApiError {
  return new ApiError(
    'invalid_response',
    null,
    'INVALID_RESPONSE',
    'The server returned an unexpected response.',
  )
}

function isUserPublic(value: unknown): value is UserPublic {
  if (typeof value !== 'object' || value === null) return false
  const user = value as Record<string, unknown>
  return (
    typeof user.id === 'number' &&
    typeof user.name === 'string' &&
    typeof user.email === 'string' &&
    typeof user.created_at === 'string'
  )
}

function toUser(value: unknown): UserPublic {
  if (!isUserPublic(value)) throw invalidResponse()
  const { id, name, email, created_at } = value
  return { id, name, email, created_at }
}

function toLoginResponse(value: unknown): LoginResponse {
  if (typeof value !== 'object' || value === null) throw invalidResponse()
  const result = value as Record<string, unknown>
  if (
    typeof result.access_token !== 'string' ||
    result.access_token === '' ||
    result.token_type !== 'Bearer' ||
    typeof result.expires_in !== 'number' ||
    !Number.isFinite(result.expires_in) ||
    result.expires_in <= 0
  ) {
    throw invalidResponse()
  }
  return {
    access_token: result.access_token,
    token_type: 'Bearer',
    expires_in: result.expires_in,
    user: toUser(result.user),
  }
}

/** Create an account. Does not sign in: registration returns no token. */
export async function registerUser(request: RegisterRequest): Promise<UserPublic> {
  return toUser(await apiRequest('/auth/register', { method: 'POST', body: request, auth: false }))
}

/** Exchange credentials for an access token. A 401 means invalid credentials. */
export async function loginUser(request: LoginRequest): Promise<LoginResponse> {
  return toLoginResponse(
    await apiRequest('/auth/login', { method: 'POST', body: request, auth: false }),
  )
}

/** The signed-in user's profile (`GET /users/me`). */
export async function fetchCurrentUser(): Promise<UserPublic> {
  return toUser(await apiRequest('/users/me'))
}
