import { useState } from 'react';
import { base44 } from '@/api/base44Client';
import { Download, FileUp, Loader2 } from 'lucide-react';

const IMPORT_FIELDS = {
  Student: [
    'admission_no', 'full_name', 'gender', 'date_of_birth', 'admission_date', 'level',
    'class_arm_id', 'class_arm_name', 'track', 'status', 'guardian_name', 'guardian_phone',
    'guardian_email', 'user_email', 'address', 'boarding_status',
  ],
  StaffProfile: [
    'full_name', 'email', 'phone', 'gender', 'date_of_birth', 'nationality', 'address',
    'role', 'active', 'employment_date',
  ],
};

function downloadFile(filename, content, type = 'text/csv;charset=utf-8') {
  const url = URL.createObjectURL(new Blob([`\uFEFF${content}`], { type }));
  const link = document.createElement('a');
  link.href = url;
  link.download = filename;
  document.body.appendChild(link);
  link.click();
  link.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export default function CsvImportExport({ entity, onComplete }) {
  const [file, setFile] = useState(null);
  const [preview, setPreview] = useState(null);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState('');
  const [error, setError] = useState('');
  const fields = IMPORT_FIELDS[entity] || [];

  const downloadTemplate = () => downloadFile(`${entity === 'Student' ? 'student' : 'staff'}-import-template.csv`, fields.join(','));

  const previewFile = async () => {
    if (!file) return;
    setBusy(true);
    setError('');
    setMessage('');
    setPreview(null);
    try {
      if (file.size > 1_000_000) throw new Error('CSV files must be no larger than 1 MB.');
      const result = await base44.imports.preview(entity, await file.text());
      setPreview(result);
    } catch (requestError) {
      const validationErrors = requestError.data?.errors;
      setPreview(validationErrors ? { errors: validationErrors, rows: [], valid_count: 0 } : null);
      setError(validationErrors ? '' : requestError.message);
    } finally {
      setBusy(false);
    }
  };

  const commit = async () => {
    if (!preview?.preview_id) return;
    setBusy(true);
    setError('');
    setMessage('');
    try {
      const result = await base44.imports.commit(preview.preview_id);
      setMessage(`${result.imported} ${entity === 'Student' ? 'student' : 'staff'} record${result.imported === 1 ? '' : 's'} imported.`);
      setPreview(null);
      setFile(null);
      await onComplete?.();
    } catch (requestError) {
      setError(requestError.message);
    } finally {
      setBusy(false);
    }
  };

  const exportCsv = () => { window.location.href = `/api/admin/exports/${entity}`; };

  return (
    <section className="surface mb-5 space-y-3 p-4">
      <div>
        <h2 className="text-sm font-semibold">CSV import & export</h2>
        <p className="mt-1 text-xs text-muted-foreground">
          Import up to 500 records after preview and validation. Student registration numbers may be left blank to generate them on import.
          Use class arm IDs from the class setup, not display names.
        </p>
      </div>
      <div className="flex flex-col gap-2 sm:flex-row sm:items-center">
        <input type="file" accept=".csv,text/csv" className="h-9 max-w-md rounded-md border border-input bg-background px-3 py-1 text-sm" onChange={(event) => { setFile(event.target.files?.[0] || null); setPreview(null); setError(''); }} />
        <button type="button" onClick={previewFile} disabled={!file || busy} className="inline-flex h-9 items-center justify-center gap-2 rounded-md border border-input px-4 text-sm font-medium hover:bg-accent disabled:opacity-50">
          {busy ? <Loader2 className="h-4 w-4 animate-spin" /> : <FileUp className="h-4 w-4" />} Preview import
        </button>
        <button type="button" onClick={downloadTemplate} className="inline-flex h-9 items-center justify-center gap-2 rounded-md border border-input px-4 text-sm font-medium hover:bg-accent"><Download className="h-4 w-4" /> Template</button>
        <button type="button" onClick={exportCsv} className="inline-flex h-9 items-center justify-center gap-2 rounded-md border border-input px-4 text-sm font-medium hover:bg-accent"><Download className="h-4 w-4" /> Export records</button>
      </div>
      {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
      {message && <p role="status" className="text-sm text-green-700">{message}</p>}
      {preview && (
        <div className="space-y-2 border-t pt-3">
          {preview.errors?.length ? (
            <div role="alert" className="text-sm text-destructive">
              <p className="font-medium">Fix these issues, then preview the CSV again:</p>
              <ul className="mt-1 list-inside list-disc">{preview.errors.map((item) => <li key={item}>{item}</li>)}</ul>
            </div>
          ) : (
            <>
              <p className="text-sm">Validated {preview.valid_count} record{preview.valid_count === 1 ? '' : 's'} (showing up to 20).</p>
              <div className="overflow-x-auto">
                <table className="w-full text-xs">
                  <thead><tr className="border-b text-left">{['Line','Name',entity === 'Student' ? 'Admission number' : 'Email',entity === 'Student' ? 'Level' : 'Role'].map((heading) => <th key={heading} className="px-2 py-2">{heading}</th>)}</tr></thead>
                  <tbody>{(preview.rows || []).map((row) => (
                    <tr key={row.line} className="border-b last:border-0">
                      <td className="px-2 py-2">{row.line}</td>
                      <td className="px-2 py-2">{row.data.full_name}</td>
                      <td className="px-2 py-2">{entity === 'Student' ? row.data.admission_no || 'Generated on import' : row.data.email || '—'}</td>
                      <td className="px-2 py-2">{entity === 'Student' ? row.data.level : row.data.role}</td>
                    </tr>
                  ))}</tbody>
                </table>
              </div>
              <button type="button" onClick={commit} disabled={busy} className="inline-flex h-9 items-center justify-center gap-2 rounded-md bg-primary px-4 text-sm font-medium text-primary-foreground hover:bg-primary/90 disabled:opacity-50">
                {busy && <Loader2 className="h-4 w-4 animate-spin" />} Import validated records
              </button>
              <p className="text-xs text-muted-foreground">The encrypted preview expires after 15 minutes and can be used once. Export files contain personal information; store and share them securely.</p>
            </>
          )}
        </div>
      )}
    </section>
  );
}
