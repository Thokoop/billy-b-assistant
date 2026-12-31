// The agenda rows of the Brain page: wording and escaping, without a browser.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const source = fs.readFileSync(path.join(__dirname, "../../application/webconfig/static/js/agenda.js"), "utf8");
const window = {};
vm.runInNewContext(source, {window, document: {getElementById: () => null}});
const {whenText, entryHtml, feedHtml} = window.AgendaPanel;
vm.runInNewContext(
    fs.readFileSync(path.join(__dirname, "../../application/webconfig/static/js/calendar-view.js"), "utf8"),
    {window, document: {getElementById: () => null}},
);
const calendar = window.CalendarView;
const plain = (value) => JSON.parse(JSON.stringify(value));

const event = (title, start, end, changes) => ({
    title, start, end, location: "", calendars: ["Home"], colour: 0,
    all_day: !start.includes("T"), ...changes,
});

const entry = (changes) => ({
    id: "a1", kind: "alarm", label: "", prompt: "", time: "07:00", days: [], repeat: "none", date: "2026-03-11",
    enabled: true, next: "2026-03-11T07:00", last_result: null, ...changes,
});

test("an entry says when it goes off", () => {
    assert.equal(whenText(entry(), "2026-03-10"), "Once · next tomorrow at 07:00");
    assert.equal(whenText(entry({repeat: "weekly", days: [0, 1, 2, 3, 4]}), "2026-03-11"), "Weekdays · next today at 07:00");
    // Across the clock change: whole days, whatever the browser's zone.
    assert.match(whenText(entry({next: "2026-03-30T07:00"}), "2026-03-28"), /30 Mar/);
    assert.equal(whenText(entry({repeat: "weekly", days: [0, 5], enabled: false, next: null}), "2026-03-10"), "Mon, Sat · off");
    assert.equal(whenText(entry({next: null, enabled: false, last_result: "missed"}), "2026-03-12"), "Once · missed");
    assert.match(whenText(entry({repeat: "biweekly", days: [0, 2]}), "2026-03-10"), /^Every 2 weeks on Mon, Wed · next/);
    assert.match(whenText(entry({repeat: "monthly"}), "2026-03-10"), /^Every month on day 11 · next/);
    assert.match(whenText(entry({repeat: "yearly", next: "2027-03-11T07:00"}), "2026-03-12"), /^Every year on 11 March · next .*2027/);
});

test("text from people and calendars is never markup", () => {
    const bad = '<img src=x onerror="1">';
    for (const html of [
        entryHtml(entry({label: bad, prompt: bad}), "2026-03-10"),
        feedHtml({id: "f", name: bad, host: bad, enabled: true, error: bad, updated: null}),
        ...[calendar.monthHtml, calendar.hoursHtml, calendar.dayListHtml].map((draw) => draw({
            events: [event(bad, "2026-03-10T09:00", "2026-03-10T10:00", {location: bad})],
            anchor: "2026-03-10", selected: "2026-03-10", today: "2026-03-10", now: "2026-03-10T09:30", count: 7,
        })),
    ]) {
        assert.ok(!html.includes("<img"));
        assert.ok(html.includes("&lt;img"));
    }
});

test("an entry that is off cannot be tried", () => {
    assert.match(entryHtml(entry({enabled: false, next: null}), "2026-03-10"), /data-action="test"[^>]*disabled/s);
});

test("a month is whole weeks from Monday, also around the clock change", () => {
    assert.deepEqual(plain(calendar.range("month", "2026-03-15")), {start: "2026-02-23", end: "2026-04-06"});
    // Four weeks exactly, and six.
    assert.deepEqual(plain(calendar.range("month", "2027-02-01")), {start: "2027-02-01", end: "2027-03-01"});
    assert.deepEqual(plain(calendar.range("month", "2026-08-31")), {start: "2026-07-27", end: "2026-09-07"});
    assert.deepEqual(plain(calendar.range("week", "2026-12-31", 7)), {start: "2026-12-28", end: "2027-01-04"});
    assert.deepEqual(plain(calendar.range("week", "2026-12-31", 3)), {start: "2026-12-31", end: "2027-01-03"});
    assert.equal(calendar.title("week", "2026-12-31", 7), "28 Dec 2026 – 3 Jan 2027");
});

