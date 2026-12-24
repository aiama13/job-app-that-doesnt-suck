// Talks to Job App That Doesn't Suck on this computer. No keys are kept here.
const APP = "http://127.0.0.1:8321/api/fill/";

async function ask(path, body) {
    let response;

    try {
        response = await fetch(APP + path, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(body),
        });
    } catch {
        throw new Error("Open the job app first, then try again.");
    }

    const data = await response.json().catch(() => ({}));

    if (!response.ok) {
        throw new Error(typeof data.detail === "string" ? data.detail : "The job app couldn't do that.");
    }

    return data;
}

// Tells the app the add-on is on. Returns the resume file saved there, or null.
export const hello = async () => (await ask("hello", {})).resume;

// Returns { [fieldId]: answer }. null marks a question only the user can answer.
export const askForAnswers = (fields, fileNames) => ask("answers", { fields, file_names: fileNames });

// Returns a draft answer to one open-ended question.
export const askForSuggestion = async (question, job, revision) =>
    (await ask("suggest", { question, job, ...revision })).suggestion;
