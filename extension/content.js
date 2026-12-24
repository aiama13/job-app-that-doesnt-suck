// Content script: runs inside each matching page, with access to its DOM.


/*
==================================================
Scan stuff
==================================================
*/
    
const FIELDS = "input, select, textarea, [role=combobox], [role=radio], [role=checkbox], [role=switch]";

const SKIPPED_INPUT_TYPES = ["hidden", "password", "submit", "button", "image", "reset"];

// First match wins; anything else is "text".
const KINDS = {
    file: "[type=file]",
    select: "select",
    combobox: "[role=combobox]",
    checkbox: "[type=checkbox], [role=checkbox], [role=switch]",
    radio: "[type=radio], [role=radio]",
    spinbutton: "[role=spinbutton]",
};

// Tags every fillable field with a data-counterform-id and describes it.
// Called by background.js, in every frame, when Start is pressed.
function scan() {
    return [...document.querySelectorAll(FIELDS)].filter(isFillable).map(describe);
}

function isFillable(element) {
    if (element.disabled || element.ariaDisabled === "true" || SKIPPED_INPUT_TYPES.includes(element.type)) {
        return false;
    }

    // Sites hide the real file input behind a styled upload button.
    return element.type === "file" || element.checkVisibility();
}

// This function creates the description so the AI can decide what to fill it in with
function describe(element) {
    element.dataset.counterformId ??= crypto.randomUUID().slice(0, 8);

    const kind = kindOf(element);

    // All the different describers, or null
    return {
        id: element.dataset.counterformId,
        kind,
        label: labelOf(element),
        name: element.name || null,
        placeholder: element.placeholder || null,
        required: element.required || element.ariaRequired === "true",
        value: element.value || null,
        checked: kind === "checkbox" || kind === "radio" ? element.checked ?? element.ariaChecked === "true" : null,
        options: element.options ? [...element.options].map(({ value, text }) => ({ value, text })) : null,
    };
}

function kindOf(element) {
    return Object.keys(KINDS).find((kind) => element.matches(KINDS[kind])) ?? "text";
}

// Same precedence browsers use to name a field for screen readers, plus
// nearby text for sites that don't use real labels.
function labelOf(element) {
    const textOf = (nodes) => [...(nodes ?? [])].map((node) => node.textContent.trim()).join(" ");

    return (
        textOf(element.ariaLabelledByElements) ||
        element.ariaLabel ||
        textOf(element.labels) ||
        nearbyTextOf(element) ||
        element.placeholder ||
        element.name ||
        null
    );
}

// Many sites (Lever, for one) put the question in a plain <div> beside the
// field instead of a <label>. Walk up to the nearest ancestor with any
// text - that's the question - unless it's too long to be a label, which
// means we've reached a whole section instead.
function nearbyTextOf(element) {
    for (let node = element.parentElement; node; node = node.parentElement) {
        const text = node.innerText.trim();

        if (text) {
            return text.length <= 200 ? text : null;
        }
    }

    return null;
}

/*
==================================================
End Scan stuff
==================================================
*/