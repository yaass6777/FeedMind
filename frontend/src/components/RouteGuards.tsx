import { Navigate, Outlet, useLocation } from 'react-router'

import { useAuth } from '../hooks/useAuth'
import { AuthInitErrorScreen, AuthLoadingScreen } from './AuthStatusScreen'

/** Router state carrying where the user was going before being sent to log in. */
export interface RedirectState {
  from?: string
}

/** The in-app path to return to after login; only same-app paths are accepted. */
export function redirectTarget(state: unknown): string {
  if (typeof state === 'object' && state !== null) {
    const from = (state as RedirectState).from
    if (typeof from === 'string' && from.startsWith('/') && !from.startsWith('//')) {
      return from
    }
  }
  return '/'
}

/** Renders child routes only for an authenticated user; others go to /login. */
export function ProtectedRoute() {
  const { status } = useAuth()
  const location = useLocation()

  if (status === 'initializing') return <AuthLoadingScreen />
  if (status === 'error') return <AuthInitErrorScreen />
  if (status === 'unauthenticated') {
    const state: RedirectState = { from: location.pathname + location.search + location.hash }
    return <Navigate to="/login" replace state={state} />
  }
  return <Outlet />
}

/** Login and registration: an authenticated user is sent on into the app. */
export function PublicOnlyRoute() {
  const { status } = useAuth()
  const location = useLocation()

  if (status === 'initializing') return <AuthLoadingScreen />
  if (status === 'error') return <AuthInitErrorScreen />
  if (status === 'authenticated') {
    return <Navigate to={redirectTarget(location.state)} replace />
  }
  return <Outlet />
}
