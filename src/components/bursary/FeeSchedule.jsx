import { useState } from 'react';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Label } from '@/components/ui/label';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select';
import SettingsSection from '@/components/SettingsSection';
import { LEVELS, TRACKS, naira } from '@/lib/school';
import { Plus, Trash2 } from 'lucide-react';

export default function FeeSchedule({ fees, archivedFees = [], session, term, boardingEnabled = false, reload }) {
  const [form, setForm] = useState({ name: '', level: 'all', track: 'all', amount: '', category: 'school_fee', boarding_only: false, deadline: '', penalty_type: 'none', penalty_amount: '', installments_allowed: false });
  const [saving, setSaving] = useState(false);
  const [message, setMessage] = useState('');

  const add = async () => {
    if (saving) return;
    if (!session || !term) {
      window.alert('Set a current academic session and term before creating term fees.');
      return;
    }
    if (!form.name.trim() || !form.amount) return;
    setSaving(true);
    setMessage('');
    try {
      const response = await fetch('/api/approvals', { method: 'POST', credentials: 'include', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ kind: 'fee_change', payload: { operation: 'create', name: form.name, level: form.level === 'all' ? '' : form.level, track: form.track === 'all' ? '' : form.track, amount: Number(form.amount), session, term, category: form.category, boarding_only: boardingEnabled && form.boarding_only, pay_once_per_term: form.category === 'school_fee', installments_allowed: form.installments_allowed, deadline: form.deadline, penalty_type: form.category === 'other_fee' ? form.penalty_type : 'none', penalty_amount: form.category === 'other_fee' && form.penalty_type === 'extra_fee' ? Number(form.penalty_amount) || 0 : 0 } }) });
      const result = await response.json();
      if (!response.ok) throw new Error(result.error || 'Could not submit fee proposal.');
      setForm({ name: '', level: 'all', track: 'all', amount: '', category: 'school_fee', boarding_only: false, deadline: '', penalty_type: 'none', penalty_amount: '', installments_allowed: false });
      setMessage('Fee proposal submitted and is waiting for Principal approval.');
      await reload();
    } catch (error) {
      setMessage(error.message || 'Could not submit fee proposal.');
    } finally {
      setSaving(false);
    }
  };

  const remove = async (fee) => {
    if (saving) return;
    setSaving(true);
    setMessage('');
    try {
      const response = await fetch('/api/approvals', { method: 'POST', credentials: 'include', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ kind: 'fee_change', payload: { operation: 'delete', fee_id: fee.id, name: fee.name } }) });
      const result = await response.json();
      if (!response.ok) throw new Error(result.error || 'Could not submit fee removal proposal.');
      setMessage('Fee removal submitted and is waiting for Principal approval.');
      await reload();
    } catch (error) {
      setMessage(error.message || 'Could not submit fee removal proposal.');
    } finally {
      setSaving(false);
    }
  };

  const setInstallmentPolicy = async (fee) => {
    if (saving) return;
    setSaving(true);
    setMessage('');
    try {
      const response = await fetch('/api/approvals', { method: 'POST', credentials: 'include', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ kind: 'fee_change', payload: { operation: 'update', fee_id: fee.id, installments_allowed: !fee.installments_allowed } }) });
      const result = await response.json();
      if (!response.ok) throw new Error(result.error || 'Could not submit the fee payment policy.');
      setMessage('Installment policy submitted and is waiting for Principal approval.');
      await reload();
    } catch (error) {
      setMessage(error.message || 'Could not submit the fee payment policy.');
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="space-y-4">
      <SettingsSection title="Create fee proposal" description="Submit new or changed fee items for Principal approval." className="p-4" contentClassName="mt-3 flex flex-wrap items-end gap-3">
        <div className="space-y-1.5">
          <Label className="text-[11px] uppercase tracking-wide text-muted-foreground">Fee name</Label>
          <Input value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} placeholder="Tuition" className="w-44" />
        </div>
        <label className="flex items-center gap-2 text-sm"><input type="checkbox" checked={form.installments_allowed} onChange={(e) => setForm({ ...form, installments_allowed: e.target.checked })} /> Allow installments (requires Principal approval)</label>
        {boardingEnabled && <label className="flex items-center gap-2 text-sm"><input type="checkbox" checked={form.boarding_only} onChange={(e) => setForm({ ...form, boarding_only: e.target.checked })} /> Boarding-only charge</label>}
        <div className="space-y-1.5"><Label className="text-[11px] uppercase tracking-wide text-muted-foreground">Category</Label><Select value={form.category} onValueChange={(value) => setForm({ ...form, category: value })}><SelectTrigger className="w-40"><SelectValue /></SelectTrigger><SelectContent><SelectItem value="school_fee">School fee component</SelectItem><SelectItem value="other_fee">Other fee</SelectItem></SelectContent></Select></div>
        <div className="space-y-1.5">
          <Label className="text-[11px] uppercase tracking-wide text-muted-foreground">Level</Label>
          <Select value={form.level} onValueChange={(v) => setForm({ ...form, level: v })}>
            <SelectTrigger className="w-32"><SelectValue /></SelectTrigger>
            <SelectContent>
              <SelectItem value="all">All levels</SelectItem>
              {LEVELS.map((l) => <SelectItem key={l} value={l}>{l}</SelectItem>)}
            </SelectContent>
          </Select>
        </div>
        <div className="space-y-1.5">
          <Label className="text-[11px] uppercase tracking-wide text-muted-foreground">Track</Label>
          <Select value={form.track} onValueChange={(v) => setForm({ ...form, track: v })}>
            <SelectTrigger className="w-32"><SelectValue /></SelectTrigger>
            <SelectContent>
              <SelectItem value="all">All tracks</SelectItem>
              {TRACKS.map((t) => <SelectItem key={t} value={t}>{t}</SelectItem>)}
            </SelectContent>
          </Select>
        </div>
        <div className="space-y-1.5">
          <Label className="text-[11px] uppercase tracking-wide text-muted-foreground">Amount (₦)</Label>
          <Input type="number" value={form.amount} onChange={(e) => setForm({ ...form, amount: e.target.value })} className="w-32" />
        </div>
        {form.category === 'other_fee' && <><div className="space-y-1.5"><Label className="text-[11px] uppercase tracking-wide text-muted-foreground">Deadline (optional)</Label><Input type="date" value={form.deadline} onChange={(e) => setForm({ ...form, deadline: e.target.value })} /></div><div className="space-y-1.5"><Label className="text-[11px] uppercase tracking-wide text-muted-foreground">Late penalty</Label><Select value={form.penalty_type} onValueChange={(value) => setForm({ ...form, penalty_type: value })}><SelectTrigger className="w-40"><SelectValue /></SelectTrigger><SelectContent><SelectItem value="none">No penalty</SelectItem><SelectItem value="extra_fee">Extra fee</SelectItem><SelectItem value="withhold_results">Withhold results</SelectItem></SelectContent></Select></div>{form.penalty_type === 'extra_fee' && <div className="space-y-1.5"><Label className="text-[11px] uppercase tracking-wide text-muted-foreground">Late fee (₦)</Label><Input type="number" min="0" value={form.penalty_amount} onChange={(e) => setForm({ ...form, penalty_amount: e.target.value })} className="w-32" /></div>}</>}
        <Button onClick={add} className="gap-2" disabled={saving || !session || !term}>
          {saving ? <span className="h-4 w-4 animate-spin rounded-full border-2 border-current border-r-transparent" /> : <Plus className="h-4 w-4" />}
          {saving ? 'Submitting…' : 'Submit fee for approval'}
        </Button>
        {message && <p className="w-full text-sm" role="status">{message}</p>}
      </SettingsSection>

      <SettingsSection title="Current fee schedules" className="overflow-hidden p-4" contentClassName="mt-3">
        <div className="overflow-x-auto">
          <table className="w-full text-sm">
            <thead>
              <tr className="border-b border-border text-[11px] uppercase tracking-wide text-muted-foreground">
                <th className="px-4 py-3 text-left font-medium">Fee</th>
                <th className="px-4 py-3 text-left font-medium">Applies to</th>
                <th className="px-4 py-3 text-left font-medium">Term</th>
                <th className="px-4 py-3 text-right font-medium">Amount</th>
                <th className="px-4 py-3 text-left font-medium">Payment</th>
                <th className="px-4 py-3" />
              </tr>
            </thead>
            <tbody>
              {fees.map((f) => (
                <tr key={f.id} className="border-b border-border/60 last:border-0">
                  <td className="px-4 py-3 font-medium">{f.name}<p className="text-xs font-normal text-muted-foreground">{f.category === 'other_fee' ? 'Other fee' : 'School fee component'}</p></td>
                  <td className="px-4 py-3 text-xs text-muted-foreground">{[f.level || 'All levels', f.track || 'All tracks'].join(' · ')}</td>
                  <td className="px-4 py-3 text-xs text-muted-foreground">{f.session} · {f.term}{f.deadline ? ` · due ${f.deadline}` : ''}{f.penalty_type === 'extra_fee' ? ` · late fee ₦${Number(f.penalty_amount).toLocaleString()}` : ''}</td>
                  <td className="px-4 py-3 text-right tabular-nums">{naira(f.amount)}</td>
                  <td className="px-4 py-3"><Button size="sm" variant="outline" disabled={saving} onClick={() => setInstallmentPolicy(f)}>{f.installments_allowed ? 'Installments on' : 'Full payment'}</Button></td>
                  <td className="px-4 py-3 text-right">
                    <Button variant="ghost" size="icon" disabled={saving} onClick={() => remove(f)}><Trash2 className="h-4 w-4 text-destructive" /></Button>
                  </td>
                </tr>
              ))}
              {!fees.length && <tr><td colSpan={6} className="px-4 py-8 text-center text-sm text-muted-foreground">No fees set for this term yet.</td></tr>}
            </tbody>
          </table>
        </div>
      </SettingsSection>
      {archivedFees.length > 0 && <SettingsSection title="Archived fee schedules (historical)" className="p-4" contentClassName="mt-3 overflow-x-auto"><table className="w-full text-sm"><thead><tr className="border-b text-xs text-muted-foreground"><th className="p-2 text-left">Fee</th><th className="p-2 text-left">Session / term</th><th className="p-2 text-right">Amount</th><th className="p-2 text-left">Archived</th></tr></thead><tbody>{archivedFees.map((fee) => <tr key={fee.id} className="border-b last:border-0"><td className="p-2">{fee.name}</td><td className="p-2">{fee.session} · {fee.term}</td><td className="p-2 text-right">{naira(fee.amount)}</td><td className="p-2 text-xs text-muted-foreground">{fee.archived_at || '—'}</td></tr>)}</tbody></table></SettingsSection>}
    </div>
  );
}