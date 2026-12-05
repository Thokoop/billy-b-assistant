// ===================== VERSION & UPDATE =====================
(() => {

    window.BillyVersionInfo = window.BillyVersionInfo || {
        current: "unknown",
        latest: "unknown",
        update_available: false,
    };

    const getUpdateBtn = () => document.getElementById("update-btn");
    const getSimulateUpdateBtn = () => document.getElementById("simulate-update-btn");
    const getLatestVersionLabel = () => document.getElementById("latest-version");
    const getCurrentVersionField = () => document.getElementById("software-current-version");
    const getLatestVersionField = () => document.getElementById("software-latest-version");
    const getReleaseBadges = () => Array.from(document.querySelectorAll("[data-release-badge]"));

    const normalizeVersionLabel = (version) => String(version || "")
        .trim()
        .replace(/^v/i, "")
        .toLowerCase();

    const hasEffectiveUpdate = (info) => {
        const current = normalizeVersionLabel(info.current);
        const latest = normalizeVersionLabel(info.latest || info.current);
        return !!info.update_available && current && latest && current !== latest;
    };

    let componentAction = '';
    const refreshSettingsBadge = () => {
        const badge = document.getElementById('settings-software-badge');
        if (!badge) return;
        const reasons = [
            hasEffectiveUpdate(window.BillyVersionInfo) ? 'Software update available' : '',
            componentAction ? `System components: ${componentAction}` : '',
        ].filter(Boolean);
        const visible = reasons.length > 0;
        badge.classList.toggle('hidden', !visible);
        badge.classList.toggle('inline-flex', visible);
        badge.title = reasons.join('. ');
        badge.setAttribute('aria-label', badge.title);
    };


    const setButtonLoading = (button, loading) => {
        if (!button) return;
        const icon = button.querySelector(".material-icons");
        if (icon) {
            icon.classList.remove("animate-spin");
        }
        button.disabled = !!loading;
        button.classList.toggle("opacity-50", !!loading);
        button.classList.toggle("cursor-not-allowed", !!loading);
    };

    const refreshUi = () => {
        const info = window.BillyVersionInfo || {};
        const updateAvailable = hasEffectiveUpdate(info);
        const updateBtn = getUpdateBtn();
        const latestVersionLabel = getLatestVersionLabel();
        const currentVersionField = getCurrentVersionField();
        const latestVersionField = getLatestVersionField();

        if (latestVersionLabel) {
            latestVersionLabel.textContent = `Update to ${info.latest || "latest"}`;
        }
        if (currentVersionField) {
            currentVersionField.textContent = info.current || "unknown";
        }
        if (latestVersionField) {
            latestVersionField.textContent = info.latest || info.current || "unknown";
        }
        if (updateBtn) {
            updateBtn.classList.toggle("hidden", !updateAvailable);
            updateBtn.classList.toggle("inline-flex", updateAvailable);
        }
        getReleaseBadges().forEach((badge) => {
            badge.classList.toggle("hidden", !updateAvailable);
            badge.classList.toggle("inline-flex", updateAvailable);
            if (!updateAvailable) window.InlineDisclosure?.close(badge);
        });
        refreshSettingsBadge();
        const updateInfo = document.getElementById('software-update-info-text');
        if (updateInfo) updateInfo.textContent = `${info.latest || 'A new software version'} is available for ${deviceName()}. Review the release notes before updating.`;
    };

    const applyVersionInfo = (data) => {
        window.BillyVersionInfo = {
            current: data.current || "unknown",
            latest: data.latest || data.current || "unknown",
            update_available: !!data.update_available,
        };

        refreshUi();
        document.dispatchEvent(new CustomEvent("billy:version-info-updated", {
            detail: window.BillyVersionInfo,
        }));
    };

    let recoveryVersions = {current: 'Checking…', previous: null, available: false};
    const setText = (id, value) => {
        const element = document.getElementById(id);
        if (element) element.textContent = value;
    };
    // Device software (billy_runtime/device_software.py): the last row of the
    // component details, with "Install from file". Kept across re-renders.
    let deviceSoftware = null;
    let deviceSoftwareRow = null;
    const buildDeviceSoftwareRow = () => {
        const row = document.createElement('li');
        row.className = 'system-component-row';
        row.id = 'device-software-row';
        const name = document.createElement('span');
        name.className = 'system-component-name';
        name.textContent = 'Device software';
        const version = document.createElement('span');
        version.className = 'system-component-version';
        name.append(version);
        const status = document.createElement('span');
        status.className = 'system-component-state';
        const icon = document.createElement('span');
        icon.className = 'material-icons';
        icon.setAttribute('aria-hidden', 'true');
        const label = document.createElement('span');
        const install = document.createElement('button');
        install.type = 'button';
        install.className = 'secondary-action secondary-action--hover--emerald button-small';
        const installIcon = document.createElement('span');
        installIcon.className = 'material-icons';
        installIcon.setAttribute('aria-hidden', 'true');
        installIcon.textContent = 'upload_file';
        const installLabel = document.createElement('span');
        installLabel.textContent = 'Install from file';
        install.append(installIcon, installLabel);
        install.addEventListener('click', () => document.getElementById('device-software-file')?.click());
        status.append(icon, label, install);
        const updates = buildDeviceUpdates();
        row.append(name, status, updates.panel);
        return {row, status, icon, label, version, install, updates};
    };
    // Updates over the internet (billy_runtime/device_updates.py), shown when
    // the installed device software names an update address.
    let deviceUpdates = null;
    const smallButton = (iconName, text, hover = 'emerald') => {
        const button = document.createElement('button');
        button.type = 'button';
        button.className = `secondary-action secondary-action--hover--${hover} button-small`;
        const buttonIcon = document.createElement('span');
        buttonIcon.className = 'material-icons';
        buttonIcon.setAttribute('aria-hidden', 'true');
        buttonIcon.textContent = iconName;
        const buttonLabel = document.createElement('span');
        buttonLabel.textContent = text;
        button.append(buttonIcon, buttonLabel);
        return button;
    };
    const iconButton = (iconName, name, className) => {
        const button = document.createElement('button');
        button.type = 'button';
        button.className = className;
        button.title = name;
        button.setAttribute('aria-label', name);
        const buttonIcon = document.createElement('span');
        buttonIcon.className = 'material-icons';
        buttonIcon.setAttribute('aria-hidden', 'true');
        buttonIcon.textContent = iconName;
        button.append(buttonIcon);
        return button;
    };
    const labelled = (text, value) => {
        const item = document.createElement('span');
        item.append(`${text} `);
        value.className = `${value.className} device-software-value`.trim();
        item.append(value);
        return item;
    };
    const buildDeviceUpdates = () => {
        const panel = document.createElement('div');
        panel.className = 'device-software-updates';
        panel.hidden = true;

        // Entering or changing the key.
        const licenseRow = document.createElement('div');
        licenseRow.className = 'device-software-license-row';
        const licenseLabel = document.createElement('label');
        licenseLabel.htmlFor = 'device-software-license';
        licenseLabel.textContent = 'License key';
        // No name: not part of the settings form's save.
        const licenseInput = document.createElement('input');
        licenseInput.type = 'text';
        licenseInput.id = 'device-software-license';
        licenseInput.className = 'field device-software-license-input';
        licenseInput.autocomplete = 'off';
        licenseInput.spellcheck = false;
        licenseInput.placeholder = 'XXXX-XXXX-XXXX-XXXX';
        const licenseSave = smallButton('key', 'Save key');
        const licenseCancel = iconButton('close', 'Keep the current key',
            'secondary-action secondary-action--hover--rose button-small button-icon');
        const licenseHint = document.createElement('p');
        licenseHint.className = 'device-software-hint';
        licenseHint.textContent = 'Enter the license key to get updates.';
        licenseRow.append(licenseLabel, licenseInput, licenseSave, licenseCancel, licenseHint);

        // With a key: key, latest version and the last check, like Billy's
        // own Installed/Latest summary.
        const summary = document.createElement('div');
        summary.className = 'device-software-summary';
        const labels = document.createElement('div');
        labels.className = 'device-software-labels';
        const licenseShown = document.createElement('span');
        licenseShown.className = 'device-software-license';
        const licenseChange = iconButton('edit', 'Change license key', 'device-software-edit');
        // "<software> license:", so the key reads as the installed software's.
        const licenseTitle = document.createElement('span');
        const licenseItem = labelled('', licenseShown);
        licenseItem.replaceChildren(licenseTitle, licenseShown, licenseChange);
        // Devices using the key / allowed, when the update server says so.
        const devices = document.createElement('span');
        const devicesItem = labelled('Devices:', devices);
        const latest = document.createElement('span');
        const message = document.createElement('span');
        message.className = 'device-software-updates-message';
        message.setAttribute('role', 'status');
        message.setAttribute('aria-live', 'polite');
        const messageIcon = document.createElement('span');
        messageIcon.className = 'material-icons';
        messageIcon.setAttribute('aria-hidden', 'true');
        const messageText = document.createElement('span');
        message.append(messageIcon, messageText);
        labels.append(licenseItem, devicesItem, labelled('Latest:', latest), message);
        const actions = document.createElement('div');
        actions.className = 'device-software-actions';
        const check = iconButton('refresh', 'Check for updates',
            'secondary-action secondary-action--hover--emerald button-small button-icon');
        const update = document.createElement('button');
        update.type = 'button';
        update.className = 'primary-action bg-amber-600 text-white button-small';
        const updateIcon = document.createElement('span');
        updateIcon.className = 'material-icons';
        updateIcon.setAttribute('aria-hidden', 'true');
        updateIcon.textContent = 'system_update_alt';
        const updateLabel = document.createElement('span');
        update.append(updateIcon, updateLabel);
        actions.append(check, update);
        summary.append(labels, actions);

        panel.append(licenseRow, summary);
        const parts = {panel, licenseRow, licenseInput, licenseSave, licenseCancel, licenseHint,
            summary, licenseShown, licenseChange, licenseTitle, licenseLabel, devices, devicesItem,
            latest, message, messageIcon, messageText,
            check, update, updateLabel, editing: false};

        const post = (path, body) => requestJson(path, {
            method: 'POST',
            headers: {'Content-Type': 'application/json', 'X-Billy-Update': '1'},
            body: JSON.stringify(body || {}),
        });
        const run = async (button, path, body, success) => {
            setButtonLoading(button, true);
            try {
                const data = await post(path, body);
                deviceUpdates = data.updates || deviceUpdates;
                if (success) await success(data);
            } catch (error) {
                showNotification(error.message, 'error', 8000);
                // The server keeps the error for the page; show it.
                fetch('/software/device', {cache: 'no-store'})
                    .then((response) => response.json())
                    .then((data) => { deviceUpdates = data.updates || deviceUpdates; showDeviceUpdates(); })
                    .catch(() => {});
            } finally {
                setButtonLoading(button, false);
                showDeviceUpdates();
            }
        };
        const saveLicense = () => run(licenseSave, '/software/device/license', {key: licenseInput.value}, () => {
            const removed = !licenseInput.value.trim();
            licenseInput.value = '';
            parts.editing = false;
            showNotification(removed ? 'License key removed.' : 'License key saved.', 'success', 3000);
        });
        licenseSave.addEventListener('click', saveLicense);
        licenseInput.addEventListener('keydown', (event) => {
            if (event.key === 'Escape' && deviceUpdates?.license) {
                event.preventDefault();
                licenseCancel.click();
            }
            // Enter must not submit the settings form around it.
            if (event.key !== 'Enter') return;
            event.preventDefault();
            saveLicense();
        });
        licenseChange.addEventListener('click', () => {
            parts.editing = true;
            showDeviceUpdates();
            licenseInput.focus();
        });
        licenseCancel.addEventListener('click', () => {
            licenseInput.value = '';
            parts.editing = false;
            showDeviceUpdates();
            licenseChange.focus();
        });
        check.addEventListener('click', () => run(check, '/software/device/check'));
        update.addEventListener('click', () => {
            const available = deviceUpdates?.update;
            if (!available) return;
            if (!confirm(`Install ${deviceSoftware?.title || 'device software'} ${available.version}? ${deviceName()} restarts when it is done. Your settings are kept.`)) return;
            run(update, '/software/device/update', {}, async (data) => {
                deviceSoftware = data.installed;
                showDeviceSoftware();
                showNotification(`${data.installed.title} ${data.installed.version} installed. Restarting ${deviceName()}…`, 'success', 5000);
                if (window.ServiceStatus?.handleServiceAction) {
                    window.ServiceStatus.handleServiceAction('restart');
                } else {
                    await fetch('/restart', {method: 'POST'});
                }
            });
        });
        return parts;
    };
    const formatChecked = (seconds) => {
        if (!seconds) return '';
        const when = new Date(seconds * 1000);
        const sameDay = when.toDateString() === new Date().toDateString();
        return sameDay
            ? when.toLocaleTimeString([], {hour: '2-digit', minute: '2-digit'})
            : when.toLocaleDateString([], {day: 'numeric', month: 'short'});
    };
    const showDeviceUpdates = () => {
        const parts = deviceSoftwareRow?.updates;
        if (!parts) return;
        const info = deviceUpdates;
        // An available update colours the row like an outdated system component.
        if (deviceSoftware) {
            const outdated = !!(info?.supported && info.update);
            deviceSoftwareRow.status.dataset.state = outdated ? 'outdated' : 'installed';
            deviceSoftwareRow.icon.textContent = outdated ? 'system_update_alt' : 'check_circle';
        }
        // With a license key the software comes only from its update server
        // (billy_runtime/device_updates.py blocks_file_installs).
        deviceSoftwareRow.install.hidden = info?.file_install === false;
        parts.panel.hidden = !(deviceSoftware && info?.supported);
        if (parts.panel.hidden) return;
        const hasKey = !!info.license;
        const editing = !hasKey || parts.editing;
        parts.licenseRow.hidden = !editing;
        parts.licenseHint.textContent = hasKey
            ? 'Save it empty to remove the key; Install from file is then available again.'
            : 'Enter the license key to get updates.';
        parts.licenseCancel.hidden = !hasKey;
        parts.summary.hidden = editing;
        parts.licenseShown.textContent = info.license || '';
        const title = deviceSoftware?.title || 'Device software';
        parts.licenseTitle.textContent = `${title} license:`;
        parts.licenseLabel.textContent = `${title} license key`;
        const usage = info.devices;
        parts.devicesItem.hidden = !usage;
        parts.devices.textContent = usage ? `${usage.devices}/${usage.max_devices}` : '';
        const checked = formatChecked(info.checked_at);
        parts.latest.textContent = info.update?.version
            || (checked && !info.error ? deviceSoftware?.version || '—' : '—');
        parts.update.hidden = !info.update;
        parts.updateLabel.textContent = info.update ? `Install ${info.update.version}` : '';
        parts.message.dataset.state = info.error ? 'error' : info.update ? 'available' : '';
        parts.messageIcon.textContent = info.error ? 'error_outline' : info.update ? 'new_releases' : '';
        parts.messageIcon.hidden = !(info.error || info.update);
        parts.messageText.textContent = info.error
            ? info.error
            : info.update
            ? `Version ${info.update.version} is available`
            : checked ? `Up to date · checked ${checked}` : 'Not checked yet';
    };
    const showDeviceSoftware = () => {
        if (!deviceSoftwareRow) return;
        const installed = deviceSoftware;
        const {status, icon, label, version} = deviceSoftwareRow;
        status.dataset.state = installed ? 'installed' : 'optional';
        icon.textContent = installed ? 'check_circle' : 'remove_circle_outline';
        label.textContent = installed ? installed.title : 'None (Billy fish)';
        version.textContent = installed?.version ? `Installed version: ${installed.version}` : '';
        showDeviceUpdates();
    };
    const loadDeviceSoftware = () => {
        fetch('/software/device', {cache: 'no-store'})
            .then((response) => response.json())
            .then((data) => {
                deviceSoftware = data.installed || null;
                deviceUpdates = data.updates || null;
                showDeviceSoftware();
            })
            .catch(() => {});
        const input = document.getElementById('device-software-file');
        if (!input || input.dataset.bound === 'true') return;
        input.dataset.bound = 'true';
        input.addEventListener('change', async () => {
            const file = input.files?.[0];
            input.value = '';
            if (!file || !confirm(`Install ${file.name}? ${deviceName()} restarts when it is done. Your settings are kept.`)) return;
            const upload = async (replace) => {
                const body = new FormData();
                body.append('file', file);
                if (replace) body.append('replace', '1');
                const response = await fetch('/software/device', {
                    method: 'POST',
                    headers: {'X-Billy-Update': '1'},
                    body,
                });
                return {response, data: await response.json().catch(() => ({}))};
            };
            const button = deviceSoftwareRow?.install;
            setButtonLoading(button, true);
            try {
                let {response, data} = await upload(false);
                // Intact, but not signed by the installed software's maker:
                // only the owner may still replace it (billy_runtime/device_software.py).
                if (response.status === 409 && data.confirm === 'replace_signer') {
                    const title = deviceSoftware?.title || 'device software';
                    if (!confirm(`${data.error}\n\nThis file is not signed by the maker of the installed ${title}. Replace it only if you got this file from that maker yourself, for example by email. Updates will then come from the signer of this file.\n\nReplace anyway?`)) return;
                    ({response, data} = await upload(true));
                }
                if (!response.ok) {
                    showNotification(data.error || 'Could not install the device software.', 'error', 8000);
                    return;
                }
                deviceSoftware = data.installed;
                showDeviceSoftware();
                showNotification(`${data.installed.title} ${data.installed.version} installed. Restarting ${deviceName()}…`, 'success', 5000);
                if (window.ServiceStatus?.handleServiceAction) {
                    window.ServiceStatus.handleServiceAction('restart');
                } else {
                    await fetch('/restart', {method: 'POST'});
                }
            } catch (error) {
                showNotification(error.message, 'error', 8000);
            } finally {
                setButtonLoading(button, false);
            }
        });
    };

    const renderComponentDetails = (packages) => {
        const list = document.getElementById('system-packages-details');
        if (!list) return;
        const complete = Array.isArray(packages.components);
        const fallback = new Map();
        for (const [key, state] of [['updates', 'outdated'], ['missing', 'missing'], ['damaged', 'damaged']]) {
            for (const name of packages[key] || []) fallback.set(name, {name, state});
        }
        const components = complete ? packages.components : [...fallback.values()];
        const states = {
            installed: ['check_circle', 'Installed'],
            missing: ['download', 'Not installed'],
            damaged: ['build', 'Repair needed'],
            outdated: ['system_update_alt', 'Update available'],
            configuration_needed: ['build', 'Setup needed'],
            optional: ['download', 'Not installed (optional)'],
            unknown: ['help_outline', 'Unknown'],
        };
        // Opt-in components this OS offers (Bluetooth calls on Bookworm): the
        // row says what it does and carries its own Install button. They are
        // never required, so a regular update or repair does not install them.
        const optional = new Map((packages.optional || [])
            .filter(item => item && typeof item.id === 'string' && typeof item.name === 'string')
            .map(item => [item.name, item]));
        const rows = [];
        for (const component of components) {
            if (!component || typeof component.name !== 'string' || !component.name) continue;
            const state = Object.hasOwn(states, component.state) ? component.state : 'unknown';
            const row = document.createElement('li');
            row.className = 'system-component-row';
            const name = document.createElement('span');
            name.className = 'system-component-name';
            name.textContent = component.name;
            if (typeof component.version === 'string' && component.version) {
                const version = document.createElement('span');
                version.className = 'system-component-version';
                version.textContent = `Installed version: ${component.version}`;
                name.append(version);
            }
            const status = document.createElement('span');
            status.className = 'system-component-state';
            status.dataset.state = state;
            const icon = document.createElement('span');
            icon.className = 'material-icons';
            icon.setAttribute('aria-hidden', 'true');
            icon.textContent = states[state][0];
            const label = document.createElement('span');
            label.textContent = states[state][1];
            status.append(icon, label);
            const offer = state === 'optional' ? optional.get(component.name) : null;
            if (offer) {
                if (offer.description) {
                    const description = document.createElement('span');
                    description.className = 'system-component-version';
                    description.textContent = offer.description;
                    name.append(description);
                }
                const install = document.createElement('button');
                install.type = 'button';
                install.className = 'secondary-action secondary-action--hover--emerald button-small';
                install.dataset.optionalInstall = offer.id;
                install.dataset.optionalName = offer.name;
                install.disabled = softwareBusy;
                const installIcon = document.createElement('span');
                installIcon.className = 'material-icons';
                installIcon.setAttribute('aria-hidden', 'true');
                installIcon.textContent = 'download';
                install.append(installIcon, document.createTextNode(' Install'));
                status.append(install);
            }
            row.append(name, status);
            rows.push(row);
        }
        deviceSoftwareRow ||= buildDeviceSoftwareRow();
        showDeviceSoftware();
        list.replaceChildren(...rows, deviceSoftwareRow.row);
        const message = document.getElementById('system-packages-details-status');
        if (message) {
            message.textContent = packages.state === 'checking'
                ? (packages.message || 'Checking system components…')
                : packages.state === 'unavailable'
                ? (packages.message || 'Component details are unavailable.')
                : !complete
                ? `The full component list is unavailable. Refresh after updating ${deviceName()}.`
                : !rows.length ? 'No system components are listed.' : '';
            message.hidden = !message.textContent;
        }
    };
    const setSoftwareProgress = message => {
        setText('software-operation-status', message);
        setText('recovery-software-status', message);
        if (softwareBusy) window.LoadingOverlay?.showSoftware?.(message || `Preparing ${deviceName()}…`);
        else window.LoadingOverlay?.hideSoftware?.();
    };
    const renderRecovery = () => {
        setText('recovery-current-version', recoveryVersions.current);
        setText('recovery-previous-version', recoveryVersions.available
            ? (recoveryVersions.previous || 'Version unknown') : 'No previous version saved');
        setText('recovery-previous-help', recoveryVersions.available
            ? 'Return to this saved installation.' : 'Available after a successful software installation.');
    };
    let softwareTimer = null;
    let softwareBusy = false;
    let sawSoftwareJob = false;
    let softwarePolling = false;
    let softwareStatusKnown = false;
    let submittingSoftware = false;
    let packagesChecking = false;
    let lastJobId = null;
    let awaitingNewJob = false;
    let requestDeadline = 0;
    const busyStates = new Set(['queued', 'preparing', 'installing_packages', 'activating', 'validating', 'rolling_back']);
    const actionButtons = () => [getUpdateBtn(), getSimulateUpdateBtn(), document.getElementById('rollback-software-btn'), document.getElementById('repair-packages-btn'),
        ...document.querySelectorAll('[data-optional-install]')];

    async function softwareJson(url, options = {}) {
        const controller = new AbortController();
        const timer = setTimeout(() => controller.abort(), 5000);
        try {
            const response = await fetch(url, {...options, cache: 'no-store', signal: controller.signal});
            const body = await response.json();
            if (!response.ok) throw new Error(body.error || 'Software operation failed');
            return body;
        } finally { clearTimeout(timer); }
    }

    async function pollSoftware() {
        if (softwarePolling) return;
        softwarePolling = true;
        clearTimeout(softwareTimer);
        try {
            const data = await softwareJson('/software/status');
            softwareStatusKnown = true;
            recoveryVersions = {current: data.current || window.BillyVersionInfo.current || 'Version unknown',
                previous: data.previous || null, available: !!data.rollback_available};
            renderRecovery();
            const job = data.job || {};
            if (awaitingNewJob && (!job.id || job.id === lastJobId)) {
                if (Date.now() < requestDeadline) return;
                awaitingNewJob = false;
                sawSoftwareJob = false;
                showNotification('The request could not be confirmed. Check the status before trying again.', 'warning');
            } else if (awaitingNewJob) awaitingNewJob = false;
            lastJobId = job.id || null;
            softwareBusy = submittingSoftware || busyStates.has(job.state);
            setSoftwareProgress(job.state === 'complete' ? '' : (job.message || ''));
            actionButtons().forEach(button => setButtonLoading(button, softwareBusy));
            const rollback = document.getElementById('rollback-software-btn');
            if (rollback) rollback.disabled = softwareBusy || !data.rollback_available;
            const packages = data.packages || {};
            packagesChecking = packages.state === 'checking';
            const packageMessage = document.getElementById('system-packages-status');
            const packageSummary = document.getElementById('system-packages-summary');
            const message = packages.message || 'System-component checks require the compatibility update.';
            const needsAttention = packages.state === 'attention';
            const action = packages.damaged?.length
                ? {label: 'Repair components', badge: 'Repair needed', icon: 'build', summary: `Repair the components ${deviceName()} needs to run.`}
                : packages.missing?.length
                ? {label: 'Install components', badge: 'Installation needed', icon: 'download', summary: `Install the missing components ${deviceName()} needs to run.`}
                : packages.updates?.length
                ? {label: 'Update components', badge: 'Update available', icon: 'system_update_alt', summary: `Update the components ${deviceName()} needs to run.`}
                : {label: 'Set up components', badge: 'Setup needed', icon: 'build', summary: `Finish setting up the components ${deviceName()} needs to run.`};
            if (packageSummary) packageSummary.textContent = needsAttention ? action.summary : message;
            // The badge already explains the generic attention state. Keep
            // specific backend messages visible, including actionable errors.
            if (packageMessage) packageMessage.textContent = !packageSummary
                || (needsAttention && message !== 'System components need attention.') ? message : '';
            const badge = document.getElementById('system-packages-badge');
            if (badge) {
                badge.hidden = !needsAttention;
                badge.textContent = action.badge;
            }
            setText('system-packages-action-label', action.label);
            setText('system-packages-action-icon', action.icon);
            renderComponentDetails(packages);
            bindOptionalComponents();
            const repair = document.getElementById('repair-packages-btn');
            componentAction = packages.repairable ? action.label : '';
            refreshSettingsBadge();
            if (repair) {
                repair.hidden = !packages.repairable;
                repair.disabled = softwareBusy || !packages.repairable;
            }
            const packageOperation = job.state === 'installing_packages'
                || (job.action === 'packages' && (softwareBusy || (job.state === 'failed' && packages.state !== 'ready')));
            setText('system-packages-operation', packageOperation ? (job.message || '') : '');
            if (softwareBusy) sawSoftwareJob = true;
            else if (sawSoftwareJob) {
                sawSoftwareJob = false;
                if (job.state === 'complete' || job.state === 'rolled_back') {
                    showNotification(job.message, job.state === 'complete' ? 'success' : 'warning');
                    setTimeout(() => location.reload(), 1200);
                } else if (job.state === 'failed') showNotification(job.message, 'error');
            }
        } catch (error) {
            // The job continues independently. Never resend a POST after timeout.
            if (sawSoftwareJob) setSoftwareProgress(`Reconnecting to ${deviceName()}… The software operation continues.`);
        } finally {
            softwarePolling = false;
            if (softwareBusy || sawSoftwareJob || packagesChecking) softwareTimer = setTimeout(pollSoftware, 2000);
        }
    }

    function bindSoftwareButton(button, url, confirmation) {
        if (!button || button.dataset.bound === 'true') return;
        button.dataset.bound = 'true';
        button.addEventListener('click', () => runSoftwareAction(url, confirmation));
    }

    // The Install button of an opt-in component row (renderComponentDetails).
    const bindOptionalComponents = () => {
        const list = document.getElementById('system-packages-details');
        if (!list || list.dataset.optionalBound === 'true') return;
        list.dataset.optionalBound = 'true';
        list.addEventListener('click', (event) => {
            const button = event.target.closest('[data-optional-install]');
            if (!button || button.disabled) return;
            runSoftwareAction(`/software/optional/${encodeURIComponent(button.dataset.optionalInstall)}`,
                `Install ${button.dataset.optionalName}? ${deviceName()} pauses briefly and the Raspberry Pi restarts when it is done. Your settings are kept. Keep the power connected.`);
        });
    };

    async function runSoftwareAction(url, confirmation) {
        if (!softwareStatusKnown) {
            await pollSoftware();
            if (!softwareStatusKnown) {
                showNotification('Waiting for the software status. Please try again shortly.', 'info');
                return;
            }
        }
        if (softwareBusy || submittingSoftware || !confirm(typeof confirmation === 'function' ? confirmation() : confirmation)) return;
        softwareBusy = true;
        submittingSoftware = true;
        awaitingNewJob = true;
        requestDeadline = Date.now() + 30000;
        sawSoftwareJob = true;
        actionButtons().forEach(item => setButtonLoading(item, true));
        setSoftwareProgress(`Preparing ${deviceName()}…`);
        try { sessionStorage.removeItem('billy:reload_on_ws_reconnect'); } catch (_) { /* Storage may be disabled. */ }
        try {
            const data = await softwareJson(url, {method: 'POST', headers: {'X-Billy-Update': '1'}});
            if (data.job?.id) awaitingNewJob = false;
            if (data.status === 'up-to-date') {
                awaitingNewJob = false;
                sawSoftwareJob = false;
                softwareBusy = false;
                setSoftwareProgress('Already up to date.');
                actionButtons().forEach(item => setButtonLoading(item, false));
                showNotification('Already up to date.', 'info');
            }
        } catch (error) {
            if (error.name !== 'AbortError' && !(error instanceof TypeError)) {
                sawSoftwareJob = false;
                awaitingNewJob = false;
                softwareBusy = false;
                setSoftwareProgress(error.message);
                actionButtons().forEach(item => setButtonLoading(item, false));
            }
            showNotification(error.name === 'AbortError'
                ? `Checking whether ${deviceName()} accepted the request…`
                : error.message, 'warning');
        }
        submittingSoftware = false;
        await pollSoftware();
    }

    const bindUpdateButton = () => bindSoftwareButton(getUpdateBtn(), '/update',
        `Update ${deviceName()}? The new software is prepared first. ${deviceName()} restarts briefly when it is ready. Keep the power connected.`);
    const bindSimulateUpdateButton = () => bindSoftwareButton(getSimulateUpdateBtn(), '/update-simulate',
        () => `Reinstall ${recoveryVersions.current}? Your settings, profiles and memories are kept.`);
    const bindPackagesButton = () => bindSoftwareButton(document.getElementById('repair-packages-btn'), '/software/packages',
        `Install or repair ${deviceName()}’s required system components? ${deviceName()} may pause briefly. Your settings are kept. Keep the power connected.`);
    const bindRollbackButton = () => bindSoftwareButton(document.getElementById('rollback-software-btn'), '/software/rollback',
        () => `Restore ${recoveryVersions.previous || 'the previous installation'}? Current version: ${recoveryVersions.current}. Your settings, profiles and memories are kept.`);

    Promise.resolve(window.BootstrapData?.take("version"))
        .then(bootstrapped => bootstrapped || fetch("/version").then(res => res.json()))
        .then(applyVersionInfo)
        .catch(err => {
            console.error("Failed to load version info", err);
            refreshUi();
        });

    window.addEventListener('billy:websocket:connected', pollSoftware);
    document.addEventListener('visibilitychange', () => {
        if (!document.hidden) pollSoftware();
    });

    window.BillyVersionUI = {
        reloadVersion: async () => {
            try { applyVersionInfo(await softwareJson('/version')); }
            catch (error) { console.warn('Version refresh unavailable:', error); }
        },
        refresh: () => {
            refreshUi();
            bindUpdateButton();
            bindSimulateUpdateButton();
            bindRollbackButton();
            bindPackagesButton();
            loadDeviceSoftware();
            const detailsToggle = document.getElementById('toggle-component-details');
            if (detailsToggle && !detailsToggle.dataset.bound) {
                detailsToggle.dataset.bound = 'true';
                const panel = document.getElementById('system-packages-detail-panel');
                if (panel) panel.hidden = true;
                detailsToggle.addEventListener('click', () => {
                    const panel = document.getElementById('system-packages-detail-panel');
                    if (!panel) return;
                    panel.hidden = !panel.hidden;
                    detailsToggle.setAttribute('aria-expanded', String(!panel.hidden));
                    const icon = detailsToggle.querySelector('.material-icons');
                    if (icon) icon.textContent = panel.hidden ? 'expand_more' : 'expand_less';
                });
            }
            pollSoftware();
        },
    };
})();

