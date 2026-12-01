import { useCallback, useEffect, useState } from 'react';
import { base44 } from '@/api/base44Client';
import { Loader2 } from 'lucide-react';

export default function PaystackSetup() {
  const [config, setConfig] = useState({ configured: false, mode: null, updated_at: null });
  const [secretKey, setSecretKey] = useState('');
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');

  const loadConfig = useCallback(async () => {
    setLoading(true);
    setError('');
    try {
      setConfig(await base44.payments.bursaryPaystackConfig());
    } catch (loadError) {
      setError(loadError.message || 'Could not load Paystack settings.');
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => { loadConfig(); }, [loadConfig]);

  const save = async (event) => {
    event.preventDefault();
    const key = secretKey.trim();
    if (key.startsWith('sk_live_') && !window.confirm('This live key enables real charges. Have you verified the school account and webhook? Continue?')) return;
    setSaving(true);
    setError('');
    setMessage('');
    try {
      await base44.payments.updateBursaryPaystackConfig(key);
      setSecretKey('');
      setMessage('Paystack key saved securely. The key is never displayed after saving.');
      await loadConfig();
    } catch (saveError) {
      setError(saveError.message || 'Could not save the Paystack key.');
    } finally {
      setSaving(false);
    }
  };

  const remove = async () => {
    if (!window.confirm('Remove the Paystack key and disable online payments?')) return;
    setSaving(true);
    setError('');
    setMessage('');
    try {
      await base44.payments.removeBursaryPaystackConfig();
      setSecretKey('');
      setMessage('Paystack was disabled.');
      await loadConfig();
    } catch (removeError) {
      setError(removeError.message || 'Could not remove the Paystack key.');
    } finally {
      setSaving(false);
    }
  };

  return (
    <section className="surface max-w-2xl space-y-4 p-5">
      <div>
        <h2 className="font-heading text-sm font-semibold">Set up Paystack</h2>
        <p className="mt-1 text-xs text-muted-foreground">
          Only Bursary can configure the secret key. It is encrypted on the server and is never sent back to parent or student portals.
          Start with a Paystack test key before enabling live charges.
        </p>
      </div>
      <div className="flex flex-wrap items-center gap-2">
        <span className="text-sm">Online payments:</span>
        {loading ? <span className="rounded-full bg-muted px-2 py-1 text-xs">Checking…</span> : config.configured
          ? <span className={`rounded-full px-2 py-1 text-xs ${config.mode === 'live' ? 'bg-destructive text-destructive-foreground' : 'bg-primary text-primary-foreground'}`}>Enabled · {config.mode} mode</span>
          : <span className="rounded-full bg-muted px-2 py-1 text-xs">Disabled</span>}
        {config.updated_at && <span className="text-xs text-muted-foreground">Updated {new Date(config.updated_at).toLocaleString()}</span>}
      </div>
      <form className="space-y-3" onSubmit={save}>
        <label className="block space-y-1 text-xs font-medium">
          Paystack secret key
          <input
            className="flex h-10 w-full rounded-md border border-input bg-background px-3 py-2 text-sm"
            type="password"
            autoComplete="new-password"
            value={secretKey}
            onChange={(event) => setSecretKey(event.target.value)}
            placeholder="sk_test_… or sk_live_…"
            aria-label="Paystack secret key"
          />
        </label>
        <div className="flex flex-wrap gap-2">
          <button className="inline-flex h-9 items-center rounded-md bg-primary px-3 text-sm font-medium text-primary-foreground disabled:cursor-not-allowed disabled:opacity-50" type="submit" disabled={saving || loading || !secretKey.trim()}>
            {saving && <Loader2 className="mr-2 h-4 w-4 animate-spin" />}
            {config.configured ? 'Update key' : 'Save key'}
          </button>
          {config.configured && <button className="inline-flex h-9 items-center rounded-md border px-3 text-sm font-medium disabled:cursor-not-allowed disabled:opacity-50" type="button" onClick={remove} disabled={saving || loading}>Disable Paystack</button>}
        </div>
      </form>
      {message && <p role="status" className="text-sm text-success">{message}</p>}
      {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
    </section>
  );
}
