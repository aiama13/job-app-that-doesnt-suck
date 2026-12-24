// Popup: the window that opens from the toolbar icon. Lives only while open.

const startButton = document.getElementById("start");
const statusEl = document.getElementById("status");
const fileList = document.getElementById("files");
const addFileForm = document.getElementById("add-file");

startButton.addEventListener("click", async () => {
    statusEl.textContent = "Preparing answers…";

    const { fields, answers, error } = await chrome.runtime.sendMessage({ type: "start" });

    statusEl.textContent = error ?? `Answered ${Object.keys(answers).length} of ${fields.length} fields`;
});


/*
==================================================
Files
Stored as { [name]: { filename, type, base64 } }, so the AI can pick one
by name and clickToFill.js can look it up the same way.
==================================================
*/

async function getFiles() {
    const { files } = await chrome.storage.local.get("files");

    return files ?? {};
}

async function renderFiles() {
    const files = await getFiles();

    fileList.replaceChildren(...Object.entries(files).map(([name, file]) => fileRow(name, file)));
}

function fileRow(name, file) {
    const row = document.createElement("li");

    row.innerHTML = `<span><strong></strong><small></small></span><button class="remove">Remove</button>`;
    row.querySelector("strong").textContent = name;
    row.querySelector("small").textContent = file.filename;

    row.querySelector("button").addEventListener("click", async () => {
        const files = await getFiles();

        delete files[name];
        await chrome.storage.local.set({ files });
        renderFiles();
    });

    return row;
}

addFileForm.addEventListener("submit", async (event) => {
    event.preventDefault();

    const name = addFileForm.elements.name.value.trim();
    const [file] = addFileForm.elements.file.files;
    const files = await getFiles();

    files[name] = {
        filename: file.name,
        type: file.type,
        base64: new Uint8Array(await file.arrayBuffer()).toBase64(),
    };

    await chrome.storage.local.set({ files });
    addFileForm.reset();
    renderFiles();
});

renderFiles();
