import assert from 'node:assert/strict';
import test from 'node:test';
import {
    DEFAULT_PPT_METHOD,
    PPT_METHODS,
    buildPptRequestBody,
    normalizePptMethod,
    pptProviderHelp,
} from './pptRequest.mjs';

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

test('the new method is the default and sends ppt_mode "direct"', () => {
    assert.equal(DEFAULT_PPT_METHOD, 'direct');
    assert.equal(PPT_METHODS[0].value, 'direct');
    assert.equal(buildPptRequestBody({ ...base, pptMethod: 'direct' }).ppt_mode, 'direct');
    assert.equal(buildPptRequestBody({ ...base }).ppt_mode, 'direct');
});

test('the old method sends ppt_mode "html"', () => {
    assert.equal(buildPptRequestBody({ ...base, pptMethod: 'html' }).ppt_mode, 'html');
});

test('an unknown value falls back to the default', () => {
    assert.equal(normalizePptMethod('pdf'), 'direct');
    assert.equal(normalizePptMethod(' HTML '), 'html');
});

test('the rest of the body is unchanged', () => {
    const body = buildPptRequestBody({ ...base, pptMethod: 'html', modelProvider: 'openai' });
    assert.deepEqual(body, {
        course_bucket: 'crewai-course-artifacts',
        project_folder: '261224-THOR-TEST9-SEM-M365-COPILOT',
        book_version_key: null,
        book_type: 'theory',
        model_provider: 'openai',
        ppt_mode: 'html',
        course_duration_hours: 1,
        presentation_style: 'professional',
        user_email: null,
    });
});

test('the provider help says who writes the slides', () => {
    assert.match(pptProviderHelp('direct'), /OpenAI/);
    assert.match(pptProviderHelp('direct'), /solo se usa si OpenAI no está disponible/);
    assert.match(pptProviderHelp('html'), /este proveedor escribe las diapositivas/);
});
