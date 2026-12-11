// Category preferences: a binary selection (a category is selected or not).
// The recommendation backend reads them; the frontend only stores the choice.

import type { CategorySummary } from '../types/api'
import { apiRequest, invalidResponseError } from './apiClient'

function toCategories(data: unknown): CategorySummary[] {
  if (
    typeof data !== 'object' ||
    data === null ||
    !Array.isArray((data as { categories?: unknown }).categories)
  ) {
    throw invalidResponseError()
  }
  const categories = (data as { categories: unknown[] }).categories
  if (
    !categories.every(
      (item) =>
        typeof item === 'object' &&
        item !== null &&
        typeof (item as { id?: unknown }).id === 'number' &&
        typeof (item as { name?: unknown }).name === 'string',
    )
  ) {
    throw invalidResponseError()
  }
  return categories as CategorySummary[]
}

/** The categories the user has selected (possibly none). */
export async function fetchPreferences(): Promise<CategorySummary[]> {
  return toCategories(await apiRequest('/users/me/preferences'))
}

/**
 * Replace the whole selection with `categoryIds` (an empty list clears it).
 * Resolves to the selection the backend saved. 422 UNKNOWN_CATEGORY if an id
 * does not exist.
 */
export async function replacePreferences(categoryIds: number[]): Promise<CategorySummary[]> {
  return toCategories(
    await apiRequest('/users/me/preferences', { method: 'PUT', body: { category_ids: categoryIds } }),
  )
}
