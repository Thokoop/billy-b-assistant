# Changelog

All notable changes to this project will be documented in this file.

---

## [2.10.1] — 2026-12-31

### Fixed

- **Web Search with GPT-Live**: The Web search switch was hidden when GPT-Live was selected, so it could not be turned on there. It is now shown for GPT-Live too.
- **Support Development on Other Devices**: On a device that hides this section, such as the phone, it could show briefly while the page loaded, or stay visible when loading the settings failed. It is now hidden from the start.

---

## [2.10.0] — 2026-12-31

### Added

- **Alarms, Reminders and Timers**: Set them on the new Brain page or ask for them: "Wake me at seven", "Set a timer for five minutes", "Snooze". They can repeat, and a prompt tells Billy what to do when they go off, such as "Wake me up and give me the weather forecast for Utrecht". Billy rings first, also without internet, and tries again when nobody answers.
- **Calendar**: A month and week view with your own events, alarms and reminders. Billy knows your plans for today and tomorrow, can look up other days, and adds, changes or deletes events when you ask. Events are sent to your AI provider.
- **Linked Calendars**: Link iCloud, Google, Outlook, a CalDAV server (such as Nextcloud) or Home Assistant, or any calendar with a read-only ICS link. You choose which calendar new events go to. By voice, Billy asks before changing or deleting something in a linked calendar. Sign-in details stay on the device. See `docs/CALENDARS.md`.
- **Event Reminders**: Up to five spoken reminders per event, from 60 days before to the start, also for calendars that can only be read. For an all-day event you choose the day and the time.

### Changed

- **Library Is Now Brain**: The Library page is called Brain and also holds alarms, reminders and the calendar. Its address is now `/brain`; `/library` still leads there.
- **Factory Reset**: Resetting user profiles also deletes alarms, reminders, your own events and linked calendars.

---

## [2.9.2] — 19-12-2026

### Added

- **GPT-Live 1.2**: GPT-Live now uses OpenAI's `gpt-live-1.2` by default. A Billy that has GPT-Live 1.1 saved in Voice & AI keeps using it until you pick 1.2. With GPT-Live 1.2, Turn Detection Eagerness is shown for GPT-Live too and sets how quickly Billy answers (sent as its speech eagerness); earlier GPT-Live models keep their own timing. Turn Detection Eagerness is now a slider (Patient, Balanced, Snappy) beside Listening sounds. Without a saved choice it is Balanced (`medium`), as the settings page already showed; Billy used Snappy (`high`) until now.
- **Newer Reasoning Models and Reasoning Effort**: GPT-Live's reasoning model can also be GPT-6.2 Sol or GPT-6.3 Astra; GPT-6 Luna stays the default and GPT-6 Sol stays selectable. A new Reasoning effort slider (`LIVE_REASONING_EFFORT`: low, medium or high) sets how long that model thinks before answering a request. It is Low by default, as for web search, so spoken answers come back sooner.
- **More GPT-Live Voices**: Ten more of OpenAI's GPT-Live voices can be chosen for a persona: Yomna and Nader (Egyptian Arabic), Aabha (Indian English), Senda and Lino (Spanish from Spain), Sandeul (Korean), Bailin and Tanyang (Mandarin Chinese), and Yaz and Orkun (Turkish). The voice help links to OpenAI's list of voices by language and accent and to its guide to prompting GPT-Live for languages and accents.

### Changed

- **Realtime Model End Dates**: The OpenAI Realtime model list marks the models OpenAI retires: `gpt-realtime` and `gpt-realtime-mini` end in January 2027, `gpt-realtime-2` in June 2027. They stay selectable until then.
- **Persona Settings on Other Devices**: On a device other than the fish, such as the phone, a wake-up sound's Play button plays it in the browser, so you can hear it without lifting the handset, and Mouth Articulation is no longer shown because there is no mouth to move. The fish still plays the preview itself, moving its mouth.

### Fixed

- **Home Assistant Commands Handled Locally**: With the assistant left on "Preferred in Home Assistant", Billy skipped that assistant's "Prefer handling commands locally", so every command went to its language model, which could refuse things the built-in assistant does at once (such as setting a light's colour). Billy now asks the built-in assistant first, as Assist does, and the preferred assistant answers what it does not understand. Billy also phrases light colours and brightness the way the built-in assistant understands them, and no longer takes one refused request as proof that a device can do nothing else.
- **Audio Devices After Moving USB Ports or Restoring an Image**: A microphone or speaker saved by USB port stopped Billy from starting once it was in another port, for example after using an SD card image in another build. When the saved port no longer matches and there is exactly one USB microphone (or speaker), Billy now uses it and logs a warning; selecting it in Audio settings saves the new port. With several USB devices Billy still asks you to choose instead of guessing.
- **Wi-Fi Setup After a Reset**: Resetting the general settings also erased which setup hotspot the installation uses, so a device set up with the newer one opened the old `Billy_Bassistant` hotspot and could be hard to reach. A reset now keeps the setup hotspot (`WIFI_ONBOARDING_MODE`), the hardware (`BILLY_DEVICE`) and the audio devices fixed by device software. Afterwards the normal web interface starts, with its Wi-Fi setup, instead of only the recovery page until `.env` was saved there.
- **Backups Erased by a Reset**: Resetting the general settings left the automatic backups of `.env` in place, where old API keys and passwords could still be read through recovery. The reset now deletes them too, so earlier settings cannot be restored afterwards.
- **Percent Signs in Personas**: A persona whose name, instructions, backstory or wake-up phrase contained a `%` (such as "50% off") could not be saved. It now saves and reads back as typed. An uploaded persona file written by hand with a single `%` is made readable instead of breaking the persona, and an upload that is not a valid persona file is refused without replacing the current persona.

---

## [2.9.1] — 2026-12-06

### Added

- **GPT-Live 1.1**: GPT-Live now uses OpenAI's `gpt-live-1.1` by default, which transcribes speech more accurately and keeps a more consistent accent across languages. OpenAI retires `gpt-live-1` on June 1, 2027; it stays selectable in Voice & AI until then (marked deprecated), and a Billy that has it saved keeps using it until you pick GPT-Live 1.1.

### Changed

- **Home Assistant Assist Conversations**: As with the AI voice providers, Billy listens again after every answer, not only when Home Assistant asks a follow-up question, so you can keep talking; the conversation ends when you stay quiet.
- **Device Colours**: Device software can give the web interface its own page background: six colours in `theme/theme.json` (`"background"`) replace the ocean gradient and a palette (`"palette"`) recolours buttons, selections, toggles, menus and the other accents while each keeps its meaning. Only colours can be changed. The fish looks as before, and older Billy versions ignore both settings.
- **Faster Web Search**: Billy's web search asks its model for a quick answer (low reasoning effort), so spoken answers come back sooner. `WEB_SEARCH_REASONING_EFFORT` in `.env` changes it; empty keeps the model's default. With GPT-Live, a lookup that takes longer than a few seconds is noted for the voice, so Billy says it takes a moment if you speak meanwhile, and after six seconds of silence he says so by himself, once.

### Fixed

- **Device Name During Updates**: Progress messages while updating or repairing software, and the recovery page, said "Billy" on a device with another name. They now use the device's own name.
- **Shifting Page**: The web interface moved sideways when switching between a short and a long page, such as Settings → Software and Device. The scrollbar's space is now always reserved, and choosing a settings category always starts at the top of the page instead of slightly below it.
- **Answers Lost After a Long Reply**: With OpenAI Realtime, an answer that started right after one of Billy's longer replies could be taken for his own echo and thrown away, leaving the conversation silent until you spoke again or hung up. Speech that starts after Billy has finished now always counts as your turn.
- **Asking for the News**: Asking for "the news" without a topic found no headlines with the default Google News source, so Billy fell back to a much slower web search. It now reads Google News' top stories. A topic none of your sources covers (such as general news with only the release feed left) is reported as such, so Billy searches the web straight away instead of reading out an unrelated feed; the same goes for weather and sports.
- **Wi-Fi Setup on Older Installations**: A Billy first installed before 2.9.0 kept running that version's Wi-Fi check after updating, so its setup hotspot kept the old name instead of the device's own. The check now runs from the installed release (falling back to the old script when that release cannot), as does the setup button.

