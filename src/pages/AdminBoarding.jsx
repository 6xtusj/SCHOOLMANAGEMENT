import { useCallback, useEffect, useState } from 'react';
import { base44 } from '@/api/base44Client';
import AppShell from '@/components/AppShell';
import PageHeader from '@/components/PageHeader';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Label } from '@/components/ui/label';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select';
import { getSchoolSettings } from '@/lib/schoolSettings';
import { items } from '@/lib/school';
import { useAuth } from '@/lib/AuthContext';
import { Loader2 } from 'lucide-react';

export default function AdminBoarding() {
  const { user } = useAuth();
  const [settings, setSettings] = useState({});
  const [houses, setHouses] = useState([]);
  const [rooms, setRooms] = useState([]);
  const [overview, setOverview] = useState(null);
  const [staff, setStaff] = useState([]);
  const [houseForm, setHouseForm] = useState({ name: '', gender: 'Mixed', capacity: '', warden_id: '' });
  const [roomForm, setRoomForm] = useState({ house_id: '', name: '', capacity: '', bed_labels: '' });
  const [busy, setBusy] = useState(false);
  const [loading, setLoading] = useState(true);
  const [message, setMessage] = useState('');
  const isAdmin = user?.role === 'admin';
  const enabled = ['boarding_only','day_boarding'].includes(settings.boarding_mode);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const [cfg, houseRows, roomRows, boardData] = await Promise.all([
        getSchoolSettings(true),
        base44.entities.BoardingHouse.list({ sort: 'name', limit: 200 }),
        base44.entities.BoardingRoom.list({ sort: 'name', limit: 500 }),
        fetch('/api/boarding/overview', { credentials: 'same-origin' }).then(async (response) => {
          const data = await response.json().catch(() => ({}));
          if (!response.ok && response.status !== 409) throw new Error(data.error || 'Could not load boarding data.');
          return response.ok ? data : null;
        }),
      ]);
      setSettings(cfg);
      setHouses(items(houseRows));
      setRooms(items(roomRows));
      setOverview(boardData);
      setStaff(boardData?.staff || []);
      setRoomForm((current) => ({ ...current, house_id: current.house_id || items(houseRows)[0]?.id || '' }));
      setMessage('');
    } catch (error) {
      setMessage(error.message || 'Boarding data could not be loaded.');
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => { load(); }, [load]);

  const saveHouse = async () => {
    setBusy(true); setMessage('');
    try {
      const warden = staff.find((member) => member.id === houseForm.warden_id);
      await base44.entities.BoardingHouse.create({
        name: houseForm.name.trim(),
        gender: houseForm.gender,
        capacity: houseForm.capacity ? Number(houseForm.capacity) : undefined,
        warden_id: houseForm.warden_id,
        warden_name: warden?.full_name || '',
        active: true,
      });
      setHouseForm({ name: '', gender: 'Mixed', capacity: '', warden_id: '' });
      setMessage('Boarding house created.');
      await load();
    } catch (error) { setMessage(error.message || 'Could not create boarding house.'); }
    finally { setBusy(false); }
  };

  const saveRoom = async () => {
    setBusy(true); setMessage('');
    try {
      const bedLabels = roomForm.bed_labels.split(',').map((label) => label.trim()).filter(Boolean);
      await base44.entities.BoardingRoom.create({
        house_id: roomForm.house_id,
        name: roomForm.name.trim(),
        capacity: roomForm.capacity ? Number(roomForm.capacity) : undefined,
        bed_labels: bedLabels,
        active: true,
      });
      setRoomForm((current) => ({ ...current, name: '', capacity: '', bed_labels: '' }));
      setMessage('Room created.');
      await load();
    } catch (error) { setMessage(error.message || 'Could not create room.'); }
    finally { setBusy(false); }
  };

  return <AppShell role="admin">
    <PageHeader title="Boarding management" description="Configure houses, rooms and boarding staff. Student residence assignment is managed in each student record." />
    {message && <p className="mb-4 rounded-md border p-3 text-sm" role="status">{message}</p>}
    {!enabled ? <section className="surface space-y-3 p-5"><h2 className="font-heading font-semibold">Boarding is turned off</h2><p className="text-sm text-muted-foreground">Select Boarding school only or Day and boarding students in School Settings, then return here to configure residence.</p><Button asChild><a href="/admin/settings">Open School Settings</a></Button></section> : loading ? <p className="py-10 text-sm text-muted-foreground"><Loader2 className="mr-2 inline h-4 w-4 animate-spin" />Loading boarding setup…</p> : <>
      <div className="mb-5 grid gap-3 sm:grid-cols-3">
        <Summary label="Active boarders" value={overview?.students?.length || 0} />
        <Summary label="Boarding houses" value={houses.length} />
        <Summary label="Rooms" value={rooms.length} />
      </div>
      {isAdmin ? <>
        <div className="grid gap-5 lg:grid-cols-2">
          <section className="surface space-y-3 p-4">
            <h2 className="font-heading text-sm font-semibold">Add boarding house</h2>
            <Field label="House name"><Input value={houseForm.name} onChange={(event) => setHouseForm({ ...houseForm, name: event.target.value })} /></Field>
            <Field label="House assignment"><Select value={houseForm.gender} onValueChange={(gender) => setHouseForm({ ...houseForm, gender })}><SelectTrigger><SelectValue /></SelectTrigger><SelectContent><SelectItem value="Male">Male students</SelectItem><SelectItem value="Female">Female students</SelectItem><SelectItem value="Mixed">Mixed</SelectItem></SelectContent></Select></Field>
            <Field label="Capacity (optional)"><Input type="number" min="1" value={houseForm.capacity} onChange={(event) => setHouseForm({ ...houseForm, capacity: event.target.value })} /></Field>
            <Field label="Warden / Matron"><Select value={houseForm.warden_id || 'none'} onValueChange={(warden_id) => setHouseForm({ ...houseForm, warden_id: warden_id === 'none' ? '' : warden_id })}><SelectTrigger><SelectValue placeholder="Assign a boarding staff member" /></SelectTrigger><SelectContent><SelectItem value="none">Not assigned</SelectItem>{staff.map((member) => <SelectItem key={member.id} value={member.id}>{member.full_name || member.email} · {member.role}</SelectItem>)}</SelectContent></Select></Field>
            <Button onClick={saveHouse} disabled={busy || !houseForm.name.trim()}>{busy && <Loader2 className="mr-2 h-4 w-4 animate-spin" />}Create house</Button>
          </section>
          <section className="surface space-y-3 p-4">
            <h2 className="font-heading text-sm font-semibold">Add room / dormitory</h2>
            <Field label="House"><Select value={roomForm.house_id || 'none'} onValueChange={(house_id) => setRoomForm({ ...roomForm, house_id: house_id === 'none' ? '' : house_id })}><SelectTrigger><SelectValue placeholder="Choose a house" /></SelectTrigger><SelectContent><SelectItem value="none">Choose a house</SelectItem>{houses.map((house) => <SelectItem key={house.id} value={house.id}>{house.name}</SelectItem>)}</SelectContent></Select></Field>
            <Field label="Room name"><Input value={roomForm.name} onChange={(event) => setRoomForm({ ...roomForm, name: event.target.value })} /></Field>
            <Field label="Capacity (optional)"><Input type="number" min="1" value={roomForm.capacity} onChange={(event) => setRoomForm({ ...roomForm, capacity: event.target.value })} /></Field>
            <Field label="Bed labels (comma-separated, optional)"><Input value={roomForm.bed_labels} onChange={(event) => setRoomForm({ ...roomForm, bed_labels: event.target.value })} placeholder="A1, A2, A3" /></Field>
            <Button onClick={saveRoom} disabled={busy || !roomForm.house_id || !roomForm.name.trim()}>{busy && <Loader2 className="mr-2 h-4 w-4 animate-spin" />}Create room</Button>
          </section>
        </div>
      </> : <p className="surface mb-5 p-4 text-sm text-muted-foreground">You can see current boarding capacity. Only the school Admin can change house and room settings.</p>}

      <section className="surface mt-5 overflow-x-auto">
        <h2 className="p-4 font-heading text-sm font-semibold">Houses, rooms and capacity</h2>
        <table className="w-full text-sm"><thead><tr className="border-y text-[11px] uppercase text-muted-foreground"><th className="p-3 text-left">House</th><th className="p-3 text-left">Students</th><th className="p-3 text-left">Room</th><th className="p-3 text-left">Occupancy</th><th className="p-3 text-left">Warden / Matron</th></tr></thead>
          <tbody>{houses.flatMap((house) => {
            const houseRooms = rooms.filter((room) => room.house_id === house.id);
            return (houseRooms.length ? houseRooms : [null]).map((room, index) => {
              const roomData = overview?.rooms?.find((item) => item.id === room?.id);
              return <tr key={`${house.id}-${room?.id || 'empty'}`} className="border-b last:border-0"><td className="p-3">{index === 0 ? house.name : ''}</td><td className="p-3">{index === 0 ? house.gender || 'Mixed' : ''}</td><td className="p-3">{room?.name || 'No rooms configured'}</td><td className="p-3">{room ? `${roomData?.occupancy || 0} / ${room.capacity || '—'}` : '—'}</td><td className="p-3">{index === 0 ? house.warden_name || 'Unassigned' : ''}</td></tr>;
            });
          })}{!houses.length && <tr><td className="p-4 text-center text-muted-foreground" colSpan={5}>No boarding houses have been created.</td></tr>}</tbody>
        </table>
      </section>
      <section className="surface mt-5 overflow-x-auto">
        <h2 className="p-4 font-heading text-sm font-semibold">Boarder roster</h2>
        <table className="w-full text-sm"><thead><tr className="border-y text-[11px] uppercase text-muted-foreground"><th className="p-3 text-left">Student</th><th className="p-3 text-left">Class</th><th className="p-3 text-left">House</th><th className="p-3 text-left">Room / bed</th></tr></thead><tbody>
          {(overview?.students || []).map((student) => <tr key={student.id} className="border-b last:border-0"><td className="p-3 font-medium">{student.full_name}</td><td className="p-3">{student.class_arm_name || student.level}</td><td className="p-3">{houses.find((house) => house.id === student.boarding_house_id)?.name || 'Not assigned'}</td><td className="p-3">{rooms.find((room) => room.id === student.boarding_room_id)?.name || 'No room'}{student.boarding_bed ? ` · ${student.boarding_bed}` : ''}</td></tr>)}
          {!overview?.students?.length && <tr><td className="p-4 text-center text-muted-foreground" colSpan={4}>No active boarders are enrolled yet.</td></tr>}
        </tbody></table>
      </section>
    </>}
  </AppShell>;
}

function Summary({ label, value }) {
  return <div className="surface p-4"><p className="text-[11px] uppercase text-muted-foreground">{label}</p><p className="mt-1 text-xl font-semibold">{value}</p></div>;
}

function Field({ label, children }) {
  return <div className="space-y-1.5"><Label className="text-xs text-muted-foreground">{label}</Label>{children}</div>;
}
