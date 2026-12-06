"""A device's names and images (billy_runtime/theme.py and the /theme/ route)."""

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from billy_runtime import theme


ROOT = Path(__file__).resolve().parents[1]


def install(root: Path, name="demo", theme_json=None, files=()):
    """An extension device in <root>/private/<name> with an optional theme."""
    folder = root / "private" / name
    folder.mkdir(parents=True)
    (folder / "__init__.py").write_text("")
    if theme_json is not None or files:
        (folder / "theme").mkdir()
    if theme_json is not None:
        text = theme_json if isinstance(theme_json, str) else json.dumps(theme_json)
        (folder / "theme" / "theme.json").write_text(text)
    for relative, content in files:
        path = folder / "theme" / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
    return folder


def test_the_fish_keeps_billys_names(tmp_path):
    assert theme.theme_dir(tmp_path) is None
    assert theme.load(tmp_path) == theme.DEFAULTS
    assert theme.load(tmp_path)["hotspot_ssid"] == "Billy_Bassistant"


def test_a_device_overrides_only_what_it_names(tmp_path):
    install(
        tmp_path,
        theme_json={"product_name": "Demo Product", "hotspot_ssid": "Demo_Setup"},
    )
    current = theme.load(tmp_path)
    assert current["product_name"] == "Demo Product"
    assert current["hotspot_ssid"] == "Demo_Setup"
    assert current["name"] == "Billy"  # left out: the default


def test_the_configured_device_wins_over_the_only_one(tmp_path):
    install(tmp_path, "first", theme_json={"product_name": "First"})
    install(tmp_path, "second", theme_json={"product_name": "Second"})
    assert theme.load(tmp_path)["product_name"] == "Billy Bassistant"  # two: the fish
    (tmp_path / ".env").write_text("BILLY_DEVICE=private.second.device:Device\n")
    assert theme.load(tmp_path)["product_name"] == "Second"
    (tmp_path / ".env").write_text("BILLY_DEVICE=fish\n")
    assert theme.theme_dir(tmp_path) is None


@pytest.mark.parametrize(
    "theme_json",
    [
        "{not json",
        "[1, 2]",
        {"hotspot_ssid": "x" * 33},
        {"hotspot_ssid": "evil\"; rm -rf /"},
        {"product_name": ""},
        {"name": "two\nlines"},
        {"name": 42},
        {"persona_icon": "set meal; color:red"},
    ],
)
def test_invalid_values_fall_back_to_billy(tmp_path, theme_json):
    install(tmp_path, theme_json=theme_json)
    assert theme.load(tmp_path) == theme.DEFAULTS


BORDEAUX = ["#4C0519", "#7f1d1d", "#3b0a14", "#9f1239", "#5b0e1f", "#1c1917"]


def test_background_colours_of_the_device(tmp_path):
    assert theme.background(tmp_path) is None  # the fish: the stylesheet's
    install(tmp_path, theme_json={"product_name": "Demo", "background": BORDEAUX})
    assert theme.background(tmp_path) == [c.lower() for c in BORDEAUX]
    assert "background" not in theme.load(tmp_path)  # not a text value


@pytest.mark.parametrize(
    "value",
    [
        BORDEAUX[:5],
        BORDEAUX + ["#000000"],
        BORDEAUX[:5] + ["red"],
        BORDEAUX[:5] + ["#12345"],
        BORDEAUX[:5] + ["#123456; color: red"],
        BORDEAUX[:5] + [42],
        "#4c0519",
        {"one": "#4c0519"},
    ],
)
def test_invalid_background_is_ignored_as_a_whole(tmp_path, value):
    install(tmp_path, theme_json={"background": value})
    assert theme.background(tmp_path) is None


def test_background_of_a_damaged_theme_is_the_fishs(tmp_path):
    install(tmp_path, theme_json="{not json")
    assert theme.background(tmp_path) is None


def test_palette_keeps_only_known_keys_and_colours(tmp_path):
    install(
        tmp_path,
        theme_json={
            "palette": {
                "emerald-500": "#C99A3E",
                "zinc-900": "#211618",
                "menu": "#2a1519",
                "on-emerald": "#1c1208",
                "emerald-450": "#ffffff",  # not a step
                "violet-500": "#ffffff",  # not a role hue
                "on-zinc": "#ffffff",  # not a filled button
                "rose-500": "red",
                "cyan-300": "#fff",
                "amber-400": "#123456; color: red",
                "card": "#000000",
            }
        },
    )
    assert theme.palette(tmp_path) == {
        "emerald-500": "#c99a3e",
        "zinc-900": "#211618",
        "menu": "#2a1519",
        "on-emerald": "#1c1208",
    }


