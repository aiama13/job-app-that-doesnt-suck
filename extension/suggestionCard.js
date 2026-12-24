// The "Suggested answer" card shown under an open-ended question when the
// user focuses it - drafted on demand by background.js, with Regenerate
// (optionally steered by typed guidance), Use this, and Dismiss.
// Ported from the prototype's suggestionCard.js.

const HOST_ID = "counterform-suggestion-host";

// Field id -> drafted answer, so refocusing a field shows its draft
// instantly instead of re-fetching.
const cachedSuggestions = new Map();
const fetching = new Set();

// Set by mountCard() each time a card is shown - tears down that card's
// own dismiss listeners before a new one takes its place, so repeated
// renders (loading -> answer -> regenerating -> answer) don't stack up
// duplicate document-level listeners.
let closeCard = null;


// Called by clickToFill.js when an open-ended field is focused.
// onUse(draft) puts the accepted draft into the field.
function suggest(target, onUse) {
    const id = target.dataset.counterformId;
    const cached = cachedSuggestions.get(id);

    if (cached) {
        renderAnswerCard(target, cached, onUse);
        return;
    }

    if (fetching.has(id)) {
        return;
    }

    // Only the very first, automatic fetch needs to check whether the
    // user is still even looking at the field by the time it resolves -
    // a Regenerate click is explicit, continued engagement with an
    // already-open card, so that check doesn't apply there.
    fetchAndRender(target, onUse, null, { requireStillFocused: true });
}


async function fetchAndRender(target, onUse, revision, { requireStillFocused }) {
    const id = target.dataset.counterformId;

    fetching.add(id);
    renderLoadingCard(target);

    try {
        const response = await chrome.runtime.sendMessage({
            type: "suggest",
            question: labelOf(target),
            ...revision,
        });

        if (!response?.suggestion) {
            throw new Error(response?.error ?? "No suggestion available");
        }

        cachedSuggestions.set(id, response.suggestion);

        if (requireStillFocused && document.activeElement !== target) {
            // Left before it arrived - don't pop up out of nowhere, just
            // leave it cached so the next focus shows it instantly
            // instead of re-fetching.
            closeCard?.();
            return;
        }

        renderAnswerCard(target, response.suggestion, onUse);
    } catch (error) {
        renderMessageCard(target, error.message);
    } finally {
        fetching.delete(id);
    }
}

// Styles shared by every card state - kept as one block so the loading
// and answer cards look identical apart from their content.
const CARD_STYLES = `
    <style>
        :host { all: initial; }
        .card {
            box-sizing: border-box;
            display: block;
            width: 320px;
            max-width: calc(100vw - 24px);
            font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
            font-size: 13.5px;
            line-height: 1.5;
            color: #e2e8f0;
            background: #1e2530;
            border: 1px solid rgba(255, 255, 255, 0.08);
            border-radius: 12px;
            box-shadow: 0 12px 32px rgba(0, 0, 0, 0.35), 0 2px 8px rgba(0, 0, 0, 0.2);
            padding: 14px 16px 12px;
            animation: counterform-fade-in 0.12s ease-out;
        }
        .label {
            display: flex;
            align-items: center;
            gap: 6px;
            font-size: 11px;
            font-weight: 600;
            letter-spacing: 0.03em;
            text-transform: uppercase;
            color: #8ea1c0;
            margin: 0 0 8px;
        }
        .dot {
            width: 6px;
            height: 6px;
            border-radius: 50%;
            background: #60a5fa;
            flex-shrink: 0;
        }
        .dot.loading {
            animation: counterform-pulse 1s ease-in-out infinite;
        }
        .text {
            margin: 0 0 12px;
            white-space: pre-wrap;
        }
        .text.loading {
            color: #8ea1c0;
            font-style: italic;
        }
        .guidance {
            all: unset;
            box-sizing: border-box;
            display: block;
            width: 100%;
            font-family: inherit;
            font-size: 12.5px;
            color: #e2e8f0;
            background: #171c24;
            border: 1px solid rgba(255, 255, 255, 0.1);
            border-radius: 7px;
            padding: 7px 10px;
            margin: 0 0 10px;
        }
        .guidance::placeholder { color: #6b7994; }
        .guidance:focus { border-color: #3b82f6; }
        .actions {
            display: flex;
            align-items: center;
            justify-content: space-between;
        }
        .actions-right {
            display: flex;
            gap: 8px;
        }
        button {
            all: unset;
            box-sizing: border-box;
            cursor: pointer;
            font-family: inherit;
            font-size: 12.5px;
            font-weight: 500;
            padding: 6px 12px;
            border-radius: 7px;
            transition: background-color 0.12s ease;
        }
        .use {
            background: #3b82f6;
            color: #fff;
        }
        .use:hover { background: #2563eb; }
        .dismiss, .regenerate {
            background: transparent;
            color: #9aa7bb;
        }
        .dismiss:hover, .regenerate:hover { background: rgba(255, 255, 255, 0.08); color: #d3dae6; }
        @keyframes counterform-fade-in {
            from { opacity: 0; transform: translateY(-4px); }
            to { opacity: 1; transform: translateY(0); }
        }
        @keyframes counterform-pulse {
            0%, 100% { opacity: 1; }
            50% { opacity: 0.3; }
        }
    </style>
`;

