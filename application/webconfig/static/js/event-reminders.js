// ===================== REMINDERS OF AN EVENT (Brain page) =====================
// A row of chosen reminders with a list to add one. Used while editing an event
// and for any event that is opened, also in a calendar that can only be read.
// A reminder is a number of minutes before the start. An event for the whole day
// counts from nine in the morning, so a later time that day is a negative number.
window.EventReminders = (() => {
    const HOUR = 60;
    const DAY = 24 * HOUR;
    const NINE = 9 * HOUR;
    const LONGEST = 60 * DAY; // as in core/agenda/reminders.py
    const CHOICES = [0, 5, 10, 15, 30, HOUR, 2 * HOUR, 3 * HOUR, DAY, 2 * DAY, 7 * DAY, 14 * DAY];
    const ALL_DAY_CHOICES = [
        [0, "12:00"], [0, "09:00"], [0, "07:00"], [1, "20:00"], [1, "09:00"], [2, "09:00"], [7, "09:00"], [14, "09:00"],
    ].map(([days, time]) => atTime(days, time));
    const UNITS = [["minutes", 1], ["hours", HOUR], ["days", DAY], ["weeks", 7 * DAY]];
    const MOST = 5; // as in core/agenda/reminders.py

    const amount = (count, unit) => `${count} ${unit}${count === 1 ? "" : "s"}`;

    // "20:00", 1 day before an event for the whole day.
    function atTime(days, time) {
        const [hours, minutes] = time.split(":").map(Number);
        return days * DAY + 9 * HOUR - (hours * HOUR + minutes);
    }

    function allDayLabel(minutes) {
        const days = Math.ceil((minutes - NINE) / DAY);
        const clock = days * DAY + NINE - minutes;
        const time = [Math.floor(clock / HOUR), clock % HOUR].map((part) => String(part).padStart(2, "0")).join(":");
        if (days === 0) return `On the day at ${time}`;
        return `${days % 7 ? amount(days, "day") : amount(days / 7, "week")} before at ${time}`;
    }

    function label(minutes, allDay) {
        if (allDay) return allDayLabel(minutes);
        if (minutes === 0) return "At the start";
        const when = minutes > 0 ? "before" : "after the start";
        const size = Math.abs(minutes);
        if (size % (7 * DAY) === 0) return `${amount(size / (7 * DAY), "week")} ${when}`;
        const days = Math.floor(size / DAY);
        const hours = Math.floor(size % DAY / HOUR);
        return [days && amount(days, "day"), hours && amount(hours, "hour"), size % HOUR && amount(size % HOUR, "minute")]
            .filter(Boolean).join(" ") + ` ${when}`;
    }

    // Choosing a moment that is not in the list.
    function customHtml(allDay) {
        const fields = allDay ? `
            <input type="number" class="field w-20 shrink-0" data-count min="0" max="60" value="1" inputmode="numeric" aria-label="Days before">
            <span class="text-sm text-zinc-300">days before at</span>
            <input type="time" class="field w-28 shrink-0" data-time value="09:00" aria-label="Time">` : `
            <input type="number" class="field w-20 shrink-0" data-count min="1" value="45" inputmode="numeric" aria-label="How long">
            <select class="field w-28 shrink-0" data-unit aria-label="Unit">
                ${UNITS.map(([name, size]) => `<option value="${size}">${name}</option>`).join("")}
            </select>
            <span class="text-sm text-zinc-300">before</span>`;
        return `
            <div class="flex flex-wrap items-center gap-2">${fields}
                <div class="flex gap-2 ml-auto">
                    <button type="button" class="secondary-action secondary-action--hover--cyan button-icon" data-cancel title="Cancel" aria-label="Cancel custom reminder">
                        <span class="material-icons" aria-hidden="true">close</span>
                    </button>
                    <button type="button" class="secondary-action secondary-action--hover--emerald button-icon" data-custom title="Add reminder" aria-label="Add this reminder">
                        <span class="material-icons" aria-hidden="true">check</span>
                    </button>
                </div>
            </div>
            <p class="text-xs text-rose-400 mt-1" data-problem role="alert"></p>`;
    }

    // Minutes before the start, or null for something that is not possible.
    function customMinutes({count, unit, time, allDay}) {
        if (!/^\d+$/.test(count) || (allDay && !/^\d\d:\d\d/.test(time))) return null;
        const minutes = allDay ? atTime(Number(count), time) : Number(count) * Number(unit);
        return minutes <= LONGEST ? minutes : null;
    }

    function html(chosen, allDay, custom = false) {
        const chips = chosen.map((minutes) => `
            <button type="button" class="secondary-action secondary-action--hover--rose text-sm" data-remove="${minutes}" aria-label="Remove reminder: ${label(minutes, allDay)}">
                ${label(minutes, allDay)}
                <span class="material-icons" aria-hidden="true">close</span>
            </button>`).join("");
        const left = (allDay ? ALL_DAY_CHOICES : CHOICES).filter((minutes) => !chosen.includes(minutes));
        const add = chosen.length >= MOST ? "" : custom ? customHtml(allDay) : `
            <select class="field" data-add aria-label="Add a reminder">
                <option value="">${chosen.length ? "Add another reminder…" : "No reminder"}</option>
                ${left.map((minutes) => `<option value="${minutes}">${label(minutes, allDay)}</option>`).join("")}
                <option value="custom">Custom…</option>
            </select>`;
        return `${chips ? `<div class="flex flex-wrap gap-2 mb-2">${chips}</div>` : ""}${add}`;
    }

    // onChange may save; when that fails the old choice comes back.
    function mount(root, {minutes = [], allDay = false, onChange = null}) {
        let chosen = [...minutes];
        const draw = (custom = false) => { root.innerHTML = html(chosen, allDay, custom); };

        async function choose(next) {
            const before = chosen;
            chosen = [...next].sort((a, b) => a - b);
            draw();
            root.querySelector("[data-add], [data-remove]")?.focus();
            if (!onChange) return;
            root.inert = true;
            try {
                await onChange(chosen);
            } catch {
                chosen = before;
                draw();
            } finally {
                root.inert = false;
            }
        }

        root.inert = false;
        root.onchange = (event) => {
            if (!event.target.matches("[data-add]") || event.target.value === "") return;
            if (event.target.value === "custom") {
                draw(true);
                root.querySelector("[data-count]").select();
            } else {
                choose([...chosen, Number(event.target.value)]);
            }
        };
        const typed = () => {
            const value = (name) => root.querySelector(`[data-${name}]`)?.value;
            return customMinutes({count: value("count") ?? "", unit: value("unit"), time: value("time"), allDay});
        };
        const addCustom = () => {
            const minutes = typed();
            if (minutes === null) {
                root.querySelector("[data-problem]").textContent = "Choose a moment up to 60 days before.";
            } else {
                choose([...new Set([...chosen, minutes])]);
            }
        };
        root.onkeydown = (event) => {
            // Enter adds the reminder instead of saving the event around it.
            if (event.key !== "Enter" || !event.target.matches("[data-count], [data-unit], [data-time]")) return;
            event.preventDefault();
            addCustom();
        };
        root.onclick = (event) => {
            if (event.target.closest("[data-custom]")) return void addCustom();
            if (event.target.closest("[data-cancel]")) {
                draw();
                root.querySelector("[data-add]").focus();
                return;
            }
            const button = event.target.closest("[data-remove]");
            if (button) choose(chosen.filter((value) => value !== Number(button.dataset.remove)));
        };
        draw();
        return {
            // Also a custom one that was filled in but not added yet.
            value() {
                const minutes = typed();
                return minutes === null ? chosen : [...new Set([...chosen, minutes])];
            },
            setAllDay(value) {
                if (value !== allDay) chosen = chosen.filter((minutes) => minutes >= 0 && minutes % DAY === 0);
                allDay = value;
                draw();
            },
        };
    }

    return {label, html, mount, customMinutes};
})();
