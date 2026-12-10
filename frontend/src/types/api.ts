// Shapes of the FeedMind REST API (backend/app/schemas). Keep in step with the backend.

/** Successful response envelope: `{"data": ...}`. */
export interface DataEnvelope<T> {
  data: T
}

/** Error response envelope: `{"error": {"code": ..., "message": ...}}`. */
export interface ErrorEnvelope {
  error: ApiErrorBody
}

export interface ApiErrorBody {
  code: string
  message: string
}

/** One page of a limit/offset listing (`app/schemas/pagination.py`). */
export interface Page<T> {
  items: T[]
  total: number
  limit: number
  offset: number
}

/** The public view of a user (`UserPublic`). `created_at` is ISO 8601 in UTC. */
export interface UserPublic {
  id: number
  name: string
  email: string
  created_at: string
}

/** `POST /auth/register` body. */
export interface RegisterRequest {
  name: string
  email: string
  password: string
}

/** `POST /auth/login` body (JSON, not an OAuth2 form). */
export interface LoginRequest {
  email: string
  password: string
}

/** `POST /auth/login` result, inside the `data` envelope. */
export interface LoginResponse {
  access_token: string
  token_type: 'Bearer'
  /** Token lifetime in seconds. */
  expires_in: number
  user: UserPublic
}
