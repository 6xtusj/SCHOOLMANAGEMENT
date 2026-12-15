import { useCallback, useEffect, useState } from 'react';
import { base44 } from '@/api/base44Client';
import AppShell from '@/components/AppShell';
import PageHeader from '@/components/PageHeader';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Label } from '@/components/ui/label';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select';
import { Switch } from '@/components/ui/switch';
import { items } from '@/lib/school';
import { refreshSchoolSettings } from '@/lib/schoolSettings';
import SettingsSection from '@/components/SettingsSection';
import { Check, Loader2 } from 'lucide-react';
import { Link } from 'react-router-dom';
import PublicSiteEditor from '@/components/admin/PublicSiteEditor';
import AcademicPeriodManager from '@/components/admin/AcademicPeriodManager';


function readCsrfCookie() {
  const prefix = 'school_csrf_token=';
  return document.cookie.split('; ').find((cookie) => cookie.startsWith(prefix))?.slice(prefix.length) || '';
}

async function adminApiRequest(path, options = {}) {
  const method = (options.method || 'GET').toUpperCase();
  const unsafe = !['GET', 'HEAD', 'OPTIONS'].includes(method);
  let csrfToken = readCsrfCookie();
  if (unsafe && !csrfToken) {
    const tokenResponse = await fetch('/api/security/csrf', { credentials: 'same-origin' });
    const tokenType = tokenResponse.headers.get('content-type') || '';
    const tokenData = tokenType.includes('application/json') ? await tokenResponse.json().catch(() => ({})) : {};
    if (!tokenResponse.ok || !tokenData.csrf_token) {
      throw new Error(`Could not establish a secure session (HTTP ${tokenResponse.status}). Refresh the page and sign in again.`);
    }
    csrfToken = tokenData.csrf_token;
  }
  const response = await fetch(path, {
    credentials: 'same-origin',
    ...options,
    headers: {
      ...(options.body ? { 'Content-Type': 'application/json' } : {}),
      ...(unsafe && csrfToken ? { 'X-CSRF-Token': csrfToken } : {}),
      ...(options.headers || {}),
    },
  });
  const contentType = response.headers.get('content-type') || '';
  let data;
  if (contentType.includes('application/json')) {
    data = await response.json().catch(() => null);
  } else {
    const body = await response.text().catch(() => '');
    const looksLikeHtml = /<!doctype html|<html[\s>]/i.test(body);
    const detail = looksLikeHtml
      ? 'The server returned a web page instead of API data. The deployed backend may be older than this frontend, or the API route is unavailable.'
      : (body.trim().slice(0, 180) || 'The server returned an unexpected response.');
    throw new Error(`${detail} (HTTP ${response.status}).`);
  }
  if (!response.ok) throw new Error(data?.error || `Request failed (HTTP ${response.status}).`);
  if (data === null) throw new Error('The server returned invalid JSON. Please try again.');
  return { data, response };
}

const blank = {
  school_name: '', school_initials: '', school_logo: '', motto: '', address: '', phone: '', email: '',
  boarding_mode: 'day_only',
  session: '', term: '',
  session_start_date: '', session_end_date: '', term_start_date: '', term_end_date: '', term_resumption_date: '', exam_start_date: '', exam_end_date: '', term_closing_date: '', midterm_breaks: '', holidays: '',
  public_base_url: '',
  ca_weight: 40, assignment_weight: 10, test_weight: 10, exam_weight: 40, pass_mark: 40,
  salary_payment_day: 25,
  external_results_url: '',
  external_results_name: '',
  external_results_description: '',
  external_results_enabled: false,
  tutoring_enabled: false,
  tutoring_default_commission_percent: 10,
  tutoring_min_lesson_fee: 0,
  tutoring_max_lesson_fee: 0,
  tutoring_transportation_enabled: true,
  tutoring_max_transport_fee: 0,
  tutoring_price_rules: [],
};

