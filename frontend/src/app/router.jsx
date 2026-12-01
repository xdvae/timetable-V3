import { lazy, Suspense } from "react";
import { createBrowserRouter } from "react-router";

import { RequireAuth } from "./auth.jsx";
import { AppShell } from "@/components/layout/app-shell.jsx";
import { PageLoading } from "@/components/feedback/data-states.jsx";
import { LoginPage } from "@/pages/Login/LoginPage.jsx";

/**
 * Route-level code splitting: the login screen and app shell ship in the
 * entry chunk; every page is fetched on first visit (and cached after), so
 * first load no longer downloads the whole 1 MB application.
 *
 * A failed chunk fetch right after a deploy (old hashed file gone) reloads
 * once to pick up the new build instead of showing a blank screen.
 */
function lazyPage(loader, name) {
  return lazy(() =>
    loader()
      .then((mod) => {
        try {
          sessionStorage.removeItem("chunk-reload");
        } catch {
          /* storage unavailable */
        }
        return { default: mod[name] };
      })
      .catch((err) => {
        let reloaded;
        try {
          reloaded = sessionStorage.getItem("chunk-reload") === "1";
          if (!reloaded) sessionStorage.setItem("chunk-reload", "1");
        } catch {
          reloaded = true;
        }
        if (!reloaded) {
          window.location.reload();
          return new Promise(() => {});
        }
        throw err;
      })
  );
}

function page(Component) {
  return (
    <Suspense fallback={<PageLoading rows={5} label="Loading…" />}>
      <Component />
    </Suspense>
  );
}

const SignUpPage = lazyPage(() => import("@/pages/Auth/SignUpPage.jsx"), "SignUpPage");
const ForgotPasswordPage = lazyPage(() => import("@/pages/Auth/ForgotPasswordPage.jsx"), "ForgotPasswordPage");
const EmailConfirmedPage = lazyPage(() => import("@/pages/Auth/EmailConfirmedPage.jsx"), "EmailConfirmedPage");
const ResetPasswordPage = lazyPage(() => import("@/pages/Auth/ResetPasswordPage.jsx"), "ResetPasswordPage");
const StaffPage = lazyPage(() => import("@/pages/Staff/StaffPage.jsx"), "StaffPage");
const DashboardPage = lazyPage(() => import("@/pages/Dashboard/DashboardPage.jsx"), "DashboardPage");
const ConfigPage = lazyPage(() => import("@/pages/Config/ConfigPage.jsx"), "ConfigPage");
const RoomsPage = lazyPage(() => import("@/pages/Rooms/RoomsPage.jsx"), "RoomsPage");
const FacultyPage = lazyPage(() => import("@/pages/Faculty/FacultyPage.jsx"), "FacultyPage");
const FacultyAvailabilityPage = lazyPage(() => import("@/pages/Faculty/FacultyPage.jsx"), "FacultyAvailabilityPage");
const FacultyPreferencesPage = lazyPage(() => import("@/pages/Faculty/FacultyPage.jsx"), "FacultyPreferencesPage");
const ProgramsPage = lazyPage(() => import("@/pages/Programs/ProgramsPage.jsx"), "ProgramsPage");
const EnrollmentsPage = lazyPage(() => import("@/pages/Enrollments/EnrollmentsPage.jsx"), "EnrollmentsPage");
const SectionsPage = lazyPage(() => import("@/pages/Enrollments/EnrollmentsPage.jsx"), "SectionsPage");
const SpecializationsPage = lazyPage(() => import("@/pages/Specializations/SpecializationsPage.jsx"), "SpecializationsPage");
const SpecializationDetailPage = lazyPage(() => import("@/pages/Specializations/SpecializationsPage.jsx"), "SpecializationDetailPage");
const SubjectsPage = lazyPage(() => import("@/pages/Subjects/SubjectsPage.jsx"), "SubjectsPage");
const AssignmentsPage = lazyPage(() => import("@/pages/Assignments/AssignmentsPage.jsx"), "AssignmentsPage");
const ImportPage = lazyPage(() => import("@/pages/Import/ImportPage.jsx"), "ImportPage");
const OverviewPage = lazyPage(() => import("@/pages/Overview/OverviewPage.jsx"), "OverviewPage");
const TimetablePage = lazyPage(() => import("@/pages/Timetable/TimetablePage.jsx"), "TimetablePage");
const TimetableViewPage = lazyPage(() => import("@/pages/Timetable/TimetablePage.jsx"), "TimetableViewPage");
const TimetableEditorPage = lazyPage(() => import("@/pages/Timetable/TimetableEditorPage.jsx"), "TimetableEditorPage");
const LockedBlocksPage = lazyPage(() => import("@/pages/LockedBlocks/LockedBlocksPage.jsx"), "LockedBlocksPage");
const FreeFacultyPage = lazyPage(() => import("@/pages/FreeFaculty/FreeFacultyPage.jsx"), "FreeFacultyPage");
const ChangePasswordPage = lazyPage(() => import("@/pages/Account/ChangePasswordPage.jsx"), "ChangePasswordPage");
const NotFoundPage = lazyPage(() => import("@/pages/NotFoundPage.jsx"), "NotFoundPage");

/**
 * Route structure mirroring the existing Flask application.
 * /login is public; everything else sits behind RequireAuth + AppShell.
 */
export const router = createBrowserRouter([
  { path: "/login", element: <LoginPage /> },
  { path: "/signup", element: page(SignUpPage) },
  { path: "/forgot-password", element: page(ForgotPasswordPage) },
  { path: "/reset-password", element: page(ResetPasswordPage) },
  { path: "/auth/confirmed", element: page(EmailConfirmedPage) },
  {
    element: (
      <RequireAuth>
        <AppShell />
      </RequireAuth>
    ),
    children: [
      { index: true, element: page(DashboardPage) },
      { path: "config", element: page(ConfigPage) },
      { path: "rooms", element: page(RoomsPage) },
      { path: "faculty", element: page(FacultyPage) },
      { path: "faculty/:fid/availability", element: page(FacultyAvailabilityPage) },
      { path: "faculty/:fid/preferences", element: page(FacultyPreferencesPage) },
      { path: "programs", element: page(ProgramsPage) },
      { path: "enrollments", element: page(EnrollmentsPage) },
      { path: "enrollments/:eid/sections", element: page(SectionsPage) },
      { path: "enrollments/:eid/specializations", element: page(SpecializationsPage) },
      { path: "enrollments/:eid/specializations/:sid", element: page(SpecializationDetailPage) },
      { path: "subjects", element: page(SubjectsPage) },
      { path: "assignments", element: page(AssignmentsPage) },
      { path: "import", element: page(ImportPage) },
      { path: "overview", element: page(OverviewPage) },
      { path: "timetable", element: page(TimetablePage) },
      { path: "timetable/editor", element: page(TimetableEditorPage) },
      { path: "timetable/free", element: page(FreeFacultyPage) },
      { path: "timetable/locked-blocks", element: page(LockedBlocksPage) },
      { path: "timetable/:view/:id", element: page(TimetableViewPage) },
      { path: "account/change-password", element: page(ChangePasswordPage) },
      { path: "staff", element: page(StaffPage) },
      { path: "*", element: page(NotFoundPage) },
    ],
  },
]);
