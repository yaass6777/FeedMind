// Feed, categories and article interactions. Ranking, filtering and exclusion
// rules all live in the backend; these functions only talk to it.

import type {
  Article,
  ArticleFeedback,
  Category,
  FeedSort,
  FeedbackType,
  OpenedArticle,
  Page,
} from '../types/api'
import { apiRequest, invalidResponseError } from './apiClient'

/** Articles per feed page (the backend accepts 1–100, default 20). */
export const FEED_PAGE_SIZE = 20

export interface FeedQuery {
  sort: FeedSort
  /** Only articles in this category; null for all. */
  categoryId: number | null
  limit?: number
  offset?: number
}

type Json = Record<string, unknown>

function isObject(value: unknown): value is Json {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

export function isArticle(value: unknown): value is Article {
  return (
    isObject(value) &&
    typeof value.id === 'number' &&
    typeof value.title === 'string' &&
    typeof value.original_url === 'string' &&
    Array.isArray(value.sources) &&
    Array.isArray(value.categories) &&
    typeof value.is_read === 'boolean' &&
    (value.feedback === null ||
      value.feedback === 'LIKE' ||
      value.feedback === 'DISLIKE' ||
      value.feedback === 'DISMISS')
  )
}

function toArticlePage(value: unknown): Page<Article> {
  if (
    !isObject(value) ||
    !Array.isArray(value.items) ||
    !value.items.every(isArticle) ||
    typeof value.total !== 'number' ||
    typeof value.limit !== 'number' ||
    typeof value.offset !== 'number'
  ) {
    throw invalidResponseError()
  }
  return { items: value.items, total: value.total, limit: value.limit, offset: value.offset }
}

/** One page of the signed-in user's feed (`GET /feed`), in the backend's order. */
export async function fetchFeed({
  sort,
  categoryId,
  limit = FEED_PAGE_SIZE,
  offset = 0,
}: FeedQuery): Promise<Page<Article>> {
  const params = new URLSearchParams({ sort, limit: String(limit), offset: String(offset) })
  if (categoryId !== null) params.set('category_id', String(categoryId))
  return toArticlePage(await apiRequest(`/feed?${params.toString()}`))
}

/** Every category, ordered by id (`GET /categories`, not paginated). */
export async function fetchCategories(): Promise<Category[]> {
  const data = await apiRequest('/categories')
  if (
    !Array.isArray(data) ||
    !data.every(
      (item) => isObject(item) && typeof item.id === 'number' && typeof item.name === 'string',
    )
  ) {
    throw invalidResponseError()
  }
  return data as Category[]
}

/** Record that the user opened the article (reading history). Does not mark it read. */
export async function recordArticleOpen(articleId: number): Promise<OpenedArticle> {
  return apiRequest<OpenedArticle>(`/articles/${articleId}/open`, { method: 'POST' })
}

export async function markArticleRead(articleId: number): Promise<void> {
  await apiRequest<void>(`/articles/${articleId}/read`, { method: 'PUT' })
}

export async function markArticleUnread(articleId: number): Promise<void> {
  await apiRequest<void>(`/articles/${articleId}/read`, { method: 'DELETE' })
}

/** Set (or replace) the user's feedback on the article. */
export async function setArticleFeedback(
  articleId: number,
  feedbackType: FeedbackType,
): Promise<ArticleFeedback> {
  const data = await apiRequest(`/articles/${articleId}/feedback`, {
    method: 'PUT',
    body: { feedback_type: feedbackType },
  })
  if (!isObject(data) || data.feedback_type !== feedbackType) throw invalidResponseError()
  return data as unknown as ArticleFeedback
}

/** Remove the user's feedback on the article (404 FEEDBACK_NOT_FOUND if there is none). */
export async function removeArticleFeedback(articleId: number): Promise<void> {
  await apiRequest<void>(`/articles/${articleId}/feedback`, { method: 'DELETE' })
}
