import { request } from './client.js';

export const api = {
  signIn: data => request('/auth/login', { method: 'POST', body: data }),
  profile: () => request('/profile'),
  datasets: () => request('/datasets'),
  dataset: id => request('/datasets/' + id),
  upload: data => request('/datasets', { method: 'POST', body: data }),
  runs: () => request('/runs'),
  run: id => request('/runs/' + id),
  submit: data => request('/runs', { method: 'POST', body: data }),
  review: (id, data) => request('/runs/' + id + '/review', { method: 'POST', body: data }),
  reviews: () => request('/reviews'),
  audit: () => request('/audit'),
  reopeningObservations: () => request('/reopening/observations'),
  seedReopening: () => request('/reopening/seed', { method: 'POST' }),
  reopeningReports: () => request('/reopening/reports'),
  createReopeningReport: data => request('/reopening/reports', { method: 'POST', body: data }),
  download: path => request(path, { download: true }),
};
