"""Calendar services Billy can write to.

Each module offers the same functions; ``feed['ref']`` says which calendar::

    calendars(account)                      [{ref, name, writable}]
    fetch(account, feed, start, end, editable=...)   (events, resources)
    create(account, feed, own)
    update(account, feed, resource, changes)
    remove(account, feed, resource, only=None)

``events`` are as ics.parse() gives them, with a ``ref`` to the resource they
belong to. A resource holds what the service needs to find the event again and
``own``, the event in the form of events.py; it has no ``own`` when Billy must
leave the event alone. All failures are an AgendaError without private details.
"""

from . import caldav, google, homeassistant, microsoft


SERVICES = {
    'caldav': caldav,
    'google': google,
    'microsoft': microsoft,
    'homeassistant': homeassistant,
}
