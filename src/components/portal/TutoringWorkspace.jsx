import { useEffect, useState } from 'react';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Badge } from '@/components/ui/badge';
import { Loader2, GraduationCap, CalendarDays, Wallet } from 'lucide-react';
import { naira } from '@/lib/school';

function csrfToken() {
  return document.cookie.split('; ').find((part) => part.startsWith('school_csrf_token='))?.slice('school_csrf_token='.length) || '';
}

async function tutoringApi(path, options = {}) {
  const response = await fetch(`/api/tutoring${path}`, {
    credentials: 'same-origin',
    ...options,
    headers: {
      ...(options.body ? { 'Content-Type': 'application/json' } : {}),
      ...(options.method && options.method !== 'GET' ? { 'X-CSRF-Token': csrfToken() } : {}),
      ...(options.headers || {}),
    },
  });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.error || 'Tutoring request failed.');
  return data;
}

export default function TutoringWorkspace({ role, student }) {
  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(true);
  const [message, setMessage] = useState('');
  const [application, setApplication] = useState({
    full_name: '', contact: '', subjects: '', classes: '', teaching_modes: ['online'],
    qualifications: '', experience: '', description: '', availability: '', lesson_duration: '60 minutes',
    service_area: '', photo_url: '',
  });
  const [request, setRequest] = useState({
    student_id: student?.id || '', tutor_application_id: '', subject: '', teaching_mode: 'online',
    arrangement: 'individual', number_of_students: 1, preferred_days: '', preferred_hours: '', lesson_duration: '60 minutes', service_area: '',
  });
  const [quotation, setQuotation] = useState({});
  const [lesson, setLesson] = useState({});

  const load = async () => {
    setLoading(true);
    try {
      const workspace = await tutoringApi('/workspace');
      setData(workspace);
      if (student?.id) setRequest((current) => ({ ...current, student_id: student.id }));
      if (role === 'teacher') {
        const own = workspace.applications?.[0];
        if (own) setApplication((current) => ({
          ...current,
          full_name: own.full_name || '', contact: own.contact || '',
          subjects: (own.subjects || []).join(', '), classes: (own.classes || []).join(', '),
          teaching_modes: own.teaching_modes || ['online'], qualifications: own.qualifications || '',
          experience: own.experience || '', description: own.description || '',
          availability: own.availability || '', lesson_duration: own.lesson_duration || '60 minutes',
          service_area: own.service_area || '', photo_url: own.photo_url || '',
        }));
      }
    } catch (error) {
      setMessage(error.message);
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => { load(); }, [role, student?.id]);

  const saveApplication = async () => {
    setMessage('');
    try {
      await tutoringApi('/applications', {
        method: 'POST',
        body: JSON.stringify({
          ...application,
          subjects: application.subjects.split(',').map((value) => value.trim()).filter(Boolean),
          classes: application.classes.split(',').map((value) => value.trim()).filter(Boolean),
        }),
      });
      setMessage('Tutoring application saved.');
      await load();
    } catch (error) { setMessage(error.message); }
  };

  const updateApplication = async (id, status) => {
    setMessage('');
    try {
      await tutoringApi(`/applications/${id}`, { method: 'PATCH', body: JSON.stringify({ status }) });
      setMessage(`Tutor application ${status}.`);
      await load();
    } catch (error) { setMessage(error.message); }
  };

  const createRequest = async () => {
    setMessage('');
    if (!request.student_id || !request.tutor_application_id) {
      setMessage('Choose a tutor and student.');
      return;
    }
    try {
      await tutoringApi('/requests', { method: 'POST', body: JSON.stringify(request) });
      setMessage('Tutoring request submitted.');
      await load();
    } catch (error) { setMessage(error.message); }
  };

  const updateRequest = async (id, action, extra = {}) => {
    setMessage('');
    try {
      await tutoringApi(`/requests/${id}`, { method: 'PATCH', body: JSON.stringify({ action, ...extra }) });
      setMessage('Tutoring request updated.');
      await load();
    } catch (error) { setMessage(error.message); }
  };

  const createPayment = async (requestId) => {
    setMessage('');
    try {
      await tutoringApi('/payments', { method: 'POST', body: JSON.stringify({ request_id: requestId }) });
      setMessage('Payment record created for reconciliation.');
      await load();
    } catch (error) { setMessage(error.message); }
  };

  const updatePayment = async (id, status) => {
    try {
      await tutoringApi(`/payments/${id}`, { method: 'PATCH', body: JSON.stringify({ status }) });
      await load();
    } catch (error) { setMessage(error.message); }
  };

  const scheduleLesson = async (requestId) => {
    setMessage('');
    try {
      await tutoringApi('/lessons', { method: 'POST', body: JSON.stringify({ request_id: requestId, ...lesson[requestId] }) });
      setMessage('Tutoring lesson scheduled.');
      await load();
    } catch (error) { setMessage(error.message); }
  };

  if (loading) return <div className="flex items-center gap-2 py-10 text-sm text-muted-foreground"><Loader2 className="h-4 w-4 animate-spin" /> Loading tutoring records…</div>;

  if (!data) return <div className="surface p-5 text-sm text-destructive">{message || 'Tutoring records could not be loaded.'}</div>;
  if (!data.enabled && role !== 'admin' && role !== 'principal' && role !== 'bursar') {
    return <section className="surface p-5"><GraduationCap className="mb-3 h-6 w-6 text-muted-foreground" /><h2 className="font-semibold">Tutoring marketplace is not enabled</h2><p className="mt-1 text-sm text-muted-foreground">The school has not activated optional tutoring at this time.</p></section>;
  }

  return (
    <div className="space-y-5">
      {message && <p role="status" className="text-sm text-muted-foreground">{message}</p>}

      {role === 'teacher' && (
        <section className="surface space-y-3 p-5">
          <h2 className="font-semibold">Tutor application</h2>
          <p className="text-xs text-muted-foreground">Submit once, then keep permitted profile information current. Approved tutors appear only after Admin approval.</p>
          <div className="grid gap-3 sm:grid-cols-2">
            <Input placeholder="Full name" value={application.full_name} onChange={(e) => setApplication({ ...application, full_name: e.target.value })} />
            <Input placeholder="Contact details" value={application.contact} onChange={(e) => setApplication({ ...application, contact: e.target.value })} />
            <Input placeholder="Subjects (comma separated)" value={application.subjects} onChange={(e) => setApplication({ ...application, subjects: e.target.value })} />
            <Input placeholder="Classes (comma separated)" value={application.classes} onChange={(e) => setApplication({ ...application, classes: e.target.value })} />
            <Input placeholder="Qualifications" value={application.qualifications} onChange={(e) => setApplication({ ...application, qualifications: e.target.value })} />
            <Input placeholder="Teaching experience" value={application.experience} onChange={(e) => setApplication({ ...application, experience: e.target.value })} />
            <Input placeholder="Available days and hours" value={application.availability} onChange={(e) => setApplication({ ...application, availability: e.target.value })} />
            <Input placeholder="Preferred lesson duration" value={application.lesson_duration} onChange={(e) => setApplication({ ...application, lesson_duration: e.target.value })} />
            <Input placeholder="Private tutoring service area" value={application.service_area} onChange={(e) => setApplication({ ...application, service_area: e.target.value })} />
            <Input placeholder="Profile photograph URL" value={application.photo_url} onChange={(e) => setApplication({ ...application, photo_url: e.target.value })} />
          </div>
          <textarea className="min-h-24 w-full rounded-md border bg-background p-3 text-sm" placeholder="Teaching approach" value={application.description} onChange={(e) => setApplication({ ...application, description: e.target.value })} />
          <div className="flex flex-wrap gap-3 text-sm">
            {['online', 'private'].map((mode) => <label key={mode} className="flex items-center gap-2"><input type="checkbox" checked={application.teaching_modes.includes(mode)} onChange={(e) => setApplication({ ...application, teaching_modes: e.target.checked ? [...application.teaching_modes, mode] : application.teaching_modes.filter((item) => item !== mode) })} />{mode === 'online' ? 'Online' : 'Private/home'}</label>)}
          </div>
          {data.applications?.[0] && <Badge>{data.applications[0].status}</Badge>}
          <div><Button onClick={saveApplication}>Save tutoring application</Button></div>
        </section>
      )}

      {(role === 'parent' || role === 'student') && (
        <section className="surface space-y-4 p-5">
          <h2 className="font-semibold">Find a tutor</h2>
          {role === 'parent' && student && <p className="text-xs text-muted-foreground">Requesting tutoring for {student.full_name} · {student.class_arm_name || student.level}</p>}
          {role === 'student' && <p className="text-xs text-muted-foreground">Requesting tutoring for your own linked student record.</p>}
          <div className="grid gap-3 sm:grid-cols-2">
            <select className="h-10 rounded-md border bg-background px-3 text-sm" value={request.tutor_application_id} onChange={(e) => setRequest({ ...request, tutor_application_id: e.target.value })}><option value="">Choose an approved tutor</option>{data.applications.map((tutor) => <option key={tutor.id} value={tutor.id}>{tutor.full_name} · {tutor.subjects?.join(', ')}</option>)}</select>
            <Input placeholder="Requested subject" value={request.subject} onChange={(e) => setRequest({ ...request, subject: e.target.value })} />
            <select className="h-10 rounded-md border bg-background px-3 text-sm" value={request.teaching_mode} onChange={(e) => setRequest({ ...request, teaching_mode: e.target.value })}><option value="online">Online</option><option value="private">Private/home</option></select>
            <select className="h-10 rounded-md border bg-background px-3 text-sm" value={request.arrangement} onChange={(e) => setRequest({ ...request, arrangement: e.target.value })}><option value="individual">Individual</option><option value="group">Group</option></select>
            <Input type="number" min="1" placeholder="Number of students" value={request.number_of_students} onChange={(e) => setRequest({ ...request, number_of_students: Number(e.target.value) })} />
            <Input placeholder="Preferred days" value={request.preferred_days} onChange={(e) => setRequest({ ...request, preferred_days: e.target.value })} />
            <Input placeholder="Preferred hours" value={request.preferred_hours} onChange={(e) => setRequest({ ...request, preferred_hours: e.target.value })} />
            <Input placeholder="Lesson duration" value={request.lesson_duration} onChange={(e) => setRequest({ ...request, lesson_duration: e.target.value })} />
          </div>
          <Button onClick={createRequest}>Send tutoring request</Button>
        </section>
      )}

      {role === 'admin' && (
        <section className="surface space-y-3 p-5">
          <h2 className="font-semibold">Tutor applications</h2>
          {data.applications.length ? data.applications.map((tutor) => <div key={tutor.id} className="flex flex-wrap items-center justify-between gap-3 border-t py-3"><div><p className="text-sm font-medium">{tutor.full_name || tutor.teacher_email}</p><p className="text-xs text-muted-foreground">{tutor.subjects?.join(', ')} · {tutor.classes?.join(', ')}</p><p className="mt-1 text-xs">{tutor.description}</p></div><div className="flex gap-2"><Badge>{tutor.status}</Badge><Button size="sm" onClick={() => updateApplication(tutor.id, 'approved')}>Approve</Button><Button size="sm" variant="outline" onClick={() => updateApplication(tutor.id, 'more_information')}>More information</Button><Button size="sm" variant="outline" onClick={() => updateApplication(tutor.id, 'suspended')}>Suspend</Button></div></div>) : <p className="text-xs text-muted-foreground">No tutoring applications.</p>}
        </section>
      )}

      {data.requests.length > 0 && (
        <section className="surface space-y-3 p-5">
          <h2 className="font-semibold">Tutoring requests</h2>
          {data.requests.map((item) => (
            <div key={item.id} className="border-t py-3">
              <div className="flex flex-wrap items-center justify-between gap-2"><div><p className="text-sm font-medium">{item.subject} · {item.tutor_name || item.teacher_email}</p><p className="text-xs text-muted-foreground">{item.student_name} · {item.teaching_mode} · {item.arrangement} · {item.status}</p></div><Badge>{item.status}</Badge></div>
              {item.quotation && <p className="mt-2 text-xs">Quotation: {naira(item.quotation.total)} · {item.quotation.number_of_lessons} lessons · Revision {item.revision_count}</p>}
              {role === 'teacher' && ['pending', 'accepted_for_quotation'].includes(item.status) && <div className="mt-3 flex flex-wrap gap-2"><Button size="sm" onClick={() => updateRequest(item.id, 'accept')}>Accept for quotation</Button><Button size="sm" variant="outline" onClick={() => updateRequest(item.id, 'decline')}>Decline</Button></div>}
              {role === 'teacher' && ['accepted_for_quotation', 'quotation_sent'].includes(item.status) && <div className="mt-3 grid gap-2 sm:grid-cols-3"><Input type="number" placeholder="Teaching fee" value={quotation[item.id]?.teaching_fee || ''} onChange={(e) => setQuotation({ ...quotation, [item.id]: { ...quotation[item.id], teaching_fee: e.target.value } })} /><Input type="number" placeholder="Transportation fee" value={quotation[item.id]?.transportation_fee || ''} onChange={(e) => setQuotation({ ...quotation, [item.id]: { ...quotation[item.id], transportation_fee: e.target.value } })} /><Input type="number" min="1" placeholder="Number of lessons" value={quotation[item.id]?.number_of_lessons || ''} onChange={(e) => setQuotation({ ...quotation, [item.id]: { ...quotation[item.id], number_of_lessons: e.target.value } })} /><Input placeholder="Schedule" value={quotation[item.id]?.schedule || ''} onChange={(e) => setQuotation({ ...quotation, [item.id]: { ...quotation[item.id], schedule: e.target.value } })} /><Input placeholder="Payment arrangement" value={quotation[item.id]?.payment_arrangement || 'pay_before_lesson'} onChange={(e) => setQuotation({ ...quotation, [item.id]: { ...quotation[item.id], payment_arrangement: e.target.value } })} /><Button size="sm" onClick={() => updateRequest(item.id, 'quotation', quotation[item.id] || {})}>{item.status === 'quotation_sent' ? 'Submit revised quotation' : 'Submit quotation'}</Button></div>}
              {(role === 'parent' || role === 'student') && item.status === 'quotation_sent' && <div className="mt-3 flex gap-2"><Button size="sm" onClick={() => updateRequest(item.id, 'accept_quotation')}>Accept quotation</Button><Button size="sm" variant="outline" onClick={() => updateRequest(item.id, 'decline')}>Decline</Button></div>}
              {(role === 'parent' || role === 'student') && item.status === 'accepted' && <Button className="mt-3" size="sm" onClick={() => createPayment(item.id)}><Wallet className="mr-2 h-4 w-4" />Create payment record</Button>}
              {(role === 'teacher' || role === 'admin' || role === 'principal') && item.status === 'accepted' && <div className="mt-3 grid gap-2 sm:grid-cols-4"><Input type="date" value={lesson[item.id]?.date || ''} onChange={(e) => setLesson({ ...lesson, [item.id]: { ...lesson[item.id], date: e.target.value } })} /><Input type="time" value={lesson[item.id]?.time || ''} onChange={(e) => setLesson({ ...lesson, [item.id]: { ...lesson[item.id], time: e.target.value } })} /><Input placeholder={item.teaching_mode === 'online' ? 'Meeting link' : 'Agreed venue'} value={item.teaching_mode === 'online' ? lesson[item.id]?.meeting_link || '' : lesson[item.id]?.venue || ''} onChange={(e) => setLesson({ ...lesson, [item.id]: { ...lesson[item.id], ...(item.teaching_mode === 'online' ? { meeting_link: e.target.value } : { venue: e.target.value }) } })} /><Button size="sm" onClick={() => scheduleLesson(item.id)}><CalendarDays className="mr-2 h-4 w-4" />Schedule</Button></div>}
            </div>
          ))}
        </section>
      )}

      {data.lessons.length > 0 && (
        <section className="surface p-5"><h2 className="mb-3 font-semibold">Tutoring timetable</h2>{data.lessons.map((item) => <div key={item.id} className="flex flex-wrap justify-between gap-2 border-t py-3 text-sm"><div><p className="font-medium">{item.subject} · {item.student_name}</p><p className="text-xs text-muted-foreground">{item.date} · {item.time} · {item.duration} · {item.teaching_mode} · {item.status}</p>{item.teaching_mode === 'online' && item.meeting_link && <a className="text-xs text-primary underline" href={item.meeting_link} target="_blank" rel="noreferrer">Open meeting</a>}</div>{role === 'teacher' && <Button size="sm" variant="outline" onClick={async () => { try { await tutoringApi(`/lessons/${item.id}`, { method: 'PATCH', body: JSON.stringify({ status: item.status === 'completed' ? 'scheduled' : 'completed' }) }); await load(); } catch (error) { setMessage(error.message); } }}>{item.status === 'completed' ? 'Reopen' : 'Mark completed'}</Button>}</div>)}</section>
      )}

      {data.payments.length > 0 && (
        <section className="surface p-5"><h2 className="mb-3 font-semibold">Tutoring financial records</h2>{data.payments.map((payment) => <div key={payment.id} className="flex flex-wrap items-center justify-between gap-2 border-t py-3 text-sm"><div><p className="font-medium">{payment.subject} · {payment.student_name}</p><p className="text-xs text-muted-foreground">{naira(payment.amount)} · Commission {naira(payment.commission_amount)} · Tutor earnings {naira(payment.tutor_earnings)} · {payment.status}</p></div>{(role === 'bursar' || role === 'admin' || role === 'principal') && <div className="flex gap-2"><Button size="sm" onClick={() => updatePayment(payment.id, 'paid')}>Mark paid</Button><Button size="sm" variant="outline" onClick={() => updatePayment(payment.id, 'failed')}>Mark failed</Button></div>}</div>)}</section>
      )}
    </div>
  );
}
