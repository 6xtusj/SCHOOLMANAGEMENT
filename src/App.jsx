import { lazy, Suspense } from 'react';
import { Toaster } from "@/components/ui/toaster"
import { QueryClientProvider } from '@tanstack/react-query'
import { queryClientInstance } from '@/lib/query-client'
import { BrowserRouter as Router, Navigate, Route, Routes } from 'react-router-dom';
import PageNotFound from './lib/PageNotFound';
import { AuthProvider, useAuth } from '@/lib/AuthContext';
import UserNotRegisteredError from '@/components/UserNotRegisteredError';
import ScrollToTop from './components/ScrollToTop';
import ProtectedRoute from '@/components/ProtectedRoute';
const Login = lazy(() => import('@/pages/Login'));
const Register = lazy(() => import('@/pages/Register'));
const ForgotPassword = lazy(() => import('@/pages/ForgotPassword'));
const ResetPassword = lazy(() => import('@/pages/ResetPassword'));
const RoleRedirect = lazy(() => import('@/pages/RoleRedirect'));
const AccountNotifications = lazy(() => import('@/pages/AccountNotifications'));
const AdminDashboard = lazy(() => import('@/pages/AdminDashboard'));
const AdminStudents = lazy(() => import('@/pages/AdminStudents'));
const AdminStaff = lazy(() => import('@/pages/AdminStaff'));
const AdminAcademics = lazy(() => import('@/pages/AdminAcademics'));
const AdminResults = lazy(() => import('@/pages/AdminResults'));
const AdminAttendance = lazy(() => import('@/pages/AdminAttendance'));
const AdminStaffAttendance = lazy(() => import('@/pages/AdminStaffAttendance'));
const AdminFinance = lazy(() => import('@/pages/AdminFinance'));
const AdminTimetable = lazy(() => import('@/pages/AdminTimetable'));
const AdminResources = lazy(() => import('@/pages/AdminResources'));
const AdminSettings = lazy(() => import('@/pages/AdminSettings'));
const AdminWorkflowDesk = lazy(() => import('@/pages/AdminWorkflowDesk'));
const AdminApprovals = lazy(() => import('@/pages/AdminApprovals'));
const AdminHandoverPage = lazy(() => import('@/pages/AdminHandoverPage'));
const TeacherDashboard = lazy(() => import('@/pages/TeacherDashboard'));
const TeacherResults = lazy(() => import('@/pages/TeacherResults'));
const TeacherAttendance = lazy(() => import('@/pages/TeacherAttendance'));
const TeacherTimetable = lazy(() => import('@/pages/TeacherTimetable'));
const StudentPortal = lazy(() => import('@/pages/StudentPortal'));
const ParentPortal = lazy(() => import('@/pages/ParentPortal'));
const LibraryPortal = lazy(() => import('@/pages/LibraryPortal'));
const BursaryPortal = lazy(() => import('@/pages/BursaryPortal'));
const AdminAccounts = lazy(() => import('@/pages/AdminAccounts'));
const AccountSuspended = lazy(() => import('@/pages/AccountSuspended'));
const TeacherWorkspace = lazy(() => import('@/pages/TeacherWorkspace'));
const PrincipalPortal = lazy(() => import('@/pages/PrincipalPortal'));
const AdminRequests = lazy(() => import('@/pages/AdminRequests'));
const AccountProfile = lazy(() => import('@/pages/AccountProfile'));
const StudentRecordProfile = lazy(() => import('@/pages/StudentRecordProfile'));
const PublicHome = lazy(() => import('@/pages/PublicHome'));
const AdmissionPortal = lazy(() => import('@/pages/AdmissionPortal'));
const AdmissionPrint = lazy(() => import('@/pages/AdmissionPrint'));
const AdminAdmissions = lazy(() => import('@/pages/AdminAdmissions'));
const PrincipalReceiptApprovals = lazy(() => import('@/pages/PrincipalReceiptApprovals'));
const AdminBoarding = lazy(() => import('@/pages/AdminBoarding'));
const BoardingPortal = lazy(() => import('@/pages/BoardingPortal'));
const NursePortal = lazy(() => import('@/pages/NursePortal'));
const AdminExternalExams = lazy(() => import('@/pages/AdminExternalExams'));
const TutoringPage = lazy(() => import('@/pages/TutoringPage'));

