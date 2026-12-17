import { useEffect, useRef, useState } from 'react';
import { base44 } from '@/api/base44Client';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Badge } from '@/components/ui/badge';
import { Loader2, GraduationCap, CalendarDays } from 'lucide-react';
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
    full_name: '', contact: '', subjects: [], classes: [], teaching_modes: ['online'],
    qualifications: '', experience: '', description: '', availability: '', availability_days: [], available_from: '15:00', available_to: '18:00', lesson_duration: '60 minutes',
    service_area: '',
  });
  const [request, setRequest] = useState({
    student_id: student?.id || '', tutor_application_id: '', subject: '', teaching_mode: 'online',
    arrangement: 'individual', number_of_students: 1, group_student_ids: [], preferred_days: '', preferred_hours: '', preferred_start_time: '15:00', preferred_end_time: '17:00', lesson_duration: '60 minutes', service_area: '',
  });
  const [quotation, setQuotation] = useState({});
  const [lesson, setLesson] = useState({});
  const [paymentProofs, setPaymentProofs] = useState({});
  const [paymentReferences, setPaymentReferences] = useState({});
  const [paymentLessonNumbers, setPaymentLessonNumbers] = useState({});
  const [paymentBusy, setPaymentBusy] = useState(false);
  const [requestSubmitting, setRequestSubmitting] = useState(false);
  const requestSubmittingRef = useRef(false);
  const [tutorSearch, setTutorSearch] = useState('');
  const [tutorSubjectFilter, setTutorSubjectFilter] = useState('');
  const [tutorModeFilter, setTutorModeFilter] = useState('');
  const [reportStartDate, setReportStartDate] = useState('');
  const [reportEndDate, setReportEndDate] = useState('');
  const [reportTeacher, setReportTeacher] = useState('');
  const [financeReport, setFinanceReport] = useState(null);

  const load = async () => {
    setLoading(true);
    try {
      const workspace = await tutoringApi('/workspace');
      setData(workspace);
      if (student?.id) setRequest((current) => ({ ...current, student_id: student.id }));
      else if (['parent','student'].includes(role) && workspace.student_options?.length && !request.student_id) setRequest((current) => ({ ...current, student_id: workspace.student_options[0].id }));
      if (role === 'teacher') {
        const own = workspace.applications?.[0];
        const profile = workspace.teacher_profile || {};
        setApplication((current) => ({
          ...current,
          full_name: own?.full_name || profile.full_name || current.full_name || '',
          contact: own?.contact || profile.phone || current.contact || '',
          subjects: own?.subjects || current.subjects,
          classes: own?.classes || current.classes,
          teaching_modes: own?.teaching_modes || current.teaching_modes,
          qualifications: own?.qualifications || current.qualifications,
          experience: own?.experience || current.experience,
          description: own?.description || current.description,
          availability: own?.availability || current.availability,
          availability_days: own?.availability_days || current.availability_days, available_from: own?.available_from || current.available_from, available_to: own?.available_to || current.available_to,
          lesson_duration: own?.lesson_duration || current.lesson_duration,
          service_area: own?.service_area || current.service_area,
        }));
      }
    } catch (error) {
      setMessage(error.message);
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => { load(); }, [role, student?.id]);

  useEffect(() => {
    if (!['admin','bursar'].includes(role)) return;
    const params = new URLSearchParams();
    if (reportStartDate) params.set('start_date', reportStartDate);
    if (reportEndDate) params.set('end_date', reportEndDate);
    if (reportTeacher) params.set('teacher_email', reportTeacher);
    tutoringApi(`/finance-report?${params.toString()}`)
      .then(setFinanceReport)
      .catch((error) => setMessage(error.message));
  }, [role, reportStartDate, reportEndDate, reportTeacher]);

  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    if (params.get('paystack_return') !== '1') return;
    const reference = params.get('reference') || params.get('trxref');
    if (!reference) { setMessage('Paystack returned without a transaction reference. Check your payment history.'); return; }
    fetch('/api/payments/paystack/verify', { method: 'POST', credentials: 'same-origin', headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': csrfToken() }, body: JSON.stringify({ reference }) })
      .then(async (response) => { const result = await response.json().catch(() => ({})); if (!response.ok) throw new Error(result.error || 'The payment could not be verified yet.'); setMessage('Paystack confirmed your tutoring payment.'); await load(); })
      .catch((error) => setMessage(error.message));
    params.delete('paystack_return'); params.delete('reference'); params.delete('trxref');
    const query = params.toString(); window.history.replaceState({}, '', `${window.location.pathname}${query ? `?${query}` : ''}${window.location.hash}`);
  }, []);

  const saveApplication = async () => {
    setMessage('');
    try {
      await tutoringApi('/applications', {
        method: 'POST',
        body: JSON.stringify({
          ...application,
          subjects: application.subjects,
          classes: application.classes,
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
    // The ref locks synchronously, before React has a chance to rerender the button.
    if (requestSubmittingRef.current) return;
    setMessage('');
    if (!request.student_id || !request.tutor_application_id) {
      setMessage('Choose a tutor and student.');
      return;
    }
    requestSubmittingRef.current = true;
    setRequestSubmitting(true);
    try {
      await tutoringApi('/requests', { method: 'POST', body: JSON.stringify({ ...request, preferred_hours: `${request.preferred_start_time}–${request.preferred_end_time}` }) });
      setMessage('Tutoring request submitted.');
      await load();
    } catch (error) { setMessage(error.message); }
    finally {
      requestSubmittingRef.current = false;
      setRequestSubmitting(false);
    }
  };

  const updateRequest = async (id, action, extra = {}) => {
    setMessage('');
    try {
      await tutoringApi(`/requests/${id}`, { method: 'PATCH', body: JSON.stringify({ action, ...extra }) });
      setMessage('Tutoring request updated.');
      await load();
    } catch (error) { setMessage(error.message); }
  };

  const createPayment = async (requestId, lessonNumber = 1) => {
    setMessage('');
    const proof = paymentProofs[requestId];
    if (!proof) { setMessage('Upload the bank-transfer receipt or payment proof first.'); return; }
    setPaymentBusy(true);
    try {
      const uploaded = await base44.integrations.Core.UploadPrivateFile({ file: proof });
      await tutoringApi('/payments', {
        method: 'POST',
        body: JSON.stringify({ request_id: requestId, lesson_number: lessonNumber, payment_method: 'bank_transfer', receipt_uri: uploaded.file_uri, reference: paymentReferences[requestId] || '', paid_on: new Date().toISOString().slice(0, 10) }),
      });
      setPaymentProofs((current) => ({ ...current, [requestId]: null }));
      setMessage('Payment proof submitted. The Bursary must verify the transfer before the booking is activated.');
      await load();
    } catch (error) { setMessage(error.message); }
    finally { setPaymentBusy(false); }
  };

  const payTutoringOnline = async (requestId, studentId, lessonNumber = 1, perLesson = false) => {
    setPaymentBusy(true); setMessage('Connecting securely to Paystack…');
    try {
      const callback_path = role === 'student' ? '/student/tutoring' : '/parent/tutoring';
      const result = await base44.payments.initializePaystack({ student_id: studentId, fee_id: `tutoring:${requestId}${perLesson ? `:${lessonNumber}` : ''}`, callback_path });
      if (!result.authorization_url) throw new Error('Paystack did not return a checkout link.');
      window.location.assign(result.authorization_url);
    } catch (error) { setMessage(error.message); setPaymentBusy(false); }
  };

  const updatePayment = async (id, status) => {
    const decision_note = ['declined','refunded'].includes(status) ? (window.prompt(status === 'refunded' ? 'Optional refund reason:' : 'Optional reason for declining this payment proof:') || '') : '';
    const refund_reference = status === 'refunded' ? window.prompt('Enter the refund transaction reference (refund must already be processed):') : '';
    if (status === 'refunded' && !refund_reference) return;
    try {
      await tutoringApi(`/payments/${id}`, { method: 'PATCH', body: JSON.stringify({ status, decision_note, refund_reference }) });
      setMessage(status === 'paid' ? 'Payment approved.' : 'Payment decision recorded.');
      await load();
    } catch (error) { setMessage(error.message); }
  };

  const recordPayout = async (teacher) => {
    const amount = window.prompt(`Enter payout amount for ${teacher.full_name || teacher.teacher_email}:`);
    if (amount === null) return;
    const reference = window.prompt('Enter the bank transfer/payment reference:');
    if (!reference) return;
    try {
      await tutoringApi('/payouts', { method: 'POST', body: JSON.stringify({ teacher_email: teacher.teacher_email, teacher_name: teacher.full_name, amount: Number(amount), reference, payment_method: 'bank_transfer', paid_on: new Date().toISOString().slice(0, 10) }) });
      setMessage('Teacher payout recorded.');
      await load();
    } catch (error) { setMessage(error.message); }
  };

  const submitReview = async (item) => {
    const askRating = (label) => {
      const value = Number(window.prompt(`${label} rating (1–5):`, '5'));
      return Number.isInteger(value) && value >= 1 && value <= 5 ? value : null;
    };
    const teaching_quality = askRating('Teaching quality');
    const punctuality = askRating('Punctuality');
    const communication = askRating('Communication');
    const overall_rating = askRating('Overall satisfaction');
    if ([teaching_quality, punctuality, communication, overall_rating].some((value) => value === null)) { setMessage('Review cancelled or invalid. Ratings must be from 1 to 5.'); return; }
    const comment = window.prompt('Optional written review:') || '';
    try {
      await tutoringApi('/reviews', { method: 'POST', body: JSON.stringify({ request_id: item.request_id, teaching_quality, punctuality, communication, overall_rating, comment }) });
      setMessage('Your tutor review was submitted.');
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

  const updateLesson = async (id, payload, successMessage) => {
    setMessage('');
    try {
      await tutoringApi(`/lessons/${id}`, { method: 'PATCH', body: JSON.stringify(payload) });
      await load();
      setMessage(successMessage);
    } catch (error) { setMessage(error.message); }
  };

  if (loading) return <div className="flex items-center gap-2 py-10 text-sm text-muted-foreground"><Loader2 className="h-4 w-4 animate-spin" /> Loading tutoring records…</div>;

  if (!data) return <div className="surface p-5 text-sm text-destructive">{message || 'Tutoring records could not be loaded.'}</div>;
  const paymentAlreadyRecorded = (requestItem) => {
    const perLesson=requestItem.quotation?.payment_arrangement==='per_lesson';
    const lessonNumber=perLesson ? Number(paymentLessonNumbers[requestItem.id] || 1) : 0;
    return (data.payments || []).some((payment) => payment.request_id===requestItem.id && Number(payment.lesson_number || 0)===lessonNumber && !['declined','failed','refunded'].includes(payment.status));
  };
  const paidTutoringPayments = (data.payments || []).filter((payment) => payment.status === 'paid');
  const tutoringRevenue = paidTutoringPayments.reduce((sum, payment) => sum + Number(payment.amount || 0), 0);
  const schoolCommission = paidTutoringPayments.reduce((sum, payment) => sum + Number(payment.commission_amount || 0), 0);
  const teacherEarnings = paidTutoringPayments.reduce((sum, payment) => sum + Number(payment.tutor_earnings || 0), 0);
  const teacherPayouts = (data.payouts || []).reduce((sum, payout) => sum + Number(payout.amount || 0), 0);
  const exportFinanceReport = () => {
    if (!financeReport) return;
    const rows = [
      ['Report','Value'],
      ...Object.entries(financeReport.summary || {}),
      [],
      ['Teacher','Email','Eligible earnings','Payouts recorded','Outstanding earnings','Overpaid amount'],
      ...(financeReport.teachers || []).map((teacher) => [teacher.teacher_name,teacher.teacher_email,teacher.eligible_earnings,teacher.payouts_recorded,teacher.outstanding_earnings,teacher.overpaid_amount]),
      [],
      ['Payment date','Tutor','Student','Amount','Status','Commission','Tutor earnings','Payment reference'],
      ...(financeReport.payments || []).map((payment) => [payment.paid_at || payment.submitted_at,payment.tutor_name,payment.student_name,payment.amount_paid || payment.amount,payment.status,payment.commission_amount,payment.tutor_earnings,payment.reference]),
      [],
      ['Refund date','Tutor','Student','Amount','Refund reference','Reason'],
      ...(financeReport.refunds || []).map((payment) => [payment.refunded_at,payment.tutor_name,payment.student_name,payment.refund_amount,payment.refund_reference,payment.decision_note]),
      [],
      ['Payout date','Tutor','Amount','Payment reference','Earnings period'],
      ...(financeReport.payouts || []).map((payout) => [payout.paid_on,payout.teacher_name,payout.amount,payout.reference,payout.earnings_period]),
    ];
    const csv = rows.map((row) => row.map((value) => {
      const text = String(value ?? '');
      const safe = /^[\t\r ]*[=+\-@]/.test(text) ? `'${text}` : text;
      return `"${safe.replaceAll('"','""')}"`;
    }).join(',')).join('\n');
    const url = URL.createObjectURL(new Blob([csv],{type:'text/csv;charset=utf-8'}));
    const link = document.createElement('a');
    link.href = url;
    link.download = 'tutoring-financial-report.csv';
    link.click();
    URL.revokeObjectURL(url);
  };
  const visibleTutors = (data.applications || []).filter((tutor) => {
    const query=tutorSearch.trim().toLowerCase();
    const matchesQuery=!query || [tutor.full_name,tutor.description,tutor.qualifications,tutor.experience,...(tutor.subjects||[]),...(tutor.classes||[])].some((value) => String(value||'').toLowerCase().includes(query));
    const matchesSubject=!tutorSubjectFilter || (tutor.subjects||[]).includes(tutorSubjectFilter);
    const matchesMode=!tutorModeFilter || (tutor.teaching_modes||[]).includes(tutorModeFilter);
    return matchesQuery && matchesSubject && matchesMode;
  });
  const managedApplications = (data.applications || []).filter((tutor) => role !== 'admin' || !['pending','more_information'].includes(tutor.status));

  return (
    <div className="space-y-5">
      {message && <p role="status" className="text-sm text-muted-foreground">{message}</p>}
      {!data.enabled && <section className="surface p-4"><div className="flex items-center gap-2"><GraduationCap className="h-5 w-5 text-muted-foreground" /><p className="text-sm font-medium">Tutoring is currently disabled for new requests.</p></div><p className="mt-1 text-xs text-muted-foreground">Existing tutoring lessons, payment records and history remain available.</p></section>}

      {['admin','principal'].includes(role) && <section className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4"><div className="surface p-4"><p className="text-xs text-muted-foreground">Approved tutors</p><p className="text-2xl font-semibold">{data.applications.filter((item) => item.status === 'approved').length}</p></div><div className="surface p-4"><p className="text-xs text-muted-foreground">Tutoring requests</p><p className="text-2xl font-semibold">{data.requests.length}</p></div><div className="surface p-4"><p className="text-xs text-muted-foreground">Completed lessons</p><p className="text-2xl font-semibold">{data.lessons.filter((item) => item.status === 'completed').length}</p></div><div className="surface p-4"><p className="text-xs text-muted-foreground">Open lesson disputes</p><p className="text-2xl font-semibold">{data.lessons.filter((item) => item.parent_confirmation === 'disputed').length}</p></div></section>}
      {['admin','bursar','teacher'].includes(role) && <section className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4"><div className="surface p-4"><p className="text-xs text-muted-foreground">Verified tutoring payments</p><p className="text-xl font-semibold">{naira(tutoringRevenue)}</p></div><div className="surface p-4"><p className="text-xs text-muted-foreground">School commission</p><p className="text-xl font-semibold">{naira(schoolCommission)}</p></div><div className="surface p-4"><p className="text-xs text-muted-foreground">Teacher earnings accrued</p><p className="text-xl font-semibold">{naira(teacherEarnings)}</p></div><div className="surface p-4"><p className="text-xs text-muted-foreground">Payouts recorded</p><p className="text-xl font-semibold">{naira(teacherPayouts)}</p></div></section>}
      {['admin','bursar'].includes(role) && <section className="surface space-y-4 p-5"><div className="flex flex-wrap items-center justify-between gap-2"><div><h2 className="font-semibold">Tutoring financial report</h2><p className="text-xs text-muted-foreground">Collections, refunds, commissions, teacher earnings, payouts and outstanding balances.</p></div><Button size="sm" variant="outline" onClick={exportFinanceReport} disabled={!financeReport}>Export report CSV</Button></div><div className="grid gap-2 sm:grid-cols-3"><label className="text-xs">From<input className="mt-1 h-10 w-full rounded-md border bg-background px-3 text-sm" type="date" value={reportStartDate} onChange={(event) => setReportStartDate(event.target.value)} /></label><label className="text-xs">To<input className="mt-1 h-10 w-full rounded-md border bg-background px-3 text-sm" type="date" value={reportEndDate} onChange={(event) => setReportEndDate(event.target.value)} /></label><label className="text-xs">Tutor<select className="mt-1 h-10 w-full rounded-md border bg-background px-3 text-sm" value={reportTeacher} onChange={(event) => setReportTeacher(event.target.value)}><option value="">All tutors</option>{data.applications.map((tutor) => <option key={tutor.id} value={tutor.teacher_email}>{tutor.full_name || tutor.teacher_email}</option>)}</select></label></div>{financeReport && <><div className="grid gap-2 sm:grid-cols-2 lg:grid-cols-4">{[['Gross collected',financeReport.summary.gross_collected],['Refunds',financeReport.summary.refunds],['Net collected',financeReport.summary.net_collected],['Commission earned',financeReport.summary.commission_earned],['Teacher earnings accrued',financeReport.summary.teacher_earnings_accrued],['Payouts recorded',financeReport.summary.payouts_recorded],['Outstanding earnings',financeReport.summary.outstanding_earnings],['Overpaid earnings',financeReport.summary.overpaid_earnings]].map(([label,amount]) => <div key={label} className="rounded-md border p-3"><p className="text-xs text-muted-foreground">{label}</p><p className="font-semibold">{naira(amount)}</p></div>)}</div><div className="space-y-2">{financeReport.teachers.map((teacher) => <div key={teacher.teacher_email} className="flex flex-wrap justify-between gap-2 border-t pt-2 text-sm"><span>{teacher.teacher_name} · {teacher.teacher_email}</span><span>Eligible {naira(teacher.eligible_earnings)} · Paid {naira(teacher.payouts_recorded)} · Outstanding {naira(teacher.outstanding_earnings)}</span></div>)}</div></>}</section>}

      {role === 'teacher' && (
        <section className="surface space-y-3 p-5">
          <h2 className="font-semibold">Tutor application</h2>
          <p className="text-xs text-muted-foreground">Submit once, then keep permitted profile information current. Approved tutors appear only after Admin approval. Your existing staff profile photograph is used automatically.</p>
          {data.teacher_profile?.photo_url && <img src={data.teacher_profile.photo_url} alt="Your staff profile" className="h-20 w-20 rounded-full border object-cover" />}
          <div className="grid gap-3 sm:grid-cols-2">
            <Input placeholder="Full name" value={application.full_name} onChange={(e) => setApplication({ ...application, full_name: e.target.value })} />
            <Input placeholder="Contact details" value={application.contact} onChange={(e) => setApplication({ ...application, contact: e.target.value })} />
            <label className="space-y-1 text-xs"><span>Subjects you can teach (select one or more)</span><select multiple size={Math.min(6, Math.max(3, data.subject_options?.length || 3))} className="w-full rounded-md border bg-background p-2 text-sm" value={application.subjects} onChange={(e) => setApplication({ ...application, subjects: Array.from(e.target.selectedOptions, (option) => option.value) })}>{(data.subject_options || []).map((subject) => <option key={subject} value={subject}>{subject}</option>)}</select></label>
            <label className="space-y-1 text-xs"><span>Classes you can teach (select one or more)</span><select multiple size={Math.min(6, Math.max(3, data.class_options?.length || 3))} className="w-full rounded-md border bg-background p-2 text-sm" value={application.classes} onChange={(e) => setApplication({ ...application, classes: Array.from(e.target.selectedOptions, (option) => option.value) })}>{(data.class_options || []).map((className) => <option key={className} value={className}>{className}</option>)}</select></label>
            <Input placeholder="Qualifications" value={application.qualifications} onChange={(e) => setApplication({ ...application, qualifications: e.target.value })} />
            <Input placeholder="Teaching experience" value={application.experience} onChange={(e) => setApplication({ ...application, experience: e.target.value })} />
            <fieldset className="space-y-2 rounded-md border p-3"><legend className="px-1 text-xs">Available days</legend><div className="flex flex-wrap gap-3 text-xs">{['Monday','Tuesday','Wednesday','Thursday','Friday','Saturday','Sunday'].map((day) => <label key={day} className="flex items-center gap-1"><input type="checkbox" checked={application.availability_days.includes(day)} onChange={(e) => setApplication((current) => ({ ...current, availability_days: e.target.checked ? [...current.availability_days, day] : current.availability_days.filter((value) => value !== day) }))} />{day.slice(0,3)}</label>)}</div><div className="grid grid-cols-2 gap-2"><label className="text-xs">From<input className="mt-1 h-9 w-full rounded-md border bg-background px-2" type="time" value={application.available_from} onChange={(e) => setApplication({ ...application, available_from: e.target.value })}/></label><label className="text-xs">To<input className="mt-1 h-9 w-full rounded-md border bg-background px-2" type="time" value={application.available_to} onChange={(e) => setApplication({ ...application, available_to: e.target.value })}/></label></div></fieldset>
            <select className="h-10 rounded-md border bg-background px-3 text-sm" value={application.lesson_duration} onChange={(e) => setApplication({ ...application, lesson_duration: e.target.value })}><option value="30 minutes">30 minutes</option><option value="45 minutes">45 minutes</option><option value="60 minutes">60 minutes</option><option value="90 minutes">90 minutes</option><option value="120 minutes">120 minutes</option></select>
            <Input placeholder="Private tutoring service area" value={application.service_area} onChange={(e) => setApplication({ ...application, service_area: e.target.value })} />
          </div>
          <textarea className="min-h-24 w-full rounded-md border bg-background p-3 text-sm" placeholder="Teaching approach" value={application.description} onChange={(e) => setApplication({ ...application, description: e.target.value })} />
          <div className="flex flex-wrap gap-3 text-sm">
            {['online', 'private'].map((mode) => <label key={mode} className="flex items-center gap-2"><input type="checkbox" checked={application.teaching_modes.includes(mode)} onChange={(e) => setApplication({ ...application, teaching_modes: e.target.checked ? [...application.teaching_modes, mode] : application.teaching_modes.filter((item) => item !== mode) })} />{mode === 'online' ? 'Online' : 'Private/home'}</label>)}
          </div>
          {data.applications?.[0] && <Badge>{data.applications[0].status}</Badge>}
          <div><Button onClick={saveApplication} disabled={!application.subjects.length || !application.classes.length || !application.teaching_modes.length}>Save tutoring application</Button></div>
        </section>
      )}

      {['parent','student'].includes(role) && data.enabled && (
        <section className="surface space-y-4 p-5">
          <h2 className="font-semibold">Find a tutor</h2>
          {student && <p className="text-xs text-muted-foreground">Requesting tutoring for {student.full_name} · {student.class_arm_name || student.level}</p>}
          {data.student_options?.length > 0 && <label className="block space-y-1 text-xs"><span>Choose the child receiving tutoring</span><select className="h-10 w-full rounded-md border bg-background px-3 text-sm" value={request.student_id} onChange={(e) => setRequest((current) => ({ ...current, student_id: e.target.value }))}><option value="">Choose child</option>{data.student_options.map((child) => <option key={child.id} value={child.id}>{child.full_name} · {child.class_arm_name}</option>)}</select></label>}
          <div className="grid gap-2 sm:grid-cols-3"><Input placeholder="Search tutors, qualifications or subjects" value={tutorSearch} onChange={(e) => setTutorSearch(e.target.value)} /><select className="h-10 rounded-md border bg-background px-3 text-sm" value={tutorSubjectFilter} onChange={(e) => setTutorSubjectFilter(e.target.value)}><option value="">All subjects</option>{Array.from(new Set(data.applications.flatMap((tutor) => tutor.subjects || []))).sort().map((subject) => <option key={subject} value={subject}>{subject}</option>)}</select><select className="h-10 rounded-md border bg-background px-3 text-sm" value={tutorModeFilter} onChange={(e) => setTutorModeFilter(e.target.value)}><option value="">All teaching modes</option><option value="online">Online</option><option value="private">Private/home</option></select></div>
          <div className="grid gap-3 md:grid-cols-2">
            {visibleTutors.map((tutor) => <article key={tutor.id} className={`rounded-lg border p-3 ${request.tutor_application_id === tutor.id ? 'border-primary' : ''}`}><div className="flex items-start gap-3">{tutor.photo_url ? <img src={tutor.photo_url} alt={tutor.full_name} className="h-16 w-16 rounded-full object-cover" /> : <div className="h-16 w-16 rounded-full bg-muted" />}<div className="min-w-0 flex-1"><p className="font-medium">{tutor.full_name}</p><p className="text-xs text-muted-foreground">{tutor.subjects?.join(', ')}</p><p className="text-xs text-muted-foreground">{tutor.classes?.join(', ')}</p><p className="text-xs text-muted-foreground">{tutor.rating_average ? `★ ${tutor.rating_average}/5 · ${tutor.review_count} reviews` : 'No reviews yet'}</p><p className="text-xs text-muted-foreground">{tutor.teaching_modes?.map((mode) => mode === 'online' ? 'Online' : 'Private/home').join(' · ')}</p><p className="text-xs text-muted-foreground">{tutor.qualifications} · {tutor.experience}</p><p className="text-xs text-muted-foreground">Available: {tutor.availability || 'Contact tutor after request'}</p>{tutor.service_area && <p className="text-xs text-muted-foreground">Service area: {tutor.service_area}</p>}<p className="mt-1 line-clamp-2 text-xs">{tutor.description}</p><Button className="mt-2" size="sm" variant={request.tutor_application_id === tutor.id ? 'default' : 'outline'} onClick={() => setRequest((current) => ({ ...current, tutor_application_id: tutor.id, subject: '', teaching_mode: tutor.teaching_modes?.[0] || 'online' }))}>{request.tutor_application_id === tutor.id ? 'Selected tutor' : 'Select tutor'}</Button></div></div></article>)}
          </div>
          <div className="grid gap-3 sm:grid-cols-2">
            <select className="h-10 rounded-md border bg-background px-3 text-sm" value={request.subject} onChange={(e) => setRequest({ ...request, subject: e.target.value })}><option value="">Choose subject</option>{(data.applications.find((tutor) => tutor.id === request.tutor_application_id)?.subjects || []).map((subject) => <option key={subject} value={subject}>{subject}</option>)}</select>
            <select className="h-10 rounded-md border bg-background px-3 text-sm" value={request.teaching_mode} onChange={(e) => setRequest({ ...request, teaching_mode: e.target.value })}>{(data.applications.find((tutor) => tutor.id === request.tutor_application_id)?.teaching_modes || []).map((mode) => <option key={mode} value={mode}>{mode === 'online' ? 'Online' : 'Private/home'}</option>)}</select>
            <select className="h-10 rounded-md border bg-background px-3 text-sm" value={request.arrangement} onChange={(e) => setRequest({ ...request, arrangement: e.target.value, group_student_ids: [], number_of_students: e.target.value === 'individual' ? 1 : 0 })}><option value="individual">Individual</option><option value="group">Group</option></select>
            {request.arrangement === 'group' && <label className="space-y-1 text-xs"><span>Select the children joining this group (at least two)</span><select multiple size={Math.min(5, Math.max(2, data.student_options?.length || 2))} className="w-full rounded-md border bg-background p-2 text-sm" value={request.group_student_ids?.length ? request.group_student_ids : [request.student_id].filter(Boolean)} onChange={(e) => { const ids = Array.from(e.target.selectedOptions, (option) => option.value); setRequest((current) => ({ ...current, group_student_ids: ids, student_id: ids[0] || current.student_id, number_of_students: ids.length })); }}>{(data.student_options || []).map((child) => <option key={child.id} value={child.id}>{child.full_name} · {child.class_arm_name}</option>)}</select></label>}
            <select className="h-10 rounded-md border bg-background px-3 text-sm" value={request.lesson_duration} onChange={(e) => setRequest({ ...request, lesson_duration: e.target.value })}><option>30 minutes</option><option>45 minutes</option><option>60 minutes</option><option>90 minutes</option><option>120 minutes</option></select>
            <label className="text-xs">Preferred time from<input className="mt-1 h-10 w-full rounded-md border bg-background px-3 text-sm" type="time" value={request.preferred_start_time} onChange={(e) => setRequest({ ...request, preferred_start_time: e.target.value })}/></label><label className="text-xs">Preferred time to<input className="mt-1 h-10 w-full rounded-md border bg-background px-3 text-sm" type="time" value={request.preferred_end_time} onChange={(e) => setRequest({ ...request, preferred_end_time: e.target.value })}/></label>
            {request.teaching_mode === 'private' && <Input placeholder="Preferred location / service area" value={request.service_area} onChange={(e) => setRequest({ ...request, service_area: e.target.value })} />}
            <div className="flex flex-wrap gap-3 text-xs">{['Monday','Tuesday','Wednesday','Thursday','Friday','Saturday','Sunday'].map((day) => <label key={day} className="flex items-center gap-1"><input type="checkbox" checked={request.preferred_days.split(',').filter(Boolean).includes(day)} onChange={(e) => setRequest((current) => ({ ...current, preferred_days: e.target.checked ? [...current.preferred_days.split(',').filter(Boolean), day].join(',') : current.preferred_days.split(',').filter((value) => value !== day).join(',') }))} />{day.slice(0,3)}</label>)}</div>
          </div>
          <Button onClick={createRequest} disabled={requestSubmitting || !request.student_id || !request.tutor_application_id}>{requestSubmitting && <Loader2 className="mr-2 h-4 w-4 animate-spin" />}{requestSubmitting ? 'Sending request…' : 'Send tutoring request'}</Button>
        </section>
      )}

      {(role === 'admin' || role === 'principal') && (
        <>
          {role === 'admin' && <section className="surface space-y-3 p-5">
            <h2 className="font-semibold">Tutor applications awaiting review</h2>
            <p className="text-xs text-muted-foreground">Once an application is approved or rejected, it leaves this queue and appears under Tutor management below.</p>
            {data.applications.filter((tutor) => ['pending','more_information'].includes(tutor.status)).length ? data.applications.filter((tutor) => ['pending','more_information'].includes(tutor.status)).map((tutor) => <div key={tutor.id} className="flex flex-wrap items-center justify-between gap-3 border-t py-3"><div className="flex items-center gap-3">{tutor.photo_url ? <img src={tutor.photo_url} alt={tutor.full_name} className="h-12 w-12 rounded-full object-cover" /> : <div className="h-12 w-12 rounded-full bg-muted" />}<div><p className="text-sm font-medium">{tutor.full_name || tutor.teacher_email}</p><p className="text-xs text-muted-foreground">{tutor.subjects?.join(', ')} · {tutor.classes?.join(', ')}</p><p className="mt-1 text-xs">{tutor.description}</p><Badge>{tutor.status === 'more_information' ? 'More information requested' : 'Pending review'}</Badge></div></div><div className="flex flex-wrap gap-2"><Button size="sm" onClick={() => updateApplication(tutor.id, 'approved')}>Approve</Button><Button size="sm" variant="outline" onClick={() => updateApplication(tutor.id, 'more_information')}>More information</Button><Button size="sm" variant="outline" onClick={() => updateApplication(tutor.id, 'rejected')}>Reject</Button></div></div>) : <p className="text-xs text-muted-foreground">No applications are awaiting review.</p>}
          </section>}
          <section className="surface space-y-3 p-5">
            <div className="flex flex-wrap items-center justify-between gap-2"><div><h2 className="font-semibold">{role === 'admin' ? 'Tutor management' : 'Tutoring oversight'}</h2><p className="text-xs text-muted-foreground">Approved, rejected and suspended tutor applications are listed here.</p></div><Button size="sm" variant="outline" onClick={() => { const rows=[['Tutor','Email','Status','Subjects','Classes','Reviews','Average rating'],...data.applications.map((tutor) => [tutor.full_name,tutor.teacher_email,tutor.status,(tutor.subjects||[]).join('; '),(tutor.classes||[]).join('; '),tutor.review_count||0,tutor.rating_average||''])]; const csv=rows.map((row) => row.map((value) => `"${String(value ?? '').replaceAll('"','""')}"`).join(',')).join('\n'); const url=URL.createObjectURL(new Blob([csv],{type:'text/csv;charset=utf-8'})); const link=document.createElement('a'); link.href=url; link.download='tutoring-tutors-report.csv'; link.click(); URL.revokeObjectURL(url); }}>Export tutor report</Button></div>
            {managedApplications.length ? managedApplications.map((tutor) => <div key={tutor.id} className="flex flex-wrap items-center justify-between gap-3 border-t py-3"><div className="flex items-center gap-3">{tutor.photo_url ? <img src={tutor.photo_url} alt={tutor.full_name} className="h-12 w-12 rounded-full object-cover" /> : <div className="h-12 w-12 rounded-full bg-muted" />}<div><p className="text-sm font-medium">{tutor.full_name || tutor.teacher_email}</p><p className="text-xs text-muted-foreground">{tutor.subjects?.join(', ')} · {tutor.classes?.join(', ')}</p><p className="mt-1 text-xs">{tutor.description}</p><Badge>{tutor.status}</Badge></div></div><div className="flex flex-wrap gap-2">{role === 'admin' && <>{tutor.status === 'approved' ? <Button size="sm" variant="outline" onClick={() => updateApplication(tutor.id, 'suspended')}>Suspend tutor</Button> : <Button size="sm" onClick={() => updateApplication(tutor.id, 'approved')}>Approve / reinstate</Button>}{tutor.status === 'approved' && <Button size="sm" variant="outline" onClick={() => updateApplication(tutor.id, 'rejected')}>Remove approval</Button>}</>}</div></div>) : <p className="text-xs text-muted-foreground">No decided tutor applications yet.</p>}
          </section>
        </>
      )}

      {data.requests.length > 0 && (
        <section className="surface space-y-3 p-5">
          <h2 className="font-semibold">Tutoring requests</h2>
          {data.requests.map((item) => (
            <div key={item.id} className="border-t py-3">
              <div className="flex flex-wrap items-center justify-between gap-2"><div><p className="text-sm font-medium">{item.subject} · {item.tutor_name || item.teacher_email}</p><p className="text-xs text-muted-foreground">{item.student_name}{item.group_students?.length > 1 ? ` + ${item.group_students.length - 1} group student(s)` : ''} · {item.teaching_mode} · {item.arrangement} · {item.status}</p></div><Badge>{item.status}</Badge></div>
              {item.quotation && <p className="mt-2 text-xs">Quotation: {naira(item.quotation.total)} total · Teaching {naira(item.quotation.teaching_fee)} per {item.quotation.price_unit?.replace('_',' ') || 'lesson'} · Transport {naira(item.quotation.transportation_fee)} · {item.quotation.number_of_lessons} lessons · {item.quotation.payment_arrangement === 'per_lesson' ? 'Pay per lesson' : 'Package upfront'} · Revision {item.revision_count}</p>}
              {role === 'teacher' && ['pending', 'accepted_for_quotation'].includes(item.status) && <div className="mt-3 flex flex-wrap gap-2"><Button size="sm" onClick={() => updateRequest(item.id, 'accept')}>Accept for quotation</Button><Button size="sm" variant="outline" onClick={() => updateRequest(item.id, 'decline')}>Decline</Button></div>}
              {role === 'teacher' && ['accepted_for_quotation', 'quotation_sent'].includes(item.status) && <div className="mt-3 grid gap-2 sm:grid-cols-3"><Input type="number" placeholder="Teaching fee" value={quotation[item.id]?.teaching_fee || ''} onChange={(e) => setQuotation({ ...quotation, [item.id]: { ...quotation[item.id], teaching_fee: e.target.value } })} />{item.teaching_mode === 'private' && <Input type="number" placeholder="Transportation fee" value={quotation[item.id]?.transportation_fee || ''} onChange={(e) => setQuotation({ ...quotation, [item.id]: { ...quotation[item.id], transportation_fee: e.target.value } })} />}<Input type="number" min="1" placeholder="Number of lessons" value={quotation[item.id]?.number_of_lessons || ''} onChange={(e) => setQuotation({ ...quotation, [item.id]: { ...quotation[item.id], number_of_lessons: e.target.value } })} /><Input placeholder="Schedule" value={quotation[item.id]?.schedule || ''} onChange={(e) => setQuotation({ ...quotation, [item.id]: { ...quotation[item.id], schedule: e.target.value } })} /><select className="h-10 rounded-md border bg-background px-3 text-sm" value={quotation[item.id]?.payment_arrangement || 'package_upfront'} onChange={(e) => setQuotation({ ...quotation, [item.id]: { ...quotation[item.id], payment_arrangement: e.target.value } })}><option value="package_upfront">Package payment upfront</option><option value="per_lesson">Pay per lesson</option></select><select className="h-10 rounded-md border bg-background px-3 text-sm" value={quotation[item.id]?.settlement_arrangement || 'package_completion'} onChange={(e) => setQuotation({ ...quotation, [item.id]: { ...quotation[item.id], settlement_arrangement: e.target.value } })}><option value="package_completion">Teacher paid after package completion</option><option value="per_lesson_completion">Teacher paid after each confirmed lesson</option></select><Button size="sm" onClick={() => updateRequest(item.id, 'quotation', quotation[item.id] || {})}>{item.status === 'quotation_sent' ? 'Submit revised quotation' : 'Submit quotation'}</Button></div>}
              {['parent','student'].includes(role) && item.status === 'quotation_sent' && <div className="mt-3 flex gap-2"><Button size="sm" onClick={() => updateRequest(item.id, 'accept_quotation')}>Accept quotation</Button><Button size="sm" variant="outline" onClick={() => updateRequest(item.id, 'decline')}>Decline</Button></div>}
              {['parent','student'].includes(role) && item.status === 'accepted' && !paymentAlreadyRecorded(item) && <div className="mt-3 grid gap-2 sm:grid-cols-3">{item.quotation?.payment_arrangement === 'per_lesson' && <select className="h-10 rounded-md border bg-background px-3 text-sm" value={paymentLessonNumbers[item.id] || '1'} onChange={(e) => setPaymentLessonNumbers((current) => ({ ...current, [item.id]: e.target.value }))}>{Array.from({ length: Number(item.quotation.number_of_lessons || 1) }, (_, index) => <option key={index + 1} value={index + 1}>Pay for lesson {index + 1}</option>)}</select>}<input type="file" accept="image/*,.pdf" className="text-xs" onChange={(e) => setPaymentProofs((current) => ({ ...current, [item.id]: e.target.files?.[0] || null }))} /><Input placeholder="Transfer reference (optional)" value={paymentReferences[item.id] || ''} onChange={(e) => setPaymentReferences((current) => ({ ...current, [item.id]: e.target.value }))} /><Button size="sm" disabled={paymentBusy || !paymentProofs[item.id]} onClick={() => createPayment(item.id, Number(paymentLessonNumbers[item.id] || 1))}>Submit bank-transfer proof</Button>{request.student_id && <Button size="sm" variant="outline" disabled={paymentBusy} onClick={() => payTutoringOnline(item.id, request.student_id, Number(paymentLessonNumbers[item.id] || 1), item.quotation?.payment_arrangement === 'per_lesson')}>Pay online with Paystack</Button>}</div>}
                      {(role === 'teacher' || role === 'admin') && item.status === 'accepted' && <div className="mt-3 grid gap-2 sm:grid-cols-4"><select className="h-10 rounded-md border bg-background px-3 text-sm" value={lesson[item.id]?.lesson_number || '1'} onChange={(e) => setLesson({ ...lesson, [item.id]: { ...lesson[item.id], lesson_number: Number(e.target.value) } })}>{Array.from({ length: Number(item.quotation?.number_of_lessons || 1) }, (_, index) => <option key={index + 1} value={index + 1}>Lesson {index + 1}</option>)}</select><Input type="date" value={lesson[item.id]?.date || ''} onChange={(e) => setLesson({ ...lesson, [item.id]: { ...lesson[item.id], date: e.target.value } })} /><Input type="time" value={lesson[item.id]?.time || ''} onChange={(e) => setLesson({ ...lesson, [item.id]: { ...lesson[item.id], time: e.target.value } })} /><Input placeholder={item.teaching_mode === 'online' ? 'Meeting link' : 'Agreed venue'} value={item.teaching_mode === 'online' ? lesson[item.id]?.meeting_link || '' : lesson[item.id]?.venue || ''} onChange={(e) => setLesson({ ...lesson, [item.id]: { ...lesson[item.id], ...(item.teaching_mode === 'online' ? { meeting_link: e.target.value } : { venue: e.target.value }) } })} /><Button size="sm" onClick={() => scheduleLesson(item.id)}><CalendarDays className="mr-2 h-4 w-4" />Schedule</Button></div>}
            </div>
          ))}
        </section>
      )}

      {data.lessons.length > 0 && (
        <section className="surface p-5"><h2 className="mb-3 font-semibold">Tutoring timetable</h2>{data.lessons.map((item) => <div key={item.id} className="flex flex-wrap justify-between gap-2 border-t py-3 text-sm"><div><p className="font-medium">{item.subject} · {item.student_name}</p><p className="text-xs text-muted-foreground">{item.date} · {item.time} · {item.duration} · {item.teaching_mode} · {item.status}</p>{item.teaching_mode === 'online' && item.meeting_link && <a className="text-xs text-primary underline" href={item.meeting_link} target="_blank" rel="noreferrer">Open meeting</a>}{item.parent_confirmation && <p className="text-xs text-muted-foreground">{item.parent_confirmation === 'dispute_resolved_against_tutor' ? 'The school upheld the lesson dispute; this lesson is not eligible for tutor payout.' : `Parent confirmation: ${item.parent_confirmation}`}</p>}</div>{role === 'teacher' && ['scheduled','rescheduled','reschedule_requested','cancellation_requested'].includes(item.status) && <div className="flex flex-wrap gap-2"><Button size="sm" variant="outline" onClick={async () => { try { const attendance = window.prompt('Student attendance (present / absent):', 'present'); if (attendance === null) return; const lesson_report = window.prompt('Brief lesson report (optional):', '') || ''; await tutoringApi(`/lessons/${item.id}`, { method: 'PATCH', body: JSON.stringify({ status: 'completed', attendance, lesson_report }) }); await load(); setMessage('Lesson marked completed. Waiting for parent confirmation.'); } catch (error) { setMessage(error.message); } }}>Mark completed</Button><Button size="sm" variant="outline" onClick={async () => { try { await tutoringApi(`/lessons/${item.id}`, { method: 'PATCH', body: JSON.stringify({ status: 'cancelled' }) }); await load(); setMessage('Lesson cancellation recorded.'); } catch (error) { setMessage(error.message); } }}>Cancel lesson</Button><Button size="sm" variant="outline" onClick={async () => { const date=window.prompt('New lesson date (YYYY-MM-DD):',item.date); if(!date)return; const time=window.prompt('New lesson time (HH:MM):',item.time); if(!time)return; try { await tutoringApi(`/lessons/${item.id}`, { method: 'PATCH', body: JSON.stringify({ status: 'rescheduled', date, time }) }); await load(); setMessage('Lesson rescheduled.'); } catch (error) { setMessage(error.message); } }}>Reschedule</Button></div>}{role === 'parent' && ['scheduled','rescheduled'].includes(item.status) && <div className="flex gap-2"><Button size="sm" variant="outline" onClick={async () => { const message=window.prompt('Optional reason for requesting cancellation:') || ''; try { await tutoringApi(`/lessons/${item.id}`, { method: 'PATCH', body: JSON.stringify({ action: 'request_cancellation', message }) }); await load(); setMessage('Cancellation request sent to the tutor and school.'); } catch (error) { setMessage(error.message); } }}>Request cancellation</Button><Button size="sm" variant="outline" onClick={async () => { const message=window.prompt('Preferred alternative date and time:') || ''; try { await tutoringApi(`/lessons/${item.id}`, { method: 'PATCH', body: JSON.stringify({ action: 'request_reschedule', message }) }); await load(); setMessage('Rescheduling request sent to the tutor and school.'); } catch (error) { setMessage(error.message); } }}>Request reschedule</Button></div>}{role === 'parent' && item.status === 'completed' && !item.parent_confirmation && <div className="flex gap-2"><Button size="sm" onClick={async () => { try { await tutoringApi(`/lessons/${item.id}`, { method: 'PATCH', body: JSON.stringify({ action: 'confirm_completion' }) }); await load(); setMessage('Lesson completion confirmed.'); } catch (error) { setMessage(error.message); } }}>Confirm lesson</Button><Button size="sm" variant="outline" onClick={async () => { const message = window.prompt('Describe the problem with this lesson:'); if (message === null) return; try { await tutoringApi(`/lessons/${item.id}`, { method: 'PATCH', body: JSON.stringify({ action: 'report_problem', message }) }); await load(); setMessage('Problem reported to the school.'); } catch (error) { setMessage(error.message); } }}>Report problem</Button></div>}{role === 'parent' && item.status === 'completed' && item.parent_confirmation === 'confirmed' && !data.reviews.some((review) => review.request_id === item.request_id) && <Button size="sm" variant="outline" onClick={() => submitReview(item)}>Review tutor</Button>}</div>)}</section>
      )}

      {role === 'student' && data.lessons.length > 0 && (
        <section className="surface space-y-3 p-5">
          <h2 className="font-semibold">Manage my tutoring lessons</h2>
          {data.lessons.map((item) => (
            <div key={item.id} className="border-t py-3 text-sm">
              <p className="font-medium">{item.subject} · {item.date} · {item.time}</p>
              {['scheduled','rescheduled'].includes(item.status) && <div className="mt-2 flex flex-wrap gap-2"><Button size="sm" variant="outline" onClick={() => updateLesson(item.id, { action:'request_cancellation', message:window.prompt('Optional reason for cancellation:') || '' }, 'Cancellation request sent to the tutor and school.')}>Request cancellation</Button><Button size="sm" variant="outline" onClick={() => updateLesson(item.id, { action:'request_reschedule', message:window.prompt('Preferred alternative date and time:') || '' }, 'Rescheduling request sent to the tutor and school.')}>Request reschedule</Button></div>}
              {item.status === 'completed' && !item.parent_confirmation && <div className="mt-2 flex flex-wrap gap-2"><Button size="sm" onClick={() => updateLesson(item.id, { action:'confirm_completion' }, 'Lesson completion confirmed.')}>Confirm lesson</Button><Button size="sm" variant="outline" onClick={() => { const message=window.prompt('Describe the problem with this lesson:'); if(message!==null)updateLesson(item.id, { action:'report_problem', message }, 'Problem reported to the school.'); }}>Report problem</Button></div>}
            </div>
          ))}
        </section>
      )}
      {role === 'admin' && data.lessons.some((item) => ['cancellation_requested','reschedule_requested'].includes(item.status) || item.parent_confirmation === 'disputed') && (
        <section className="surface space-y-3 p-5">
          <h2 className="font-semibold">Tutoring lesson resolutions</h2>
          {data.lessons.filter((item) => ['cancellation_requested','reschedule_requested'].includes(item.status) || item.parent_confirmation === 'disputed').map((item) => (
            <div key={item.id} className="border-t py-3">
              <p className="text-sm font-medium">{item.subject} · {item.student_name} · {item.status}</p>
              {item.parent_request_note && <p className="text-xs text-muted-foreground">Parent note: {item.parent_request_note}</p>}
              {item.parent_dispute_note && <p className="text-xs text-muted-foreground">Dispute: {item.parent_dispute_note}</p>}
              {item.status === 'cancellation_requested' && <div className="mt-2 flex gap-2"><Button size="sm" onClick={() => updateLesson(item.id, { action:'resolve_cancellation', resolution:'approved' }, 'Cancellation approved.')}>Approve cancellation</Button><Button size="sm" variant="outline" onClick={() => updateLesson(item.id, { action:'resolve_cancellation', resolution:'rejected' }, 'Cancellation request rejected.')}>Reject cancellation</Button></div>}
              {item.status === 'reschedule_requested' && <div className="mt-2 flex gap-2"><Button size="sm" onClick={() => { const date=window.prompt('Approved new lesson date (YYYY-MM-DD):',item.date); if(!date)return; const time=window.prompt('Approved new lesson time (HH:MM):',item.time); if(!time)return; updateLesson(item.id, { action:'resolve_reschedule', resolution:'approved', date, time }, 'Reschedule approved.'); }}>Approve reschedule</Button><Button size="sm" variant="outline" onClick={() => updateLesson(item.id, { action:'resolve_reschedule', resolution:'rejected' }, 'Reschedule request rejected.')}>Reject reschedule</Button></div>}
              {item.parent_confirmation === 'disputed' && <div className="mt-2 flex gap-2"><Button size="sm" onClick={() => updateLesson(item.id, { action:'resolve_dispute', resolution:'confirmed' }, 'Lesson confirmed; payout eligibility recalculated.')}>Dismiss dispute and confirm lesson</Button><Button size="sm" variant="outline" onClick={() => updateLesson(item.id, { action:'resolve_dispute', resolution:'rejected' }, 'Dispute upheld; lesson remains ineligible for payout.')}>Uphold dispute</Button></div>}
            </div>
          ))}
        </section>
      )}
      {role === 'student' && data.lessons.some((item) => item.status === 'completed' && item.parent_confirmation === 'confirmed') && (
        <section className="surface p-5"><h2 className="mb-3 font-semibold">Tutoring reviews</h2>{data.lessons.filter((item) => item.status === 'completed' && item.parent_confirmation === 'confirmed' && !data.reviews.some((review) => review.request_id === item.request_id)).map((item) => <div key={item.id} className="flex items-center justify-between gap-2 border-t py-3 text-sm"><span>{item.subject} · {item.tutor_name}</span><Button size="sm" variant="outline" onClick={() => submitReview(item)}>Review tutor</Button></div>)}</section>
      )}
      {data.reviews?.length > 0 && <section className="surface p-5"><h2 className="mb-3 font-semibold">Tutoring reviews and feedback</h2>{data.reviews.map((review) => <div key={review.id} className="border-t py-3 text-sm"><div className="flex flex-wrap justify-between gap-2"><strong>{review.tutor_name} · {review.subject}</strong><span>Overall {review.overall_rating}/5</span></div><p className="text-xs text-muted-foreground">Teaching {review.teaching_quality}/5 · Punctuality {review.punctuality}/5 · Communication {review.communication}/5</p>{review.comment && <p className="mt-1 text-sm">{review.comment}</p>}</div>)}</section>}

      {data.payments.length > 0 && (
        <section className="surface p-5"><h2 className="mb-3 font-semibold">Tutoring financial records</h2>{data.payments.map((payment) => <div key={payment.id} className="flex flex-wrap items-center justify-between gap-2 border-t py-3 text-sm"><div><p className="font-medium">{payment.subject} · {payment.student_name}</p><p className="text-xs text-muted-foreground">{naira(payment.amount)} · {payment.payment_method || 'Payment method'} · {payment.reference || 'No reference'} · Commission {naira(payment.commission_amount)} · Tutor earnings {naira(payment.tutor_earnings)} · {payment.status}</p>{payment.receipt_uri && (role === 'bursar' || role === 'admin') && <a className="text-xs text-primary underline" href={payment.receipt_uri} target="_blank" rel="noreferrer">View submitted proof</a>}</div>{(role === 'bursar' || role === 'admin') && <div className="flex gap-2"><Button size="sm" disabled={!payment.receipt_uri && !payment.gateway_verified} onClick={() => updatePayment(payment.id, 'paid')}>Approve verified payment</Button><Button size="sm" variant="outline" onClick={() => updatePayment(payment.id, 'declined')}>Decline</Button><Button size="sm" variant="outline" disabled={payment.status !== 'paid'} onClick={() => updatePayment(payment.id, 'refunded')}>Record refund</Button></div>}</div>)}</section>
      )}

      {(role === 'admin' || role === 'bursar' || role === 'teacher') && data.payouts?.length > 0 && <section className="surface p-5"><h2 className="mb-3 font-semibold">Teacher payout history</h2>{data.payouts.map((payout) => <div key={payout.id} className="flex flex-wrap justify-between gap-2 border-t py-2 text-sm"><span>{payout.teacher_name} · {payout.paid_on} · {payout.reference}</span><strong>{naira(payout.amount)}</strong></div>)}</section>}
      {(role === 'bursar' || role === 'admin') && <section className="surface p-5"><h2 className="mb-3 font-semibold">Record teacher payout</h2><p className="mb-3 text-xs text-muted-foreground">Payouts are limited by the teacher's eligible, confirmed tutoring earnings.</p>{data.applications.filter((tutor) => tutor.status === 'approved').map((tutor) => <div key={tutor.id} className="flex flex-wrap items-center justify-between gap-2 border-t py-2 text-sm"><span>{tutor.full_name} · {tutor.teacher_email}</span><Button size="sm" variant="outline" onClick={() => recordPayout(tutor)}>Record payout</Button></div>)}</section>}
    </div>
  );
}
