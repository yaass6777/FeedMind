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

// --- Articles, feed and categories --------------------------------------------------

/** Feedback values (`app/models/enums.py` FeedbackType). */
export type FeedbackType = 'LIKE' | 'DISLIKE' | 'DISMISS'

/** Compact category embedded in articles (`CategorySummary`). */
export interface CategorySummary {
  id: number
  name: string
  slug: string
}

/** Full catalog category (`GET /categories`, `CategoryPublic`). */
export interface Category extends CategorySummary {
  description: string | null
}

/** A source listing an article (`SourceSummary`). */
export interface SourceSummary {
  id: number
  name: string
}

/**
 * An article with the signed-in user's state for it (`ArticlePublic`). An article
 * can be listed by several sources and belong to several categories.
 */
export interface Article {
  id: number
  title: string
  description: string | null
  /** The publisher's page, for external navigation. */
  original_url: string
  canonical_url: string
  author: string | null
  /** Not extracted by the backend yet, so currently always null. */
  image_url: string | null
  published_at: string | null
  sources: SourceSummary[]
  categories: CategorySummary[]
  is_bookmarked: boolean
  is_read: boolean
  feedback: FeedbackType | null
}

/** `GET /feed` order: ranked for the user, or newest first. */
export type FeedSort = 'recommended' | 'latest'

/** `POST /articles/{id}/open` result (`OpenedArticle`). */
export interface OpenedArticle {
  article_id: number
  original_url: string
  first_opened_at: string
  last_opened_at: string
}

/** `PUT /articles/{id}/feedback` result (`FeedbackPublic`). */
export interface ArticleFeedback {
  article_id: number
  feedback_type: FeedbackType
  created_at: string
  updated_at: string
}

/** Catalog fields every source representation shares (backend `_SourceFields`). */
export interface SourceBase {
  id: number
  name: string
  feed_url: string
  website_url: string | null
  description: string | null
  category: CategorySummary
}

/** An active catalog source and whether the signed-in user follows it (`SourcePublic`). */
export interface CatalogSource extends SourceBase {
  is_followed: boolean
}

/**
 * A source the signed-in user follows (`FollowedSource`). It may have been
 * deactivated since it was followed (`is_active` false).
 */
export interface FollowedSource extends SourceBase {
  is_active: boolean
  followed_at: string
}

/** A bookmarked article (`BookmarkedArticle`), with when the user bookmarked it. */
export interface BookmarkedArticle extends Article {
  bookmarked_at: string
}

/** The bookmark just created (`BookmarkPublic`). */
export interface BookmarkCreated {
  article_id: number
  bookmarked_at: string
}

/** An article the user has opened (`HistoryArticle`), with its first and latest opens. */
export interface HistoryArticle extends Article {
  first_opened_at: string
  last_opened_at: string
}

/** The user's selected categories, ordered by id (`PreferencesPublic`). */
export interface Preferences {
  categories: CategorySummary[]
}