---

## [2.9.0] — 2026-11-16

### Added

- **Home Assistant Assist** (Beta): A new voice provider that turns Billy into a Home Assistant voice satellite. Billy is the speaker and microphone; Home Assistant's own Assist pipeline hears you, answers and speaks, which can run fully locally and needs no AI provider key. Home Assistant finds Billy by itself (add it through the ESPHome integration) and shows it as "<hostname> by ThingsFromThom" with Billy's version. It can only be chosen once a Home Assistant token is set.
  - **Starting a question**: Billy's button and his own wake word start a question, without the wake-up sound. Billy tells Home Assistant his wake word, so its voice assistant setup can finish its wake-word step. Billy listens again when Home Assistant asks a follow-up question.
  - **Announcements**: `assist_satellite.announce` plays straight away on the fish. A device that rings first (such as a phone) rings and plays the announcement once it is picked up.
  - **Encryption**: Home Assistant sets an encryption key when it adds Billy; from then on unencrypted connections are refused. The key is kept outside `.env`, so saving settings never erases it. Home Assistant settings has a Voice satellite section with the port (`HA_SATELLITE_PORT`, default 6053) and options to show or reset the key.
  - **What is not used**: Personas, Profiles, the Library and asking for songs need Billy's own AI, so their pages show a notice instead while Home Assistant does the talking. Songs started from Home Assistant or MQTT, and Song mode, still play. The MQTT Say and Mood entities are unavailable in this mode, and come back when another voice provider is chosen.
- **Billy's Name Everywhere**: The web interface, recovery page, Wi-Fi setup and Home Assistant now call Billy by his hostname, as the header already did, so a renamed Billy reads right everywhere. The product name, setup hotspot name, persona presets and images (status logo, loading image, favicon) can be themed with a `theme/theme.json`; anything left out stays Billy's.
- **Fallback Voice for a Persona**: A persona with a voice only GPT-Live has (such as Nira or Flitz) can pick a fallback voice. When another provider is used — OpenAI Realtime, or when GPT-Live is not available — the persona speaks with that voice instead of the provider's default. The field only appears for such a voice.
- **Custom GPT-Live Voices**: Voices made with OpenAI's custom voices (from a description or a recording) can be added in the Custom voices section of Voice & AI with a name, their voice ID, an optional accent and an optional description. **Create from description** makes a new voice there through OpenAI's API, with the saved key. They appear in every persona's voice list, and wake-up clips are recorded in them too; GPT-Live gets the voice by its ID, with its description and accent in the instructions. Voices made from a description only work with GPT-Live, so give those personas a fallback voice.
- **More GPT-Live Voices**: Calandria, Compas, Destello, Halo, Hornero, Luciernaga and Pearl, from OpenAI's current list.
- **GPT-Live Conversation Style**: With GPT-Live, Voice & AI settings offer Listening sounds (off, occasional, frequent: short "mm-hm" sounds while you talk) and Ignore background talk (Billy only responds when spoken to, not to a TV, music or people nearby). Defaults: occasional, on. Settings in `.env`: `LIVE_BACKCHANNELS`, `LIVE_IGNORE_BACKGROUND`. How much Billy says follows the persona's Talkative trait.
- **Extra Software From a File** (Beta): Software → System components → View component details can install extra software from a single file. It is kept apart from Billy's own software, so software updates keep it; the previous version is kept as well.

### Changed

- **Create New Persona**: The name field sits right above Create Persona, which stays disabled until a name is filled in; Enter creates the persona.
- **Voice & AI Settings**: Grouped in sections: provider and models, Custom voices (GPT-Live only) and Conversation, which holds the conversation toggles and sliders. Toggles stay level when a label wraps onto two lines.
- **GPT-Live Turn-Taking**: Billy follows OpenAI's GPT-Live prompting guidance more closely: he stops at once when you say stop or wait or correct him, does not pick up an answer you replaced, and leaves you room to think instead of finishing your sentences. Messages sent by the app (an MQTT "say" prompt, the opening of a conversation or a generated clip) are no longer presented to the model as words you said.

### Fixed

- **Persona Voice of Another Provider**: Saving a persona while another provider is selected no longer replaces its voice with the first voice of the list.
- **Microphone Gain Without a USB Microphone**: The Audio page no longer reports an error when there is no USB microphone with an adjustable gain; the gain slider is shown as unavailable instead.
- **Tooltips Near the Save Bar**: A tooltip near the bottom of a settings page now opens above the save bar instead of behind it.

---

## [2.8.0] — 2026-11-04

### Added

- **Billy Blitzkopf**: A new persona preset — a theatrical mad German scientist fish. ( using one of the new GPT-live voices )
- **Voice Documentation Links**: The Voice field in the persona editor has a tooltip that links to the voice list of the selected AI provider (OpenAI Realtime, GPT-Live or xAI); the link follows the provider when you switch. The GPT-Live voice setting links to OpenAI's voice options as well.
- **Several Billys on One MQTT Broker**: `MQTT_DEVICE_ID` in `.env` sets the topic prefix and Home Assistant device name, so each Billy appears as its own device. The default `billy` keeps the existing topics and entities; `auto` uses the hostname.
- **Optional Bluetooth Calls Component (Bookworm)**: On Raspberry Pi OS Bookworm, Software → System components offers Bluetooth calls: PipeWire 1.4 and WirePlumber 0.5 from Debian bookworm-backports, for answering calls with Billy's button and Billy's own ringtones without an OS upgrade. It is only installed when you choose Install; it never touches other packages, and the Raspberry Pi restarts to finish.
- **Design System Documentation**: `docs/design-system.md` describes the web interface's colours, typography and components, and `docs/design-system.html` previews every component.
- **Groundwork for Other Hardware** (Beta): `BILLY_DEVICE` in `.env` selects the hardware Billy runs on (default `fish`, the Big Mouth Billy Bass). Other hardware can add its own settings, hide settings that do not apply to it and install its own system component under Software; the fish is unchanged.
- **Ringing for Bluetooth Calls**: While a connected phone rings, Billy rings and his status LED blinks blue; press his button to answer. The ringtone repeats every two seconds until the call is answered, declined or missed. Choose what plays with a three-stop slider in Bluetooth settings (`BLUETOOTH_RINGTONE` in `.env`): silent, Billy's ringtones, or the phone's own ringtone. Billy's ringtones work like the wake-up sounds: generate one in the current persona's voice, upload your own audio file, play, or remove one; each call picks one at random. Five built-in ringtones are included, and Restore Defaults brings back any you removed. Billy the fish only. Answering with the button and Billy's own ringtones need PipeWire 1.4 or newer: included in Raspberry Pi OS Trixie, and available on Bookworm as the optional Bluetooth calls component. Without it the phone's ringtone plays through Billy and calls are answered on the phone, as before.

### Changed

- **Web Interface Styling**: Colours, form fields, buttons, cards, menus and icon sizes now follow one design system across all pages, so settings, personas, profiles, songs and the library look and behave the same.
- **Device Settings**: The Hardware category is now called Device.
- **Interruption Settings**: Interruption sensitivity sits above the interruption toggle, and the toggle's tooltip explains what it does with GPT-Live (the microphone stays open while Billy talks).
- **Bluetooth Settings Layout**: Bluetooth settings show your devices and the new ringtones as two separate cards.
- **Notifications Above Dialogs**: Notifications now appear on top of an open dialog instead of behind it.

### Fixed

