// Fills each tagged field with its prepared answer the first time it's focused.

let answers = {};

// The kinds this file knows how to fill so far.
const FILLED_KINDS = ["text", "spinbutton", "select", "file"];

// Called by background.js, in every frame, once the answers are ready.
function arm(newAnswers) {
    document.querySelectorAll("[data-counterform-id]").forEach((field) => outline(field, false));
    answers = newAnswers;

    for (const id in answers) {
        const field = document.querySelector(`[data-counterform-id="${id}"]`);

        // Only outline what will actually fill - anything else would promise
        // a fill that never comes.
        if (field && FILLED_KINDS.includes(kindOf(field))) {
            outline(field, true);
        }
    }
}

// Uses up a field's answer - it only fills the first time - and drops its outline.
function useAnswer(field) {
    delete answers[field.dataset.counterformId];
    outline(field, false);
}

// The dashed outline marking a field that will fill when clicked. Set as
// an inline style, which a site's security policy can't block the way it
// can block an injected <style> tag.
function outline(field, on) {
    if (on) {
        field.style.setProperty("outline", "2px dashed #60a5fa", "important");
        field.style.setProperty("outline-offset", "2px", "important");
    } else {
        field.style.removeProperty("outline");
        field.style.removeProperty("outline-offset");
    }
}

// focusin rather than click, so tabbing into a field fills it too.
document.addEventListener("focusin", (event) => {
    const field = event.target;
    const id = field.dataset?.counterformId;
    const kind = kindOf(field);

    if (!(id in answers) || !["text", "spinbutton", "select"].includes(kind)) {
        return;
    }

    // null marks an open-ended question: offer a draft instead of filling.
    if (answers[id] === null) {
        if (!field.value && kind !== "select") {
            suggest(field, (draft) => {
                useAnswer(field); // Before focusing, so this doesn't offer it again.
                field.focus();
                type(field, draft);
            });
        }

        return;
    }

    const answer = String(answers[id]);
    useAnswer(field); // Only the first time, so later edits are left alone.

    // Spinbuttons - like the Month/Day/Year segments of Workday's date
    // fields - handle key presses themselves and jump to the next segment,
    // so typing into them misfires. Setting the value directly works.
    const fill = kind === "text" ? type : setValue;

    // Let the site's own focus handlers run first, then fill.
    setTimeout(() => fill(field, answer));
});

// File uploads. Sites hide the real file input behind their own styled
// upload button, which opens the picker by calling .click() on that
// hidden input - so whatever the button looks like, the click lands
// here. Capture phase, so we see it before the site's own handlers.
document.addEventListener("click", (event) => {
    const input = event.target;
    const id = input.dataset?.counterformId;

    if (!(id in answers) || kindOf(input) !== "file") {
        return;
    }

    event.preventDefault(); // Keeps the OS file picker from opening.
    attach(input, answers[id]);
    useAnswer(input); // Only the first time, so the next click opens the picker as normal.
}, true);

// Puts the stored file into the input the same way drag-and-drop does -
// the one way a script is allowed to set a file input's files.
async function attach(input, name) {
    const { files } = await chrome.storage.local.get("files");
    const { filename, type, base64 } = files[name];
    const transfer = new DataTransfer();

    transfer.items.add(new File([Uint8Array.fromBase64(base64)], filename, { type }));
    input.files = transfer.files;
    input.dispatchEvent(new Event("input", { bubbles: true }));
    input.dispatchEvent(new Event("change", { bubbles: true }));
}

// Why execCommand("insertText") instead of just setting the value:
// search-as-you-type fields (location pickers and the like) only react to
// a real text insertion. Setting .value changes what's shown, but the site
// never hears that anything was typed - so it never searches, and wipes
// the text on blur. insertText goes through the browser's own editing
// path, the same one typing and pasting use, so the site gets a genuine
// "insertText" input event.
//
// The whole answer goes in at once, like a paste, so it's instant - the
// user never waits on character-by-character typing. The keydown/keyup
// around it are for sites that listen for key presses rather than input.
function type(field, text) {
    const key = text.at(-1);

    field.select(); // Replaces whatever was there.
    field.dispatchEvent(new KeyboardEvent("keydown", { key, bubbles: true }));

    // Fields that can't take typed text, like date pickers, refuse this.
    if (!document.execCommand("insertText", false, text)) {
        setValue(field, text);
    }

    field.dispatchEvent(new KeyboardEvent("keyup", { key, bubbles: true }));
}

// Sets the value through the native setter, because React overrides the
// "value" property on its inputs and would otherwise miss the change.
function setValue(field, value) {
    const { set } = Object.getOwnPropertyDescriptor(Object.getPrototypeOf(field), "value");

    set.call(field, value);
    field.dispatchEvent(new Event("input", { bubbles: true }));
    field.dispatchEvent(new Event("change", { bubbles: true }));
}
