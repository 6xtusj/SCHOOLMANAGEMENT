import { useCallback, useEffect, useMemo, useState } from 'react';
import AppShell from '@/components/AppShell';
import PageHeader from '@/components/PageHeader';
import { useAuth } from '@/lib/AuthContext';
import { Loader2, Search } from 'lucide-react';

const INPUT_CLASS = 'h-9 w-full rounded-md border border-input bg-background px-3 text-sm';
const OUTLINE_BUTTON_CLASS = 'inline-flex h-8 items-center justify-center rounded-md border border-input px-3 text-xs font-medium hover:bg-accent disabled:opacity-50';
const PRIMARY_BUTTON_CLASS = 'inline-flex h-9 items-center justify-center gap-2 rounded-md bg-primary px-4 text-sm font-medium text-primary-foreground hover:bg-primary/90 disabled:opacity-50';

const EMPTY_RECORD = {
  allergies: '',
  medical_conditions: '',
  medication_notes: '',
  emergency_contact_name: '',
  emergency_contact_phone: '',
  blood_group: '',
  care_instructions: '',
  consent_on_file: false,
};

async function api(path, options = {}) {
  const response = await fetch(path, { credentials: 'same-origin', ...options });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.error || 'Health record request failed.');
  return data;
}

export default function NursePortal() {
  const { user } = useAuth();
  const [query, setQuery] = useState('');
  const [offset, setOffset] = useState(0);
  const [students, setStudents] = useState([]);
  const [total, setTotal] = useState(0);
  const [selectedId, setSelectedId] = useState('');
  const [record, setRecord] = useState(EMPTY_RECORD);
  const [updatedAt, setUpdatedAt] = useState(null);
  const [loading, setLoading] = useState(true);
  const [recordLoading, setRecordLoading] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');
  const selectedStudent = useMemo(() => students.find((student) => student.id === selectedId), [students, selectedId]);

  const loadStudents = useCallback(async () => {
    setLoading(true);
    setError('');
    try {
      const result = await api(`/api/health/students?limit=50&offset=${offset}&q=${encodeURIComponent(query)}`);
      setStudents(result.items || []);
      setTotal(Number(result.total || 0));
    } catch (requestError) {
      setError(requestError.message);
    } finally {
      setLoading(false);
    }
  }, [offset, query]);

  useEffect(() => {
    const timer = window.setTimeout(loadStudents, 250);
    return () => window.clearTimeout(timer);
  }, [loadStudents]);

  useEffect(() => {
    if (!selectedId) {
      setRecord(EMPTY_RECORD);
      setUpdatedAt(null);
      return undefined;
    }
    let active = true;
    setRecordLoading(true);
    setError('');
    setRecord(EMPTY_RECORD);
    api(`/api/health/records/${encodeURIComponent(selectedId)}`)
      .then((result) => {
        if (!active) return;
        setRecord({ ...EMPTY_RECORD, ...result.record });
        setUpdatedAt(result.updated_at || null);
      })
      .catch((requestError) => {
        if (active) setError(requestError.message);
      })
      .finally(() => {
        if (active) setRecordLoading(false);
      });
    return () => { active = false; };
  }, [selectedId]);

  const changePage = (nextOffset) => {
    setOffset(Math.max(0, nextOffset));
  };

  const save = async (event) => {
    event.preventDefault();
    if (!selectedId) return;
    setSaving(true);
    setError('');
    setMessage('');
    try {
      const result = await api(`/api/health/records/${encodeURIComponent(selectedId)}`, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(record),
      });
      setRecord({ ...EMPTY_RECORD, ...result.record });
      setUpdatedAt(result.updated_at || null);
      setStudents((current) => current.map((student) => (
        student.id === selectedId ? { ...student, has_health_record: true } : student
      )));
      setMessage('Health and emergency details saved.');
    } catch (requestError) {
      setError(requestError.message);
    } finally {
      setSaving(false);
    }
  };

  const updateField = (field, value) => setRecord((current) => ({ ...current, [field]: value }));

  return (
    <AppShell role={user?.role || 'school_nurse'} boardingEnabled={false}>
      <PageHeader
        title="Student health & emergency records"
        description="Restricted health information for authorised student-care staff."
        actions={null}
      />
      <div className="mb-5 rounded-lg border border-amber-300 bg-amber-50 p-4 text-sm text-amber-950">
        Record only information needed to support student care, and keep appropriate parent or guardian consent on file.
        This page is not an emergency-response service; follow the school safeguarding and emergency procedures.
      </div>
      {error && <p role="alert" className="mb-4 text-sm text-destructive">{error}</p>}
      {message && <p role="status" className="mb-4 text-sm text-green-700">{message}</p>}
      <div className="grid gap-5 xl:grid-cols-[minmax(280px,0.8fr)_minmax(0,1.4fr)]">
        <section className="surface p-4">
          <label htmlFor="student-search" className="mb-2 block text-sm font-medium">Find a student</label>
          <div className="relative">
            <Search className="absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-muted-foreground" />
            <input
              id="student-search"
              className={`${INPUT_CLASS} pl-9`}
              value={query}
              placeholder="Name or admission number"
              onChange={(event) => { setQuery(event.target.value); setOffset(0); }}
            />
          </div>
          <div className="mt-4 divide-y">
            {loading ? <p className="py-6 text-sm text-muted-foreground"><Loader2 className="mr-2 inline h-4 w-4 animate-spin" />Loading students…</p>
              : students.length ? students.map((student) => (
                <button
                  type="button"
                  key={student.id}
                  onClick={() => { setSelectedId(student.id); setMessage(''); }}
                  className={`w-full rounded-md px-3 py-3 text-left hover:bg-muted ${selectedId === student.id ? 'bg-muted' : ''}`}
                >
                  <span className="block text-sm font-medium">{student.full_name}</span>
                  <span className="block text-xs text-muted-foreground">{student.admission_no || 'No admission number'}{student.class_name ? ` · ${student.class_name}` : ''}</span>
                  {student.has_health_record && <span className="mt-1 block text-xs text-primary">Health record on file</span>}
                </button>
              ))
                : <p className="py-6 text-sm text-muted-foreground">No matching students found.</p>}
          </div>
          <div className="mt-3 flex items-center justify-between border-t pt-3 text-xs text-muted-foreground">
            <span>{total ? `${offset + 1}–${Math.min(offset + 50, total)} of ${total}` : 'No students'}</span>
            <div className="flex gap-2">
              <button type="button" className={OUTLINE_BUTTON_CLASS} onClick={() => changePage(offset - 50)} disabled={offset === 0 || loading}>Previous</button>
              <button type="button" className={OUTLINE_BUTTON_CLASS} onClick={() => changePage(offset + 50)} disabled={offset + 50 >= total || loading}>Next</button>
            </div>
          </div>
        </section>

        <section className="surface p-4 sm:p-5">
          {selectedStudent ? (
            <>
              <div className="mb-5 border-b pb-4">
                <h2 className="font-heading text-lg font-semibold">{selectedStudent.full_name}</h2>
                <p className="text-sm text-muted-foreground">{selectedStudent.admission_no || 'No admission number'}{selectedStudent.class_name ? ` · ${selectedStudent.class_name}` : ''}</p>
                {updatedAt && <p className="mt-1 text-xs text-muted-foreground">Last saved: {updatedAt}</p>}
              </div>
              {recordLoading ? <p className="py-8 text-sm text-muted-foreground"><Loader2 className="mr-2 inline h-4 w-4 animate-spin" />Loading restricted health details…</p> : (
                <form onSubmit={save} className="space-y-4">
                  <div className="grid gap-4 sm:grid-cols-2">
                    <label className="space-y-1 text-sm">Allergies
                      <textarea className="min-h-24 w-full rounded-md border border-input bg-background px-3 py-2 text-sm" maxLength={1000} value={record.allergies} onChange={(event) => updateField('allergies', event.target.value)} />
                    </label>
                    <label className="space-y-1 text-sm">Medical conditions
                      <textarea className="min-h-24 w-full rounded-md border border-input bg-background px-3 py-2 text-sm" maxLength={2000} value={record.medical_conditions} onChange={(event) => updateField('medical_conditions', event.target.value)} />
                    </label>
                    <label className="space-y-1 text-sm">Medication notes
                      <textarea className="min-h-24 w-full rounded-md border border-input bg-background px-3 py-2 text-sm" maxLength={1500} value={record.medication_notes} onChange={(event) => updateField('medication_notes', event.target.value)} />
                    </label>
                    <label className="space-y-1 text-sm">Care instructions
                      <textarea className="min-h-24 w-full rounded-md border border-input bg-background px-3 py-2 text-sm" maxLength={1500} value={record.care_instructions} onChange={(event) => updateField('care_instructions', event.target.value)} />
                    </label>
                  </div>
                  <div className="grid gap-4 sm:grid-cols-2">
                    <label className="space-y-1 text-sm">Emergency contact name
                      <input className={INPUT_CLASS} maxLength={160} value={record.emergency_contact_name} onChange={(event) => updateField('emergency_contact_name', event.target.value)} />
                    </label>
                    <label className="space-y-1 text-sm">Emergency contact phone
                      <input className={INPUT_CLASS} maxLength={80} value={record.emergency_contact_phone} onChange={(event) => updateField('emergency_contact_phone', event.target.value)} />
                    </label>
                    <label className="space-y-1 text-sm">Blood group
                      <select className="h-10 w-full rounded-md border border-input bg-background px-3 text-sm" value={record.blood_group} onChange={(event) => updateField('blood_group', event.target.value)}>
                        {['', 'Unknown', 'A+', 'A-', 'B+', 'B-', 'AB+', 'AB-', 'O+', 'O-'].map((group) => <option key={group || 'empty'} value={group}>{group || 'Not recorded'}</option>)}
                      </select>
                    </label>
                    <label className="flex items-center gap-2 self-end pb-2 text-sm">
                      <input type="checkbox" checked={record.consent_on_file} onChange={(event) => updateField('consent_on_file', event.target.checked)} />
                      Parent or guardian consent is on file
                    </label>
                  </div>
                  <div className="flex justify-end border-t pt-4">
                    <button type="submit" disabled={saving || recordLoading} className={PRIMARY_BUTTON_CLASS}>
                      {saving && <Loader2 className="h-4 w-4 animate-spin" />}
                      Save health record
                    </button>
                  </div>
                </form>
              )}
            </>
          ) : <p className="py-10 text-sm text-muted-foreground">Select a student to view or update their restricted health record.</p>}
        </section>
      </div>
    </AppShell>
  );
}
