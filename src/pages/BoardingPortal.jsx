import { useCallback, useEffect, useMemo, useState } from 'react';
import { useNavigate, useParams } from 'react-router-dom';
import AppShell from '@/components/AppShell';
import PageHeader from '@/components/PageHeader';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs';
import { Badge } from '@/components/ui/badge';
import { today } from '@/lib/school';
import { Loader2 } from 'lucide-react';

async function api(path, options = {}) {
  const response = await fetch(path, { credentials: 'same-origin', ...options });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.error || 'Boarding request failed.');
  return data;
}

export default function BoardingPortal() {
  const { tab } = useParams();
  const navigate = useNavigate();
  const [overview, setOverview] = useState(null);
  const [attendance, setAttendance] = useState({});
  const [leaveRequests, setLeaveRequests] = useState([]);
  const [incidents, setIncidents] = useState([]);
  const [date, setDate] = useState(today());
  const [incident, setIncident] = useState({ student_id: '', category: '', description: '', occurred_at: `${today()}T08:00`, action_taken: '' });
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [message, setMessage] = useState('');
  const activeTab = ['attendance','leave','incidents'].includes(tab) ? tab : 'overview';

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const summary = await api('/api/boarding/overview');
      setOverview(summary);
      const results = await Promise.allSettled([
        api(`/api/boarding/attendance?date=${encodeURIComponent(date)}`),
        api('/api/boarding/leave'),
        api('/api/boarding/incidents'),
      ]);
      if (results[0].status === 'fulfilled') {
        setAttendance(Object.fromEntries(results[0].value.map((row) => [row.student_id, row])));
      }
      if (results[1].status === 'fulfilled') setLeaveRequests(results[1].value);
      if (results[2].status === 'fulfilled') setIncidents(results[2].value);
      const failure = results.find((result) => result.status === 'rejected');
      setMessage(failure?.reason?.message || '');
    } catch (error) {
      setMessage(error.message || 'Boarding dashboard could not be loaded.');
    } finally {
      setLoading(false);
    }
  }, [date]);

  useEffect(() => { load(); }, [load]);

  const boarders = overview?.students || [];
  const saveAttendance = async () => {
    setSaving(true); setMessage('');
    try {
      const entries = boarders.map((student) => ({
        student_id: student.id,
        status: attendance[student.id]?.status || 'present',
        note: attendance[student.id]?.note || '',
      }));
      const result = await api('/api/boarding/attendance', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ date, entries }) });
      setMessage(`Roll-call saved for ${result.saved} boarders.`);
      await load();
    } catch (error) { setMessage(error.message); }
    finally { setSaving(false); }
  };

  const decideLeave = async (requestId, decision) => {
    setSaving(true); setMessage('');
    try {
      await api(`/api/boarding/leave/${requestId}/decision`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ decision }) });
      setMessage(`Leave request ${decision}.`);
      await load();
    } catch (error) { setMessage(error.message); }
    finally { setSaving(false); }
  };

  const saveIncident = async () => {
    setSaving(true); setMessage('');
    try {
      await api('/api/boarding/incidents', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(incident) });
      setIncident({ student_id: '', category: '', description: '', occurred_at: `${today()}T08:00`, action_taken: '' });
      setMessage('Welfare incident recorded.');
      await load();
    } catch (error) { setMessage(error.message); }
    finally { setSaving(false); }
  };

  const pendingLeave = useMemo(() => leaveRequests.filter((row) => row.status === 'pending'), [leaveRequests]);
  const changeTab = (next) => {
    const target = next === 'overview' ? '/boarding' : `/boarding/${next}`;
    navigate(target);
  };

  return <AppShell role="boarding_staff">
    <PageHeader title="Boarding staff portal" description="Manage boarder welfare, daily presence, leave and residence records." />
    {message && <p className="mb-4 rounded-md border p-3 text-sm" role="status">{message}</p>}
    {loading && !overview ? <p className="py-10 text-sm text-muted-foreground"><Loader2 className="mr-2 inline h-4 w-4 animate-spin" />Loading boarding portal…</p> : !overview ? <p className="surface p-5 text-sm text-muted-foreground">Boarding access could not be loaded. Ask the school Admin to enable boarding and assign your boarding role.</p> : (
      <Tabs value={activeTab} onValueChange={changeTab}>
        <TabsList className="mb-5">
          <TabsTrigger value="overview">Overview</TabsTrigger>
          <TabsTrigger value="attendance">Roll-call</TabsTrigger>
          <TabsTrigger value="leave">Leave requests</TabsTrigger>
          <TabsTrigger value="incidents">Welfare & incidents</TabsTrigger>
        </TabsList>
        <TabsContent value="overview" className="space-y-5">
          <div className="grid gap-3 sm:grid-cols-3"><Summary label="Active boarders" value={boarders.length} /><Summary label="Houses" value={overview.houses.length} /><Summary label="Pending leave" value={pendingLeave.length} /></div>
          <section className="surface overflow-x-auto"><h2 className="p-4 font-heading text-sm font-semibold">Residence roster</h2><table className="w-full text-sm"><thead><tr className="border-y text-[11px] uppercase text-muted-foreground"><th className="p-3 text-left">Student</th><th className="p-3 text-left">Class</th><th className="p-3 text-left">House</th><th className="p-3 text-left">Room / bed</th></tr></thead><tbody>
            {boarders.map((student) => <tr key={student.id} className="border-b last:border-0"><td className="p-3 font-medium">{student.full_name}</td><td className="p-3">{student.class_arm_name || student.level}</td><td className="p-3">{overview.houses.find((house) => house.id === student.boarding_house_id)?.name || 'Not assigned'}</td><td className="p-3">{overview.rooms.find((room) => room.id === student.boarding_room_id)?.name || 'No room'}{student.boarding_bed ? ` · ${student.boarding_bed}` : ''}</td></tr>)}
            {!boarders.length && <tr><td className="p-4 text-center text-muted-foreground" colSpan={4}>No boarders are enrolled.</td></tr>}
          </tbody></table></section>
        </TabsContent>
        <TabsContent value="attendance" className="space-y-4">
          <div className="surface flex flex-wrap items-end justify-between gap-3 p-4"><div><label className="text-xs text-muted-foreground">Roll-call date</label><Input type="date" value={date} onChange={(event) => setDate(event.target.value)} /></div><Button onClick={saveAttendance} disabled={saving || !boarders.length}>{saving && <Loader2 className="mr-2 h-4 w-4 animate-spin" />}Save roll-call</Button></div>
          <div className="surface overflow-x-auto"><table className="w-full text-sm"><thead><tr className="border-b text-[11px] uppercase text-muted-foreground"><th className="p-3 text-left">Boarder</th><th className="p-3 text-left">Residence</th><th className="p-3 text-left">Status</th><th className="p-3 text-left">Note</th></tr></thead><tbody>
            {boarders.map((student) => <tr key={student.id} className="border-b last:border-0"><td className="p-3 font-medium">{student.full_name}</td><td className="p-3">{overview.rooms.find((room) => room.id === student.boarding_room_id)?.name || '—'}</td><td className="p-3"><select className="h-9 rounded-md border bg-background px-2" value={attendance[student.id]?.status || 'present'} onChange={(event) => setAttendance((current) => ({ ...current, [student.id]: { ...current[student.id], status: event.target.value } }))}>{[['present','Present'],['absent','Absent'],['late','Late'],['away','On approved leave']].map(([value,label]) => <option key={value} value={value}>{label}</option>)}</select></td><td className="p-3"><Input maxLength={500} value={attendance[student.id]?.note || ''} onChange={(event) => setAttendance((current) => ({ ...current, [student.id]: { ...current[student.id], note: event.target.value } }))} placeholder="Optional" /></td></tr>)}
          </tbody></table></div>
        </TabsContent>
        <TabsContent value="leave">
          <section className="surface divide-y p-4"><h2 className="mb-3 font-heading text-sm font-semibold">Leave approvals</h2>
            {leaveRequests.length ? leaveRequests.map((row) => <div key={row.id} className="flex flex-wrap items-start justify-between gap-3 py-3"><div><p className="font-medium">{row.student_name} · {row.destination || 'Leave request'}</p><p className="text-xs text-muted-foreground">{row.reason}</p><p className="text-xs text-muted-foreground">{new Date(row.departure_at).toLocaleString()} — {new Date(row.return_at).toLocaleString()}</p>{row.decision_note && <p className="text-xs">{row.decision_note}</p>}</div><div className="flex items-center gap-2"><Badge variant={row.status === 'approved' ? 'default' : row.status === 'rejected' ? 'destructive' : 'secondary'}>{row.status}</Badge>{row.status === 'pending' && <><Button size="sm" disabled={saving} onClick={() => decideLeave(row.id,'approved')}>Approve</Button><Button size="sm" variant="outline" disabled={saving} onClick={() => decideLeave(row.id,'rejected')}>Reject</Button></>}</div></div>) : <p className="text-sm text-muted-foreground">No leave requests.</p>}
          </section>
        </TabsContent>
        <TabsContent value="incidents" className="space-y-4">
          <section className="surface space-y-3 p-4"><h2 className="font-heading text-sm font-semibold">Record a welfare / safety incident</h2><div className="grid gap-3 sm:grid-cols-2">
            <label className="space-y-1 text-xs text-muted-foreground">Boarder<select className="h-10 w-full rounded-md border bg-background px-3 text-sm" value={incident.student_id} onChange={(event) => setIncident({ ...incident, student_id: event.target.value })}><option value="">Choose student</option>{boarders.map((student) => <option key={student.id} value={student.id}>{student.full_name}</option>)}</select></label>
            <label className="space-y-1 text-xs text-muted-foreground">Category<Input value={incident.category} maxLength={80} onChange={(event) => setIncident({ ...incident, category: event.target.value })} placeholder="Welfare, health, safety…" /></label>
            <label className="space-y-1 text-xs text-muted-foreground">Occurred at<Input type="datetime-local" value={incident.occurred_at} onChange={(event) => setIncident({ ...incident, occurred_at: event.target.value })} /></label>
            <label className="space-y-1 text-xs text-muted-foreground sm:col-span-2">Description<textarea className="min-h-24 w-full rounded-md border bg-background p-3 text-sm" maxLength={3000} value={incident.description} onChange={(event) => setIncident({ ...incident, description: event.target.value })} /></label>
            <label className="space-y-1 text-xs text-muted-foreground sm:col-span-2">Action taken<textarea className="min-h-20 w-full rounded-md border bg-background p-3 text-sm" maxLength={3000} value={incident.action_taken} onChange={(event) => setIncident({ ...incident, action_taken: event.target.value })} /></label>
          </div><Button onClick={saveIncident} disabled={saving || !incident.student_id || !incident.category.trim() || !incident.description.trim()}>{saving && <Loader2 className="mr-2 h-4 w-4 animate-spin" />}Save incident</Button><p className="text-xs text-muted-foreground">Incident records are restricted to authorised boarding staff, Principal and Admin.</p></section>
          <section className="surface divide-y p-4"><h2 className="mb-3 font-heading text-sm font-semibold">Recent welfare records</h2>{incidents.length ? incidents.map((row) => <div key={row.id} className="py-3"><p className="font-medium">{row.student_name} · {row.category} · {new Date(row.occurred_at).toLocaleString()}</p><p className="mt-1 whitespace-pre-wrap text-sm">{row.description}</p>{row.action_taken && <p className="mt-1 text-xs text-muted-foreground">Action: {row.action_taken}</p>}</div>) : <p className="text-sm text-muted-foreground">No incident records.</p>}</section>
        </TabsContent>
      </Tabs>
    )}
  </AppShell>;
}

function Summary({ label, value }) {
  return <div className="surface p-4"><p className="text-[11px] uppercase text-muted-foreground">{label}</p><p className="mt-1 text-xl font-semibold">{value}</p></div>;
}
