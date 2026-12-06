// ===================== AUDIO =====================
const AudioPanel = (() => {
    const MIC_FULL_SCALE = 32768;
    let micCheckSource = null;
    let serviceWasRunning = false; // Track if service was running before mic test
    let deviceInfoRetryTimer = null;
    // The in-flight request itself, so callers that arrive while one is open
    // share its answer instead of returning empty-handed and needing their own
    // round trip later. One retry chain at a time, identified by generation:
    // a newer caller cancels the older chain rather than the two interleaving.
    let deviceInfoInFlight = null;
    let deviceInfoGeneration = 0;
    let micRecordingPollTimer = null;
    let micRecordingServiceWasRunning = false;
    let currentMicMeterScale = MIC_FULL_SCALE;
    let currentMicMaxRms = 0;
    let currentMicRmsWindow = [];
    let serviceStoppedForMicTest = false;
    let speakerVolumeDebounceTimeout = null;

    function bindUI() {
        const bindButton = (id, handler) => {
            const button = document.getElementById(id);
            if (!button || button.dataset.audioBound === "true") return;
            button.dataset.audioBound = "true";
            button.addEventListener("click", handler);
        };
        bindButton("mic-check-btn", toggleMicCheck);
        bindButton("mic-record-btn", toggleMicRecording);
        bindButton("mic-record-play-btn", playMicRecording);
        bindButton("speaker-check-btn", handleSpeakerCheck);
        bindMicGainSlider();
        bindMicThresholdControls();
        bindSpeakerVolumeSlider();
    }

    // The device's own volume steps (Design System 3.6, stepped control)
    // instead of the 0–100 mixer bar: the Audio page renders the dots.
    function speakerVolumeSteps() {
        return document.getElementById("speaker-volume-bar")
            ?.classList.contains("settings-step-bar") || false;
    }

    function updateSpeakerVolumeUi(value, stepLabel) {
        const speakerSlider = document.getElementById("speaker-volume");
        const fill = document.getElementById("speaker-volume-fill");
        if (!speakerSlider || !fill) return;

        if (speakerVolumeSteps()) {
            const max = Math.max(1, Number(speakerSlider.max) || 1);
            const index = Math.max(0, Math.min(max, Math.round(Number(value) || 0)));
            speakerSlider.value = String(index);
            fill.style.width = `${(index / max) * 100}%`;
            fill.dataset.value = String(index);
            const bar = document.getElementById("speaker-volume-bar");
            const label = document.getElementById("speaker-volume-label");
            if (stepLabel !== undefined && label) label.textContent = stepLabel;
            bar?.setAttribute("aria-valuenow", String(index + 1));
            if (label) bar?.setAttribute("aria-valuetext", label.textContent);
            return;
        }

        const volume = Math.max(0, Math.min(100, Number(value) || 0));
        speakerSlider.value = String(volume);
        fill.style.width = `${volume}%`;
        fill.dataset.value = String(volume);
    }

    function bindSpeakerVolumeSlider() {
        const speakerSlider = document.getElementById("speaker-volume");
        const speakerBar = document.getElementById("speaker-volume-bar");
        if (!speakerSlider || !speakerBar) return;
        if (
            speakerSlider.dataset.audioBound === "true"
            && speakerBar.dataset.audioBound === "true"
        ) return;
        const stepped = speakerVolumeSteps();
        let stepLabels = [];

        if (speakerBar.dataset.audioBound !== "true") {
            speakerBar.dataset.audioBound = "true";
            let dragging = false;

            const updateFromPointer = (event) => {
                const rect = speakerBar.getBoundingClientRect();
                if (!rect.width) return;
                const ratio = Math.min(
                    Math.max((event.clientX - rect.left) / rect.width, 0),
                    1,
                );
                const max = Number(speakerSlider.max) || 100;
                const value = String(Math.round(ratio * max));
                if (value === speakerSlider.value && stepped) return;
                speakerSlider.value = value;
                speakerSlider.dispatchEvent(new Event("input", {bubbles: true}));
            };

            speakerBar.addEventListener("pointerdown", (event) => {
                dragging = true;
                speakerBar.setPointerCapture?.(event.pointerId);
                updateFromPointer(event);
            });
            speakerBar.addEventListener("pointermove", (event) => {
                if (dragging) updateFromPointer(event);
            });
            const stopDragging = () => { dragging = false; };
            speakerBar.addEventListener("pointerup", stopDragging);
            speakerBar.addEventListener("pointercancel", stopDragging);
            if (stepped) {
                speakerBar.addEventListener("keydown", (event) => {
                    const step = {ArrowLeft: -1, ArrowDown: -1, ArrowRight: 1, ArrowUp: 1}[event.key];
                    if (!step) return;
                    event.preventDefault();
                    const max = Number(speakerSlider.max) || 1;
                    const next = Math.max(0, Math.min(max, Number(speakerSlider.value) + step));
                    if (String(next) === speakerSlider.value) return;
                    speakerSlider.value = String(next);
                    speakerSlider.dispatchEvent(new Event("input", {bubbles: true}));
                });
            }
        }

        if (speakerSlider.dataset.audioBound !== "true") {
            speakerSlider.dataset.audioBound = "true";
            speakerSlider.addEventListener("input", () => {
                const value = parseInt(speakerSlider.value, 10);
                updateSpeakerVolumeUi(value, stepped ? stepLabels[value] : undefined);
                clearTimeout(speakerVolumeDebounceTimeout);
                speakerVolumeDebounceTimeout = setTimeout(() => {
                    fetch("/volume", {
                        method: "POST",
                        headers: {"Content-Type": "application/json"},
                        body: JSON.stringify({volume: value}),
                    })
                        .then(response => response.json().then(data => ({ok: response.ok, data})))
                        .then(({ok, data}) => {
                            if (!ok) throw new Error(data.error || "Could not set the volume");
                            if (data.message) showNotification(data.message, "info", 6000);
                        })
                        .catch(error => {
                            console.error("Failed to set speaker volume:", error);
                            if (stepped) showNotification(error.message, "error");
                        });
                }, stepped ? 300 : 500);
            });
        }

        clearTimeout(speakerVolumeDebounceTimeout);
        Promise.resolve(window.BootstrapData?.take("volume"))
            .then(bootstrapped => bootstrapped || fetch("/volume").then(response => {
                if (!response.ok) throw new Error(`HTTP ${response.status}`);
                return response.json();
            }))
            .then(data => {
                if (Array.isArray(data.steps)) stepLabels = data.steps;
                if (data.volume !== undefined) updateSpeakerVolumeUi(data.volume, data.label);
            })
            .catch(error => console.error("Failed to load speaker volume:", error));
    }

    // A device can need a step before its speaker or microphone works (the
    // phone rings and the handset has to be lifted): its hint, if any.
    function announceDeviceAudioTest() {
        const hint = document.getElementById("section-audio")?.dataset.audioTestHint;
        if (hint) showNotification(hint, "info", 8000);
    }

    async function handleSpeakerCheck() {
        try {
            const speakerSelect = document.getElementById("SPEAKER_PREFERENCE");
            const selectedSpeakerPreference = speakerSelect ? String(speakerSelect.value || "") : "";
            const data = await ServiceStatus.fetchStatus();
            if (data.status === "active") {
                showNotification(`Stopping ${deviceName()} service for speaker test...`, "warning");
                
                // Stop the Billy service
                const stopResponse = await fetch("/stop-billy", {method: "POST"});
                if (!stopResponse.ok) {
                    const reason = `HTTP ${stopResponse.status}`;
                    console.error("Failed to stop Billy service:", reason);
                    showNotification(`Failed to stop ${deviceName()} service: ${reason}`, "error");
                    return;
                }
                
                // Wait a moment for the service to stop
                await new Promise(resolve => setTimeout(resolve, 2000));
                
                showNotification(`${deviceName()} service stopped. Running speaker test...`, "success");
            }
            
            announceDeviceAudioTest();
            await requestJson("/speaker-test", {
                method: "POST",
                headers: {"Content-Type": "application/json"},
                body: JSON.stringify({speaker_preference: selectedSpeakerPreference}),
            });
            showNotification("Speaker test triggered");
        } catch (err) {
            console.error("Failed to trigger speaker test:", err);
            showNotification("Failed to trigger speaker test: " + err.message, "error");
        }
    }

    async function saveAudioPreference(key, value) {
        try {
            const saveResponse = await fetch("/save", {
                method: "POST",
                headers: {"Content-Type": "application/json"},
                body: JSON.stringify({[key]: value}),
            });
            if (!saveResponse.ok) {
                console.error(`Failed saving ${key}: HTTP ${saveResponse.status}`);
                return false;
            }
            const saveData = await saveResponse.json();
            await fetch("/config/auto-refresh", {method: "POST"});
            if (saveData && saveData.audio_restart_required) {
                await fetch("/restart-billy", {method: "POST"});
                showNotification(`${key === "MIC_PREFERENCE" ? "Microphone" : "Speaker"} updated – ${deviceName()} restarted`, "success");
            }
            return true;
        } catch (error) {
            console.error(`Failed to save ${key}:`, error);
            return false;
        }
    }

    async function loadAudioDeviceSelectors() {
        const micSelect = document.getElementById("MIC_PREFERENCE");
        const speakerSelect = document.getElementById("SPEAKER_PREFERENCE");
        if (!micSelect || !speakerSelect) return;

        const populateSelect = (selectEl, devices, selectedValue, storageKey) => {
            const previous = localStorage.getItem(storageKey) || "";
            const target = selectedValue || previous || "";

            selectEl.innerHTML = "";
            const autoOption = document.createElement("option");
            autoOption.value = "";
            autoOption.textContent = "Auto detect";
            selectEl.appendChild(autoOption);

            const values = new Set([""]);
            (devices || []).forEach((entry) => {
                const opt = document.createElement("option");
                opt.value = String(entry.value || "");
                opt.textContent = String(entry.label || entry.value || "");
                selectEl.appendChild(opt);
                values.add(opt.value);
            });

            if (target && !values.has(target)) {
                const stale = document.createElement("option");
                stale.value = target;
                if (String(target).startsWith("usbpath:")) {
                    const path = String(target).split(":", 2)[1] || "?";
                    stale.textContent = `USB device on bus path ${path} (saved; currently unavailable)`;
                } else {
                    stale.textContent = `${target} (saved; currently unavailable)`;
                }
                selectEl.appendChild(stale);
            }

            selectEl.value = values.has(target) || target ? target : "";
            localStorage.setItem(storageKey, selectEl.value);
        };

        try {
            const bootstrapped = await window.BootstrapData?.take("audio_devices");
            const res = bootstrapped
                ? {ok: true, status: 200, json: async () => bootstrapped}
                : await fetch("/audio/devices");
            const data = await res.json();
            if (!res.ok) {
                console.error("Failed to load audio devices:", data.error || `HTTP ${res.status}`);
                await updateDeviceLabels();
                return;
            }

            populateSelect(
                micSelect,
                data.input_devices,
                data.selected_mic,
                "dropdown_MIC_PREFERENCE",
            );
            populateSelect(
                speakerSelect,
                data.output_devices,
                data.selected_speaker,
                "dropdown_SPEAKER_PREFERENCE",
            );

            if (micSelect.dataset.audioPreferenceBound !== "true") {
                micSelect.dataset.audioPreferenceBound = "true";
                micSelect.addEventListener("change", () => {
                    localStorage.setItem("dropdown_MIC_PREFERENCE", micSelect.value);
                    saveAudioPreference("MIC_PREFERENCE", micSelect.value);
                });
            }
            if (speakerSelect.dataset.audioPreferenceBound !== "true") {
                speakerSelect.dataset.audioPreferenceBound = "true";
                speakerSelect.addEventListener("change", () => {
                    localStorage.setItem(
                        "dropdown_SPEAKER_PREFERENCE",
                        speakerSelect.value,
                    );
                    saveAudioPreference("SPEAKER_PREFERENCE", speakerSelect.value);
                });
            }

            // Re-resolve labels after device selectors are populated.
            await updateDeviceLabels();
        } catch (error) {
            console.error("Failed to load audio device selectors:", error);
            // updateDeviceLabels() retries on its own; a second entry point
            // here only duplicated the chain.
            await updateDeviceLabels();
        }
    }

    async function toggleMicCheck() {
        const btn = document.getElementById("mic-check-btn");
        if (!btn) return;
        const isActive = btn.classList.contains("secondary-action--active");
        if (isActive) {
            await finishMicCheck();
            showNotification("Mic check stopped");
        } else {
            try {
                await stopMicCheck();
                const data = await ServiceStatus.fetchStatus();
                serviceWasRunning = (data.status === "active");
                
                if (serviceWasRunning) {
                    showNotification(`Stopping ${deviceName()} service for mic test...`, "warning");
                    await fetch("/stop-billy", {method: "POST"});
                    serviceStoppedForMicTest = true;
                    // Wait a moment for the service to stop
                    await new Promise(resolve => setTimeout(resolve, 2000));
                    showNotification(`${deviceName()} service stopped. Starting mic test...`, "success");
                }
                
                announceDeviceAudioTest();
                startMicCheck();
                btn.classList.add("secondary-action--active");
                showNotification("Mic check started");
            } catch (err) {
                console.error("Failed to toggle mic check:", err);
                showNotification("Mic check failed: " + err.message, "error");
            }
        }
    }

    async function stopMicCheck() {
        const source = micCheckSource;
        micCheckSource = null;
        if (source) source.close();
        await fetch("/mic-check/stop").catch(err => console.error("Failed to stop mic check:", err));
        updateMicBar(0);
        updateMicMarker("mic-peak-line", 0, false);
        updateMicMarker("mic-average-line", 0, false);
        await refreshMicRecordingStatus();
    }

    async function finishMicCheck({message = null, isError = false} = {}) {
        const btn = document.getElementById("mic-check-btn");
        if (btn) {
            btn.classList.remove("secondary-action--active");
        }
        await stopMicCheck();
        if (message) {
            setMicRecordStatus(message, false);
        }
        if (isError) {
            updateMicBar(0);
        }
    }

    function startMicCheck() {
        const currentThreshold = getThresholdInputValue();
        currentMicMaxRms = 0;
        currentMicRmsWindow = [];
        currentMicMeterScale = getMicMeterScale();
        updateThresholdLine(currentThreshold);
        updateMicMarker("mic-peak-line", 0, false);
        updateMicMarker("mic-average-line", 0, false);
        setMicRmsStatus(0, 0, 0);
        const params = new URLSearchParams({
            threshold: String(currentThreshold),
            gate: "1",
        });
        micCheckSource = new EventSource(`/mic-check?${params.toString()}`);
        micCheckSource.onmessage = (e) => {
            let data;
            try { data = JSON.parse(e.data); }
            catch (err) { console.error("Invalid JSON from /mic-check:", e.data); return; }
            if (data.error) {
                console.error("Mic check error:", data.error);
                finishMicCheck({
                    message: `Recording error: ${data.error}`,
                    isError: true,
                }).catch(err => console.error("Failed to finish mic check after error:", err));
                return;
            }
            const rms = Number(data.rms || 0);
            const threshold = Number(data.threshold || 0);
            currentMicMaxRms = Math.max(currentMicMaxRms, rms);
            const averageRms = updateRollingRmsAverage(rms);
            currentMicMeterScale = getMicMeterScale();
            const percent = Math.min((rms / currentMicMeterScale) * 100, 100);
            const thresholdPercent = Math.min((threshold / currentMicMeterScale) * 100, 100);
            updateMicBar(percent, thresholdPercent);
            updateThresholdLine(threshold);
            updateMicMarker("mic-peak-line", currentMicMaxRms, currentMicMaxRms > 0);
            updateMicMarker("mic-average-line", averageRms, currentMicRmsWindow.length > 0);
            if (data.recording) {
                setMicRmsStatus(rms, averageRms, currentMicMaxRms);
            }
        };
        micCheckSource.onerror = async () => {
            if (!micCheckSource) return;
            console.error("Mic check connection closed.");
            await finishMicCheck();
            showNotification("Mic check finished");
        };
    }

    function setMicRecordStatus(text, hasRecording = false) {
        const status = document.getElementById("mic-record-status");
        const playBtn = document.getElementById("mic-record-play-btn");
        if (status) status.textContent = text;
        if (playBtn) playBtn.disabled = !hasRecording;
    }

    function setMicRmsStatus(currentRms, averageRms, peakRms) {
        const status = document.getElementById("mic-record-status");
        const playBtn = document.getElementById("mic-record-play-btn");
        if (!status) return;
        status.innerHTML = [
            `<span style="color: var(--ui-emerald-400);">Current: ${formatRms(currentRms)}</span>`,
            `<span style="color: var(--ui-cyan-300);">Avg: ${formatRms(averageRms)}</span>`,
            `<span style="color: #ffffff;">Peak: ${formatRms(peakRms)}</span>`,
        ].join(" <span class=\"text-zinc-500\">|</span> ");
        if (playBtn) playBtn.disabled = true;
    }

    function setMicRecordButton(recording) {
        const btn = document.getElementById("mic-record-btn");
        if (!btn) return;
        const icon = btn.querySelector(".material-icons");
        btn.classList.toggle("secondary-action--rose", recording);
        if (icon) icon.textContent = recording ? "stop" : "fiber_manual_record";
        const label = btn.querySelector("[data-mic-record-label]");
        if (label) label.textContent = recording ? "Stop recording" : "Record mic";
    }

    async function refreshMicRecordingStatus() {
        try {
            const res = await fetch("/mic-record/status");
            const data = await res.json();
            if (data.error) {
                setMicRecordStatus(`Recording error: ${data.error}`, Boolean(data.exists));
                setMicRecordButton(false);
                return data;
            }
            if (data.recording) {
                setMicRecordButton(true);
                setMicRecordStatus(`Recording test sample... ${data.elapsed}s / ${data.max_seconds}s`, false);
            } else {
                setMicRecordButton(false);
                setMicRecordStatus(
                    data.exists ? "Last test recording ready." : "No test recording yet.",
                    Boolean(data.exists),
                );
            }
            return data;
        } catch (error) {
            console.error("Failed to fetch mic recording status:", error);
            setMicRecordStatus("Could not read mic recording status.", false);
            return null;
        }
    }

    function startMicRecordingPoll() {
        clearInterval(micRecordingPollTimer);
        micRecordingPollTimer = setInterval(async () => {
            const data = await refreshMicRecordingStatus();
            if (!data || !data.recording) {
                clearInterval(micRecordingPollTimer);
                micRecordingPollTimer = null;
                if (micRecordingServiceWasRunning) {
                    micRecordingServiceWasRunning = false;
                    try {
                        showNotification(`Mic recording finished. Restarting ${deviceName()} service...`, "warning");
                        await fetch("/restart-billy", {method: "POST"});
                        showNotification(`${deviceName()} service restarted`, "success");
                        ServiceStatus.fetchStatus();
                    } catch (error) {
                        console.error("Failed to restart Billy service:", error);
                        showNotification(`Mic recording finished, but ${deviceName()} service restart failed`, "error");
                    }
                }
            }
        }, 1000);
    }

    async function toggleMicRecording() {
        const current = await refreshMicRecordingStatus();
        if (current && current.recording) {
            try {
                await fetch("/mic-record/stop", {method: "POST"});
                const stopped = await refreshMicRecordingStatus();
                if (stopped && stopped.exists) {
                    showNotification("Mic recording saved", "success");
                }
            } catch (error) {
                console.error("Failed to stop mic recording:", error);
                showNotification("Failed to stop mic recording", "error");
            }
            return;
        }

        if (micCheckSource) {
            showNotification("Stop the mic level test before recording.", "warning");
            return;
        }

        try {
            const data = await ServiceStatus.fetchStatus();
            micRecordingServiceWasRunning = data.status === "active";
            if (micRecordingServiceWasRunning) {
                showNotification(`Stopping ${deviceName()} service for mic recording...`, "warning");
                await fetch("/stop-billy", {method: "POST"});
                await new Promise(resolve => setTimeout(resolve, 2000));
            }

            announceDeviceAudioTest();
            const result = await requestJson("/mic-record/start", {
                method: "POST",
                // This route reports a refusal ("already recording") as its
                // status rather than as an error.
                error: (data) => data && data.status,
            }) || {};
            setMicRecordButton(true);
            setMicRecordStatus(`Recording... 0s / ${result.max_seconds}s`, false);
            showNotification("Mic recording started. It will stop automatically after 30 seconds.", "success");
            startMicRecordingPoll();
        } catch (error) {
            console.error("Failed to start mic recording:", error);
            showNotification(`Mic recording failed: ${error.message}`, "error");
            setMicRecordButton(false);
            if (micRecordingServiceWasRunning) {
                micRecordingServiceWasRunning = false;
                await fetch("/restart-billy", {method: "POST"}).catch(err => console.error("Failed to restart Billy:", err));
            }
        }
    }

    async function playMicRecording() {
        let shouldRestart = false;
        try {
            const speakerSelect = document.getElementById("SPEAKER_PREFERENCE");
            const selectedSpeakerPreference = speakerSelect ? String(speakerSelect.value || "") : "";
            const serviceStatus = await ServiceStatus.fetchStatus();
            const serviceIsActive = serviceStatus.status === "active";
            shouldRestart = serviceIsActive || serviceStoppedForMicTest || serviceWasRunning;
            if (serviceIsActive) {
                showNotification(`Stopping ${deviceName()} service for mic recording playback...`, "warning");
                await fetch("/stop-billy", {method: "POST"});
                await new Promise(resolve => setTimeout(resolve, 2000));
            }
            announceDeviceAudioTest();
            const result = await requestJson("/mic-record/play", {
                method: "POST",
                headers: {"Content-Type": "application/json"},
                body: JSON.stringify({speaker_preference: selectedSpeakerPreference}),
            }) || {};
            showNotification("Playing mic test recording", "success");
            if (shouldRestart) {
                const durationMs = Math.max(1000, Number(result.duration || 30) * 1000);
                setTimeout(async () => {
                    try {
                        await fetch("/restart-billy", {method: "POST"});
                        ServiceStatus.fetchStatus();
                        serviceStoppedForMicTest = false;
                        serviceWasRunning = false;
                    } catch (error) {
                        console.error("Failed to restart Billy after mic playback:", error);
                    }
                }, durationMs + 1500);
            }
        } catch (error) {
            console.error("Failed to play mic recording:", error);
            showNotification(`Playback failed: ${error.message}`, "error");
            if (shouldRestart) {
                await fetch("/restart-billy", {method: "POST"}).catch(err => console.error("Failed to restart Billy:", err));
                serviceStoppedForMicTest = false;
                serviceWasRunning = false;
            }
        }
    }

    function updateMicBar(percentage, thresholdPercent = 0) {
        const bar = document.getElementById("mic-level-bar");
        bar.style.width = `${percentage}%`;
        bar.classList.toggle("bg-zinc-500", percentage < thresholdPercent);
        bar.classList.toggle("bg-emerald-500", percentage >= thresholdPercent && percentage < 70);
        bar.classList.toggle("bg-amber-500", percentage >= 70 && percentage < 90);
        bar.classList.toggle("bg-rose-500", percentage >= 90);
    }

    function updateRollingRmsAverage(rms) {
        const now = Date.now();
        currentMicRmsWindow.push({time: now, rms});
        currentMicRmsWindow = currentMicRmsWindow.filter((entry) => now - entry.time <= 10000);
        const total = currentMicRmsWindow.reduce((sum, entry) => sum + entry.rms, 0);
        return total / Math.max(1, currentMicRmsWindow.length);
    }

    function updateMicMarker(id, rms, visible = true) {
        const marker = document.getElementById(id);
        if (!marker) return;
        marker.classList.toggle("hidden", !visible);
        const percent = Math.min((Number(rms || 0) / currentMicMeterScale) * 100, 100);
        marker.style.left = `${percent}%`;
    }

    function getMicMeterScale() {
        return MIC_FULL_SCALE;
    }

    function formatRms(value) {
        const number = Number(value || 0);
        if (!Number.isFinite(number)) return "0";
        return String(Math.round(number));
    }

    function getThresholdInputValue() {
        const input = getThresholdInput();
        const raw = Number(input?.value || 0);
        if (!Number.isFinite(raw)) return 0;
        return Math.max(0, Math.min(32768, raw));
    }

    function getThresholdInput() {
        return document.getElementById("SILENCE_THRESHOLD");
    }

    // The meter runs to a fixed full scale, so nothing here depends on where
    // the threshold sits - it only has to be recomputed when the mic panel is
    // rebuilt. It took a threshold argument once and never read it.
    function updateMicMeterScale() {
        currentMicMeterScale = getMicMeterScale();
        return currentMicMeterScale;
    }

    function updateThresholdLine(threshold, meterScale = null) {
        const thresholdLine = document.getElementById("threshold-line");
        if (!thresholdLine) return;
        const scale = meterScale || currentMicMeterScale || getMicMeterScale();
        const percent = Math.min((Number(threshold || 0) / scale) * 100, 100);
        thresholdLine.style.left = `${percent}%`;
    }

    function syncThresholdFromInput({sendToActiveTest = true} = {}) {
        const threshold = getThresholdInputValue();
        updateMicMeterScale();
        updateThresholdLine(threshold);
        if (sendToActiveTest) {
            updateMicCheckConfig();
        }
    }

    async function updateMicCheckConfig() {
        if (!micCheckSource) return;
        try {
            await fetch("/mic-check/config", {
                method: "POST",
                headers: {"Content-Type": "application/json"},
                body: JSON.stringify({
                    threshold: getThresholdInputValue(),
                    gate_recording: true,
                }),
            });
        } catch (error) {
            console.error("Failed to update mic check config:", error);
        }
    }

    function setThresholdInputValue(value) {
        const input = getThresholdInput();
        if (!input) return;
        const threshold = Math.max(0, Math.min(32768, Math.round(Number(value || 0))));
        input.value = String(threshold);
        syncThresholdFromInput();
    }

    async function loadMicGain() {
        const label = document.getElementById("mic-gain-value");
        const slider = document.getElementById("mic-gain");
        const fill = document.getElementById("mic-gain-fill");
        if (!label || !slider || !fill) return;
        // A device without an adjustable microphone (e.g. the phone) hides
        // the row (device_panels.py "hide"): nothing to read.
        if (slider.closest('[data-hardware-feature="mic-gain"]')?.hidden) return;
        try {
            const data = await window.BootstrapData?.take("mic_gain")
                || await (await fetch("/mic-gain")).json();
            if (data && data.gain !== undefined) {
                setMicGainAvailable(true);
                updateMicGainUi(data.gain, data);
            } else {
                // No USB microphone with a gain control (available: false),
                // or the gain could not be read: no slider to move.
                setMicGainAvailable(false, data && data.available === false
                    ? "This microphone has no adjustable gain."
                    : (data && data.error) || "Could not read the microphone gain.");
            }
        } catch (err) {
            label.textContent = "Error";
        }
    }

    function setMicGainAvailable(available, reason = "") {
        const label = document.getElementById("mic-gain-value");
        const slider = document.getElementById("mic-gain");
        const bar = document.getElementById("mic-gain-bar");
        const fill = document.getElementById("mic-gain-fill");
        if (!label || !slider || !bar || !fill) return;
        slider.disabled = !available;
        bar.classList.toggle("opacity-50", !available);
        bar.classList.toggle("pointer-events-none", !available);
        bar.toggleAttribute("aria-disabled", !available);
        bar.title = available ? "" : reason;
        if (!available) {
            label.textContent = "—";
            label.title = reason;
            fill.style.width = "0%";
        } else {
            label.title = "";
        }
    }

    function updateMicGainUi(value, options = {}) {
        const label = document.getElementById("mic-gain-value");
        const slider = document.getElementById("mic-gain");
        const fill = document.getElementById("mic-gain-fill");
        const status = document.getElementById("mic-gain-status");
        if (!label || !slider || !fill) return;

        const min = Number.isFinite(Number(options.min)) ? Number(options.min) : Number(slider.min || 0);
        const max = Number.isFinite(Number(options.max)) ? Number(options.max) : Number(slider.max || 16);
        const gain = Math.max(min, Math.min(max, Number(value || 0)));
        slider.min = String(min);
        slider.max = String(max);
        slider.value = String(gain);
        label.textContent = String(gain);
        const range = Math.max(1, max - min);
        const percent = ((gain - min) / range) * 100;
        fill.style.width = `${percent}%`;
        fill.dataset.value = String(gain);
        if (status) {
            if (gain <= min) {
                status.textContent = `Mic gain is at minimum. Try ${max} if the recording is very quiet.`;
                status.classList.remove("hidden");
            } else {
                status.textContent = "";
                status.classList.add("hidden");
            }
        }
    }

    function bindMicGainSlider() {
        const micGainElement = document.getElementById("mic-gain");
        if (!micGainElement || micGainElement.dataset.audioBound === "true") return;
        micGainElement.dataset.audioBound = "true";
        micGainElement.addEventListener("input", async () => {
            const value = parseInt(micGainElement.value, 10);
            updateMicGainUi(value);
            const response = await fetch("/mic-gain", {
                method: "POST",
                headers: {"Content-Type": "application/json"},
                body: JSON.stringify({value})
            });
            if (response.ok) {
                const data = await response.json().catch(() => null);
                if (data && data.gain !== undefined) {
                    updateMicGainUi(data.gain, data);
                }
            }
        });
    }

    function bindMicThresholdControls() {
        const micBar = document.getElementById("mic-bar-container");
        const thresholdLine = document.getElementById("threshold-line");
        const silenceThresholdInput = getThresholdInput();
        if (!thresholdLine || !micBar || !silenceThresholdInput || thresholdLine.dataset.audioBound === "true") return;
        thresholdLine.dataset.audioBound = "true";
        let dragging = false;
        thresholdLine.addEventListener("mousedown", (e) => { dragging = true; e.preventDefault(); });
        document.addEventListener("mousemove", (e) => {
            if (!dragging) return;
            const rect = micBar.getBoundingClientRect();
            if (rect.width === 0) return;
            let offsetX = e.clientX - rect.left;
            offsetX = Math.max(0, Math.min(offsetX, rect.width));
            const percent = offsetX / rect.width;
            const scaledThreshold = Math.round(percent * currentMicMeterScale);
            setThresholdInputValue(scaledThreshold);
        });
        document.addEventListener("mouseup", () => { dragging = false; });
        silenceThresholdInput.addEventListener("input", () => {
            syncThresholdFromInput();
        });
        window.addEventListener("load", () => {
            syncThresholdFromInput({sendToActiveTest: false});
        });
        syncThresholdFromInput({sendToActiveTest: false});
    }

    refreshMicRecordingStatus();

    function renderDeviceInfo(data) {
        // A device can name its own microphone/speaker (e.g. "Handset").
        const names = document.getElementById("section-audio")?.dataset || {};
        for (const [id, found, own] of [
            ['mic-label', data.mic, names.micLabel],
            ['speaker-label', data.speaker, names.speakerLabel],
        ]) {
            const label = document.getElementById(id);
            if (!label) continue;
            const value = own && found && !data.error ? own : found;
            label.textContent = value || "Unknown";
            label.parentElement?.classList.toggle("text-emerald-500", Boolean(value && value !== "Unknown" && !data.error));
        }
    }

    function receiveDeviceInfo(event) {
        deviceInfoGeneration += 1;
        deviceInfoInFlight = null;
        clearTimeout(deviceInfoRetryTimer);
        if (!document.hidden) renderDeviceInfo(event.detail);
    }
    window.addEventListener('billy:device-info:status', receiveDeviceInfo);
    window.addEventListener('billy:websocket:disconnected', () => updateDeviceLabels());
    document.addEventListener('visibilitychange', () => {
        if (document.hidden) {
            deviceInfoGeneration += 1;
            deviceInfoInFlight = null;
            clearTimeout(deviceInfoRetryTimer);
        } else {
            updateDeviceLabels();
        }
    });

    // Resolves once the labels reflect a /device-info answer. Concurrent
    // callers get the same promise; the chain retries only while the device
    // names are genuinely still unknown, and stops as soon as they are not.
    function updateDeviceLabels() {
        const micLabel = document.getElementById("mic-label");
        const speakerLabel = document.getElementById("speaker-label");
        if (document.hidden || (!micLabel && !speakerLabel)) return Promise.resolve();
        const live = window.billyWebSocket?.getDeviceInfo?.();
        if (live) {
            receiveDeviceInfo({detail: live});
            return Promise.resolve();
        }
        if (deviceInfoInFlight) return deviceInfoInFlight;

        clearTimeout(deviceInfoRetryTimer);
        const generation = ++deviceInfoGeneration;

        const attempt = async (retries) => {
            try {
                // Only the first attempt can come from the bootstrap payload;
                // a retry exists because that answer was not good enough.
                const initial = retries === 0
                    && await window.BootstrapData?.take("device_info");
                // Live status may arrive while the initial bootstrap is still
                // loading. Do not start a redundant fallback request then.
                if (generation !== deviceInfoGeneration) return;
                const data = initial || await fetchJsonWithTimeout("/device-info", 8000);
                if (generation !== deviceInfoGeneration) return;

                renderDeviceInfo(data);

                const unknown = (value) =>
                    String(value || "").toLowerCase() === "unknown";
                if ((unknown(data.mic) || unknown(data.speaker)) && retries < 4) {
                    scheduleRetry(retries);
                }
            } catch (error) {
                if (generation !== deviceInfoGeneration) return;
                console.error("Failed to fetch device info:", error);
                if (retries < 4) scheduleRetry(retries);
            }
        };

        // Back off rather than hammering: enumeration after boot settles in a
        // few seconds, and a device that is simply absent never resolves.
        const scheduleRetry = (retries) => {
            const delay = 1500 * 2 ** retries;
            clearTimeout(deviceInfoRetryTimer);
            deviceInfoRetryTimer = setTimeout(() => {
                if (generation !== deviceInfoGeneration || document.hidden) return;
                if (!document.getElementById("mic-label") && !document.getElementById("speaker-label")) return;
                deviceInfoInFlight = attempt(retries + 1).finally(() => {
                    if (generation === deviceInfoGeneration) {
                        deviceInfoInFlight = null;
                    }
                });
            }, delay);
        };

        deviceInfoInFlight = attempt(0).finally(() => {
            if (generation === deviceInfoGeneration) deviceInfoInFlight = null;
        });
        return deviceInfoInFlight;
    }

    bindUI();

    return {bindUI, loadMicGain, updateDeviceLabels, loadAudioDeviceSelectors};
})();

// Make AudioPanel globally available
window.AudioPanel = AudioPanel;