def test_palette_css_sets_utilities_components_and_labels(tmp_path):
    install(
        tmp_path,
        theme_json={
            "palette": {
                "emerald-500": "#c99a3e",
                "menu": "#2a1519",
                "on-emerald": "#1c1208",
            }
        },
    )
    assert theme.palette_css(tmp_path) == (
        ":root { --color-emerald-500: #c99a3e; --ui-emerald-500: #c99a3e;"
        " --ui-menu: #2a1519; }\n"
        ":is(button, a, label).bg-emerald-600 { color: #1c1208 !important; }"
    )


@pytest.mark.parametrize("value", [None, [], "#ffffff", {}, {"nothing": "#ffffff"}])
def test_no_palette_is_the_fishs(tmp_path, value):
    install(tmp_path, theme_json={"palette": value})
    assert theme.palette(tmp_path) == {}
    assert theme.palette_css(tmp_path) is None


def test_palette_of_a_damaged_theme_is_the_fishs(tmp_path):
    install(tmp_path, theme_json="{not json")
    assert theme.palette_css(tmp_path) is None


WEB = Path(__file__).parents[1] / "application" / "webconfig"


def _component_tokens() -> set[str]:
    css = (WEB / "tailwind" / "src" / "input.css").read_text(encoding="utf-8")
    return set(re.findall(r"^\s*(--ui-[\w-]+):", css, re.M))


def test_every_component_colour_is_a_palette_key():
    # Each --ui- token can be recoloured by a palette, and nothing reads one
    # that does not exist.
    keys = {
        f"{hue}-{step}" for hue in theme.PALETTE_HUES for step in theme.PALETTE_STEPS
    }
    keys.update(theme.PALETTE_SURFACES)
    defined = _component_tokens()
    assert {t[len("--ui-") :] for t in defined} <= keys
    used = set()
    for path in [
        WEB / "tailwind" / "src" / "input.css",
        *WEB.glob("templates/**/*.html"),
        *WEB.glob("static/js/*.js"),
    ]:
        used.update(
            re.findall(r"--ui-[a-z]+(?:-[a-z0-9]+)*", path.read_text(encoding="utf-8"))
        )
    assert used <= defined


def test_component_rules_do_not_write_out_role_colours():
    # A role colour written out cannot follow a device palette: use its
    # --ui- token (input.css, "Component colours").
    css = (WEB / "tailwind" / "src" / "input.css").read_text(encoding="utf-8")
    tokens = css[css.index("@layer base {\n    :root {") :]
    tokens = tokens[: tokens.index("\n}\n")]
    # The rainbow (song LED mode) and the waveform lanes are pictures, not
    # roles; they keep their colours on every device. The page gradient has
    # its own theme key ("background").
    rules = "\n".join(
        line
        for line in css.replace(tokens, "").splitlines()
        if not re.search(r"#ff3b6f|--wf-|--page-bg-", line)
    )
    values = re.findall(r"--ui-[\w-]+: (#[0-9a-f]{6});", tokens)
    assert len(values) > 30
    for value in values:
        assert value not in rules.lower(), value


def test_images_come_from_the_theme_folder_only(tmp_path):
    install(tmp_path, theme_json={}, files=[("images/status-active.png", b"png")])
    (tmp_path / "private" / "secret.txt").write_text("no")
    assert theme.asset("images/status-active.png", tmp_path).read_bytes() == b"png"
    assert theme.asset("images/status-inactive.png", tmp_path) is None
    assert theme.asset("../../secret.txt", tmp_path) is None
    assert theme.asset("images/../../__init__.py", tmp_path) is None


def test_persona_presets_of_the_device(tmp_path):
    assert theme.persona_presets(tmp_path) is None
    install(
        tmp_path, theme_json={}, files=[("personas/caller/persona.ini", b"[meta]\n")]
    )
    assert theme.persona_presets(tmp_path).name == "personas"


def test_display_name_is_the_hostname(monkeypatch):
    monkeypatch.setattr(
        os, "uname", lambda: os.uname_result(("", "billyphone", "", "", ""))
    )
    assert theme.display_name() == "Billyphone"
    monkeypatch.setattr(
        os, "uname", lambda: os.uname_result(("", "raspberrypi", "", "", ""))
    )
    assert theme.display_name({"name": "Demo"}) == "Demo"


def test_command_line_prints_one_value(tmp_path):
    install(tmp_path, theme_json={"hotspot_ssid": "Demo_Setup"})
    run = subprocess.run(
        [sys.executable, "-m", "billy_runtime.theme", "hotspot_ssid"],
        cwd=ROOT,
        env={**os.environ, "BILLY_INSTALL_ROOT": str(tmp_path)},
        capture_output=True,
        text=True,
        check=True,
    )
    assert run.stdout == "Demo_Setup\n"
    assert theme.main(["unknown"]) == 2


