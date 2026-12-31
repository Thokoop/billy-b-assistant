// ===================== CALENDAR (Brain page): month and week =====================
// Days are "YYYY-MM-DD" and times "YYYY-MM-DDTHH:MM" on the device's own clock.
// They are never converted to the browser's time zone.
window.CalendarView = (() => {
    const LANES = 4; // event rows in a month cell
    const NARROW = "(max-width: 767px)";
    const NAMES = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
    const REPEATS = {daily: "Every day", weekdays: "Weekdays", weekly: "Every week", biweekly: "Every 2 weeks", monthly: "Every month", yearly: "Every year", custom: "Yes"};
    const byId = (id) => document.getElementById(id);
    const escapeHtml = (value) => String(value ?? "")
        .replaceAll("&", "&amp;").replaceAll('"', "&quot;")
        .replaceAll("<", "&lt;").replaceAll(">", "&gt;");

    // ----- days -----

    const toDate = (day) => new Date(`${day.slice(0, 10)}T00:00Z`);
    const addDays = (day, count) => new Date(toDate(day).getTime() + count * 86400000).toISOString().slice(0, 10);
    const between = (from, to) => Math.round((toDate(to) - toDate(from)) / 86400000);
    const weekday = (day) => (toDate(day).getUTCDay() + 6) % 7; // Monday is 0
    const monday = (day) => addDays(day, -weekday(day));
    const monthStart = (day) => `${day.slice(0, 7)}-01`;
    const addMonth = (day, count) => {
        const date = toDate(monthStart(day));
        date.setUTCMonth(date.getUTCMonth() + count);
        return date.toISOString().slice(0, 10);
    };
    const format = (day, options) => toDate(day).toLocaleDateString("en-GB", {...options, timeZone: "UTC"});
    const longDay = (day) => format(day, {weekday: "long", day: "numeric", month: "long"});
    const minutes = (time) => Number(time.slice(11, 13)) * 60 + Number(time.slice(14, 16));

    // ----- layout -----

    const firstDay = (event) => event.start.slice(0, 10);

    // An event that ends at midnight does not belong to the next day.
    function lastDay(event) {
        const end = event.end.slice(0, 10);
        const untilMidnight = event.all_day || event.end.endsWith("T00:00");
        return untilMidnight && end > firstDay(event) ? addDays(end, -1) : end;
    }

    const onDay = (events, day) => events.filter((event) => firstDay(event) <= day && lastDay(event) >= day);

    // All-day events, and events of a day or longer, are bars across the days.
    const isAlarm = (event) => event.kind === "alarm" || event.kind === "reminder";
    const isBar = (event) => event.all_day || lastDay(event) > firstDay(event);
    const isLong = (event) => event.all_day
        || between(event.start, event.end) * 1440 + minutes(event.end) - minutes(event.start) >= 1440;

    // Gives each event the first free row, so an event keeps one row all week.
    function lanes(events, start, count) {
        const taken = [];
        return events
            .map((event) => ({
                event,
                from: Math.max(0, between(start, firstDay(event))),
                to: Math.min(count - 1, between(start, lastDay(event))),
                before: firstDay(event) < start,
                after: lastDay(event) > addDays(start, count - 1),
            }))
            .filter((item) => item.from <= item.to)
            .sort((a, b) => a.from - b.from
                || Number(isBar(b.event)) - Number(isBar(a.event))
                // A daily alarm must not push an event out of a full day.
                || Number(isAlarm(a.event)) - Number(isAlarm(b.event))
                || b.to - a.to
                || a.event.start.localeCompare(b.event.start))
            .map((item) => {
                let lane = taken.findIndex((until) => until < item.from);
                if (lane < 0) lane = taken.length;
                taken[lane] = item.to;
                return {...item, lane};
            });
    }

    // Side by side where they overlap, as wide as possible elsewhere.
    function columns(events, day) {
        const items = onDay(events, day).map((event) => {
            const from = firstDay(event) < day ? 0 : minutes(event.start);
            const to = event.end.slice(0, 10) > day ? 1440 : minutes(event.end);
            return {event, from, to: Math.min(1440, Math.max(to, from + 25))};
        }).sort((a, b) => a.from - b.from || b.to - a.to);
        let group = [];
        let ends = [];
        let until = -1;
        const close = () => group.forEach((item) => { item.columns = ends.length; });
        for (const item of items) {
            if (item.from >= until) {
                close();
                group = [];
                ends = [];
            }
            let column = ends.findIndex((end) => end <= item.from);
            if (column < 0) column = ends.length;
            ends[column] = item.to;
            item.column = column;
            group.push(item);
            until = Math.max(until, item.to);
        }
        close();
        return items;
    }

    // ----- drawing -----

    const timeText = (event) => {
        if (event.all_day) {
            return lastDay(event) > firstDay(event)
                ? `All day, ${format(event.start, {day: "numeric", month: "short"})} – ${format(lastDay(event), {day: "numeric", month: "short"})}`
                : "All day";
        }
        const start = event.start.slice(11);
        const end = event.end.slice(11);
        if (event.end === event.start) return start;
        return firstDay(event) === lastDay(event) // until midnight is still that day
            ? `${start} – ${end}`
            : `${format(event.start, {day: "numeric", month: "short"})} ${start} – ${format(event.end, {day: "numeric", month: "short"})} ${end}`;
    };

    const colourClass = (event) => (isAlarm(event) ? "calendar-colour--alarm" : `calendar-colour--${Number(event.colour) || 0}`);
    const markHtml = (event) => (isAlarm(event)
        ? `<span class="material-icons calendar-mark" aria-hidden="true">${event.kind === "alarm" ? "alarm" : "notifications"}</span>`
        : `<span class="calendar-dot ${colourClass(event)}" aria-hidden="true"></span>`);

    const itemHtml = (event, events, classes, style, content) => `
        <button type="button" class="calendar-item ${colourClass(event)} ${classes}" style="${style}"
                data-event="${events.indexOf(event)}" title="${escapeHtml(`${event.title} · ${timeText(event)}`)}">${content}</button>`;

    function laneHtml(item, events, row, offset) {
        const {event, from, to, lane, before, after} = item;
        const bar = isBar(event);
        const classes = [bar && "calendar-item--bar", before && "calendar-item--before", after && "calendar-item--after"];
        const time = event.all_day || before ? "" : `${event.start.slice(11)} `;
        return itemHtml(
            event, events, classes.filter(Boolean).join(" "),
            `grid-row:${row + lane};grid-column:${from + 1 + offset} / ${to + 2 + offset}`,
            `${bar ? "" : markHtml(event)}<span>${time}${escapeHtml(event.title)}</span>`,
        );
    }

    const numberHtml = (day, today) => `
        <span class="calendar-number ${day === today ? "calendar-number--today" : ""}">${Number(day.slice(8))}</span>`;

    function dayHtml(day, column, events, {anchor, today, selected}) {
        const all = onDay(events, day);
        const here = all.filter((event) => !isAlarm(event));
        const alarms = all.length - here.length;
        const label = [
            longDay(day),
            here.length === 1 ? "1 event" : `${here.length} events`,
            alarms && (alarms === 1 ? "1 alarm" : `${alarms} alarms`),
        ].filter(Boolean).join(", ");
        return `
            <button type="button" class="calendar-day ${day.slice(0, 7) === anchor.slice(0, 7) ? "" : "calendar-day--outside"}"
                    style="grid-column:${column + 1}" data-day="${day}" aria-label="${escapeHtml(label)}"
                    aria-pressed="${day === selected}" ${day === today ? 'aria-current="date"' : ""}>
                ${numberHtml(day, today)}
                <span class="calendar-dots">${here.slice(0, 4).map(markHtml).join("")}</span>
            </button>`;
    }

    function weekRowHtml(start, view) {
        const {events} = view;
        const placed = lanes(events, start, 7);
        const days = NAMES.map((_name, index) => addDays(start, index));
        // A day with too many events uses its last row for "+3 more".
        const count = (index) => placed.filter((item) => item.from <= index && item.to >= index);
        const full = days.map((_day, index) => count(index).some((item) => item.lane >= LANES));
        const fits = (item) => item.lane < LANES - 1
            || (item.lane < LANES && !full.slice(item.from, item.to + 1).some(Boolean));
        const more = days.map((_day, index) => {
            const hidden = count(index).filter((item) => !fits(item)).length;
            return hidden ? `<span class="calendar-more" aria-hidden="true" style="grid-row:${LANES + 1};grid-column:${index + 1}">+${hidden} more</span>` : "";
        });
        return `
            <div class="calendar-week">
                ${days.map((day, index) => dayHtml(day, index, events, view)).join("")}
                ${placed.filter(fits).map((item) => laneHtml(item, events, 2, 0)).join("")}
                ${more.join("")}
            </div>`;
    }

    function monthHtml(view) {
        const {start, end} = range("month", view.anchor);
        const weeks = Array.from({length: between(start, end) / 7}, (_item, index) => addDays(start, index * 7));
        return `
            <div class="calendar-frame">
                <div class="calendar-names" aria-hidden="true">${NAMES.map((name) => `<span>${name}</span>`).join("")}</div>
                ${weeks.map((week) => weekRowHtml(week, view)).join("")}
            </div>`;
    }

    function hoursHtml(view) {
        const {events, today, now, count} = view;
        const {start} = range("week", view.anchor, count);
        const days = Array.from({length: count}, (_item, index) => addDays(start, index));
        const timed = events.filter((event) => !isLong(event));
        const column = (day) => columns(timed, day).map((item) => itemHtml(
            item.event, events, "calendar-item--bar",
            `top:${(item.from / 14.4).toFixed(3)}%;height:${((item.to - item.from) / 14.4).toFixed(3)}%;`
            + `left:${(item.column / item.columns * 100).toFixed(2)}%;width:${(100 / item.columns).toFixed(2)}%`,
            isAlarm(item.event)
                ? `<span>${markHtml(item.event)} ${item.event.start.slice(11)} ${escapeHtml(item.event.title)}</span>`
                : `<span>${escapeHtml(item.event.title)}</span><span class="opacity-75">${item.event.start.slice(11)}</span>`,
        )).join("");
        const hours = Array.from({length: 23}, (_item, index) => index + 1);
        return `
            <div class="calendar-frame">
                <div class="calendar-hours" style="--days:${count}" tabindex="0" role="region" aria-label="Hours">
                    <div class="calendar-top">
                        <div class="calendar-columns">
                            ${days.map((day, index) => `
                                <div class="calendar-heading" style="grid-row:1;grid-column:${index + 2}">
                                    <span>${NAMES[weekday(day)]}</span>${numberHtml(day, today)}
                                </div>`).join("")}
                            ${lanes(events.filter(isLong), start, count).map((item) => laneHtml(item, events, 2, 1)).join("")}
                        </div>
                    </div>
                    <div class="calendar-columns">
                        <div class="calendar-gutter" aria-hidden="true">${hours.map((hour) => `
                            <span style="top:${(hour / 0.24).toFixed(3)}%">${String(hour).padStart(2, "0")}:00</span>`).join("")}</div>
                        ${days.map((day) => `
                            <div class="calendar-column" data-column="${day}">${column(day)}${day === today
                                ? `<span class="calendar-now" style="top:${(minutes(now) / 14.4).toFixed(3)}%"></span>` : ""}</div>`).join("")}
                    </div>
                </div>
            </div>`;
    }

    function dayListHtml({events, selected}) {
        const here = onDay(events, selected);
        return `
            <h4 class="text-sm text-zinc-300 mb-1">${longDay(selected)}</h4>
            ${here.length ? here.map((event) => `
                <button type="button" class="calendar-row" data-event="${events.indexOf(event)}">
                    ${markHtml(event)}
                    <span class="flex-1 min-w-0">
                        <span class="block text-sm text-zinc-200 break-words">${escapeHtml(event.title)}</span>
                        <span class="block text-xs text-zinc-400 break-words">${escapeHtml([timeText(event), event.location].filter(Boolean).join(" · "))}</span>
                    </span>
                </button>`).join("") : '<p class="text-sm text-zinc-400">Nothing planned.</p>'}`;
    }

    // ----- state -----

    // The days on screen: whole weeks for a month, a week, or three days.
    function range(mode, anchor, count = 7) {
        if (mode === "month") {
            const start = monday(monthStart(anchor));
            const last = addDays(addMonth(anchor, 1), -1);
            return {start, end: addDays(monday(last), 7)};
        }
        const start = count === 7 ? monday(anchor) : anchor;
        return {start, end: addDays(start, count)};
    }

    function title(mode, anchor, count) {
        if (mode === "month") return format(anchor, {month: "long", year: "numeric"});
        const {start, end} = range(mode, anchor, count);
        const last = addDays(end, -1);
        const from = start.slice(0, 7) === last.slice(0, 7)
            ? {day: "numeric"}
            : {day: "numeric", month: "short", ...(start.slice(0, 4) === last.slice(0, 4) ? {} : {year: "numeric"})};
        return `${format(start, from)} – ${format(last, {day: "numeric", month: "short", year: "numeric"})}`;
    }

    let mode = "month";
    let anchor = "";
    let selected = "";
    let events = [];
    let agenda = null;
    let opened = null; // the event in the dialog
    let alarmsShown = window.localStorage?.getItem("calendar-alarms") !== "off";
    let loadedAt = 0;
    let loads = 0;
    let timer = null;

    const dayCount = () => (window.matchMedia(NARROW).matches ? 3 : 7);

    // The device's clock moves on while the page stays open.
    function clock() {
        const passed = Math.max(0, Date.now() - loadedAt);
        const now = new Date(new Date(`${agenda.now}Z`).getTime() + passed).toISOString();
        return {now: now.slice(0, 16), today: now.slice(0, 10)};
    }

    function step(direction) {
        return mode === "month" ? addMonth(anchor, direction) : addDays(anchor, direction * dayCount());
    }

    // Only what linked calendars were read for: further on it would look empty.
    function reachable(direction) {
        const next = step(direction);
        if (mode === "month") return next >= monthStart(agenda.first) && next <= agenda.last;
        const {start, end} = range(mode, next, dayCount());
        return end > agenda.first && start <= agenda.last;
    }

    function draw({keepScroll = true} = {}) {
        const grid = byId("calendar-grid");
        if (!grid) return;
        const count = dayCount();
        const view = {events, anchor, selected, count, ...clock()};
        const scroll = grid.querySelector(".calendar-hours")?.scrollTop;
        byId("calendar-title").textContent = title(mode, anchor, count);
        grid.innerHTML = mode === "month" ? monthHtml(view) : hoursHtml(view);
        byId("calendar-day").innerHTML = mode === "month" ? dayListHtml(view) : "";
        const hours = grid.querySelector(".calendar-hours");
        if (hours) {
            const first = Math.min(8 * 60, ...events.filter((event) => !isLong(event) && !isAlarm(event)).map((event) => minutes(event.start)));
            const hour = hours.querySelector(".calendar-column").offsetHeight / 24;
            hours.scrollTop = keepScroll && scroll !== undefined ? scroll : Math.max(0, first / 60 - 0.5) * hour;
        }
        document.querySelectorAll("#calendar-view [data-calendar]").forEach((button) => {
            const action = button.dataset.calendar;
            if (action === "previous") button.disabled = !reachable(-1);
            if (action === "next") button.disabled = !reachable(1);
            if (["month", "week", "alarms"].includes(action)) {
                const on = action === "alarms" ? alarmsShown : action === mode;
                button.setAttribute("aria-pressed", String(on));
                button.classList.toggle("secondary-action--active", on);
            }
        });
    }

    async function load(options) {
        const turn = ++loads;
        const {start, end} = range(mode, anchor, dayCount());
        try {
            const data = await window.requestJson(`/agenda/events?start=${start}&end=${end}`, {error: "The calendar could not be loaded."});
            if (turn !== loads) return; // moved on to another period meanwhile
            const alarms = data.alarms.map((alarm) => ({...alarm, end: alarm.start, all_day: false, location: "", calendars: []}));
            events = [...data.events, ...(alarmsShown ? alarms : [])].sort((a, b) => a.start.localeCompare(b.start));
            draw(options);
        } catch (error) {
            if (turn === loads) window.showNotification(error.message, "error", 4000);
        }
    }

    function go(next) {
        anchor = next;
        const {today} = clock();
        // Keep the chosen day in sight: today, or else the first of the month.
        if (mode === "month" && selected.slice(0, 7) !== anchor.slice(0, 7)) {
            selected = today.slice(0, 7) === anchor.slice(0, 7) ? today : monthStart(anchor);
        }
        return load({keepScroll: mode === "week"});
    }

    function openEvent(event) {
        const dialog = byId("calendar-event");
        opened = event;
        byId("calendar-event-error").textContent = "";
        byId("calendar-event-title").textContent = event.title;
        byId("calendar-event-dot").className = `calendar-dot mt-2 ${colourClass(event)}`;
        const day = lastDay(event) > firstDay(event) ? "" : longDay(event.start);
        byId("calendar-event-details").innerHTML = [
            ["When", [day, timeText(event)].filter(Boolean).join(", ")],
            ["Repeats", REPEATS[event.own?.repeat]],
            ["What to do", event.prompt],
            ["Where", event.location],
            ["Calendar", event.calendars.join(", ")],
        ].filter(([, value]) => value).map(([name, value]) => `
            <div><dt class="text-xs text-zinc-400">${name}</dt><dd class="text-zinc-200 break-words">${escapeHtml(value)}</dd></div>`).join("");
        byId("calendar-event-reminders").classList.toggle("hidden", !event.keys?.length);
        if (event.keys?.length) {
            window.EventReminders.mount(byId("calendar-event-remind"), {
                minutes: event.remind,
                allDay: event.all_day,
                onChange: (minutes) => saveReminders(event, minutes),
            });
        }
        const repeats = Boolean(REPEATS[event.own?.repeat]);
        // Home Assistant cannot do everything with every calendar.
        const can = (action) => Boolean(event.own) && (!event.own.can || event.own.can.includes(action));
        byId("calendar-event-actions").classList.toggle("hidden", !event.own && !isAlarm(event));
        dialog.querySelector("[data-calendar='edit']").classList.toggle("hidden", !isAlarm(event) && !can("edit"));
        byId("calendar-delete-label").textContent = repeats ? "Delete all" : "Delete";
        dialog.querySelector("[data-calendar='delete']").classList.toggle("hidden", !can("delete"));
        dialog.querySelector("[data-calendar='delete-one']").classList.toggle("hidden", !repeats || !can("delete-one"));
        dialog.showModal();
    }

    async function saveReminders(event, remind) {
        byId("calendar-event-error").textContent = "";
        try {
            await window.requestJson("/agenda/reminders", {
                method: "POST",
                headers: {"Content-Type": "application/json"},
                body: JSON.stringify({keys: event.keys, remind}),
                error: "The reminder could not be saved. Try again.",
            });
        } catch (error) {
            byId("calendar-event-error").textContent = error.message;
            throw error;
        }
        event.remind = remind; // also for the editor
        // The other days of a repeating event have the same reminders.
        await load();
    }

    async function removeEvent(only) {
        const {own, start, title: name} = opened;
        const what = only ? `${name} on ${longDay(start)}` : own.repeat === "none" ? name : `every ${name}`;
        // The same event can be in more calendars; only this one is changed.
        const from = own.calendar ? ` from the calendar ${own.calendar}` : "";
        if (!window.confirm(`Delete ${what}${from}?`)) return;
        byId("calendar-event").close();
        try {
            await window.requestJson(`/agenda/events/${own.id}`, {
                method: "DELETE",
                headers: {"Content-Type": "application/json"},
                body: JSON.stringify(only ? {only: firstDay(opened)} : {}),
                error: "The event could not be deleted. Try again.",
            });
            window.showNotification("Deleted", "success");
        } catch (error) {
            window.showNotification(error.message, "error", 5000);
        }
        await load();
    }

    function onDialogClick(click) {
        const dialog = byId("calendar-event");
        const action = click.target.closest("[data-calendar]")?.dataset.calendar;
        if (click.target === dialog || action === "close") dialog.close();
        if (action === "delete" || action === "delete-one") removeEvent(action === "delete-one");
        if (action === "edit") {
            dialog.close();
            if (isAlarm(opened)) window.AgendaPanel.edit(opened.id);
            else window.CalendarEditor.open({own: opened.own, remind: opened.remind});
        }
    }

    // The linked calendars a new event can go to.
    const writable = () => (agenda.feeds || []).filter((feed) => feed.writable && feed.enabled);

    // A new event on the day being viewed: the next whole hour today, else 09:00.
    function newEvent() {
        const {now, today} = clock();
        const {start, end} = range(mode, anchor, dayCount());
        let day = mode === "month" ? selected : today;
        if (mode === "week" && (day < start || day >= end)) day = start;
        const hour = day === today ? Math.min(23, Number(now.slice(11, 13)) + 1) : 9;
        window.CalendarEditor.open({day, time: `${String(hour).padStart(2, "0")}:00`, calendars: writable()});
    }

    // Shows the day of an event that was just saved.
    function reload(day) {
        if (day && mode === "month") selected = anchor = day;
        else if (day) anchor = day;
        return load();
    }

    function onClick(click) {
        const target = click.target.closest("[data-calendar], [data-event], [data-day]");
        const empty = !target && click.target.closest("[data-column]");
        if (empty) {
            // An empty half hour in the week: a new event there.
            const half = Math.floor((click.clientY - empty.getBoundingClientRect().top) / empty.offsetHeight * 48);
            const slot = Math.min(47, Math.max(0, half));
            window.CalendarEditor.open({
                day: empty.dataset.column,
                time: `${String(Math.floor(slot / 2)).padStart(2, "0")}:${slot % 2 ? "30" : "00"}`,
                calendars: writable(),
            });
        }
        if (!target) return;
        const {calendar, event, day} = target.dataset;
        if (event !== undefined) {
            openEvent(events[Number(event)]);
        } else if (day) {
            selected = day;
            draw();
            byId("calendar-grid").querySelector(`[data-day="${day}"]`)?.focus({preventScroll: true});
        } else if (calendar === "previous" || calendar === "next") {
            go(step(calendar === "next" ? 1 : -1));
        } else if (calendar === "today") {
            selected = clock().today;
            go(selected);
        } else if (calendar === "alarms") {
            alarmsShown = !alarmsShown;
            window.localStorage?.setItem("calendar-alarms", alarmsShown ? "on" : "off");
            load();
        } else if (calendar !== mode) {
            // The week of the chosen day, and back to the month being viewed.
            mode = calendar;
            if (mode === "week") anchor = selected;
            else selected = anchor;
            load({keepScroll: false});
        }
    }

    function bind(root) {
        if (root.dataset.bound === "true") return;
        root.dataset.bound = "true";
        root.addEventListener("click", onClick);
        byId("calendar-event").addEventListener("click", onDialogClick);
        byId("event-new").addEventListener("click", newEvent);
        clearInterval(timer);
        const media = window.matchMedia(NARROW);
        const resized = () => load({keepScroll: false});
        media.addEventListener("change", resized);
        timer = setInterval(() => {
            if (!root.isConnected) { // another page
                clearInterval(timer);
                media.removeEventListener("change", resized);
            } else if (mode === "week" && !root.contains(document.activeElement)) {
                draw();
            }
        }, 60000);
    }

    // Called with the agenda's data whenever that was (re)loaded.
    function show(data) {
        const root = byId("calendar-view");
        if (!root) return undefined;
        agenda = data;
        loadedAt = Date.now();
        bind(root);
        if (!anchor) anchor = selected = data.today;
        return load();
    }

    return {show, reload, lanes, columns, range, title, lastDay, timeText, monthHtml, hoursHtml, dayListHtml};
})();