- **Bluetooth on Newer Raspberry Pi OS**: Media playback and calls failed straight away on Raspberry Pi OS Trixie (PipeWire 1.4) with "sndfile: failed to open audio file". Billy now detects the newer PipeWire and streams the audio correctly; Bookworm works as before.
- **Ringing Bluetooth Calls**: An incoming call that is still ringing no longer takes the audio over from the assistant; Billy switches over once the call is answered. With the phone's own ringtone chosen, Billy plays it while the call rings.
- **Hanging Up Bluetooth Calls**: Ending a call failed on some phones ("No single active phone call") because their calls were listed under the phone instead of at the top level. Billy now finds the call either way.
- **Audio Device Selection**: A device whose name matches the configured microphone or speaker exactly is now preferred over another device whose name merely contains it.
- **Speaker Test**: The speaker test stayed silent for speakers that are configured by ALSA device name instead of card number.
- **Answering Bluetooth Calls with the Button**: Pressing Billy's button while the phone rang tried to resume earlier paused music instead ("Bluetooth button: No such interface"). The button now answers the call.
- **Settings Navigation**: Choosing a settings category while the page was still loading sometimes reloaded the whole page. Categories now always switch in place, also when loading part of the settings fails.

---

## [2.7.0] — 2026-10-27

### Added

- **GPT-Live**: An optional OpenAI provider for continuous voice conversations, with separate voice and reasoning/tool models, provider-specific settings and an expanded voice catalog including Ballad. Wake-up clips and MQTT `say` announcements can use the selected persona's Live voice. Clip generation is experimental; failed or oversized recordings are not played or saved over existing clips. Profile changes refresh the Live session and selected voice. OpenAI Realtime and xAI remain available.
- **Live Subtitles & Transcripts**: The CC button opens a GPT-Live subtitle panel that grows with its content and retains each speaker's latest turn until their next turn. Fullscreen shows the complete current-session transcript and lets you scroll back while the conversation continues. At Info or Verbose, the complete transcript is logged once at session end.
- **Bluetooth Audio**: Play music and take hands-free calls through Billy, with moving lips and call echo cancellation. Pair devices in Settings, select their cards to connect or disconnect, and optionally enable Auto-connect per device. Switching devices disconnects the current device first. Billy's physical button controls playback and calls; double-tap during media playback to return to the AI assistant. Pulsing blue indicates music, steady blue indicates a call, and the idle pulse is green. AI audio yields to Bluetooth while it uses the hardware.
- **Recovery & Repair**: Reinstall the current version, restore a saved previous version, recover a working configuration, or repair required system components from the web interface. Repair, Edit Configuration and Reset have separate sections; reset options start collapsed. The `.env` editor validates changes and detects conflicting edits. An independent recovery screen remains available if the application cannot start. Software recovery preserves settings, profiles and memories; it does not roll back system packages or upgrade Raspberry Pi OS.
- **Automated Quality Checks**: Added Python and UI regressions for audio, Bluetooth, providers, updates and recovery, plus ARM64 dependency-installation checks for Python 3.11 and 3.13.

### Changed

- **Software Updates**: Choose Stable, Release Candidate or Beta with the minimum-stability slider. Releases use separate Python environments with locked dependencies and startup checks before activation, with fallback when checks fail. Application settings are validated by the selected release. Update offers follow the chosen stability level and remove deleted tags after a successful remote refresh. The previous Release Candidate preference is preserved. The requirements-installation step used by older updaters now constrains dependencies to the tested release versions on Python 3.11 and 3.13; their separate openWakeWord workaround remains an exception.
- **Web Interface**: The responsive header uses the device hostname, displays live activity and Bluetooth status, and groups subtitles, Debug, Settings and power controls. Delayed hover labels clarify profile, memory and song actions. Reusable Beta, Deprecated and Update available badges open further information, including the matching GitHub release when available. Software controls and release notes are more compact, camera controls share a row when space allows, and profile mood data refreshes independently of live activity updates.
- **Debug & Diagnostics**: Choose Billy, Web interface, Bluetooth or All services; Bluetooth includes PipeWire and WirePlumber. Logs stream while Debug is open, with white text and yellow controls, and Clear view only clears the display. Successful health and log polling stays out of the journal; other successful HTTP requests require Verbose. Microphone diagnostics report capture loss separately from delivery timing and limit repeated warnings. Startup and recovery issues use a warning badge on Debug, with details inside the panel instead of a persistent notification banner. Confirmed system-component problems link directly to Software. Temporary notifications appear below the header, and persona catalog loading is grouped into one log entry.
- **Application Layout**: Assistant and web application code now live under `application/`, with explicit provider initialization and separate bootstrap/recovery code. Stable root launchers preserve the service-file paths used by 2.6.0 and earlier installations. Settings and user data keep their existing locations; `current-source` identifies the selected source tree for development.
- **Library**: Internal Knowledge appears first. External Knowledge starts collapsed and has an independently expandable deprecation notice.
- **Settings**: A category menu on the left opens the selected settings on the right; on mobile, the menu and editor use a back button. Unsaved changes are retained while navigating and saved together. Each category has its own URL (for example `/settings/network`) for bookmarks and browser history. Software has a right-aligned component-details button; its expandable list shows each system package's status and installed version, and keeps its open/closed state during live updates.
- **Wi-Fi Setup**: The setup dialog guides you in three steps (choose a network, enter the password, connect) and works better on a phone; The setup hotspot opens Network settings directly, with Edit connection shown prominently until Wi-Fi is set up. Switching to another network, or saving a network after holding the button for 10 seconds, restarts Billy to join it, because the Raspberry Pi's Wi-Fi chip cannot join a new network until it restarts; other saved networks remain available as a fallback.

### Fixed

- **Microphone & Playback Reliability**: Reduced audio dropouts and stale-audio buildup with improved capture buffering, bounded queues and more reliable playback cleanup. Microphone startup reports a failure for the selected device instead of silently switching to a different one. Missing microphone and speaker messages explain how to check USB connections and reselect the device in Audio settings, including after restoring an older SD card image.
- **Session Cleanup**: An older session finishing late can no longer stop audio or reset state owned by its successor. Shutdown waits are bounded so stopping or restarting Billy can finish when audio or transport cleanup stalls. MQTT startup and shutdown are coordinated to avoid reconnect races and errors when stopping before its worker thread has started.
- **Wi-Fi Setup Hotspot**: After a Wi-Fi reset, Billy joins the saved network straight away instead of reopening the setup hotspot when joining takes longer than usual, and the hotspot no longer starts by itself when the home network drops out.
- **Changing the Hostname**: Changing Device Hostname in Network settings left the old name in `/etc/hosts`, so Billy no longer recognised his own name. Every system command he ran afterwards logged "sudo: unable to resolve host", and that warning could show up in Wi-Fi error messages. The new name is now written to `/etc/hosts` as well, and a device that was renamed before updating is repaired automatically when the web interface starts.
- **Profile Selection**: Voice identification asks for clarification when a name resembles an existing profile before creating another one. The web interface shows the newly active profile without reloading the page.
- **Older Installation Compatibility**: Optional SPI status LED dependencies are loaded only when needed; an unavailable LED backend no longer prevents Billy from starting. The first assistant start after upgrading from a pre-workaround version automatically migrates an installed older openWakeWord to the hashed 0.6.0 package before loading the assistant, without resolving the unsupported Python 3.13 TFLite dependency. Failed migrations keep the web interface and recovery available for a retry.

### Deprecated

- **External Knowledge**: Configured external feeds remain available, but are planned for removal in a future release. The Web search tool is now recommended for up-to-date information.

### Removed

- **Unused Replay Tool**: Removed the obsolete `test/replay.py` development script.

---

## [2.6.0] — 2026-09-27