// ===================== RELEASE NOTES =====================
const ReleaseNotes = (() => {
    let currentNote = null;
    let retryTimer = null;
    let retryAttempts = 0;
    const MAX_BACKGROUND_RETRIES = 6;

    const getTitle = () => document.getElementById("release-title");
    const getBody = () => document.getElementById("release-body");
    const getLink = () => document.getElementById("release-link");

    async function fetchNote() {
        const bootstrapped = await window.BootstrapData?.take("release_note");
        if (bootstrapped) return bootstrapped;
        const res = await fetch("/release-note");
        if (!res.ok) throw new Error("Failed to fetch /release-note");
        return res.json();
    }

    async function fetchAndRender() {
        retryTimer = null;
        try {
            const note = await fetchNote();
            render(note);
            if (
                !note.body
                && retryAttempts < MAX_BACKGROUND_RETRIES
            ) {
                retryAttempts += 1;
                retryTimer = setTimeout(fetchAndRender, 750);
            }
        } catch (e) {
            console.warn("Release notes unavailable:", e);
        }
    }

    function render(note) {
        currentNote = note;
        const title = getTitle();
        const body = getBody();
        const link = getLink();
        const versionInfo = window.BillyVersionInfo || {};
        const noteTag = note.tag || versionInfo.latest || versionInfo.current || "Latest";
        const badgeLink = document.getElementById('software-update-release-link');
        if (badgeLink) {
            // Do not keep a previous channel's release link after changing stability.
            const sameVersion = String(note.tag || '').replace(/^v/i, '').toLowerCase()
                === String(versionInfo.latest || '').replace(/^v/i, '').toLowerCase();
            const releaseUrl = sameVersion && /^https:\/\/github\.com\/[^/]+\/[^/]+\/releases\/tag\//i.test(note.url || '')
                ? note.url : '';
            badgeLink.hidden = !releaseUrl;
            if (releaseUrl) badgeLink.href = releaseUrl;
            else badgeLink.removeAttribute('href');
        }


        if (title) {
            title.innerHTML = `
                <span class="material-icons text-emerald-400 select-none" aria-hidden="true">campaign</span>
                <span>Release Notes – ${noteTag}</span>
            `;
        }
        if (body) {
            body.innerHTML = marked.parse(note.body || "No content.");
        }
        if (link) {
            if (note.url) {
                link.href = note.url;
                link.classList.remove("hidden");
            } else {
                link.classList.add("hidden");
            }
        }
    }

    async function init() {
        document.addEventListener("billy:version-info-updated", () => {
            if (currentNote) {
                render(currentNote);
            }
        });
        await fetchAndRender();
    }

    return {
        init,
        reload: () => {
            clearTimeout(retryTimer);
            currentNote = null;
            retryAttempts = 0;
            fetchAndRender();
        },
        refresh: () => {
            if (currentNote) {
                render(currentNote);
            }
            if (!currentNote?.body && !retryTimer) {
                fetchAndRender();
            }
            window.BillyVersionUI?.refresh();
        },
    };
})();

window.ReleaseNotes = ReleaseNotes;
