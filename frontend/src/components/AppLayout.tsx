import { NavLink, Outlet } from 'react-router'

import { useAuth } from '../hooks/useAuth'

const navLinkClass = ({ isActive }: { isActive: boolean }) =>
  `rounded-md px-3 py-1.5 text-sm font-medium focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-indigo-600 ${
    isActive ? 'bg-indigo-50 text-indigo-700' : 'text-slate-600 hover:bg-slate-100 hover:text-slate-900'
  }`

/** Shell for signed-in pages: header with navigation, the user and logout. */
export function AppLayout() {
  const { user, logout } = useAuth()

  return (
    <div className="min-h-screen bg-slate-50">
      <header className="sticky top-0 z-10 border-b border-slate-200 bg-white/95 backdrop-blur">
        <div className="mx-auto flex max-w-4xl flex-wrap items-center gap-x-4 gap-y-2 px-4 py-3">
          <span className="text-lg font-semibold text-indigo-700">FeedMind</span>
          {/* Its own row below the brand and Log out; the links wrap on narrow screens. */}
          <nav aria-label="Main" className="order-last -mx-3 flex w-full flex-wrap items-center gap-1">
            <NavLink to="/" end className={navLinkClass}>
              Feed
            </NavLink>
            <NavLink to="/sources" className={navLinkClass}>
              Explore
            </NavLink>
            <NavLink to="/following" className={navLinkClass}>
              Following
            </NavLink>
            <NavLink to="/bookmarks" className={navLinkClass}>
              Bookmarks
            </NavLink>
            <NavLink to="/history" className={navLinkClass}>
              History
            </NavLink>
            <NavLink to="/preferences" className={navLinkClass}>
              Preferences
            </NavLink>
          </nav>
          <div className="ml-auto flex min-w-0 items-center gap-3">
            {user ? (
              <span className="hidden min-w-0 text-right sm:block">
                <span className="block truncate text-sm font-medium text-slate-900">{user.name}</span>
                <span className="block truncate text-xs text-slate-500">{user.email}</span>
              </span>
            ) : null}
            <button
              type="button"
              onClick={logout}
              className="shrink-0 rounded-md border border-slate-300 bg-white px-3 py-1.5 text-sm font-medium text-slate-700 hover:bg-slate-50 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-indigo-600"
            >
              Log out
            </button>
          </div>
        </div>
      </header>

      <main className="mx-auto max-w-4xl px-4 py-6 sm:py-8">
        <Outlet />
      </main>
    </div>
  )
}