function renderLoadingCard(target) {
    const { shadow } = mountCard(target);

    shadow.innerHTML = CARD_STYLES + `
        <div class="card">
            <p class="label"><span class="dot loading"></span>Suggested answer</p>
            <p class="text loading">Thinking…</p>
        </div>
    `;
}

function renderMessageCard(target, message) {
    const { shadow } = mountCard(target);

    shadow.innerHTML = CARD_STYLES + `
        <div class="card"><p class="label"><span class="dot"></span>Counterform</p><p class="text"></p></div>
    `;
    shadow.querySelector(".text").textContent = message;
}

function renderAnswerCard(target, suggestion, onUse) {
    const { shadow } = mountCard(target);

    shadow.innerHTML = CARD_STYLES + `
        <div class="card">
            <p class="label"><span class="dot"></span>Suggested answer</p>
            <p class="text"></p>
            <input class="guidance" type="text" placeholder="Add guidance for a better draft (optional)">
            <div class="actions">
                <button class="regenerate" type="button">Regenerate</button>
                <div class="actions-right">
                    <button class="dismiss" type="button">Dismiss</button>
                    <button class="use" type="button">Use this</button>
                </div>
            </div>
        </div>
    `;

    shadow.querySelector(".text").textContent = suggestion;

    const guidanceInput = shadow.querySelector(".guidance");
    const regenerateButton = shadow.querySelector(".regenerate");
    const useButton = shadow.querySelector(".use");
    const dismissButton = shadow.querySelector(".dismiss");

    // mousedown + preventDefault on the buttons (not the guidance input -
    // that one needs real focus to be typeable) so clicking them doesn't
    // shift focus away first.
    for (const button of [regenerateButton, useButton, dismissButton]) {
        button.addEventListener("mousedown", (event) => event.preventDefault());
    }

    const runRegenerate = () => {
        const guidance = guidanceInput.value.trim();

        fetchAndRender(
            target,
            onUse,
            { previous: suggestion, guidance },
            { requireStillFocused: false }
        );
    };

    regenerateButton.addEventListener("click", runRegenerate);
    guidanceInput.addEventListener("keydown", (event) => {
        if (event.key === "Enter") {
            event.preventDefault();
            runRegenerate();
        }
    });

    useButton.addEventListener("click", () => {
        closeCard?.();
        onUse(suggestion);
    });

    dismissButton.addEventListener("click", () => closeCard?.());
}

// Built inside a Shadow DOM so the host page's own CSS (dark-mode
// overrides included) can't reach in and restyle our buttons/text -
// plain elements dropped into the page pick up whatever global
// `button`/`div` rules the site happens to have.
function mountCard(target) {
    closeCard?.();

    const host = document.createElement("div");

    host.id = HOST_ID;
    host.style.position = "absolute";
    host.style.zIndex = "2147483647";

    const width = 320;
    const margin = 12;
    const rect = target.getBoundingClientRect();
    const maxLeft = window.scrollX + document.documentElement.clientWidth - width - margin;
    const left = Math.min(
        Math.max(window.scrollX + rect.left, window.scrollX + margin),
        Math.max(maxLeft, window.scrollX + margin)
    );

    host.style.left = `${left}px`;
    host.style.top = `${window.scrollY + rect.bottom + 10}px`;

    document.body.appendChild(host);

    const shadow = host.attachShadow({ mode: "open" });

    closeCard = attachDismissListeners(host, target);

    return { host, shadow };
}

// Closes the card on any interaction genuinely outside it - a click
// elsewhere on the page, or focus leaving both the target field and the
// card's own controls. This has to be more than "close on target blur":
// the guidance input needs real focus to be typeable, so a simple
// blur-closes-it rule would tear the card down the instant you clicked
// into that box.
function attachDismissListeners(host, target) {
    function isInsideCard(node) {
        // A focusout's relatedTarget gets retargeted to the shadow HOST
        // itself (not the actual internal element) when the listener
        // observing it sits outside that shadow tree, as ours does here -
        // so checking only shadowRoot.contains() misses this case
        // entirely and closes the card the moment focus moves to
        // something inside it (e.g. the guidance input).
        return node === host || Boolean(host.shadowRoot?.contains(node));
    }

    function onDocumentMouseDown(event) {
        const path = event.composedPath();

        if (path.includes(host) || path.includes(target)) {
            return;
        }

        cleanup();
    }

    function onFocusOut(event) {
        const next = event.relatedTarget;

        if (next === target || isInsideCard(next)) {
            return;
        }

        cleanup();
    }

    function onKeyDown(event) {
        if (event.key === "Escape") {
            cleanup();
        }
    }

    function cleanup() {
        host.remove();
        document.removeEventListener("mousedown", onDocumentMouseDown, true);
        document.removeEventListener("keydown", onKeyDown, true);
        target.removeEventListener("focusout", onFocusOut);

        if (closeCard === cleanup) {
            closeCard = null;
        }
    }

    document.addEventListener("mousedown", onDocumentMouseDown, true);
    document.addEventListener("keydown", onKeyDown, true);
    target.addEventListener("focusout", onFocusOut);

    return cleanup;
}
