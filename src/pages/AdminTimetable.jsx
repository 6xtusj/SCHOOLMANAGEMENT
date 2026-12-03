import { useEffect, useMemo, useState } from 'react';
import { base44 } from '@/api/base44Client';
import AppShell from '@/components/AppShell';
import PageHeader from '@/components/PageHeader';
import EmptyState from '@/components/EmptyState';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Label } from '@/components/ui/label';
import { Dialog, DialogContent, DialogHeader, DialogTitle } from '@/components/ui/dialog';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select';
import { useToast } from '@/components/ui/use-toast';
import { DAYS, items, sortArms, subjectAvailableForArm } from '@/lib/school';
import { Plus, CalendarDays, Loader2, Printer, Pencil } from 'lucide-react';

const blank = { day: 'Monday', start_time: '08:00', end_time: '08:40', subjectId: '', teacherEmail: '', room: '' };
const defaultTimetableSettings = {
  school_opening_time: '08:00',
  school_closing_time: '16:00',
  lesson_duration_minutes: 40,
  break_enabled: false,
  break_name: 'Break',
  break_start_time: '10:00',
  break_end_time: '10:30',
};

function addMinutesToClock(value, minutes) {
  const [hours, mins] = value.split(':').map(Number);
  const total = hours * 60 + mins + minutes;
  if (!Number.isFinite(total) || total >= 24 * 60) return value;
  return `${String(Math.floor(total / 60)).padStart(2, '0')}:${String(total % 60).padStart(2, '0')}`;
}

