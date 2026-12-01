import { useEffect, useMemo, useState } from 'react';
import { base44 } from '@/api/base44Client';
import AppShell from '@/components/AppShell';
import PageHeader from '@/components/PageHeader';
import EmptyState from '@/components/EmptyState';
import { Badge } from '@/components/ui/badge';
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs';
import { billingFor, items, naira, paidFor } from '@/lib/school';
import { getSchoolSettings } from '@/lib/schoolSettings';
import { Wallet } from 'lucide-react';

export default function AdminFinance() {
  const [fees, setFees] = useState([]);
  const [payments, setPayments] = useState([]);
  const [students, setStudents] = useState([]);
  const [settings, setSettings] = useState({});
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');

  useEffect(() => {
    let active = true;
    Promise.all([
      base44.entities.FeeItem.list({ sort: 'name', limit: 300 }),
      base44.entities.Payment.list({ sort: '-created_date', limit: 300 }),
      base44.entities.Student.list({ sort: 'full_name', limit: 500 }),
      getSchoolSettings(),
    ]).then(([feeRows, paymentRows, studentRows, schoolSettings]) => {
      if (!active) return;
      setFees(items(feeRows));
      setPayments(items(paymentRows));
      setStudents(items(studentRows).filter((student) => student.status === 'Active'));
      setSettings(schoolSettings);
      setError('');
    }).catch((loadError) => {
      if (active) setError(loadError.message || 'Finance summary could not be loaded.');
    }).finally(() => {
      if (active) setLoading(false);
    });
    return () => { active = false; };
  }, []);

  const session = settings.session || '';
  const term = settings.term || '';
  const balances = useMemo(() => students.map((student) => {
    const billed = billingFor(student, fees, session, term);
    const paid = paidFor(payments.filter((payment) => payment.student_id === student.id && payment.session === session && payment.term === term));
    return { ...student, billed, paid, balance: billed - paid };
  }), [students, fees, payments, session, term]);
  const collected = paidFor(payments.filter((payment) => payment.session === session && payment.term === term));
  const outstanding = balances.reduce((sum, student) => sum + Math.max(student.balance, 0), 0);

  return (
    <AppShell role="admin">
      <PageHeader title="Finance overview" description={session && term ? `${session} · ${term} — read-only financial oversight.` : 'Read-only financial oversight.'} />
      <p className="mb-5 rounded-md border p-3 text-sm text-muted-foreground" role="status">
        Fee schedules, payment recording, receipts, and payment-provider settings are managed by Bursary. Fee changes take effect after Principal approval.
      </p>
      {error && <p className="mb-4 text-sm text-destructive" role="alert">{error}</p>}
      <div className="mb-5 grid gap-3 sm:grid-cols-3">
        <Summary label="Collected this term" value={naira(collected)} />
        <Summary label="Outstanding" value={naira(outstanding)} />
        <Summary label="Payments recorded" value={payments.length} />
      </div>
      {loading ? <p className="py-8 text-sm text-muted-foreground">Loading finance summary…</p> : (
        <Tabs defaultValue="balances">
          <TabsList className="mb-5">
            <TabsTrigger value="balances">Balances</TabsTrigger>
            <TabsTrigger value="payments">Payments</TabsTrigger>
            <TabsTrigger value="fees">Fee schedule</TabsTrigger>
          </TabsList>
          <TabsContent value="balances">
            {balances.length ? <div className="surface overflow-x-auto"><table className="w-full text-sm">
              <thead><tr className="border-b text-[11px] uppercase text-muted-foreground"><th className="p-3 text-left">Student</th><th className="p-3 text-left">Class</th><th className="p-3 text-right">Billed</th><th className="p-3 text-right">Paid</th><th className="p-3 text-right">Balance</th></tr></thead>
              <tbody>{balances.map((student) => <tr key={student.id} className="border-b last:border-0"><td className="p-3 font-medium">{student.full_name}</td><td className="p-3">{student.class_arm_name || student.level}</td><td className="p-3 text-right">{naira(student.billed)}</td><td className="p-3 text-right">{naira(student.paid)}</td><td className="p-3 text-right">{naira(Math.max(student.balance, 0))}</td></tr>)}</tbody>
            </table></div> : <EmptyState icon={Wallet} title="No active students" description="Balances will appear when active students and approved fees are available." />}
          </TabsContent>
          <TabsContent value="payments">
            {payments.length ? <div className="surface overflow-x-auto"><table className="w-full text-sm">
              <thead><tr className="border-b text-[11px] uppercase text-muted-foreground"><th className="p-3 text-left">Receipt</th><th className="p-3 text-left">Student</th><th className="p-3 text-left">Term</th><th className="p-3 text-left">Method</th><th className="p-3 text-right">Amount</th><th className="p-3 text-left">Date</th></tr></thead>
              <tbody>{payments.map((payment) => <tr key={payment.id} className="border-b last:border-0"><td className="p-3">{payment.receipt_no || '—'}</td><td className="p-3"><p className="font-medium">{payment.student_name}</p><p className="text-xs text-muted-foreground">{payment.class_arm_name}</p></td><td className="p-3">{payment.session} · {payment.term}</td><td className="p-3"><Badge variant="secondary">{payment.method || '—'}</Badge></td><td className="p-3 text-right">{naira(payment.amount)}</td><td className="p-3">{payment.paid_on || '—'}</td></tr>)}</tbody>
            </table></div> : <EmptyState icon={Wallet} title="No payments recorded" description="Payment records will appear here after Bursary records them." />}
          </TabsContent>
          <TabsContent value="fees">
            {fees.length ? <div className="surface overflow-x-auto"><table className="w-full text-sm">
              <thead><tr className="border-b text-[11px] uppercase text-muted-foreground"><th className="p-3 text-left">Fee</th><th className="p-3 text-left">Applies to</th><th className="p-3 text-left">Term</th><th className="p-3 text-right">Amount</th></tr></thead>
              <tbody>{fees.map((fee) => <tr key={fee.id} className="border-b last:border-0"><td className="p-3 font-medium">{fee.name}</td><td className="p-3">{[fee.level || 'All levels', fee.track || 'All tracks'].join(' · ')}</td><td className="p-3">{fee.session} · {fee.term}</td><td className="p-3 text-right">{naira(fee.amount)}</td></tr>)}</tbody>
            </table></div> : <EmptyState icon={Wallet} title="No approved fees" description="Approved fee schedules will appear here." />}
          </TabsContent>
        </Tabs>
      )}
    </AppShell>
  );
}

function Summary({ label, value }) {
  return <div className="surface p-4"><p className="text-[11px] uppercase text-muted-foreground">{label}</p><p className="mt-1 text-xl font-semibold">{value}</p></div>;
}
