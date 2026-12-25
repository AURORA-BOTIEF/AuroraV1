// Download the course deck from the export endpoint, as the slide viewer does:
// GET /infographic/{folder}/ppt builds the .pptx from the deck structure and
// returns a presigned URL. When API Gateway times out (500/504), poll with
// check_only=true until the fresh export lands.

import { pptExportMessage } from './pptExportMessage.mjs';

export async function requestPptDownload(apiBase, folder, {
    fetchFn = fetch,
    sleep = (ms) => new Promise((r) => setTimeout(r, ms)),
    onProgress = () => {},
    maxAttempts = 12,
    intervalMs = 5000,
} = {}) {
    const url = `${apiBase}/infographic/${encodeURIComponent(folder)}/ppt`;
    const headers = { Accept: 'application/json' };
    let response = await fetchFn(url, { method: 'GET', headers });

    if (response.status === 500 || response.status === 504) {
        for (let attempt = 1; attempt <= maxAttempts; attempt++) {
            onProgress(attempt, maxAttempts);
            await sleep(intervalMs);
            const poll = await fetchFn(`${url}?check_only=true`, { method: 'GET', headers });
            if (poll.ok || ![404, 409].includes(poll.status)) {
                response = poll;
                break;
            }
        }
    }

    if (!response.ok) {
        const body = await response.json().catch(() => ({}));
        if (response.status === 404) {
            throw new Error('Aún no se ha generado una presentación para este curso.');
        }
        throw new Error(pptExportMessage(response.status, body));
    }
    const data = await response.json();
    if (!data || !data.download_url) {
        throw new Error('No se recibió el enlace de descarga.');
    }
    return data;
}