test("an event ends on its last day, not on the midnight after it", () => {
    assert.equal(calendar.lastDay(event("Holiday", "2026-03-10", "2026-03-13")), "2026-03-12");
    assert.equal(calendar.lastDay(event("Party", "2026-03-10T20:00", "2026-03-11T00:00")), "2026-03-10");
    assert.equal(calendar.timeText(event("Party", "2026-03-10T20:00", "2026-03-11T00:00")), "20:00 – 00:00");
    assert.equal(calendar.lastDay(event("Party", "2026-03-10T20:00", "2026-03-11T02:00")), "2026-03-11");
    assert.equal(calendar.lastDay(event("Moment", "2026-03-10T00:00", "2026-03-10T00:00")), "2026-03-10");
});

test("events of several days keep one row and never cover another", () => {
    const placed = calendar.lanes([
        event("Lunch", "2026-03-11T12:00", "2026-03-11T13:00"),
        event("Holiday", "2026-03-05", "2026-03-12"),
        event("Friday", "2026-03-13", "2026-03-14"),
        event("Next week", "2026-03-16", "2026-03-17"),
    ], "2026-03-09", 7);
    const find = (title) => placed.find((item) => item.event.title === title);
    assert.equal(placed.length, 3);
    assert.deepEqual([find("Holiday").from, find("Holiday").to, find("Holiday").before], [0, 2, true]);
    assert.notEqual(find("Lunch").lane, find("Holiday").lane);
    assert.equal(find("Friday").lane, 0);
});

test("overlapping events stand side by side", () => {
    const placed = calendar.columns([
        event("A", "2026-03-10T09:00", "2026-03-10T11:00"),
        event("B", "2026-03-10T10:00", "2026-03-10T12:00"),
        event("C", "2026-03-10T11:00", "2026-03-10T12:00"),
        event("Alone", "2026-03-10T14:00", "2026-03-10T15:00"),
        event("Night", "2026-03-09T23:00", "2026-03-10T01:00"),
    ], "2026-03-10");
    const view = Object.fromEntries(placed.map((item) => [item.event.title, [item.from, item.to, item.column, item.columns]]));
    assert.deepEqual(plain(view), {
        Night: [0, 60, 0, 1], A: [540, 660, 0, 2], B: [600, 720, 1, 2], C: [660, 720, 0, 2], Alone: [840, 900, 0, 1],
    });
});

test("a crowded day says how many events are hidden", () => {
    const events = Array.from({length: 6}, (_item, index) => event(`E${index}`, `2026-03-10T1${index}:00`, `2026-03-10T1${index}:30`));
    const html = calendar.monthHtml({events, anchor: "2026-03-10", selected: "2026-03-10", today: "2026-03-10"});
    assert.match(html, />\+3 more</);
    assert.equal(html.match(/data-event=/g).length, 3);
    assert.match(html, /aria-label="Tuesday 10 March, 6 events"/);
});

test("alarms are shown, but never instead of an event", () => {
    const events = [
        event("Up", "2026-03-10T07:00", "2026-03-10T07:00", {kind: "alarm", id: "a"}),
        ...Array.from({length: 4}, (_item, index) => event(`E${index}`, `2026-03-10T1${index}:00`, `2026-03-10T1${index}:30`)),
    ];
    const view = {events, anchor: "2026-03-10", selected: "2026-03-10", today: "2026-03-10", now: "2026-03-10T06:00", count: 7};
    const month = calendar.monthHtml(view);
    assert.match(month, /aria-label="Tuesday 10 March, 4 events, 1 alarm"/);
    assert.doesNotMatch(month, /07:00 Up<\/span>/);
    assert.match(calendar.hoursHtml(view), /calendar-colour--alarm/);
    assert.match(calendar.dayListHtml(view), />alarm<\/span>/);
});

