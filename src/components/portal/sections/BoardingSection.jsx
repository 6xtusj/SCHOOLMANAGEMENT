import { useEffect, useState } from 'react';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Textarea } from '@/components/ui/textarea';
import { today } from '@/lib/school';
import { Loader2 } from 'lucide-react';

async function request(path, options = {}) {
  const response = await fetch(path, { credentials: 'same-origin', ...options });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.error || 'Boarding request failed.');
  return data;
}

export default function BoardingSection({ student, settings }) {
  const [record, setRecord] = useState(null);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [message, setMessage] = useState('');
  const [form, setForm] = useState({ departure_at: `${today()}T15:00`, return_at: `${today()}T18:00`, destination: '', reason: '' });
  const enabled = ['boarding_only','day_boarding'].includes(settings?.boarding_mode);
  const isBoarder = settings?.boarding_mode === 'boarding_only' || student?.boarding_status === 'boarder';

  useEffect(() => {
    let active = true;
    if (!enabled || !student?.id || !isBoarder) {
      setLoading(false);
      return () => { active = false; };
    }
    request(`/api/boarding/mine?student_id=${encodeURIComponent(student.id)}`)
      .then((data) => { if (active) setRecord(data); })
      .catch((error) => { if (active) setMessage(error.message); })
      .finally(() => { if (active) setLoading(false); });
    return () => { active = false; };
  }, [enabled, isBoarder, student?.id]);

  const submit = async () => {
    setSaving(true);
    setMessage('');
    try {
      await request('/api/boarding/leave', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ student_id: student.id, ...form }),
      });
      setMessage('Leave request submitted. Warden/Matron will review it; overnight requests need Principal approval.');
      const updated = await request(`/api/boarding/mine?student_id=${encodeURIComponent(student.id)}`);
      setRecord(updated);
    } catch (error) {
      setMessage(error.message);
    } finally {
      setSaving(false);
    }
  };

  if (!enabled) return <p className="surface p-5 text-sm text-muted-foreground">Boarding features are not enabled for this school.</p>;
  if (!isBoarder) return <p className="surface p-5 text-sm text-muted-foreground">Boarding services are available only to students assigned as boarders.</p>;

  return <section className="space-y-5">
    {message && <p className="rounded-md border p-3 text-sm" role="status">{message}</p>}
    {loading ? <p className="py-8 text-sm text-muted-foreground"><Loader2 className="mr-2 inline h-4 w-4 animate-spin" />Loading boarding record…</p> : <>
      <div className="surface grid gap-3 p-4 sm:grid-cols-3">
        <Info label="Residence" value={record?.house?.name || 'House not assigned'} />
        <Info label="Room" value={record?.room?.name || 'Room not assigned'} />
        <Info label="Bed" value={record?.bed || 'Bed not assigned'} />
      </div>
      <div className="surface space-y-3 p-4">
        <div><h2 className="font-heading text-sm font-semibold">Request leave from campus</h2><p className="mt-1 text-xs text-muted-foreground">Routine leave is reviewed by Boarding staff. Overnight or exceptional leave requires Principal approval.</p></div>
        <div className="grid gap-3 sm:grid-cols-2">
          <label className="space-y-1 text-xs text-muted-foreground">Departure<Input type="datetime-local" value={form.departure_at} onChange={(event) => setForm((current) => ({ ...current, departure_at: event.target.value }))} /></label>
          <label className="space-y-1 text-xs text-muted-foreground">Expected return<Input type="datetime-local" value={form.return_at} onChange={(event) => setForm((current) => ({ ...current, return_at: event.target.value }))} /></label>
          <label className="space-y-1 text-xs text-muted-foreground sm:col-span-2">Destination<Input value={form.destination} maxLength={300} onChange={(event) => setForm((current) => ({ ...current, destination: event.target.value }))} /></label>
          <label className="space-y-1 text-xs text-muted-foreground sm:col-span-2">Reason<Textarea value={form.reason} maxLength={1000} onChange={(event) => setForm((current) => ({ ...current, reason: event.target.value }))} /></label>
        </div>
        <Button onClick={submit} disabled={saving || !form.reason.trim() || !form.departure_at || !form.return_at}>{saving && <Loader2 className="mr-2 h-4 w-4 animate-spin" />}Submit leave request</Button>
      </div>
      <div className="surface p-4">
        <h2 className="mb-3 font-heading text-sm font-semibold">Leave request history</h2>
        {record?.leave_requests?.length ? <div className="divide-y">{record.leave_requests.map((requestRow) => <div key={requestRow.id} className="flex flex-wrap items-start justify-between gap-3 py-3"><div><p className="text-sm font-medium">{requestRow.destination || 'Leave request'} · {requestRow.reason}</p><p className="text-xs text-muted-foreground">{new Date(requestRow.departure_at).toLocaleString()} to {new Date(requestRow.return_at).toLocaleString()}</p>{requestRow.decision_note && <p className="mt-1 text-xs">{requestRow.decision_note}</p>}</div><Badge variant={requestRow.status === 'approved' ? 'default' : requestRow.status === 'rejected' ? 'destructive' : 'secondary'}>{requestRow.status}</Badge></div>)}</div> : <p className="text-sm text-muted-foreground">No leave requests yet.</p>}
      </div>
      <div className="surface p-4">
        <h2 className="mb-3 font-heading text-sm font-semibold">Boarding roll-call history</h2>
        {record?.attendance?.length ? <div className="divide-y">{record.attendance.map((entry) => <div key={entry.attendance_date} className="flex justify-between gap-3 py-2 text-sm"><span>{entry.attendance_date}{entry.note ? ` · ${entry.note}` : ''}</span><Badge variant={entry.status === 'absent' ? 'destructive' : 'secondary'}>{entry.status}</Badge></div>)}</div> : <p className="text-sm text-muted-foreground">No roll-call records yet.</p>}
      </div>
    </>}
  </section>;
}

function Info({ label, value }) {
  return <div><p className="text-[11px] uppercase text-muted-foreground">{label}</p><p className="mt-1 text-sm font-medium">{value}</p></div>;
}
