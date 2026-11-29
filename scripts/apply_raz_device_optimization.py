#!/usr/bin/env python3
"""Apply RAZ device-aware typography, composer-theme, transfer and blur fixes."""
from __future__ import annotations

import re
import sys
from pathlib import Path


def replace_once(path: Path, old: str, new: str, label: str) -> None:
    source = path.read_text(encoding="utf-8")
    if old in source:
        source = source.replace(old, new, 1)
    elif new not in source:
        raise RuntimeError(f"Could not locate {label}: {path}")
    path.write_text(source, encoding="utf-8")


def main() -> int:
    if len(sys.argv) != 2 or sys.argv[1] in ("-h", "--help"):
        print("Usage: python3 scripts/apply_raz_device_optimization.py <telegram-source-dir>")
        return 0 if len(sys.argv) == 2 else 2

    upstream = Path(sys.argv[1]).resolve()
    java = upstream / "TMessagesProj/src/main/java"
    messenger = java / "org/telegram/messenger"
    ui = java / "org/telegram/ui"
    utilities = messenger / "AndroidUtilities.java"
    styles_path = upstream / "TMessagesProj/src/main/res/values/styles.xml"
    upload = messenger / "FileUploadOperation.java"
    download = messenger / "FileLoadOperation.java"
    composer = ui / "Components/ChatActivityEnterView.java"
    tabs = ui / "MainTabsActivity.java"

    required = (utilities, styles_path, upload, download, composer, tabs)
    missing = [str(path.relative_to(upstream)) for path in required if not path.is_file()]
    if missing:
        raise RuntimeError("Missing pinned Telegram files: " + ", ".join(missing))

    # Route every Telegram-provided text font asset through the cached RAZ composite font.
    # Preserve monospace for code-like content and let the custom fallback choose Noto Sans Arabic
    # for Persian/Arabic glyphs while Inter renders Latin text.
    source = utilities.read_text(encoding="utf-8")
    old_font_gate = '''            if (assetPath != null && (
                    assetPath.endsWith("rregular.ttf") ||
                    assetPath.endsWith("rmedium.ttf") ||
                    assetPath.endsWith("rbold.ttf") ||
                    assetPath.endsWith("rmediumitalic.ttf"))) {
                if (!typefaceCache.containsKey(assetPath)) {
                    int razStyle = Typeface.NORMAL;
                    if (assetPath.endsWith("rmedium.ttf") || assetPath.endsWith("rbold.ttf")) {
                        razStyle = Typeface.BOLD;
                    } else if (assetPath.endsWith("rmediumitalic.ttf")) {
                        razStyle = Typeface.BOLD_ITALIC;
                    } else if (assetPath.endsWith("ritalic.ttf")) {
                        razStyle = Typeface.ITALIC;
                    }
                    typefaceCache.put(assetPath, Typeface.create(getRazTypeface(), razStyle));
                }
                return typefaceCache.get(assetPath);
            }'''
    new_font_gate = '''            if (assetPath != null && assetPath.startsWith("fonts/")
                    && !assetPath.toLowerCase(java.util.Locale.US).contains("mono")) {
                if (!typefaceCache.containsKey(assetPath)) {
                    String razName = assetPath.toLowerCase(java.util.Locale.US);
                    boolean razItalic = razName.contains("italic");
                    int razWeight = Typeface.NORMAL;
                    if (razName.contains("extrabold") || razName.contains("extra_bold")
                            || razName.contains("black")) {
                        razWeight = 800;
                    } else if (razName.contains("bold") || razName.contains("medium")) {
                        razWeight = 700;
                    }
                    Typeface razFont;
                    if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.P) {
                        razFont = Typeface.create(getRazTypeface(), razWeight, razItalic);
                    } else {
                        int razStyle = razItalic
                                ? (razWeight >= 700 ? Typeface.BOLD_ITALIC : Typeface.ITALIC)
                                : (razWeight >= 700 ? Typeface.BOLD : Typeface.NORMAL);
                        razFont = Typeface.create(getRazTypeface(), razStyle);
                    }
                    typefaceCache.put(assetPath, razFont);
                }
                return typefaceCache.get(assetPath);
            }'''
    replace_once(utilities, old_font_gate, new_font_gate, "central RAZ typeface routing")
    updated_utilities = utilities.read_text(encoding="utf-8")
    for needle in ('private static Typeface getRazTypeface()', 'assetPath.startsWith("fonts/")',
                   'getRazTypeface(), razWeight, razItalic'):
        if needle not in updated_utilities:
            raise RuntimeError("RAZ font validation failed: " + needle)

    # Put Inter on the actual root themes as well as MyTextViewStyle/EditText styles.
    # Android's built-in script fallback covers Persian/Arabic for platform widgets.
    styles = styles_path.read_text(encoding="utf-8")
    for style_name in ("Theme.TMessages.Start", "Theme.TMessages", "Theme.TMessages.Dark",
                       "ActionBar.Transparent.TMessages.Item"):
        pattern = re.compile(r'(<style\s+name="' + re.escape(style_name) + r'"[^>]*>)')
        match = pattern.search(styles)
        if not match:
            raise RuntimeError("Could not locate font root style: " + style_name)
        end = styles.find("</style>", match.end())
        if end < 0:
            raise RuntimeError("Unclosed style: " + style_name)
        block = styles[match.start():end]
        if 'name="android:fontFamily"' not in block:
            styles = styles[:match.end()] + '\n        <item name="android:fontFamily">@font/raz_inter</item>' + styles[match.end():]
    styles_path.write_text(styles, encoding="utf-8")

    # Rebuild updateParams as one coherent method so the RAZ preset is applied
    # after native defaults and maxCdnParts is always calculated from Telegram's real limit.
    download_source = download.read_text(encoding="utf-8")
    update_pattern = re.compile(r'(?m)^    private void updateParams\(\) \{\n.*?^    \}', re.S)
    update_method = '''    private void updateParams() {
        if ((preloadPrefixSize > 0 || MessagesController.getInstance(currentAccount).getfileExperimentalParams)
                && !forceSmallChunk) {
            downloadChunkSizeBig = 1024 * 512;
            maxDownloadRequests = 8;
            maxDownloadRequestsBig = 8;
        } else {
            downloadChunkSizeBig = 1024 * 128;
            maxDownloadRequests = 4;
            maxDownloadRequestsBig = 4;
        }

        int razDownloadMode = RazFeaturePreferences.getDownloadSpeedMode();
        if (razDownloadMode > 0 && !forceSmallChunk) {
            downloadChunkSizeBig = razDownloadMode == 2 ? 1024 * 512 : 1024 * 256;
            maxDownloadRequests = 8;
            maxDownloadRequestsBig = 8;
        }
        maxCdnParts = (int) (FileLoader.DEFAULT_MAX_FILE_SIZE / downloadChunkSizeBig);
    }'''
    download_source, method_count = update_pattern.subn(update_method, download_source, count=1)
    if method_count != 1:
        raise RuntimeError("Could not replace FileLoadOperation.updateParams() safely")
    download.write_text(download_source, encoding="utf-8")
    updated_download = download.read_text(encoding="utf-8")
    if "maxCdnParts = (int) (FileLoader.DEFAULT_MAX_FILE_SIZE / downloadChunkSizeBig);" not in updated_download:
        raise RuntimeError("Native CDN part calculation was unexpectedly changed")

    # Remove the arbitrary RAZ-only 64-request ceiling. Telegram's existing byte budget,
    # chunk sizing, slow-network branch and server limits continue to bound concurrency.
    old_upload_boost = '''                if (RazFeaturePreferences.isEnabled("upload_speed_boost") && !slowNetwork) {
                    maxRequestsCount = Math.min(64, maxRequestsCount + 4);
                }'''
    new_upload_boost = '''                if (RazFeaturePreferences.isEnabled("upload_speed_boost") && !slowNetwork) {
                    maxRequestsCount += 4;
                }'''
    replace_once(upload, old_upload_boost, new_upload_boost, "remove RAZ-only upload concurrency ceiling")

    # Make the composer use the active theme's input-panel color from first draw.
    old_hardcoded_color = "razComposeBackground.setColor(Color.argb(218, 22, 26, 35));"
    new_theme_color = "razComposeBackground.setColor(getThemedColor(Theme.key_chat_messagePanelBackground));"
    replace_once(composer, old_hardcoded_color, new_theme_color, "theme-aware composer initial fill")
    old_hardcoded_stroke = "razComposeBackground.setStroke(dp(1), Color.argb(108, 154, 184, 230));"
    new_theme_stroke = "razComposeBackground.setStroke(dp(1), ColorUtils.setAlphaComponent(getThemedColor(Theme.key_chat_messagePanelHint), 112));"
    replace_once(composer, old_hardcoded_stroke, new_theme_stroke, "theme-aware composer initial border")

    # Rebuild the input container background only during theme updates, not on every draw/frame.
    # This fixes the black composer remaining after switching to a light theme.
    update_anchor = '''    @Override
    public void updateColors() {
        if (messageSendPreview != null) {'''
    update_replacement = '''    @Override
    public void updateColors() {
        if (messageEditTextContainer != null) {
            android.graphics.drawable.GradientDrawable razComposeBackground =
                    new android.graphics.drawable.GradientDrawable();
            razComposeBackground.setColor(getThemedColor(Theme.key_chat_messagePanelBackground));
            razComposeBackground.setCornerRadius(dp(25));
            razComposeBackground.setStroke(dp(1), ColorUtils.setAlphaComponent(
                    getThemedColor(Theme.key_chat_messagePanelHint), 112));
            messageEditTextContainer.setBackground(razComposeBackground);
        }
        if (messageEditText != null) {
            messageEditText.setTextColor(getThemedColor(Theme.key_chat_messagePanelText));
            messageEditText.setLinkTextColor(getThemedColor(Theme.key_chat_messageLinkOut));
            messageEditText.setHighlightColor(getThemedColor(Theme.key_chat_inTextSelectionHighlight));
            messageEditText.setHintColor(getThemedColor(Theme.key_chat_messagePanelHint));
            messageEditText.setHintTextColor(getThemedColor(Theme.key_chat_messagePanelHint));
            messageEditText.setCursorColor(getThemedColor(Theme.key_chat_messagePanelCursor));
            messageEditText.setHandlesColor(getThemedColor(Theme.key_chat_TextSelectionCursor));
        }
        if (messageSendPreview != null) {'''
    replace_once(composer, update_anchor, update_replacement, "refresh composer background when theme changes")

    # Respect Android/Telegram Lite Mode. The prior branding patch forced the GPU glass path on.
    replace_once(tabs,
            "iBlur3FactoryGlass.setLiquidGlassEffectAllowed(true);",
            "iBlur3FactoryGlass.setLiquidGlassEffectAllowed(LiteMode.isEnabled(LiteMode.FLAG_LIQUID_GLASS));",
            "respect Lite Mode for glass blur")
    replace_once(tabs,
            "tabsViewBackground.setRadius(dp(DialogsActivity.MAIN_TABS_HEIGHT / 2f));",
            "tabsViewBackground.setRadius(dp(Math.min(28f, DialogsActivity.MAIN_TABS_HEIGHT * 0.44f)));",
            "refine glass capsule radius")
    replace_once(tabs,
            "tabsViewBackground.setPadding(dp(DialogsActivity.MAIN_TABS_MARGIN - 0.334f));",
            "tabsViewBackground.setPadding(dp(Math.max(6f, DialogsActivity.MAIN_TABS_MARGIN * 0.55f)));",
            "reduce blur sampling footprint")
    replace_once(tabs,
            "fadeDrawable.setFadeHeight(dp(60), true);",
            "fadeDrawable.setFadeHeight(dp(44), true);",
            "reduce secondary blur fade area")

    # Last-pass assertions: fail the build if a previous regression reappears.
    checks = [
        (updated_utilities, 'assetPath.startsWith("fonts/")'),
        (updated_utilities, "getRazTypeface(), razWeight, razItalic"),
        (styles_path.read_text(encoding="utf-8"), '<item name="android:fontFamily">@font/raz_inter</item>'),
        (download.read_text(encoding="utf-8"), "downloadChunkSizeBig = razDownloadMode == 2 ? 1024 * 512 : 1024 * 256;"),
        (download.read_text(encoding="utf-8"), "FileLoader.DEFAULT_MAX_FILE_SIZE / downloadChunkSizeBig"),
        (upload.read_text(encoding="utf-8"), "maxRequestsCount += 4;"),
        (composer.read_text(encoding="utf-8"), "Theme.key_chat_messagePanelBackground"),
        (composer.read_text(encoding="utf-8"), "messageEditTextContainer.setBackground(razComposeBackground);"),
        (tabs.read_text(encoding="utf-8"), "LiteMode.isEnabled(LiteMode.FLAG_LIQUID_GLASS)"),
        (tabs.read_text(encoding="utf-8"), "setFadeHeight(dp(44), true)"),
    ]
    for source, needle in checks:
        if needle not in source:
            raise RuntimeError("Post-patch validation failed: " + needle)

    print("Applied RAZ device optimization:")
    print("  - RAZ composite font routed through all Telegram text-font asset paths (monospace excluded)")
    print("  - Root Android themes use Inter with Arabic-script platform fallback")
    print("  - Fast/Ultra downloads use 256/512 KiB chunks with eight in-flight requests")
    print("  - Telegram's native CDN part limit calculation preserved")
    print("  - Removed the extra RAZ-only upload request cap; native byte/network/server limits remain")
    print("  - Composer background follows dark/light theme and refreshes on theme change")
    print("  - Glass blur respects Lite Mode, with a smaller capsule/fade sampling area")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, RuntimeError) as exc:
        print("ERROR: " + str(exc), file=sys.stderr)
        raise SystemExit(1)
