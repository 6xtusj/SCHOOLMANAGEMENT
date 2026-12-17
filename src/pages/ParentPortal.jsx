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
import { cn } from '@/lib/utils';
import { Check, Loader2, Users } from 'lucide-react';
import ParentSchoolContacts from '@/components/portal/ParentSchoolContacts';

export default function ParentPortal() {
  const { user, isLoadingAuth: loading } = useAuth();
  const { section = 'overview' } = useParams();
  const [children, setChildren] = useState([]);
  const [activeId, setActiveId] = useState('');
  const [data, setData] = useState(null);
  const [loadingChild, setLoadingChild] = useState(false);
  const [refreshingChild, setRefreshingChild] = useState(false);
  const [ready, setReady] = useState(false);
  const [accessError, setAccessError] = useState('');
  const [dataError, setDataError] = useState('');

  useEffect(() => {
    if (!user?.email) return;
    let cancelled = false;
    (async () => {
      setReady(false);
      setAccessError('');
      try {
        if (user.role !== 'parent') {
          if (!(user.available_portal_roles || []).includes('parent')) {
            throw new Error('Parent portal access has not been enabled for this account.');
          }
          await base44.auth.switchPortalRole('parent');
          window.location.assign(window.location.pathname);
          return;
        }
        const linkedRows = await base44.parent.children();
        if (cancelled) return;
        const list = [...new Map(items(linkedRows).map((student) => [student.id, student])).values()];
        setChildren(list);
        setActiveId(list[0]?.id || '');
      } catch (error) {
        if (!cancelled) setAccessError(error.message || 'Could not load linked children.');
      } finally {
        if (!cancelled) setReady(true);
      }
    })();
    return () => { cancelled = true; };
  }, [user]);

  const active = children.find((c) => c.id === activeId);

  useEffect(() => {
    if (!active) return;
    let cancelled = false;
    const cachedData = getCachedLearnerData(active, section, user);
    setData(cachedData ? { studentId: active.id, section, payload: cachedData } : null);
    setLoadingChild(!cachedData);
    setRefreshingChild(Boolean(cachedData && !hasFreshLearnerData(active, section, user)));
    setDataError('');
    loadLearnerData(active, section, user)
      .then((learnerData) => {
        if (!cancelled) setData({ studentId: active.id, section, payload: learnerData });
      })
      .catch((error) => {
        if (!cancelled) setDataError(error.message || 'Could not load this child’s information.');
      })
      .finally(() => {
        if (!cancelled) {
          setLoadingChild(false);
          setRefreshingChild(false);
        }
      });
    return () => { cancelled = true; };
  }, [active?.id, section, user]);

  const reload = useCallback(async () => {
    if (!active) return;
    setRefreshingChild(true);
    setDataError('');
    try {
      const learnerData = await loadLearnerData(active, section, user, { force: true });
      setData({ studentId: active.id, section, payload: learnerData });
    } catch (error) {
      setDataError(error.message || 'Could not refresh this child’s information.');
      throw error;
    } finally {
      setRefreshingChild(false);
    }
  }, [active, section, user]);

  const title = SECTIONS[section] || 'My children';
  const visibleData = data?.studentId === active?.id && data?.section === section ? data.payload : null;

  return (
    <AppShell role="parent" boardingEnabled={Boolean(active && visibleData?.settings?.boarding_mode !== 'day_only' && (visibleData?.settings?.boarding_mode === 'boarding_only' || active.boarding_status === 'boarder'))}>
      <PageHeader
        title={section === 'overview' ? `Welcome${user?.full_name ? `, ${user.full_name.split(' ')[0]}` : ''}` : title}
        description={active ? `${active.full_name} · ${active.class_arm_name || active.level}` : 'Results, attendance and fees for each child linked to your account.'}
      />

      {loading || !ready ? (
        <div className="flex items-center gap-2 py-10 text-sm text-muted-foreground"><Loader2 className="h-4 w-4 animate-spin" /> Loading your family record…</div>
      ) : accessError ? (
        <div className="surface max-w-xl p-5" role="alert"><p className="text-sm font-semibold">Parent portal unavailable</p><p className="mt-1 text-sm text-muted-foreground">{accessError}</p></div>
      ) : !children.length ? (
        <EmptyState
          icon={Users}
          title="No child linked to this account yet"
          description={`Ask the school office to add ${user?.email} as the guardian of your child. They will then appear here.`}
        />
      ) : (
        <>
          {children.length > 1 && (
            <div className="mb-5 flex flex-wrap gap-2">
              {children.map((c) => (
                <button
                  key={c.id}
                  onClick={() => setActiveId(c.id)}
                  aria-pressed={c.id === activeId}
                  className={cn(
                    'surface min-w-44 px-4 py-3 text-left transition-colors',
                    c.id === activeId ? 'border-2 border-primary bg-primary/5' : 'hover:border-primary/30'
                  )}
                >
                  <span className="flex items-center justify-between gap-3">
                    <span className="text-sm font-medium">{c.full_name}</span>
                    {c.id === activeId && <Check className="h-4 w-4 shrink-0 text-primary" aria-hidden="true" />}
                  </span>
                  <p className="text-xs text-muted-foreground">{c.class_arm_name || c.level}</p>
                  {c.id === activeId && <span className="mt-1 block text-xs font-semibold text-primary">Currently viewing</span>}
                </button>
              ))}
            </div>
          )}

          <div className="surface mb-5 flex items-center gap-3 border-primary/30 bg-primary/5 px-4 py-3" aria-live="polite">
            <Users className="h-5 w-5 shrink-0 text-primary" aria-hidden="true" />
            <div className="min-w-0">
              <p className="text-xs font-medium uppercase tracking-wide text-muted-foreground">Currently viewing</p>
              <p className="truncate text-sm font-semibold">{active?.full_name}</p>
              <p className="text-xs text-muted-foreground">{active?.class_arm_name || active?.level}</p>
            </div>
          </div>

          {loadingChild || !visibleData ? (
            dataError ? (
              <div className="surface max-w-xl p-5" role="alert">
                <p className="text-sm font-semibold">Could not load this child’s information</p>
                <p className="mt-1 text-sm text-muted-foreground">{dataError}</p>
                <button className="mt-3 text-sm font-medium text-primary underline" onClick={reload}>Try again</button>
              </div>
            ) : (
            <div className="flex items-center gap-2 py-10 text-sm text-muted-foreground"><Loader2 className="h-4 w-4 animate-spin" /> Loading {active?.full_name.split(' ')[0] || 'record'}…</div>
            )
          ) : (
            <>
              {refreshingChild && <p className="mb-3 text-xs text-muted-foreground" role="status">Refreshing this child’s information…</p>}
              {dataError && <p className="mb-3 text-sm text-destructive" role="alert">{dataError}</p>}
              <PortalSection section={section} ctx={{ ...visibleData, student: active, user, isLearner: false, reload }} />
              {section === 'overview' && <ParentSchoolContacts student={active} />}
            </>
          )}
        </>
      )}
    </AppShell>
  );
}