import { useCallback, useEffect, useState } from 'react';
import { BellRing, Loader2 } from 'lucide-react';
import { base44 } from '@/api/base44Client';
import { Button } from '@/components/ui/button';
import { Switch } from '@/components/ui/switch';

const CATEGORIES = [
  ['finance', 'Finance', 'Fee receipt decisions, recorded payments, and staff salary notices'],
  ['academics', 'Academics', 'Published results and academic workflow updates'],
  ['attendance', 'Attendance', 'Attendance updates for linked students'],
  ['notices', 'School notices', 'New school announcements'],
  ['requests', 'Requests', 'Request status changes and responses from the school office'],
  ['library', 'Library', 'Book issue, due-date, and return updates'],
  ['admissions', 'Admissions', 'Admission and examination schedule updates'],
  ['approvals', 'Approvals', 'Requests awaiting your approval and decisions on requests you submitted'],
  ['operations', 'School operations', 'Important account and school-operation changes'],
];

function decodeApplicationKey(value) {
  const base64 = value.replace(/-/g, '+').replace(/_/g, '/');
  const binary = atob(base64 + '='.repeat((4 - base64.length % 4) % 4));
  return Uint8Array.from(binary, (character) => character.charCodeAt(0));
}

export default function NotificationsSection() {
  const [form, setForm] = useState(null);
  const [emailConfigured, setEmailConfigured] = useState(false);
  const [pushConfigured, setPushConfigured] = useState(false);
  const [pushPublicKey, setPushPublicKey] = useState('');
  const [pushSubscribed, setPushSubscribed] = useState(false);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [pushBusy, setPushBusy] = useState(false);
  const [error, setError] = useState('');
  const [pushError, setPushError] = useState('');
  const [saved, setSaved] = useState(false);

  const load = useCallback(async () => {
    setLoading(true);
    setError('');
    setPushError('');
    try {
      const data = await base44.notifications.getPreferences();
      setForm({
        email_enabled: data.email_enabled,
        categories: data.categories,
        push_categories: data.push_categories || Object.fromEntries(CATEGORIES.map(([key]) => [key, false])),
      });
      setEmailConfigured(data.email_configured);
      setPushConfigured(data.push_configured);
      setPushPublicKey(data.push_public_key || '');
      setPushSubscribed(false);

      if ('serviceWorker' in navigator && 'PushManager' in window) {
        const registration = await navigator.serviceWorker.getRegistration();
        const subscription = await registration?.pushManager.getSubscription();
        if (subscription) {
          try {
            const status = await base44.notifications.checkPushSubscription(subscription.endpoint);
            setPushSubscribed(status.subscribed);
          } catch (statusError) {
            setPushError(statusError.message || 'Could not check this device’s push subscription.');
          }
        }
      }
    } catch (loadError) {
      setError(loadError.message || 'Could not load notification preferences.');
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => { load(); }, [load]);

  const enablePush = async () => {
    setPushBusy(true);
    setPushError('');
    try {
      if (!pushConfigured || !pushPublicKey) throw new Error('Browser push is not configured on this server.');
      if (!('serviceWorker' in navigator) || !('PushManager' in window) || !('Notification' in window)) {
        throw new Error('This browser does not support push notifications.');
      }
      let permission = Notification.permission;
      if (permission === 'default') permission = await Notification.requestPermission();
      if (permission !== 'granted') throw new Error('Allow notifications in your browser settings to receive push alerts.');

      const registration = await navigator.serviceWorker.register('/sw.js');
      const readyRegistration = await navigator.serviceWorker.ready;
      const activeRegistration = registration.active ? registration : readyRegistration;
      const subscription = await activeRegistration.pushManager.getSubscription()
        || await activeRegistration.pushManager.subscribe({
          userVisibleOnly: true,
          applicationServerKey: decodeApplicationKey(pushPublicKey),
        });
      await base44.notifications.savePushSubscription(subscription.toJSON());
      setPushSubscribed(true);
    } catch (pushEnableError) {
      setPushError(pushEnableError.message || 'Could not enable push notifications on this device.');
    } finally {
      setPushBusy(false);
    }
  };

  const disablePush = async () => {
    setPushBusy(true);
    setPushError('');
    try {
      const registration = await navigator.serviceWorker.getRegistration();
      const subscription = await registration?.pushManager.getSubscription();
      if (subscription) {
        await base44.notifications.removePushSubscription(subscription.endpoint);
        await subscription.unsubscribe();
      }
      setPushSubscribed(false);
    } catch (pushDisableError) {
      setPushError(pushDisableError.message || 'Could not disable push notifications on this device.');
    } finally {
      setPushBusy(false);
    }
  };

  const save = async () => {
    if (!form) return;
    setSaving(true);
    setError('');
    setSaved(false);
    try {
      await base44.notifications.updatePreferences(form);
      setSaved(true);
    } catch (saveError) {
      setError(saveError.message || 'Could not save notification preferences.');
    } finally {
      setSaving(false);
    }
  };

  if (loading) {
    return <div className="flex items-center gap-2 py-8 text-sm text-muted-foreground"><Loader2 className="h-4 w-4 animate-spin" /> Loading notification settings…</div>;
  }

  if (!form) {
    return <div className="surface max-w-xl space-y-3 p-5" role="alert">
      <p className="text-sm text-destructive">{error || 'Notification settings are unavailable.'}</p>
      <Button size="sm" onClick={load}>Try again</Button>
    </div>;
  }

  const pushSupported = window.isSecureContext
    && 'serviceWorker' in navigator
    && 'PushManager' in window
    && 'Notification' in window;

  return (
    <div className="surface max-w-2xl space-y-5 p-5">
      <section className="space-y-4">
        <div>
          <h2 className="font-heading text-sm font-semibold">Push notification settings</h2>
          <p className="mt-1 text-xs text-muted-foreground">Enable this device, then choose which school portal updates can send alerts. Notification previews use generic wording to help protect private student information on lock screens.</p>
        </div>
        {!pushConfigured && <p role="status" className="rounded-md bg-warning/10 p-3 text-xs text-warning">Push delivery is not configured on this server. An administrator must add the VAPID keys before browser alerts can be enabled.</p>}
        {!pushSupported && <p role="status" className="rounded-md bg-warning/10 p-3 text-xs text-warning">Push notifications require a supported browser and a secure HTTPS connection. On iPhone or iPad, add the app to the Home Screen first.</p>}
        {pushSupported && (pushConfigured || pushSubscribed) && (
          <div className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-border/60 p-3">
            <div className="flex items-center gap-2">
              <BellRing className="h-4 w-4 text-primary" />
              <div>
                <p className="text-sm font-medium">{pushSubscribed ? 'Push enabled on this device' : 'Push not enabled on this device'}</p>
                <p className="text-xs text-muted-foreground">Browser permission: {Notification.permission}</p>
              </div>
            </div>
            <Button type="button" size="sm" variant="outline" onClick={pushSubscribed ? disablePush : enablePush} disabled={pushBusy || (!pushSubscribed && !pushConfigured)}>
              {pushBusy && <Loader2 className="mr-2 h-4 w-4 animate-spin" />}
              {pushSubscribed ? 'Disable on this device' : 'Enable on this device'}
            </Button>
          </div>
        )}
        {pushError && <p role="alert" className="text-sm text-destructive">{pushError}</p>}
        <div className={`space-y-3 ${pushSubscribed ? '' : 'opacity-50'}`}>
          {CATEGORIES.map(([key, label, hint]) => (
            <div key={`push-${key}`} className="flex items-center justify-between gap-4 border-b border-border/60 pb-3 last:border-0 last:pb-0">
              <div>
                <p className="text-sm font-medium">{label}</p>
                <p className="text-xs text-muted-foreground">{hint}</p>
              </div>
              <Switch
                checked={form.push_categories[key]}
                disabled={!pushSubscribed || !pushConfigured || saving}
                onCheckedChange={(value) => {
                  setForm({ ...form, push_categories: { ...form.push_categories, [key]: value } });
                  setSaved(false);
                }}
                aria-label={`${label} push notifications`}
              />
            </div>
          ))}
        </div>
      </section>

      <section className="space-y-4 border-t border-border/60 pt-5">
        <div>
          <h2 className="font-heading text-sm font-semibold">Email notification settings</h2>
          <p className="mt-1 text-xs text-muted-foreground">Choose which portal activity updates should be sent to your account email. In-app alerts remain available in the notification bell even when email is switched off.</p>
        </div>
        {!emailConfigured && <p role="status" className="rounded-md bg-warning/10 p-3 text-xs text-warning">The school email service is not currently available or its saved settings need attention. In-app notifications will still appear in the bell at the top of the portal.</p>}
        <div className="flex items-center justify-between gap-4 rounded-lg border border-border/60 p-3">
          <div>
            <p className="text-sm font-medium">Email notifications</p>
            <p className="text-xs text-muted-foreground">Turn all school activity emails on or off.</p>
          </div>
          <Switch checked={form.email_enabled} onCheckedChange={(value) => { setForm({ ...form, email_enabled: value }); setSaved(false); }} />
        </div>
        <div className={`space-y-3 ${form.email_enabled ? '' : 'opacity-50'}`}>
          {CATEGORIES.map(([key, label, hint]) => (
            <div key={`email-${key}`} className="flex items-center justify-between gap-4 border-b border-border/60 pb-3 last:border-0 last:pb-0">
              <div>
                <p className="text-sm font-medium">{label}</p>
                <p className="text-xs text-muted-foreground">{hint}</p>
              </div>
              <Switch
                checked={form.categories[key]}
                disabled={!form.email_enabled}
                onCheckedChange={(value) => {
                  setForm({ ...form, categories: { ...form.categories, [key]: value } });
                  setSaved(false);
                }}
              />
            </div>
          ))}
        </div>
        {!emailConfigured && <p className="rounded-md bg-warning/10 p-3 text-xs text-warning">Email delivery is not configured on this server. Choose a provider in Admin → School Settings to send emails.</p>}
      </section>
      {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
      <div className="flex items-center gap-3">
        <Button onClick={save} disabled={saving}>
          {saving && <Loader2 className="mr-2 h-4 w-4 animate-spin" />} Save preferences
        </Button>
        {saved && <span className="text-xs text-success">Preferences saved</span>}
      </div>
    </div>
  );
}
