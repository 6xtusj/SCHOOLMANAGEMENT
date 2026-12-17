import { useCallback, useEffect, useState } from 'react';
import { useParams } from 'react-router-dom';
import { base44 } from '@/api/base44Client';
import AppShell from '@/components/AppShell';
import PageHeader from '@/components/PageHeader';
import EmptyState from '@/components/EmptyState';
import PortalSection, { SECTIONS } from '@/components/portal/PortalSection';
import { useAuth } from '@/lib/AuthContext';
import { items } from '@/lib/school';
import { getCachedLearnerData, hasFreshLearnerData, loadLearnerData } from '@/lib/portalData';
import { GraduationCap, Loader2 } from 'lucide-react';

export default function StudentPortal() {
  const { user, isLoadingAuth: loading } = useAuth();
  const { section = 'overview' } = useParams();
  const [student, setStudent] = useState(null);
  const [data, setData] = useState(null);
  const [busy, setBusy] = useState(true);
  const [loadingData, setLoadingData] = useState(false);
  const [refreshingData, setRefreshingData] = useState(false);
  const [identityError, setIdentityError] = useState('');
  const [dataError, setDataError] = useState('');
  const [lookupAttempt, setLookupAttempt] = useState(0);

  const reload = useCallback(async () => {
    if (!student) return;
    setRefreshingData(true);
    setDataError('');
    try {
      const learnerData = await loadLearnerData(student, section, user, { force: true });
      setData({ studentId: student.id, section, payload: learnerData });
    } catch (error) {
      setDataError(error.message || 'Could not refresh your information.');
      throw error;
    } finally {
      setRefreshingData(false);
    }
  }, [student, section, user]);

  useEffect(() => {
    if (!user?.email) return;
    let cancelled = false;
    setBusy(true);
    setIdentityError('');
    (async () => {
      try {
        // Backend row-level access returns only records linked to this student account.
        const own = items(await base44.entities.Student.list({ limit: 500 }));
        const me = own.find((record) => [record.user_email, record.student_email].some((email) => String(email || '').trim().toLowerCase() === user.email.trim().toLowerCase()));
        if (!cancelled) setStudent(me || null);
      } catch (error) {
        if (!cancelled) setIdentityError(error.message || 'Could not load your student record.');
      } finally {
        if (!cancelled) setBusy(false);
      }
    })();
    return () => { cancelled = true; };
  }, [user?.email, lookupAttempt]);

  useEffect(() => {
    if (!student) return;
    let cancelled = false;
    const cachedData = getCachedLearnerData(student, section, user);
    setData(cachedData ? { studentId: student.id, section, payload: cachedData } : null);
    setLoadingData(!cachedData);
    setRefreshingData(Boolean(cachedData && !hasFreshLearnerData(student, section, user)));
    setDataError('');
    loadLearnerData(student, section, user)
      .then((learnerData) => {
        if (!cancelled) setData({ studentId: student.id, section, payload: learnerData });
      })
      .catch((error) => {
        if (!cancelled) setDataError(error.message || 'Could not load your information.');
      })
      .finally(() => {
        if (!cancelled) {
          setLoadingData(false);
          setRefreshingData(false);
        }
      });
    return () => { cancelled = true; };
  }, [student?.id, section, user]);

  const title = SECTIONS[section] || 'My portal';
  const visibleData = data?.studentId === student?.id && data?.section === section ? data.payload : null;
  const studentForPortal = student && {
    ...student,
    boarding_status: visibleData?.settings?.boarding_mode === 'boarding_only' ? 'boarder' : (student.boarding_status || 'day'),
  };

  return (
    <AppShell role="student" boardingEnabled={Boolean(studentForPortal && visibleData?.settings?.boarding_mode !== 'day_only' && (visibleData?.settings?.boarding_mode === 'boarding_only' || studentForPortal.boarding_status === 'boarder'))}>
      <PageHeader
        title={section === 'overview' ? `Welcome${user?.full_name ? `, ${user.full_name.split(' ')[0]}` : studentForPortal?.full_name ? `, ${studentForPortal.full_name.split(' ')[0]}` : ''}` : title}
        description={studentForPortal ? `${studentForPortal.admission_no || ''} · ${studentForPortal.class_arm_name || studentForPortal.level}` : 'Your academic record, timetable, results and fees.'}
      />
      {loading || busy ? (
        <div className="flex items-center gap-2 py-10 text-sm text-muted-foreground"><Loader2 className="h-4 w-4 animate-spin" /> Loading your portal…</div>
      ) : identityError ? (
        <div className="surface max-w-xl p-5" role="alert">
          <p className="text-sm font-semibold">Could not load your student record</p>
          <p className="mt-1 text-sm text-muted-foreground">{identityError}</p>
          <button className="mt-3 text-sm font-medium text-primary underline" onClick={() => setLookupAttempt((attempt) => attempt + 1)}>Try again</button>
        </div>
      ) : !studentForPortal ? (
        <EmptyState
          icon={GraduationCap}
          title="No student record linked to this account"
          description={`The school office needs to link your record to ${user?.email}. Once they do, your results, timetable and fees appear here.`}
        />
      ) : loadingData || !visibleData ? (
        dataError ? (
          <div className="surface max-w-xl p-5" role="alert">
            <p className="text-sm font-semibold">Could not load this section</p>
            <p className="mt-1 text-sm text-muted-foreground">{dataError}</p>
            <button className="mt-3 text-sm font-medium text-primary underline" onClick={reload}>Try again</button>
          </div>
        ) : (
          <div className="flex items-center gap-2 py-10 text-sm text-muted-foreground"><Loader2 className="h-4 w-4 animate-spin" /> Loading {title.toLowerCase()}…</div>
        )
      ) : (
        <>
          {refreshingData && <p className="mb-3 text-xs text-muted-foreground" role="status">Refreshing your information…</p>}
          {dataError && <p className="mb-3 text-sm text-destructive" role="alert">{dataError}</p>}
          <PortalSection section={section} ctx={{ ...visibleData, student: studentForPortal, user, isLearner: true, reload }} />
        </>
      )}
    </AppShell>
  );
}