import assert from 'node:assert/strict';
import test from 'node:test';
import {
    PPT_PROVIDER_HELP,
    PPT_PROVIDERS,
    buildPptRequestBody,
    pptMenuItems,
    pptStructureKey,
} from './pptRequest.mjs';
import { requestPptDownload } from './pptDownload.mjs';
import { slideEditorEnabled } from './features.mjs';

const base = {
    courseBucket: 'crewai-course-artifacts',
    projectFolder: '261224-THOR-TEST9-SEM-M365-COPILOT',
    bookVersionKey: null,
    bookType: 'theory',
    modelProvider: 'bedrock',
    courseHours: 1,
    presentationStyle: 'professional',
    userEmail: null,
};

// --- Only the direct method ---------------------------------------------------------

test('the request always asks for the direct method', () => {
    assert.equal(buildPptRequestBody(base).ppt_mode, 'direct');
    // A stray pptMethod (an old caller) cannot bring back the HTML method.
    assert.equal(buildPptRequestBody({ ...base, pptMethod: 'html' }).ppt_mode, 'direct');
});

test('the rest of the body is unchanged', () => {
    assert.deepEqual(buildPptRequestBody({ ...base, modelProvider: 'openai' }), {
        course_bucket: 'crewai-course-artifacts',
        project_folder: '261224-THOR-TEST9-SEM-M365-COPILOT',
        book_version_key: null,
        book_type: 'theory',
        model_provider: 'openai',
        ppt_mode: 'direct',
        course_duration_hours: 1,
        presentation_style: 'professional',
        user_email: null,
    });
});

test('the provider text says who writes the slides', () => {
    assert.match(PPT_PROVIDER_HELP, /OpenAI \(GPT 6\.2 Sol\)/);
    assert.match(PPT_PROVIDER_HELP, /solo se usa si OpenAI no está disponible/);
    assert.deepEqual(PPT_PROVIDERS.map((p) => p.value), ['bedrock', 'openai']);
    assert.ok(!PPT_PROVIDERS.some((p) => /5\.6|Terra/.test(p.label)));
});

// --- The PPT menu -------------------------------------------------------------------

test('without a deck: generate, and download disabled with a note', () => {
    const [generar, descargar] = pptMenuItems('missing');
    assert.equal(generar.key, 'generate');
    assert.match(generar.label, /Generar presentación/);
    assert.equal(generar.disabled, false);
    assert.equal(descargar.key, 'download');
    assert.equal(descargar.disabled, true);
    assert.match(descargar.note, /Aún no se ha generado/);
});

test('with a deck: regenerate, and download enabled', () => {
    const [generar, descargar] = pptMenuItems('ready');
    assert.match(generar.label, /Regenerar presentación/);
    assert.equal(descargar.disabled, false);
    assert.equal(descargar.note, '');
});

test('while checking, download waits; if the check fails, download is allowed', () => {
    assert.equal(pptMenuItems('checking')[1].disabled, true);
    assert.equal(pptMenuItems('unknown')[1].disabled, false);
});

test('the deck is found by its structure file', () => {
    assert.equal(pptStructureKey('C1'), 'C1/infographics/infographic_structure.json');
});

// --- Download from the Book Editor --------------------------------------------------

function respuesta(status, body) {
    return { status, ok: status >= 200 && status < 300, json: async () => body };
}

test('the download returns the presigned URL', async () => {
    const pedidos = [];
    const data = await requestPptDownload('https://api', 'C 1', {
        fetchFn: async (url) => {
            pedidos.push(url);
            return respuesta(200, { download_url: 'https://s3/x.pptx', filename: 'C 1.pptx' });
        },
    });
    assert.equal(data.download_url, 'https://s3/x.pptx');
    assert.deepEqual(pedidos, ['https://api/infographic/C%201/ppt']);
});

test('after a gateway timeout the download polls until the export lands', async () => {
    const respuestas = [respuesta(504, {}), respuesta(404, {}), respuesta(200, { download_url: 'u' })];
    const pedidos = [];
    const avances = [];
    const data = await requestPptDownload('https://api', 'C1', {
        fetchFn: async (url) => {
            pedidos.push(url);
            return respuestas.shift();
        },
        sleep: async () => {},
        onProgress: (n) => avances.push(n),
    });
    assert.equal(data.download_url, 'u');
    assert.deepEqual(pedidos.slice(1), [
        'https://api/infographic/C1/ppt?check_only=true',
        'https://api/infographic/C1/ppt?check_only=true',
    ]);
    assert.deepEqual(avances, [1, 2]);
});

test('no deck yet and a quality rejection give clear messages', async () => {
    await assert.rejects(
        requestPptDownload('https://api', 'C1', { fetchFn: async () => respuesta(404, { error: 'PPT not found' }) }),
        /Aún no se ha generado una presentación/,
    );
    await assert.rejects(
        requestPptDownload('https://api', 'C1', {
            fetchFn: async () => respuesta(422, { quality_report: { issues: [{ message: 'tabla vacía' }] } }),
        }),
        /no se exportó.*tabla vacía/,
    );
});

// --- The old slide editor is hidden ---------------------------------------------------

test('the slide editor is hidden unless switched on', () => {
    assert.equal(slideEditorEnabled({}), false);
    assert.equal(slideEditorEnabled({ VITE_SLIDE_EDITOR_ENABLED: 'false' }), false);
    assert.equal(slideEditorEnabled({ VITE_SLIDE_EDITOR_ENABLED: 'true' }), true);
    assert.equal(slideEditorEnabled(), false);
});
