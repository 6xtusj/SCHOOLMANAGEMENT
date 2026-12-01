import { useCallback, useEffect, useMemo, useState } from 'react';
import { base44 } from '@/api/base44Client';
import { TERMS } from '@/lib/school';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';

const blankSession = { name: '', starts_on: '', ends_on: '' };
const blankTerm = {
  session_id: '', name: TERMS[0], starts_on: '', ends_on: '', resumption_on: '',
  exam_starts_on: '', exam_ends_on: '', closing_on: '', breaks: '', holidays: '',
};
const nextStage = {
  open: { status: 'exams', label: 'Mark exams started' },
  exams: { status: 'closing', label: 'Start term closing' },
  closing: { status: 'finished', label: 'Finish term' },
};

const datesFromInput = (value) => value.split(/[,;\n]+/).map((date) => date.trim()).filter(Boolean);

function storedDates(value, label) {
  try {
    const dates = JSON.parse(value || '[]');
    if (!Array.isArray(dates) || dates.some((date) => typeof date !== 'string')) throw new Error();
    return dates.join(', ');
  } catch {
    throw new Error(`Saved ${label} dates could not be read. Contact the system administrator before editing this term.`);
  }
}

function formatTermName(name) {
  const index = TERMS.findIndex((term) => term.toLowerCase() === name.toLowerCase());
  return index < 0 ? name : `Term ${index + 1} · ${name}`;
}

function CalendarFields({ value, onChange, includeSession = false }) {
  const update = (field) => (event) => onChange((current) => ({ ...current, [field]: event.target.value }));
  return (
    <div className="grid gap-3 sm:grid-cols-2">
      {includeSession && <>
        <label className="space-y-1 text-xs"><span>Session starts</span><Input type="date" required value={value.starts_on || ''} onChange={update('starts_on')} /></label>
        <label className="space-y-1 text-xs"><span>Session ends</span><Input type="date" required value={value.ends_on || ''} onChange={update('ends_on')} /></label>
      </>}
      {!includeSession && <>
        <label className="space-y-1 text-xs"><span>Term starts</span><Input type="date" required value={value.starts_on || ''} onChange={update('starts_on')} /></label>
        <label className="space-y-1 text-xs"><span>Term ends</span><Input type="date" required value={value.ends_on || ''} onChange={update('ends_on')} /></label>
        <label className="space-y-1 text-xs"><span>Next term resumption</span><Input type="date" value={value.resumption_on || ''} onChange={update('resumption_on')} /></label>
        <label className="space-y-1 text-xs"><span>Examinations start</span><Input type="date" value={value.exam_starts_on || ''} onChange={update('exam_starts_on')} /></label>
        <label className="space-y-1 text-xs"><span>Examinations end</span><Input type="date" value={value.exam_ends_on || ''} onChange={update('exam_ends_on')} /></label>
        <label className="space-y-1 text-xs"><span>Term closing / report-card publication opens</span><Input type="date" value={value.closing_on || ''} onChange={update('closing_on')} /></label>
        <label className="space-y-1 text-xs sm:col-span-2"><span>Mid-term break dates (YYYY-MM-DD, comma separated)</span><Input value={value.breaks || ''} onChange={update('breaks')} placeholder="2026-11-02, 2026-11-03" /></label>
        <label className="space-y-1 text-xs sm:col-span-2"><span>Holiday dates (YYYY-MM-DD, comma separated)</span><Input value={value.holidays || ''} onChange={update('holidays')} placeholder="2026-12-25, 2026-12-26" /></label>
      </>}
    </div>
  );
}

