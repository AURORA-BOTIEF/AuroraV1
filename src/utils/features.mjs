// UI switches. The old slide editor (InfographicEditor) is hidden while the
// direct PowerPoint method is the only one: its code and route stay, and
// VITE_SLIDE_EDITOR_ENABLED=true brings its "Editar" buttons back.

function viteEnv() {
    try {
        return import.meta.env || {};
    } catch {
        return {};
    }
}

export function slideEditorEnabled(env = viteEnv()) {
    return String((env && env.VITE_SLIDE_EDITOR_ENABLED) || '').trim().toLowerCase() === 'true';
}
