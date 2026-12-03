import { useEffect, useMemo, useState } from 'react';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import EmptyState from '@/components/EmptyState';
import { CalendarCheck } from 'lucide-react';

const tone = {
  present: 'border-success/40 text-success',
  late: 'border-warning/40 text-warning',
  absent: 'border-destructive/40 text-destructive',
};

const PAGE_SIZE = 10;

export default function AttendanceHistory({ records }) {
  const [page, setPage] = useState(0);
  const sortedRecords = useMemo(
    () => [...records].sort((a, b) => (b.date || '').localeCompare(a.date || '')),
    [records]
  );
  const pageCount = Math.ceil(sortedRecords.length / PAGE_SIZE);
  const visibleRecords = sortedRecords.slice(page * PAGE_SIZE, (page + 1) * PAGE_SIZE);

  useEffect(() => {
    if (page >= pageCount) setPage(Math.max(pageCount - 1, 0));
  }, [page, pageCount]);

  const present = records.filter((r) => r.status === 'present').length;
  const late = records.filter((r) => r.status === 'late').length;
  const absent = records.filter((r) => r.status === 'absent').length;

  if (!records.length) {
    return <EmptyState icon={CalendarCheck} title="No attendance yet" description="Attendance appears here once the form teacher marks the register." />;
  }

  return (
    <div className="space-y-4">
      <div className="grid gap-3 sm:grid-cols-4">
        <Stat label="Days recorded" value={records.length} />
        <Stat label="Present" value={present} />
        <Stat label="Late" value={late} />
        <Stat label="Absent" value={absent} />
      </div>
      <div className="surface overflow-hidden">
        <table className="w-full text-sm">
          <tbody>
            {visibleRecords.map((r) => (
              <tr key={r.id} className="border-b border-border/60 last:border-0">
                <td className="px-4 py-2">{r.date}</td>
                <td className="px-4 py-2 text-right">
                  <Badge variant="outline" className={`text-[10px] capitalize ${tone[r.status]}`}>{r.status}</Badge>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {pageCount > 1 && (
        <div className="flex items-center justify-between gap-3 text-sm">
          <p className="text-muted-foreground">Showing {page * PAGE_SIZE + 1}–{Math.min((page + 1) * PAGE_SIZE, records.length)} of {records.length} records</p>
          <div className="flex gap-2">
            <Button variant="outline" size="sm" onClick={() => setPage((current) => current - 1)} disabled={page === 0}>Previous</Button>
            <Button variant="outline" size="sm" onClick={() => setPage((current) => current + 1)} disabled={page >= pageCount - 1}>Next</Button>
          </div>
        </div>
      )}
    </div>
  );
}

function Stat({ label, value }) {
  return (
    <div className="surface p-4">
      <p className="text-[11px] uppercase tracking-wide text-muted-foreground">{label}</p>
      <p className="mt-1 font-heading text-lg font-semibold">{value}</p>
    </div>
  );
}