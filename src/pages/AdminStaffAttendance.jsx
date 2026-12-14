import { useEffect, useState } from 'react';
import AppShell from '@/components/AppShell';
import PageHeader from '@/components/PageHeader';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Badge } from '@/components/ui/badge';
import { items, today } from '@/lib/school';
import { base44 } from '@/api/base44Client';
import { Check, Loader2 } from 'lucide-react';

const STATUSES = ['Present', 'Absent', 'Late', 'Excused'];

async function staffAttendance(date, body) {
  let csrfToken = document.cookie.split('; ').find((cookie) => cookie.startsWith('school_csrf_token='))?.slice('school_csrf_token='.length) || '';
  if (body && !csrfToken) {
    const tokenResponse = await fetch('/api/security/csrf', { credentials: 'same-origin' });
    const tokenData = await tokenResponse.json().catch(() => ({}));
    if (!tokenResponse.ok || !tokenData.csrf_token) {
      throw new Error(`Could not establish a secure session (HTTP ${tokenResponse.status}). Refresh the page and try again.`);
    }
    csrfToken = tokenData.csrf_token;
  }
  const response = await fetch(`/api/workflows/staff-attendance${date ? `?date=${encodeURIComponent(date)}` : ''}`, {
    method: body ? 'POST' : 'GET', credentials: 'same-origin',
    headers: body ? { 'Content-Type': 'application/json', 'X-CSRF-Token': csrfToken } : undefined,
    body: body ? JSON.stringify(body) : undefined,
  });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.error || `Staff attendance request failed (HTTP ${response.status}).`);
  return data;
}

export default function AdminStaffAttendance() {
  const [staff, setStaff] = useState([]);
  const [date, setDate] = useState(today());
  const [records, setRecords] = useState([]);
  const [busyId, setBusyId] = useState('');
  const [message, setMessage] = useState('');

  const load = async () => {
    const [staffResponse, attendanceResponse] = await Promise.all([
      base44.entities.StaffProfile.list({ sort: 'full_name', limit: 1000 }),
      staffAttendance(date),
    ]);
    const rows = items(attendanceResponse);
    setStaff(items(staffResponse).filter((member) => member.active !== false));
    setRecords(rows);
  };

  useEffect(() => { load().catch((error) => setMessage(error.message)); }, [date]);

  const checkIn = async (member) => {
    setBusyId(member.id); setMessage('');
    try {
      let csrfToken = document.cookie.split('; ').find((cookie) => cookie.startsWith('school_csrf_token='))?.slice('school_csrf_token='.length) || '';
      if (!csrfToken) {
        const tokenResponse = await fetch('/api/security/csrf', { credentials: 'same-origin' });
        const tokenData = await tokenResponse.json().catch(() => ({}));
        if (!tokenResponse.ok || !tokenData.csrf_token) throw new Error('Could not establish a secure session. Refresh and try again.');
        csrfToken = tokenData.csrf_token;
      }
      const response = await fetch('/api/workflows/staff-attendance/check-in', {
        method: 'POST',
        credentials: 'same-origin',
        headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': csrfToken },
        body: JSON.stringify({
          staff_id: member.id,
          staff_name: member.full_name || member.name || member.email || member.id,
          attendance_date: date,
        }),
      });
      const data = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(data.error || 'Staff could not be checked in.');
      await load();
      setMessage(data.already_checked_in
        ? `${member.full_name || 'Staff member'} is already signed present.`
        : `${member.full_name || 'Staff member'} signed present at ${formatTime(data.arrival_time)}.`);
    } catch (error) { setMessage(error.message); }
    finally { setBusyId(''); }
  };

  const setStatus = async (member, status) => {
    setBusyId(member.id); setMessage('');
    try {
      await staffAttendance('', {
        staff_id: member.id,
        staff_name: member.full_name || member.name || member.email || member.id,
        attendance_date: date,
        status,
      });
      await load();
      setMessage(`${member.full_name || 'Staff member'} marked ${status.toLowerCase()}.`);
    } catch (error) { setMessage(error.message); }
    finally { setBusyId(''); }
  };

  const recordById = Object.fromEntries(records.map((row) => [row.staff_id, row]));
  const formatTime = (value) => {
    if (!value) return '—';
    if (/^\d{2}:\d{2}/.test(value)) return value.slice(0, 8);
    const parsed = new Date(value);
    return Number.isNaN(parsed.getTime()) ? value : parsed.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' });
  };

  const count = (status) => records.filter((row) => row.status === status).length;

  return <AppShell role="admin">
    <PageHeader title="Staff attendance" description="Each staff member signs in individually when they arrive. The exact sign-in time is recorded immediately." />
    {message && <p role="status" className="surface mb-4 p-3 text-sm">{message}</p>}
    <div className="surface mb-4 flex flex-wrap items-center gap-2 p-4">
      <label className="space-y-1 text-xs"><span className="text-muted-foreground">Attendance date</span><Input type="date" value={date} onChange={(event) => setDate(event.target.value)} /></label>
      {STATUSES.map((status) => <Badge key={status} variant="outline">{status} {count(status)}</Badge>)}
    </div>
    <div className="surface divide-y divide-border">
      {staff.map((member) => {
        const record = recordById[member.id];
        return <div key={member.id} className="flex flex-wrap items-center justify-between gap-3 px-4 py-3">
          <div className="min-w-48">
            <p className="text-sm font-medium">{member.full_name || member.name || 'Staff member'}</p>
            <p className="text-xs text-muted-foreground">{member.email || member.staff_id || member.role || ''}</p>
            {record?.arrival_time && <p className="mt-1 text-xs text-success">Signed at {formatTime(record.arrival_time)}</p>}
          </div>
          <div className="flex flex-wrap items-center gap-2">
            {record && <Badge variant={record.status === 'Present' ? 'default' : 'outline'}>{record.status}</Badge>}
            <Button
              size="sm"
              disabled={busyId === member.id || record?.status === 'Present'}
              onClick={() => checkIn(member)}
            >
              {busyId === member.id ? <Loader2 className="mr-2 h-4 w-4 animate-spin" /> : <Check className="mr-2 h-4 w-4" />}
              {record?.status === 'Present' ? 'Signed present' : 'Sign present'}
            </Button>
            <select
              aria-label={`Change attendance for ${member.full_name || member.name || 'staff member'}`}
              className="h-9 rounded-md border border-input bg-background px-2 text-sm"
              value=""
              disabled={busyId === member.id}
              onChange={(event) => event.target.value && setStatus(member, event.target.value)}
            >
              <option value="">More status</option>
              {STATUSES.filter((status) => status !== 'Present').map((status) => <option key={status} value={status}>{status}</option>)}
            </select>
          </div>
        </div>;
      })}
      {!staff.length && <p className="px-4 py-8 text-center text-sm text-muted-foreground">No active staff profiles are available.</p>}
    </div>
    <div className="mt-4 text-xs text-muted-foreground">
      Each sign-in is timestamped and saved immediately. A staff member can only be signed present once for this date.
    </div>
  </AppShell>;
}