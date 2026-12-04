import { useEffect, useState } from 'react';
import { base44 } from '@/api/base44Client';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Label } from '@/components/ui/label';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select';
import { Image } from '@/components/ui/image';
import { Fingerprint, KeyRound, Loader2, Upload, UserCircle2, Mail, ShieldCheck, IdCard, Printer, Trash2 } from 'lucide-react';
import { registerPasskey } from '@/lib/passkeys';

// Shared by all portal roles. Email changes are verified independently by OTP.
export default function ProfileSection({ student, settings, profile, user, staffProfile = null, promotionHistory = [], transferHistory = [], onSaved }) {
  const isStudent = !!student;
  const source = student || staffProfile || profile || {};
  const [form, setForm] = useState({
    full_name: source.full_name || user?.full_name || '',
    date_of_birth: source.date_of_birth || '', gender: source.gender || '',
    nationality: source.nationality || '', phone: source.phone || '',
    address: source.address || '', photo_url: source.photo_url || '',
  });
  const [saving, setSaving] = useState(false);
  const [uploading, setUploading] = useState(false);
  const [saved, setSaved] = useState(false);
  const [newEmail, setNewEmail] = useState('');
  const [password, setPassword] = useState('');
  const [requestId, setRequestId] = useState('');
  const [code, setCode] = useState('');
  const [emailBusy, setEmailBusy] = useState(false);
  const [emailMessage, setEmailMessage] = useState('');
  const [emailError, setEmailError] = useState('');
  const [passkeys, setPasskeys] = useState([]);
  const [passkeyLoading, setPasskeyLoading] = useState(true);
  const [passkeyBusy, setPasskeyBusy] = useState(false);
  const [passkeyError, setPasskeyError] = useState('');
  const [passkeyMessage, setPasskeyMessage] = useState('');
  const supportsPasskey = typeof window !== 'undefined'
    && window.isSecureContext
    && !!window.PublicKeyCredential
    && !!navigator.credentials;
  const canManageBankDetails = ['teacher', 'staff', 'principal', 'bursar', 'librarian', 'admin'].includes(user?.primary_role || user?.role);
  const [bankDetails, setBankDetails] = useState({ bank_name: '', account_name: '', account_number: '' });
  const [bankBusy, setBankBusy] = useState(false);
  const [bankMessage, setBankMessage] = useState('');
  const [bankError, setBankError] = useState('');
  useEffect(() => { if (!canManageBankDetails) return; fetch('/api/payroll/my-bank-details', { credentials: 'include' }).then(async response => { const data = await response.json().catch(() => ({})); if (!response.ok) throw new Error(data.error || 'Could not load your payment details.'); setBankDetails(data); }).catch(error => setBankError(error.message)); }, [user?.email, user?.role]);
  useEffect(() => {
    let active = true;
    setPasskeyLoading(true);
    base44.auth.passkeys()
      .then((result) => { if (active) setPasskeys(result.items || []); })
      .catch((error) => { if (active) setPasskeyError(error.message || 'Could not load passkeys.'); })
      .finally(() => { if (active) setPasskeyLoading(false); });
    return () => { active = false; };
  }, [user?.id]);
  const set = (key, value) => setForm((f) => ({ ...f, [key]: value }));

  const addPasskey = async () => {
    setPasskeyBusy(true); setPasskeyError(''); setPasskeyMessage('');
    try {
      await registerPasskey();
      const result = await base44.auth.passkeys();
      setPasskeys(result.items || []);
      setPasskeyMessage('Passkey added. You can use it the next time you sign in.');
    } catch (error) {
      setPasskeyError(error.message || 'Could not add this passkey.');
    } finally { setPasskeyBusy(false); }
  };

  const removePasskey = async (credentialId) => {
    if (!window.confirm('Remove this passkey from your account? You can still sign in with your password.')) return;
    setPasskeyBusy(true); setPasskeyError(''); setPasskeyMessage('');
    try {
      await base44.auth.removePasskey(credentialId);
      setPasskeys((current) => current.filter((passkey) => passkey.credential_id !== credentialId));
      setPasskeyMessage('Passkey removed.');
    } catch (error) {
      setPasskeyError(error.message || 'Could not remove this passkey.');
    } finally { setPasskeyBusy(false); }
  };

  useEffect(() => {
    setForm({ full_name: source.full_name || user?.full_name || '', date_of_birth: source.date_of_birth || '', gender: source.gender || '', nationality: source.nationality || '', phone: source.phone || '', address: source.address || '', photo_url: source.photo_url || '' });
  }, [source.id, source.full_name, source.date_of_birth, source.gender, source.nationality, source.phone, source.address, source.photo_url, user?.full_name]);

  const upload = async (event) => {
    const file = event.target.files?.[0];
    if (!file) return;
    setUploading(true);
    try { const { file_url } = await base44.integrations.Core.UploadPublicFile({ file }); set('photo_url', file_url); }
    finally { setUploading(false); event.target.value = ''; }
  };

  const save = async () => {
    setSaving(true); setSaved(false); setEmailError('');
    try {
      if (isStudent) {
        await base44.entities.Student.update(student.id, { full_name: form.full_name, date_of_birth: form.date_of_birth || undefined, gender: form.gender || undefined, nationality: form.nationality, phone: form.phone, address: form.address, photo_url: form.photo_url });
      } else {
        // Empty enum/date fields are stored as NULL, not empty strings; the API validates enums.
        const cleanForm = Object.fromEntries(Object.entries(form).map(([key, value]) => [key, value === '' ? null : value]));
        const payload = { ...cleanForm, email: user?.email, full_name: form.full_name };
        if (staffProfile?.id) await base44.entities.StaffProfile.update(staffProfile.id, payload);
        else if (profile?.id) await base44.entities.PortalProfile.update(profile.id, payload);
        else await base44.entities.PortalProfile.create(payload);
      }
      if (form.full_name && form.full_name !== user?.full_name) await base44.auth.updateMe({ full_name: form.full_name });
      setSaved(true); onSaved?.();
    } catch (error) { setEmailError(error.message || 'Could not save profile changes.'); }
    finally { setSaving(false); }
  };

  const requestEmailChange = async () => {
    setEmailBusy(true); setEmailError(''); setEmailMessage('');
    setRequestId(''); setCode('');
    try {
      const result = await base44.auth.requestEmailChange(newEmail, password);
      setRequestId(result.request_id); setEmailMessage(`Verification code sent to ${newEmail}. It expires in 15 minutes.`);
    } catch (error) { setEmailError(error.message); }
    finally { setEmailBusy(false); }
  };

  const saveBankDetails = async () => {
    setBankBusy(true); setBankMessage(''); setBankError('');
    try { const response = await fetch('/api/payroll/my-bank-details', { method: 'PUT', credentials: 'include', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(bankDetails) }); const data = await response.json().catch(() => ({})); if (!response.ok) throw new Error(data.error || 'Could not save payment details.'); setBankMessage(data.message || 'Payment details submitted for Bursary review.'); setBankDetails(current => ({ ...current, pending_change: { status: 'pending' } })); } catch (error) { setBankError(error.message); } finally { setBankBusy(false); }
  };

  const verifyEmailChange = async () => {
    setEmailBusy(true); setEmailError(''); setEmailMessage('');
    try {
      await base44.auth.verifyEmailChange(requestId, code);
      setEmailMessage('Email changed successfully. Reloading your account…');
      window.location.reload();
    } catch (error) { setEmailError(error.message); }
    finally { setEmailBusy(false); }
  };

  return (
    <div className="grid gap-5 lg:grid-cols-[220px_1fr]">
      <div className="surface h-fit p-5 text-center">
        <div className="mx-auto h-28 w-28 overflow-hidden rounded-full border border-border bg-muted">
          {form.photo_url ? <Image src={form.photo_url} alt={form.full_name} className="h-full w-full" fittingType="fill" /> : <div className="flex h-full w-full items-center justify-center text-muted-foreground"><UserCircle2 className="h-10 w-10" /></div>}
        </div>
        <label className="mt-3 inline-block"><input type="file" accept="image/*" className="hidden" onChange={upload} disabled={uploading} /><Button asChild variant="outline" size="sm" className="gap-2" disabled={uploading}><span>{uploading ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Upload className="h-3.5 w-3.5" />} Change photo</span></Button></label>
        <p className="mt-2 text-[11px] text-muted-foreground">JPG or PNG, square works best.</p>
      </div>
      <div className="space-y-4">
        <section className="surface space-y-4 p-5">
          <h2 className="text-sm font-semibold">Personal details</h2>
          <div className="grid gap-3 sm:grid-cols-2">
            <Field label={isStudent ? 'Full name' : 'Your name'} value={form.full_name} onChange={(v) => set('full_name', v)} />
            <Field label="Phone number" value={form.phone} onChange={(v) => set('phone', v)} placeholder="0803 000 0000" />
            <Field label="Date of birth" type="date" value={form.date_of_birth} onChange={(v) => set('date_of_birth', v)} />
            <Field label="Nationality" value={form.nationality} onChange={(v) => set('nationality', v)} placeholder="Nigerian" />
            <div className="space-y-1.5"><Label className="text-[11px] uppercase tracking-wide text-muted-foreground">Gender</Label><Select value={form.gender || 'unset'} onValueChange={(v) => set('gender', v === 'unset' ? '' : v)}><SelectTrigger><SelectValue placeholder="Not set" /></SelectTrigger><SelectContent><SelectItem value="unset">Not set</SelectItem><SelectItem value="Male">Male</SelectItem><SelectItem value="Female">Female</SelectItem></SelectContent></Select></div>
            <Field label="Address" value={form.address} onChange={(v) => set('address', v)} placeholder="House, street, town" />
          </div>
          {isStudent && <div className="space-y-3 rounded-lg bg-muted/50 p-4"><h3 className="text-sm font-semibold">School record</h3><div className="grid gap-2 text-xs sm:grid-cols-2"><p>Admission number: {student.admission_no || '—'}</p><p>Current class: {student.class_arm_name || student.level || '—'}</p><p>Track: {student.track || '—'}</p><p>Guardian: {student.guardian_name || '—'}</p><p>Guardian phone: {student.guardian_phone || '—'}</p><p>Guardian email: {student.guardian_email || '—'}</p></div><p className="text-[11px] text-muted-foreground">Class, admission number and guardian details are managed by the school office.</p></div>}
          {isStudent && <section className="space-y-3 border-t pt-4">
            <div className="flex flex-wrap items-center justify-between gap-3">
              <div><h3 className="text-sm font-semibold">Student ID card</h3><p className="text-xs text-muted-foreground">Generate a print-ready card from your current school record.</p></div>
              <Button type="button" variant="outline" size="sm" className="gap-2" onClick={() => window.print()}><Printer className="h-4 w-4" /> Generate / print ID card</Button>
            </div>
            <div id="student-id-card" className="surface flex min-h-44 max-w-md overflow-hidden rounded-xl border border-primary/30 bg-gradient-to-br from-primary/10 via-background to-background p-4 shadow-sm">
              <style>{`@media print {
                @page { size: 86mm 54mm; margin: 0; }
                body * { visibility: hidden !important; }
                #student-id-card, #student-id-card * { visibility: visible !important; }
                #student-id-card { position: fixed !important; inset: 0 auto auto 0 !important; width: 86mm !important; height: 54mm !important; min-height: 0 !important; max-width: none !important; margin: 0 !important; border-radius: 0 !important; box-shadow: none !important; print-color-adjust: exact; -webkit-print-color-adjust: exact; }
                #student-id-card .id-card-print-hide { display: none !important; }
              }`}</style>
              <div className="flex min-w-0 flex-1 flex-col justify-between">
                <div className="flex items-center gap-2 text-primary"><IdCard className="h-5 w-5 shrink-0" /><div className="min-w-0"><p className="truncate text-[10px] font-semibold uppercase tracking-wider">{settings?.school_name || 'School ID'}</p><p className="text-[9px] text-muted-foreground">STUDENT IDENTIFICATION</p></div></div>
                <div><p className="line-clamp-2 text-sm font-bold">{student.full_name || user?.full_name || 'Student'}</p><p className="mt-1 text-[10px] text-muted-foreground">Admission no. <span className="font-semibold text-foreground">{student.admission_no || 'Not assigned'}</span></p><p className="text-[10px] text-muted-foreground">Class <span className="font-semibold text-foreground">{student.class_arm_name || student.level || 'Not assigned'}</span></p></div>
              </div>
              <div className="ml-3 flex w-20 shrink-0 flex-col items-center justify-between">
                <div className="h-20 w-16 overflow-hidden rounded-md border border-border bg-muted">{student.photo_url ? <Image src={student.photo_url} alt={`${student.full_name || 'Student'} ID photo`} className="h-full w-full" fittingType="fill" /> : <UserCircle2 className="h-full w-full p-3 text-muted-foreground" />}</div>
                <p className="id-card-print-hide text-[8px] text-muted-foreground">Keep this card with you</p>
              </div>
            </div>
          </section>}
          {isStudent && (promotionHistory.length > 0 || transferHistory.length > 0) && <section className="space-y-2 border-t pt-4"><h3 className="text-sm font-semibold">Class history</h3>{promotionHistory.map((record) => <div key={`promotion-${record.id}`} className="rounded-md bg-muted/40 p-2 text-xs"><p><span className="font-medium">Promotion:</span> {record.from_class || 'New admission'} → {record.to_class}</p><p className="text-muted-foreground">{record.session_id} · {record.promotion_date}</p></div>)}{transferHistory.map((record) => <div key={`transfer-${record.id}`} className="rounded-md bg-muted/40 p-2 text-xs"><p><span className="font-medium">Transfer:</span> {record.from_class || 'Previous class'} → {record.to_class}</p><p className="text-muted-foreground">{record.transfer_date}{record.reason ? ` · ${record.reason}` : ''}</p></div>)}</section>}
          <div className="flex items-center gap-3"><Button onClick={save} disabled={saving}>{saving && <Loader2 className="mr-2 h-4 w-4 animate-spin" />} Save changes</Button>{saved && <span className="text-xs text-success">Profile updated</span>}</div>
        </section>
        <section className="surface space-y-3 p-5">
          <div className="flex items-center gap-2"><Fingerprint className="h-4 w-4 text-primary" /><h2 className="text-sm font-semibold">Passkey sign-in</h2></div>
          <p className="text-xs text-muted-foreground">Add a passkey on this device to sign in with Face ID, fingerprint, or your device passcode. Your biometric data and device passcode stay on your device. Password sign-in remains available; privileged staff still verify their email at sign-in.</p>
          {!supportsPasskey && <p className="rounded-md bg-warning/10 p-3 text-xs text-warning">Passkeys require a supported browser on HTTPS (localhost is supported for development).</p>}
          {passkeyLoading ? <p className="text-xs text-muted-foreground">Loading your registered passkeys…</p> : passkeys.length > 0 ? (
            <div className="space-y-2">
              {passkeys.map((passkey, index) => (
                <div key={passkey.credential_id} className="flex items-center justify-between gap-3 rounded-md border p-3">
                  <div className="flex items-center gap-2"><KeyRound className="h-4 w-4 text-muted-foreground" /><div><p className="text-sm font-medium">Passkey {index + 1}</p><p className="text-xs text-muted-foreground">Added {new Date(passkey.created_at).toLocaleDateString()}</p></div></div>
                  <Button type="button" variant="outline" size="sm" className="gap-1" onClick={() => removePasskey(passkey.credential_id)} disabled={passkeyBusy}><Trash2 className="h-3.5 w-3.5" /> Remove</Button>
                </div>
              ))}
            </div>
          ) : !passkeyLoading && <p className="text-xs text-muted-foreground">No passkeys have been added to this account.</p>}
          <Button type="button" variant="outline" size="sm" onClick={addPasskey} disabled={!supportsPasskey || passkeyBusy}>
            {passkeyBusy && <Loader2 className="mr-2 h-4 w-4 animate-spin" />} Add a passkey on this device
          </Button>
          {passkeyMessage && <p role="status" className="text-xs text-success">{passkeyMessage}</p>}
          {passkeyError && <p role="alert" className="text-xs text-destructive">{passkeyError}</p>}
        </section>
        <section className="surface space-y-3 p-5">
          <div className="flex items-center gap-2"><Mail className="h-4 w-4 text-primary" /><h2 className="text-sm font-semibold">Login email address</h2></div>
          <p className="text-xs text-muted-foreground">Current email: <strong className="text-foreground">{user?.email || 'Unavailable'}</strong>. Changing it requires your current password and a verification code sent to the new address.</p>
          <div className="grid gap-3 sm:grid-cols-2"><Field label="New email address" value={newEmail} onChange={(value) => { setNewEmail(value); setRequestId(''); setCode(''); setEmailMessage(''); setEmailError(''); }} type="email" /><Field label="Current password" value={password} onChange={setPassword} type="password" /></div>
          <Button type="button" variant="outline" size="sm" onClick={requestEmailChange} disabled={emailBusy || !newEmail.trim() || !password}>{emailBusy && <Loader2 className="mr-2 h-4 w-4 animate-spin" />} Send verification code</Button>
          {requestId && <div className="flex flex-wrap items-end gap-2"><div className="min-w-[180px] flex-1"><Field label="Verification code" value={code} onChange={setCode} placeholder="6-digit code" /></div><Button type="button" size="sm" onClick={verifyEmailChange} disabled={emailBusy || code.trim().length < 6}><ShieldCheck className="mr-2 h-4 w-4" /> Verify and change email</Button></div>}
          {emailMessage && <p role="status" className="text-xs text-success">{emailMessage}</p>}{emailError && <p role="alert" className="text-xs text-destructive">{emailError}</p>}
        </section>
        {canManageBankDetails && <section className="surface space-y-3 p-5"><div><h2 className="text-sm font-semibold">My payment details</h2><p className="text-xs text-muted-foreground">You can correct or change your salary bank details here. Changes are encrypted and sent to the Bursary for review; your current approved details remain in use until the Bursary approves the update.</p></div>{bankDetails.pending_change && <p className="rounded-md bg-warning/10 p-3 text-xs text-warning">A bank-detail change is waiting for Bursary review. You will be notified when it is approved or rejected.</p>}<div className="grid gap-3 sm:grid-cols-2"><Field label="Bank name" value={bankDetails.bank_name} onChange={v => setBankDetails(x => ({ ...x, bank_name: v }))} placeholder="Bank name" disabled={!!bankDetails.pending_change}/><Field label="Account name" value={bankDetails.account_name} onChange={v => setBankDetails(x => ({ ...x, account_name: v }))} placeholder="Name on bank account" disabled={!!bankDetails.pending_change}/><Field label="10-digit account number" value={bankDetails.account_number} onChange={v => setBankDetails(x => ({ ...x, account_number: v.replace(/\D/g, '').slice(0, 10) }))} placeholder="0123456789" disabled={!!bankDetails.pending_change}/></div><Button size="sm" variant="outline" onClick={saveBankDetails} disabled={bankBusy || !!bankDetails.pending_change || !bankDetails.bank_name.trim() || !bankDetails.account_name.trim() || !/^\d{10}$/.test(bankDetails.account_number)}>{bankBusy && <Loader2 className="mr-2 h-4 w-4 animate-spin"/>}{bankDetails.pending_change ? 'Awaiting Bursary review' : 'Submit bank-detail change'}</Button>{bankMessage && <p role="status" className="text-xs text-success">{bankMessage}</p>}{bankError && <p role="alert" className="text-xs text-destructive">{bankError}</p>}</section>}
      </div>
    </div>
  );
}
function Field({ label, value, onChange, placeholder, type = 'text', disabled = false }) { return <div className="space-y-1.5"><Label className="text-[11px] uppercase tracking-wide text-muted-foreground">{label}</Label><Input type={type} value={value || ''} onChange={(e) => onChange(e.target.value)} placeholder={placeholder} disabled={disabled} /></div>; }
