// Options and request body for the "Generar Presentación del Curso" dialog.
//
// Two ways to build the deck:
// - "direct" (default): the slide generator writes the slides with OpenAI's
//   gpt-6.2-sol and python-pptx draws them. The provider chosen in the dialog is
//   used only if OpenAI cannot be set up.
// - "html": the earlier method. The chosen provider writes HTML slides, which
//   are converted to PowerPoint.
// The backend reads `ppt_mode` (PptBatchOrchestrator → each batch) and keeps
// it in the deck structure, so the merge and the export follow the same method.

export const PPT_METHODS = [
    { value: 'direct', label: 'PowerPoint directo (recomendado)' },
    { value: 'html', label: 'Conversión desde HTML (método anterior)' },
];

export const DEFAULT_PPT_METHOD = 'direct';

export const PPT_PROVIDERS = [
    { value: 'bedrock', label: 'AWS Bedrock (Claude / Nova)' },
    { value: 'openai', label: 'OpenAI (GPT 6.2 Sol)' },
];

export function normalizePptMethod(method) {
    const value = String(method || '').trim().toLowerCase();
    return PPT_METHODS.some((m) => m.value === value) ? value : DEFAULT_PPT_METHOD;
}

// What the provider select actually does under each method.
export function pptProviderHelp(method) {
    if (normalizePptMethod(method) === 'direct') {
        return 'Con PowerPoint directo, las diapositivas las escribe OpenAI (GPT 6.2 Sol) sea cual sea el proveedor elegido; '
            + 'este proveedor solo se usa si OpenAI no está disponible.';
    }
    return 'Con la conversión desde HTML, este proveedor escribe las diapositivas.';
}

export function buildPptRequestBody({
    courseBucket,
    projectFolder,
    bookVersionKey,
    bookType,
    modelProvider,
    pptMethod,
    courseHours,
    presentationStyle,
    userEmail,
}) {
    return {
        course_bucket: courseBucket,
        project_folder: projectFolder,
        book_version_key: bookVersionKey, // null means auto-discover
        book_type: bookType, // 'theory' or 'lab'
        model_provider: modelProvider,
        ppt_mode: normalizePptMethod(pptMethod),
        course_duration_hours: courseHours,
        presentation_style: presentationStyle,
        user_email: userEmail, // For end-user notifications
    };
}