const AuthenticatedApp = () => {
  const { isLoadingAuth, isLoadingPublicSettings, authError, navigateToLogin } = useAuth();

  // Show loading spinner while checking app public settings or auth
  if (isLoadingPublicSettings || isLoadingAuth) {
    return (
      <div className="fixed inset-0 flex items-center justify-center">
        <div className="w-8 h-8 border-4 border-slate-200 border-t-slate-800 rounded-full animate-spin"></div>
      </div>
    );
  }

  // Handle authentication errors
  if (authError) {
    if (authError.type === 'user_not_registered') {
      return <UserNotRegisteredError />;
    } else if (authError.type === 'auth_required') {
      // Redirect to login automatically
      navigateToLogin();
      return null;
    }
  }

  // Render the main app
  return (
    <Suspense fallback={<div className="fixed inset-0 flex items-center justify-center"><div className="h-8 w-8 animate-spin rounded-full border-4 border-border border-t-primary" /></div>}>
    <Routes>
      {/* Add your page Route elements here */}
      <Route path="/" element={<PublicHome />} />
      <Route path="/login" element={<Login />} />
      <Route path="/register" element={<Register />} />
      <Route path="/forgot-password" element={<ForgotPassword />} />
      <Route path="/reset-password" element={<ResetPassword />} />
      <Route path="/admissions" element={<AdmissionPortal />} />
      <Route path="/admissions/print" element={<AdmissionPrint />} />
      <Route path="/account-suspended" element={<AccountSuspended />} />
      <Route element={<ProtectedRoute unauthenticatedElement={<Navigate to="/login" replace />} />}>
        <Route path="/workspace" element={<RoleRedirect />} />
        <Route path="/admin" element={<AdminDashboard />} />
        <Route path="/admin/admissions" element={<AdminAdmissions />} />
        <Route path="/admin/external-exams" element={<AdminExternalExams />} />
        <Route path="/admin/requests" element={<AdminRequests />} />
        <Route path="/account/profile" element={<AccountProfile />} />
        <Route path="/account/notifications" element={<AccountNotifications />} />
        <Route path="/principal/tutoring" element={<TutoringPage role="principal" />} />
        <Route path="/principal/:section?" element={<PrincipalPortal />} />
        <Route path="/principal/receipt-approvals" element={<PrincipalReceiptApprovals />} />
        <Route path="/school-students/:id" element={<StudentRecordProfile />} />
        <Route path="/admin/students" element={<AdminStudents />} />
        <Route path="/admin/staff" element={<AdminStaff />} />
        <Route path="/admin/accounts" element={<AdminAccounts />} />
        <Route path="/admin/academics" element={<AdminAcademics />} />
        <Route path="/admin/results" element={<AdminResults />} />
        <Route path="/admin/attendance" element={<AdminAttendance />} />
        <Route path="/admin/staff-attendance" element={<AdminStaffAttendance />} />
        <Route path="/admin/finance" element={<AdminFinance />} />
        <Route path="/admin/boarding" element={<AdminBoarding />} />
        <Route path="/admin/timetable" element={<AdminTimetable />} />
        <Route path="/admin/resources" element={<AdminResources />} />
        <Route path="/admin/settings" element={<AdminSettings />} />
        <Route path="/admin/workflows" element={<AdminWorkflowDesk />} />
        <Route path="/admin/approvals" element={<AdminApprovals />} />
        <Route path="/admin/handover" element={<AdminHandoverPage />} />
        <Route path="/admin/tutoring" element={<TutoringPage role="admin" />} />
        <Route path="/teacher" element={<TeacherDashboard />} />
        <Route path="/teacher/:section" element={<TeacherWorkspace />} />
        <Route path="/teacher/results" element={<TeacherResults />} />
        <Route path="/teacher/attendance" element={<TeacherAttendance />} />
        <Route path="/teacher/timetable" element={<TeacherTimetable />} />
        <Route path="/student/:section?" element={<StudentPortal />} />
        <Route path="/parent/:section?" element={<ParentPortal />} />
        <Route path="/library/:tab?" element={<LibraryPortal />} />
        <Route path="/bursary/tutoring" element={<TutoringPage role="bursar" />} />
        <Route path="/bursary/:tab?" element={<BursaryPortal />} />
        <Route path="/boarding/:tab?" element={<BoardingPortal />} />
        <Route path="/nurse" element={<NursePortal />} />
      </Route>
      <Route path="*" element={<PageNotFound />} />
    </Routes>
    </Suspense>
  );
};


function App() {

  return (
    <AuthProvider>
      <QueryClientProvider client={queryClientInstance}>
        <Router>
          <ScrollToTop />
          <AuthenticatedApp />
        </Router>
        <Toaster />
      </QueryClientProvider>
    </AuthProvider>
  )
}

export default App