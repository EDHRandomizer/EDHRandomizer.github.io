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

// Open the connection to the API while the page is still starting up, so the first request doesn't pay for it.
if (typeof document !== 'undefined' && /^https?:/.test(API_BASE)) {
    const link = document.createElement('link');
    link.rel = 'preconnect';
    link.href = new URL(API_BASE).origin;
    link.crossOrigin = 'anonymous';
    document.head.append(link);
}
