import { base44 } from '@/api/base44Client';
import { items } from '@/lib/school';
import { getSchoolSettings } from '@/lib/schoolSettings';

const CACHE_TTL = 30_000;
const MAX_CACHE_ENTRIES = 50;
const dataCache = new Map();
const inFlight = new Map();

const emptyLearnerData = {
  settings: {},
  results: [],
  archiveReports: [],
  promotionHistory: [],
  transferHistory: [],
  attendance: [],
  payments: [],
  fees: [],
  timetable: [],
  workflowTimetable: [],
  notices: [],
  resources: [],
  events: [],
  documents: [],
  requests: [],
  loans: [],
  books: [],
  profile: {},
};

const sectionData = {
  overview: ['settings', 'results', 'attendance', 'payments', 'fees', 'timetable', 'notices', 'resources', 'events'],
  results: ['settings', 'results', 'attendance', 'archiveReports'],
  subjects: [],
  attendance: ['attendance'],
  timetable: ['settings', 'timetable', 'workflowTimetable'],
  calendar: ['events'],
  notices: ['notices'],
  finance: ['settings', 'fees', 'payments'],
  documents: ['documents'],
  requests: ['requests'],
  library: ['loans', 'books'],
  syllabi: ['resources'],
  notifications: [],
  profile: ['settings', 'profile', 'promotionHistory', 'transferHistory'],
  boarding: ['settings'],
  tutoring: [],
};

async function workflowRequest(path, fallbackMessage) {
  const response = await fetch(path, { credentials: 'include' });
  const result = await response.json().catch(() => []);
  if (!response.ok) throw new Error(result.error || fallbackMessage);
  return result;
}

function cacheKey(student, section, user) {
  return [
    String(user?.role || ''),
    String(user?.email || '').trim().toLowerCase(),
    String(student?.id || ''),
    section,
  ].join(':');
}

export function getCachedLearnerData(student, section = 'overview', user) {
  return dataCache.get(cacheKey(student, section, user))?.data || null;
}

export function hasFreshLearnerData(student, section = 'overview', user) {
  const cached = dataCache.get(cacheKey(student, section, user));
  return Boolean(cached && Date.now() - cached.savedAt < CACHE_TTL);
}

export async function loadLearnerData(student, section = 'overview', user, { force = false } = {}) {
  const key = cacheKey(student, section, user);
  const cached = dataCache.get(key);
  if (!force && cached && Date.now() - cached.savedAt < CACHE_TTL) return cached.data;
  if (inFlight.has(key)) return inFlight.get(key);

  const selectedData = [...new Set(['settings', ...(sectionData[section] || sectionData.overview)])];
  const loadData = {
    settings: () => getSchoolSettings(),
    results: () => base44.entities.Result.filter({ student_id: student.id, status: 'published' }, { limit: 200 }),
    attendance: () => base44.entities.Attendance.filter({ student_id: student.id }, { limit: 400 }),
    payments: () => base44.entities.Payment.filter({ student_id: student.id }, { limit: 200 }),
    fees: () => base44.entities.FeeItem.list({ limit: 200 }),
    timetable: () => student.class_arm_id
      ? base44.entities.TimetableEntry.filter({ class_arm_id: student.class_arm_id }, { limit: 200 })
      : Promise.resolve([]),
    notices: () => base44.entities.Notice.list({ sort: '-created_date', limit: 30 }),
    resources: () => base44.entities.ResourceItem.list({ sort: '-created_date', limit: 100 }),
    events: () => base44.entities.CalendarEvent.list({ sort: 'date', limit: 100 }),
    documents: () => base44.entities.StudentDocument.filter({ student_id: student.id }, { limit: 100 }),
    requests: () => base44.entities.PortalRequest.filter({ student_id: student.id }, { sort: '-created_date', limit: 50 }),
    loans: () => student.user_email
      ? base44.entities.LibraryLoan.filter({ member_email: student.user_email }, { sort: '-created_date', limit: 50 })
      : Promise.resolve([]),
    books: () => base44.entities.LibraryBook.list({ sort: 'title', limit: 300 }),
    profile: () => user?.email ? base44.entities.PortalProfile.filter({ email: user.email }) : Promise.resolve([]),
    archiveReports: () => workflowRequest(
      `/api/report-cards/archive?student_id=${encodeURIComponent(student.id)}`,
      'Could not load archived report cards.'
    ),
    workflowTimetable: () => workflowRequest('/api/workflows/timetable', 'Could not load session timetable.'),
    promotionHistory: () => workflowRequest('/api/workflows/promotions/mine', 'Could not load promotion history.'),
    transferHistory: () => workflowRequest('/api/workflows/transfers/mine', 'Could not load transfer history.'),
  };

  const request = Promise.all(selectedData.map(async (key) => [key, await loadData[key]()]))
    .then((loadedEntries) => {
      const loaded = { ...emptyLearnerData };
      for (const [key, value] of loadedEntries) loaded[key] = value;

      const settings = loaded.settings || {};
      loaded.results = items(loaded.results).filter((result) =>
        (!settings.session || result.session === settings.session)
        && (!settings.term || result.term === settings.term)
      );
      loaded.archiveReports = Array.isArray(loaded.archiveReports) ? loaded.archiveReports : [];
      loaded.promotionHistory = Array.isArray(loaded.promotionHistory) ? loaded.promotionHistory : [];
      loaded.transferHistory = Array.isArray(loaded.transferHistory) ? loaded.transferHistory : [];
      loaded.workflowTimetable = Array.isArray(loaded.workflowTimetable) ? loaded.workflowTimetable : [];
      for (const key of ['attendance', 'payments', 'fees', 'timetable', 'notices', 'resources', 'events', 'documents', 'requests', 'loans', 'books']) {
        loaded[key] = items(loaded[key]);
      }
      loaded.profile = items(loaded.profile)[0] || {};

      dataCache.set(key, { data: loaded, savedAt: Date.now() });
      while (dataCache.size > MAX_CACHE_ENTRIES) dataCache.delete(dataCache.keys().next().value);
      return loaded;
    })
    .finally(() => inFlight.delete(key));

  inFlight.set(key, request);
  return request;
}
