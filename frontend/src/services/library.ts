// The user's personal library: bookmarks and reading history. Removing a
// bookmark never deletes the article, and history is a record of opens (opening
// an article does not mark it read).

import type { Article, BookmarkCreated, BookmarkedArticle, HistoryArticle, Page } from '../types/api'
import { apiRequest, invalidResponseError } from './apiClient'
import { isArticle } from './articles'

/** Articles per library page (the backend accepts 1–100, default 20). */
export const LIBRARY_PAGE_SIZE = 20

type Json = Record<string, unknown>

function isObject(value: unknown): value is Json {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function hasStrings<K extends string>(value: Article, keys: K[]): value is Article & Record<K, string> {
  const record = value as unknown as Json
  return keys.every((key) => typeof record[key] === 'string')
}

function toPage<T extends Article>(value: unknown, isItem: (item: Article) => item is T): Page<T> {
  if (
    !isObject(value) ||
    !Array.isArray(value.items) ||
    !value.items.every((item) => isArticle(item) && isItem(item)) ||
    typeof value.total !== 'number' ||
    typeof value.limit !== 'number' ||
    typeof value.offset !== 'number'
  ) {
    throw invalidResponseError()
  }
  return { items: value.items as T[], total: value.total, limit: value.limit, offset: value.offset }
}

function pageQuery(offset: number, limit: number): string {
  return new URLSearchParams({ limit: String(limit), offset: String(offset) }).toString()
}

const isBookmarked = (item: Article): item is BookmarkedArticle => hasStrings(item, ['bookmarked_at'])
const isHistoryItem = (item: Article): item is HistoryArticle =>
  hasStrings(item, ['first_opened_at', 'last_opened_at'])

/** One page of the user's bookmarks, most recently bookmarked first. */
export async function fetchBookmarks(
  offset = 0,
  limit = LIBRARY_PAGE_SIZE,
): Promise<Page<BookmarkedArticle>> {
  return toPage(await apiRequest(`/users/me/bookmarks?${pageQuery(offset, limit)}`), isBookmarked)
}

/** Bookmark an article (409 ALREADY_BOOKMARKED if it already is). */
export async function addBookmark(articleId: number): Promise<BookmarkCreated> {
  const data = await apiRequest(`/articles/${articleId}/bookmark`, { method: 'POST' })
  if (!isObject(data) || data.article_id !== articleId || typeof data.bookmarked_at !== 'string') {
    throw invalidResponseError()
  }
  return data as unknown as BookmarkCreated
}

/** Remove a bookmark (404 NOT_BOOKMARKED if there is none). The article is kept. */
export async function removeBookmark(articleId: number): Promise<void> {
  await apiRequest<void>(`/articles/${articleId}/bookmark`, { method: 'DELETE' })
}

/** One page of the articles the user has opened, most recently opened first. */
export async function fetchHistory(offset = 0, limit = LIBRARY_PAGE_SIZE): Promise<Page<HistoryArticle>> {
  return toPage(await apiRequest(`/users/me/history?${pageQuery(offset, limit)}`), isHistoryItem)
}
