// JSON requests to the game API with a timeout and readable errors.
export async function requestJson(url, { method = 'GET', body, timeout = 15000 } = {}) {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), timeout);
    try {
        const res = await fetch(url, {
            method,
            headers: body ? { 'Content-Type': 'application/json' } : undefined,
            body: body ? JSON.stringify(body) : undefined,
            signal: controller.signal,
            cache: 'no-store',
        });
        let data;
        try { data = await res.json(); } catch { data = { message: `HTTP ${res.status}` }; }
        if (!res.ok || data.error) {
            const err = new Error(data.message || `HTTP ${res.status}`);
            err.status = res.status;
            throw err;
        }
        if (res.status === 202) data.accepted = true;
        return data;
    } catch (e) {
        if (e.name === 'AbortError') throw new Error('The server took too long to respond');
        throw e;
    } finally {
        clearTimeout(timer);
    }
}
