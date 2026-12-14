import AppShell from '@/components/AppShell';
import PageHeader from '@/components/PageHeader';
import TutoringWorkspace from '@/components/portal/TutoringWorkspace';

export default function TutoringPage({ role }) {
  const roleNames = {
    admin: 'Admin',
    principal: 'Principal',
    bursar: 'Bursary',
  };
  const shellRole = role === 'bursar' ? 'bursar' : role;

  return (
    <AppShell role={shellRole}>
      <PageHeader
        title="Tutoring marketplace"
        description={`${roleNames[role] || role} oversight for tutor applications, lessons, quotations and financial records.`}
      />
      <TutoringWorkspace role={role} />
    </AppShell>
  );
}
