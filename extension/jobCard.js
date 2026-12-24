// Spots job postings and application forms, and shows the job card - a
// small card at the top right saying which role we'll tailor answers to,
// with a button to start filling. Detection is free: no AI, just reading
// the page.

const MIN_FORM_FIELDS = 3;

// Re-checks as the page changes, at most every 2 seconds. Single-page apps
// render content well after load, and multi-step forms (Workday) swap in
// each new step without loading a new page.
let checkScheduled = false;

const pageWatcher = new MutationObserver(() => {
    keepCardAttached();

    if (!checkScheduled) {
        checkScheduled = true;
        setTimeout(() => {
            checkScheduled = false;
            reportPage();
        }, 2000);
    }
});

// Field elements already reported, so each form - or each step of a
// multi-step form, which renders brand new elements - is reported once.
const reportedFields = new WeakSet();

let reportedJobTitle = null;

// Tells background.js what this frame has: a new job posting, a new form
// (at least a few fields we haven't reported before), or both.
async function reportPage() {
    const job = findJobPosting();
    const newFields = [...document.querySelectorAll(FIELDS)].filter(
        (field) => isFillable(field) && !reportedFields.has(field)
    );
    const hasForm = newFields.length >= MIN_FORM_FIELDS;
    const isNewJob = job && job.title !== reportedJobTitle;

    if (!hasForm && !isNewJob) {
        return;
    }

    if (hasForm) {
        newFields.forEach((field) => reportedFields.add(field));
    }

    reportedJobTitle = job?.title ?? reportedJobTitle;

    const { tabHasJob } = await chrome.runtime.sendMessage({ type: "page", job, hasForm });

    // Nothing to watch for in a tab that isn't applying for a job.
    if (!tabHasJob) {
        pageWatcher.disconnect();
    }
}

const MAX_DESCRIPTION = 6000; // Caps the description so it doesn't blow up every prompt.

function findJobPosting() {
    return structuredJobPosting() ?? pageJobPosting();
}

// Job pages embed a machine-readable copy of the posting for Google's job
// search: <script type="application/ld+json"> with "@type": "JobPosting".
// Workday, Lever, Ashby and most career sites include it.
function structuredJobPosting() {
    for (const script of document.querySelectorAll('script[type="application/ld+json"]')) {
        try {
            const items = [JSON.parse(script.textContent)].flat().flatMap((item) => [item, ...(item?.["@graph"] ?? [])]);
            const posting = items.find((item) => [item?.["@type"]].flat().includes("JobPosting"));

            if (posting) {
                return {
                    title: posting.title,
                    company: posting.hiringOrganization?.name ?? null,
                    // The description is HTML; keep just the text.
                    description: new DOMParser().parseFromString(posting.description ?? "", "text/html").body.textContent.trim().slice(0, MAX_DESCRIPTION),
                };
            }
        } catch {
            // Malformed JSON-LD - not our problem, keep looking.
        }
    }

    return null;
}

// Fallback for sites that don't embed that data (Greenhouse): a page with a
// file upload that mentions a resume is taken as an application, and the
// role is read from the page itself.
function pageJobPosting() {
    if (!document.querySelector("input[type=file]") || !/\b(resume|cv)\b/i.test(document.body.innerText)) {
        return null;
    }

    // og:title is what link previews show - on job pages, the job title.
    const title = document.querySelector('meta[property="og:title"]')?.content || document.querySelector("h1")?.innerText.trim();

    if (!title) {
        return null;
    }

    // The page's main content minus the form is the description.
    const content = (document.querySelector("main") ?? document.body).cloneNode(true);

    content.querySelectorAll("form, script, style").forEach((element) => element.remove());

    return {
        title,
        // Tab titles often read "Job Application for <role> at <company>".
        company: document.title.match(/ at (.+)$/)?.[1] ?? document.querySelector('meta[property="og:site_name"]')?.content ?? location.hostname,
        description: content.textContent.replace(/\s+/g, " ").trim().slice(0, MAX_DESCRIPTION),
        guessed: true,
    };
}

pageWatcher.observe(document.documentElement, { childList: true, subtree: true });
reportPage();


/*
==================================================
The card (top frame only)
==================================================
*/

// Job boards you browse rather than apply on. Their postings are still
// noted, so an application opened from them knows the role - but the card
// never shows there.
const NO_CARD_SITES = ["linkedin.com"];

const isNoCardSite = NO_CARD_SITES.some(
    (site) => location.hostname === site || location.hostname.endsWith(`.${site}`)
);

// A remembered role travels with the tab, and to tabs opened from it - so
// the page has to mention the role before the card shows. Otherwise any
// form you visit later in that tab (a login, a checkout) would get it.
function mentionsRole(title) {
    const normalize = (text) => text.toLowerCase().replace(/\s+/g, " ").trim();

    // textContent, not innerText: innerText skips anything not rendered yet,
    // and forms are often reported while the page is still settling.
    return normalize(document.body.textContent).includes(normalize(title));
}

chrome.runtime.onMessage.addListener((message) => {
    if (message.type === "showJobCard" && window === window.top && !isNoCardSite && mentionsRole(message.job.title)) {
        showJobCard(message.job);
    }
});

