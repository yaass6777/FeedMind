import { fireEvent, screen, waitFor } from '@testing-library/react'
import { describe, expect, it } from 'vitest'

import {
  USER,
  deferred,
  errorResponse,
  jsonResponse,
  mockApi,
  renderApp,
  storeSession,
} from '../test/helpers'
import type { Category } from '../types/api'

type Routes = Parameters<typeof mockApi>[0]

const CATALOG: Category[] = [
  { id: 1, name: 'Technology', slug: 'technology', description: 'Gadgets and software.' },
  { id: 3, name: 'Finance', slug: 'finance', description: null },
  { id: 8, name: 'Sports', slug: 'sports', description: 'Matches and results.' },
]

function selection(ids: number[]) {
  return jsonResponse(200, {
    data: {
      categories: CATALOG.filter((c) => ids.includes(c.id)).map(({ id, name, slug }) => ({ id, name, slug })),
    },
  })
}

/** Echo the saved selection, as the backend does. */
const echoSave = ({ body }: { body: unknown }) => selection((body as { category_ids: number[] }).category_ids)

function renderPreferences(routes: Routes) {
  storeSession()
  const api = mockApi({
    'GET /users/me': () => jsonResponse(200, { data: USER }),
    'GET /categories': () => jsonResponse(200, { data: CATALOG }),
    ...routes,
  })
  renderApp('/preferences')
  return api
}

const box = (name: string) => screen.getByRole('checkbox', { name: new RegExp(`^${name}`) })
const saveButton = () => screen.getByRole('button', { name: /Save changes|Saving…/ })
const putBodies = (requests: { method: string; body: unknown }[]) =>
  requests.filter((r) => r.method === 'PUT').map((r) => r.body)

describe('PreferencesPage', () => {
  it('loads every category and shows the saved selection', async () => {
    const pending = deferred<Response>()
    renderPreferences({ 'GET /users/me/preferences': () => pending.promise })

    expect(await screen.findByText('Loading your preferences…')).toBeInTheDocument()
    pending.resolve(selection([3]))

    expect(await screen.findByRole('checkbox', { name: /^Technology/ })).not.toBeChecked()
    expect(box('Finance')).toBeChecked()
    expect(box('Sports')).not.toBeChecked()
    expect(screen.getByText('Gadgets and software.')).toBeInTheDocument()
    expect(screen.getByText('(1 of 3 selected)')).toBeInTheDocument()
    expect(saveButton()).toBeDisabled() // nothing changed yet
  })

  it('selects and deselects, then saves the complete selection', async () => {
    const { requests } = renderPreferences({
      'GET /users/me/preferences': () => selection([3]),
      'PUT /users/me/preferences': echoSave,
    })
    await screen.findByRole('checkbox', { name: /^Technology/ })

    fireEvent.click(box('Sports'))
    fireEvent.click(box('Technology'))
    fireEvent.click(box('Finance'))
    expect(screen.getByText('You have unsaved changes.')).toBeInTheDocument()
    fireEvent.click(saveButton())

    expect(await screen.findByRole('status')).toHaveTextContent('Preferences saved.')
    expect(putBodies(requests)).toEqual([{ category_ids: [1, 8] }])
    expect(box('Technology')).toBeChecked()
    expect(box('Finance')).not.toBeChecked()
    expect(box('Sports')).toBeChecked()
    expect(saveButton()).toBeDisabled()
  })

  it('saves an empty selection', async () => {
    const { requests } = renderPreferences({
      'GET /users/me/preferences': () => selection([1, 8]),
      'PUT /users/me/preferences': echoSave,
    })
    await screen.findByRole('checkbox', { name: /^Technology/ })

    fireEvent.click(screen.getByRole('button', { name: 'Clear all' }))
    expect(screen.getByText('(0 of 3 selected)')).toBeInTheDocument()
    fireEvent.click(saveButton())

    expect(await screen.findByRole('status')).toHaveTextContent('Preferences saved.')
    expect(putBodies(requests)).toEqual([{ category_ids: [] }])
    expect(screen.getAllByRole('checkbox').every((el) => !(el as HTMLInputElement).checked)).toBe(true)
  })

  it('sends one save at a time and locks the form while saving', async () => {
    const save = deferred<Response>()
    const { requests } = renderPreferences({
      'GET /users/me/preferences': () => selection([]),
      'PUT /users/me/preferences': () => save.promise,
    })
    await screen.findByRole('checkbox', { name: /^Technology/ })

    fireEvent.click(box('Technology'))
    fireEvent.click(saveButton())
    fireEvent.submit(saveButton().closest('form')!)

    expect(screen.getByRole('button', { name: 'Saving…' })).toBeDisabled()
    expect(box('Technology')).toBeDisabled()

    save.resolve(selection([1]))
    expect(await screen.findByRole('status')).toHaveTextContent('Preferences saved.')
    expect(putBodies(requests)).toHaveLength(1)
  })

  it('keeps the saved selection when a save fails, and the edits for a retry', async () => {
    let fail = true
    const { requests } = renderPreferences({
      'GET /users/me/preferences': () => selection([3]),
      'PUT /users/me/preferences': (request) =>
        fail ? errorResponse(500, 'INTERNAL_SERVER_ERROR') : echoSave(request),
    })
    await screen.findByRole('checkbox', { name: /^Technology/ })

    fireEvent.click(box('Technology'))
    fireEvent.click(saveButton())

    expect(await screen.findByRole('alert')).toHaveTextContent('Your changes were not saved.')
    expect(box('Technology')).toBeChecked()
    expect(screen.getByText('You have unsaved changes.')).toBeInTheDocument()

    // Discarding returns to the selection that is still saved on the backend.
    fireEvent.click(screen.getByRole('button', { name: 'Discard changes' }))
    expect(box('Technology')).not.toBeChecked()
    expect(box('Finance')).toBeChecked()

    fireEvent.click(box('Sports'))
    fail = false
    fireEvent.click(saveButton())
    expect(await screen.findByRole('status')).toHaveTextContent('Preferences saved.')
    expect(putBodies(requests)).toEqual([{ category_ids: [1, 3] }, { category_ids: [3, 8] }])
  })

  it('explains an unknown category', async () => {
    renderPreferences({
      'GET /users/me/preferences': () => selection([]),
      'PUT /users/me/preferences': () => errorResponse(422, 'UNKNOWN_CATEGORY'),
    })
    await screen.findByRole('checkbox', { name: /^Technology/ })

    fireEvent.click(box('Technology'))
    fireEvent.click(saveButton())

    expect(await screen.findByRole('alert')).toHaveTextContent('Some of the selected categories no longer exist.')
  })

  it.each([
    ['preferences', 'GET /users/me/preferences'],
    ['categories', 'GET /categories'],
  ])('shows an error with a working retry when the %s fail to load', async (_label, failingRoute) => {
    let fail = true
    const routes: Routes = { 'GET /users/me/preferences': () => selection([1]) }
    const ok = failingRoute === 'GET /categories' ? () => jsonResponse(200, { data: CATALOG }) : routes[failingRoute]
    routes[failingRoute] = (request) => (fail ? errorResponse(503, 'SERVICE_UNAVAILABLE') : ok(request))
    renderPreferences(routes)

    expect(await screen.findByRole('alert')).toHaveTextContent('Your preferences could not be loaded.')
    fail = false
    fireEvent.click(screen.getByRole('button', { name: 'Try again' }))

    await waitFor(() => expect(box('Technology')).toBeChecked())
  })
})
