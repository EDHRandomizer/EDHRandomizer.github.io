// Where the backend API lives. On localhost (python dev_server.py) the API is
// served from the same origin; everywhere else it's the Vercel deployment.
// Override with ?api=https://some-preview.vercel.app for testing previews.
const PRODUCTION_API = 'https://edhrandomizer-api.vercel.app/api';

function resolveApiBase() {
    const override = new URLSearchParams(location.search).get('api');
    if (override) return override.replace(/\/$/, '') + (override.endsWith('/api') ? '' : '/api');
    if (['localhost', '127.0.0.1'].includes(location.hostname)) return `${location.origin}/api`;
    return PRODUCTION_API;
}

export const API_BASE = resolveApiBase();
