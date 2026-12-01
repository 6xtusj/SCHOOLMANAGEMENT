import { useCallback, useEffect, useMemo, useState } from 'react';
import { base44 } from '@/api/base44Client';
import AppShell from '@/components/AppShell';
import PageHeader from '@/components/PageHeader';
import { items } from '@/lib/school';
import { Loader2 } from 'lucide-react';

const INPUT_CLASS = 'h-9 w-full rounded-md border border-input bg-background px-3 text-sm';
const PRIMARY_BUTTON_CLASS = 'inline-flex h-9 items-center justify-center gap-2 rounded-md bg-primary px-4 text-sm font-medium text-primary-foreground hover:bg-primary/90 disabled:opacity-50';

async function api(path, options = {}) {
  const response = await fetch(path, { credentials: 'same-origin', ...options });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.error || 'External examination request failed.');
  return data;
}

export default function AdminExternalExams() {
  const [examType, setExamType] = useState('WAEC');
  const [examYear, setExamYear] = useState(String(new Date().getFullYear()));
  const [students, setStudents] = useState([]);
  const [candidates, setCandidates] = useState([]);
  const [selectedId, setSelectedId] = useState('');
  const [registration, setRegistration] = useState({ student_id: '', candidate_number: '', exam_center: '', subjects: '' });
  const [results, setResults] = useState([]);
  const [loading, setLoading] = useState(true);
  const [studentsLoading, setStudentsLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');
  const selectedCandidate = useMemo(() => candidates.find((candidate) => candidate.id === selectedId), [candidates, selectedId]);

  const load = useCallback(async () => {
    setLoading(true);
    setError('');
    try {
      const candidateRows = await api(`/api/external-exams?type=${encodeURIComponent(examType)}&year=${encodeURIComponent(examYear)}`);
      setCandidates(candidateRows);
    } catch (requestError) {
      setError(requestError.message);
    } finally {
      setLoading(false);
    }
  }, [examType, examYear]);

  useEffect(() => { load(); }, [load]);

  useEffect(() => {
    let active = true;
    base44.entities.Student.list({ sort: 'full_name', limit: 2000 })
      .then((rows) => { if (active) setStudents(items(rows)); })
      .catch((requestError) => { if (active) setError(requestError.message); })
      .finally(() => { if (active) setStudentsLoading(false); });
    return () => { active = false; };
  }, []);

  useEffect(() => {
    setResults((selectedCandidate?.subjects || []).map((subject) => ({
      subject: subject.subject,
      grade: subject.grade || '',
      score: subject.score ?? '',
      result_date: subject.result_date || '',
    })));
  }, [selectedCandidate]);

  const registerCandidate = async (event) => {
    event.preventDefault();
    setSaving(true);
    setError('');
    setMessage('');
    try {
      const subjects = registration.subjects.split(/[\n,]/).map((subject) => subject.trim()).filter(Boolean);
      await api('/api/external-exams', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          student_id: registration.student_id,
          exam_type: examType,
          exam_year: Number(examYear),
          candidate_number: registration.candidate_number,
          exam_center: registration.exam_center,
          subjects,
        }),
      });
      setRegistration({ student_id: '', candidate_number: '', exam_center: '', subjects: '' });
      setMessage('External examination candidate registered.');
      await load();
    } catch (requestError) {
      setError(requestError.message);
    } finally {
      setSaving(false);
    }
  };

  const saveResults = async (event) => {
    event.preventDefault();
    if (!selectedCandidate) return;
    setSaving(true);
    setError('');
    setMessage('');
    try {
      const updated = await api(`/api/external-exams/${encodeURIComponent(selectedCandidate.id)}/results`, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          results: results.map((result) => ({
            ...result,
            score: result.score === '' ? null : Number(result.score),
          })),
        }),
      });
      setCandidates((current) => current.map((candidate) => candidate.id === updated.id ? updated : candidate));
      setMessage('Examination results saved.');
    } catch (requestError) {
      setError(requestError.message);
    } finally {
      setSaving(false);
    }
  };

  const updateResult = (index, field, value) => {
    setResults((current) => current.map((result, rowIndex) => rowIndex === index ? { ...result, [field]: value } : result));
  };

  return (
    <AppShell role="admin" boardingEnabled={false}>
      <PageHeader title="WAEC, NECO & BECE" description="Track candidates and enter examination results recorded by the school." actions={null} />
      <p className="mb-5 rounded-lg border border-blue-200 bg-blue-50 p-3 text-sm text-blue-950">
        These are school-maintained records. Candidate registration and results are not verified or submitted to WAEC, NECO or BECE by this app.
      </p>
      {error && <p role="alert" className="mb-4 text-sm text-destructive">{error}</p>}
      {message && <p role="status" className="mb-4 text-sm text-green-700">{message}</p>}
      <div className="mb-5 grid gap-3 sm:grid-cols-2">
        <label className="space-y-1 text-sm">Examination
          <select className="h-10 w-full rounded-md border border-input bg-background px-3" value={examType} onChange={(event) => { setExamType(event.target.value); setSelectedId(''); }}>
            {['WAEC', 'NECO', 'BECE'].map((type) => <option key={type}>{type}</option>)}
          </select>
        </label>
        <label className="space-y-1 text-sm">Examination year
          <input className={INPUT_CLASS} type="number" min="1990" max={new Date().getFullYear() + 2} value={examYear} onChange={(event) => { setExamYear(event.target.value); setSelectedId(''); }} />
        </label>
      </div>

      <div className="grid gap-5 xl:grid-cols-[minmax(300px,0.8fr)_minmax(0,1.4fr)]">
        <section className="surface p-4">
          <h2 className="mb-3 text-sm font-semibold">Register a candidate</h2>
          <form onSubmit={registerCandidate} className="space-y-3">
            <label className="block space-y-1 text-sm">Student
              <select className="h-10 w-full rounded-md border border-input bg-background px-3" value={registration.student_id} onChange={(event) => setRegistration((current) => ({ ...current, student_id: event.target.value }))} required>
                <option value="">Choose a student</option>
                {students.map((student) => <option key={student.id} value={student.id}>{student.full_name} · {student.admission_no || student.level}</option>)}
              </select>
            </label>
            <label className="block space-y-1 text-sm">Candidate number (optional)
              <input className={INPUT_CLASS} maxLength={80} value={registration.candidate_number} onChange={(event) => setRegistration((current) => ({ ...current, candidate_number: event.target.value }))} />
            </label>
            <label className="block space-y-1 text-sm">Examination centre (optional)
              <input className={INPUT_CLASS} maxLength={200} value={registration.exam_center} onChange={(event) => setRegistration((current) => ({ ...current, exam_center: event.target.value }))} />
            </label>
            <label className="block space-y-1 text-sm">Subjects (one per line or comma-separated)
              <textarea className="min-h-28 w-full rounded-md border border-input bg-background px-3 py-2 text-sm" value={registration.subjects} onChange={(event) => setRegistration((current) => ({ ...current, subjects: event.target.value }))} required />
            </label>
            <button type="submit" className={`${PRIMARY_BUTTON_CLASS} w-full`} disabled={saving || loading || studentsLoading}>
              {saving && <Loader2 className="h-4 w-4 animate-spin" />} Register candidate
            </button>
          </form>
        </section>

        <section className="surface p-4">
          <h2 className="mb-3 text-sm font-semibold">Candidates & results</h2>
          {loading ? <p className="py-6 text-sm text-muted-foreground"><Loader2 className="mr-2 inline h-4 w-4 animate-spin" />Loading examination records…</p>
            : candidates.length ? (
              <div className="space-y-4">
                <label className="block space-y-1 text-sm">Select candidate
                  <select className="h-10 w-full rounded-md border border-input bg-background px-3" value={selectedId} onChange={(event) => setSelectedId(event.target.value)}>
                    <option value="">Choose a candidate</option>
                    {candidates.map((candidate) => <option key={candidate.id} value={candidate.id}>{candidate.student_name} · {candidate.candidate_number || 'No candidate number'}</option>)}
                  </select>
                </label>
                {selectedCandidate && (
                  <form onSubmit={saveResults} className="space-y-3">
                    <p className="text-xs text-muted-foreground">{selectedCandidate.admission_no} · {selectedCandidate.class_name}{selectedCandidate.exam_center ? ` · ${selectedCandidate.exam_center}` : ''}</p>
                    <div className="overflow-x-auto">
                      <table className="w-full text-sm">
                        <thead><tr className="border-b text-left text-xs text-muted-foreground"><th className="py-2 pr-2">Subject</th><th className="py-2 pr-2">Grade</th><th className="py-2 pr-2">Score</th><th className="py-2">Result date</th></tr></thead>
                        <tbody>{results.map((result, index) => (
                          <tr key={result.subject} className="border-b last:border-0">
                            <td className="py-2 pr-2">{result.subject}</td>
                            <td className="py-2 pr-2"><input className={INPUT_CLASS} aria-label={`${result.subject} grade`} maxLength={20} value={result.grade} onChange={(event) => updateResult(index, 'grade', event.target.value)} /></td>
                            <td className="py-2 pr-2"><input className={INPUT_CLASS} aria-label={`${result.subject} score`} type="number" min="0" max="100" step="any" value={result.score} onChange={(event) => updateResult(index, 'score', event.target.value)} /></td>
                            <td className="py-2"><input className={INPUT_CLASS} aria-label={`${result.subject} result date`} type="date" value={result.result_date} onChange={(event) => updateResult(index, 'result_date', event.target.value)} /></td>
                          </tr>
                        ))}</tbody>
                      </table>
                    </div>
                    <button type="submit" disabled={saving} className={PRIMARY_BUTTON_CLASS}>{saving && <Loader2 className="h-4 w-4 animate-spin" />} Save results</button>
                  </form>
                )}
              </div>
            ) : <p className="py-6 text-sm text-muted-foreground">No candidates registered for this examination and year.</p>}
        </section>
      </div>
    </AppShell>
  );
}
