// Local compatibility adapter: keeps the original React pages and their
// Base44-style entity calls intact while routing all data through Flask.
const API = '/api';
let csrfToken = '';
function readCsrfCookie() {
  const prefix = 'school_csrf_token=';
  return document.cookie.split('; ').find((cookie) => cookie.startsWith(prefix))?.slice(prefix.length) || '';
}
async function request(path, options = {}) {
  const method = (options.method || 'GET').toUpperCase();
  const unsafe = !['GET', 'HEAD', 'OPTIONS'].includes(method);
  let token = readCsrfCookie() || csrfToken;
  if (unsafe && !token) {
    const csrfResponse = await fetch(`${API}/security/csrf`, { credentials: 'same-origin' });
    const csrfData = await csrfResponse.json().catch(() => ({}));
    if (!csrfResponse.ok || !csrfData.csrf_token) throw new Error('Unable to establish a secure session. Refresh the page and try again.');
    token = csrfData.csrf_token;
    csrfToken = token;
  }
  const response = await fetch(`${API}${path}`, {
    credentials: 'same-origin',
    ...options,
    headers: {
      ...(options.body instanceof FormData ? {} : { 'Content-Type': 'application/json' }),
      ...(unsafe ? { 'X-CSRF-Token': token } : {}),
      ...(options.headers || {}),
    },
  });
  csrfToken = response.headers.get('X-CSRF-Token') || csrfToken;
  const data = response.status === 204 ? null : await response.json().catch(() => ({}));
  if (!response.ok) {
    if (response.status === 401 && !path.startsWith('/auth/')) {
      window.dispatchEvent(new Event('school:session-expired'));
    }
    throw Object.assign(new Error(data?.error || `Request failed (${response.status})`), {
      status: response.status,
      data,
    });
  }
  return data;
}
const qs = (obj = {}) => {
  const p = new URLSearchParams();
  Object.entries(obj).forEach(([k, v]) => { if (v !== undefined && v !== null && v !== '') p.set(k, typeof v === 'object' ? JSON.stringify(v) : String(v)); });
  return p.toString();
};
const entity = (name) => ({
  list: (options = {}) => request(`/entities/${name}?${qs(options)}`),
  filter: (query = {}, options = {}) => request(`/entities/${name}?${qs({ ...options, where: JSON.stringify(query) })}`),
  create: (data) => request(`/entities/${name}`, { method: 'POST', body: JSON.stringify(data) }),
  update: (id, data) => request(`/entities/${name}/${encodeURIComponent(id)}`, { method: 'PATCH', body: JSON.stringify(data) }),
  delete: (id) => request(`/entities/${name}/${encodeURIComponent(id)}`, { method: 'DELETE' }),
  bulkCreate: (rows = []) => request(`/entities/${name}/bulk`, { method: 'POST', body: JSON.stringify({ rows }) }),
  bulkUpdate: (rows = []) => request(`/entities/${name}/bulk`, { method: 'PATCH', body: JSON.stringify({ rows }) }),
});
const entityNames = ['Assignment','Attendance','BoardingHouse','BoardingRoom','CalendarEvent','ClassArm','FeeItem','LibraryBook','LibraryLoan','Notice','Payment','PortalProfile','PortalRequest','ResourceItem','Result','SchoolSettings','StaffPayment','StaffProfile','Student','StudentDocument','Subject','TimetableEntry','User'];
const entities = Object.fromEntries(entityNames.map((name) => [name, entity(name)]));
const auth = {
  me: () => request('/auth/me'),
  switchPortalRole: (role) => request('/auth/portal-role', { method: 'POST', body: JSON.stringify({ role }) }),
  isAuthenticated: async () => { try { await request('/auth/me'); return true; } catch { return false; } },
  loginViaEmailPassword: (email, password) => request('/auth/login', { method: 'POST', body: JSON.stringify({ email, password }) }),
  passkeys: () => request('/auth/passkeys'),
  passkeyRegistrationOptions: () => request('/auth/passkeys/registration/options', { method: 'POST', body: JSON.stringify({}) }),
  verifyPasskeyRegistration: (challengeId, credential) => request('/auth/passkeys/registration/verify', { method: 'POST', body: JSON.stringify({ challenge_id: challengeId, credential }) }),
  removePasskey: (credentialId) => request(`/auth/passkeys/${encodeURIComponent(credentialId)}`, { method: 'DELETE' }),
  passkeyAuthenticationOptions: () => request('/auth/passkeys/authentication/options', { method: 'POST', body: JSON.stringify({}) }),
  verifyPasskeyAuthentication: (challengeId, credential) => request('/auth/passkeys/authentication/verify', { method: 'POST', body: JSON.stringify({ challenge_id: challengeId, credential }) }),
  verifyLoginOtp: (challengeId, code) => request('/auth/mfa/verify', { method: 'POST', body: JSON.stringify({ challenge_id: challengeId, code }) }),
  resendLoginOtp: (challengeId) => request('/auth/mfa/resend', { method: 'POST', body: JSON.stringify({ challenge_id: challengeId }) }),
  requestEmailChange: (newEmail, password) => request('/account/email-change/request', { method: 'POST', body: JSON.stringify({ new_email: newEmail, password }) }),
  verifyEmailChange: (requestId, code) => request('/account/email-change/verify', { method: 'POST', body: JSON.stringify({ request_id: requestId, code }) }),
  register: (payload) => request('/auth/register', { method: 'POST', body: JSON.stringify(payload) }),
  verifyOtp: ({ email, otpCode }) => request('/auth/verify', { method: 'POST', body: JSON.stringify({ email, otp: otpCode }) }),
  resendOtp: (email) => request('/auth/resend', { method: 'POST', body: JSON.stringify({ email }) }),
  setToken: () => {},
  logout: async (redirect = '/login') => { try { await request('/auth/logout', { method: 'POST' }); } finally { if (redirect) window.location.href = typeof redirect === 'string' && redirect.startsWith('/') ? redirect : '/login'; } },
  redirectToLogin: () => { window.location.href = '/login'; },
  loginWithProvider: () => { throw new Error('Google sign-in is not configured in this standalone installation. Use email and password.'); },
  updateMe: (payload) => request('/auth/me', { method: 'PATCH', body: JSON.stringify(payload) }),
  resetPasswordRequest: (email) => request('/auth/password/request', { method: 'POST', body: JSON.stringify({ email }) }),
  resetPassword: ({ resetToken, newPassword }) => request('/auth/password/reset', { method: 'POST', body: JSON.stringify({ token: resetToken, password: newPassword }) }),
};
const notifications = {
  getPreferences: () => request('/notifications/preferences'),
  updatePreferences: (payload) => request('/notifications/preferences', { method: 'PUT', body: JSON.stringify(payload) }),
  savePushSubscription: (subscription) => request('/push/subscriptions', { method: 'POST', body: JSON.stringify({ subscription }) }),
  checkPushSubscription: (endpoint) => request('/push/subscriptions/status', { method: 'POST', body: JSON.stringify({ endpoint }) }),
  removePushSubscription: (endpoint) => request('/push/subscriptions', { method: 'DELETE', body: JSON.stringify({ endpoint }) }),
};
const base44 = {
  auth,
  notifications,
  entities,
  parent: { children: () => request('/parent/children') },
  classArms: {
    reassignAndDelete: (id, targetClassArmId) => request(`/class-arms/${encodeURIComponent(id)}/reassign-delete`, { method: 'POST', body: JSON.stringify({ target_class_arm_id: targetClassArmId }) }),
  },
  academics: {
    sessions: () => request('/academic/sessions'),
    createSession: (payload) => request('/academic/sessions', { method: 'POST', body: JSON.stringify(payload) }),
    updateSession: (id, payload) => request(`/academic/sessions/${encodeURIComponent(id)}`, { method: 'PATCH', body: JSON.stringify(payload) }),
    createTerm: (sessionId, payload) => request(`/academic/sessions/${encodeURIComponent(sessionId)}/terms`, { method: 'POST', body: JSON.stringify(payload) }),
    updateTerm: (id, payload) => request(`/academic/terms/${encodeURIComponent(id)}`, { method: 'PATCH', body: JSON.stringify(payload) }),
    activateTerm: (id) => request(`/academic/terms/${encodeURIComponent(id)}/activate`, { method: 'POST', body: JSON.stringify({}) }),
    updateTermStatus: (id, status) => request(`/academic/terms/${encodeURIComponent(id)}/status`, { method: 'POST', body: JSON.stringify({ status }) }),
  },
  imports: {
    preview: (entity, csv) => request('/admin/imports/preview', { method: 'POST', body: JSON.stringify({ entity, csv }) }),
    commit: (previewId) => request('/admin/imports/commit', { method: 'POST', body: JSON.stringify({ preview_id: previewId }) }),
  },
  payments: {
    paystackStatus: () => request('/payments/paystack/status'),
    bursaryPaystackConfig: () => request('/bursary/paystack/config'),
    bursaryPaystackTransactions: (options = {}) => request(`/bursary/paystack/transactions?${qs(options)}`),
    updateBursaryPaystackConfig: (secretKey) => request('/bursary/paystack/config', { method: 'PUT', body: JSON.stringify({ secret_key: secretKey }) }),
    removeBursaryPaystackConfig: () => request('/bursary/paystack/config', { method: 'DELETE' }),
    initializePaystack: (payload) => request('/payments/paystack/initialize', { method: 'POST', body: JSON.stringify(payload) }),
    reconcileBursaryPaystackTransaction: (reference) => request(`/bursary/paystack/transactions/${encodeURIComponent(reference)}/reconcile`, { method: 'POST' }),
  },
  app: { getPublicSettings: () => request('/app/settings') },
  users: { inviteUser: (email, role = 'user') => request('/users/invite', { method: 'POST', body: JSON.stringify({ email, role }) }), resendInvite: (id) => request(`/users/${encodeURIComponent(id)}/resend-invite`, { method: 'POST' }), deleteAccount: (id) => request(`/users/${encodeURIComponent(id)}`, { method: 'DELETE' }) },
  integrations: { Core: {
    UploadPrivateFile: ({ file }) => upload(file, 'private'),
    UploadPublicFile: ({ file }) => upload(file, 'public'),
    CreateFileSignedUrl: ({ file_uri }) => request(`/files/signed?uri=${encodeURIComponent(file_uri)}`),
  } },
};
async function upload(file, visibility) {
  const form = new FormData(); form.append('file', file); form.append('visibility', visibility);
  return request('/files/upload', { method: 'POST', body: form });
}
export { base44 };
