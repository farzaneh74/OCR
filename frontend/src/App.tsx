import { BrowserRouter, Navigate, Route, Routes } from 'react-router-dom'
import { Toaster } from '@/components/ui/sonner'
import AppLayout from './components/AppLayout'
import RequireRole from './components/RequireRole'
import LoginPage from './pages/LoginPage'
import ChangePasswordPage from './pages/ChangePasswordPage'
import DashboardPage from './pages/DashboardPage'
import BrowsePage from './pages/BrowsePage'
import FinalReviewPage from './pages/FinalReviewPage'
import DocumentPage from './pages/DocumentPage'
import IngestPage from './pages/IngestPage'
import RejectedPage from './pages/RejectedPage'
import RejectedDetailPage from './pages/RejectedDetailPage'
import UsersPage from './pages/UsersPage'
import ProfilePage from './pages/ProfilePage'
import MyReportsPage from './pages/MyReportsPage'
import ActivityPage from './pages/ActivityPage'
import IssuesPage from './pages/IssuesPage'
import IssueDetailPage from './pages/IssueDetailPage'
import StatusPage from './pages/StatusPage'

export default function App() {
  // Toaster sits outside BrowserRouter so a toast fired just before a redirect
  // survives the navigation instead of unmounting with the route.
  return (
    <>
      <Toaster position="bottom-center" dir="rtl" richColors closeButton />
      {/* Opted in to both v7 behaviours now: neither changes anything this app
          relies on, and without them every page load logs a deprecation warning. */}
      <BrowserRouter future={{ v7_startTransition: true, v7_relativeSplatPath: true }}>
        <Routes>
          {/* No landing page: the system's entry point is the login screen. */}
          <Route path="/" element={<Navigate to="/login" replace />} />
          <Route path="/login" element={<LoginPage />} />
          {/* Outside the panel: an account that owes a password change sees
              nothing of the panel until it is made. */}
          <Route path="/change-password" element={<ChangePasswordPage />} />

          <Route element={<AppLayout />}>
            {/* Reading the archive, your own account, the set-aside/error
                worklist and the roster — every role. A viewer sees exactly
                what a technical expert sees here, read-only: the API still
                refuses any retry, delete, or roster change from anyone below
                admin or above superadmin, whatever this route allows. */}
            <Route path="/dashboard" element={<DashboardPage />} />
            <Route path="/browse" element={<BrowsePage />} />
            <Route path="/final-review" element={<FinalReviewPage />} />
            <Route path="/documents/:uuid" element={<DocumentPage />} />
            <Route path="/my-reports" element={<MyReportsPage />} />
            <Route path="/profile" element={<ProfilePage />} />
            <Route path="/activity" element={<ActivityPage />} />
            <Route path="/issues" element={<IssuesPage />} />
            <Route path="/issues/:uuid" element={<IssueDetailPage />} />
            <Route path="/rejected" element={<RejectedPage />} />
            <Route path="/rejected/:uuid" element={<RejectedDetailPage />} />
            <Route path="/users" element={<UsersPage />} />

            {/* Uploading new sheets — admin and above only; queues unbounded
                GPU pipeline work, so a viewer never reaches it. */}
            <Route element={<RequireRole atLeast="admin" />}>
              <Route path="/ingest" element={<IngestPage />} />
            </Route>

            {/* پایش — the IT expert's. The API says the same with `require_superadmin`. */}
            <Route element={<RequireRole atLeast="superadmin" />}>
              <Route path="/status" element={<StatusPage />} />
            </Route>
          </Route>

          <Route path="*" element={<Navigate to="/login" replace />} />
        </Routes>
      </BrowserRouter>
    </>
  )
}