export default function AcademicPeriodManager({ onCurrentPeriodChanged }) {
  const [sessions, setSessions] = useState([]);
  const [sessionDraft, setSessionDraft] = useState(blankSession);
  const [termDraft, setTermDraft] = useState(blankTerm);
  const [editingSession, setEditingSession] = useState(null);
  const [editingTerm, setEditingTerm] = useState(null);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');

  const load = useCallback(async ({ throwOnError = false } = {}) => {
    setLoading(true);
    setError('');
    try {
      const rows = await base44.academics.sessions();
      if (!Array.isArray(rows)) throw new Error('Academic sessions returned an invalid response.');
      setSessions(rows);
      setTermDraft((current) => {
        const selected = rows.find((session) => session.id === current.session_id);
        const active = rows.find((session) => session.terms?.some((term) => term.is_active));
        const session = selected || active || rows[0];
        const existingNames = (session?.terms || []).map((term) => term.name.toLowerCase());
        const name = TERMS.find((term) => term.toLowerCase() === current.name.toLowerCase() && !existingNames.includes(term.toLowerCase()))
          || TERMS.find((term) => !existingNames.includes(term.toLowerCase()))
          || '';
        return { ...current, session_id: session?.id || '', name };
      });
    } catch (loadError) {
      const errorMessage = loadError.message || 'Could not load academic sessions and terms.';
      setError(errorMessage);
      if (throwOnError) throw new Error(errorMessage);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => { load(); }, [load]);

  const currentPeriod = useMemo(() => {
    for (const session of sessions) {
      const term = (session.terms || []).find((item) => item.is_active);
      if (term) return { session, term };
    }
    return null;
  }, [sessions]);

  const selectedSession = sessions.find((session) => session.id === termDraft.session_id);
  const availableTerms = TERMS.filter((name) => !(selectedSession?.terms || []).some((term) => term.name.toLowerCase() === name.toLowerCase()));

  const applyMutation = async (action, successMessage) => {
    setSaving(true);
    setError('');
    setMessage('');
    try {
      await action();
      await load({ throwOnError: true });
      if (successMessage) setMessage(successMessage);
    } catch (actionError) {
      setError(actionError.message || 'The academic calendar could not be updated.');
    } finally {
      setSaving(false);
    }
  };

  const createSession = (event) => {
    event.preventDefault();
    const payload = { ...sessionDraft };
    return applyMutation(async () => {
      const created = await base44.academics.createSession(payload);
      setTermDraft((current) => ({ ...current, session_id: created.id }));
      setSessionDraft(blankSession);
    }, 'Academic session created. Add its First, Second, and Third Terms below.');
  };

  const createTerm = (event) => {
    event.preventDefault();
    if (!termDraft.session_id) {
      setError('Create or select an academic session first.');
      return;
    }
    const payload = {
      ...termDraft,
      breaks: datesFromInput(termDraft.breaks),
      holidays: datesFromInput(termDraft.holidays),
    };
    delete payload.session_id;
    return applyMutation(
      () => base44.academics.createTerm(termDraft.session_id, payload),
      `${formatTermName(termDraft.name)} added to ${selectedSession?.name || 'the academic session'}.`,
    );
  };

  const updateSessionDates = (event) => {
    event.preventDefault();
    if (!editingSession) return;
    const { id, ...dates } = editingSession;
    return applyMutation(async () => {
      await base44.academics.updateSession(id, dates);
      setEditingSession(null);
      if (currentPeriod?.session.id === id) await onCurrentPeriodChanged?.();
    }, 'Academic session dates updated.');
  };

  const updateTermDates = (event) => {
    event.preventDefault();
    if (!editingTerm) return;
    const { id, ...dates } = editingTerm;
    const payload = {
      ...dates,
      breaks: datesFromInput(dates.breaks),
      holidays: datesFromInput(dates.holidays),
    };
    return applyMutation(async () => {
      await base44.academics.updateTerm(id, payload);
      setEditingTerm(null);
      if (currentPeriod?.term.id === id) await onCurrentPeriodChanged?.();
    }, 'Term calendar updated.');
  };

  const activateTerm = (term) => applyMutation(async () => {
    await base44.academics.activateTerm(term.id);
    await onCurrentPeriodChanged?.();
  }, `${currentPeriod ? 'Current academic period changed' : 'Current academic period set'} to ${term.name}.`);

  const advanceTerm = (term) => {
    const next = nextStage[term.status];
    if (!next) return;
    return applyMutation(
      async () => {
        await base44.academics.updateTermStatus(term.id, next.status);
        if (next.status === 'open' || next.status === 'finished') await onCurrentPeriodChanged?.();
      },
      `${term.name} moved to ${next.status}.`,
    );
  };

  return (
    <section className="surface space-y-5 p-5">
      <div>
        <h3 className="font-heading text-sm font-semibold">Academic sessions and terms</h3>
        <p className="mt-1 text-xs text-muted-foreground">
          Set the academic-year dates and the three Nigerian school terms. The active term becomes the school-wide period for results, fees, dashboards, and report cards.
        </p>
      </div>
      {currentPeriod
        ? <p className="rounded-md border border-primary/30 bg-primary/5 p-3 text-sm" role="status">
          <strong>Current:</strong> {currentPeriod.session.name} · {formatTermName(currentPeriod.term.name)} · {currentPeriod.term.status || 'open'}
        </p>
        : <p className="rounded-md border border-warning/30 bg-warning/5 p-3 text-sm" role="status">No active academic term. Create a session and terms, then choose Make current on the term that is in progress.</p>}
      {error && <p className="text-sm text-destructive" role="alert">{error}</p>}
      {message && <p className="text-sm text-success" role="status">{message}</p>}

      <form className="space-y-3 rounded-md border p-4" onSubmit={createSession}>
        <h4 className="text-sm font-semibold">Create academic session</h4>
        <div className="grid gap-3 sm:grid-cols-3">
          <label className="space-y-1 text-xs"><span>Session name (e.g. 2026/2027)</span><Input required maxLength={40} value={sessionDraft.name} onChange={(event) => setSessionDraft((current) => ({ ...current, name: event.target.value }))} placeholder="2026/2027" /></label>
          <label className="space-y-1 text-xs"><span>Session starts</span><Input type="date" required value={sessionDraft.starts_on} onChange={(event) => setSessionDraft((current) => ({ ...current, starts_on: event.target.value }))} /></label>
          <label className="space-y-1 text-xs"><span>Session ends</span><Input type="date" required value={sessionDraft.ends_on} onChange={(event) => setSessionDraft((current) => ({ ...current, ends_on: event.target.value }))} /></label>
        </div>
        <Button type="submit" size="sm" disabled={saving}>Create session</Button>
      </form>

      <form className="space-y-3 rounded-md border p-4" onSubmit={createTerm}>
        <h4 className="text-sm font-semibold">Add a term</h4>
        <div className="grid gap-3 sm:grid-cols-3">
          <label className="space-y-1 text-xs"><span>Academic session</span>
            <select className="h-10 w-full rounded-md border bg-background px-3" required value={termDraft.session_id} onChange={(event) => setTermDraft((current) => ({ ...current, session_id: event.target.value, name: TERMS.find((name) => !(sessions.find((session) => session.id === event.target.value)?.terms || []).some((term) => term.name.toLowerCase() === name.toLowerCase())) || TERMS[0] }))}>
              <option value="">Choose a session</option>{sessions.map((session) => <option key={session.id} value={session.id}>{session.name}</option>)}
            </select>
          </label>
          <label className="space-y-1 text-xs"><span>Term</span>
            <select className="h-10 w-full rounded-md border bg-background px-3" required value={termDraft.name} onChange={(event) => setTermDraft((current) => ({ ...current, name: event.target.value }))} disabled={!availableTerms.length}>
              {availableTerms.map((name) => <option key={name} value={name}>{formatTermName(name)}</option>)}
              {!availableTerms.length && <option value="">All three terms already exist</option>}
            </select>
          </label>
        </div>
        {!sessions.length && <p className="text-xs text-muted-foreground">Create a session before adding a term.</p>}
        <CalendarFields value={termDraft} onChange={setTermDraft} />
        <Button type="submit" size="sm" disabled={saving || !sessions.length || !availableTerms.length}>Add term</Button>
      </form>

      <div className="space-y-3">
        <h4 className="text-sm font-semibold">Saved academic calendar</h4>
        {loading ? <p className="text-sm text-muted-foreground">Loading sessions and terms…</p>
          : !sessions.length ? <p className="text-sm text-muted-foreground">No academic sessions have been created yet.</p>
            : sessions.map((session) => (
              <article key={session.id} className="rounded-md border p-4">
                <div className="flex flex-wrap items-start justify-between gap-2">
                  <div><h5 className="font-semibold">{session.name}{session.is_current && <span className="ml-2 text-xs text-primary">Current session</span>}</h5><p className="text-xs text-muted-foreground">{session.starts_on || 'Start date not set'} – {session.ends_on || 'End date not set'}</p></div>
                  <Button type="button" size="sm" variant="outline" onClick={() => setEditingSession({ id: session.id, starts_on: session.starts_on || '', ends_on: session.ends_on || '' })}>Edit session dates</Button>
                </div>
                {editingSession?.id === session.id && <form className="mt-3 space-y-3 rounded-md bg-muted/40 p-3" onSubmit={updateSessionDates}>
                  <CalendarFields value={editingSession} onChange={setEditingSession} includeSession />
                  <div className="flex gap-2"><Button type="submit" size="sm" disabled={saving}>Save dates</Button><Button type="button" size="sm" variant="outline" onClick={() => setEditingSession(null)}>Cancel</Button></div>
                </form>}
                <div className="mt-3 space-y-2">
                  {(session.terms || []).length ? session.terms.map((term) => {
                    const next = nextStage[term.status];
                    return <div key={term.id} className="rounded-md border p-3">
                      <div className="flex flex-wrap items-start justify-between gap-3">
                        <div>
                          <p className="text-sm font-medium">{formatTermName(term.name)} {term.is_active && <span className="text-primary">(Current)</span>}</p>
                          <p className="text-xs text-muted-foreground">{term.starts_on || 'Start date not set'} – {term.ends_on || 'End date not set'} · {term.status || (term.is_active ? 'open' : 'planned')}</p>
                          {term.exam_starts_on && <p className="text-xs text-muted-foreground">Exams: {term.exam_starts_on}{term.exam_ends_on ? ` – ${term.exam_ends_on}` : ''}</p>}
                        </div>
                        <div className="flex flex-wrap gap-2">
                          {!term.is_active && term.status !== 'finished' && <Button type="button" size="sm" variant="outline" disabled={saving} onClick={() => activateTerm(term)}>Make current</Button>}
                          {term.is_active && next && <Button type="button" size="sm" variant="outline" disabled={saving} onClick={() => advanceTerm(term)}>{next.label}</Button>}
                          {term.status !== 'finished' && <Button type="button" size="sm" variant="ghost" disabled={saving} onClick={() => {
                            try {
                              setError('');
                              setEditingTerm({
                                id: term.id, starts_on: term.starts_on || '', ends_on: term.ends_on || '',
                                resumption_on: term.resumption_on || '', exam_starts_on: term.exam_starts_on || '',
                                exam_ends_on: term.exam_ends_on || '', closing_on: term.closing_on || '',
                                breaks: storedDates(term.breaks_json, 'mid-term break'),
                                holidays: storedDates(term.holidays_json, 'holiday'),
                              });
                            } catch (editError) { setError(editError.message); }
                          }}>Edit calendar</Button>}
                        </div>
                      </div>
                      {editingTerm?.id === term.id && <form className="mt-3 space-y-3 rounded-md bg-muted/40 p-3" onSubmit={updateTermDates}>
                        <CalendarFields value={editingTerm} onChange={setEditingTerm} />
                        <div className="flex gap-2"><Button type="submit" size="sm" disabled={saving}>Save calendar</Button><Button type="button" size="sm" variant="outline" onClick={() => setEditingTerm(null)}>Cancel</Button></div>
                      </form>}
                    </div>;
                  }) : <p className="rounded-md bg-muted/30 p-3 text-xs text-muted-foreground">No terms yet. Add First Term, Second Term, and Third Term as the school publishes its calendar.</p>}
                </div>
              </article>
            ))}
      </div>
    </section>
  );
}