def test_hotspot_script_asks_the_theme_for_its_name(tmp_path):
    # wifi_check.sh reads the SSID through theme_value, with a fallback.
    install(tmp_path, theme_json={"hotspot_ssid": "Demo_Setup"})
    script = (ROOT / "setup" / "wifi_check.sh").read_text()
    function = script[
        script.index("theme_value() {") : script.index("UNIFIED_HOTSPOT_SSID=")
    ]
    run = subprocess.run(
        ["bash", "-c", function + 'theme_value hotspot_ssid'],
        env={
            **os.environ,
            "PROJECT_ROOT": str(ROOT),
            "BILLY_INSTALL_ROOT": str(tmp_path),
        },
        capture_output=True,
        text=True,
        check=True,
    )
    assert run.stdout.strip() == "Demo_Setup"
    assert 'UNIFIED_HOTSPOT_SSID="Billy_Bassistant"' in script  # the fallback


def test_theme_route_serves_the_device_image_else_the_core_one(tmp_path, monkeypatch):
    from flask import Flask

    sys.path.insert(0, str(ROOT / "application"))
    from webconfig.app import theme as web_theme

    install(tmp_path, theme_json={}, files=[("images/status-active.png", b"device")])
    monkeypatch.setattr(theme, "INSTALL_ROOT", tmp_path)
    monkeypatch.setattr(
        theme, "theme_dir", lambda root=None, _real=theme.theme_dir: _real(tmp_path)
    )
    static = tmp_path / "static" / "images"
    static.mkdir(parents=True)
    (static / "status-active.png").write_bytes(b"core")
    (static / "status-inactive.png").write_bytes(b"core-inactive")
    app = Flask("theme-test", static_folder=str(tmp_path / "static"))
    app.register_blueprint(web_theme.bp)
    client = app.test_client()
    assert client.get("/theme/images/status-active.png").data == b"device"
    assert client.get("/theme/images/status-inactive.png").data == b"core-inactive"
    assert client.get("/theme/images/missing.png").status_code == 404


ALLOWED = re.compile(
    r"default\('Billy[^']*'\)|<!--.*?-->|\{#.*?#\}|Billy Project Releases"
    r"|X-Billy-Update|//.*$|console\.\w+\(.*\)|'None \(Billy fish\)'"
    r"|\|\| 'Billy'|'Billy';$|this Billy by"
)


@pytest.mark.parametrize("pattern", ["templates/**/*.html", "static/js/*.js"])
def test_no_hard_coded_billy_in_text_the_user_reads(pattern):
    # docs/design-system.md 4.5: the name comes from the hostname (theme.py).
    web = ROOT / "application" / "webconfig"
    found = []
    for path in sorted(web.glob(pattern)):
        if path.name.endswith(".min.js") or path.name == "marked-min.js":
            continue
        for number, line in enumerate(path.read_text().splitlines(), 1):
            if re.search(r"\bBilly\b", ALLOWED.sub("", line)):
                found.append(f"{path.relative_to(web)}:{number}: {line.strip()[:80]}")
    assert not found, "\n".join(found)


def test_messages_use_the_devices_name(tmp_path, monkeypatch):
    monkeypatch.setattr(theme, "display_name", lambda *_: "Telephone")
    assert (
        theme.named("Installing; Billy pauses briefly. Restart Billy.", tmp_path)
        == "Installing; Telephone pauses briefly. Restart Telephone."
    )
    for unchanged in (
        "Join Billy_Bassistant",
        "https://github.com/Thokoop/Billy-B-assistant",
        "/srv/Billy/file",
        "",
        None,
    ):
        assert theme.named(unchanged, tmp_path) == unchanged


def test_software_status_names_the_device_in_an_older_updaters_messages(
    tmp_path, monkeypatch
):
    from billy_runtime import system_packages, updates

    monkeypatch.setattr(theme, "display_name", lambda *_: "Telephone")
    monkeypatch.setattr(
        system_packages, "status", lambda *_: {"message": "Billy pauses briefly"}
    )
    monkeypatch.setattr(updates, "state", lambda _: {})
    monkeypatch.setattr(updates, "selection", lambda _: ({"version": "1"}, tmp_path))
    work = {
        "id": "a",
        "state": "validating",
        "message": "Checking Billy and the web interface…",
    }
    monkeypatch.setattr(updates, "job", lambda _: work)
    result = updates.status(tmp_path)
    assert result["job"]["message"] == "Checking Telephone and the web interface…"
    assert result["packages"]["message"] == "Telephone pauses briefly"
    assert "Billy" in work["message"]  # the stored job is left alone