const READY_TEXT = "I'll tailor your answers to this role.";

let jobCard = null; // The card's shadow root, once it's on the page.

// React apps (Greenhouse) take over the whole document as they start up
// and delete anything they don't recognize - the card included. Put it
// back, as it was, whenever that happens.
function keepCardAttached() {
    if (jobCard && !jobCard.host.isConnected) {
        document.documentElement.append(jobCard.host);
    }
}

// Built once, then kept on the page. Later reports - every new form the
// rescans find - refresh it in place, so it never pops up again.
function showJobCard(job) {
    jobCard ??= createJobCard();
    keepCardAttached();
    jobCard.querySelector(".title").textContent = job.title;
    jobCard.querySelector(".company").textContent = job.company ?? "";
    jobCard.querySelector(".root").classList.toggle("minimized", job.minimized);

    // New fields to fill: offer Start again, unless it's mid-run.
    const startButton = jobCard.querySelector(".start");

    if (!startButton.disabled) {
        startButton.hidden = false;
        jobCard.querySelector(".status").textContent = READY_TEXT;
    }
}

function createJobCard() {
    const host = document.createElement("div");

    host.id = "counterform-job-card";
    host.style.cssText = "position: fixed; top: 16px; right: 16px; z-index: 2147483647;";

    const shadow = host.attachShadow({ mode: "open" });

    shadow.innerHTML = `
        <style>
            :host { all: initial; }
            .root { font: 13.5px/1.5 -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; }
            .card { box-sizing: border-box; width: 300px; padding: 10px 10px 14px 16px; border-radius: 12px;
                    background: #1e2530; color: #e2e8f0; border: 1px solid rgba(255, 255, 255, 0.08);
                    box-shadow: 0 12px 32px rgba(0, 0, 0, 0.35), 0 2px 8px rgba(0, 0, 0, 0.2);
                    animation: slide-in 0.2s ease-out; }
            .minimized .card, .root:not(.minimized) .expand { display: none; }
            .top { display: flex; align-items: center; gap: 6px; margin-bottom: 4px; color: #8ea1c0;
                   font-size: 11px; font-weight: 600; letter-spacing: 0.03em; text-transform: uppercase; }
            .dot { width: 6px; height: 6px; border-radius: 50%; background: #60a5fa; }
            .minimize { all: unset; display: grid; place-items: center; width: 28px; height: 28px;
                        margin-left: auto; border-radius: 6px; color: #8ea1c0; font-size: 20px; cursor: pointer; }
            .minimize:hover { background: rgba(255, 255, 255, 0.08); color: #e2e8f0; }
            .body { padding-right: 6px; }
            .title { margin: 0; font-weight: 600; }
            .company { margin: 0 0 10px; color: #9aa7bb; }
            .status { margin: 0 0 10px; color: #9aa7bb; font-size: 12.5px; }
            .start { all: unset; box-sizing: border-box; display: block; width: 100%; padding: 7px 12px;
                     border-radius: 7px; background: #3b82f6; color: #fff; text-align: center;
                     font-size: 12.5px; font-weight: 500; cursor: pointer; }
            .start:hover { background: #2563eb; }
            .start[disabled] { opacity: 0.6; cursor: default; }
            .start[hidden] { display: none; }
            .expand { all: unset; display: grid; place-items: center; width: 36px; height: 36px;
                      border-radius: 10px; background: #3b82f6; color: #fff; font-weight: 700; cursor: pointer;
                      box-shadow: 0 6px 16px rgba(0, 0, 0, 0.3); animation: slide-in 0.2s ease-out; }
            .expand:hover { background: #2563eb; }
            @keyframes slide-in { from { opacity: 0; transform: translateX(16px); } to { opacity: 1; transform: none; } }
        </style>
        <div class="root">
            <button class="expand" title="Counterform">C</button>
            <div class="card">
                <div class="top"><span class="dot"></span>Counterform<button class="minimize" title="Minimize">×</button></div>
                <div class="body">
                    <p class="title"></p>
                    <p class="company"></p>
                    <p class="status"></p>
                    <button class="start">Start filling</button>
                </div>
            </div>
        </div>
    `;

    const root = shadow.querySelector(".root");
    const status = shadow.querySelector(".status");
    const startButton = shadow.querySelector(".start");

    // Remembered per tab, so later pages and steps open the way it was left.
    const setMinimized = (minimized) => {
        root.classList.toggle("minimized", minimized);
        chrome.runtime.sendMessage({ type: "setJobCardMinimized", minimized });
    };

    shadow.querySelector(".minimize").addEventListener("click", () => setMinimized(true));
    shadow.querySelector(".expand").addEventListener("click", () => setMinimized(false));

    startButton.addEventListener("click", async () => {
        startButton.disabled = true;
        status.textContent = "Preparing answers…";

        const { answers, error } = await chrome.runtime.sendMessage({ type: "start" });

        startButton.disabled = false;

        if (error) {
            status.textContent = error;
            return;
        }

        status.textContent = `${Object.keys(answers).length} fields ready - click a field to fill it.`;
        startButton.hidden = true;
    });

    document.documentElement.append(host);

    return shadow;
}
