// The curated source catalog and the signed-in user's follows. Sources are
// maintained centrally by FeedMind: users can only follow or unfollow them.

import type { CatalogSource, FollowedSource, Page } from '../types/api'
import { apiRequest, invalidResponseError } from './apiClient'

/** Sources per page (the backend accepts 1–100, default 20). */
export const SOURCE_PAGE_SIZE = 20

type Json = Record<string, unknown>

function isObject(value: unknown): value is Json {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function isSourceBase(value: unknown): value is Json {
  return (
    isObject(value) &&
    typeof value.id === 'number' &&
    typeof value.name === 'string' &&
    typeof value.feed_url === 'string' &&
    (value.website_url === null || typeof value.website_url === 'string') &&
    (value.description === null || typeof value.description === 'string') &&
    isObject(value.category) &&
    typeof value.category.name === 'string'
  )
}

function isCatalogSource(value: unknown): value is CatalogSource {
  return isSourceBase(value) && typeof value.is_followed === 'boolean'
}

function isFollowedSource(value: unknown): value is FollowedSource {
  return (
    isSourceBase(value) &&
    typeof value.is_active === 'boolean' &&
    typeof value.followed_at === 'string'
  )
}

function toPage<T>(value: unknown, isItem: (item: unknown) => item is T): Page<T> {
  if (
    !isObject(value) ||
    !Array.isArray(value.items) ||
    !value.items.every(isItem) ||
    typeof value.total !== 'number' ||
    typeof value.limit !== 'number' ||
    typeof value.offset !== 'number'
  ) {
    throw invalidResponseError()
  }
  return { items: value.items, total: value.total, limit: value.limit, offset: value.offset }
}

function pageQuery(offset: number, limit: number): string {
  return new URLSearchParams({ limit: String(limit), offset: String(offset) }).toString()
}

/** One page of the active catalog, ordered by name (`GET /sources`). */
export async function fetchSources(offset = 0, limit = SOURCE_PAGE_SIZE): Promise<Page<CatalogSource>> {
  return toPage(await apiRequest(`/sources?${pageQuery(offset, limit)}`), isCatalogSource)
}

/** One active catalog source (404 SOURCE_NOT_FOUND if unknown or inactive). */
export async function fetchSource(sourceId: number): Promise<CatalogSource> {
  const data = await apiRequest(`/sources/${sourceId}`)
  if (!isCatalogSource(data)) throw invalidResponseError()
  return data
}

/** One page of the user's followed sources, most recently followed first. */
export async function fetchFollowedSources(
  offset = 0,
  limit = SOURCE_PAGE_SIZE,
): Promise<Page<FollowedSource>> {
  return toPage(await apiRequest(`/users/me/sources?${pageQuery(offset, limit)}`), isFollowedSource)
}

/** Follow a source (409 ALREADY_FOLLOWING if already followed). */
export async function followSource(sourceId: number): Promise<FollowedSource> {
  const data = await apiRequest(`/users/me/sources/${sourceId}`, { method: 'POST' })
  if (!isFollowedSource(data)) throw invalidResponseError()
  return data
}

/** Unfollow a source (404 NOT_FOLLOWING if not followed). The source is kept. */
export async function unfollowSource(sourceId: number): Promise<void> {
  await apiRequest<void>(`/users/me/sources/${sourceId}`, { method: 'DELETE' })
}
