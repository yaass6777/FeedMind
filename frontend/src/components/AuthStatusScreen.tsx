import { useAuth } from '../hooks/useAuth'
import { describeError } from '../utils/errorMessages'

/** Full-page placeholder while the stored session is being checked. */
export function AuthLoadingScreen() {
  return (
    <main className="flex min-h-screen items-center justify-center bg-slate-50 px-4">
      <p role="status" className="text-sm text-slate-600">
        Checking your session…
      </p>
    </main>
  )
}

/** The stored session could not be checked (server unreachable or failing). */
export function AuthInitErrorScreen() {
  const { initError, retryInitialization, logout } = useAuth()

  return (
    <main className="flex min-h-screen items-center justify-center bg-slate-50 px-4">
      <div className="w-full max-w-md rounded-lg border border-slate-200 bg-white p-6 shadow-sm">
        <h1 className="text-lg font-semibold text-slate-900">We couldn’t restore your session</h1>
        <p role="alert" className="mt-2 text-sm text-slate-700">
          {describeError(initError)}
        </p>
        <div className="mt-6 flex flex-col gap-3 sm:flex-row">
          <button
            type="button"
            onClick={retryInitialization}
            className="rounded-md bg-indigo-600 px-4 py-2 text-sm font-medium text-white hover:bg-indigo-700 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-indigo-600"
          >
            Try again
          </button>
          <button
            type="button"
            onClick={logout}
            className="rounded-md border border-slate-300 bg-white px-4 py-2 text-sm font-medium text-slate-700 hover:bg-slate-50 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-indigo-600"
          >
            Sign out
          </button>
        </div>
      </div>
    </main>
  )
}
