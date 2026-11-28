#!/usr/bin/env python3
"""Adapt the pinned TeleVip Next LSPosed module for the RAZ Android client."""
from __future__ import annotations

import re
import sys
from pathlib import Path

MODULE_APPLICATION_ID = "com.rm007.raz.extensions"
TARGET_PACKAGES = ("com.rm007.raz", "com.rm007.raz.beta")


def replace_once(path: Path, old: str, new: str, label: str) -> None:
    source = path.read_text(encoding="utf-8")
    if old in source:
        source = source.replace(old, new, 1)
    elif new not in source:
        raise RuntimeError(f"Could not locate expected upstream anchor for {label}: {path}")
    path.write_text(source, encoding="utf-8")


def add_scope_array_items(path: Path) -> None:
    source = path.read_text(encoding="utf-8")
    pattern = re.compile(r'(<string-array\s+name="xposedscope"[^>]*>)(.*?)(</string-array>)', re.S)
    matches = list(pattern.finditer(source))
    if len(matches) != 1:
        raise RuntimeError(f"Expected exactly one xposedscope array in {path}; found {len(matches)}")
    match = matches[0]
    body = match.group(2)
    additions = [f"        <item>{package}</item>" for package in TARGET_PACKAGES if f"<item>{package}</item>" not in body]
    if additions:
        replacement = match.group(1) + body.rstrip() + "\n" + "\n".join(additions) + "\n    " + match.group(3)
        source = source[:match.start()] + replacement + source[match.end():]
        path.write_text(source, encoding="utf-8")


def add_scope_list_items(path: Path) -> None:
    lines = path.read_text(encoding="utf-8").splitlines()
    for package in TARGET_PACKAGES:
        if package not in lines:
            lines.append(package)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main() -> int:
    if len(sys.argv) != 2 or sys.argv[1] in ("-h", "--help"):
        print("Usage: python3 scripts/prepare_televip.py <televip-checkout>")
        return 0 if len(sys.argv) == 2 else 2

    root = Path(sys.argv[1]).resolve()
    if not root.is_dir():
        raise SystemExit(f"TeleVip source checkout not found: {root}")

    app_gradle = root / "app/build.gradle"
    strings = root / "app/src/main/res/values/strings.xml"
    client_manager = root / "app/src/main/java/com/magiii/televipnext/Clients/ClientManager.java"
    scope_array = root / "app/src/main/res/values/arrays.xml"
    scope_list = root / "app/src/main/resources/META-INF/xposed/scope.list"
    updater = root / "app/src/main/java/com/magiii/televipnext/updater/UpdateManager.java"
    restart = root / "app/src/main/java/com/magiii/televipnext/ui/RestartTrampolineActivity.java"
    config_manager = root / "app/src/main/java/com/magiii/televipnext/Configs/ConfigManager.java"
    required = (app_gradle, strings, client_manager, scope_array, scope_list, updater, restart, config_manager)
    missing = [str(path.relative_to(root)) for path in required if not path.is_file()]
    if missing:
        raise SystemExit("Unexpected TeleVip source layout; missing: " + ", ".join(missing))

    replace_once(
        app_gradle,
        'applicationId "com.magiii.televipnext"',
        f'applicationId "{MODULE_APPLICATION_ID}"',
        "companion application ID",
    )

    replace_once(
        strings,
        "<string name=\"app_name\">TeleVip Next</string>",
        "<string name=\"app_name\">RAZ Extensions</string>",
        "module display name",
    )
    replace_once(
        strings,
        "<string name=\"xposed_description\">Take full control of Telegram — more privacy, fewer limits. Free and open-source.</string>",
        "<string name=\"xposed_description\">RAZ Extensions — optional privacy, messages, media and interface features for RAZ through LSPosed.</string>",
        "module description",
    )

    replace_once(
        client_manager,
        '        Octogram("it.octogram.android", "OctoGram");',
        '        Octogram("it.octogram.android", "OctoGram"),\n'
        '        Raz("com.rm007.raz", "RAZ"),\n'
        '        RazBeta("com.rm007.raz.beta", "RAZ Beta");',
        "RAZ client recognition",
    )
    add_scope_array_items(scope_array)
    add_scope_list_items(scope_list)

    replace_once(
        updater,
        '    private static final String MODULE_PACKAGE = "com.magiii.televipnext";',
        "    private static final String MODULE_PACKAGE = BuildConfig.APPLICATION_ID;",
        "companion updater package identity",
    )
    replace_once(
        restart,
        '.setClassName("com.magiii.televipnext", RestartTrampolineActivity.class.getName())',
        '.setClassName(com.magiii.televipnext.BuildConfig.APPLICATION_ID, RestartTrampolineActivity.class.getName())',
        "restart trampoline package identity",
    )

    # The upstream updater publishes the original TeleVip package, not the RAZ companion.
    # Disable its update controls and background checks; RAZ Extensions is versioned with RAZ.
    config_source = config_manager.read_text(encoding="utf-8")
    old_update_block = """        if (!ConfigPreferences.contains(Keys.AutoUpdateCheck)) {
            ConfigPreferences.putBoolean(Keys.AutoUpdateCheck, true);
        }
        updatesSettings = new ConfigItem(ConfigItem.HEADER, Keys.UpdatesSettings);
        items.add(updatesSettings);

        autoUpdateCheck = new ConfigItem(ConfigItem.SWITCH, Keys.AutoUpdateCheck,
                ConfigPreferences.getBoolean(Keys.AutoUpdateCheck), null);
        items.add(autoUpdateCheck);

        checkForUpdates = new ConfigItem(ConfigItem.TEXT, Keys.CheckForUpdates);
        items.add(checkForUpdates);

        items.add(shadows);"""
    new_update_block = """        // RAZ Extensions is distributed with the matching RAZ build.
        // Never offer the upstream TeleVip updater, whose APK has a different application ID.
        ConfigPreferences.putBoolean(Keys.AutoUpdateCheck, false);
        updatesSettings = null;
        autoUpdateCheck = null;
        checkForUpdates = null;"""
    if old_update_block in config_source:
        config_source = config_source.replace(old_update_block, new_update_block, 1)
    elif new_update_block not in config_source:
        raise RuntimeError("Could not safely disable the upstream TeleVip updater controls")
    config_manager.write_text(config_source, encoding="utf-8")

    # Final invariants: both stable and beta RAZ packages must be registered in every scope.
    for package in TARGET_PACKAGES:
        if package not in scope_array.read_text(encoding="utf-8"):
            raise RuntimeError(f"Missing {package} from the Android Xposed scope array")
        if package not in scope_list.read_text(encoding="utf-8").splitlines():
            raise RuntimeError(f"Missing {package} from the libxposed scope list")
        if package not in client_manager.read_text(encoding="utf-8"):
            raise RuntimeError(f"Missing {package} from ClientManager")
    if MODULE_APPLICATION_ID not in app_gradle.read_text(encoding="utf-8"):
        raise RuntimeError("The companion application ID was not applied")

    print("Prepared RAZ Extensions (TeleVip Next) for:")
    for package in TARGET_PACKAGES:
        print(f"  - {package}")
    print(f"Companion package: {MODULE_APPLICATION_ID}")
    print("The original upstream TeleVip auto-updater has been disabled.")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, RuntimeError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        raise SystemExit(1)
