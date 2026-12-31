// ===================== LINK A CALENDAR (Brain page) =====================
// The dialog of linked calendars; its list is drawn by agenda.js. Linking has
// three steps: the service and its details, signing in (Google and Microsoft
// only), and which calendars to show. The server keeps the sign-in details.
window.CalendarLink = (() => {
    const byId = (id) => document.getElementById(id);
    const escapeHtml = (value) => String(value ?? "")
        .replaceAll("&", "&amp;").replaceAll('"', "&quot;")
        .replaceAll("<", "&lt;").replaceAll(">", "&gt;");

    // The fields of step 1 per service; "client" ones only without a built-in app.
    const FIELDS = {
        ics: ["name", "url"],
        icloud: ["username", "password"],
        caldav: ["server", "username", "password"],
        google: ["client-id", "client-secret"],
        microsoft: ["client-id"],
        homeassistant: [],
    };
    const ALL = [...new Set(Object.values(FIELDS).flat())];

    let context = null;
    let link = null; // the server's id of what is being linked
    let step = "service";
    let turn = 0; // a later step or closing stops earlier waiting

    const send = (url, body = {}) => window.requestJson(`/agenda${url}`, {
        method: "POST",
        headers: {"Content-Type": "application/json"},
        body: JSON.stringify(body),
        error: "That did not work. Try again.",
    });

    const service = () => byId("calendar-service").value;

    function neededFields(name, services = {}) {
        const own = name in services && name !== "homeassistant" && services[name];
        return own ? [] : FIELDS[name];
    }

    function showService() {
        const needed = neededFields(service(), context.getState().services);
        for (const name of ALL) {
            const input = byId(`calendar-${name}`);
            const shown = needed.includes(name);
            input.closest("[data-field]").classList.toggle("hidden", !shown);
            input.required = shown;
        }
        document.querySelectorAll("#calendar-form [data-help]").forEach((help) => {
            const [name, condition] = help.dataset.help.split(":");
            const app = condition !== "app" || needed.includes("client-id");
            help.classList.toggle("hidden", name !== service() || !app);
        });
        byId("calendar-save-label").textContent = service() === "ics" ? "Add calendar" : "Continue";
    }

    function show(next) {
        step = next;
        document.querySelectorAll("#calendar-form [data-step]").forEach((part) => {
            part.classList.toggle("hidden", part.dataset.step !== next);
        });
        byId("calendar-answer").required = next === "google";
        byId("calendar-save").classList.toggle("hidden", next === "microsoft");
        if (next === "service") showService();
        else byId("calendar-save-label").textContent = next === "choose" ? "Add calendars" : "Continue";
    }

    function open() {
        const available = Boolean(context.getState().services?.homeassistant);
        const option = byId("calendar-service").querySelector("[value='homeassistant']");
        option.disabled = !available;
        option.textContent = available ? "Home Assistant" : "Home Assistant (connect it in Settings first)";
        context.notify("", "success");
        byId("calendar-form").classList.remove("hidden");
        byId("calendar-overview").classList.add("hidden");
        show("service");
        byId("calendar-service").focus();
    }

    function close() {
        turn += 1;
        link = null;
        byId("calendar-form").reset(); // links and passwords are private: do not leave them here
        byId("calendar-choices").innerHTML = "";
        byId("calendar-form").classList.add("hidden");
        byId("calendar-overview").classList.remove("hidden");
        showError("");
    }

    function showError(message) {
        byId("calendar-error").textContent = message;
        byId("calendar-error").classList.toggle("hidden", !message);
    }

    // ----- step 3 -----

    function choicesHtml(calendars) {
        return calendars.map((calendar, index) => `
            <label class="flex items-center gap-3 text-sm text-zinc-200">
                <input type="checkbox" data-calendar-choice="${index}" class="accent-emerald-500 h-4 w-4 shrink-0" checked>
                <span class="min-w-0 break-words">${escapeHtml(calendar.name)}${calendar.writable ? "" : ' <span class="text-xs text-zinc-400">read only</span>'}</span>
            </label>`).join("");
    }

    const chosen = () => [...document.querySelectorAll("#calendar-choices [data-calendar-choice]")]
        .filter((box) => box.checked).map((box) => Number(box.dataset.calendarChoice));

    function choose(calendars) {
        byId("calendar-choices").innerHTML = choicesHtml(calendars);
        const target = context.getState().feeds.find((feed) => feed.target);
        const writable = calendars.map((calendar, index) => ({...calendar, index})).filter((calendar) => calendar.writable);
        const write = byId("calendar-write");
        write.innerHTML = [
            {value: "", name: target ? `Leave it as it is (${target.name})` : "This device"},
            ...writable.map(({index, name}) => ({value: index, name})),
        ].map(({value, name}) => `<option value="${value}">${escapeHtml(name)}</option>`).join("");
        // Linking a calendar that can be written in is mostly done for new events.
        if (!target && writable.length) write.value = String(writable[0].index);
        show("choose");
    }

    // ----- step 2 -----

    // Microsoft: ask until the user has typed the code there.
    async function waitForCode(seconds) {
        const mine = ++turn;
        while (true) {
            await new Promise((resolve) => setTimeout(resolve, seconds * 1000));
            if (mine !== turn || !byId("calendar-form")) return;
            try {
                const result = await send(`/links/${link}/finish`);
                if (mine !== turn) return;
                if (!result.waiting) {
                    choose(result.calendars);
                    return;
                }
            } catch (error) {
                if (mine !== turn) return;
                show("service");
                showError(error.message);
                return;
            }
        }
    }

    async function begin() {
        const fields = {service: service()};
        for (const name of neededFields(service(), context.getState().services)) {
            fields[name.replace("-", "_")] = byId(`calendar-${name}`).value;
        }
        if (service() === "ics") {
            await send("/feeds", fields);
            return finished("Calendar added");
        }
        const result = await send("/links", fields);
        link = result.link;
        if (result.calendars) return choose(result.calendars);
        for (const anchor of document.querySelectorAll("#calendar-form [data-sign-in]")) anchor.href = result.url;
        if (service() === "google") return show("google");
        byId("calendar-code").textContent = result.code;
        show("microsoft");
        waitForCode(result.interval);
    }

    async function finished(message) {
        close();
        context.notify(message, "success");
        await context.reload();
    }

    async function submit(event) {
        event.preventDefault();
        const button = byId("calendar-save");
        button.disabled = true;
        showError("");
        try {
            if (step === "service") {
                await begin();
            } else if (step === "google") {
                choose((await send(`/links/${link}/finish`, {answer: byId("calendar-answer").value})).calendars);
            } else if (step === "choose") {
                const write = byId("calendar-write").value;
                await send(`/links/${link}/calendars`, {calendars: chosen(), write: write === "" ? null : Number(write)});
                await finished("Calendars added");
            }
        } catch (error) {
            showError(error.message);
        } finally {
            button.disabled = false;
        }
    }

    function bind(options) {
        context = options;
        const dialog = byId("calendar-links");
        byId("calendar-links-open").addEventListener("click", () => {
            byId("calendar-status").textContent = "";
            dialog.showModal();
        });
        byId("calendar-links-close").addEventListener("click", () => dialog.close());
        dialog.addEventListener("click", (event) => {
            // Not while linking: that would throw away what was typed.
            if (event.target === dialog && byId("calendar-form").classList.contains("hidden")) dialog.close();
        });
        dialog.addEventListener("close", close);
        byId("calendar-new").addEventListener("click", open);
        byId("calendar-cancel").addEventListener("click", close);
        byId("calendar-form").addEventListener("submit", submit);
        byId("calendar-service").addEventListener("change", () => {
            showError("");
            showService();
        });
    }

    return {bind, neededFields, choicesHtml};
})();
