import { Navigate, Route, Routes } from 'react-router'

import { AppLayout } from './components/AppLayout'
import { ProtectedRoute, PublicOnlyRoute } from './components/RouteGuards'
import BookmarksPage from './pages/BookmarksPage'
import ExploreSourcesPage from './pages/ExploreSourcesPage'
import FeedPage from './pages/FeedPage'
import FollowingPage from './pages/FollowingPage'
import HistoryPage from './pages/HistoryPage'
import LoginPage from './pages/LoginPage'
import PreferencesPage from './pages/PreferencesPage'
import RegisterPage from './pages/RegisterPage'
import SourceDetailsPage from './pages/SourceDetailsPage'

/** Application routes. The router and AuthProvider are supplied by main.tsx (or tests). */
function App() {
  return (
    <Routes>
      <Route element={<PublicOnlyRoute />}>
        <Route path="/login" element={<LoginPage />} />
        <Route path="/register" element={<RegisterPage />} />
      </Route>
      <Route element={<ProtectedRoute />}>
        <Route element={<AppLayout />}>
          <Route path="/" element={<FeedPage />} />
          <Route path="/sources" element={<ExploreSourcesPage />} />
          <Route path="/sources/:sourceId" element={<SourceDetailsPage />} />
          <Route path="/following" element={<FollowingPage />} />
          <Route path="/bookmarks" element={<BookmarksPage />} />
          <Route path="/history" element={<HistoryPage />} />
          <Route path="/preferences" element={<PreferencesPage />} />
        </Route>
      </Route>
      <Route path="*" element={<Navigate to="/" replace />} />
    </Routes>
  )
}

export default App
