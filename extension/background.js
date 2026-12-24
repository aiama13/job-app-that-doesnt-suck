// Service worker: the extension's long-lived side. Can call external APIs
// and the chrome.* APIs, but can't touch any page's DOM directly.

import { askForAnswers, askForSuggestion, hello } from "./helpers/app.js";

const handlers = { start, suggest, page, setJobCardMinimized };

chrome.runtime.onMessage.addListener((message, sender, sendResponse) => {
    const handler = handlers[message.type];

    if (handler) {
        handler(message, sender).then(sendResponse, (error) => sendResponse({ error: error.message }));

        return true; // Keeps the channel open for the async response.
    }
});

// Scans every frame of the tab, then asks the AI how to fill each field.
// Started from the job card (sender.tab) or the popup (the active tab).
async function start(_message, sender) {
    await syncResume();

    const [activeTab] = await chrome.tabs.query({ active: true, currentWindow: true });
    const tab = sender.tab ?? activeTab;

    const frames = await chrome.scripting.executeScript({
        target: { tabId: tab.id, allFrames: true },
        func: () => globalThis.scan?.(), // Frames without content.js return nothing.
    });

    const fields = frames.flatMap(({ frameId, result }) => (result ?? []).map((field) => ({ ...field, frameId })));

    const answers = await askForAnswers(fields, Object.keys(await getFiles()));

    // Every frame gets every answer; each only finds its own fields' ids.
    // Sent as a JSON string because executeScript silently drops null
    // values from objects in args - and null marks open-ended questions.
    await chrome.scripting.executeScript({
        target: { tabId: tab.id, allFrames: true },
        func: (answersJson) => globalThis.arm?.(JSON.parse(answersJson)),
        args: [JSON.stringify(answers)],
    });

    return { fields, answers };
}

// Drafts an answer to an open-ended question, from suggestionCard.js,
// tailored to the job this tab is applying for, if one was seen.
async function suggest({ question, previous, guidance }, sender) {
    const revision = previous && { previous, guidance };
    const job = await getJob(sender.tab.id);

    return { suggestion: await askForSuggestion(question, job, revision) };
}

// The resume comes from the job app, so it never has to be added here.
async function syncResume() {
    const resume = await hello();

    if (resume) {
        await chrome.storage.local.set({ files: { ...(await getFiles()), Resume: resume } });
    }
}

for (const event of [chrome.runtime.onInstalled, chrome.runtime.onStartup]) {
    event.addListener(() => syncResume().catch(() => {})); // The app may be closed.
}

async function getFiles() {
    const { files } = await chrome.storage.local.get("files");

    return files ?? {};
}


/*
==================================================
Job context
Each tab remembers the last job posting it showed, so the application
form on a later page - often several clicks on - knows which role it's
for. Kept in session storage: local only, cleared when Chrome closes.
==================================================
*/

const jobKey = (tabId) => `job:${tabId}`;

async function getJob(tabId) {
    const { [jobKey(tabId)]: job } = await chrome.storage.session.get(jobKey(tabId));

    return job ?? null;
}

// Reported by jobCard.js from every frame that has a job posting or a
// form. A form in a tab with a known job gets the job card (shown
// minimized if the user minimized it earlier in this tab).
async function page({ job, hasForm }, sender) {
    const tabId = sender.tab.id;
    let known = await getJob(tabId);

    // A different role replaces the old one (and opens its card) - except that
    // a guess read off the page never overrides real posting data.
    const isDowngrade = job?.guessed && known && !known.guessed;

    if (job && job.title !== known?.title && !isDowngrade) {
        known = { ...job, minimized: false };
        await chrome.storage.session.set({ [jobKey(tabId)]: known });
    }

    if (hasForm && known) {
        // The card lives in the top frame, even when the form is in an iframe.
        await chrome.tabs.sendMessage(tabId, { type: "showJobCard", job: known }, { frameId: 0 }).catch(() => {});
    }

    return { tabHasJob: Boolean(known) };
}

async function setJobCardMinimized({ minimized }, sender) {
    const job = await getJob(sender.tab.id);

    await chrome.storage.session.set({ [jobKey(sender.tab.id)]: { ...job, minimized } });

    return {};
}

// "Apply" often opens the form in a new tab - hand it the opener's job.
chrome.tabs.onCreated.addListener(async ({ id, openerTabId }) => {
    const job = openerTabId && (await getJob(openerTabId));

    if (job) {
        await chrome.storage.session.set({ [jobKey(id)]: job });
    }
});

chrome.tabs.onRemoved.addListener((tabId) => chrome.storage.session.remove(jobKey(tabId)));