### Added
- **Web Search**: Billy can look something up online when the answer is newer than his training, or when you ask him to check. Off by default — each search is billed separately by OpenAI (currently $0.01) — and switched on under Web search in API Settings. OpenAI builds only.
- **Home Assistant Assistant Picker**: Billy now follows whichever assistant is preferred in Home Assistant instead of always reaching its built-in one, which only understands set phrases. Home Assistant Settings gained an Assistant field to pick a specific one.
- **Current Time**: Billy knows the local date and time. Internet Settings gained a Timezone field — a searchable dropdown that filters as you type — and a live clock read from the device, so a Pi whose clock never synced shows as wrong rather than looking right.
- **Local IP Address**: Internet Settings and the Wi-Fi setup dialog show Billy's address on the network underneath his MAC address, when he has one.
- **Fahrenheit and mph Weather**: Add `temperature_unit=fahrenheit` and/or `wind_speed_unit=mph` (also `ms`, `kn`) to an Open-Meteo source URL. Existing sources keep Celsius and km/h.

### Changed
- **Where Billy Looks Things Up**: Lookups follow one order — uploaded files, configured feeds, then web search — and each step is skipped when its own topics do not match. Both tools tell the model which topics they cover, and an empty step hands the question to the next.
- **Faster Page Loads**: The settings page opens with a single request for everything it needs instead of a dozen separate ones, gathered in parallel so it takes about as long as the slowest part rather than all of them added up. It also no longer asks for the audio device names up to seven times per visit, sets up the audio controls twice, or refetches configuration it already has, and the configuration endpoint no longer reloads Billy's settings module on every request.
- **Interruption Sensitivity**: Now a three-stop slider with the chosen level named underneath, instead of a dropdown.
- **Internet Settings on a Phone**: Device Hostname and Web UI Port each take the full width on a narrow screen instead of sharing a row.

### Fixed
- **Voice Interruption**: Speaking over Billy now works for as long as he is talking, not just the first second or two, and a short interruption is no longer discarded as echo. He also no longer cuts himself off on his own first words, and a successful interruption no longer leaves the session silent. Interrupting a reply that gpt-realtime-2.x split into several spoken parts used to end the session with an API error, because the heard position was reported against the wrong part.
- **Billy Answering His Own Voice**: His own speech could come back through the microphone as a new user turn — repeating an answer, replying to himself, or taking offence at himself. A committed turn is now judged by whether it was captured while he was audible, however the provider reported it.
- **Billy Accusing You of Interrupting**: An interruption Billy started to act on and then dropped as echo still marked the next turn as an interruption, so he answered a perfectly normal question with "you're interrupting me again". The mark is now cleared with the rest of the abandoned interruption.
- **Motors Dead After a Restart**: The web interface claimed Billy's motor pins the moment it started — one of its modules reached the motor code indirectly — and held them for as long as it ran, so Billy could never take them and moved nothing. It no longer touches them outside a motor test. Two smaller faults in the same area are fixed too: a failed claim could leave a pin held by Billy's own process, and he spent 14 seconds waiting before giving up on motors for the rest of the session. He now waits about a second, starts up regardless, and enables the motors as soon as the pins are free.
- **Billy Explaining His Own Plumbing**: A failed news, weather or sports lookup quoted the raw tool error back at the user, and with no sources configured he called the tool anyway. He now answers as himself, and the tool is withheld entirely when nothing is configured.
- **Billy Reading Out Coordinates**: A weather source carrying its own latitude and longitude was announced as "Weather for 42.6768, -71.4245". The location is left out when there is no name for it, and asking about a named place looks up that place again.
- **Billy Saying "conversation_state" Out Loud**: The instructions described the silent end-of-turn call as something every response "must end with", so the model sometimes read the name aloud.
- **Billy Going Silent Instead of Answering** (gpt-realtime-2.x): The 2.x models speak a separate "commentary" line before the answer itself, which sounded like Billy answering twice — and sometimes the turn ended there, leaving him saying "let me check that for you" and nothing else. Worse, a turn could end with no speech at all: he would look something up, get the answer back, and simply never say it. The prompt now asks for one spoken block, a turn that goes silent while a lookup's answer is still unspoken is asked for that answer, and the reply that reads a lookup back is given no tools to hide behind, so speaking is the only thing left for it to do.
- **Billy Getting Annoyed at Himself**: Being interrupted makes Billy irritable, and irritability only fades by four points an hour, so a run of them left him short-tempered for the rest of the evening — including runs made up of his own voice coming back through the microphone. An interruption now only counts towards his mood once the speech behind it has been confirmed as the user's, and the first time he is cut off in a conversation is let go: it takes a second interruption before he takes it personally.
- **Billy Answering Twice** (gpt-realtime-2.x): Asked one question, Billy sometimes answered it, then answered it again in different words — at worst four goodbyes in a row over the top of each other. Any short reply was being mistaken for an unfinished opening line, because the 2.x models label a one-sentence answer the same way they label "let me check that for you", and Billy was then asked for an answer he had already given. He is now asked again only when a lookup has handed him something and he said nothing at all, and that request is for one spoken reply rather than any number.
- **Billy Answering His Own Instructions**: The notes that tell Billy what to do next — read this lookup back, confirm this change, say the answer you never gave — were handed to him as if you had spoken them, so he sometimes answered them out loud ("you said something about the turn not being answered") and kept referring back to them turns later. They now reach him as guidance for that one reply and leave nothing behind in the conversation. A failed feed lookup that should have fallen back to a web search was also being told to search with the search tool withheld, and a failed camera capture asked for two replies at once.
- **Spoken Parts Run Together** (gpt-realtime-2.x): A 2.x reply can arrive as several parts. They were joined without a separator in the saved transcript and the follow-up heuristic, and a part that arrived without streaming text was dropped entirely.
- **Restarting From the Web UI**: Restart was slow and could hang on "waiting for reconnect" for good. The web interface waited for Billy to stop and start again before restarting itself; both are now handed to systemd together and come back in parallel. The page that watches for the interface to return also stopped polling entirely whenever a health check hung mid-restart, which is what left the overlay up — it now gives each check a deadline and always schedules the next one. It also no longer reloads while Billy is still starting: he was counted as up the moment his process was launched, seconds before he could do anything, and now reports for himself when he is actually ready.

---

## [2.5.1] — 2026-09-20

### Added
- **Wi-Fi MAC Address**: Show Billy's wireless interface address in Internet Settings and the Wi-Fi setup dialog, even when disconnected.
- **Button Wi-Fi Setup**: Hold the physical button for 10 seconds to force the Billy_Bassistant setup access point open. The status LED blinks cyan while opening and pulses cyan during setup.
- **gpt-realtime-2.1 Support**: Added `gpt-realtime-2.1` and `gpt-realtime-2.1-mini` to the OpenAI Realtime API Model dropdown in API Settings. Both are included in the conversation-state-enabled model set.

### Changed
- **Wi-Fi Saving**: Connect to the saved network and exit setup mode without rebooting Billy.
- **Default OpenAI Model**: `gpt-realtime-2.1-mini` is now the default when `OPENAI_MODEL` is not set. It costs the same as `gpt-realtime-mini` but adds reasoning and better tool use. Builds with a model saved in `.env` keep their selection.
- **Model Labels**: Updated the model dropdown labels and help tooltip to reflect the new lineup.
- **Deprecated gpt-4o-mini-realtime-preview**: The model is now marked deprecated and can no longer be selected in the Web UI. Builds already configured with it keep using it until another model is picked.

### Fixed
- **Song Stem Uploads on Python 3.13**: Uploading an audio file that needed converting failed with "No module named 'pyaudioop'". Python 3.13 removed `audioop` from the standard library, and pydub needs it to change sample rate, channels or sample width. Conversion now calls ffmpeg directly in a single pass instead of going through pydub, so it no longer depends on a removed module and works on any Python version. ffmpeg missing or refusing a file is now reported as such. Note that ffmpeg must be installed — it is part of the README's prerequisites and is not installed automatically.
- **Silent Song Upload Failures**: The song editor announced "saved successfully" even when a stem upload had failed, so the file appeared to vanish on reload. A failed upload is now reported, naming the files that did not upload and distinguishing them from the song metadata, which did save.

