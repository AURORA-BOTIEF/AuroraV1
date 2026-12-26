// Request body and menu for the course presentation (Book Editor).
//
// The deck is built with the direct method: the slide generator writes the
// slides with OpenAI's gpt-6.2-sol and python-pptx draws them. The provider
// chosen in the dialog is used only if OpenAI cannot be set up. The earlier
// HTML conversion is no longer offered in the UI; the backend still accepts
// `ppt_mode: "html"` per request.

export const PPT_METHOD = 'direct';

export const PPT_PROVIDERS = [
    { value: 'bedrock', label: 'AWS Bedrock (Claude / Nova)' },
    { value: 'openai', label: 'OpenAI (GPT 6.2 Sol)' },
];

export const PPT_PROVIDER_HELP = 'Las diapositivas las escribe OpenAI (GPT 6.2 Sol) sea cual sea el proveedor elegido; '
    + 'este proveedor solo se usa si OpenAI no está disponible.';

export function buildPptRequestBody({
    courseBucket,
    projectFolder,
    bookVersionKey,
    bookType,
    modelProvider,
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
        ppt_mode: PPT_METHOD,
        course_duration_hours: courseHours,
        presentation_style: presentationStyle,
        user_email: userEmail, // For end-user notifications
    };
}

// The deck exists once the generator has written its structure.
export function pptStructureKey(projectFolder) {
    return `${projectFolder}/infographics/infographic_structure.json`;
}

// Items of the PPT button's menu. `status` is 'checking', 'ready', 'missing'
// or 'unknown' (the check failed: let the person try the download).
export function pptMenuItems(status) {
    const ready = status === 'ready';
    const items = [
        {
            key: 'generate',
            label: ready ? '🔄 Regenerar presentación' : '📊 Generar presentación',
            disabled: false,
            note: ready ? 'Vuelve a crear las diapositivas a partir del libro.' : '',
        },
        {
            key: 'download',
            label: '📥 Descargar presentación (.pptx)',
            disabled: status === 'missing' || status === 'checking',
            note: status === 'missing'
                ? 'Aún no se ha generado una presentación para este curso.'
                : status === 'checking' ? 'Comprobando si hay una presentación…' : '',
        },
    ];
    return items;
}
