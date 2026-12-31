// ===================== AGENDA (Brain page): alarms and calendars =====================
// Every change is saved straight away; the assistant picks it up by itself.
window.AgendaPanel = (() => {
    const DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
    const escapeHtml = (value) => String(value ?? "")
        .replaceAll("&", "&amp;").replaceAll('"', "&quot;")
        .replaceAll("<", "&lt;").replaceAll(">", "&gt;");
    const byId = (id) => document.getElementById(id);

    let state = {entries: [], feeds: [], personas: [], today: ""};
    let editing = null;
    let loads = 0;
    let loadedAt = 0; // performance.now() of the data shown
    let ticker = null;
    const COUNTDOWN = 3600; // count down in the last hour
    const RECHECK = 10000;

    const send = (url, method, body = {}) => window.requestJson(`/agenda${url}`, {
        method,
        headers: {"Content-Type": "application/json"},
        body: JSON.stringify(body),
        error: "That did not work. Try again.",
    });

    // ----- text -----

    // "2026-05-01T07:00" is the device's own time: no time zone conversion.
    function dayText(iso, today) {
        const day = new Date(`${iso.slice(0, 10)}T12:00`);
        const days = Math.round((day - new Date(`${today}T12:00`)) / 86400000);
        if (days === 0) return "today";
        if (days === 1) return "tomorrow";
        const year = iso.slice(0, 4) === today.slice(0, 4) ? {} : {year: "numeric"};
        return day.toLocaleDateString("en-GB", {weekday: "short", day: "numeric", month: "short", ...year});
    }

    function repeatText(days) {
        const key = days.join("");
        if (key === "0123456") return "Every day";
        if (key === "01234") return "Weekdays";
        if (key === "56") return "Weekends";
        return days.map((day) => DAYS[day]).join(", ");
    }

    function everyText({repeat, days, date}) {
        if (repeat === "weekly") return repeatText(days);
        if (repeat === "biweekly") return `Every 2 weeks on ${days.map((day) => DAYS[day]).join(", ")}`;
        if (repeat === "none") return "Once";
        const first = new Date(`${date}T12:00`);
        return repeat === "monthly"
            ? `Every month on day ${first.getDate()}`
            : `Every year on ${first.toLocaleDateString("en-GB", {day: "numeric", month: "long"})}`;
    }

    function whenText(entry, today) {
        const parts = [everyText(entry)];
        if (entry.next) {
            parts.push(`next ${dayText(entry.next, today)} at ${entry.next.slice(11)}`);
        } else if (entry.enabled) {
            parts.push("now"); // it rings, or waits until the audio is free
        } else if (entry.last_result === "missed") {
            parts.push("missed");
        } else if (entry.last_result === "unanswered") {
            parts.push("nobody answered");
        } else if (entry.last_result) {
            parts.push("done");
        } else {
            parts.push("off");
        }
        return parts.join(" · ");
    }

    function leftText(seconds) {
        const left = Math.max(0, Math.ceil(seconds));
        const parts = [Math.floor(left / 3600), Math.floor(left / 60) % 60, left % 60];
        if (!parts[0]) parts.shift();
        return `in ${parts.map((part, index) => (index ? String(part).padStart(2, "0") : part)).join(":")}`;
    }

    // Hidden for screen readers, which would read it out every second.
    function countdownHtml({seconds_left: left}) {
        if (left == null || left > COUNTDOWN) return "";
        return `<span aria-hidden="true"> · <span class="text-emerald-400 tabular-nums" data-left="${Number(left)}">${leftText(left)}</span></span>`;
    }

    // ----- rows (Design System 3.1, list row) -----

    const iconButton = (action, hue, icon, label, disabled = false) => `
        <button type="button" data-action="${action}" class="secondary-action secondary-action--hover--${hue} button-icon shrink-0"
                title="${escapeHtml(label)}" aria-label="${escapeHtml(label)}" ${disabled ? "disabled" : ""}>
            <span class="material-icons" aria-hidden="true">${icon}</span>
        </button>`;

    const toggle = (checked, label) => `
        <label class="wf-toggle shrink-0" title="${escapeHtml(label)}">
            <input type="checkbox" data-action="toggle" aria-label="${escapeHtml(label)}" ${checked ? "checked" : ""}>
            <span class="wf-toggle-track"><span class="wf-toggle-thumb"></span></span>
        </label>`;

    const row = (id, main, actions) => `
        <div class="p-3 bg-zinc-800/50 rounded-lg border border-zinc-700 flex flex-wrap items-center gap-3" data-id="${escapeHtml(id)}">
            <div class="flex-1 min-w-48">${main}</div>
            <div class="flex items-center gap-2 ml-auto">${actions}</div>
        </div>`;

    const empty = (text) => `
        <p class="p-4 text-sm text-zinc-400 text-center rounded-lg border border-dashed border-zinc-700 bg-zinc-900/30">${escapeHtml(text)}</p>`;

    function entryHtml(entry, today) {
        const name = entry.label || (entry.kind === "alarm" ? "Alarm" : "Reminder");
        const main = `
            <div class="flex items-baseline gap-2 min-w-0">
                <span class="text-xl ${entry.enabled ? "text-white" : "text-zinc-500"}">${escapeHtml(entry.time)}</span>
                <span class="text-sm text-zinc-200 truncate">${escapeHtml(name)}</span>
            </div>
            <div class="text-xs text-zinc-400">${escapeHtml(whenText(entry, today))}${countdownHtml(entry)}</div>
            ${entry.prompt ? `<div class="text-xs text-zinc-300 mt-1 break-words">${escapeHtml(entry.prompt)}</div>` : ""}`;
        return row(entry.id, main, [
            iconButton("test", "emerald", "play_arrow", `Try ${name} now`, !entry.enabled),
            iconButton("edit", "amber", "edit", `Edit ${name}`),
            iconButton("delete", "rose", "delete", `Delete ${name}`),
            toggle(entry.enabled, `${name} on`),
        ].join(""));
    }

    function feedHtml(feed) {
        const updated = feed.updated
            ? `updated ${new Date(feed.updated * 1000).toLocaleString("en-GB", {dateStyle: "medium", timeStyle: "short"})}`
            : "not read yet";
        const main = `
            <div class="flex items-center gap-2 text-sm text-zinc-200">
                <span class="calendar-dot calendar-colour--${Number(feed.colour) || 0} ${feed.enabled ? "" : "opacity-40"}" aria-hidden="true"></span>
                <span class="min-w-0 break-words">${escapeHtml(feed.name)}</span>
            </div>
            <div class="text-xs text-zinc-400 break-words">${escapeHtml(feed.host)} · ${escapeHtml(updated)}${feed.writable ? "" : " · read only"}</div>
            ${feed.target && feed.enabled ? '<div class="text-xs text-emerald-400 mt-1">New events go here by default</div>' : ""}
            ${feed.error ? `<div class="text-xs text-rose-400 mt-1">${escapeHtml(feed.error)}</div>` : ""}`;
        const write = feed.target ? `Stop using ${feed.name} for new events` : `Use ${feed.name} for new events by default`;
        return row(feed.id, main, [
            feed.writable ? iconButton("target", "emerald", "edit_calendar", write, !feed.enabled)
                .replace('class="', `aria-pressed="${Boolean(feed.target)}" class="${feed.target ? "secondary-action--active " : ""}`) : "",
            iconButton("delete", "rose", "link_off", `Unlink ${feed.name}`),
            toggle(feed.enabled, `Use ${feed.name}`),
        ].join(""));
    }

    function render() {
        const list = byId("agenda-list");
        if (list) {
            list.innerHTML = state.entries.length
                ? state.entries.map((entry) => entryHtml(entry, state.today)).join("")
                : empty("No alarms or reminders yet.");
        }
        const calendars = byId("calendar-list");
        if (calendars) {
            calendars.innerHTML = state.feeds.length
                ? state.feeds.map(feedHtml).join("") : empty("No linked calendars yet. Link iCloud, Google, Outlook or another calendar.");
        }
        const failing = state.feeds.filter((feed) => feed.enabled && feed.error).length;
        const links = byId("calendar-links-open");
        if (links) {
            links.classList.toggle("text-amber-400", failing > 0);
            links.title = failing ? `Linked calendars: ${failing} could not be read` : "Linked calendars";
            links.setAttribute("aria-label", links.title);
        }
        const active = state.feeds.some((feed) => feed.enabled);
        const refresh = byId("calendar-refresh");
        if (refresh && !refresh.dataset.busy) refresh.disabled = !active;
    }

    async function load(quiet = false) {
        const turn = ++loads;
        try {
            const data = await window.requestJson("/agenda/data", {error: "The agenda could not be loaded."});
            if (turn !== loads) return; // a newer answer is on its way
            state = data;
            loadedAt = performance.now();
            render();
            await window.CalendarView?.show(state);
        } catch (error) {
            if (turn === loads && !quiet) notify(error.message, "error", 4000);
        }
    }

    // The notice bar lies behind the dialog of linked calendars.
    function notify(message, type, duration) {
        if (!byId("calendar-links")?.open) {
            window.showNotification(message, type, duration);
            return;
        }
        const status = byId("calendar-status");
        status.textContent = message;
        status.classList.toggle("text-rose-400", type === "error");
        status.classList.toggle("text-emerald-400", type !== "error");
    }

    // Counts down, and shows what became of an alarm once it went off.
    function tick() {
        const list = byId("agenda-list");
        if (!list) { // another page
            clearInterval(ticker);
            return;
        }
        if (document.hidden) return;
        const passed = performance.now() - loadedAt;
        list.querySelectorAll("[data-left]").forEach((span) => {
            span.textContent = leftText(Number(span.dataset.left) - passed / 1000);
        });
        // Just after the moment itself, and then until it has been dealt with.
        const over = state.entries.some((entry) => entry.next && passed / 1000 > entry.seconds_left + 2);
        const ringing = state.entries.some((entry) => entry.enabled && !entry.next);
        if ((over || (ringing && passed > RECHECK)) && !document.querySelector("dialog[open]")) {
            loadedAt = performance.now(); // not again before the answer
            load(true);
        }
    }

    // Runs a change with its button disabled; the page then shows the result.
    async function change(control, action, done) {
        if (control) control.disabled = true;
        try {
            const result = await action();
            const message = typeof done === "function" ? done(result) : done;
            if (message) notify(message, "success");
            await load();
            return true;
        } catch (error) {
            notify(error.message, "error", 5000);
            await load(); // puts a toggle back to what is saved
            return false;
        } finally {
            if (control) control.disabled = false;
        }
    }

    // ----- forms -----

    function showError(message) {
        byId("agenda-error").textContent = message;
        byId("agenda-error").classList.toggle("hidden", !message);
    }

    const chosenDays = () => [...document.querySelectorAll("#agenda-days [aria-pressed='true']")]
        .map((button) => Number(button.dataset.day));

    function setDay(button, on) {
        button.setAttribute("aria-pressed", String(on));
        button.classList.toggle("secondary-action--active", on);
    }

    function showRepeat() {
        const repeat = byId("agenda-repeat").value;
        byId("agenda-days-field").classList.toggle("hidden", !["weekly", "biweekly"].includes(repeat));
        // Every week is the same: no first day to choose.
        byId("agenda-date-field").classList.toggle("hidden", repeat === "weekly");
        byId("agenda-date-label").textContent = repeat === "none" ? "Date" : "First day";
    }

    function openEntry(entry = null) {
        editing = entry?.id ?? null;
        byId("agenda-kind").value = entry?.kind || "alarm";
        const time = entry?.time || "07:00";
        byId("agenda-time").step = time.length > 5 ? 1 : 60; // shows the seconds
        byId("agenda-time").value = time;
        const repeats = Boolean(entry) && entry.repeat !== "none";
        byId("agenda-repeat").value = entry?.repeat || "none";
        // The date of a one-time alarm that is over is of no use any more.
        byId("agenda-date").value = entry?.enabled || repeats ? entry.date || "" : "";
        byId("agenda-prompt").value = entry?.prompt || "";
        byId("agenda-label").value = entry?.label || "";
        const persona = byId("agenda-persona");
        persona.innerHTML = [{name: "", title: "Current persona"}, ...state.personas]
            .map((item) => `<option value="${escapeHtml(item.name)}">${escapeHtml(item.title)}</option>`).join("");
        persona.value = entry?.persona || "";
        // Removed since: it would speak as the current persona.
        if (persona.selectedIndex < 0) persona.value = "";
        document.querySelectorAll("#agenda-days [data-day]").forEach((button) => {
            setDay(button, Boolean(entry?.days.includes(Number(button.dataset.day))));
        });
        showRepeat();
        const kind = entry?.kind === "reminder" ? "reminder" : "alarm";
        byId("agenda-editor-title").textContent = entry ? `Edit ${kind}` : "New alarm or reminder";
        showError("");
        byId("agenda-editor").showModal();
        byId("agenda-time").focus();
    }

    async function saveEntry(event) {
        event.preventDefault();
        const repeat = byId("agenda-repeat").value;
        const fields = {
            kind: byId("agenda-kind").value,
            time: byId("agenda-time").value,
            repeat,
            date: repeat === "weekly" ? null : byId("agenda-date").value || null,
            days: ["weekly", "biweekly"].includes(repeat) ? chosenDays() : [],
            prompt: byId("agenda-prompt").value,
            label: byId("agenda-label").value,
            persona: byId("agenda-persona").value,
            enabled: true,
        };
        const button = byId("agenda-save");
        button.disabled = true;
        showError("");
        try {
            await (editing ? send(`/entries/${editing}`, "PATCH", fields) : send("/entries", "POST", fields));
            byId("agenda-editor").close();
            window.showNotification("Saved", "success");
            await load();
        } catch (error) {
            showError(error.message);
        } finally {
            button.disabled = false;
        }
    }

    // ----- events -----

    function onEntry(event, type) {
        const control = event.target.closest("[data-action]");
        const entry = state.entries.find((item) => item.id === control?.closest("[data-id]")?.dataset.id);
        if (!entry) return;
        const action = control.dataset.action;
        const url = `/entries/${entry.id}`;
        if (type === "change") {
            if (action === "toggle") change(control, () => send(url, "PATCH", {enabled: control.checked}));
        } else if (action === "edit") {
            openEntry(entry);
        } else if (action === "test") {
            change(control, () => send(`${url}/test`, "POST"), "It goes off in a moment");
        } else if (action === "delete" && window.confirm(`Delete ${entry.label || entry.kind} (${entry.time})?`)) {
            change(control, () => send(url, "DELETE"), "Deleted");
        }
    }

    function onFeed(event, type) {
        const control = event.target.closest("[data-action]");
        const feed = state.feeds.find((item) => item.id === control?.closest("[data-id]")?.dataset.id);
        if (!feed) return;
        const action = control.dataset.action;
        const url = `/feeds/${feed.id}`;
        if (type === "change") {
            if (action === "toggle") change(control, () => send(url, "PATCH", {enabled: control.checked}));
        } else if (action === "target") {
            change(control, () => send(url, "PATCH", {target: !feed.target}), feed.target
                ? "New events stay on this device by default" : `New events go to ${feed.name} by default`);
        } else if (action === "delete" && window.confirm(
            `Unlink ${feed.name}? The calendar itself and its events are kept. Reminders you set here for its events are lost.`,
        )) {
            change(control, () => send(url, "DELETE"), "Calendar unlinked");
        }
    }

    async function refreshFeeds() {
        const button = byId("calendar-refresh");
        button.dataset.busy = "true";
        await change(button, () => send("/feeds/refresh", "POST"), (result) => (
            result.failed.length ? "" : "Calendars refreshed"
        ));
        delete button.dataset.busy;
        render();
    }

    function bindUI() {
        const root = byId("agenda-alarms");
        if (!root) return;
        if (root.dataset.bound !== "true") {
            root.dataset.bound = "true";
            byId("agenda-new").addEventListener("click", () => openEntry());
            // No closing by a click outside: that would throw the text away.
            byId("agenda-editor").querySelectorAll("[data-close]").forEach((button) => {
                button.addEventListener("click", () => byId("agenda-editor").close());
            });
            byId("agenda-form").addEventListener("submit", saveEntry);
            byId("agenda-repeat").addEventListener("change", showRepeat);
            byId("agenda-days").addEventListener("click", (event) => {
                const button = event.target.closest("[data-day]");
                if (button) setDay(button, button.getAttribute("aria-pressed") !== "true");
            });
            window.CalendarLink.bind({getState: () => state, reload: load, notify});
            byId("calendar-refresh").addEventListener("click", refreshFeeds);
            for (const type of ["click", "change"]) {
                byId("agenda-list").addEventListener(type, (event) => onEntry(event, type));
                byId("calendar-list").addEventListener(type, (event) => onFeed(event, type));
            }
        }
        clearInterval(ticker);
        ticker = setInterval(tick, 1000);
        return load();
    }

    // From the calendar: the same form as in the list.
    function edit(id) {
        const entry = state.entries.find((item) => item.id === id);
        if (entry) openEntry(entry);
    }

    return {bindUI, edit, whenText, entryHtml, feedHtml};
})();
