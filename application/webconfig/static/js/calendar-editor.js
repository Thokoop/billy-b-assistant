// ===================== CALENDAR EDITOR (Brain page): own events =====================
// Errors are shown inside the dialog: the notice bar lies behind it.
window.CalendarEditor = (() => {
    const byId = (id) => document.getElementById(id);
    const field = (name) => byId(`event-${name}`);
    const FIELDS = ["title", "location", "date", "time", "end-date", "end-time", "repeat", "until"];

    let editing = null;
    let reminders = null;
    let length = 0; // minutes between start and end, kept when the start moves

    const parse = (day, time) => new Date(`${day}T${time || "00:00"}Z`).getTime() / 60000;
    const text = (minutes) => new Date(minutes * 60000).toISOString().slice(0, 16);

    function measure() {
        const allDay = field("all-day").checked;
        const start = parse(field("date").value, allDay ? "" : field("time").value);
        const end = parse(field("end-date").value, allDay ? "" : field("end-time").value);
        return end - start;
    }

    // The end moves along with the start, as calendar apps do.
    function startChanged() {
        const start = parse(field("date").value, field("all-day").checked ? "" : field("time").value);
        if (Number.isNaN(start)) return; // half typed
        const [day, time] = text(start + Math.max(0, length)).split("T");
        field("end-date").value = day;
        if (!field("all-day").checked) field("end-time").value = time;
    }

    function endChanged() {
        const measured = measure();
        if (!Number.isNaN(measured)) length = measured;
    }

    function showFields() {
        const allDay = field("all-day").checked;
        for (const name of ["time", "end-time"]) {
            field(name).classList.toggle("hidden", allDay);
            field(name).required = !allDay;
        }
        const repeats = !["none", "custom"].includes(field("repeat").value);
        byId("event-until-field").classList.toggle("hidden", !repeats);
        if (!repeats) field("until").value = "";
    }

    function allDayChanged() {
        if (!field("all-day").checked && !field("time").value) {
            field("time").value = "09:00";
            field("end-time").value = "10:00";
        }
        reminders.setAllDay(field("all-day").checked);
        showFields();
        endChanged();
    }

    function showError(message) {
        byId("event-error").textContent = message;
        byId("event-error").classList.toggle("hidden", !message);
    }

    // own: the stored event to change; otherwise a new one on this day and time.
    // calendars: the linked ones a new event can go to.
    function open({own = null, day = "", time = "", calendars = [], remind = []}) {
        bind();
        editing = own?.id ?? null;
        const values = own || {
            title: "", location: "", date: day, time, repeat: "none", until: "",
            end_date: text(parse(day, time) + 60).slice(0, 10),
            end_time: text(parse(day, time) + 60).slice(11),
        };
        for (const name of FIELDS) field(name).value = values[name.replace("-", "_")] || "";
        field("all-day").checked = Boolean(own && !own.time);
        byId("calendar-editor-title").textContent = own ? "Edit event" : "New event";
        byId("event-series").classList.toggle("hidden", !own || own.repeat === "none");
        // Repeating in a way this list does not have: only to keep it.
        byId("event-repeat-custom").hidden = byId("event-repeat-custom").disabled = own?.repeat !== "custom";
        field("repeat").value = values.repeat;
        byId("event-calendar-field").classList.toggle("hidden", Boolean(own) || !calendars.length);
        field("calendar").replaceChildren(
            new Option("This device", ""),
            ...calendars.map(({id, name, target}) => new Option(name, id, target, target)),
        );
        byId("event-calendar-name").textContent = own?.calendar ? `In the calendar ${own.calendar}.` : "";
        reminders = window.EventReminders.mount(byId("event-remind"), {minutes: remind, allDay: field("all-day").checked});
        showError("");
        showFields();
        endChanged();
        byId("calendar-editor").showModal();
        field("title").focus();
    }

    async function save(event) {
        event.preventDefault();
        const button = byId("event-save");
        const allDay = field("all-day").checked;
        button.disabled = true;
        showError("");
        try {
            const saved = await window.requestJson(`/agenda/events${editing ? `/${editing}` : ""}`, {
                method: editing ? "PATCH" : "POST",
                headers: {"Content-Type": "application/json"},
                body: JSON.stringify({
                    title: field("title").value,
                    location: field("location").value,
                    date: field("date").value,
                    time: allDay ? null : field("time").value,
                    end_date: field("end-date").value,
                    end_time: allDay ? null : field("end-time").value,
                    repeat: field("repeat").value,
                    until: field("until").value || null,
                    remind: reminders.value(),
                    ...(editing ? {} : {calendar: field("calendar").value}),
                }),
                error: "The event could not be saved. Try again.",
            });
            byId("calendar-editor").close();
            if (saved.reminded === false) {
                window.showNotification("Saved without the reminder. Open the event to set it.", "warning", 6000);
            } else {
                window.showNotification("Saved", "success");
            }
            // A repeating event may have started years ago: stay on this page.
            const stay = editing && field("repeat").value !== "none";
            await window.CalendarView.reload(stay ? "" : field("date").value);
        } catch (error) {
            showError(error.message);
        } finally {
            button.disabled = false;
        }
    }

    function bind() {
        const dialog = byId("calendar-editor");
        if (dialog.dataset.bound === "true") return;
        dialog.dataset.bound = "true";
        byId("calendar-editor-form").addEventListener("submit", save);
        field("date").addEventListener("change", startChanged);
        field("time").addEventListener("change", startChanged);
        field("end-date").addEventListener("change", endChanged);
        field("end-time").addEventListener("change", endChanged);
        field("all-day").addEventListener("change", allDayChanged);
        field("repeat").addEventListener("change", showFields);
        // No closing by a click outside: that would throw the text away.
        dialog.querySelectorAll("[data-close]").forEach((button) => {
            button.addEventListener("click", () => dialog.close());
        });
    }

    return {open};
})();
