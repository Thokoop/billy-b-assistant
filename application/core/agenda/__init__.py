"""Alarms, reminders and the calendars Billy knows about.

- ``store``: the user's alarms and reminders, and when each is due.
- ``ics``: reads iCalendar files, repeating events included.
- ``feeds``: calendar links, merged into one list of events.
- ``delivery``: makes a due alarm ring on this device.
- ``scheduler``: the assistant's threads that watch the clock and the feeds.

Everything is kept in ``<install root>/state/agenda/``. The assistant and the
web worker both write there, so every change goes through a transaction. The
scheduler notices a changed file, which is also how the web page reaches the
assistant. Importing this package starts nothing.
"""
