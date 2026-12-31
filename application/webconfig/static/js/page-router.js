const MainPageRouter = (() => {
    const activeClasses = [
        "bg-white/12",
        "!text-emerald-400",
    ];

    const getMainContent = () => document.getElementById("main-content");

    const getPageNameFromPath = (pathName) => {
        // Billy's settings categories (/settings/<category>).
        if (/^\/settings\/[a-z0-9-]+$/.test(pathName)) return "settings";
        switch (pathName) {
            case "/":
            case "/personas":
                return "personas";
            case "/profiles":
                return "profiles";
            case "/songs-page":
                return "songs";
            case "/brain":
            case "/library": // its address before 2.10.0
                return "library";
            case "/settings":
                return "settings";
            default:
                return null;
        }
    };

    const updateActiveNav = (pageName) => {
        document.querySelectorAll("[data-page-link]").forEach((link) => {
            const isActive = link.dataset.page === pageName;
            activeClasses.forEach((className) => {
                link.classList.toggle(className, isActive);
            });
        });
    };

    const initializePage = async (pageName) => {
        window.BluetoothSettings?.init();
        window.MobileSplitView?.bindAll();
        Sections.collapsible();

        if (pageName === "personas") {
            await PersonaForm.populateVoiceOptions();
            await PersonaForm.loadPersona();
            window.bindWakeupClips?.();
            PersonaForm.handlePersonaSave();
            PersonaForm.bindPersonaSelector();
            await PersonaForm.populatePersonaSelector();
            PersonaForm.initPersonaMouthArticulationSlider();
            window.addBackstoryField = PersonaForm.addBackstoryField;
            if (window.PersonaForm && window.PersonaForm.initCreatePersonaModal) {
                window.PersonaForm.initCreatePersonaModal();
            }
            setTimeout(() => {
                if (window.syncPersonaWithCurrentUser) {
                    window.syncPersonaWithCurrentUser();
                }
            }, 100);
            return;
        }

        if (pageName === "profiles") {
            if (window.UserProfilePanel?.bindUI) {
                window.UserProfilePanel.bindUI();
            }
            return;
        }

        if (pageName === "songs") {
            SongsManager.init();
            return;
        }

        if (pageName === "library") {
            window.AgendaPanel?.bindUI();
            SettingsForm.bindNewsSources();
            if (window.KnowledgeManager?.bindUI) {
                window.KnowledgeManager.bindUI();
            }
            window.MobileSplitView?.bindAll();
            return;
        }

        if (pageName === "settings") {
            const form = document.getElementById("config-form");
            // Existing form nodes hold the draft, including file inputs. A
            // reconnect/return visit must not refill them from saved config.
            if (window.SettingsNavigation?.isInitialized(form)) {
                window.SettingsNavigation.restore();
                window.ServiceStatus?.fetchStatus?.();
                window.BillyVersionUI?.refresh();
                return;
            }
            // Whatever fails while loading data, the category menu must still
            // be bound, or every category click becomes a full page load.
            let cfg;
            try {
                cfg = await AppConfig.load();
                SettingsForm.handleSettingsSave();
                SettingsForm.saveDropdownSelections();
                await SettingsForm.populateDropdowns(cfg);
                SettingsForm.initBooleanToggles();
                SettingsForm.initStepSliders();
                SettingsForm.initShowTooltipsToggle();
                await SettingsForm.initHostFields();
                const agentsReady = SettingsForm.initHomeAssistantAgents();
                SettingsForm.initMouthArticulationSlider();
                SettingsForm.initStatusLedBrightnessSlider();
                SettingsForm.initMouthBoostSlider();
                SettingsForm.bindFactoryReset();
                SettingsForm.bindEnvEditorCard();
                SettingsForm.bindNewsSources();
                const wakeWordsReady = SettingsForm.bindWakeWordKeywordUpload();
                SettingsForm.bindCameraPreview();
                SettingsForm.bindWiFiSection();
                SettingsForm.bindApiProviderFields();
                window.Ringtones?.bind();
                if (window.AudioPanel) {
                    window.AudioPanel.bindUI?.();
                    window.AudioPanel.loadMicGain?.();
                    // Resolves the labels itself; see init.js.
                    await window.AudioPanel.loadAudioDeviceSelectors?.();
                }
                await Promise.allSettled([agentsReady, wakeWordsReady]);
            } catch (error) {
                console.error("Failed to initialise settings:", error);
            } finally {
                runDevicePanelScripts();
                window.SettingsNavigation?.init();
            }
            window.ServiceStatus?.fetchStatus?.();
            window.LogPanel?.bindUI?.(cfg);
            window.BillyVersionUI?.refresh();
            window.ReleaseNotes?.refresh();
            window.MobileSplitView?.bindAll();
            return;
        }

        window.MobileSplitView?.bindAll();
    };

    // A device's settings panel brings its own inline script. A page mounted
    // from fetched HTML never runs inline scripts, so run each one once here;
    // on a full page load the browser already ran it and marked it.
    const runDevicePanelScripts = () => {
        document.querySelectorAll("#main-content script[data-device-panel]").forEach((original) => {
            if (original.dataset.ran) return;
            original.dataset.ran = "true";
            const script = document.createElement("script");
            script.textContent = original.textContent;
            original.after(script);
        });
    };

    let settingsDraft = null;

    const swapMainContent = (nextMain) => {
        const currentMain = getMainContent();
        if (!currentMain || !nextMain) return null;
        if (currentMain.dataset.page === "settings") {
            settingsDraft = window.SettingsNavigation?.hasDraft(currentMain.querySelector("#config-form"))
                ? {main: currentMain, title: document.title} : null;
        }
        currentMain.replaceWith(nextMain);
        return nextMain;
    };

    const loadPage = async (url, { pushState = true } = {}) => {
        const settingsDestination = getPageNameFromPath(new URL(url, window.location.origin).pathname) === "settings";
        if (settingsDestination && getMainContent()?.dataset.page === "settings") {
            // Category links share the original form, including unsaved secrets
            // and files. Never fetch or mount a new form for another category.
            if (pushState && new URL(url, window.location.origin).href !== window.location.href) {
                window.history.pushState({url}, "", url);
            }
            window.SettingsNavigation?.restore();
            updateActiveNav("settings");
            return;
        }
        if (settingsDestination && settingsDraft) {
            const draft = settingsDraft;
            swapMainContent(draft.main);
            document.title = draft.title;
            if (pushState) window.history.pushState({url}, "", url);
            updateActiveNav("settings");
            await initializePage("settings");
            window.scrollTo({top: 0, behavior: "auto"});
            return;
        }
        const response = await fetch(url, {
            headers: {
                "X-Requested-With": "XMLHttpRequest",
            },
        });

        if (!response.ok) {
            throw new Error(`Failed to load page: ${response.status}`);
        }

        const html = await response.text();
        const parser = new DOMParser();
        const nextDocument = parser.parseFromString(html, "text/html");
        const nextMain = nextDocument.getElementById("main-content");

        if (!nextMain) {
            window.location.href = url;
            return;
        }

        const mountedMain = swapMainContent(nextMain);
        const nextTitle = nextDocument.querySelector("title")?.textContent;
        const pageName = mountedMain?.dataset.page || getPageNameFromPath(new URL(url, window.location.origin).pathname);

        if (nextTitle) {
            document.title = nextTitle;
        }
        if (pushState) {
            window.history.pushState({ url }, "", url);
        }

        updateActiveNav(pageName);
        await initializePage(pageName);
        window.scrollTo({ top: 0, behavior: "auto" });
    };

    const shouldHandleLink = (event, link) => {
        if (!link) return false;
        if (event.defaultPrevented) return false;
        if (event.button !== 0) return false;
        if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return false;

        const url = new URL(link.href, window.location.origin);
        if (
            url.pathname === window.location.pathname &&
            url.search === window.location.search
        ) {
            return false;
        }
        return url.origin === window.location.origin && Boolean(getPageNameFromPath(url.pathname));
    };

    const bindUI = () => {
        if (document.body.dataset.pageRouterBound === "true") return;
        document.body.dataset.pageRouterBound = "true";

        document.addEventListener("click", async (event) => {
            const link = event.target.closest("[data-page-link]");
            if (!shouldHandleLink(event, link)) return;

            event.preventDefault();

            try {
                await loadPage(link.href);
            } catch (error) {
                console.error("Failed to navigate page:", error);
                window.location.href = link.href;
            }
        });

        window.addEventListener("popstate", async () => {
            const pageName = getPageNameFromPath(window.location.pathname);
            if (!pageName) return;
            if (pageName === "settings" && getMainContent()?.dataset.page === "settings") {
                window.SettingsNavigation?.restore();
                return;
            }

            try {
                await loadPage(window.location.href, { pushState: false });
            } catch (error) {
                console.error("Failed to restore page:", error);
                window.location.reload();
            }
        });
    };

    // A tab left open across a Pi reboot/service restart won't automatically
    // recover its data once the backend comes back - the websocket reconnects
    // (see websocket.js), but nothing re-fetches whatever the current page
    // loaded on its own initial render. Re-run that page's init logic (the
    // same one every SPA navigation already uses) once the connection is
    // confirmed back after a real drop, instead of requiring a manual refresh.
    let sawDisconnect = false;

    window.addEventListener("billy:websocket:disconnected", () => {
        sawDisconnect = true;
    });

    window.addEventListener("billy:websocket:connected", () => {
        if (!sawDisconnect) return;
        sawDisconnect = false;
        // A UI-initiated restart already has its own full-reload flow (see
        // LoadingOverlay.waitForReload) - don't race it with a soft refresh.
        if (window.LoadingOverlay?.shouldReloadOnReconnect?.()) return;
        const pageName = getPageNameFromPath(window.location.pathname);
        if (pageName) {
            initializePage(pageName);
        }
    });

    return {
        bindUI,
        loadPage,
        initializePage,
        updateActiveNav,
    };
})();

window.MainPageRouter = MainPageRouter;