export default function AdminTimetable() {
  const { toast } = useToast();
  const [arms, setArms] = useState([]);
  const [armId, setArmId] = useState('');
  const [entries, setEntries] = useState([]);
  const [subjects, setSubjects] = useState([]);
  const [assignments, setAssignments] = useState([]);
  const [staff, setStaff] = useState([]);
  const [open, setOpen] = useState(false);
  const [form, setForm] = useState(blank);
  const [editingId, setEditingId] = useState('');
  const [saving, setSaving] = useState(false);
  const [settings, setSettings] = useState(defaultTimetableSettings);
  const [settingsId, setSettingsId] = useState('');
  const [savingSettings, setSavingSettings] = useState(false);

  const loadEntries = async () => {
    const res = await base44.entities.TimetableEntry.list({ sort: 'start_time', limit: 500 });
    setEntries(items(res));
  };

  useEffect(() => {
    (async () => {
      const [a, s, asg, st, schoolSettings] = await Promise.all([
        base44.entities.ClassArm.list({ sort: 'order', limit: 200 }),
        base44.entities.Subject.list({ sort: 'name', limit: 300 }),
        base44.entities.Assignment.list({ limit: 500 }),
        base44.entities.StaffProfile.list({ sort: 'full_name', limit: 200 }),
        base44.entities.SchoolSettings.list({ sort: '-updated_date', limit: 1 }),
      ]);
      const savedSettings = items(schoolSettings)[0] || {};
      const activeArms = sortArms(items(a).filter((x) => x.active));
      setArms(activeArms);
      setArmId(activeArms[0]?.id || '');
      setSubjects(items(s));
      setAssignments(items(asg));
      setStaff(items(st).filter((x) => x.active));
      setSettingsId(savedSettings.id || '');
      setSettings({ ...defaultTimetableSettings, ...savedSettings, break_enabled: savedSettings.break_enabled === true || ['1', 'true', 'yes', 'on'].includes(String(savedSettings.break_enabled || '').toLowerCase()) });
      loadEntries();
    })();
  }, []);

  const arm = arms.find((a) => a.id === armId) || null;
  const armEntries = entries.filter((e) => e.class_arm_id === armId || (!e.class_arm_id && e.class_arm_name === arm?.display_name));

  const eligibleSubjects = useMemo(
    () => (arm ? subjects.filter((s) => s.active && subjectAvailableForArm(s, arm)) : []),
    [subjects, arm]
  );

  const teacherOptions = useMemo(() => {
    const ids = new Set(
      assignments
        .filter((a) => a.type === 'subject' && a.class_arm_id === armId && a.subject_id === form.subjectId)
        .map((a) => a.teacher_email)
    );
    return staff.filter((s) => ids.has(s.email));
  }, [assignments, armId, form.subjectId, staff]);

  const saveLesson = async () => {
    if (!arm) return;
    const subject = eligibleSubjects.find((s) => s.id === form.subjectId);
    if (!subject) {
      toast({ title: 'Choose the subject for this lesson', variant: 'destructive' });
      return;
    }
    if (form.start_time >= form.end_time) {
      toast({ title: 'The end time must be after the start time', variant: 'destructive' });
      return;
    }
    const overlaps = (a1, a2, b1, b2) => a1 < b2 && b1 < a2;

    const clashArm = armEntries.find((e) => e.id !== editingId && e.day === form.day && overlaps(form.start_time, form.end_time, e.start_time, e.end_time));
    if (clashArm) {
      toast({ title: 'This class arm already has a lesson then', description: `${clashArm.subject_name} ${clashArm.start_time}–${clashArm.end_time}`, variant: 'destructive' });
      return;
    }
    if (form.teacherEmail) {
      const clashTeacher = entries.find(
          (e) => e.id !== editingId && String(e.teacher_email || '').toLowerCase() === form.teacherEmail.toLowerCase() && e.day === form.day && overlaps(form.start_time, form.end_time, e.start_time, e.end_time)
      );
      if (clashTeacher) {
        toast({ title: 'That teacher is already teaching then', description: `${clashTeacher.subject_name} · ${clashTeacher.class_arm_name}`, variant: 'destructive' });
        return;
      }
    }
    if (form.room.trim()) {
      const clashRoom = entries.find(
        (e) => e.id !== editingId && String(e.room || '').trim().toLowerCase() === form.room.trim().toLowerCase() && e.day === form.day && overlaps(form.start_time, form.end_time, e.start_time, e.end_time)
      );
      if (clashRoom) {
        toast({ title: 'That room is already booked then', description: `${clashRoom.subject_name} · ${clashRoom.class_arm_name}`, variant: 'destructive' });
        return;
      }
    }

    const teacher = staff.find((s) => s.email === form.teacherEmail);
    setSaving(true);
    try {
      const lesson = {
        class_arm_id: arm.id,
        class_arm_name: arm.display_name,
        subject_id: subject.id,
        subject_name: subject.name,
        teacher_email: form.teacherEmail,
        teacher_name: teacher?.full_name || '',
        day: form.day,
        start_time: form.start_time,
        end_time: form.end_time,
        room: form.room,
      };
      const saved = editingId
        ? await base44.entities.TimetableEntry.update(editingId, lesson)
        : await base44.entities.TimetableEntry.create(lesson);
      setEntries((current) => [...current.filter((entry) => entry.id !== saved.id), { ...lesson, ...saved }]);
      setOpen(false);
      setForm(blank);
      setEditingId('');
      toast({ title: editingId ? 'Lesson updated' : 'Lesson added', description: 'Linked teachers and families were notified.' });
    } catch (error) {
      toast({ title: 'Could not save lesson', description: error.message, variant: 'destructive' });
    } finally {
      setSaving(false);
    }
  };

  const remove = async (entry) => {
    try {
      await base44.entities.TimetableEntry.delete(entry.id);
      setEntries((current) => current.filter((item) => item.id !== entry.id));
      toast({ title: 'Lesson removed', description: 'Linked teachers and families were notified.' });
    } catch (error) {
      toast({ title: 'Could not remove lesson', description: error.message, variant: 'destructive' });
    }
  };

  const saveSettings = async () => {
    setSavingSettings(true);
    try {
      const saved = settingsId
        ? await base44.entities.SchoolSettings.update(settingsId, settings)
        : await base44.entities.SchoolSettings.create(settings);
      setSettingsId(saved.id);
      toast({ title: 'Timetable settings saved', description: 'Scheduled teachers and families were notified.' });
    } catch (error) {
      toast({ title: 'Could not save timetable settings', description: error.message, variant: 'destructive' });
    } finally {
      setSavingSettings(false);
    }
  };

  const openAddDialog = () => {
    const start_time = settings.school_opening_time || blank.start_time;
    const lessonDuration = Number(settings.lesson_duration_minutes) || 40;
    setEditingId('');
    setForm({ ...blank, start_time, end_time: addMinutesToClock(start_time, lessonDuration) });
    setOpen(true);
  };

  const openEditDialog = (entry) => {
    setEditingId(entry.id);
    setForm({
      day: entry.day || blank.day,
      start_time: entry.start_time || blank.start_time,
      end_time: entry.end_time || blank.end_time,
      subjectId: entry.subject_id || '',
      teacherEmail: entry.teacher_email || '',
      room: entry.room || '',
    });
    setOpen(true);
  };

  return (
    <AppShell role="admin">
      <style>{`@media print {
        body * { visibility: hidden !important; }
        #admin-timetable-print, #admin-timetable-print * { visibility: visible !important; }
        #admin-timetable-print { position: absolute; inset: 0; width: 100%; }
        #admin-timetable-print .timetable-no-print { display: none !important; }
        #admin-timetable-print .timetable-print-class { display: block !important; }
        #admin-timetable-print .surface { box-shadow: none !important; }
      }
      .timetable-print-class { display: none; }`}</style>
      <div id="admin-timetable-print">
        <PageHeader
          title="Timetable"
          description="Weekly lesson schedule per class arm, with school hours and teacher, class and room conflict checks."
          actions={<div className="flex gap-2"><Button variant="outline" onClick={() => window.print()} className="timetable-no-print gap-2"><Printer className="h-4 w-4" /> Print</Button><Button onClick={openAddDialog} disabled={!arm} className="timetable-no-print gap-2"><Plus className="h-4 w-4" /> Add lesson</Button></div>}
        />

        <p className="timetable-print-class mb-3 text-sm font-semibold">Class arm: {arm?.display_name || 'Not selected'}</p>
        <section className="surface timetable-no-print mb-5 space-y-4 p-4">
          <div>
            <h2 className="text-sm font-semibold">School timetable settings</h2>
            <p className="text-xs text-muted-foreground">These shared hours and break times are enforced for all new and edited lessons.</p>
          </div>
          <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
            <div className="space-y-1.5"><Label className="text-xs text-muted-foreground">School opens</Label><Input type="time" value={settings.school_opening_time} onChange={(e) => setSettings({ ...settings, school_opening_time: e.target.value })} /></div>
            <div className="space-y-1.5"><Label className="text-xs text-muted-foreground">School closes</Label><Input type="time" value={settings.school_closing_time} onChange={(e) => setSettings({ ...settings, school_closing_time: e.target.value })} /></div>
            <div className="space-y-1.5"><Label className="text-xs text-muted-foreground">Lesson duration (minutes)</Label><Input type="number" min="10" max="240" step="5" value={settings.lesson_duration_minutes} onChange={(e) => setSettings({ ...settings, lesson_duration_minutes: e.target.value })} /></div>
            <label className="flex items-center gap-2 pt-6 text-sm"><input type="checkbox" checked={settings.break_enabled} onChange={(e) => setSettings({ ...settings, break_enabled: e.target.checked })} /> Enable school-wide break</label>
            <div className="space-y-1.5"><Label className="text-xs text-muted-foreground">Break name</Label><Input value={settings.break_name} onChange={(e) => setSettings({ ...settings, break_name: e.target.value })} disabled={!settings.break_enabled} /></div>
            <div className="space-y-1.5"><Label className="text-xs text-muted-foreground">Break starts</Label><Input type="time" value={settings.break_start_time} onChange={(e) => setSettings({ ...settings, break_start_time: e.target.value })} disabled={!settings.break_enabled} /></div>
            <div className="space-y-1.5"><Label className="text-xs text-muted-foreground">Break ends</Label><Input type="time" value={settings.break_end_time} onChange={(e) => setSettings({ ...settings, break_end_time: e.target.value })} disabled={!settings.break_enabled} /></div>
            <div className="flex items-end"><Button onClick={saveSettings} disabled={savingSettings}>{savingSettings && <Loader2 className="mr-2 h-4 w-4 animate-spin" />} Save school settings</Button></div>
          </div>
        </section>

        <div className="surface timetable-no-print mb-5 p-4">
          <div className="space-y-1.5">
            <label className="text-[11px] uppercase tracking-wide text-muted-foreground">Class arm</label>
            <Select value={armId || 'none'} onValueChange={setArmId}>
              <SelectTrigger className="w-56"><SelectValue placeholder="Choose arm" /></SelectTrigger>
              <SelectContent>
                <SelectItem value="none">Choose arm</SelectItem>
                {arms.map((a) => <SelectItem key={a.id} value={a.id}>{a.display_name}</SelectItem>)}
              </SelectContent>
            </Select>
          </div>
        </div>

        {settings.break_enabled && <p className="mb-3 rounded-md border border-primary/20 bg-primary/5 p-3 text-sm"><strong>{settings.break_name || 'Break'}:</strong> {settings.break_start_time}–{settings.break_end_time}</p>}

        {armEntries.length || arm ? (
          <div className="grid gap-3 md:grid-cols-5">
            {DAYS.map((day) => (
              <div key={day} className="surface p-3">
                <p className="mb-2 font-heading text-xs font-semibold uppercase tracking-wide text-muted-foreground">{day}</p>
                <div className="space-y-2">
                  {settings.break_enabled && <p className="rounded bg-muted p-2 text-[10px] font-medium text-muted-foreground">{settings.break_name || 'Break'} · {settings.break_start_time}–{settings.break_end_time}</p>}
                  {armEntries.filter((e) => e.day === day).map((e) => (
                    <div key={e.id} className="group rounded-lg border border-border bg-background/50 p-2">
                      <p className="text-xs font-semibold text-primary">{e.start_time}–{e.end_time}</p>
                      <p className="mt-1 text-sm font-medium leading-tight">{e.subject_name}</p>
                      <p className="text-[11px] text-muted-foreground">{e.teacher_name || 'No teacher'}</p>
                      {e.room && <p className="text-[11px] text-muted-foreground">{e.room}</p>}
                      <div className="timetable-no-print mt-2 flex gap-3 text-[11px]">
                        <button onClick={() => openEditDialog(e)} className="inline-flex items-center gap-1 text-primary"><Pencil className="h-3 w-3" /> Edit</button>
                        <button onClick={() => remove(e)} className="text-destructive">Remove</button>
                      </div>
                    </div>
                  ))}
                  {!armEntries.some((e) => e.day === day) && <p className="text-[11px] text-muted-foreground">No lessons</p>}
                </div>
              </div>
            ))}
          </div>
        ) : (
          <EmptyState icon={CalendarDays} title="No lessons scheduled" description="Choose a class arm and add its first lesson." />
        )}
      </div>

      <Dialog open={open} onOpenChange={setOpen}>
        <DialogContent className="sm:max-w-lg">
          <DialogHeader><DialogTitle>{editingId ? 'Edit lesson' : 'Add lesson'} · {arm?.display_name}</DialogTitle></DialogHeader>
          <div className="grid gap-3 sm:grid-cols-2">
            <div className="space-y-1.5">
              <Label className="text-xs text-muted-foreground">Day</Label>
              <Select value={form.day} onValueChange={(v) => setForm({ ...form, day: v })}>
                <SelectTrigger><SelectValue /></SelectTrigger>
                <SelectContent>{DAYS.map((d) => <SelectItem key={d} value={d}>{d}</SelectItem>)}</SelectContent>
              </Select>
            </div>
            <div className="space-y-1.5">
              <Label className="text-xs text-muted-foreground">Room (optional)</Label>
              <Input value={form.room} onChange={(e) => setForm({ ...form, room: e.target.value })} />
            </div>
            <div className="space-y-1.5">
              <Label className="text-xs text-muted-foreground">Start time</Label>
              <Input type="time" value={form.start_time} onChange={(e) => setForm({ ...form, start_time: e.target.value })} />
            </div>
            <div className="space-y-1.5">
              <Label className="text-xs text-muted-foreground">End time</Label>
              <Input type="time" value={form.end_time} onChange={(e) => setForm({ ...form, end_time: e.target.value })} />
            </div>
            <div className="space-y-1.5">
              <Label className="text-xs text-muted-foreground">Subject</Label>
              <Select value={form.subjectId || 'none'} onValueChange={(v) => setForm({ ...form, subjectId: v === 'none' ? '' : v, teacherEmail: '' })}>
                <SelectTrigger><SelectValue placeholder="Choose subject" /></SelectTrigger>
                <SelectContent>
                  <SelectItem value="none">Choose subject</SelectItem>
                  {eligibleSubjects.map((s) => <SelectItem key={s.id} value={s.id}>{s.name}</SelectItem>)}
                </SelectContent>
              </Select>
            </div>
            <div className="space-y-1.5">
              <Label className="text-xs text-muted-foreground">Teacher</Label>
              <Select value={form.teacherEmail || 'none'} onValueChange={(v) => setForm({ ...form, teacherEmail: v === 'none' ? '' : v })}>
                <SelectTrigger><SelectValue placeholder="Assigned teacher" /></SelectTrigger>
                <SelectContent>
                  <SelectItem value="none">No teacher</SelectItem>
                  {teacherOptions.map((s) => <SelectItem key={s.id} value={s.email}>{s.full_name}</SelectItem>)}
                </SelectContent>
              </Select>
              {form.subjectId && !teacherOptions.length && (
                <p className="text-[11px] text-warning">Assign a subject teacher for this subject first.</p>
              )}
            </div>
          </div>
          <div className="flex justify-end gap-2 pt-2">
            <Button variant="outline" onClick={() => setOpen(false)}>Cancel</Button>
            <Button onClick={saveLesson} disabled={saving}>{saving && <Loader2 className="mr-2 h-4 w-4 animate-spin" />}{editingId ? 'Save changes' : 'Add lesson'}</Button>
          </div>
        </DialogContent>
      </Dialog>
    </AppShell>
  );
}