for (const name of ["event-reminders", "calendar-link"]) {
    vm.runInNewContext(
        fs.readFileSync(path.join(__dirname, `../../application/webconfig/static/js/${name}.js`), "utf8"),
        {window, document: {getElementById: () => null}},
    );
}

test("reminders are named by how long before the event they come", () => {
    const {label, html, customMinutes} = window.EventReminders;
    assert.deepEqual([0, 5, 60, 90, 1440, 1500, 10080].map((minutes) => label(minutes, false)), [
        "At the start", "5 minutes before", "1 hour before", "1 hour 30 minutes before",
        "1 day before", "1 day 1 hour before", "1 week before",
    ]);
    assert.equal(label(0, true), "On the day at 09:00");
    assert.equal(label(2880, true), "2 days before at 09:00");
    assert.equal(label(780, true), "1 day before at 20:00");
    assert.equal(label(-180, true), "On the day at 12:00");
    assert.equal(label(20160, true), "2 weeks before at 09:00");
    assert.equal(label(-30, false), "30 minutes after the start");
    // What is typed gets the name of what was meant.
    const day3 = customMinutes({count: "3", time: "18:30", allDay: true});
    assert.equal(label(day3, true), "3 days before at 18:30");
    assert.equal(label(customMinutes({count: "0", time: "00:00", allDay: true}), true), "On the day at 00:00");
    assert.equal(label(customMinutes({count: "0", time: "23:59", allDay: true}), true), "On the day at 23:59");
    assert.equal(customMinutes({count: "3", unit: "60", allDay: false}), 180);
    for (const count of ["", "-1", "1.5", "99999"]) {
        assert.equal(customMinutes({count, unit: "1440", allDay: false}), null);
    }
    assert.equal(customMinutes({count: "1", time: "", allDay: true}), null);
    const day = html([0], true);
    assert.match(day, /data-remove="0"/);
    assert.doesNotMatch(day, /minutes before/);
    assert.doesNotMatch(html([0, 5, 10, 15, 30], false), /data-add/);
});

test("linking asks only what a service needs and names are escaped", () => {
    const {neededFields, choicesHtml} = window.CalendarLink;
    assert.deepEqual(plain(neededFields("google", {google: false})), ["client-id", "client-secret"]);
    assert.deepEqual(plain(neededFields("google", {google: true})), []);
    assert.deepEqual(plain(neededFields("icloud", {google: true})), ["username", "password"]);
    assert.deepEqual(plain(neededFields("homeassistant", {homeassistant: true})), []);
    const html = choicesHtml([{name: "<img>", writable: false}]);
    assert.match(html, /&lt;img&gt;.*read only/s);
});

test("a timer shows its seconds and counts down", () => {
    const timer = entry({time: "00:11:10", next: "2026-03-11T00:11:10", seconds_left: 271.4});
    const html = entryHtml(timer, "2026-03-11");
    assert.match(html, />00:11:10</);
    assert.match(html, /today at 00:11:10/);
    assert.match(html, />in 4:32</);
    assert.match(entryHtml(entry({seconds_left: 3600}), "2026-03-11"), />in 1:00:00</);
    assert.doesNotMatch(entryHtml(entry({seconds_left: 3601}), "2026-03-11"), /data-left/);
    assert.equal(whenText(entry({next: null}), "2026-03-11"), "Once · now");
});

test("a linked calendar is unlinked, not deleted", () => {
    const html = feedHtml({id: "f", name: "Home", host: "iCloud", enabled: true, writable: true, updated: null});
    assert.match(html, /Unlink Home/);
    assert.match(html, /link_off/);
    assert.doesNotMatch(html, /Remove|>delete</);
});
