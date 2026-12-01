import { useEffect, useMemo, useState } from 'react';
import { base44 } from '@/api/base44Client';
import AppShell from '@/components/AppShell';
import PageHeader from '@/components/PageHeader';
import EmptyState from '@/components/EmptyState';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Label } from '@/components/ui/label';
import { Badge } from '@/components/ui/badge';
import { Dialog, DialogContent, DialogHeader, DialogTitle } from '@/components/ui/dialog';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select';
import { items, LEVELS, sortArms, today } from '@/lib/school';
import { getSchoolSettings } from '@/lib/schoolSettings';
import CsvImportExport from '@/components/admin/CsvImportExport';
import { Plus, Pencil, Trash2, Search, GraduationCap, Loader2 } from 'lucide-react';

const blank = {
  full_name: '', gender: 'Male', date_of_birth: '', level: 'JSS 1', class_arm_id: '',
  guardian_name: '', guardian_phone: '', guardian_email: '', user_email: '',
  address: '', status: 'Active', admission_date: today(),
};

export default function AdminStudents() {
  const [students, setStudents] = useState([]);
  const [arms, setArms] = useState([]);
  const [loading, setLoading] = useState(true);
  const [search, setSearch] = useState('');
  const [levelFilter, setLevelFilter] = useState('all');
  const [classFilter, setClassFilter] = useState('all');
  const [statusFilter, setStatusFilter] = useState('all');
  const [open, setOpen] = useState(false);
  const [editing, setEditing] = useState(null);
  const [form, setForm] = useState(blank);
  const [saving, setSaving] = useState(false);
  const [boardingMode, setBoardingMode] = useState('day_only');
  const [boardingHouses, setBoardingHouses] = useState([]);
  const [boardingRooms, setBoardingRooms] = useState([]);

  const load = async () => {
    const [s, a, settings, houses, rooms] = await Promise.all([
      base44.entities.Student.list({ sort: 'full_name', limit: 500 }),
      base44.entities.ClassArm.list({ sort: 'order', limit: 200 }),
      getSchoolSettings(),
      base44.entities.BoardingHouse.list({ sort: 'name', limit: 200 }),
      base44.entities.BoardingRoom.list({ sort: 'name', limit: 500 }),
    ]);
    setStudents(items(s));
    setArms(sortArms(items(a).filter((x) => x.active)));
    setBoardingMode(settings.boarding_mode || 'day_only');
    setBoardingHouses(items(houses).filter((house) => house.active !== false));
    setBoardingRooms(items(rooms).filter((room) => room.active !== false));
    setLoading(false);
  };

  useEffect(() => { load(); }, []);

  const filtered = useMemo(() => {
    const term = search.trim().toLowerCase();
    return students.filter((s) => {
      const matchesLevel = levelFilter === 'all' || s.level === levelFilter;
      const matchesClass = classFilter === 'all' || s.class_arm_id === classFilter;
      const matchesStatus = statusFilter === 'all' || s.status === statusFilter;
      const matchesTerm = !term ||
        [s.full_name, s.admission_no, s.guardian_name, s.guardian_phone, s.guardian_email, s.user_email, s.student_email].some((v) => String(v || '').toLowerCase().includes(term));
      return matchesLevel && matchesClass && matchesStatus && matchesTerm;
    });
  }, [students, search, levelFilter, classFilter, statusFilter]);

  const openNew = () => {
    setEditing(null);
    setForm({ ...blank, boarding_status: boardingMode === 'boarding_only' ? 'boarder' : 'day' });
    setOpen(true);
  };

  const openEdit = (student) => {
    setEditing(student);
    setForm({ ...blank, boarding_status: boardingMode === 'boarding_only' ? 'boarder' : 'day', ...student });
    setOpen(true);
  };

  const set = (key) => (e) => setForm((f) => ({ ...f, [key]: e?.target ? e.target.value : e }));

  const setArm = (armId) => {
    const arm = arms.find((a) => a.id === armId);
    setForm((f) => ({
      ...f,
      class_arm_id: armId,
      class_arm_name: arm?.display_name || '',
      level: arm?.level || f.level,
      track: arm?.track || '',
    }));
  };

  const save = async () => {
    if (!form.full_name.trim()) return;
    setSaving(true);
    const payload = { ...form };
    delete payload.id;
    delete payload.created_date;
    delete payload.updated_date;
    delete payload.created_by;
    delete payload.created_by_id;
    if (!payload.track) payload.track = '';
    if (editing) {
      await base44.entities.Student.update(editing.id, payload);
    } else {
      // The backend allocates the next yearly registration number transactionally.
      await base44.entities.Student.create(payload);
    }
    setSaving(false);
    setOpen(false);
    load();
  };

  const remove = async (student) => {
    if (!window.confirm(`Remove ${student.full_name} from the register?`)) return;
    await base44.entities.Student.delete(student.id);
    load();
  };

  return (
    <AppShell role="admin">
      <PageHeader
        title="Students"
        description="Admissions register, class placement and guardian contacts."
        actions={
          <Button onClick={openNew} className="gap-2"><Plus className="h-4 w-4" /> Admit student</Button>
        }
      />

      <CsvImportExport entity="Student" onComplete={load} />

      <div className="mb-4 flex flex-col gap-2 xl:flex-row">
        <div className="relative flex-1">
          <Search className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-muted-foreground" />
          <Input value={search} onChange={(e) => setSearch(e.target.value)} placeholder="Search name, admission number, email or guardian" className="pl-9" />
        </div>
        <Select value={levelFilter} onValueChange={setLevelFilter}>
          <SelectTrigger className="w-full sm:w-44"><SelectValue placeholder="All levels" /></SelectTrigger>
          <SelectContent>
            <SelectItem value="all">All levels</SelectItem>
            {LEVELS.map((l) => <SelectItem key={l} value={l}>{l}</SelectItem>)}
          </SelectContent>
        </Select>
        <Select value={classFilter} onValueChange={setClassFilter}>
          <SelectTrigger className="w-full sm:w-48"><SelectValue placeholder="All class arms" /></SelectTrigger>
          <SelectContent><SelectItem value="all">All class arms</SelectItem>{arms.map((a) => <SelectItem key={a.id} value={a.id}>{a.display_name}</SelectItem>)}</SelectContent>
        </Select>
        <Select value={statusFilter} onValueChange={setStatusFilter}>
          <SelectTrigger className="w-full sm:w-40"><SelectValue placeholder="All statuses" /></SelectTrigger>
          <SelectContent><SelectItem value="all">All statuses</SelectItem>{['Active', 'Graduated', 'Withdrawn', 'Suspended'].map((status) => <SelectItem key={status} value={status}>{status}</SelectItem>)}</SelectContent>
        </Select>
      </div>

      {loading ? (
        <div className="flex items-center gap-2 py-10 text-sm text-muted-foreground"><Loader2 className="h-4 w-4 animate-spin" /> Loading students…</div>
      ) : filtered.length ? (
        <div className="surface overflow-hidden">
          <div className="overflow-x-auto">
            <table className="w-full text-sm">
              <thead>
                <tr className="border-b border-border text-[11px] uppercase tracking-wide text-muted-foreground">
                  <th className="px-4 py-3 text-left font-medium">Student</th>
                  <th className="px-4 py-3 text-left font-medium">Class</th>
                  <th className="px-4 py-3 text-left font-medium">Guardian</th>
                  <th className="px-4 py-3 text-left font-medium">Status</th>
                  <th className="px-4 py-3 text-right font-medium">Actions</th>
                </tr>
              </thead>
              <tbody>
                {filtered.map((s) => (
                  <tr key={s.id} className="border-b border-border/60 last:border-0 hover:bg-muted/40">
                    <td className="px-4 py-3">
                      <p className="font-medium">{s.full_name}</p>
                      <p className="text-xs text-muted-foreground">{s.admission_no}</p>
                    </td>
                    <td className="px-4 py-3">
                      <p>{s.class_arm_name || '—'}</p>
                      <p className="text-xs text-muted-foreground">{s.track || s.level}</p>
                    </td>
                    <td className="px-4 py-3">
                      <p>{s.guardian_name || '—'}</p>
                      <p className="text-xs text-muted-foreground">{s.guardian_phone || s.guardian_email || ''}</p>
                    </td>
                    <td className="px-4 py-3">
                      <Badge variant={s.status === 'Active' ? 'default' : 'secondary'} className="text-[11px]">{s.status}</Badge>
                      {boardingMode !== 'day_only' && <Badge className="ml-2 text-[10px]" variant="outline">{boardingMode === 'boarding_only' || s.boarding_status === 'boarder' ? 'Boarder' : 'Day student'}</Badge>}
                    </td>
                    <td className="px-4 py-3">
                      <div className="flex justify-end gap-1">
                        <Button variant="ghost" size="icon" onClick={() => openEdit(s)}><Pencil className="h-4 w-4" /></Button>
                        <Button variant="ghost" size="icon" onClick={() => remove(s)}><Trash2 className="h-4 w-4 text-destructive" /></Button>
                      </div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      ) : (
        <EmptyState icon={GraduationCap} title="No students match this view" description="Adjust the search or admit a new student to get started." action={<Button onClick={openNew}>Admit student</Button>} />
      )}

      <Dialog open={open} onOpenChange={setOpen}>
        <DialogContent className="max-h-[90vh] overflow-y-auto sm:max-w-2xl">
          <DialogHeader><DialogTitle>{editing ? 'Edit student record' : 'Admit a new student'}</DialogTitle></DialogHeader>
          <div className="grid gap-4 sm:grid-cols-2">
            <Field label="Full name"><Input value={form.full_name} onChange={set('full_name')} placeholder="Surname first name" /></Field>
            <Field label="Gender">
              <Select value={form.gender} onValueChange={set('gender')}>
                <SelectTrigger><SelectValue /></SelectTrigger>
                <SelectContent><SelectItem value="Male">Male</SelectItem><SelectItem value="Female">Female</SelectItem></SelectContent>
              </Select>
            </Field>
            <Field label="Date of birth"><Input type="date" value={form.date_of_birth || ''} onChange={set('date_of_birth')} /></Field>
            <Field label="Admission date"><Input type="date" value={form.admission_date || ''} onChange={set('admission_date')} /></Field>
            <Field label="Class arm">
              <Select value={form.class_arm_id || 'none'} onValueChange={(v) => setArm(v === 'none' ? '' : v)}>
                <SelectTrigger><SelectValue placeholder="Choose a class arm" /></SelectTrigger>
                <SelectContent>
                  <SelectItem value="none">Not placed yet</SelectItem>
                  {arms.map((a) => <SelectItem key={a.id} value={a.id}>{a.display_name}</SelectItem>)}
                </SelectContent>
              </Select>
            </Field>
            <Field label="Status">
              <Select value={form.status} onValueChange={set('status')}>
                <SelectTrigger><SelectValue /></SelectTrigger>
                <SelectContent>
                  {['Active', 'Graduated', 'Withdrawn', 'Suspended'].map((s) => <SelectItem key={s} value={s}>{s}</SelectItem>)}
                </SelectContent>
              </Select>
            </Field>
            {boardingMode !== 'day_only' && <>
              <Field label="Residence status">
                {boardingMode === 'boarding_only'
                  ? <p className="rounded-md border px-3 py-2 text-sm">Boarder (boarding-only school)</p>
                  : <Select value={form.boarding_status || 'day'} onValueChange={(boarding_status) => setForm((current) => ({ ...current, boarding_status, ...(boarding_status === 'day' ? { boarding_house_id: '', boarding_room_id: '', boarding_bed: '' } : {}) }))}>
                    <SelectTrigger><SelectValue /></SelectTrigger>
                    <SelectContent><SelectItem value="day">Day student</SelectItem><SelectItem value="boarder">Boarder</SelectItem></SelectContent>
                  </Select>}
              </Field>
              {(boardingMode === 'boarding_only' || form.boarding_status === 'boarder') && <>
                <Field label="Boarding house">
                  <Select value={form.boarding_house_id || 'none'} onValueChange={(value) => setForm((current) => ({ ...current, boarding_house_id: value === 'none' ? '' : value, boarding_room_id: '', boarding_bed: '' }))}>
                    <SelectTrigger><SelectValue placeholder="Choose a house" /></SelectTrigger>
                    <SelectContent><SelectItem value="none">Not assigned</SelectItem>{boardingHouses.map((house) => <SelectItem key={house.id} value={house.id}>{house.name}</SelectItem>)}</SelectContent>
                  </Select>
                </Field>
                <Field label="Room">
                  <Select value={form.boarding_room_id || 'none'} onValueChange={(value) => setForm((current) => ({ ...current, boarding_room_id: value === 'none' ? '' : value, boarding_bed: '' }))}>
                    <SelectTrigger><SelectValue placeholder="Choose a room" /></SelectTrigger>
                    <SelectContent><SelectItem value="none">Not assigned</SelectItem>{boardingRooms.filter((room) => room.house_id === form.boarding_house_id).map((room) => <SelectItem key={room.id} value={room.id}>{room.name}</SelectItem>)}</SelectContent>
                  </Select>
                </Field>
                <Field label="Bed label"><Input value={form.boarding_bed || ''} onChange={set('boarding_bed')} placeholder="e.g. Bed 12" /></Field>
              </>}
            </>}
            <Field label="Guardian name"><Input value={form.guardian_name || ''} onChange={set('guardian_name')} /></Field>
            <Field label="Guardian phone"><Input value={form.guardian_phone || ''} onChange={set('guardian_phone')} /></Field>
            <Field label="Guardian email (links the parent portal)"><Input type="email" value={form.guardian_email || ''} onChange={set('guardian_email')} placeholder="parent@email.com" /></Field>
            <Field label="Student portal email"><Input type="email" value={form.user_email || ''} onChange={set('user_email')} placeholder="student@email.com" /></Field>
            <div className="sm:col-span-2">
              <Field label="Home address"><Input value={form.address || ''} onChange={set('address')} /></Field>
            </div>
          </div>
          <div className="flex justify-end gap-2 pt-2">
            <Button variant="outline" onClick={() => setOpen(false)}>Cancel</Button>
            <Button onClick={save} disabled={saving || !form.full_name.trim()}>
              {saving && <Loader2 className="mr-2 h-4 w-4 animate-spin" />}
              {editing ? 'Save changes' : 'Admit student'}
            </Button>
          </div>
        </DialogContent>
      </Dialog>
    </AppShell>
  );
}

function Field({ label, children }) {
  return (
    <div className="space-y-1.5">
      <Label className="text-xs font-medium text-muted-foreground">{label}</Label>
      {children}
    </div>
  );
}