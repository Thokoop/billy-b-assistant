# Linking calendars

On the Brain page, the link button beside the calendar's add button opens the
linked calendars, where you can link another. Billy
shows all linked calendars together and knows your plans in a conversation. In
calendars that allow it, Billy can also add, change and delete events. Home
Assistant is not needed for any of them, except for calendars that are in Home
Assistant itself.

New events go to one calendar by default: a linked one, marked with the pencil
button in the list, or the device itself. You can choose another for each event,
in the editor or by voice: "Put the dentist in the family calendar".

Anyone who talks to Billy can ask about the events and ask to change them. By
voice Billy asks for a confirmation before changing or deleting something in a
linked calendar. Events with guests are shown but never changed, so nobody gets an
unexpected message. To let Billy only read a calendar, link it with an ICS link.

| Service | What you need | Add | Change | Delete |
| --- | --- | --- | --- | --- |
| iCloud | An app password | yes | yes | yes |
| Google | A client ID and secret (once) | yes | yes | yes |
| Outlook / Microsoft 365 | A client ID (once) | yes | yes | yes |
| CalDAV: Nextcloud, Fastmail and others | Server address and (app) password | yes | yes | yes |
| Home Assistant | Its address and token in Settings | depends on the calendar | depends | depends |
| Calendar link (ICS) | The link | no | no | no |

## iCloud

1. On [account.apple.com](https://account.apple.com), open **Sign-In and Security → App-Specific Passwords** and make one.
2. Choose **iCloud** and enter your Apple Account email address and that password.

## Google

Google only lets known apps in, so you make one for yourself, once:

1. On [console.cloud.google.com](https://console.cloud.google.com), make a project and enable the **Google Calendar API**.
2. Set up the OAuth consent screen and set the publishing status to **In production**. With **Testing**, Google ends the sign-in after 7 days.
3. Make an OAuth client of the type **Desktop app** and enter its client ID and secret in Billy.
4. Sign in with the link. Google warns that the app is not verified; it is your own.
5. The last page does not load. That is expected: copy its whole address and paste it in Billy.

## Outlook and Microsoft 365

1. On [entra.microsoft.com](https://entra.microsoft.com), open **App registrations** and make an app for personal and work accounts.
2. Under **Authentication**, allow public client flows. Under **API permissions**, add the delegated Microsoft Graph permission **Calendars.ReadWrite**.
3. Enter the client ID in Billy, open the sign-in page and type the code that Billy shows.

An employer or school may block this for its accounts.

## CalDAV

Enter the server address your service gives, for example
`https://cloud.example.com/remote.php/dav`. Without https only an address in your
own network is accepted.

## Home Assistant

Uses the address and token from **Settings → Home Assistant**. What is possible
depends on the integration behind the calendar: a local calendar can do
everything, others can sometimes only add. A repeating event can be deleted but
not changed. Home Assistant does not tell whether an event has guests.

## Reminders

Every event can have reminders, from 60 days before to the start, also in a
calendar that can only be read. They are kept on Billy and not in the calendar, so
your phone does not ring for them, and reminders in your calendar app do not ring
on Billy.