export default function AdminSettings() {
  const [form, setForm] = useState(blank);
  const [tutoringSubjects, setTutoringSubjects] = useState([]);
  const [tutoringClasses, setTutoringClasses] = useState([]);
  const [recordId, setRecordId] = useState(null);
  const [saving, setSaving] = useState(false);
  const [saved, setSaved] = useState(false);
  const [loaded, setLoaded] = useState(false);
  const [logoUploading, setLogoUploading] = useState(false);
  const [testRecipient, setTestRecipient] = useState('');
  const [testStatus, setTestStatus] = useState('');
  const [testSending, setTestSending] = useState(false);
  const [emailDeliveries, setEmailDeliveries] = useState([]);
  const [emailHistoryHasMore, setEmailHistoryHasMore] = useState(false);
  const [emailHistoryLoading, setEmailHistoryLoading] = useState(false);
  const [emailLogsError, setEmailLogsError] = useState('');
  const [emailSettings, setEmailSettings] = useState({
    provider: 'brevo', sender_email: '', smtp_host: '', smtp_port: 587, smtp_tls: true,
    smtp_ssl: false, smtp_user: '', gmail_client_id: '',
  });
  const [emailSecrets, setEmailSecrets] = useState({
    smtp_password: '', brevo_api_key: '', resend_api_key: '',
    gmail_client_secret: '', gmail_refresh_token: '',
  });
  const [emailSecretStatus, setEmailSecretStatus] = useState({
    smtp_password: false, brevo_api_key: false, resend_api_key: false,
    gmail_client_secret: false, gmail_refresh_token: false,
  });
  const [clearEmailSecrets, setClearEmailSecrets] = useState([]);
  const [emailSettingsSaving, setEmailSettingsSaving] = useState(false);
  const [emailSettingsResetting, setEmailSettingsResetting] = useState(false);
  const [emailSettingsSaved, setEmailSettingsSaved] = useState(false);
  const [emailSettingsResetStatus, setEmailSettingsResetStatus] = useState('');
  const [emailSettingsError, setEmailSettingsError] = useState('');

  const loadEmailDeliveries = useCallback(async (offset = 0, append = false) => {
    setEmailHistoryLoading(true);
    try {
      const { data, response } = await adminApiRequest(`/api/admin/email-deliveries?limit=5&offset=${Math.max(0, Number(offset) || 0)}`);
      setEmailDeliveries((current) => append ? [...current, ...data] : data);
      setEmailHistoryHasMore(response.headers.get('X-Has-More') === 'true');
      setEmailLogsError('');
    } finally {
      setEmailHistoryLoading(false);
    }
  }, []);

  useEffect(() => {
    Promise.all([base44.entities.Subject.list({ limit: 500 }), base44.entities.ClassArm.list({ limit: 500 })]).then(([subjects, classes]) => {
      setTutoringSubjects(items(subjects).filter((row) => row.active !== false).map((row) => row.name).filter(Boolean));
      setTutoringClasses(items(classes).filter((row) => row.active !== false).map((row) => row.display_name).filter(Boolean));
    }).catch(() => {});
    (async () => {
      const res = await base44.entities.SchoolSettings.list({ sort: '-updated_date', limit: 1 });
      const record = items(res)[0];
      if (record) {
        setRecordId(record.id);
        setForm({ ...blank, ...record });
        setTestRecipient(record.email || '');
      }
      try {
        const { data } = await adminApiRequest('/api/admin/email-settings');
        setEmailSettings((current) => ({ ...current, ...data }));
        setEmailSecretStatus({
          smtp_password: data.has_smtp_password,
          brevo_api_key: data.has_brevo_api_key,
          resend_api_key: data.has_resend_api_key,
          gmail_client_secret: data.has_gmail_client_secret,
          gmail_refresh_token: data.has_gmail_refresh_token,
        });
      } catch (error) {
        setEmailSettingsError(error.message || 'Could not load email settings.');
      }
      setLoaded(true);
      try {
        await loadEmailDeliveries();
      } catch (error) {
        setEmailLogsError(error.message || 'Could not load email delivery history.');
      }
    })();
  }, [loadEmailDeliveries]);

  const set = (key) => (e) => {
    const value = e?.target ? e.target.value : e;
    setForm((f) => ({ ...f, [key]: ['ca_weight', 'assignment_weight', 'test_weight', 'exam_weight', 'pass_mark', 'salary_payment_day', 'tutoring_default_commission_percent', 'tutoring_min_lesson_fee', 'tutoring_max_lesson_fee', 'tutoring_max_transport_fee'].includes(key) ? Number(value) || 0 : value }));
    setSaved(false);
  };

  const setEmailField = (key) => (event) => {
    const value = event?.target ? event.target.value : event;
    setEmailSettings((current) => ({ ...current, [key]: value }));
    setEmailSettingsSaved(false);
  };

  const setEmailSecret = (key) => (event) => {
    setEmailSecrets((current) => ({ ...current, [key]: event.target.value }));
    setClearEmailSecrets((current) => current.filter((field) => field !== key));
    setEmailSettingsSaved(false);
  };

  const refreshActivePeriod = useCallback(async () => {
    const settings = await refreshSchoolSettings();
    setForm((current) => ({ ...current, ...settings }));
    if (settings.id) setRecordId(settings.id);
    setSaved(false);
  }, []);

  const toggleClearEmailSecret = (key) => {
    setClearEmailSecrets((current) => current.includes(key)
      ? current.filter((field) => field !== key)
      : [...current, key]);
    setEmailSecrets((current) => ({ ...current, [key]: '' }));
    setEmailSettingsSaved(false);
  };

  const uploadLogo = async (event) => {
    const file = event.target.files?.[0];
    if (!file) return;
    if (!file.type.startsWith('image/')) {
      window.alert('Choose an image file for the school logo.');
      event.target.value = '';
      return;
    }
    setLogoUploading(true);
    try {
      const uploaded = await base44.integrations.Core.UploadPublicFile({ file });
      setForm((current) => ({ ...current, school_logo: uploaded.file_uri }));
      setSaved(false);
    } catch (error) {
      window.alert(error.message || 'The school logo could not be uploaded.');
    } finally {
      setLogoUploading(false);
      event.target.value = '';
    }
  };

  const total = Number(form.ca_weight) + Number(form.assignment_weight) + Number(form.test_weight) + Number(form.exam_weight);

  const addTutoringPriceRule = () => setForm((current) => ({
    ...current,
    tutoring_price_rules: [...(current.tutoring_price_rules || []), {
      id: `rule-${Date.now()}`, subject: '', class_name: '', teaching_mode: 'online', arrangement: 'individual',
      number_of_students: '', pricing_type: 'range', fixed_fee: 0, min_fee: 0, max_fee: 0, unit: 'per_lesson',
    }],
  }));
  const updateTutoringPriceRule = (index, key, value) => setForm((current) => ({
    ...current,
    tutoring_price_rules: (current.tutoring_price_rules || []).map((rule, i) => i === index ? { ...rule, [key]: value } : rule),
  }));
  const removeTutoringPriceRule = (index) => setForm((current) => ({
    ...current, tutoring_price_rules: (current.tutoring_price_rules || []).filter((_, i) => i !== index),
  }));

  const save = async () => {
    if (!loaded) return;
    if (form.public_base_url) {
      try {
        const parsed = new URL(form.public_base_url);
        if (!['http:', 'https:'].includes(parsed.protocol) || parsed.pathname !== '/' || parsed.search || parsed.hash || parsed.username || parsed.password) throw new Error();
      } catch {
        window.alert('Enter a public application origin such as https://school.example.com, with no path.');
        return;
      }
    }
    if (form.external_results_enabled || form.external_results_url) {
      try {
        const parsed = new URL(form.external_results_url);
        if (!['http:', 'https:'].includes(parsed.protocol) || !parsed.hostname || parsed.username || parsed.password || parsed.hash) throw new Error();
      } catch {
        window.alert('Enter a valid external results website URL beginning with http:// or https://.');
        return;
      }
    }
    if (form.external_results_enabled && !String(form.external_results_name || '').trim()) {
      window.alert('Enter a display name for the external results website.');
      return;
    }
    if (Number(form.tutoring_default_commission_percent) < 0 || Number(form.tutoring_default_commission_percent) > 100) {
      window.alert('Tutoring commission must be between 0% and 100%.');
      return;
    }
    if (Number(form.tutoring_min_lesson_fee) < 0 || Number(form.tutoring_max_lesson_fee) < 0) {
      window.alert('Tutoring lesson fees cannot be negative.');
      return;
    }
    if (Number(form.tutoring_max_lesson_fee) > 0 && Number(form.tutoring_min_lesson_fee) > Number(form.tutoring_max_lesson_fee)) {
      window.alert('Minimum tutoring fee cannot be greater than the maximum fee.');
      return;
    }
    for (const rule of (form.tutoring_price_rules || [])) {
      if (!rule.subject || !rule.class_name) { window.alert('Each tutoring price rule needs a subject and class.'); return; }
      if (rule.pricing_type === 'fixed' && Number(rule.fixed_fee) <= 0) { window.alert('Enter a valid fixed tutoring fee.'); return; }
      if (rule.pricing_type === 'minimum' && Number(rule.min_fee) <= 0) { window.alert('Enter a valid minimum tutoring fee.'); return; }
      if (rule.pricing_type === 'range' && (Number(rule.min_fee) <= 0 || Number(rule.max_fee) < Number(rule.min_fee))) { window.alert('Enter a valid minimum and maximum for each tutoring price rule.'); return; }
    }
    if (Number(form.salary_payment_day) < 1 || Number(form.salary_payment_day) > 28) { window.alert('Monthly salary request day must be between 1 and 28.'); return; }
    if (form.session_start_date && form.session_end_date && form.session_end_date < form.session_start_date) { window.alert('Session end date cannot be before the session start date.'); return; }
    if (form.term_start_date && form.term_end_date && form.term_end_date < form.term_start_date) { window.alert('Term end date cannot be before the term start date.'); return; }
    if (form.exam_start_date && form.exam_end_date && form.exam_end_date < form.exam_start_date) { window.alert('Examination end date cannot be before its start date.'); return; }
    const termDates = [form.term_resumption_date, form.exam_start_date, form.exam_end_date, form.term_closing_date].filter(Boolean);
    if (form.term_start_date && termDates.some((d) => d < form.term_start_date || (form.term_end_date && d > form.term_end_date))) { window.alert('Resumption, examination and closing dates must fall within the term.'); return; }
    if (form.session_start_date && form.term_start_date && (form.term_start_date < form.session_start_date || (form.session_end_date && form.term_start_date > form.session_end_date))) { window.alert('The term start date must fall within the academic session.'); return; }
    if (form.session_start_date && form.term_end_date && (form.term_end_date < form.session_start_date || (form.session_end_date && form.term_end_date > form.session_end_date))) { window.alert('The term end date must fall within the academic session.'); return; }
    setSaving(true);
    try {
      const payload = { ...form };
      if (!payload.school_initials.trim()) {
        payload.school_initials = payload.school_name.trim().split(/\s+/).filter(Boolean).map((word) => word[0]).join('').slice(0, 8).toUpperCase();
      }
      delete payload.id; delete payload.created_date; delete payload.updated_date; delete payload.created_by; delete payload.created_by_id;
      if (recordId) await base44.entities.SchoolSettings.update(recordId, payload);
      else {
        const created = await base44.entities.SchoolSettings.create(payload);
        setRecordId(created.id);
      }
      await refreshSchoolSettings();
      setSaved(true);
    } catch (error) {
      window.alert(error.message || 'School settings could not be saved.');
    } finally {
      setSaving(false);
    }
  };

  const saveEmailSettings = async () => {
    setEmailSettingsSaving(true);
    setEmailSettingsError('');
    setEmailSettingsSaved(false);
    setEmailSettingsResetStatus('');
    try {
      await adminApiRequest('/api/admin/email-settings', {
        method: 'PUT',
        body: JSON.stringify({
          ...emailSettings,
          ...Object.fromEntries(Object.entries(emailSecrets).filter(([, value]) => value)),
          clear_secrets: clearEmailSecrets,
        }),
      });
      setEmailSecretStatus((current) => {
        const next = { ...current };
        Object.entries(emailSecrets).forEach(([key, value]) => {
          if (value) next[key] = true;
        });
        clearEmailSecrets.forEach((key) => { next[key] = false; });
        return next;
      });
      setEmailSecrets({
        smtp_password: '', brevo_api_key: '', resend_api_key: '',
        gmail_client_secret: '', gmail_refresh_token: '',
      });
      setClearEmailSecrets([]);
      setEmailSettingsSaved(true);
    } catch (error) {
      setEmailSettingsError(error.message || 'Email settings could not be saved.');
    } finally {
      setEmailSettingsSaving(false);
    }
  };

  const resetEmailSettings = async () => {
    if (!window.confirm('Clear the saved email provider settings? Email delivery history and other school data will be kept. You will need to enter your provider settings again.')) return;
    setEmailSettingsResetting(true);
    setEmailSettingsError('');
    setEmailSettingsSaved(false);
    setEmailSettingsResetStatus('');
    try {
      const { data } = await adminApiRequest('/api/admin/email-settings', { method: 'DELETE' });
      setEmailSettings({
        provider: 'brevo', sender_email: '', smtp_host: '', smtp_port: 587, smtp_tls: true,
        smtp_ssl: false, smtp_user: '', gmail_client_id: '',
      });
      setEmailSecrets({
        smtp_password: '', brevo_api_key: '', resend_api_key: '',
        gmail_client_secret: '', gmail_refresh_token: '',
      });
      setEmailSecretStatus({
        smtp_password: false, brevo_api_key: false, resend_api_key: false,
        gmail_client_secret: false, gmail_refresh_token: false,
      });
      setClearEmailSecrets([]);
      setEmailSettingsResetStatus(data.message);
    } catch (error) {
      setEmailSettingsError(error.message || 'Email settings could not be reset.');
    } finally {
      setEmailSettingsResetting(false);
    }
  };

  const sendTestEmail = async () => {
    setTestSending(true);
    setTestStatus('');
    try {
      const { data } = await adminApiRequest('/api/admin/email-test', {
        method: 'POST',
        body: JSON.stringify({ email: testRecipient }),
      });
      setTestStatus(data.message);
      await loadEmailDeliveries();
    } catch (error) {
      setTestStatus(error.message || 'Test email could not be sent.');
      try {
        await loadEmailDeliveries();
      } catch (loadError) {
        setEmailLogsError(loadError.message || 'Could not refresh email delivery history.');
      }
    } finally {
      setTestSending(false);
    }
  };

  return (
    <AppShell role="admin">
      <PageHeader title="School settings" description="School identity, academic calendar, email, and result settings." />

      <div className="surface mb-5 flex flex-wrap items-center justify-between gap-3 p-4"><div><h3 className="text-sm font-semibold">Additional school workflows</h3><p className="text-xs text-muted-foreground">Manage promotion history and other school-wide workflows.</p></div><div className="flex flex-wrap gap-2"><Button variant="outline" asChild><Link to="/admin/handover">Admin handover</Link></Button><Button asChild><Link to="/admin/workflows">Open workflow desk</Link></Button></div></div>
      <div className="grid gap-5 lg:grid-cols-2">
        <SettingsSection title="School identity" className="p-5" contentClassName="mt-4 space-y-3">
            <Field label="School name"><Input value={form.school_name || ''} onChange={set('school_name')} /></Field>
            <div className="grid gap-3 sm:grid-cols-2">
              <Field label="School initials (used in admission numbers)"><Input value={form.school_initials || ''} onChange={(e) => setForm((current) => ({ ...current, school_initials: e.target.value.toUpperCase().replace(/[^A-Z0-9]/g, '').slice(0, 8) }))} placeholder="e.g. ABC" /></Field>
              <Field label="School logo"><Input type="file" accept="image/*" disabled={logoUploading} onChange={uploadLogo} /></Field>
            </div>
            {logoUploading && <p className="text-xs text-muted-foreground">Uploading logo…</p>}
            {form.school_logo && <div className="flex items-center gap-3"><img src={form.school_logo} alt="School logo preview" className="h-14 w-14 rounded-md border object-contain p-1" /><Button type="button" variant="outline" size="sm" onClick={() => setForm((current) => ({ ...current, school_logo: '' }))}>Remove logo</Button></div>}
            <Field label="Motto"><Input value={form.motto || ''} onChange={set('motto')} /></Field>
            <Field label="Address"><Input value={form.address || ''} onChange={set('address')} /></Field>
            <div className="grid grid-cols-2 gap-3">
              <Field label="Phone"><Input value={form.phone || ''} onChange={set('phone')} /></Field>
              <Field label="Email"><Input value={form.email || ''} onChange={set('email')} /></Field>
            </div>
        </SettingsSection>

        <SettingsSection title="Boarding school setup" description="Choose the school model. Boarding tools and boarder-specific fees are enabled only when boarding is offered." className="mt-5 p-5" contentClassName="mt-3 space-y-3">
          <div className="max-w-md">
            <Field label="School attendance model">
              <Select value={form.boarding_mode || 'day_only'} onValueChange={set('boarding_mode')}>
                <SelectTrigger><SelectValue /></SelectTrigger>
                <SelectContent>
                  <SelectItem value="day_only">Day school only</SelectItem>
                  <SelectItem value="boarding_only">Boarding school only</SelectItem>
                  <SelectItem value="day_boarding">Day and boarding students</SelectItem>
                </SelectContent>
              </Select>
            </Field>
          </div>
          <p className="mt-2 text-xs text-muted-foreground">In a mixed school, assign each student as Day or Boarder in their student record. Boarding-only schools treat all enrolled students as boarders. Set up houses, rooms and beds in Boarding Management.</p>
          <Button type="button" className="mt-3" onClick={save} disabled={saving || !loaded}>
            {saving && <Loader2 className="mr-2 h-4 w-4 animate-spin" />} Save boarding setup
          </Button>
        </SettingsSection>

        <div className="space-y-5">
          <AcademicPeriodManager onCurrentPeriodChanged={refreshActivePeriod} />
          <SettingsSection title="Score weights" description="These weights define the columns on every result sheet and report card." className="p-5" contentClassName="mt-3">
          <div className="grid grid-cols-2 gap-3">
            <Field label="Continuous assessment"><Input type="number" value={form.ca_weight} onChange={set('ca_weight')} /></Field>
            <Field label="Assignments"><Input type="number" value={form.assignment_weight} onChange={set('assignment_weight')} /></Field>
            <Field label="Tests"><Input type="number" value={form.test_weight} onChange={set('test_weight')} /></Field>
            <Field label="Examination"><Input type="number" value={form.exam_weight} onChange={set('exam_weight')} /></Field>
            <Field label="Pass mark"><Input type="number" value={form.pass_mark} onChange={set('pass_mark')} /></Field>
          </div>
          <p className={`mt-2 text-xs ${total === 100 ? 'text-success' : 'text-warning'}`}>Weight total: {total} / 100</p>
          </SettingsSection>
        </div>
      </div>

      <SettingsSection
        title="External results portal"
        description="Offer a separate external examination or general-results website alongside the internal report-card system."
        className="mt-5 p-5"
        contentClassName="mt-4 space-y-3"
      >
        <div className="flex items-center justify-between rounded-md border p-3">
          <div>
            <p className="text-sm font-medium">Show external results button</p>
            <p className="text-xs text-muted-foreground">The button appears in Student and Parent results pages only while enabled.</p>
          </div>
          <Switch
            checked={Boolean(form.external_results_enabled)}
            onCheckedChange={(checked) => setForm((current) => ({ ...current, external_results_enabled: checked }))}
          />
        </div>
        <Field label="External website URL">
          <Input
            type="url"
            value={form.external_results_url || ''}
            onChange={set('external_results_url')}
            placeholder="https://results.example.com/check"
          />
        </Field>
        <Field label="Display name">
          <Input
            value={form.external_results_name || ''}
            onChange={set('external_results_name')}
            placeholder="External results portal"
          />
        </Field>
        <Field label="Instructions (optional)">
          <Input
            value={form.external_results_description || ''}
            onChange={set('external_results_description')}
            placeholder="Use your examination number to check your results."
          />
        </Field>
        <Button type="button" onClick={save} disabled={saving || !loaded}>
          {saving && <Loader2 className="mr-2 h-4 w-4 animate-spin" />} Save external results portal
        </Button>
      </SettingsSection>

      <SettingsSection
        title="Tutoring marketplace"
        description="Control optional teacher tutoring, quotation limits and the school commission."
        className="mt-5 p-5"
        contentClassName="mt-4 space-y-3"
      >
        <div className="flex items-center justify-between rounded-md border p-3">
          <div>
            <p className="text-sm font-medium">Enable tutoring marketplace</p>
            <p className="text-xs text-muted-foreground">Approved tutors and tutoring requests become available to parents and students only while enabled.</p>
          </div>
          <Switch
            checked={Boolean(form.tutoring_enabled)}
            onCheckedChange={(checked) => setForm((current) => ({ ...current, tutoring_enabled: checked }))}
          />
        </div>
        <div className="grid gap-3 sm:grid-cols-3">
          <Field label="Default commission (%)">
            <Input type="number" min="0" max="100" value={form.tutoring_default_commission_percent || 0} onChange={set('tutoring_default_commission_percent')} />
          </Field>
          <Field label="Minimum lesson fee">
            <Input type="number" min="0" value={form.tutoring_min_lesson_fee || 0} onChange={set('tutoring_min_lesson_fee')} />
          </Field>
          <Field label="Maximum lesson fee">
            <Input type="number" min="0" value={form.tutoring_max_lesson_fee || 0} onChange={set('tutoring_max_lesson_fee')} />
          </Field>
        </div>
        <div className="space-y-3 rounded-md border p-3">
          <div className="flex flex-wrap items-center justify-between gap-2"><div><p className="text-sm font-medium">Subject and class pricing rules</p><p className="text-xs text-muted-foreground">Optional rules override the general minimum and maximum for the matching subject, class and lesson type.</p></div><Button type="button" size="sm" variant="outline" onClick={addTutoringPriceRule}>Add price rule</Button></div>
          {(form.tutoring_price_rules || []).map((rule, index) => <div key={rule.id || index} className="grid gap-2 rounded-md bg-muted/30 p-3 sm:grid-cols-3">
            <Field label="Subject"><Select value={rule.subject || ''} onValueChange={(value) => updateTutoringPriceRule(index, 'subject', value)}><SelectTrigger><SelectValue placeholder="Choose subject" /></SelectTrigger><SelectContent>{tutoringSubjects.map((subject) => <SelectItem key={subject} value={subject}>{subject}</SelectItem>)}</SelectContent></Select></Field>
            <Field label="Class"><Select value={rule.class_name || ''} onValueChange={(value) => updateTutoringPriceRule(index, 'class_name', value)}><SelectTrigger><SelectValue placeholder="Choose class" /></SelectTrigger><SelectContent>{tutoringClasses.map((className) => <SelectItem key={className} value={className}>{className}</SelectItem>)}</SelectContent></Select></Field>
            <Field label="Teaching mode"><Select value={rule.teaching_mode || 'online'} onValueChange={(value) => updateTutoringPriceRule(index, 'teaching_mode', value)}><SelectTrigger><SelectValue /></SelectTrigger><SelectContent><SelectItem value="online">Online</SelectItem><SelectItem value="private">Private/home</SelectItem></SelectContent></Select></Field>
            <Field label="Arrangement"><Select value={rule.arrangement || 'individual'} onValueChange={(value) => updateTutoringPriceRule(index, 'arrangement', value)}><SelectTrigger><SelectValue /></SelectTrigger><SelectContent><SelectItem value="individual">Individual</SelectItem><SelectItem value="group">Group</SelectItem></SelectContent></Select></Field>
            <Field label="Pricing rule"><Select value={rule.pricing_type || 'range'} onValueChange={(value) => updateTutoringPriceRule(index, 'pricing_type', value)}><SelectTrigger><SelectValue /></SelectTrigger><SelectContent><SelectItem value="fixed">Fixed price</SelectItem><SelectItem value="minimum">Minimum price</SelectItem><SelectItem value="range">Minimum–maximum</SelectItem></SelectContent></Select></Field>
            {rule.pricing_type === 'fixed' ? <Field label="Fixed fee"><Input type="number" min="0" value={rule.fixed_fee ?? 0} onChange={(event) => updateTutoringPriceRule(index, 'fixed_fee', Number(event.target.value) || 0)} /></Field> : <><Field label="Minimum fee"><Input type="number" min="0" value={rule.min_fee ?? 0} onChange={(event) => updateTutoringPriceRule(index, 'min_fee', Number(event.target.value) || 0)} /></Field>{rule.pricing_type === 'range' && <Field label="Maximum fee"><Input type="number" min="0" value={rule.max_fee ?? 0} onChange={(event) => updateTutoringPriceRule(index, 'max_fee', Number(event.target.value) || 0)} /></Field>}</>}
            <Field label="Price unit"><Select value={rule.unit || 'per_lesson'} onValueChange={(value) => updateTutoringPriceRule(index, 'unit', value)}><SelectTrigger><SelectValue /></SelectTrigger><SelectContent><SelectItem value="per_lesson">Per lesson</SelectItem><SelectItem value="per_hour">Per hour</SelectItem></SelectContent></Select></Field>
            <Field label="Group size (optional)"><Input type="number" min="2" value={rule.number_of_students || ''} onChange={(event) => updateTutoringPriceRule(index, 'number_of_students', event.target.value ? Number(event.target.value) : '')} placeholder="Any group size" /></Field>
            <div className="flex items-end"><Button type="button" variant="ghost" size="sm" onClick={() => removeTutoringPriceRule(index)}>Remove rule</Button></div>
          </div>)}
          {!(form.tutoring_price_rules || []).length && <p className="text-xs text-muted-foreground">No subject-specific rules yet. The general minimum and maximum above will apply.</p>}
        </div>
        <div className="flex items-center justify-between rounded-md border p-3">
          <div>
            <p className="text-sm font-medium">Allow transportation fees</p>
            <p className="text-xs text-muted-foreground">Tutors may add a separately itemised transportation fee for private/home lessons.</p>
          </div>
          <Switch
            checked={form.tutoring_transportation_enabled !== false}
            onCheckedChange={(checked) => setForm((current) => ({ ...current, tutoring_transportation_enabled: checked }))}
          />
        </div>
        <Field label="Maximum transportation fee (₦; 0 means no separate cap beyond school policy)"><Input type="number" min="0" value={form.tutoring_max_transport_fee || 0} onChange={set('tutoring_max_transport_fee')} /></Field>
        <Button type="button" onClick={save} disabled={saving || !loaded}>
          {saving && <Loader2 className="mr-2 h-4 w-4 animate-spin" />} Save tutoring marketplace
        </Button>
      </SettingsSection>

      <div className="mt-5">
        <PublicSiteEditor />
      </div>

      <SettingsSection title="School email (optional)" description="Configure your public portal address and email provider. Render Free blocks outbound SMTP, so choose Brevo, Resend, or Gmail API there. In production, use your public HTTPS domain." className="mt-5 p-5" contentClassName="mt-4 space-y-3">
        <div className="grid gap-3 md:grid-cols-2">
          <Field label="Public application URL"><Input type="url" value={form.public_base_url || ''} onChange={set('public_base_url')} placeholder="https://school.example.com" /></Field>
          <Field label="Email provider">
            <Select value={emailSettings.provider} onValueChange={setEmailField('provider')}>
              <SelectTrigger><SelectValue placeholder="Choose provider" /></SelectTrigger>
              <SelectContent>
                <SelectItem value="brevo">Brevo API (recommended for Render Free)</SelectItem>
                <SelectItem value="resend">Resend API</SelectItem>
                <SelectItem value="gmail">Gmail API (OAuth)</SelectItem>
                <SelectItem value="smtp">SMTP (not Render Free)</SelectItem>
              </SelectContent>
            </Select>
          </Field>
          <Field label="Sender email"><Input type="email" value={emailSettings.sender_email || ''} onChange={setEmailField('sender_email')} placeholder="school@example.com" /></Field>
          {emailSettings.provider === 'smtp' && <>
            <Field label="SMTP host"><Input value={emailSettings.smtp_host || ''} onChange={setEmailField('smtp_host')} placeholder="smtp.example.com" /></Field>
            <Field label="SMTP port"><Input type="number" value={emailSettings.smtp_port ?? 587} onChange={setEmailField('smtp_port')} /></Field>
            <Field label="SMTP username"><Input value={emailSettings.smtp_user || ''} onChange={setEmailField('smtp_user')} /></Field>
            <Field label="SMTP password"><Input type="password" value={emailSecrets.smtp_password} onChange={setEmailSecret('smtp_password')} placeholder={emailSecretStatus.smtp_password ? 'Saved; leave empty to keep it' : 'SMTP password or app password'} /></Field>
            <div className="flex items-center gap-5 pt-6 text-sm">
              <label className="flex items-center gap-2"><input type="checkbox" checked={!!emailSettings.smtp_tls} onChange={(event) => setEmailSettings((current) => ({ ...current, smtp_tls: event.target.checked, smtp_ssl: false }))} /> TLS</label>
              <label className="flex items-center gap-2"><input type="checkbox" checked={!!emailSettings.smtp_ssl} onChange={(event) => setEmailSettings((current) => ({ ...current, smtp_ssl: event.target.checked, smtp_tls: false }))} /> SSL</label>
            </div>
            {emailSecretStatus.smtp_password && <label className="flex items-center gap-2 text-xs"><input type="checkbox" checked={clearEmailSecrets.includes('smtp_password')} onChange={() => toggleClearEmailSecret('smtp_password')} /> Clear saved SMTP password</label>}
          </>}
          {emailSettings.provider === 'brevo' && <>
            <Field label="Brevo API key"><Input type="password" value={emailSecrets.brevo_api_key} onChange={setEmailSecret('brevo_api_key')} placeholder={emailSecretStatus.brevo_api_key ? 'Saved; leave empty to keep it' : 'Paste your Brevo v3 API key'} /></Field>
            {emailSecretStatus.brevo_api_key && <label className="flex items-center gap-2 text-xs"><input type="checkbox" checked={clearEmailSecrets.includes('brevo_api_key')} onChange={() => toggleClearEmailSecret('brevo_api_key')} /> Clear saved Brevo key</label>}
          </>}
          {emailSettings.provider === 'resend' && <>
            <Field label="Resend API key"><Input type="password" value={emailSecrets.resend_api_key} onChange={setEmailSecret('resend_api_key')} placeholder={emailSecretStatus.resend_api_key ? 'Saved; leave empty to keep it' : 'Paste your Resend API key'} /></Field>
            {emailSecretStatus.resend_api_key && <label className="flex items-center gap-2 text-xs"><input type="checkbox" checked={clearEmailSecrets.includes('resend_api_key')} onChange={() => toggleClearEmailSecret('resend_api_key')} /> Clear saved Resend key</label>}
          </>}
          {emailSettings.provider === 'gmail' && <>
            <Field label="Google OAuth client ID"><Input value={emailSettings.gmail_client_id || ''} onChange={setEmailField('gmail_client_id')} placeholder="Google Cloud OAuth client ID" /></Field>
            <Field label="Google OAuth client secret"><Input type="password" value={emailSecrets.gmail_client_secret} onChange={setEmailSecret('gmail_client_secret')} placeholder={emailSecretStatus.gmail_client_secret ? 'Saved; leave empty to keep it' : 'Google OAuth client secret'} /></Field>
            <Field label="Google OAuth refresh token"><Input type="password" value={emailSecrets.gmail_refresh_token} onChange={setEmailSecret('gmail_refresh_token')} placeholder={emailSecretStatus.gmail_refresh_token ? 'Saved; leave empty to keep it' : 'Refresh token with Gmail send permission'} /></Field>
            {emailSecretStatus.gmail_client_secret && <label className="flex items-center gap-2 text-xs"><input type="checkbox" checked={clearEmailSecrets.includes('gmail_client_secret')} onChange={() => toggleClearEmailSecret('gmail_client_secret')} /> Clear saved Google client secret</label>}
            {emailSecretStatus.gmail_refresh_token && <label className="flex items-center gap-2 text-xs"><input type="checkbox" checked={clearEmailSecrets.includes('gmail_refresh_token')} onChange={() => toggleClearEmailSecret('gmail_refresh_token')} /> Clear saved Gmail refresh token</label>}
          </>}
        </div>
        <p className="mt-2 text-xs text-muted-foreground">Verify your sender address/domain with Brevo or Resend before sending. Gmail uses Google OAuth (not an API key); use OAuth credentials with the Gmail send scope and a refresh token. Credential values are encrypted on the server and never returned to the browser. Render Free has temporary local storage; use Render Environment variables if these settings must survive a spin-down or redeploy.</p>
        <div className="mt-3 flex flex-wrap items-center gap-3">
          <Button type="button" onClick={saveEmailSettings} disabled={emailSettingsSaving || emailSettingsResetting || !loaded}>
            {emailSettingsSaving && <Loader2 className="mr-2 h-4 w-4 animate-spin" />} Save email settings
          </Button>
          <Button type="button" variant="outline" onClick={resetEmailSettings} disabled={emailSettingsSaving || emailSettingsResetting || !loaded}>
            {emailSettingsResetting && <Loader2 className="mr-2 h-4 w-4 animate-spin" />} Reset saved email settings
          </Button>
          {emailSettingsSaved && <span className="text-sm text-success" role="status">Email settings saved.</span>}
          {emailSettingsResetStatus && <span className="text-sm text-success" role="status">{emailSettingsResetStatus}</span>}
          {emailSettingsError && <span className="text-sm text-destructive" role="alert">{emailSettingsError}</span>}
        </div>
        <div className="mt-5 border-t pt-4">
          <h4 className="text-sm font-semibold">Test email and delivery history</h4>
          <p className="mt-1 text-xs text-muted-foreground">Save the email settings first. The test message uses the selected provider.</p>
          <div className="mt-3 flex flex-wrap items-end gap-3">
            <Field label="Test recipient"><Input type="email" value={testRecipient} onChange={(event) => setTestRecipient(event.target.value)} placeholder="you@example.com" /></Field>
            <Button type="button" onClick={sendTestEmail} disabled={testSending || !loaded || !testRecipient.trim()}>
              {testSending && <Loader2 className="mr-2 h-4 w-4 animate-spin" />} Send test email
            </Button>
            <Button type="button" variant="outline" onClick={() => loadEmailDeliveries(0, false).catch((error) => setEmailLogsError(error.message || 'Could not load email history.'))} disabled={emailHistoryLoading}>
              {emailHistoryLoading && <Loader2 className="mr-2 h-4 w-4 animate-spin" />} Refresh history
            </Button>
          </div>
          {testStatus && <p className="mt-2 text-sm" role="status">{testStatus}</p>}
          {emailLogsError && <p className="mt-2 text-sm text-destructive" role="alert">{emailLogsError}</p>}
          <div className="mt-3 space-y-2">
            {emailDeliveries.length === 0 && !emailLogsError && <p className="text-xs text-muted-foreground">No email attempts have been recorded yet.</p>}
            {emailDeliveries.map((delivery) => (
              <div key={delivery.id} className="rounded-md border p-3 text-xs">
                <div className="flex flex-wrap justify-between gap-2">
                  <span className="font-medium">{delivery.subject} · {delivery.recipient}</span>
                  <span className={delivery.status === 'sent' ? 'text-success' : 'text-destructive'}>{delivery.status} · {new Date(delivery.created_at).toLocaleString()}</span>
                </div>
                {delivery.error && <p className="mt-1 text-destructive">{delivery.error}</p>}
              </div>
            ))}
            {emailDeliveries.length > 0 && <div className="flex flex-wrap items-center justify-between gap-2 pt-2"><p className="text-xs text-muted-foreground">Showing {emailDeliveries.length} recent email records. Older history is kept.</p>{emailHistoryHasMore && <Button type="button" size="sm" variant="outline" disabled={emailHistoryLoading} onClick={() => loadEmailDeliveries(emailDeliveries.length, true).catch((error) => setEmailLogsError(error.message || 'Could not load more email history.'))}>{emailHistoryLoading && <Loader2 className="mr-2 h-4 w-4 animate-spin" />}View more history</Button>}</div>}
          </div>
        </div>
      </SettingsSection>

      <SettingsSection title="Monthly salary requests" description="Bursary salary-payment requests are accepted only on this day of each month." className="mt-5 p-5" contentClassName="mt-3">
        <Field label="Request day of month"><Input type="number" min="1" max="28" value={form.salary_payment_day ?? 25} onChange={set('salary_payment_day')} /></Field>
      </SettingsSection>

      <div className="mt-5 flex items-center gap-3">
        <Button onClick={save} disabled={saving || logoUploading || !loaded}>
          {saving && <Loader2 className="mr-2 h-4 w-4 animate-spin" />} Save settings
        </Button>
        {saved && <span className="flex items-center gap-1 text-xs text-success"><Check className="h-3.5 w-3.5" /> Settings saved</span>}
      </div>
    </AppShell>
  );
}

function Field({ label, children }) {
  return (
    <div className="space-y-1.5">
      <Label className="text-xs text-muted-foreground">{label}</Label>
      {children}
    </div>
  );
}