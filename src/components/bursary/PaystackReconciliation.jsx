import { useCallback, useEffect, useState } from 'react';
import { base44 } from '@/api/base44Client';

const money = new Intl.NumberFormat('en-NG', { style: 'currency', currency: 'NGN' });

export default function PaystackReconciliation() {
  const [transactions, setTransactions] = useState([]);
  const [status, setStatus] = useState('all');
  const [query, setQuery] = useState('');
  const [configured, setConfigured] = useState(false);
  const [loading, setLoading] = useState(true);
  const [reconciling, setReconciling] = useState('');
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');

  const load = useCallback(async (nextStatus = 'all', nextQuery = '') => {
    setLoading(true);
    setError('');
    try {
      const [data, config] = await Promise.all([
        base44.payments.bursaryPaystackTransactions({ status: nextStatus, query: nextQuery }),
        base44.payments.bursaryPaystackConfig(),
      ]);
      setTransactions(data.transactions || []);
      setConfigured(config.configured === true);
    } catch (loadError) {
      setError(loadError.message || 'Could not load Paystack reconciliation records.');
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => { load('all', ''); }, [load]);

  const reconcile = async (reference) => {
    setReconciling(reference);
    setError('');
    setMessage('');
    try {
      const result = await base44.payments.reconcileBursaryPaystackTransaction(reference);
      setMessage(result.message || 'The transaction was reconciled.');
      await load(status, query);
    } catch (reconcileError) {
      setError(reconcileError.message || 'Could not reconcile this Paystack transaction.');
    } finally {
      setReconciling('');
    }
  };

  const search = (event) => {
    event.preventDefault();
    load(status, query);
  };

  return (
    <section className="surface space-y-4 p-4">
      <div>
        <h2 className="font-heading text-sm font-semibold">Paystack reconciliation</h2>
        <p className="mt-1 text-xs text-muted-foreground">
          Compare payment attempts with Paystack. Reconciliation records a payment only after the gateway confirms its reference, amount, and NGN currency.
        </p>
      </div>
      {!configured && <p className="rounded-md bg-warning/10 p-3 text-xs text-warning">Set up a Paystack key before reconciling online transactions.</p>}
      <form className="flex flex-wrap gap-2" onSubmit={search}>
        <select className="h-9 rounded-md border border-input bg-background px-3 text-sm" aria-label="Transaction status" value={status} onChange={(event) => setStatus(event.target.value)}>
          <option value="all">All statuses</option>
          <option value="pending">Pending</option>
          <option value="success">Successful</option>
          <option value="failed">Failed</option>
        </select>
        <input className="h-9 min-w-56 rounded-md border border-input bg-background px-3 text-sm" aria-label="Search transaction reference" placeholder="Search reference" value={query} onChange={(event) => setQuery(event.target.value)} />
        <button className="h-9 rounded-md border px-3 text-sm font-medium disabled:opacity-50" type="submit" disabled={loading}>Search</button>
      </form>
      {message && <p role="status" className="text-sm text-success">{message}</p>}
      {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
      {loading ? <p className="text-sm text-muted-foreground">Loading gateway transactions…</p> : transactions.length === 0
        ? <p className="text-sm text-muted-foreground">No Paystack transactions match this filter.</p>
        : <div className="overflow-x-auto">
          <table className="w-full text-sm">
            <thead><tr className="border-b text-left text-xs text-muted-foreground">
              <th className="p-2">Reference / student</th><th className="p-2">Fee / period</th><th className="p-2 text-right">Amount</th><th className="p-2">Status</th><th className="p-2">Created / verified</th><th className="p-2">Action</th>
            </tr></thead>
            <tbody>{transactions.map((row) => <tr key={row.id} className="border-b last:border-0">
              <td className="p-2"><p className="font-mono text-xs">{row.reference}</p><p>{row.student_name || 'Unknown student'}{row.admission_no ? ` · ${row.admission_no}` : ''}</p></td>
              <td className="p-2"><p>{row.fee_name}</p><p className="text-xs text-muted-foreground">{row.session} · {row.term}</p></td>
              <td className="p-2 text-right">{money.format(Number(row.amount) || 0)}</td>
              <td className="p-2"><span className={`rounded-full px-2 py-1 text-xs ${row.status === 'success' ? 'bg-primary text-primary-foreground' : row.status === 'failed' ? 'bg-destructive text-destructive-foreground' : 'bg-muted'}`}>{row.status}</span></td>
              <td className="p-2 text-xs"><p>{row.created_at ? new Date(row.created_at).toLocaleString() : '—'}</p><p className="text-muted-foreground">{row.verified_at ? new Date(row.verified_at).toLocaleString() : 'Not verified'}</p></td>
              <td className="p-2">{row.status !== 'success' && <button className="rounded-md border px-2 py-1 text-xs font-medium disabled:cursor-not-allowed disabled:opacity-50" type="button" disabled={!configured || !!reconciling} onClick={() => reconcile(row.reference)}>{reconciling === row.reference ? 'Checking…' : 'Reconcile'}</button>}</td>
            </tr>)}</tbody>
          </table>
        </div>}
    </section>
  );
}