## [2.5.0] — 2026-09-02

### Added
- **Custom Song Manager Improvements**: A full waveform-based editor and several quality-of-life features for managing custom songs
  - Interactive waveform timeline for Head/Tail/Mouth Mute moves, replacing the plain text fields — click to add, drag to move/resize, double-click to remove, overlapping markers merge automatically
  - Seamless stem switching (Vocals/Full Mix/Drums) while previewing, without interrupting playback
  - Read-only drum RMS reference with a live Tail Threshold line for Auto tail mode
  - Per-song Enable/Disable, so Billy can skip a song without deleting it
  - Download/Upload Song as a zip bundle
  - Per-song LED Color, supports Rainbow/Solid/Off
  - Folder Name field shows the song's storage folder next to its Display Title, auto-generated as you type when creating a new song
  - Audio uploads now accept MP3 and M4A alongside WAV, automatically transcoded to the 16-bit PCM/stereo/24kHz format playback needs; non-standard WAV exports (e.g. 32-bit float from a DAW) are normalized the same way
- **Show Tooltips Setting**: Added an Advanced Settings toggle to hide the (?) help icons throughout the Web UI.
- **Profile ID Field**: User Profiles now shows a read-only Profile ID (the profile's internal storage name) next to Display Name, with the rename control moved there from the profile list.
- **Mouth Boost Setting**: Added a Hardware Settings slider (1x-2.5x) that boosts mouth motor power during speech and songs, to compensate for mechanical variability between units (e.g. a stiffer, not-yet-broken-in mouth mechanism).

### Changed
- **iOS-style Toggles**: Replaced Enabled/Disabled dropdowns and checkboxes with a consistent iOS-style switch across Advanced Settings, Wake-word, AEC, Mood, Mic Timeout Tail Flap, and the song editor.
- **Status LED Brightness**: 0% brightness now turns the status LED off entirely, replacing the separate Status LED Enabled toggle.
- **Mouth Articulation Curve**: Rebalanced the articulation intensity scale, since the old curve only felt right because of the timer bug fixed below.

### Fixed
- **Song Manager Improvements**:
  - Automatic drum-driven tail flaps stopped working after the first song played since a restart
  - A song session that couldn't be stopped in time (e.g. rapid button presses) could keep running and corrupt or interrupt the next song
- **Mouth Flap Jitter on Sustained Loud Audio**: A stale timer could cut a flap short mid-hold, causing visible jitter on sustained loud audio.
- **Guest Profile Deletion**: The Guest profile could previously be deleted from the profile list; it's now protected in the Web UI and API.
- **Empty API Key error**: Now playing the audible error message when there is no api key set
---

## [2.4.0] — 2026-08-11

### Added
- **Profile-based Mood System**: Added a persistent per-profile mood system with continuous mood axes, derived mood presets, natural mood events, time-based decay, short-term mood memory and momentum, manual mood setting tools, and profile-page mood visibility.
- **Mood-aware Wake-up Sounds**: Added mood tags for persona wake-up sounds so Billy can choose activation clips that match the current mood.
- **Mood Intensity Levels**: Added three mood-intensity tiers (subtle, noticeable, strong) derived from how far the current mood has drifted from neutral, so how strongly mood colors delivery now scales with the mood itself instead of being uniform.
- **Live Mood Token Cost Toggle**: Added a "Live mood in responses" setting in API Settings so mood can still be tracked and published (MQTT, `get_mood`/`set_mood`) without spending realtime API tokens folding it into the model's instructions when disabled.
- **Wake-up Sound Idea Generation**: Added AI-assisted wake-up sound idea generation from persona context, including short phrases, phonetic sounds, mixed sound-plus-phrase cues, automatic persona saving, duplicate filtering, and mood tag assignment.
- **Mood-influenced Wake-up Voice Generation**: Wake-up clip generation now passes selected moods into the voice generation instructions so generated audio delivery can match the assigned mood.
- **Conversation Mood Events**: Conversation state can now report mood events, allowing ordinary turns to nudge Billy's temporary mood without requiring explicit `set_mood` calls.
- **Natural Voice Interruption**: Added full-duplex voice interruption using WebRTC AEC3 with noise suppression, automatic gain control, hardware-latency reporting and Billy's exact speaker PCM as the echo reference. Provider VAD, adaptive post-AEC energy and a standalone WebRTC voice detector jointly confirm speech without pausing or stuttering playback.
- **Interruption LED Feedback**: Added a short orange status LED blink when voice or button input interrupts Billy. Listening-state updates are retained underneath the animation, so the LED changes to green immediately after the interruption indication finishes.
- **ARM64 AEC Wheel Builds**: Added a release workflow that builds and verifies native `aec-audio-processing` wheels for Python 3.11 through 3.13. Normal installs and Web UI upgrades on 64-bit Raspberry Pi OS now select those published wheels automatically instead of compiling WebRTC locally.
- **Optional Timeout Tail Flap**: Added an Audio setting for tail movement during the microphone silence countdown. It defaults to enabled, can be disabled by the user, and its movement is excluded from microphone activity detection.

### Changed
- **Timeout Entry**: Billy now retracts his head and ignores the resulting motor noise before starting the microphone timeout.
- **Wake-word Log Noise**: Suppressed ONNX Runtime's harmless Raspberry Pi DRM/GPU device-discovery warning during CPU-based openWakeWord initialization while preserving other native and Python errors.
- **Timeout LED Countdown**: The listening timeout now blinks at a steady 500 ms on / 500 ms off cadence, transitioning from green through amber to red as the configured timeout approaches. Its phase begins with the countdown, identical LED frames are no longer rewritten between transitions, and full red is held briefly before expiry so the endpoint remains visible.
- **Interrupted Conversation Context**: OpenAI WebSocket sessions now truncate the unheard tail of interrupted assistant audio so subsequent turns do not resume content the user never heard.
- **Realtime Session Startup**: User/profile/persona context now preloads before opening the realtime session, avoiding an unnecessary default-persona session update on cold start.
- **Realtime Prompt Size**: Trimmed duplicated tool-routing instructions from the realtime prompt while keeping detailed behavior in tool schemas.
- **Python Version Guidance**: Updated project setup guidance to use the system Python on Raspberry Pi OS, including an explicit `openwakeword 0.6.0` manual-install workaround when `pip` resolves `openwakeword` down to `0.4.x` on Python `3.13`.
- **Raspberry Pi Camera Compatibility**: Updated camera detection and capture to use the current `rpicam-still` command with automatic fallback to the legacy `libcamera-still` command, while preserving USB webcam support through FFmpeg and V4L2.

### Fixed
- **Settings Dropdown Persistence**: Fixed boolean Enabled/Disabled dropdowns falling back to Disabled when settings were saved.
- **Duplicate Tool Responses**: Reduced repeated acknowledgement of tool results during silent/no-input periods.
- **Software Update Dependency Drift**: Web UI software updates and simulated reinstalls now automatically reapply the `openwakeword 0.6.0` workaround after reinstalling `requirements.txt`, preventing Raspberry Pi systems from regressing back to `openwakeword 0.4.x`.
- **Microphone Timeout Motor Feedback**: Prevented Billy's own timeout tail movement from repeatedly resetting the microphone silence countdown.
- **Duplicate `.env` Settings**: Saving a setting that already exists as a commented-out `.env` line now replaces it in place instead of appending a second, active duplicate line below it.
- **Physical Button Interrupt Handoff**: Reworked the button-press handoff to reject provider speech that begins while speaker tail/room echo is still settling, so post-button speech reliably starts a fresh, trusted user turn instead of being merged with leftover echo or silently dropped.
- **Barge-in Turn Validation**: A user turn that lands in the same provider item as a released stale speech segment, or a short interruption that ends before a post-confirmation tail can be captured, is no longer discarded outright — it is now judged on its own audio evidence instead of inheriting an earlier moment's echo tag.
- **Assistant State Could Wedge on a Stalled Playback Queue**: Bounded the wait for queued audio to finish draining after a response completes, so a stalled queue can no longer leave the assistant permanently "speaking" with no other way to clear it.
- **Follow-up Decision Leaking Between Turns**: A response that never called the follow-up tool (for example because a barge-in cut it off mid-call) could inherit an earlier turn's answer and end the session immediately instead of falling back to the normal follow-up heuristic.
- **Truncated Tool Call Corrupting Follow-up Decision**: A `conversation_state` call cut off mid-stream by a barge-in produced malformed arguments that were silently treated as "no follow-up expected" instead of falling back to the heuristic.

---

## [2.3.2] — 2026-07-14

### Added
- **Expanded xAI Voice Roster**: Added all 21 new multilingual flagship Grok voices alongside the five upgraded original voices. The Web UI now exposes the complete built-in xAI voice lineup when xAI is selected.

### Fixed
- **Initial Persona Voice Selection**: Fixed the personas page selecting the provider's first voice instead of the saved voice when it first loads.
- **Provider-Specific Persona Voices**: Fixed the persona voice dropdown retaining OpenAI voices after switching the configured realtime provider to xAI.

---

## [2.3.1] — 2026-07-12

### Fixed
- **Motor Test Reliability**: Fixed Web UI motor testing so mouth, head, and tail tests all trigger correctly again after recent Web UI changes.

---

## [2.3.0] — 2026-07-11

### Added
- **openWakeWord Wake-word Support**: Added `openwakeword` as a local wake-word backend with ONNX wake-word model selection from `wakewords/`.
- **Grok Realtime Support**: Added `xAI` as a Realtime API provider option with support for Grok voice models in Billy's runtime and Web UI settings.
- **Grok Model Selection**: Added an `xAI Model` dropdown so Grok voice-capable models can be selected directly from the Web UI.
- **Unified Wi-Fi Settings**: Added Wi-Fi country, network scan, manual SSID entry, and save flow inside the main Billy Web UI.
- **Unified Captive Onboarding**: Added NetworkManager-managed open hotspot captive-portal-style for onboarding while preserving the legacy `wifi_setup.py` flow for existing builds through .env variable based mode selection. `WIFI_ONBOARDING_MODE=unified` Default: `WIFI_ONBOARDING_MODE=legacy`
- **Dedicated Wi-Fi Setup Modal**: Added a dedicated Wi-Fi setup modal for the unified onboarding flow, separate from the main settings save flow.
- **Status LED Support**: Added optional WS2812B status LED support with configurable enablement, backend, pin/count, brightness, DMA/PWM channel settings, and a Web UI test action.
- **Camera Rotation Setting**: Added `CAMERA_ROTATION` and Web UI rotation controls so camera preview and vision captures can be rotated in 90-degree steps.
- **Mic Test Calibration UI**: Added a live mic test readout with current RMS, rolling 10-second average RMS, and peak RMS values, plus matching visual markers inside the microphone level bar to make threshold tuning easier.
- **Mic Test Recording Playback**: Added a gated mic test recording flow so users can record and play back a short sample while testing microphone quality and speech-threshold behavior.
- **Startup Mic Pre-buffer**: Added a short microphone pre-buffer during session startup so speech captured after the wake-up sound but before the realtime connection is fully ready can still be sent once the session initializes.

### Changed
- **Generic Wake-word Uploads**: Wake-word upload flow now accepts both Porcupine `.ppn` keywords and openWakeWord `.onnx` models, stores them in `wakewords/`, and switches the selected backend automatically.
- **Wake-word Provider Settings UI**: Wake-word settings now show provider-specific controls for Porcupine and openWakeWord, including ONNX model selection and threshold configuration for openWakeWord.
- **Realtime Provider Settings**: Added a provider selector with provider-specific API key and model fields, while keeping `OpenAI` as the default unless explicitly changed.
- **Internet Settings Layout**: Moved device hostname and Web UI port into Internet Settings and renamed General Settings to API Settings.
- **Main Navigation Styling**: Moved feature navigation to footer. Simplified header navigation.
- **Mic Gain Persistence**: Added `MIC_GAIN` with a default of `max`, applies configured capture gain on startup, and saves Web UI mic gain changes to `.env`.

### Fixed
- **Session Stop Shortcut**: A double-press on the device button during an active session now ends the session immediately.
- **Mic RMS Consistency**: Shared the same local RMS calculation between the Web UI mic test and actual session mic handling, so the displayed calibration values match the threshold logic used during conversations.
- **Motor GPIO Restart Reliability**: Improved restart and cleanup behavior around motor GPIO ownership to reduce busy-pin failures after saving settings.
- **Camera Tool Looping**: Prevented camera tool responses from getting stuck in repeated tool-call loops after a scene capture.

---
---

## [2.2.3] — 2026-05-10

### Added
- **gpt-realtime-2 Support**: Added `gpt-realtime-2` to the OpenAI Realtime API Model dropdown in General Settings. The model is listed as the newest flagship option and is included in the conversation-state-enabled model set.

### Fixed
- **Audio Pitch Glitches**: Replaced FFT-based `resample()` with polyphase `resample_poly()` in the 24kHz→48kHz playback upsampling path. FFT resampling processes each audio chunk independently without phase continuity, causing audible pitch glitches at chunk boundaries during streaming playback. Polyphase filtering handles the exact 2× upsample ratio with smooth boundaries between chunks.

---

## [2.2.2] — 2026-04-21

### Fixed
 **Update Flow Stability (Web UI)**: Prevented `ModuleNotFoundError: app.sock_compat` from breaking Web UI startup paths that block update/restart actions.

## [2.2.1] — 2026-04-19

### Changed
- **Follow-up Reliability**: Improved follow-up turn handling for realtime sessions by treating valid audio-only user turns as meaningful even when provider user transcripts are unavailable.
- **Mic Timeout Behavior**: Made mic-timeout handling more robust for short/soft speech by using a more sensitive local activity pause threshold and better timeout state resets between listen windows.

### Fixed
- **Noise/Static Misclassification**: Reduced false “static/noise” classification when server VAD detects speech but local threshold crossings are low, using peak RMS and soft-speech checks.
- **Retry Budget Accounting**: Fixed follow-up retry-limit logic so meaningful audio turns reset/avoid consuming retry budget correctly instead of being counted as empty turns.
- **Session Teardown Hang Risk**: Hardened mic shutdown paths (`abort`/timeout guard) to prevent occasional hangs after `mic_timeout` stop.
- **Timeout Diagnostics**: Added clearer timeout diagnostics (start/progress/pause/end) to make mic-timeout behavior easier to trace in logs.
- **Debug Log**: Fixed debug log in the UX to append instead of overwrite and updated auto-scroll behavior so logs only auto-scroll when the `scroll-bottom` toggle is active.

---

## [2.2.0] — 2026-03-29

### Added
- **Porcupine Wake-word Support**: Added local wake-word activation using Picovoice Porcupine, including support for bundled and custom `.ppn` keyword files in `wakewords/`.
- **Wake-word UI Management**: Added Wake-word settings card with backend selection, access key input (with visibility toggle), keyword dropdown, keyword upload flow, and sensitivity control.
- **Wake-word Provider Architecture**: Introduced a pluggable wake-word provider structure (`wakeword_provider` + providers registry) to make adding future backends (for example openWakeWord) straightforward.
- **Camera Vision Tool**: Added a new `describe_scene` function-call tool so Billy can capture a fresh image from a Raspberry Pi camera (via `libcamera-still`) and describe what he sees by sending captured frames as `input_image` conversation content.
- **Camera Hardware Selection (Web UI)**: Added a `Camera Hardware` dropdown in Hardware Settings to choose between Raspberry Pi camera modules and USB webcams.
- **Camera Preview Test (Web UI)**: Added a `Test Camera` button that captures and shows a small inline preview image for the selected camera option.
- **Follow-up Retry Limit Setting**: Added `FOLLOW_UP_RETRY_LIMIT` to Web UI and config save flow with validated range `0..5` (default `1`).
- **Service Log Clear Action (Web UI)**: Added a `Clear log` action in the debug log toolbar to clear the current service logs from the UI.
- **Audio Device UX**: Added mic/speaker dropdown settings supporting stable `usbpath:` while maintaining backward compatibility with legacy name-based `.env` values. 

### Changed
- **Settings Layout**: Moved Pin Layout and Dory/Mode control into Advanced Settings to reduce clutter for default users.
- **Tool Instructions**: Updated model tool guidance to explicitly use camera vision when users ask Billy to look or describe the scene.
- **Hardware Settings Layout**: Moved microphone and speaker device dropdowns into Hardware Settings (above camera controls) for one-place hardware configuration.

---

## [2.1.1] — 2026-03-14

### Added
- **Wake-up Preview MQTT Bridge**: Added `billy/wakeup/play` MQTT topic handling so wake-up clip previews can be played by the running `billy.service` process (the GPIO owner), enabling mouth movement during preview from the Web UI.
- **Billy Berserk Persona Preset**: Added a new `billy-berserk` persona preset with an aggressive chaotic style.

### Changed
- **Wake-up Preview Routing**: Updated Web UI wake-up preview flow to prefer MQTT playback via `billy.service`, with `aplay` fallback in webconfig. This avoids importing core audio/movement modules in webconfig and prevents GPIO ownership conflicts.
- **User/Profile Switching (Web UI Backend)**: Updated `/current-user` routes to use and persist `CURRENT_USER` in `.env`, and to align `persona_manager` with the selected profile's `preferred_persona`.
- **Session Shutdown Resilience**: Improved stuck-session cleanup paths (button + MQTT stop/start flows) with stronger timeout handling and forced close fallbacks to reduce stale session thread lockups.

### Fixed
- **Persona Voice Persistence**: Fixed multiple realtime session update paths that changed instructions but not audio voice, causing voice to remain at `ballad` despite persona changes.
- **Persona Switch Consistency**: Fixed profile/persona switch path where voice-change handling could return early before fully applying the new persona state.
- **Session Startup Voice Selection**: Added safer persona voice resolution and startup logging to verify which persona voice is sent at connect time.
- **Web UI Profile Loading**: Fixed cases where switching users from the UI would still load fallback/default profile behavior instead of the selected user's stored persona context.

---

## [2.1.0] — 2026-03-12

### Added
- **OpenAI Realtime Model Support**: Added support for selecting `gpt-realtime-1.5` in the Web UI and `.env` configuration.
- **News Digest Tool**: Added a new `get_news_digest` function-call tool so Billy can fetch live headlines, weather forecasts, and sports scoreboards with optional topic, team, and regional filters.
- **News Sources Manager (Web UI)**: Added a UI list to add/remove/toggle RSS headline sources and persist them for Billy's news briefings.
- **MQTT commands**: Added discovery/config entities for `Billy Restart`, `Billy Reboot`, and `Billy Listen` on `billy/command`. Added support for the `listen` command over MQTT to start/stop Billy listening remotely. (contribution by: @Marko181)


### Changed

- **Restart Controls (Web UI)**: Removed the separate **Restart UI** button to avoid confusion. The remaining **Restart** button now performs the same full restart behavior as the old Restart UI action, restarting both `billy.service` and `billy-webconfig.service`.
- **WebSocket Integration**: Replaced HTTP polling with WebSocket for real-time status and log updates in the Web UI, significantly reducing network overhead and improving responsiveness.
- **Listening State Feedback**: Updated head movement timing so the head moves out when Billy is actually listening, rather than during the wake-up clip.
- **Moved .env editor**: Moved the .env editor from the header to the Advanced Settings section.
- **MQTT Startup Behavior**: MQTT broker connection now retries in the background until successful instead of failing once at startup. (contribution by: @Marko181)

### Fixed

- **Service Status Endpoint**: Fixed `/service/status` returning HTTP 500 when `billy.service` is inactive (for example during mic/speaker tests). The endpoint now reports inactive/failed states correctly instead of crashing.
- **Manual Interrupt Flow**: Simplified interruption handling back to button-first behavior. During a session, one press now interrupts the current response and reopens the mic, while a second press stops the session.
- **Session Audio Stability**: Improved wake-up-to-listening handoff so Billy more reliably waits for the wake-up sound to finish before opening the mic, reducing stuck startup states and false early listening behavior.
- **Listening and Shutdown Reliability**: Refined mic/session cleanup and state transitions to reduce hanging stops, duplicate stop handling, and noisy shutdown behavior during follow-up and retry flows.
- **User Greeting**: Fixed asyncio.sleep calls in user identification flow that prevented Billy from acknowledging new user profiles.
- **Wake-up sound**: Trimmed silent audio segments from the default wake-up sounds to improve responsiveness.

## [2.0.6] — 2026-03-05

### Fixed

- **Version Detection**: Fixed bug where pre-release/RC tags would still show up even if `SHOW_RC_VERSIONS=false`

---

## [2.0.5] — 2026-02-07

### Added

- **MQTT Song Endpoint**: Added MQTT command support to play songs via the `billy/song` topic.
- **Factory Reset Options**: Added option in the settings to reset configuration. (.env file, user profiles .ini's, custom personas .ini's, logs, git, wifi, reboot)

### Changed

- **Persona Form**: Renamed the identity section and combined voice controls into the “Persona Voice & Expression” area.

### Fixed

- **Provider Startup**: Missing API keys no longer hard-fail startup; a warning is logged and services continue.
- **Voice Options Load**: Config endpoint now handles missing realtime providers without crashing.

---

## [2.0.4] — 2025-02-02

### Added

- **Realtime AI Providers**: Introduced a `RealtimeAIProvider` abstraction with a provider registry to support multiple realtime AI backends (contribution by: @turekaj)
- **XAI Provider (Beta)**: XAI support is currently beta and not fully integrated into the UI yet. For now, enable it by adding `REALTIME_AI_PROVIDER=xai` and `XAI_API_KEY=XAI API KEY HERE` to your `.env` file manually. (contribution by: @turekaj)
- **Startup Flap Toggle**: Added `FLAP_ON_BOOT` setting and UI control to enable the startup flap animation only when desired. (contribution by: @turekaj)

### Fixed

- **Installation Documentation**: Added missing `swig` dependency to installation instructions. The `lgpio` Python package requires `swig` to build from source, which was causing installation failures.

---

## [2.0.3] — 2025-01-09

### Added

- **Mockfish Development Mode**: Added `MOCKFISH` environment variable to enable development and testing without physical hardware. When enabled, GPIO operations and button presses are mocked, allowing full testing of Billy's functionality on any machine without a Raspberry Pi or physical Billy Bass. (contribution by: @turekaj)

### Fixed

- **Version Detection**: Fixed issue where the updater would show an incorrect version (e.g., v2.0.1) even when a newer tag (e.g., v2.0.2) was checked out. Improved version detection logic now properly handles detached HEAD state and uses multiple fallback methods (`git tag --points-at HEAD`, `git describe --tags --exact-match`, `git describe --tags`) to accurately detect the current checked-out version.
- **Logging Integration**: Version detection and update processes now use the centralized logging system, respecting the `LOG_LEVEL` setting for appropriate verbosity.

---

## [2.0.2] — 2025-12-25

### Fixed

- **Song Interruption**: Fixed critical bug where interrupting a song (especially after multiple times) would cause the session to hang indefinitely. Button presses after interruption would have no effect. The fix adds proper interrupt checking in the song playback loop and uses a timeout-based approach instead of blocking indefinitely.
- **Documentation**: Added missing `liblgpio-dev` and `liblgpio1` system dependencies to installation instructions. These packages are required for the `lgpio` Python package to build successfully.

---

## [2.0.1] — 2025-12-07

### Fixed

- **MQTT Session Hanging**: Fixed issue where MQTT announcements without follow-up (e.g., "The washing machine is finished") would leave the session open indefinitely until hitting OpenAI's 60-minute timeout limit. Sessions now properly close when no follow-up is needed.

---

## [2.0.0] — 2025-11-02
>### 🎉 Major New Features:
> User Profiles with memories - Multiple Personas - Custom Song Manager - Mqtt Say command support for follow-ups 

>### ⚠️ For existing builds of Billy
>
> **If you're coming from <= v1.4.0:** Please select the Legacy Pin Layout in the Hardware Settings tab of the Web UI if you can't switch to the new unified wiring layout (see [BUILDME.md](./docs/BUILDME.md#from-motor-driver-to-raspberry-pi-gpio-pinout))

### Added

- **User Profiles**: Billy now identifies users when they introduce themselves (e.g., "Hi Billy, it's Thom")
  - Create/switch profiles, set display names, guest mode
  - Import/export profiles
  - Profile-specific statistics like interaction count and last seen timestamps
- **Memory System**: Billy remembers facts, preferences, and relationships for each user
  - Categorize by type (fact, preference, relationship, event, other)
  - Set importance levels (low, medium, high)
  - Edit/delete memories through UI
- **Multiple Personas**: Create and switch between different Billy personalities
  - Voices and mouth articulation per persona
  - Configurable personality traits (humor, sarcasm, honesty, etc.)
  - Import/export personas
  - Mid-conversation persona switching with graceful voice changes
  - Persona presets/templates for quick setup
- **Custom Song Manager**: Web UI for managing custom songs
  - Upload custom audio files (full.wav, vocals.wav, drums.wav)
  - Configure playback & animation settings (gain, tail threshold, compensate tail, head moves, half tempo tail flap)
  - Set song title and keywords for AI-triggered playback
  - Preview audio files before saving
  - Copy example songs to get started
- **UI Improvements**: 
  - 4-level configurable logging (ERROR/WARNING/INFO/VERBOSE)
  - Loading states and optimized polling

### Changed

- **Persona Storage**: Personas now stored in `./personas/persona_name/persona.ini`. The default persona remains at `./persona.ini` for backward compatibility.
- **Custom Wake-up Sounds**: Wake-up sounds are now saved per persona instead of globally
- **Logging System**: Replaced `DEBUG_MODE` with configurable `LOG_LEVEL` system (ERROR/WARNING/INFO/VERBOSE)
- **Mouth Articulation**: Now configured per persona instead of globally
- **Song Metadata Format**: Updated from `metadata.txt` to `metadata.ini` for consistency
- **Song Directory**: Custom songs now stored in `custom_songs/` (git-ignored) instead of `sounds/songs/` (which still holds the fishsticks song as a template)
- **MQTT Follow-up Handling**: MQTT prompts now respect `follow_up_intent` - if Billy asks a question via MQTT (e.g., "What's your favorite color?"), the mic stays open for your response in `auto` mode

### Fixed

- **Self-Triggering**: Billy no longer hears his own wake-up sounds
- **Head Movement**: Prevented head from getting stuck during routines
- **Session Hanging**: Added timeouts to prevent stuck sessions
- **Audio**: Standardized RMS calculations for consistent silence detection
- **Function Call Flow**: Fixed "conversation already has an active response" error by properly closing function calls with `function_call_output` before OpenAI auto-generates responses
- **GPIO Cleanup**: Fixed "double free or corruption" crash on shutdown by properly closing GPIO resources
- **Smart Home Commands**: Billy now correctly distinguishes between direct commands ("turn on lights") and questions ("ask if lights should be on") - no longer executes commands when asked to ask first
- **Function Confirmations**: Fixed issue where Billy wouldn't always provide spoken confirmation after smart home commands and personality changes - now reliably triggers verbal responses

---

## [1.5.0] — 2025-10-13

>### ⚠️ For existing builds of Billy: ⚠️ 
> 
> **Please select the Legacy Pin Layout in the Hardware Settings tab of the Web UI if you can't switch to the new unified wiring layout (see [BUILDME.md](./docs/BUILDME.md#from-motor-driver-to-raspberry-pi-gpio-pinout))**

### Added
- **Configurable Pin Layouts:** Introduced `BILLY_PINS` Pin Layout setting (`new` / `legacy`) to switch between the new (default) pin layout and the legacy pin layout (for builds before october '25)
- **Mouth Articulation Control:** Added `MOUTH_ARTICULATION` (1–10) setting to fine-tune speech motion responsiveness.
- **Error Sound Handling:**  Centralized error playback — now plays `error.wav`, `noapikey.wav`, or `nowifi.wav` depending on the issue.
- **Release notes notification:** Notification in the UI with the release notes of the latest version.

### Changed
- **Unified GPIO Logic:** Refactored motor control for both Modern (2-motor) and Classic (3-motor) models into a single system. Default pin assignments moved to safer GPIOs. Unused H-bridge inputs are now grounded;
- **Movement Refinements:** Improved PWM handling and non-blocking motion timing for smoother, more natural flapping.
- **UI Enhancements:** Added Billy artwork to header and included reboot/power/restart-ui buttons. Improved feedback for mic and speaker device tests.

### Fixed
- Minor mouth sync inconsistencies under load.
- Occasional stalls caused by blocking PWM threads.
- Better recovery after OpenAI API or network errors.
- Motor watchdog will now disengage any motor that is on > 30 seconds

---

## [1.4.0] — 2025-09-04

### Added

- **Say command**: Added a MQTT command to let billy announce messages, either as literal sentences or as prompts.
- **Custom Wake-up Sounds**: Custom Wake-up sounds can now be customised and generated via the UI
- **New gpt-realtime model**: Added Support for the new stable release of the openAI Realtime API model.
- **Favicon**: No more 404

### Changed

- Improved update process by re-installing python requirements on software update
- Updated personality traits prompt to be more descriptive and more distinct.
- Disabled Flask debug mode by default.

---

## [1.3.1] — 2025-08-19

### Added

- **Shutdown and restart**: Added raspberry pi shutdown and restart buttons in the UI (contribution by @cprasmu )

---

## [1.3.0] — 2025-07-28

### Added

- **'Dory' Mode**: Optional single-response mode where Billy answers only once before ending the session. (requested by @kenway33 )
- **Motor Test UI**: New motor test buttons in the Hardware tab allow triggering mouth and head/tail motion directly from the web interface. (requested by @henrym9)
- **Hostname + Port Configuration**: Added settings for customizing the device's hostname and Flask web port via UI. (requested by @cprasmu)
- **Import/Export**: Added ability to upload/download both `.env` and `persona.ini` files from the web UI.

### Changed

- Improved internal JS structure and modularization.
- Minor refinements to input label styling.
- Improved UX:
  - Added collapsible UI sections
  - **Reduced Motion Mode**: New UI toggle to disable animations and backdrop blur for accessibility or preference. Setting persists in local storage.
  - **Tooltips**: Informational tooltips added to multiple UI elements for better user guidance.

### Fixed

- **Motor Retract Fix**: Ensures Billy's head reliably returns to neutral after session ends.

---

## [1.2.0] — 2025-07-24

### Added

- Web-based user interface for easy configuration of Billy
  - Versioning check logic during boot & button to trigger OTA update
  - Speaker volume test and control in UI.
  - Tailwind CSS included locally for styling.
  - Password field visibility toggles in the UI.
  - Dropdown for selecting voice options in UI.
  - Mic input and speaker output level test utility.
- Option to change openAI Model
- Compatibilty for Classic Billy Model with 3 motors

### Changed

- Folder structure simplified and clarified.
- Automatic creation of `.env` and `persona.ini` from *.example files on first run.
- Committed `persona.ini`; now ignored by `.gitignore`.

### Added in beta

- MQTT "say" command integration for announcing messages
- Systemd service install process.
- Wi-Fi onboarding form (captive portal)
