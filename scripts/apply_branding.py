#!/usr/bin/env python3
"""Apply RAZ branding to a checkout of the official Telegram Android source."""
from __future__ import annotations

import json
import os
import re
import shutil
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def one(pattern: str, replacement, text: str, label: str, flags: int = 0) -> str:
    result, count = re.subn(pattern, replacement, text, count=1, flags=flags)
    if count != 1:
        raise RuntimeError(f"Expected one match for {label}; found {count}. Upstream may have changed.")
    return result


def set_string(xml: str, name: str, value: str) -> str:
    value = value.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    return one(
        rf'(<string\s+name="{re.escape(name)}">).*?(</string>)',
        lambda match: match.group(1) + value + match.group(2),
        xml,
        f"string {name}",
        re.S,
    )


def main() -> int:
    if len(sys.argv) > 1 and sys.argv[1] in ("-h", "--help"):
        print("Usage: TG_API_ID=... TG_API_HASH=... python3 scripts/apply_branding.py [upstream-dir]")
        print("For a build-only test, set RAZ_ALLOW_UPSTREAM_TEST_API=1 and leave both TG_API_* variables empty.")
        return 0

    upstream = Path(sys.argv[1] if len(sys.argv) > 1 else "upstream").resolve()
    if not upstream.is_dir():
        raise SystemExit(f"Upstream checkout not found: {upstream}")

    brand = json.loads((ROOT / "config/brand.json").read_text(encoding="utf-8"))
    app_name = str(brand["app_name"]).strip()
    debug_name = str(brand["app_name_debug"]).strip()
    package_id = str(brand["package_id"]).strip()
    if not app_name or not debug_name:
        raise SystemExit("app_name and app_name_debug may not be empty")
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*(\.[A-Za-z][A-Za-z0-9_]*)+", package_id):
        raise SystemExit(f"Invalid Android application ID: {package_id!r}")

    api_id_raw = os.environ.get("TG_API_ID", "").strip()
    api_hash = os.environ.get("TG_API_HASH", "").strip()
    use_upstream_test_api = False

    if not api_id_raw and not api_hash:
        if os.environ.get("RAZ_ALLOW_UPSTREAM_TEST_API", "").strip() != "1":
            raise SystemExit(
                "TG_API_ID/TG_API_HASH are missing. For a test-only build, explicitly set "
                "RAZ_ALLOW_UPSTREAM_TEST_API=1; for a functional app, provide your own credentials."
            )
        use_upstream_test_api = True
        print("WARNING: Building with the upstream sample API credentials for testing only; do not distribute this APK.")
    elif not api_id_raw or not api_hash:
        raise SystemExit("TG_API_ID and TG_API_HASH must either both be set or both be empty")
    elif not api_id_raw.isdigit() or int(api_id_raw) <= 0:
        raise SystemExit("TG_API_ID is invalid")
    elif not re.fullmatch(r"[0-9a-fA-F]{32}", api_hash):
        raise SystemExit("TG_API_HASH must be the 32-character value from my.telegram.org")

    gradle_props = upstream / "gradle.properties"
    vars_path = upstream / "TMessagesProj/src/main/java/org/telegram/messenger/BuildVars.java"
    strings_path = upstream / "TMessagesProj/src/main/res/values/strings.xml"
    manifest_path = upstream / "TMessagesProj/src/main/AndroidManifest.xml"
    app_gradle = upstream / "TMessagesProj_App/build.gradle"
    # Telegram keeps Google Services configuration in both the app and library module.
    # The APK application module consumes TMessagesProj_App/google-services.json.
    firebase_paths = (
        upstream / "TMessagesProj/google-services.json",
        upstream / "TMessagesProj_App/google-services.json",
    )
    required = (gradle_props, vars_path, strings_path, manifest_path, app_gradle, *firebase_paths)
    missing = [str(path.relative_to(upstream)) for path in required if not path.is_file()]
    if missing:
        raise SystemExit("Unexpected upstream source layout; missing: " + ", ".join(missing))

    text = gradle_props.read_text(encoding="utf-8")
    text = one(r"(?m)^APP_PACKAGE=.*$", f"APP_PACKAGE={package_id}", text, "APP_PACKAGE")
    gradle_props.write_text(text, encoding="utf-8")

    text = strings_path.read_text(encoding="utf-8")
    text = set_string(text, "AppName", app_name)
    text = set_string(text, "AppNameBeta", debug_name)
    strings_path.write_text(text, encoding="utf-8")

    text = vars_path.read_text(encoding="utf-8")
    if use_upstream_test_api:
        upstream_id = re.search(r"public static int APP_ID\s*=\s*(\d+)\s*;", text)
        upstream_hash = re.search(r'public static String APP_HASH\s*=\s*"([0-9a-fA-F]{32})"\s*;', text)
        if not upstream_id or int(upstream_id.group(1)) <= 0 or not upstream_hash:
            raise SystemExit("The pinned upstream source has no recognizable built-in test API credentials; refusing to build.")
    else:
        text = one(
            r"public static int APP_ID\s*=\s*\d+\s*;",
            f"public static int APP_ID = {int(api_id_raw)};",
            text,
            "BuildVars.APP_ID",
        )
        text = one(
            r'public static String APP_HASH\s*=\s*"[^"]*"\s*;',
            f'public static String APP_HASH = "{api_hash}";',
            text,
            "BuildVars.APP_HASH",
        )
    text = one(
        r"public static boolean CHECK_UPDATES\s*=\s*true\s*;",
        "public static boolean CHECK_UPDATES = false;",
        text,
        "BuildVars.CHECK_UPDATES",
    )
    text = one(
        r'"org\.telegram\.messenger\.beta"\.equals\(ApplicationLoader\.applicationContext\.getPackageName\(\)\)',
        f'"{package_id}.beta".equals(ApplicationLoader.applicationContext.getPackageName())',
        text,
        "BuildVars.isBetaApp package check",
    )
    text = one(
        r"public static boolean SUPPORTS_PASSKEYS\s*=\s*true\s*;",
        "public static boolean SUPPORTS_PASSKEYS = false;",
        text,
        "BuildVars.SUPPORTS_PASSKEYS",
    )
    vars_path.write_text(text, encoding="utf-8")

    # Build the two Android ARM ABIs we target: 32-bit ARMv7 and 64-bit ARM64.
    text = app_gradle.read_text(encoding="utf-8")
    text, count = re.subn(
        r'abiFilters\s+"armeabi-v7a",\s*"arm64-v8a",\s*"x86",\s*"x86_64"',
        'abiFilters "armeabi-v7a", "arm64-v8a"',
        text,
    )
    if count < 1:
        raise RuntimeError("Could not locate the upstream ABI filter list; refusing a partial patch")
    app_gradle.write_text(text, encoding="utf-8")

    manifest = manifest_path.read_text(encoding="utf-8")
    pattern = r'(<activity-alias\b(?:(?!>).)*?android:name="org\.telegram\.messenger\.DefaultIcon"(?:(?!>).)*?)(>)'

    def patch_alias(match: re.Match[str]) -> str:
        attrs = match.group(1)
        # activity-alias supports android:icon; roundIcon belongs on application.
        attrs = re.sub(r'\s+android:icon="[^"]*"', "", attrs)
        attrs = re.sub(r'\s+android:roundIcon="[^"]*"', "", attrs)
        attrs += ' android:icon="@drawable/raz_launcher"'
        return attrs + match.group(2)

    manifest, count = re.subn(pattern, patch_alias, manifest, count=1, flags=re.S)
    if count != 1:
        raise RuntimeError("Could not locate DefaultIcon launcher alias in AndroidManifest.xml")
    manifest_path.write_text(manifest, encoding="utf-8")

    # Change the beta Firebase client in BOTH module config files. Google Services
    # processing runs for TMessagesProj_App, so updating only TMessagesProj is insufficient.
    for firebase_path in firebase_paths:
        try:
            data = json.loads(firebase_path.read_text(encoding="utf-8"))
            matched = 0
            for client in data.get("client", []):
                app = client.get("client_info", {}).get("android_client_info", {})
                if app.get("package_name") == "org.telegram.messenger.beta":
                    app["package_name"] = package_id + ".beta"
                    matched += 1
            if matched != 1:
                raise RuntimeError(
                    f"{firebase_path.relative_to(upstream)}: expected one Firebase beta client; found {matched}"
                )
            firebase_path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        except (ValueError, TypeError) as exc:
            raise RuntimeError(f"Could not safely update {firebase_path.relative_to(upstream)}: {exc}") from exc

    # RAZ visual refresh: iOS-inspired dark materials, pinned fonts, and Arabic fallback.
    font_commit = "66928797f271fed5ee428544e7229685e2d90127"
    font_resource_dir = upstream / "TMessagesProj/src/main/res/font"
    font_resource_dir.mkdir(parents=True, exist_ok=True)
    font_sources = (
        (
            "Inter variable font",
            f"https://raw.githubusercontent.com/google/fonts/{font_commit}/ofl/inter/Inter%5Bopsz%2Cwght%5D.ttf",
            font_resource_dir / "raz_inter.ttf",
        ),
        (
            "Noto Sans Arabic variable font",
            f"https://raw.githubusercontent.com/google/fonts/{font_commit}/ofl/notosansarabic/NotoSansArabic%5Bwdth%2Cwght%5D.ttf",
            font_resource_dir / "raz_noto_arabic.ttf",
        ),
    )
    for font_label, font_url, font_path in font_sources:
        try:
            with urllib.request.urlopen(font_url, timeout=120) as response:
                font_bytes = response.read()
        except Exception as exc:
            raise RuntimeError(f"Could not download pinned {font_label}") from exc
        if len(font_bytes) < 100_000 or font_bytes[:4] not in (b"\x00\x01\x00\x00", b"OTTO"):
            raise RuntimeError(f"Downloaded {font_label} did not look like a valid TrueType/OpenType font")
        font_path.write_bytes(font_bytes)

    font_license_dir = upstream / "TMessagesProj/src/main/assets"
    font_license_dir.mkdir(parents=True, exist_ok=True)
    for license_name, license_url in (
        (
            "RAZ-Inter-OFL.txt",
            f"https://raw.githubusercontent.com/google/fonts/{font_commit}/ofl/inter/OFL.txt",
        ),
        (
            "RAZ-Noto-Sans-Arabic-OFL.txt",
            f"https://raw.githubusercontent.com/google/fonts/{font_commit}/ofl/notosansarabic/OFL.txt",
        ),
    ):
        try:
            with urllib.request.urlopen(license_url, timeout=60) as response:
                license_text = response.read().decode("utf-8")
        except Exception as exc:
            raise RuntimeError(f"Could not download font license {license_name}") from exc
        if "SIL OPEN FONT LICENSE Version 1.1" not in license_text:
            raise RuntimeError(f"Unexpected license content for {license_name}")
        (font_license_dir / license_name).write_text(license_text, encoding="utf-8")

    # Set the font for standard Android widgets while retaining Android's own fallback for
    # glyphs not covered by Inter. Canvas-based text will use Inter with Noto Sans Arabic fallback.
    styles_path = upstream / "TMessagesProj/src/main/res/values/styles.xml"
    styles = styles_path.read_text(encoding="utf-8")
    styles, count = re.subn(
        r'(<style name="MyTextViewStyle"[^>]*>\s*)',
        r'\1        <item name="android:fontFamily">@font/raz_inter</item>\n',
        styles,
        count=1,
    )
    if count != 1:
        raise RuntimeError("Could not attach Inter to MyTextViewStyle")
    styles, count = re.subn(
        r'(<style name="EditTextNoBackgroundStyle"[^>]*>\s*)',
        r'\1        <item name="android:fontFamily">@font/raz_inter</item>\n',
        styles,
        count=1,
    )
    if count != 1:
        raise RuntimeError("Could not attach Inter to EditTextNoBackgroundStyle")
    # Apply the RAZ font at theme level so every TextView/EditText/Button in the app uses it.
    for theme_style_name in ("Theme.TMessages.Start", "Theme.TMessages", "Theme.TMessages.Dark"):
        styles, count = re.subn(
            r'(<style name="' + re.escape(theme_style_name) + r'"[^>]*>\s*)',
            r'\1        <item name="android:fontFamily">@font/raz_inter</item>\n',
            styles,
            count=1,
        )
        if count != 1:
            raise RuntimeError(f"Could not attach the RAZ font to {theme_style_name}")

    # Avoid a white flash during launch; keep the initial surface consistent with RAZ dark mode.
    for style_name in ("Theme.TMessages.Start", "Theme.TMessages"):
        for item_name in ("android:colorBackground", "android:windowBackground"):
            pattern = (
                r'(<style name="' + re.escape(style_name) + r'".*?<item name="' +
                re.escape(item_name) + r'">)@android:color/white(</item>)'
            )
            styles, count = re.subn(pattern, r'\1#FF0B0D12\2', styles, count=1, flags=re.S)
            if count != 1:
                raise RuntimeError(f"Could not set dark launch surface {style_name}/{item_name}")
    styles_path.write_text(styles, encoding="utf-8")

    # Default to Telegram's existing dark theme only when the user has not chosen a theme.
    theme_java_path = upstream / "TMessagesProj/src/main/java/org/telegram/ui/ActionBar/Theme.java"
    theme_java = theme_java_path.read_text(encoding="utf-8")
    old_theme_lookup = '            String theme = preferences.getString("theme", null);'
    new_theme_lookup = '''            if (!preferences.getBoolean("raz_ios_style_v4_migrated", false)) {
                preferences.edit()
                        .putString("theme", "Dark")
                        .putString("nighttheme", "Dark")
                        .putBoolean("raz_ios_style_v4_migrated", true)
                        .apply();
            }
            String theme = preferences.getString("theme", "Dark");'''
    if old_theme_lookup in theme_java:
        theme_java = theme_java.replace(old_theme_lookup, new_theme_lookup, 1)
    elif 'raz_ios_style_v4_migrated' not in theme_java:
        raise RuntimeError("Could not migrate existing installs to the RAZ dark theme")
    # The bundled theme files are cached in the app's files dir. Refresh them whenever the
    # RAZ design revision changes so existing installs get the new iOS palette after an update.
    asset_file_anchor = '''    public static File getAssetFile(String assetName) {
        File file = new File(ApplicationLoader.getFilesDirFixed(), assetName);
        long size;'''
    asset_file_replacement = '''    public static File getAssetFile(String assetName) {
        File file = new File(ApplicationLoader.getFilesDirFixed(), assetName);
        if (assetName != null && assetName.toLowerCase().endsWith(".attheme")) {
            SharedPreferences razThemeCache = ApplicationLoader.applicationContext.getSharedPreferences("raz_theme_cache", Activity.MODE_PRIVATE);
            if (razThemeCache.getInt(assetName, 0) != 4) {
                try (InputStream razIn = ApplicationLoader.applicationContext.getAssets().open(assetName)) {
                    AndroidUtilities.copyFile(razIn, file);
                    razThemeCache.edit().putInt(assetName, 4).apply();
                } catch (Exception e) {
                    FileLog.e(e);
                }
                return file;
            }
        }
        long size;'''
    if asset_file_anchor in theme_java:
        theme_java = theme_java.replace(asset_file_anchor, asset_file_replacement, 1)
    elif 'raz_theme_cache' not in theme_java:
        raise RuntimeError("Could not refresh cached RAZ theme assets on update")
    theme_java_path.write_text(theme_java, encoding="utf-8")

    # Make the iOS-inspired navigation treatment visible by default, with a fuller floating glass dock.
    # Also make the conversation list breathe more like Telegram iOS instead of relying on colors alone.
    tabs_metrics_path = upstream / "TMessagesProj/src/main/java/org/telegram/ui/DialogsActivity.java"
    tabs_metrics = tabs_metrics_path.read_text(encoding="utf-8")
    old_tabs_metrics = "public static final int MAIN_TABS_HEIGHT = 56;\n    public static final int MAIN_TABS_MARGIN = 8;"
    new_tabs_metrics = "public static final int MAIN_TABS_HEIGHT = 64;\n    public static final int MAIN_TABS_MARGIN = 12;"
    if old_tabs_metrics in tabs_metrics:
        tabs_metrics = tabs_metrics.replace(old_tabs_metrics, new_tabs_metrics, 1)
    elif new_tabs_metrics not in tabs_metrics:
        raise RuntimeError("Could not tune the pinned main-tab dimensions")
    tabs_metrics_path.write_text(tabs_metrics, encoding="utf-8")

    tabs_activity_path = upstream / "TMessagesProj/src/main/java/org/telegram/ui/MainTabsActivity.java"
    tabs_activity = tabs_activity_path.read_text(encoding="utf-8")
    old_tab_max = "tabsView.setMaxWidth(dp(328 + DialogsActivity.MAIN_TABS_MARGIN * 2));"
    new_tab_max = "tabsView.setMaxWidth(dp(368 + DialogsActivity.MAIN_TABS_MARGIN * 2));"
    if old_tab_max in tabs_activity:
        tabs_activity = tabs_activity.replace(old_tab_max, new_tab_max, 1)
    elif new_tab_max not in tabs_activity:
        raise RuntimeError("Could not widen the floating RAZ navigation dock")
    old_liquid_toggle = "iBlur3FactoryGlass.setLiquidGlassEffectAllowed(LiteMode.isEnabled(LiteMode.FLAG_LIQUID_GLASS));"
    new_liquid_toggle = "iBlur3FactoryGlass.setLiquidGlassEffectAllowed(org.telegram.messenger.RazConfig.getBool(\"liquid_glass\", true));"
    if old_liquid_toggle in tabs_activity:
        tabs_activity = tabs_activity.replace(old_liquid_toggle, new_liquid_toggle, 1)
    elif new_liquid_toggle not in tabs_activity:
        raise RuntimeError("Could not enable the navigation-layer glass effect")
    old_glass_bg = "        tabsView.setBackground(tabsViewBackground);"
    new_glass_bg = (
        "        tabsView.setBackground(new android.graphics.drawable.LayerDrawable(new android.graphics.drawable.Drawable[] {"
        " tabsViewBackground, org.telegram.ui.Components.RazGlassDrawable.dockRim(dp(DialogsActivity.MAIN_TABS_HEIGHT / 2f), dp(DialogsActivity.MAIN_TABS_MARGIN - 0.334f)) }));"
    )
    if old_glass_bg in tabs_activity:
        tabs_activity = tabs_activity.replace(old_glass_bg, new_glass_bg, 1)
    elif "RazGlassDrawable.dockRim" not in tabs_activity:
        raise RuntimeError("Could not add the RAZ glass dock rim")
    tabs_activity_path.write_text(tabs_activity, encoding="utf-8")

    tabs_layout_path = upstream / "TMessagesProj/src/main/java/org/telegram/ui/MainTabsLayout.java"
    tabs_layout = tabs_layout_path.read_text(encoding="utf-8")
    old_selector_alpha = "selectorPaint.setColor(Theme.multAlpha(Theme.getColor(Theme.key_glass_tabSelected, resourcesProvider), 0.09f));"
    new_selector_alpha = "selectorPaint.setColor(Theme.multAlpha(Theme.getColor(Theme.key_glass_tabSelected, resourcesProvider), 0.24f));"
    if old_selector_alpha in tabs_layout:
        tabs_layout = tabs_layout.replace(old_selector_alpha, new_selector_alpha, 1)
    elif "Theme.multAlpha(Theme.getColor(Theme.key_glass_tabSelected, resourcesProvider), 0.24f)" not in tabs_layout and new_selector_alpha not in tabs_layout:
        raise RuntimeError("Could not tune the selected glass-tab capsule")
    old_selector_paint_decl = "    final Paint selectorPaint = new Paint(Paint.ANTI_ALIAS_FLAG);"
    new_selector_paint_decl = (
        "    final Paint selectorPaint = new Paint(Paint.ANTI_ALIAS_FLAG);\n"
        "    final Paint razSelectorStrokePaint = new Paint(Paint.ANTI_ALIAS_FLAG);"
    )
    if old_selector_paint_decl in tabs_layout:
        tabs_layout = tabs_layout.replace(old_selector_paint_decl, new_selector_paint_decl, 1)
    old_selector_draw = """            canvas.drawRoundRect(
                    x - sWidth / 2f, (getHeight() - sHeight) / 2f,
                    x + sWidth / 2f, (getHeight() + sHeight) / 2f,
                    sHeight / 2f, sHeight / 2f, selectorPaint);"""
    new_selector_draw = """            float razLeft = x - sWidth / 2f;
            float razRight = x + sWidth / 2f;
            float razTop = (getHeight() - sHeight) / 2f;
            float razBottom = (getHeight() + sHeight) / 2f;
            int razAccent = Theme.getColor(Theme.key_glass_tabSelected, resourcesProvider);
            selectorPaint.setShader(new android.graphics.LinearGradient(razLeft, razTop, razRight, razBottom,
                    new int[] { Theme.multAlpha(android.graphics.Color.WHITE, 0.22f), Theme.multAlpha(razAccent, 0.32f), Theme.multAlpha(razAccent, 0.12f) },
                    null, android.graphics.Shader.TileMode.CLAMP));
            canvas.drawRoundRect(razLeft, razTop, razRight, razBottom, sHeight / 2f, sHeight / 2f, selectorPaint);
            selectorPaint.setShader(null);
            razSelectorStrokePaint.setStyle(Paint.Style.STROKE);
            razSelectorStrokePaint.setStrokeWidth(org.telegram.messenger.AndroidUtilities.dp(1));
            razSelectorStrokePaint.setColor(Theme.multAlpha(android.graphics.Color.WHITE, 0.5f));
            canvas.drawRoundRect(razLeft + org.telegram.messenger.AndroidUtilities.dp(0.5f), razTop + org.telegram.messenger.AndroidUtilities.dp(0.5f),
                    razRight - org.telegram.messenger.AndroidUtilities.dp(0.5f), razBottom - org.telegram.messenger.AndroidUtilities.dp(0.5f),
                    sHeight / 2f, sHeight / 2f, razSelectorStrokePaint);"""
    if old_selector_draw in tabs_layout:
        tabs_layout = tabs_layout.replace(old_selector_draw, new_selector_draw, 1)
    elif "razSelectorStrokePaint" not in tabs_layout:
        raise RuntimeError("Could not add the RAZ liquid-glass selector")
    tabs_layout_path.write_text(tabs_layout, encoding="utf-8")

    tabs_cell_path = upstream / "TMessagesProj/src/main/java/org/telegram/ui/Components/glass/GlassTabView.java"
    tabs_cell = tabs_cell_path.read_text(encoding="utf-8")
    old_tab_label_size = "textView.setTextSize(TypedValue.COMPLEX_UNIT_DIP, 12f);"
    new_tab_label_size = "textView.setTextSize(TypedValue.COMPLEX_UNIT_DIP, 11f);"
    if old_tab_label_size in tabs_cell:
        tabs_cell = tabs_cell.replace(old_tab_label_size, new_tab_label_size, 1)
    elif new_tab_label_size not in tabs_cell:
        raise RuntimeError("Could not tune main navigation label size")
    old_tab_selected_draw = """            paintCounterBackground.setColor(Theme.multAlpha(colorSelected, 0.09f * alpha));
            tmpRectF.set(0, 0, viewWidth, getHeight());
            final float r = Math.min(tmpRectF.width(), tmpRectF.height()) / 2f;
            final float s = lerp(0.6f, 1, selectedFactor) * MathUtils.clamp(attachScale, 0, 1);
            canvas.save();
            canvas.scale(s, s, tmpRectF.centerX(), tmpRectF.centerY());
            canvas.drawRoundRect(tmpRectF, r, r, paintCounterBackground);
            canvas.restore();"""
    new_tab_selected_draw = """            tmpRectF.set(0, 0, viewWidth, getHeight());
            final float r = Math.min(tmpRectF.width(), tmpRectF.height()) / 2f;
            final float s = lerp(0.6f, 1, selectedFactor) * MathUtils.clamp(attachScale, 0, 1);
            canvas.save();
            canvas.scale(s, s, tmpRectF.centerX(), tmpRectF.centerY());
            paintCounterBackground.setShader(new android.graphics.LinearGradient(0, 0, viewWidth, getHeight(),
                    new int[] { Theme.multAlpha(android.graphics.Color.WHITE, 0.22f * alpha), Theme.multAlpha(colorSelected, 0.30f * alpha), Theme.multAlpha(colorSelected, 0.10f * alpha) },
                    null, android.graphics.Shader.TileMode.CLAMP));
            canvas.drawRoundRect(tmpRectF, r, r, paintCounterBackground);
            paintCounterBackground.setShader(null);
            paintCounterBackground.setStyle(Paint.Style.STROKE);
            paintCounterBackground.setStrokeWidth(dp(1));
            paintCounterBackground.setColor(Theme.multAlpha(android.graphics.Color.WHITE, 0.45f * alpha));
            tmpRectF.inset(dp(0.5f), dp(0.5f));
            canvas.drawRoundRect(tmpRectF, r, r, paintCounterBackground);
            paintCounterBackground.setStyle(Paint.Style.FILL);
            canvas.restore();"""
    if old_tab_selected_draw in tabs_cell:
        tabs_cell = tabs_cell.replace(old_tab_selected_draw, new_tab_selected_draw, 1)
    old_tab_factor = """        if (id == ANIMATOR_ID_IS_SELECTED) {
            updateColors();
        }
        invalidate();"""
    new_tab_factor = """        if (id == ANIMATOR_ID_IS_SELECTED) {
            updateColors();
            float razSelected = isSelectedAnimator.getFloatValue();
            imageView.setScaleX(lerp(0.92f, 1.08f, razSelected));
            imageView.setScaleY(lerp(0.92f, 1.08f, razSelected));
            textView.setScaleX(lerp(0.96f, 1.03f, razSelected));
            textView.setScaleY(lerp(0.96f, 1.03f, razSelected));
        }
        invalidate();"""
    if old_tab_factor in tabs_cell:
        tabs_cell = tabs_cell.replace(old_tab_factor, new_tab_factor, 1)
    tabs_cell_path.write_text(tabs_cell, encoding="utf-8")

    dialog_cell_path = upstream / "TMessagesProj/src/main/java/org/telegram/ui/Cells/DialogCell.java"
    dialog_cell = dialog_cell_path.read_text(encoding="utf-8")
    for old_height, new_height, label in (
        ("public int heightDefault = 70;", "public int heightDefault = 76;", "default chat-row height"),
        ("public int heightThreeLines = 76;", "public int heightThreeLines = 82;", "three-line chat-row height"),
    ):
        if old_height in dialog_cell:
            dialog_cell = dialog_cell.replace(old_height, new_height, 1)
        elif new_height not in dialog_cell:
            raise RuntimeError("Could not tune " + label)
    old_avatar_radius = "avatarImage.setRoundRadius(dp(26));"
    new_avatar_radius = "avatarImage.setRoundRadius(dp(28));"
    avatar_count = dialog_cell.count(old_avatar_radius)
    if avatar_count:
        dialog_cell = dialog_cell.replace(old_avatar_radius, new_avatar_radius)
    elif new_avatar_radius not in dialog_cell:
        raise RuntimeError("Could not tune the chat-list avatar size")
    dialog_cell_path.write_text(dialog_cell, encoding="utf-8")

    # Match the iOS chat-list preview size: 15pt regular in both theme slots.
    dialog_cell = dialog_cell_path.read_text(encoding="utf-8")
    preview_size_patches = (
        ("Theme.dialogs_messagePaint[0].setTextSize(dp(16));", "Theme.dialogs_messagePaint[0].setTextSize(dp(15));"),
        ("Theme.dialogs_messagePrintingPaint[0].setTextSize(dp(16));", "Theme.dialogs_messagePrintingPaint[0].setTextSize(dp(15));"),
    )
    for old_size, new_size in preview_size_patches:
        if old_size in dialog_cell:
            dialog_cell = dialog_cell.replace(old_size, new_size)
        elif new_size not in dialog_cell:
            raise RuntimeError("Could not tune chat-list preview typography: " + old_size)
    dialog_cell_path.write_text(dialog_cell, encoding="utf-8")

    # The pinned upstream already includes a blur-backed glass tab bar. Tune its dark glass
    # palette rather than adding costly blur layers throughout the message content.
    def signed_argb(color_hex: str) -> str:
        value = int(color_hex, 16)
        if value >= 0x80000000:
            value -= 0x100000000
        return str(value)

    # Telegram iOS design language for RAZ: grouped surfaces, system blue accent, iOS
    # switches, translucent navigation and the signature blue gradient outgoing bubbles.
    ios_shared = {
        "divider": "FF38383A",
        "chats_unreadCounterText": "FFFFFFFF",
        "chats_verifiedCheck": "FFFFFFFF",
        "chat_outBubbleGradientAnimated": "0",
        "chat_unreadMessagesStartText": "FFFFFFFF",
        "chat_unreadMessagesStartArrowIcon": "FFFFFFFF",
        "chat_wallpaper_gradient_rotation": "60",
        "chat_mediaTimeBackground": "99000000",
        "chat_mediaTimeText": "FFFFFFFF",
    }
    dark_palette = {
        "windowBackgroundWhite": "FF121214",
        "windowBackgroundGray": "FF000000",
        "windowBackgroundChecked": "FF1C1C1E",
        "actionBarDefault": "FF1C1C1E",
        "actionBarDefaultTitle": "FFFFFFFF",
        "actionBarDefaultIcon": "FF0A84FF",
        "actionBarDefaultSearch": "FFFFFFFF",
        "actionBarDefaultSearchPlaceholder": "FF8E8E93",
        "actionBarDefaultSubtitle": "FF8E8E93",
        "actionBarDefaultSubmenuBackground": "FF1C1C1E",
        "actionBarDefaultSubmenuItem": "FFFFFFFF",
        "actionBarDefaultSubmenuItemIcon": "FF0A84FF",
        "actionBarDefaultSubmenuSeparator": "FF38383A",
        "windowBackgroundWhiteBlackText": "FFFFFFFF",
        "windowBackgroundWhiteGrayText": "FF8E8E93",
        "windowBackgroundWhiteGrayText2": "FF98989E",
        "windowBackgroundWhiteGrayText3": "FF7C7C82",
        "windowBackgroundWhiteGrayIcon": "FF8E8E93",
        "windowBackgroundWhiteBlueText": "FF0A84FF",
        "windowBackgroundWhiteLinkText": "FF0A84FF",
        "windowBackgroundWhiteValueText": "FF8E8E93",
        "windowBackgroundWhiteHintText": "FF8E8E93",
        "dialogTextBlue": "FF0A84FF",
        "dialogTextBlue2": "FF0A84FF",
        "dialogBackground": "FF1C1C1E",
        "dialogBackgroundGray": "FF2C2C2E",
        "dialogTextBlack": "FFFFFFFF",
        "dialogTextGray": "FF8E8E93",
        "dialogTextGray2": "FF98989E",
        "dialogTextGray3": "FF7C7C82",
        "dialogInputField": "FF2C2C2E",
        "dialogInputFieldActivated": "FF0A84FF",
        "divider": "FF38383A",
        "graySection": "FF1C1C1E",
        "key_graySectionText": "FF8E8E93",
        "listSelectorSDK21": "1F0A84FF",
        "chats_name": "FFFFFFFF",
        "chats_nameMessage": "FF8E8E93",
        "chats_nameMessage_threeLines": "FF8E8E93",
        "chats_date": "FF8E8E93",
        "chats_date_bold": "FF8E8E93",
        "chats_draft": "FFFF453A",
        "chats_unreadCounter": "FF0A84FF",
        "chats_unreadCounterMuted": "FF636366",
        "chats_unreadCounterText": "FFFFFFFF",
        "chats_actionBackground": "FF2C2C2E",
        "chats_actionIcon": "FF0A84FF",
        "chats_actionPressedBackground": "FF3A3A3C",
        "chats_muteIcon": "FF8E8E93",
        "chats_verifiedBackground": "FF0A84FF",
        "chats_verifiedCheck": "FFFFFFFF",
        "chats_menuBackground": "FF1C1C1E",
        "chats_menuItemText": "FFFFFFFF",
        "chats_menuItemIcon": "FF0A84FF",
        "chats_menuItemCheck": "FF0A84FF",
        "chats_menuName": "FFFFFFFF",
        "chats_archiveBackground": "FF1C1C1E",
        "chats_archiveIcon": "FF8E8E93",
        "chats_archiveText": "FF8E8E93",
        "telegram_color": "FF0A84FF",
        "chat_addContact": "FF0A84FF",
        "chat_outBubble": "FF2569D9",
        "chat_outBubbleSelected": "FF1D5AC0",
        "chat_outBubbleGradient": "FF2E7BF0",
        "chat_outBubbleGradient2": "FF3D8BFF",
        "chat_outBubbleGradient3": "FF5AA9FF",
        "chat_outBubbleSelectedOverlay": "14000000",
        "chat_outBubbleGradientSelectedOverlay": "14000000",
        "chat_inBubble": "FF262628",
        "chat_inBubbleSelected": "FF3A3A3C",
        "chat_inBubbleSelectedOverlay": "14000000",
        "chat_messageTextIn": "FFFFFFFF",
        "chat_messageTextOut": "FFFFFFFF",
        "chat_messagePanelBackground": "FF1C1C1E",
        "chat_messagePanelHint": "FF8E8E93",
        "chat_messagePanelText": "FFFFFFFF",
        "chat_messagePanelIcons": "FF8E8E93",
        "chat_messagePanelSend": "FF0A84FF",
        "chat_messagePanelVoiceBackground": "FF0A84FF",
        "chat_messagePanelVoicePressed": "FF0062CC",
        "chat_messagePanelCursor": "FF0A84FF",
        "chat_topPanelBackground": "FF1C1C1E",
        "chat_topPanelTitle": "FFFFFFFF",
        "chat_topPanelMessage": "FF8E8E93",
        "chat_topPanelClose": "FF8E8E93",
        "chat_topPanelLine": "FF38383A",
        "chat_serviceBackground": "CC1C1C1E",
        "chat_serviceBackgroundSelected": "E62C2C2E",
        "chat_serviceText": "FF8E8E93",
        "chat_serviceLink": "FF0A84FF",
        "chat_status": "FF0A84FF",
        "chat_unreadMessagesStartBackground": "FF0A84FF",
        "chat_unreadMessagesStartText": "FFFFFFFF",
        "chat_unreadMessagesStartArrowIcon": "FFFFFFFF",
        "chat_wallpaper": "FF0B1220",
        "chat_wallpaper_gradient_to": "FF0E1A2F",
        "key_chat_wallpaper_gradient_to2": "FF0B1220",
        "key_chat_wallpaper_gradient_to3": "FF16233A",
        "chat_wallpaper_gradient_rotation": "60",
        "chat_selectedBackground": "1F0A84FF",
        "chat_attachIcon": "FF8E8E93",
        "chat_attachActiveTab": "FF0A84FF",
        "chat_attachUnactiveTab": "FF8E8E93",
        "glass_tabUnselected": "FF8E8E93",
        "glass_tabSelected": "FF0A84FF",
        "glass_tabSelectedText": "FF0A84FF",
        "glass_defaultIcon": "DFFFFFFF",
        "glass_defaultText": "DFFFFFFF",
        "glass_targetMainTabs": "B81C1C1E",
        "glass_targetMainTopPanel": "B81C1C1E",
        "switchTrack": "FF3A3A3C",
        "switchTrackChecked": "FF34C759",
        "switchTrackBlue": "FF3A3A3C",
        "switchTrackBlueChecked": "FF34C759",
        "switchTrackBlueThumb": "FFFFFFFF",
        "switchTrackBlueThumbChecked": "FFFFFFFF",
        "switchTrackBlueSelector": "1FFFFFFF",
        "switchTrackBlueSelectorChecked": "1F34C759",
        "switch2Track": "FF3A3A3C",
        "switch2TrackChecked": "FF34C759",
        "emptyListPlaceholder": "FF48484A",
        "profile_actionBackground": "FF2C2C2E",
        "profile_actionIcon": "FF0A84FF",
        "profile_actionPressedBackground": "FF3A3A3C",
        "profile_status": "FF8E8E93",
        "profile_tabSelectedLine": "FF0A84FF",
        "profile_tabSelectedText": "FF0A84FF",
        "profile_tabText": "FF8E8E93",
        "profile_tabSelector": "140A84FF",
        "profile_title": "FFFFFFFF",
        "chat_replyPanelName": "FF0A84FF",
        "chat_replyPanelLine": "FF38383A",
        "chat_replyPanelClose": "FF8E8E93",
        "chat_replyPanelIcons": "FF8E8E93",
        "chat_mediaTimeBackground": "99000000",
        "chat_mediaTimeText": "FFFFFFFF",
        "chat_inVoiceSeekbar": "FF0A84FF",
        "chat_inVoiceSeekbarSelected": "FF0070E0",
        "chat_inVoiceSeekbarFill": "FF0A84FF",
        "chat_outVoiceSeekbar": "99FFFFFF",
        "chat_outVoiceSeekbarSelected": "FFFFFFFF",
        "chat_outVoiceSeekbarFill": "FFFFFFFF",
        "chat_inQuote": "FF3A3A3C",
        "chat_outQuote": "66000000",
        "player_background": "FF1C1C1E",
        "player_actionBarTitle": "FFFFFFFF",
        "player_actionBarSubtitle": "FF8E8E93",
        "player_actionBarItems": "FF0A84FF",
        "player_actionBarSelector": "1FFFFFFF",
        "player_time": "FF8E8E93",
        "player_progressBackground": "FF3A3A3C",
        "key_player_progressCachedBackground": "FF48484A",
        "player_progress": "FF0A84FF",
        "player_button": "FFFFFFFF",
        "player_buttonActive": "FF0A84FF",
        "inappPlayerBackground": "FF1C1C1E",
        "inappPlayerTitle": "FFFFFFFF",
        "inappPlayerPerformer": "FF8E8E93",
        "inappPlayerPlayPause": "FF0A84FF",
        "inappPlayerClose": "FF8E8E93",
        "returnToCallBackground": "CC0A84FF",
        "returnToCallMutedBackground": "CC8E8E93",
        "returnToCallText": "FFFFFFFF",
        "chat_recordedVoiceBackground": "FF0A84FF",
        "chat_recordedVoiceDarkerBackground": "FF0062CC",
        "chat_recordedVoiceProgress": "FFB3D7FF",
        "chat_recordedVoiceProgressInner": "FFFFFFFF",
        "chat_recordedVoicePlayPause": "FFFFFFFF",
        "chat_recordedVoiceDot": "FFFF453A",
        "chat_recordVoiceCancel": "FF8E8E93",
        "chat_messagePanelVoiceDelete": "FF8E8E93",
        "chat_messagePanelVoiceDuration": "FFFFFFFF",
        # Message metadata inside bubbles: time, views, clocks, reply lines, names
        # and read marks. iOS dark uses white at 60% on charcoal and a blue accent
        # for names and reply lines.
        "chat_inTimeText": "99FFFFFF",
        "chat_inTimeSelectedText": "99FFFFFF",
        "chat_inSentClock": "99FFFFFF",
        "chat_inViews": "99FFFFFF",
        "chat_inViewsSelected": "99FFFFFF",
        "chat_inMediaIcon": "99FFFFFF",
        "chat_inReplyLine": "FF0A84FF",
        "chat_inReplyNameText": "FF0A84FF",
        "chat_inForwardedNameText": "FF0A84FF",
        "chat_inFileInfoText": "99FFFFFF",
        "chat_inLocationBackground": "FF2C2C2E",
        "chat_inMenu": "99FFFFFF",
        "chat_outTimeText": "B3FFFFFF",
        "chat_outTimeSelectedText": "B3FFFFFF",
        "chat_outSentClock": "B3FFFFFF",
        "chat_outSentClockSelected": "B3FFFFFF",
        "chat_outViews": "B3FFFFFF",
        "chat_outViewsSelected": "B3FFFFFF",
        "chat_outFileInfoText": "B3FFFFFF",
        "chat_outFileInfoSelectedText": "B3FFFFFF",
        "chat_outAudioDurationText": "B3FFFFFF",
        "chat_outAudioDurationSelectedText": "B3FFFFFF",
        "chat_outContactPhoneText": "B3FFFFFF",
        "chat_outContactPhoneSelectedText": "B3FFFFFF",
        "chat_outVenueInfoText": "B3FFFFFF",
        "chat_outVenueInfoSelectedText": "B3FFFFFF",
        "chat_outMenu": "B3FFFFFF",
        "chat_outMenuSelected": "B3FFFFFF",
        "chat_outReplyLine": "B3FFFFFF",
        "chat_outReplyNameText": "FFFFFFFF",
        "chat_outForwardedNameText": "FFFFFFFF",
        "chat_outSentCheck": "FFFFFFFF",
        "chat_outSentCheckSelected": "FFFFFFFF",
        "chat_outSentCheckRead": "FFFFFFFF",
        "chat_outSentCheckReadSelected": "FFFFFFFF",
    }
    for key, value in ios_shared.items():
        dark_palette.setdefault(key, value)
    light_palette = {
        "windowBackgroundWhite": "FFFFFFFF",
        "windowBackgroundGray": "FFF2F2F7",
        "windowBackgroundChecked": "FFE5E5EA",
        "actionBarDefault": "FFF9F9FB",
        "actionBarDefaultTitle": "FF000000",
        "actionBarDefaultIcon": "FF007AFF",
        "actionBarDefaultSearch": "FF000000",
        "actionBarDefaultSearchPlaceholder": "FF8E8E93",
        "actionBarDefaultSubtitle": "FF8E8E93",
        "actionBarDefaultSubmenuBackground": "FFFFFFFF",
        "actionBarDefaultSubmenuItem": "FF000000",
        "actionBarDefaultSubmenuItemIcon": "FF007AFF",
        "actionBarDefaultSubmenuSeparator": "FFC6C6C8",
        "windowBackgroundWhiteBlackText": "FF000000",
        "windowBackgroundWhiteGrayText": "FF8E8E93",
        "windowBackgroundWhiteGrayText2": "FF6D6D72",
        "windowBackgroundWhiteGrayText3": "FF8E8E93",
        "windowBackgroundWhiteGrayIcon": "FF8E8E93",
        "windowBackgroundWhiteBlueText": "FF007AFF",
        "windowBackgroundWhiteLinkText": "FF007AFF",
        "windowBackgroundWhiteValueText": "FF8E8E93",
        "windowBackgroundWhiteHintText": "FF8E8E93",
        "dialogTextBlue": "FF007AFF",
        "dialogTextBlue2": "FF007AFF",
        "dialogBackground": "FFFFFFFF",
        "dialogBackgroundGray": "FFE5E5EA",
        "dialogTextBlack": "FF000000",
        "dialogTextGray": "FF8E8E93",
        "dialogTextGray2": "FF6D6D72",
        "dialogTextGray3": "FF8E8E93",
        "dialogInputField": "FFF2F2F7",
        "dialogInputFieldActivated": "FF007AFF",
        "divider": "FFC6C6C8",
        "graySection": "FFF2F2F7",
        "key_graySectionText": "FF6D6D72",
        "listSelectorSDK21": "14007AFF",
        "chats_name": "FF000000",
        "chats_nameMessage": "FF8E8E93",
        "chats_nameMessage_threeLines": "FF8E8E93",
        "chats_date": "FF8E8E93",
        "chats_date_bold": "FF8E8E93",
        "chats_draft": "FFFF3B30",
        "chats_unreadCounter": "FF007AFF",
        "chats_unreadCounterMuted": "FFC7C7CC",
        "chats_unreadCounterText": "FFFFFFFF",
        "chats_actionBackground": "FF007AFF",
        "chats_actionIcon": "FFFFFFFF",
        "chats_actionPressedBackground": "FF0062CC",
        "chats_muteIcon": "FF8E8E93",
        "chats_verifiedBackground": "FF007AFF",
        "chats_verifiedCheck": "FFFFFFFF",
        "chats_menuBackground": "FFFFFFFF",
        "chats_menuItemText": "FF000000",
        "chats_menuItemIcon": "FF007AFF",
        "chats_menuItemCheck": "FF007AFF",
        "chats_menuName": "FF000000",
        "chats_archiveBackground": "FFFFFFFF",
        "chats_archiveIcon": "FF8E8E93",
        "chats_archiveText": "FF8E8E93",
        "telegram_color": "FF007AFF",
        "chat_addContact": "FF007AFF",
        "chat_outBubble": "FF007AFF",
        "chat_outBubbleSelected": "FF0062CC",
        "chat_outBubbleGradient": "FF1A8CFF",
        "chat_outBubbleGradient2": "FF38A2FF",
        "chat_outBubbleGradient3": "FF65C2FF",
        "chat_outBubbleSelectedOverlay": "14000000",
        "chat_outBubbleGradientSelectedOverlay": "14000000",
        "chat_inBubble": "FFFFFFFF",
        "chat_inBubbleSelected": "FFE5E5EA",
        "chat_inBubbleSelectedOverlay": "14000000",
        "chat_messageTextIn": "FF000000",
        "chat_messageTextOut": "FFFFFFFF",
        "chat_messagePanelBackground": "FFF6F6F8",
        "chat_messagePanelHint": "FF8E8E93",
        "chat_messagePanelText": "FF000000",
        "chat_messagePanelIcons": "FF8E8E93",
        "chat_messagePanelSend": "FF007AFF",
        "chat_messagePanelVoiceBackground": "FF007AFF",
        "chat_messagePanelVoicePressed": "FF0062CC",
        "chat_messagePanelCursor": "FF007AFF",
        "chat_topPanelBackground": "FFF9F9FB",
        "chat_topPanelTitle": "FF000000",
        "chat_topPanelMessage": "FF8E8E93",
        "chat_topPanelClose": "FF8E8E93",
        "chat_topPanelLine": "FFC6C6C8",
        "chat_serviceBackground": "CCE9E9EF",
        "chat_serviceBackgroundSelected": "E6DCDCE2",
        "chat_serviceText": "FF6D6D72",
        "chat_serviceLink": "FF007AFF",
        "chat_status": "FF007AFF",
        "chat_unreadMessagesStartBackground": "FF007AFF",
        "chat_unreadMessagesStartText": "FFFFFFFF",
        "chat_unreadMessagesStartArrowIcon": "FFFFFFFF",
        "chat_wallpaper": "FFE9F2FF",
        "chat_wallpaper_gradient_to": "FFDCE9FF",
        "key_chat_wallpaper_gradient_to2": "FFE9F2FF",
        "key_chat_wallpaper_gradient_to3": "FFF5FAFF",
        "chat_wallpaper_gradient_rotation": "60",
        "chat_selectedBackground": "14007AFF",
        "chat_attachIcon": "FF8E8E93",
        "chat_attachActiveTab": "FF007AFF",
        "chat_attachUnactiveTab": "FF8E8E93",
        "glass_tabUnselected": "FF8E8E93",
        "glass_tabSelected": "FF007AFF",
        "glass_tabSelectedText": "FF007AFF",
        "glass_defaultIcon": "D9000000",
        "glass_defaultText": "D9000000",
        "glass_targetMainTabs": "CCF9F9FB",
        "glass_targetMainTopPanel": "CCF2F2F7",
        "switchTrack": "FFE9E9EB",
        "switchTrackChecked": "FF34C759",
        "switchTrackBlue": "FFE9E9EB",
        "switchTrackBlueChecked": "FF34C759",
        "switchTrackBlueThumb": "FFFFFFFF",
        "switchTrackBlueThumbChecked": "FFFFFFFF",
        "switchTrackBlueSelector": "1F000000",
        "switchTrackBlueSelectorChecked": "1F34C759",
        "switch2Track": "FFE9E9EB",
        "switch2TrackChecked": "FF34C759",
        "emptyListPlaceholder": "FFC7C7CC",
        "profile_actionBackground": "FFFFFFFF",
        "profile_actionIcon": "FF007AFF",
        "profile_actionPressedBackground": "FFE5E5EA",
        "profile_status": "FF8E8E93",
        "profile_tabSelectedLine": "FF007AFF",
        "profile_tabSelectedText": "FF007AFF",
        "profile_tabText": "FF8E8E93",
        "profile_tabSelector": "14007AFF",
        "profile_title": "FF000000",
        "chat_replyPanelName": "FF007AFF",
        "chat_replyPanelLine": "FFC6C6C8",
        "chat_replyPanelClose": "FF8E8E93",
        "chat_replyPanelIcons": "FF8E8E93",
        "chat_mediaTimeBackground": "99000000",
        "chat_mediaTimeText": "FFFFFFFF",
        "chat_inVoiceSeekbar": "FF007AFF",
        "chat_inVoiceSeekbarSelected": "FF0062CC",
        "chat_inVoiceSeekbarFill": "FF007AFF",
        "chat_outVoiceSeekbar": "99FFFFFF",
        "chat_outVoiceSeekbarSelected": "FFFFFFFF",
        "chat_outVoiceSeekbarFill": "FFFFFFFF",
        "chat_inQuote": "FFE5E5EA",
        "chat_outQuote": "33000000",
        "player_background": "FFFFFFFF",
        "player_actionBarTitle": "FF000000",
        "player_actionBarSubtitle": "FF8E8E93",
        "player_actionBarItems": "FF007AFF",
        "player_actionBarSelector": "14000000",
        "player_time": "FF8E8E93",
        "player_progressBackground": "FFE5E5EA",
        "key_player_progressCachedBackground": "FFC7C7CC",
        "player_progress": "FF007AFF",
        "player_button": "FF000000",
        "player_buttonActive": "FF007AFF",
        "inappPlayerBackground": "FFFFFFFF",
        "inappPlayerTitle": "FF000000",
        "inappPlayerPerformer": "FF8E8E93",
        "inappPlayerPlayPause": "FF007AFF",
        "inappPlayerClose": "FF8E8E93",
        "returnToCallBackground": "CC007AFF",
        "returnToCallMutedBackground": "CC8E8E93",
        "returnToCallText": "FFFFFFFF",
        "chat_recordedVoiceBackground": "FF007AFF",
        "chat_recordedVoiceDarkerBackground": "FF0062CC",
        "chat_recordedVoiceProgress": "FFB3D7FF",
        "chat_recordedVoiceProgressInner": "FFFFFFFF",
        "chat_recordedVoicePlayPause": "FFFFFFFF",
        "chat_recordedVoiceDot": "FFFF3B30",
        "chat_recordVoiceCancel": "FF8E8E93",
        "chat_messagePanelVoiceDelete": "FF8E8E93",
        "chat_messagePanelVoiceDuration": "FFFFFFFF",
        # Message metadata inside bubbles, matching the iOS dark values.
        "chat_inTimeText": "FF8E8E93",
        "chat_inTimeSelectedText": "FF8E8E93",
        "chat_inSentClock": "FF8E8E93",
        "chat_inViews": "FF8E8E93",
        "chat_inViewsSelected": "FF8E8E93",
        "chat_inMediaIcon": "FF8E8E93",
        "chat_inReplyLine": "FF007AFF",
        "chat_inReplyNameText": "FF007AFF",
        "chat_inForwardedNameText": "FF007AFF",
        "chat_inFileInfoText": "FF8E8E93",
        "chat_inLocationBackground": "FFF2F2F7",
        "chat_inMenu": "FF8E8E93",
        "chat_outTimeText": "B3FFFFFF",
        "chat_outTimeSelectedText": "B3FFFFFF",
        "chat_outSentClock": "B3FFFFFF",
        "chat_outSentClockSelected": "B3FFFFFF",
        "chat_outViews": "B3FFFFFF",
        "chat_outViewsSelected": "B3FFFFFF",
        "chat_outFileInfoText": "B3FFFFFF",
        "chat_outFileInfoSelectedText": "B3FFFFFF",
        "chat_outAudioDurationText": "B3FFFFFF",
        "chat_outAudioDurationSelectedText": "B3FFFFFF",
        "chat_outContactPhoneText": "B3FFFFFF",
        "chat_outContactPhoneSelectedText": "B3FFFFFF",
        "chat_outVenueInfoText": "B3FFFFFF",
        "chat_outVenueInfoSelectedText": "B3FFFFFF",
        "chat_outMenu": "B3FFFFFF",
        "chat_outMenuSelected": "B3FFFFFF",
        "chat_outReplyLine": "B3FFFFFF",
        "chat_outReplyNameText": "FFFFFFFF",
        "chat_outForwardedNameText": "FFFFFFFF",
        "chat_outSentCheck": "FFFFFFFF",
        "chat_outSentCheckSelected": "FFFFFFFF",
        "chat_outSentCheckRead": "FFFFFFFF",
        "chat_outSentCheckReadSelected": "FFFFFFFF",
    }
    for key, value in ios_shared.items():
        light_palette.setdefault(key, value)
    theme_palettes = (
        ("darkblue.attheme", dark_palette),
        ("night.attheme", dark_palette),
        ("day.attheme", light_palette),
        ("bluebubbles.attheme", light_palette),
        ("arctic.attheme", light_palette),
    )
    for theme_name, palette in theme_palettes:
        theme_asset = upstream / "TMessagesProj/src/main/assets" / theme_name
        if not theme_asset.is_file():
            raise RuntimeError(f"Missing theme asset: {theme_name}")
        source_lines = theme_asset.read_text(encoding="utf-8").splitlines()
        seen = set()
        result_lines = []
        for line in source_lines:
            if "=" in line:
                key = line.split("=", 1)[0]
                if key in palette:
                    line = key + "=" + signed_argb(palette[key])
                    seen.add(key)
            result_lines.append(line)
        for palette_key, palette_value in palette.items():
            if palette_key not in seen:
                result_lines.append(palette_key + "=" + signed_argb(palette_value))
        required_colors = {"windowBackgroundWhite", "actionBarDefault", "actionBarDefaultTitle", "windowBackgroundWhiteBlackText"}
        result_keys = {line.split("=", 1)[0] for line in result_lines if "=" in line}
        missing_colors = sorted(required_colors - result_keys)
        if missing_colors:
            raise RuntimeError(f"{theme_name} is missing expected color keys: {', '.join(missing_colors)}")
        theme_asset.write_text("\n".join(result_lines) + "\n", encoding="utf-8")

    # Lock the iOS palette at runtime on built-in themes. Telegram rebuilds accent
    # colours at runtime (fillAccentColors) and can keep stale cached .attheme files;
    # both hid the RAZ palette changes on some existing installs after an update.
    theme_java = theme_java_path.read_text(encoding="utf-8")

    def _raz_java_color(color_hex: str) -> str:
        return "0x" + color_hex.upper().rjust(8, "0")

    def _raz_java_palette_block(palette) -> str:
        block_lines = []
        for palette_key, palette_value in palette.items():
            if palette_key in ("listSelectorSDK21", "chat_outBubbleGradient", "chat_wallpaper_gradient_to"):
                continue
            const_name = palette_key if palette_key.startswith("key_") else "key_" + palette_key
            block_lines.append(
                "        currentColors.put(" + const_name + ", " + _raz_java_color(palette_value) + ");"
            )
        return "\n".join(block_lines)

    palette_helper = (
        "    private static void razApplyIosPalette(boolean dark) {\n"
        "        if (dark) {\n"
        + _raz_java_palette_block(dark_palette) + "\n"
        "        } else {\n"
        + _raz_java_palette_block(light_palette) + "\n"
        "        }\n"
        "    }\n\n"
    )
    refresh_anchor = "    public static void refreshThemeColors() {"
    if "razApplyIosPalette" not in theme_java:
        if theme_java.count(refresh_anchor) != 1:
            raise RuntimeError("Could not locate refreshThemeColors for the iOS palette lock")
        theme_java = theme_java.replace(refresh_anchor, palette_helper + refresh_anchor, 1)
    accent_call_anchor = (
        "        ThemeAccent accent = currentTheme.getAccent(false);\n"
        "        if (accent != null) {\n"
        "            shouldDrawGradientIcons = accent.fillAccentColors(currentColorsNoAccent, currentColors);\n"
        "        }\n"
        "        applyCalculatedTableColors(currentColorsNoAccent, currentColors, currentTheme.isDark());"
    )
    accent_call_replacement = (
        "        ThemeAccent accent = currentTheme.getAccent(false);\n"
        "        if (accent != null) {\n"
        "            shouldDrawGradientIcons = accent.fillAccentColors(currentColorsNoAccent, currentColors);\n"
        "        }\n"
        "        if (currentTheme == null || currentTheme.assetName != null) {\n"
        "            razApplyIosPalette(currentTheme == null || currentTheme.isDark());\n"
        "        }\n"
        "        applyCalculatedTableColors(currentColorsNoAccent, currentColors, currentTheme.isDark());"
    )
    if accent_call_replacement not in theme_java:
        if accent_call_anchor not in theme_java:
            raise RuntimeError("Could not locate refreshThemeColors accent step for the iOS palette lock")
        theme_java = theme_java.replace(accent_call_anchor, accent_call_replacement, 1)
    theme_java_path.write_text(theme_java, encoding="utf-8")

    # Telegram iOS message shapes: every bubble radius comes from the shared iOS design
    # tokens (RazIos): user setting clamped to 8..16 (default 16), grouped corners merged
    # at 7pt, and the same values for shadows, media and highlight paths.
    bubble_path = upstream / "TMessagesProj/src/main/java/org/telegram/ui/ActionBar/MessageDrawable.java"
    bubble_source = bubble_path.read_text(encoding="utf-8")
    if "import org.telegram.ui.Components.RazIos;" not in bubble_source:
        bubble_source = one(
            r'(import org\.telegram\.ui\.Components\.MotionBackgroundDrawable;\n)',
            r'\1import org.telegram.ui.Components.RazIos;\n',
            bubble_source,
            "MessageDrawable RazIos import",
        )
    bubble_source, count = re.subn(
        r'newRad = dp\(SharedConfig\.bubbleRadius\);',
        'newRad = RazIos.bubbleRadius(SharedConfig.bubbleRadius);',
        bubble_source,
    )
    if count != 2:
        raise RuntimeError(f"Expected cached and shadow message bubble radius paths; found {count}")
    radius_pattern = (
        r'(?m)^([ \t]*)rad = dp\(SharedConfig\.bubbleRadius\);\n'
        r'\1nearRad = dp\(Math\.min\(6, SharedConfig\.bubbleRadius\)\);'
    )
    bubble_source, count = re.subn(
        radius_pattern,
        lambda match: match.group(1) + 'rad = RazIos.bubbleRadius(SharedConfig.bubbleRadius);\n'
            + match.group(1) + 'nearRad = RazIos.bubbleMergedRadius(SharedConfig.bubbleRadius);',
        bubble_source,
    )
    if count != 2:
        raise RuntimeError(f"Expected both standard message bubble radius paths; found {count}")
    for old_value, new_value, expected in (
        (
            "rad = AndroidUtilities.lerp(dp(SharedConfig.bubbleRadius), Math.min(bounds.width(), bounds.height()) / 2, overrideRounding);",
            "rad = AndroidUtilities.lerp(RazIos.bubbleRadius(SharedConfig.bubbleRadius), Math.min(bounds.width(), bounds.height()) / 2, overrideRounding);",
            2,
        ),
        (
            "nearRad = AndroidUtilities.lerp(dp(Math.min(6, SharedConfig.bubbleRadius)), Math.min(bounds.width(), bounds.height()) / 2, overrideRounding);",
            "nearRad = AndroidUtilities.lerp(RazIos.bubbleMergedRadius(SharedConfig.bubbleRadius), Math.min(bounds.width(), bounds.height()) / 2, overrideRounding);",
            2,
        ),
        ("nearRad = dp(6);", "nearRad = RazIos.bubbleMergedRadius(SharedConfig.bubbleRadius);", 2),
        ("int smallRad = dp(6);", "int smallRad = RazIos.bubbleMergedRadius(SharedConfig.bubbleRadius);", 2),
    ):
        found = bubble_source.count(old_value)
        if found != expected:
            raise RuntimeError(f"Expected {expected} occurrences of {old_value[:56]!r}; found {found}")
        bubble_source = bubble_source.replace(old_value, new_value)
    bubble_path.write_text(bubble_source, encoding="utf-8")

    # iOS chat typography: 17sp message text by default (Telegram uses 16sp).
    shared_config_path = upstream / "TMessagesProj/src/main/java/org/telegram/messenger/SharedConfig.java"
    shared_config = shared_config_path.read_text(encoding="utf-8")
    old_font_default = "public static int fontSize = 16;"
    new_font_default = "public static int fontSize = 17;"
    if old_font_default in shared_config:
        shared_config = shared_config.replace(old_font_default, new_font_default, 1)
    elif new_font_default not in shared_config:
        raise RuntimeError("Could not set the iOS default message font size")
    old_font_pref = 'fontSize = preferences.getInt("fons_size", AndroidUtilities.isTablet() && !AndroidUtilities.isFold() ? 18 : 16);'
    new_font_pref = 'fontSize = preferences.getInt("fons_size", AndroidUtilities.isTablet() && !AndroidUtilities.isFold() ? 18 : 17);'
    if old_font_pref in shared_config:
        shared_config = shared_config.replace(old_font_pref, new_font_pref)
    elif new_font_pref not in shared_config:
        raise RuntimeError("Could not set the iOS default message font preference")
    # iOS bubble corners: 8..16 setting range with a 16 default.
    old_bubble_default = "public static int bubbleRadius = 17;"
    new_bubble_default = "public static int bubbleRadius = 16;"
    if old_bubble_default in shared_config:
        shared_config = shared_config.replace(old_bubble_default, new_bubble_default, 1)
    elif new_bubble_default not in shared_config:
        raise RuntimeError("Could not set the iOS default bubble radius")
    old_bubble_pref = 'bubbleRadius = preferences.getInt("bubbleRadius", 17);'
    new_bubble_pref = 'bubbleRadius = Math.max(8, Math.min(16, preferences.getInt("bubbleRadius", 16)));'
    if old_bubble_pref in shared_config:
        shared_config = shared_config.replace(old_bubble_pref, new_bubble_pref, 1)
    elif new_bubble_pref not in shared_config:
        raise RuntimeError("Could not clamp the iOS bubble radius preference")
    shared_config_path.write_text(shared_config, encoding="utf-8")

    # iOS bubble radius control: keep the slider in the iOS 8..16 range.
    theme_activity_path = upstream / "TMessagesProj/src/main/java/org/telegram/ui/ThemeActivity.java"
    theme_activity = theme_activity_path.read_text(encoding="utf-8")
    old_radius_range = "        private int startRadius = 0;\n        private int endRadius = 17;"
    new_radius_range = "        private int startRadius = 8;\n        private int endRadius = 16;"
    if old_radius_range in theme_activity:
        theme_activity = theme_activity.replace(old_radius_range, new_radius_range, 1)
    elif new_radius_range not in theme_activity:
        raise RuntimeError("Could not clamp the iOS bubble radius setting range")
    if "SharedConfig.bubbleRadius != 17" in theme_activity:
        theme_activity = theme_activity.replace("SharedConfig.bubbleRadius != 17", "SharedConfig.bubbleRadius != 16")
    theme_activity_path.write_text(theme_activity, encoding="utf-8")

    # Keep the input row background transparent so the native blurred glass capsule
    # behind it stays visible. Do not paint the RAZ blue-tinted glass surface here.
    compose_path = upstream / "TMessagesProj/src/main/java/org/telegram/ui/Components/ChatActivityEnterView.java"
    compose_source = compose_path.read_text(encoding="utf-8")
    old_compose_text_size = "messageEditText.setTextSize(TypedValue.COMPLEX_UNIT_DIP, 18);"
    new_compose_text_size = "messageEditText.setTextSize(TypedValue.COMPLEX_UNIT_DIP, 17);"
    if old_compose_text_size in compose_source:
        compose_source = compose_source.replace(old_compose_text_size, new_compose_text_size, 1)
    elif new_compose_text_size not in compose_source:
        raise RuntimeError("Could not set the iOS compose text size")
    compose_path.write_text(compose_source, encoding="utf-8")

    # RAZ iOS structural UI pass: real layout changes, not only colors.
    # 1) Telegram iOS chat list has no divider line between rows.
    dialog_cell_path = upstream / "TMessagesProj/src/main/java/org/telegram/ui/Cells/DialogCell.java"
    dialog_cell = dialog_cell_path.read_text(encoding="utf-8")
    if "if (useSeparator) {" in dialog_cell:
        dialog_cell = dialog_cell.replace("if (useSeparator) {", "if (false && useSeparator) {")
    if "if (useSeparator || true) {" in dialog_cell:
        dialog_cell = dialog_cell.replace(
            "if (useSeparator || true) {",
            "if (false && (useSeparator || true)) {",
            1,
        )
    dialog_cell = dialog_cell.replace("(useSeparator ? 1 : 0)", "0")
    if "if (false && useSeparator) {" not in dialog_cell:
        raise RuntimeError("Could not hide the chat-list dividers for the iOS layout")
    dialog_cell_path.write_text(dialog_cell, encoding="utf-8")

    # 2) iOS chat-list date label is 14pt (Font.regular(14.0) at the 17pt base).
    raz_theme_ui_path = upstream / "TMessagesProj/src/main/java/org/telegram/ui/ActionBar/Theme.java"
    raz_theme_ui = raz_theme_ui_path.read_text(encoding="utf-8")
    for old_time, new_time in (
        ("dialogs_timePaint.setTextSize(dp(12));", "dialogs_timePaint.setTextSize(dp(14));"),
        ("dialogs_timePaintBold.setTextSize(dp(12));", "dialogs_timePaintBold.setTextSize(dp(14));"),
        ("dialogs_timePaintBoldAccent.setTextSize(dp(12));", "dialogs_timePaintBoldAccent.setTextSize(dp(14));"),
    ):
        if old_time in raz_theme_ui:
            raz_theme_ui = raz_theme_ui.replace(old_time, new_time, 1)
        elif new_time not in raz_theme_ui:
            raise RuntimeError("Could not set the iOS chat-list time size: " + old_time)
    raz_theme_ui_path.write_text(raz_theme_ui, encoding="utf-8")

    # 3) iOS "Unread messages" marker: a small centered capsule instead of a full-width bar.
    unread_cell_path = upstream / "TMessagesProj/src/main/java/org/telegram/ui/Cells/ChatUnreadCell.java"
    unread_cell = unread_cell_path.read_text(encoding="utf-8")
    old_unread_bg = """        backgroundLayout = new FrameLayout(context);
        backgroundLayout.setBackgroundResource(R.drawable.newmsg_divider);
        backgroundLayout.getBackground().setColorFilter(new PorterDuffColorFilter(getColor(Theme.key_chat_unreadMessagesStartBackground), PorterDuff.Mode.MULTIPLY));
        addView(backgroundLayout, LayoutHelper.createFrame(LayoutHelper.MATCH_PARENT, 27, Gravity.LEFT | Gravity.TOP, 0, 7, 0, 0));"""
    new_unread_bg = """        backgroundLayout = new FrameLayout(context);
        android.graphics.drawable.GradientDrawable razPill = new android.graphics.drawable.GradientDrawable();
        razPill.setShape(android.graphics.drawable.GradientDrawable.RECTANGLE);
        razPill.setCornerRadius(AndroidUtilities.dp(15));
        razPill.setColor(getColor(Theme.key_chat_unreadMessagesStartBackground));
        backgroundLayout.setBackground(razPill);
        addView(backgroundLayout, LayoutHelper.createFrame(LayoutHelper.WRAP_CONTENT, 30, Gravity.CENTER_HORIZONTAL | Gravity.TOP, 0, 8, 0, 0));"""
    if old_unread_bg in unread_cell:
        unread_cell = unread_cell.replace(old_unread_bg, new_unread_bg, 1)
    elif "razPill.setCornerRadius" not in unread_cell:
        raise RuntimeError("Could not restyle the unread marker background")
    old_unread_arrow = "        imageView.setPadding(0, AndroidUtilities.dp(2), 0, 0);"
    new_unread_arrow = "        imageView.setPadding(0, AndroidUtilities.dp(2), 0, 0);\n        imageView.setVisibility(android.view.View.GONE);"
    if old_unread_arrow in unread_cell:
        unread_cell = unread_cell.replace(old_unread_arrow, new_unread_arrow, 1)
    old_unread_text = """        textView = new TextView(context);
        textView.setPadding(0, 0, 0, AndroidUtilities.dp(1));
        textView.setTextSize(TypedValue.COMPLEX_UNIT_DIP, 14);
        textView.setTextColor(getColor(Theme.key_chat_unreadMessagesStartText));
        textView.setTypeface(AndroidUtilities.bold());
        addView(textView, LayoutHelper.createFrame(LayoutHelper.WRAP_CONTENT, LayoutHelper.WRAP_CONTENT, Gravity.CENTER, 32, 0, 32, 0));"""
    new_unread_text = """        textView = new TextView(context);
        textView.setPadding(AndroidUtilities.dp(14), 0, AndroidUtilities.dp(14), AndroidUtilities.dp(1));
        textView.setTextSize(TypedValue.COMPLEX_UNIT_DIP, 13);
        textView.setTextColor(getColor(Theme.key_chat_unreadMessagesStartText));
        textView.setTypeface(AndroidUtilities.bold());
        textView.setGravity(Gravity.CENTER);
        backgroundLayout.addView(textView, LayoutHelper.createFrame(LayoutHelper.WRAP_CONTENT, LayoutHelper.MATCH_PARENT, Gravity.CENTER));"""
    if old_unread_text in unread_cell:
        unread_cell = unread_cell.replace(old_unread_text, new_unread_text, 1)
    elif "backgroundLayout.addView(textView" not in unread_cell:
        raise RuntimeError("Could not restyle the unread marker text")
    unread_cell_path.write_text(unread_cell, encoding="utf-8")

    # Keep the centered unread capsule moving with the chat side menu.
    chat_activity_path = upstream / "TMessagesProj/src/main/java/org/telegram/ui/ChatActivity.java"
    chat_activity = chat_activity_path.read_text(encoding="utf-8")
    unread_translate_pairs = (
        (
            "((ChatUnreadCell) view).getTextView().setTranslationX(getSideMenuWidth() / 2f);",
            "((ChatUnreadCell) view).getTextView().setTranslationX(getSideMenuWidth() / 2f);\n                    ((ChatUnreadCell) view).getBackgroundLayout().setTranslationX(getSideMenuWidth() / 2f);",
        ),
        (
            "unreadCell.getTextView().setTranslationX(getSideMenuWidth() / 2f);",
            "unreadCell.getTextView().setTranslationX(getSideMenuWidth() / 2f);\n                    unreadCell.getBackgroundLayout().setTranslationX(getSideMenuWidth() / 2f);",
        ),
        (
            "((ChatUnreadCell) holder.itemView).getTextView().setTranslationX(getSideMenuWidth() / 2f);",
            "((ChatUnreadCell) holder.itemView).getTextView().setTranslationX(getSideMenuWidth() / 2f);\n                ((ChatUnreadCell) holder.itemView).getBackgroundLayout().setTranslationX(getSideMenuWidth() / 2f);",
        ),
    )
    for old_tr, new_tr in unread_translate_pairs:
        if old_tr in chat_activity:
            chat_activity = chat_activity.replace(old_tr, new_tr, 1)
    chat_activity_path.write_text(chat_activity, encoding="utf-8")

    # RAZ iOS feature-screen port: calls, stories, media player, camera,
    # tablet/landscape layout, in-app icons and message sounds.
    def raz_ios_patch(path, pairs, label):
        source = path.read_text(encoding="utf-8")
        changed = False
        for pair in pairs:
            old_value, new_value = pair[0], pair[1]
            count = pair[2] if len(pair) > 2 else 1
            if old_value in source:
                source = source.replace(old_value, new_value) if count == 0 else source.replace(old_value, new_value, count)
                changed = True
            elif new_value not in source:
                raise RuntimeError("Could not apply iOS " + label + ": " + old_value[:80])
        if changed:
            path.write_text(source, encoding="utf-8")

    ui_root = upstream / "TMessagesProj/src/main/java/org/telegram/ui"

    # Calls list (CallLogActivity): iOS-style tinted circular call button and roomier empty state.
    raz_ios_patch(ui_root / "CallLogActivity.java", (
        (
            "imageView.setBackground(Theme.createSelectorDrawable(Theme.getColor(Theme.key_listSelector), 1));",
            "android.graphics.drawable.GradientDrawable razCallBg = new android.graphics.drawable.GradientDrawable();\n"
            "            razCallBg.setShape(android.graphics.drawable.GradientDrawable.OVAL);\n"
            "            razCallBg.setColor(Theme.multAlpha(Theme.getColor(Theme.key_telegram_color), 0.12f));\n"
            "            imageView.setBackground(razCallBg);",
        ),
        (
            "addView(imageView, LayoutHelper.createFrame(48, 48, (LocaleController.isRTL ? Gravity.LEFT : Gravity.RIGHT) | Gravity.CENTER_VERTICAL, 8, 0, 8, 0));",
            "addView(imageView, LayoutHelper.createFrame(42, 42, (LocaleController.isRTL ? Gravity.LEFT : Gravity.RIGHT) | Gravity.CENTER_VERTICAL, 8, 0, 8, 0));",
        ),
        ("emptyTextView1.setTextSize(TypedValue.COMPLEX_UNIT_DIP, 20);", "emptyTextView1.setTextSize(TypedValue.COMPLEX_UNIT_DIP, 22);"),
        ("emptyTextView2.setTextSize(TypedValue.COMPLEX_UNIT_DIP, 14);", "emptyTextView2.setTextSize(TypedValue.COMPLEX_UNIT_DIP, 15);"),
    ), "calls screen")

    # Stories: larger caption type, roomier caption margins and 3dp rounded progress bars.
    raz_ios_patch(ui_root / "Stories/StoryCaptionView.java", (
        ("textPaint.setTextSize(dp(15));", "textPaint.setTextSize(dp(16));"),
        ("showMorePaint.setTextSize(dp(16));", "showMorePaint.setTextSize(dp(17));"),
        ("horizontalPadding = dp(16);", "horizontalPadding = dp(18);"),
        ("verticalPadding = dp(8);", "verticalPadding = dp(10);"),
    ), "story captions")
    raz_ios_patch(ui_root / "Stories/StoryLinesDrawable.java", (
        (
            "rectTmp.set(x, 0, x + sectionWidth, AndroidUtilities.lerp(dpf2(2), dpf2(5), zoomT * (index == a ? 1 : 0)));",
            "rectTmp.set(x, 0, x + sectionWidth, AndroidUtilities.lerp(dpf2(3), dpf2(5), zoomT * (index == a ? 1 : 0)));",
            0,
        ),
        ("float roundRadius = Math.min(sectionWidth / 2f, dp(1));", "float roundRadius = Math.min(sectionWidth / 2f, dp(1.5f));"),
        ("gapWidth = dp(2);", "gapWidth = dp(3);"),
        ("final float sectionWidth = (fullWidth - dp(5 * 2) - gapWidth * (count - 1)) / (float) count;", "final float sectionWidth = (fullWidth - dp(6 * 2) - gapWidth * (count - 1)) / (float) count;"),
        ("final float indexX = dp(5) + gapWidth * index + sectionWidth * (index + .5f);", "final float indexX = dp(6) + gapWidth * index + sectionWidth * (index + .5f);"),
    ), "story progress bars")

    # Media player: heavier rounded seek bar with larger labels, iOS photo title size.
    raz_ios_patch(ui_root / "Components/VideoPlayerSeekBar.java", (
        ("private int lineHeight = AndroidUtilities.dp(4);", "private int lineHeight = AndroidUtilities.dp(5);"),
        ("private int smallLineHeight = AndroidUtilities.dp(2);", "private int smallLineHeight = AndroidUtilities.dp(3);"),
        ("currentRadius = AndroidUtilities.dp(6);", "currentRadius = AndroidUtilities.dp(7);"),
        ("int newRad = AndroidUtilities.dp(pressed ? 8 : 6);", "int newRad = AndroidUtilities.dp(pressed ? 9 : 7);"),
        ("timestampLabelPaint.setTextSize(AndroidUtilities.dp(12));", "timestampLabelPaint.setTextSize(AndroidUtilities.dp(13));"),
    ), "media player seek bar")
    raz_ios_patch(ui_root / "PhotoViewer.java", (
        ("titleTextView[i].setTextSize(20);", "titleTextView[i].setTextSize(17);"),
        ("videoPlayerTime.setTextSize(14);", "videoPlayerTime.setTextSize(13);"),
    ), "media viewer typography")

    # Camera and story recorder: iOS-like round gallery thumbnails and larger shutter ring.
    raz_ios_patch(ui_root / "Stories/recorder/StoryRecorder.java", (
        ("titleTextView.setTextSize(20);", "titleTextView.setTextSize(17);"),
    ), "story recorder title")
    raz_ios_patch(ui_root / "Stories/recorder/RecordControl.java", (
        ("galleryImage.setRoundRadius(dp(6));", "galleryImage.setRoundRadius(dp(12));"),
        ("Theme.createRoundRectDrawable(dp(6), 0xFF2E2E2F)", "Theme.createRoundRectDrawable(dp(12), 0xFF2E2E2F)"),
        ("float or = Math.max(dpf2(33.5f), r + lerp(dpf2(4.5f), dp(9), touchIsCenterT)", "float or = Math.max(dpf2(35f), r + lerp(dpf2(4.5f), dp(9), touchIsCenterT)"),
    ), "camera record control")

    # Tablet and landscape: phone-like navigation/emoji density and aligned attach preview header.
    raz_ios_patch(ui_root / "ActionBar/ActionBar.java", (
        (
            "paint.setTextSize(dp(!AndroidUtilities.isTablet() && getResources().getConfiguration().orientation == Configuration.ORIENTATION_LANDSCAPE ? 18 : 20));",
            "paint.setTextSize(dp(17));",
        ),
    ), "tablet and landscape action bar title")
    raz_ios_patch(ui_root / "Components/EmojiView.java", (
        ("emojiSize = AndroidUtilities.dp(AndroidUtilities.isTablet() ? 40 : 32);", "emojiSize = AndroidUtilities.dp(AndroidUtilities.isTablet() ? 34 : 32);", 0),
        ("AndroidUtilities.dp(AndroidUtilities.isTablet() ? 60 : 45)", "AndroidUtilities.dp(AndroidUtilities.isTablet() ? 52 : 45)"),
    ), "tablet emoji density")
    raz_ios_patch(ui_root / "Components/ChatAttachAlertPhotoLayoutPreview.java", (
        (
            "Gravity.TOP | Gravity.LEFT, AndroidUtilities.isTablet() ? 64 : 56, 0, 40, 0",
            "Gravity.TOP | Gravity.LEFT, 56, 0, 40, 0",
        ),
    ), "tablet attach preview header")

    # In-app icons: iOS-style outlined symbols for call, video call, camera and attach.
    drawable_dir = upstream / "TMessagesProj/src/main/res/drawable"
    raz_ios_icons = {
        "menu_call_create_2_24.xml": (24, "M6.6,3.5 L9,3.5 C9.4,3.5 9.75,3.78 9.85,4.17 L10.55,7.3 C10.64,7.7 10.5,8.1 10.2,8.4 L8.6,10 C9.8,12.4 11.6,14.2 14,15.4 L15.6,13.8 C15.9,13.5 16.3,13.36 16.7,13.45 L19.83,14.15 C20.22,14.25 20.5,14.6 20.5,15 L20.5,17.5 C20.5,19.43 18.93,21 17,21 C9.54,21 3,14.46 3,7 C3,5.07 4.57,3.5 6.6,3.5 Z"),
        "menu_videocall.xml": (24, "M3.5,7 C3.5,5.6 4.6,4.5 6,4.5 L13,4.5 C14.4,4.5 15.5,5.6 15.5,7 L15.5,17 C15.5,18.4 14.4,19.5 13,19.5 L6,19.5 C4.6,19.5 3.5,18.4 3.5,17 Z M15.5,10.2 L20.5,7 L20.5,17 L15.5,13.8 Z"),
        "outline_attach_camera_24.xml": (24, "M4,8 C4,6.6 5.1,5.5 6.5,5.5 L8.2,5.5 L9.3,3.8 C9.6,3.3 10.1,3 10.7,3 L13.3,3 C13.9,3 14.4,3.3 14.7,3.8 L15.8,5.5 L17.5,5.5 C18.9,5.5 20,6.6 20,8 L20,17.5 C20,18.9 18.9,20 17.5,20 L6.5,20 C5.1,20 4,18.9 4,17.5 Z M12,9.2 A3.6,3.6 0 1 0 12,16.4 A3.6,3.6 0 1 0 12,9.2 Z"),
        "mini_attach.xml": (16, "M17.5,8 L9,16.5 C8,17.5 6.4,17.5 5.4,16.5 C4.4,15.5 4.4,13.9 5.4,12.9 L14.8,3.5 C16.4,1.9 19,1.9 20.6,3.5 C22.2,5.1 22.2,7.7 20.6,9.3 L11.7,18.2 C9.4,20.5 5.8,20.5 3.5,18.2 C1.2,15.9 1.2,12.3 3.5,10 L11.2,2.3"),
        # Phase 9: more in-app symbols (search, reply, folder add, stories camera, call add).
        "outline_header_search.xml": (24, "M10.5,4.2 C14,4.2 16.8,7 16.8,10.5 C16.8,14 14,16.8 10.5,16.8 C7,16.8 4.2,14 4.2,10.5 C4.2,7 7,4.2 10.5,4.2 Z M15.6,15.6 L20,20"),
        "outline_search_1_24.xml": (24, "M10.5,4.2 C14,4.2 16.8,7 16.8,10.5 C16.8,14 14,16.8 10.5,16.8 C7,16.8 4.2,14 4.2,10.5 C4.2,7 7,4.2 10.5,4.2 Z M15.6,15.6 L20,20"),
        "menu_reply.xml": (24, "M9.5,14.5 L4.5,9.5 L9.5,4.5 M4.5,9.5 H14 C17.3,9.5 20,12.2 20,15.5 V20"),
        "menu_album_add.xml": (24, "M3.5,7.5 C3.5,6.4 4.4,5.5 5.5,5.5 H9 L11,7.5 H18.5 C19.6,7.5 20.5,8.4 20.5,9.5 V17.5 C20.5,18.6 19.6,19.5 18.5,19.5 H5.5 C4.4,19.5 3.5,18.6 3.5,17.5 Z M12,11.2 V15.8 M9.7,13.5 H14.3"),
        "outline_fab_story_24.xml": (24, "M4,8 C4,6.6 5.1,5.5 6.5,5.5 L8.2,5.5 L9.3,3.8 C9.6,3.3 10.1,3 10.7,3 L13.3,3 C13.9,3 14.4,3.3 14.7,3.8 L15.8,5.5 L17.5,5.5 C18.9,5.5 20,6.6 20,8 L20,17.5 C20,18.9 18.9,20 17.5,20 L6.5,20 C5.1,20 4,18.9 4,17.5 Z M12,9.2 A3.6,3.6 0 1 0 12,16.4 A3.6,3.6 0 1 0 12,9.2 Z"),
        "menu_call_create.xml": (24, "M6.6,3.5 L9,3.5 C9.4,3.5 9.75,3.78 9.85,4.17 L10.55,7.3 C10.64,7.7 10.5,8.1 10.2,8.4 L8.6,10 C9.8,12.4 11.6,14.2 14,15.4 L15.6,13.8 C15.9,13.5 16.3,13.36 16.7,13.45 L19.83,14.15 C20.22,14.25 20.5,14.6 20.5,15 L20.5,17.5 C20.5,19.43 18.93,21 17,21 C9.54,21 3,14.46 3,7 C3,5.07 4.57,3.5 6.6,3.5 Z M18.5,2.5 V7.5 M16,5 H21"),
    }
    for icon_name, (icon_size, icon_path) in raz_ios_icons.items():
        icon_xml = (
            '<?xml version="1.0" encoding="utf-8"?>\n'
            '<vector xmlns:android="http://schemas.android.com/apk/res/android"\n'
            f'    android:width="{icon_size}dp"\n'
            f'    android:height="{icon_size}dp"\n'
            '    android:viewportWidth="24"\n'
            '    android:viewportHeight="24">\n'
            '    <path\n'
            '        android:fillColor="#00000000"\n'
            '        android:strokeColor="#FFFFFFFF"\n'
            '        android:strokeWidth="1.8"\n'
            '        android:strokeLineCap="round"\n'
            '        android:strokeLineJoin="round"\n'
            f'        android:pathData="{icon_path}" />\n'
            '</vector>\n'
        )
        (drawable_dir / icon_name).write_text(icon_xml, encoding="utf-8")

    # In-app message sounds: replace the send/receive tones with short iOS-like chimes.
    raw_dir = upstream / "TMessagesProj/src/main/res/raw"
    import math as raz_math
    import struct as raz_struct
    import wave as raz_wave

    def raz_write_tones(raw_path, notes, harmonic=0.32, decay_rate=9.0, attack_s=0.006):
        # Each note is (frequency_hz, duration_s, gain[, gap_after_s]); frequency 0 is a rest.
        sample_rate = 44100
        total_duration = sum(note[1] + (note[3] if len(note) > 3 else 0.0) for note in notes)
        total_frames = int(sample_rate * total_duration)
        samples = [0.0] * total_frames
        cursor = 0.0
        for note in notes:
            freq, duration, gain = note[0], note[1], note[2]
            gap = note[3] if len(note) > 3 else 0.0
            if freq > 0:
                start = int(sample_rate * cursor)
                count = int(sample_rate * duration)
                for index in range(count):
                    if start + index >= total_frames:
                        break
                    t = index / sample_rate
                    attack = min(1.0, index / (sample_rate * attack_s))
                    decay = raz_math.exp(-t * decay_rate)
                    value = (raz_math.sin(2 * raz_math.pi * freq * t) + harmonic * raz_math.sin(4 * raz_math.pi * freq * t)) * attack * decay * gain
                    samples[start + index] += value
            cursor += duration + gap
        frames = b"".join(raz_struct.pack("<h", int(max(-1.0, min(1.0, value)) * 32767)) for value in samples)
        with raz_wave.open(str(raw_path), "wb") as wav_file:
            wav_file.setnchannels(1)
            wav_file.setsampwidth(2)
            wav_file.setframerate(sample_rate)
            wav_file.writeframes(frames)

    def raz_write_chime(raw_path, notes):
        raz_write_tones(raw_path, notes)

    raz_write_chime(raw_dir / "sound_out.wav", ((1318.5, 0.15, 0.5), (1760.0, 0.22, 0.45)))
    raz_write_chime(raw_dir / "sound_in.wav", ((1760.0, 0.14, 0.45), (1318.5, 0.22, 0.45)))

    # Phase 9: iOS-like call and group sounds. Short soft bell chimes in the same
    # family as the message tones, written as new raw files so custom ringtones
    # and the upstream samples stay untouched.
    # Ringtone: iPhone-style marimba arpeggio that loops cleanly.
    raz_ringtone_arpeggio = (
        (659.25, 0.16, 0.42, 0.02), (987.77, 0.16, 0.42, 0.02),
        (1318.51, 0.18, 0.42, 0.02), (987.77, 0.16, 0.40, 0.02),
        (659.25, 0.16, 0.42, 0.02), (987.77, 0.16, 0.42, 0.02),
        (1479.98, 0.18, 0.42, 0.02), (987.77, 0.16, 0.40, 0.02),
        (0.0, 0.70, 0.0, 0.0),
    )
    raz_write_tones(raw_dir / "raz_ios_ringtone.wav", raz_ringtone_arpeggio + raz_ringtone_arpeggio, harmonic=0.22, decay_rate=6.5, attack_s=0.004)
    # Outgoing ringback: soft single low tone, played every few seconds.
    raz_write_tones(raw_dir / "raz_ios_ringback.wav", ((440.0, 0.40, 0.30, 2.2),), harmonic=0.18, decay_rate=1.2, attack_s=0.02)
    # Connecting pulse (direct call).
    raz_write_tones(raw_dir / "raz_ios_connecting.wav", ((523.25, 0.16, 0.28, 0.50), (523.25, 0.16, 0.28, 0.50)), harmonic=0.2, decay_rate=3.0, attack_s=0.01)
    # Call ended: two soft descending tones.
    raz_write_tones(raw_dir / "raz_ios_call_end.wav", ((783.99, 0.14, 0.40, 0.03), (587.33, 0.24, 0.38)), harmonic=0.24, decay_rate=7.0)
    # Busy: three quick beeps.
    raz_write_tones(raw_dir / "raz_ios_call_busy.wav", ((480.0, 0.18, 0.36, 0.14), (480.0, 0.18, 0.36, 0.14), (480.0, 0.18, 0.36)), harmonic=0.2, decay_rate=4.0, attack_s=0.01)
    # Failed: two lower descending tones.
    raz_write_tones(raw_dir / "raz_ios_call_failed.wav", ((440.0, 0.16, 0.38, 0.04), (349.23, 0.30, 0.36)), harmonic=0.22, decay_rate=5.0)
    # Push-to-talk granted and voice recording start.
    raz_write_tones(raw_dir / "raz_ios_allow_talk.wav", ((880.0, 0.10, 0.36, 0.04), (1174.66, 0.16, 0.34)), harmonic=0.22, decay_rate=9.0)
    raz_write_tones(raw_dir / "raz_ios_record_start.wav", ((1046.5, 0.11, 0.34),), harmonic=0.22, decay_rate=10.0)
    # Group voice chat: rising chime on join, falling chime on leave, soft pulse while connecting.
    raz_write_tones(raw_dir / "raz_ios_group_join.wav", ((659.25, 0.12, 0.40, 0.04), (987.77, 0.20, 0.36)), harmonic=0.24, decay_rate=8.0)
    raz_write_tones(raw_dir / "raz_ios_group_leave.wav", ((987.77, 0.12, 0.40, 0.04), (659.25, 0.20, 0.36)), harmonic=0.24, decay_rate=8.0)
    raz_write_tones(raw_dir / "raz_ios_group_connecting.wav", ((587.33, 0.15, 0.28, 0.55), (587.33, 0.15, 0.28, 0.55)), harmonic=0.2, decay_rate=3.0, attack_s=0.01)

    # Route the call and group sounds to the new tones and use the iOS-like ringtone
    # when the user has not selected a custom or system ringtone.
    vop_service_path = upstream / "TMessagesProj/src/main/java/org/telegram/messenger/voip/VoIPService.java"
    vop_service = vop_service_path.read_text(encoding="utf-8")
    raz_voip_sounds = (
        ("R.raw.voip_connecting", "R.raw.raz_ios_connecting"),
        ("R.raw.voip_ringback", "R.raw.raz_ios_ringback"),
        ("R.raw.voip_failed", "R.raw.raz_ios_call_failed"),
        ("R.raw.voip_end", "R.raw.raz_ios_call_end"),
        ("R.raw.voip_busy", "R.raw.raz_ios_call_busy"),
        ("R.raw.voicechat_leave", "R.raw.raz_ios_group_leave"),
        ("R.raw.voicechat_join", "R.raw.raz_ios_group_join"),
        ("R.raw.voicechat_connecting", "R.raw.raz_ios_group_connecting"),
        ("R.raw.voip_onallowtalk", "R.raw.raz_ios_allow_talk"),
        ("R.raw.voip_recordstart", "R.raw.raz_ios_record_start"),
    )
    for raz_old_sound, raz_new_sound in raz_voip_sounds:
        if ("soundPool.load(this, " + raz_old_sound) in vop_service:
            vop_service = vop_service.replace("soundPool.load(this, " + raz_old_sound, "soundPool.load(this, " + raz_new_sound)
        elif ("soundPool.load(this, " + raz_new_sound) not in vop_service:
            raise RuntimeError("Could not route iOS call sound: " + raz_old_sound)
    raz_old_ringtone = (
        "\t\t\t\t\tif (notificationUri == null) {\n"
        "\t\t\t\t\t\tringtoneUri = RingtoneManager.getDefaultUri(RingtoneManager.TYPE_RINGTONE);\n"
        "\t\t\t\t\t\tisDafaultUri = true;\n"
    )
    raz_new_ringtone = (
        "\t\t\t\t\tif (notificationUri == null) {\n"
        "\t\t\t\t\t\tringtoneUri = Uri.parse(\"android.resource://\" + getPackageName() + \"/\" + R.raw.raz_ios_ringtone);\n"
        "\t\t\t\t\t\tisDafaultUri = true;\n"
    )
    if raz_old_ringtone in vop_service:
        vop_service = vop_service.replace(raz_old_ringtone, raz_new_ringtone, 1)
    elif raz_new_ringtone not in vop_service:
        raise RuntimeError("Could not route iOS default call ringtone")
    vop_service_path.write_text(vop_service, encoding="utf-8")

    # RAZ iOS private chat screen port: header, bubbles, replies, dates and input.
    # Online/typing status uses the iOS system blue (key_chat_status from the palette).
    # Bubble geometry comes from the shared iOS tokens (RazIos) set in the pass above.
    raz_ios_patch(ui_root / "ActionBar/Theme.java", (
        ("chat_timePaint.setTextSize(dp(12));", "chat_timePaint.setTextSize(dp(13));"),
    ), "private chat message time")

    # iOS reply quote: a thicker rounded accent bar next to the quoted message.
    raz_ios_patch(ui_root / "Components/ReplyMessageLine.java", (
        ("final float lineRight = rect.left + Math.max(dp(3), dp(2 * rad));", "final float lineRight = rect.left + Math.max(dp(4), dp(2 * rad));"),
        ("canvas.clipRect(rectF.left, rectF.top, rectF.left + dp(3), rectF.bottom);", "canvas.clipRect(rectF.left, rectF.top, rectF.left + dp(4), rectF.bottom);", 0),
    ), "reply quote bar")

    # iOS date pills: compact 13sp bold capsule text for day separators and the floating date.
    chat_action_cell_path = ui_root / "Cells/ChatActionCell.java"
    chat_action_cell = chat_action_cell_path.read_text(encoding="utf-8")
    old_date_paint = (
        "        TextPaint paint;\n"
        "        if (isMessageActionSuggestedPostApproval() || currentMessageObject != null && (currentMessageObject.type == MessageObject.TYPE_GIFT_OFFER_REJECTED || currentMessageObject.type == MessageObject.TYPE_SHARING_OFFER)) {\n"
    )
    new_date_paint = (
        "        TextPaint paint;\n"
        "        if (currentMessageObject != null && (currentMessageObject.isDateObject || currentMessageObject.type == MessageObject.TYPE_DATE) || currentMessageObject == null && customDate != 0) {\n"
        "            paint = new TextPaint((TextPaint) getThemedPaint(Theme.key_paint_chatActionText2));\n"
        "            paint.setTextSize(dp(13));\n"
        "            paint.setTypeface(AndroidUtilities.bold());\n"
        "        } else if (isMessageActionSuggestedPostApproval() || currentMessageObject != null && (currentMessageObject.type == MessageObject.TYPE_GIFT_OFFER_REJECTED || currentMessageObject.type == MessageObject.TYPE_SHARING_OFFER)) {\n"
    )
    if old_date_paint in chat_action_cell:
        chat_action_cell = chat_action_cell.replace(old_date_paint, new_date_paint, 1)
    elif new_date_paint not in chat_action_cell:
        raise RuntimeError("Could not restyle iOS date pills in ChatActionCell")
    chat_action_cell_path.write_text(chat_action_cell, encoding="utf-8")

    # RAZ iOS private chat complete pass: unify bubble geometry, compact reaction pills,
    # reply preview typography, send circle, message menu rows and the floating date.
    raz_ios_patch(ui_root / "Components/Reactions/ReactionsLayoutInBubble.java", (
        ("button.height = dp(26);", "button.height = dp(24);", 0),
        ("button.avatarsDrawable.height = dp(26);", "button.avatarsDrawable.height = dp(24);"),
        ("currentY += button.height + dp(4);", "currentY += button.height + dp(5);"),
        ("currentX += button.width + dp(4);", "currentX += button.width + dp(5);"),
        ("height = currentY + (reactionButtons.size() == 0 ? 0 : dp(26));", "height = currentY + (reactionButtons.size() == 0 ? 0 : dp(24));"),
        ("textPaint.setTextSize(dp(12));", "textPaint.setTextSize(dp(13));"),
    ), "private chat reaction pills")
    raz_ios_patch(ui_root / "Components/ChatReplyContainer.java", (
        ("            name.setTextSize(14);", "            name.setTextSize(15);"),
        ("            obj.setTextSize(14);", "            obj.setTextSize(15);"),
        ("            objHint.setTextSize(14);", "            objHint.setTextSize(15);"),
        ("            image.setRoundRadius(dp(6));", "            image.setRoundRadius(dp(8));"),
    ), "private chat reply preview")
    raz_ios_patch(ui_root / "Components/ChatActivityEnterView.java", (
        ("            return getMeasuredHeight() - dp(8);", "            return getMeasuredHeight() - dp(10);", 0),
    ), "private chat send button circle")
    raz_ios_patch(ui_root / "ActionBar/ActionBarMenuSubItem.java", (
        ("    private int itemHeight = 48;", "    private int itemHeight = 50;"),
    ), "private chat message menu rows")
    raz_ios_patch(ui_root / "ChatActivity.java", (
        (
            "        return createMenuTextOption(context, resourcesProvider, text, 14);",
            "        return createMenuTextOption(context, resourcesProvider, text, 15);",
        ),
    ), "private chat message menu hint")

    # iOS navigation typography, sheets, context menus and alert corners.
    action_bar_path = upstream / "TMessagesProj/src/main/java/org/telegram/ui/ActionBar/ActionBar.java"
    action_bar = action_bar_path.read_text(encoding="utf-8")
    nav_patches = (
        (
            "titleTextView[i].setTextSize(glassMode ? 17 : !AndroidUtilities.isTablet() && getResources().getConfiguration().orientation == Configuration.ORIENTATION_LANDSCAPE ? 18 : 20);",
            "titleTextView[i].setTextSize(17);",
            "iOS navigation title size",
        ),
        (
            "titleTextView[i].setTextSize(glassMode ? 17 : AndroidUtilities.isTablet() ? 20 : 18);",
            "titleTextView[i].setTextSize(17);",
            "iOS tablet navigation title size",
        ),
        (
            "subtitleTextView.setTextSize(AndroidUtilities.isTablet() ? 16 : 14);",
            "subtitleTextView.setTextSize(AndroidUtilities.isTablet() ? 14 : 13);",
            "iOS navigation subtitle size",
        ),
        (
            "additionalSubtitleTextView.setTextSize(AndroidUtilities.isTablet() ? 16 : 14);",
            "additionalSubtitleTextView.setTextSize(AndroidUtilities.isTablet() ? 14 : 13);",
            "iOS additional subtitle size",
        ),
        (
            "subtitleTextView.setTextSize(!AndroidUtilities.isTablet() && getResources().getConfiguration().orientation == Configuration.ORIENTATION_LANDSCAPE ? 14 : 16);",
            "subtitleTextView.setTextSize(13);",
            "iOS landscape subtitle size",
        ),
        (
            "additionalSubtitleTextView.setTextSize(!AndroidUtilities.isTablet() && getResources().getConfiguration().orientation == Configuration.ORIENTATION_LANDSCAPE ? 14 : 16);",
            "additionalSubtitleTextView.setTextSize(13);",
            "iOS landscape additional subtitle size",
        ),
    )
    for old_value, new_value, label in nav_patches:
        if old_value in action_bar:
            action_bar = action_bar.replace(old_value, new_value)
        elif new_value not in action_bar:
            raise RuntimeError("Could not apply " + label)
    action_bar_path.write_text(action_bar, encoding="utf-8")

    popup_path = upstream / "TMessagesProj/src/main/java/org/telegram/ui/ActionBar/ActionBarPopupWindow.java"
    popup_source = popup_path.read_text(encoding="utf-8")
    # iOS context menus open with a quick ease-out growth and a soft horizontal squeeze.
    old_popup_duration = "windowAnimatorSet.setDuration(150 + 16 * visibleCount);"
    new_popup_duration = (
        "windowAnimatorSet.setDuration(180 + 14 * visibleCount);\n"
        "        windowAnimatorSet.setInterpolator(org.telegram.ui.Components.CubicBezierInterpolator.EASE_OUT_QUINT);"
    )
    popup_duration_count = popup_source.count(old_popup_duration)
    if popup_duration_count == 2:
        popup_source = popup_source.replace(old_popup_duration, new_popup_duration)
    elif "CubicBezierInterpolator.EASE_OUT_QUINT" not in popup_source:
        raise RuntimeError(f"Expected 2 context-menu open durations; found {popup_duration_count}")
    old_popup_static_play = (
        "        windowAnimatorSet.playTogether(\n"
        "                ObjectAnimator.ofFloat(content, \"backScaleY\", 0.0f, finalScaleY),\n"
        "                ObjectAnimator.ofInt(content, \"backAlpha\", 0, 255),\n"
        "                childtranslations\n"
        "        );"
    )
    new_popup_static_play = (
        "        windowAnimatorSet.playTogether(\n"
        "                ObjectAnimator.ofFloat(content, \"backScaleY\", 0.0f, finalScaleY),\n"
        "                ObjectAnimator.ofInt(content, \"backAlpha\", 0, 255),\n"
        "                ObjectAnimator.ofFloat(content, View.SCALE_X, 0.94f, 1f),\n"
        "                childtranslations\n"
        "        );"
    )
    if old_popup_static_play in popup_source:
        popup_source = popup_source.replace(old_popup_static_play, new_popup_static_play, 1)
    elif new_popup_static_play not in popup_source:
        raise RuntimeError("Could not add the iOS context-menu scale animation")
    old_popup_instance_play = (
        "            windowAnimatorSet.playTogether(\n"
        "                    ObjectAnimator.ofFloat(content, \"backScaleY\", 0.0f, finalScaleY),\n"
        "                    ObjectAnimator.ofInt(content, \"backAlpha\", 0, 255));"
    )
    new_popup_instance_play = (
        "            windowAnimatorSet.playTogether(\n"
        "                    ObjectAnimator.ofFloat(content, \"backScaleY\", 0.0f, finalScaleY),\n"
        "                    ObjectAnimator.ofInt(content, \"backAlpha\", 0, 255),\n"
        "                    ObjectAnimator.ofFloat(content, View.SCALE_X, 0.94f, 1f));"
    )
    if old_popup_instance_play in popup_source:
        popup_source = popup_source.replace(old_popup_instance_play, new_popup_instance_play, 1)
    elif new_popup_instance_play not in popup_source:
        raise RuntimeError("Could not add the iOS context-menu scale animation")
    old_popup_radius = "path.addRoundRect(AndroidUtilities.rectTmp, dp(12), dp(12), Path.Direction.CW);"
    new_popup_radius = "path.addRoundRect(AndroidUtilities.rectTmp, dp(14), dp(14), Path.Direction.CW);"
    if old_popup_radius in popup_source:
        popup_source = popup_source.replace(old_popup_radius, new_popup_radius, 1)
    elif new_popup_radius not in popup_source:
        raise RuntimeError("Could not round iOS context menus")
    old_popup_selector = "child.setBackground(Theme.createRadSelectorDrawable(color, a == 0 ? 6 : 0, a == count - 1 ? 6 : 0));"
    new_popup_selector = "child.setBackground(Theme.createRadSelectorDrawable(color, a == 0 ? 8 : 0, a == count - 1 ? 8 : 0));"
    if old_popup_selector in popup_source:
        popup_source = popup_source.replace(old_popup_selector, new_popup_selector, 1)
    elif new_popup_selector not in popup_source:
        raise RuntimeError("Could not round iOS context menu selection")
    popup_path.write_text(popup_source, encoding="utf-8")

    # iOS context menu rows: 17sp menu labels on slightly taller rows.
    sub_item_path = upstream / "TMessagesProj/src/main/java/org/telegram/ui/ActionBar/ActionBarMenuSubItem.java"
    sub_item = sub_item_path.read_text(encoding="utf-8")
    old_sub_item_text = "        textView.setTextSize(TypedValue.COMPLEX_UNIT_DIP, 16);"
    new_sub_item_text = "        textView.setTextSize(TypedValue.COMPLEX_UNIT_DIP, 17);"
    if old_sub_item_text in sub_item:
        sub_item = sub_item.replace(old_sub_item_text, new_sub_item_text, 1)
    elif new_sub_item_text not in sub_item:
        raise RuntimeError("Could not set the iOS menu row text size")
    sub_item_path.write_text(sub_item, encoding="utf-8")

    menu_item_path = upstream / "TMessagesProj/src/main/java/org/telegram/ui/ActionBar/ActionBarMenuItem.java"
    menu_item = menu_item_path.read_text(encoding="utf-8")
    old_menu_height = "        layoutParams.height = AndroidUtilities.dp(48);\n        cell.setLayoutParams(layoutParams);\n        return cell;"
    new_menu_height = "        layoutParams.height = AndroidUtilities.dp(50);\n        cell.setLayoutParams(layoutParams);\n        return cell;"
    if old_menu_height in menu_item:
        menu_item = menu_item.replace(old_menu_height, new_menu_height, 1)
    elif new_menu_height not in menu_item:
        raise RuntimeError("Could not set the iOS menu row height")
    menu_item_path.write_text(menu_item, encoding="utf-8")

    alert_path = upstream / "TMessagesProj/src/main/java/org/telegram/ui/ActionBar/AlertDialog.java"
    alert_source = alert_path.read_text(encoding="utf-8")
    old_alert_radius = "float rad = dp(12);"
    new_alert_radius = "float rad = dp(14);"
    if old_alert_radius in alert_source:
        alert_source = alert_source.replace(old_alert_radius, new_alert_radius, 1)
    elif new_alert_radius not in alert_source:
        raise RuntimeError("Could not round iOS alert dialogs")
    alert_path.write_text(alert_source, encoding="utf-8")

    # Telegram iOS large title: the main chat list shows a taller, heavier title than
    # inner screens. Keep the native ActionBar, add a per-screen size override.
    action_bar = action_bar_path.read_text(encoding="utf-8")
    if "private boolean razLargeTitle;" not in action_bar:
        action_bar = action_bar.replace(
            "private boolean glassMode;",
            "private boolean glassMode;\n    private boolean razLargeTitle;",
            1,
        )
    large_title_setter = """    public void setRazLargeTitle(boolean value) {
        if (razLargeTitle != value) {
            razLargeTitle = value;
            requestLayout();
        }
    }

    public void setMenuOffsetSuppressed(boolean menuOffsetSuppressed) {"""
    if "public void setRazLargeTitle(boolean value)" not in action_bar:
        if "    public void setMenuOffsetSuppressed(boolean menuOffsetSuppressed) {" not in action_bar:
            raise RuntimeError("Could not locate ActionBar.setMenuOffsetSuppressed")
        action_bar = action_bar.replace(
            "    public void setMenuOffsetSuppressed(boolean menuOffsetSuppressed) {",
            large_title_setter,
            1,
        )
    large_title_size = "titleTextView[i].setTextSize(razLargeTitle ? (int) org.telegram.ui.Components.RazIos.NAV_LARGE_TITLE_SIZE_SP : (int) org.telegram.ui.Components.RazIos.NAV_TITLE_SIZE_SP);"
    if large_title_size not in action_bar:
        size_count = action_bar.count("titleTextView[i].setTextSize(17);")
        if size_count != 3:
            raise RuntimeError(f"Expected 3 ActionBar title size calls; found {size_count}")
        action_bar = action_bar.replace("titleTextView[i].setTextSize(17);", large_title_size)
    old_large_measure = "MeasureSpec.makeMeasureSpec(dp(24) + titleTextView[i].getPaddingTop() + titleTextView[i].getPaddingBottom(), MeasureSpec.AT_MOST)"
    new_large_measure = "MeasureSpec.makeMeasureSpec(dp(razLargeTitle ? (int) Math.ceil(org.telegram.ui.Components.RazIos.NAV_LARGE_TITLE_SIZE_SP * 1.3f) : 24) + titleTextView[i].getPaddingTop() + titleTextView[i].getPaddingBottom(), MeasureSpec.AT_MOST)"
    if old_large_measure in action_bar:
        action_bar = action_bar.replace(old_large_measure, new_large_measure, 1)
    elif new_large_measure not in action_bar:
        raise RuntimeError("Could not enlarge the ActionBar title measure for the iOS large title")
    action_bar_path.write_text(action_bar, encoding="utf-8")

    tabs_metrics_path = upstream / "TMessagesProj/src/main/java/org/telegram/ui/DialogsActivity.java"
    tabs_metrics = tabs_metrics_path.read_text(encoding="utf-8")
    old_main_tabs_anchor = "            actionBar.getTitlesContainer().setTranslationX(dp(4));"
    new_main_tabs_anchor = (
        "            actionBar.setRazLargeTitle(true);\n"
        "            actionBar.getTitlesContainer().setTranslationX(dp(4));"
    )
    if old_main_tabs_anchor in tabs_metrics:
        tabs_metrics = tabs_metrics.replace(old_main_tabs_anchor, new_main_tabs_anchor, 1)
    elif "actionBar.setRazLargeTitle(true);" not in tabs_metrics:
        raise RuntimeError("Could not enable the iOS large title on the main chat list")
    tabs_metrics_path.write_text(tabs_metrics, encoding="utf-8")

    # Telegram iOS segmented tabs: larger label and a short rounded capsule indicator
    # instead of the full-width underline.
    sliding_tab_path = upstream / "TMessagesProj/src/main/java/org/telegram/ui/Components/SlidingTabView.java"
    sliding_tab = sliding_tab_path.read_text(encoding="utf-8")
    old_sliding_text = "tab.setTextSize(TypedValue.COMPLEX_UNIT_DIP, 14);"
    new_sliding_text = "tab.setTextSize(TypedValue.COMPLEX_UNIT_DIP, 15);"
    if old_sliding_text in sliding_tab:
        sliding_tab = sliding_tab.replace(old_sliding_text, new_sliding_text, 1)
    elif new_sliding_text not in sliding_tab:
        raise RuntimeError("Could not tune the iOS sliding-tab label size")
    old_sliding_paint = "        paint.setColor(0xffffffff);"
    new_sliding_paint = "        paint.setColor(0xffffffff);\n        paint.setAntiAlias(true);"
    if old_sliding_paint in sliding_tab:
        sliding_tab = sliding_tab.replace(old_sliding_paint, new_sliding_paint, 1)
    elif new_sliding_paint not in sliding_tab:
        raise RuntimeError("Could not smooth the iOS sliding-tab indicator")
    old_sliding_indicator = "        canvas.drawRect(tabX, getHeight() - AndroidUtilities.dp(2), (tabX + tabWidth), getHeight(), paint);"
    new_sliding_indicator = """        float razIndent = Math.min(AndroidUtilities.dp(28), tabWidth * 0.28f);
        float razIndicatorHeight = AndroidUtilities.dp(3);
        float razIndicatorBottom = getHeight() - AndroidUtilities.dp(2);
        canvas.drawRoundRect(tabX + razIndent, razIndicatorBottom - razIndicatorHeight, tabX + tabWidth - razIndent, razIndicatorBottom, razIndicatorHeight / 2f, razIndicatorHeight / 2f, paint);"""
    if old_sliding_indicator in sliding_tab:
        sliding_tab = sliding_tab.replace(old_sliding_indicator, new_sliding_indicator, 1)
    elif "razIndicatorHeight" not in sliding_tab:
        raise RuntimeError("Could not restyle the sliding-tab indicator as an iOS capsule")
    sliding_tab_path.write_text(sliding_tab, encoding="utf-8")

    # iOS action sheets: 20sp button labels on 57dp rows, a 13sp gray caption and a 15sp large title.
    bottom_sheet_path = upstream / "TMessagesProj/src/main/java/org/telegram/ui/ActionBar/BottomSheet.java"
    raz_ios_patch(bottom_sheet_path, (
        (
            "                textView.setTextSize(TypedValue.COMPLEX_UNIT_DIP, 16);\n"
            "                addView(textView, LayoutHelper.createFrame(LayoutHelper.WRAP_CONTENT, LayoutHelper.WRAP_CONTENT, (LocaleController.isRTL ? Gravity.RIGHT : Gravity.LEFT) | Gravity.CENTER_VERTICAL));",
            "                textView.setTextSize(TypedValue.COMPLEX_UNIT_DIP, org.telegram.ui.Components.RazIos.SHEET_ITEM_SIZE_SP);\n"
            "                addView(textView, LayoutHelper.createFrame(LayoutHelper.WRAP_CONTENT, LayoutHelper.WRAP_CONTENT, (LocaleController.isRTL ? Gravity.RIGHT : Gravity.LEFT) | Gravity.CENTER_VERTICAL));",
        ),
        (
            "            int height = currentType == 2 ? 80 : 48;",
            "            int height = currentType == 2 ? 80 : org.telegram.ui.Components.RazIos.SHEET_ITEM_HEIGHT_DP;",
        ),
        (
            "            int height = 48;\n            titleView.setText(title);",
            "            int height = org.telegram.ui.Components.RazIos.SHEET_ITEM_HEIGHT_DP;\n            titleView.setText(title);",
        ),
        (
            "                                    topOffset += dp(48);",
            "                                    topOffset += dp(org.telegram.ui.Components.RazIos.SHEET_ITEM_HEIGHT_DP);",
        ),
        (
            "                    containerView.addView(cell, LayoutHelper.createFrame(LayoutHelper.MATCH_PARENT, 48, Gravity.LEFT | Gravity.TOP, 0, topOffset, 0, 0));\n"
            "                    topOffset += 48;",
            "                    containerView.addView(cell, LayoutHelper.createFrame(LayoutHelper.MATCH_PARENT, org.telegram.ui.Components.RazIos.SHEET_ITEM_HEIGHT_DP, Gravity.LEFT | Gravity.TOP, 0, topOffset, 0, 0));\n"
            "                    topOffset += org.telegram.ui.Components.RazIos.SHEET_ITEM_HEIGHT_DP;",
        ),
        (
            "                titleView.setTextColor(getThemedColor(Theme.key_dialogTextBlack));\n                titleView.setTextSize(TypedValue.COMPLEX_UNIT_DIP, 20);",
            "                titleView.setTextColor(getThemedColor(Theme.key_dialogTextBlack));\n                titleView.setTextSize(TypedValue.COMPLEX_UNIT_DIP, org.telegram.ui.Components.RazIos.SHEET_TITLE_SIZE_SP);",
        ),
        (
            "                titleView.setTextColor(getThemedColor(Theme.key_dialogTextGray2));\n                titleView.setTextSize(TypedValue.COMPLEX_UNIT_DIP, 16);",
            "                titleView.setTextColor(getThemedColor(Theme.key_dialogTextGray2));\n                titleView.setTextSize(TypedValue.COMPLEX_UNIT_DIP, org.telegram.ui.Components.RazIos.SHEET_CAPTION_SIZE_SP);",
        ),
    ), "action sheet layout")

    # Telegram iOS inset grouped lists: a little more side margin and rounder cards.
    universal_recycler_path = upstream / "TMessagesProj/src/main/java/org/telegram/ui/Components/UniversalRecyclerView.java"
    universal_recycler = universal_recycler_path.read_text(encoding="utf-8")
    old_group_metrics = "setSections(dp(12), dp(16)"
    new_group_metrics = "setSections(dp(16), dp(18)"
    group_count = universal_recycler.count(old_group_metrics)
    if group_count == 2:
        universal_recycler = universal_recycler.replace(old_group_metrics, new_group_metrics)
    elif new_group_metrics not in universal_recycler:
        raise RuntimeError(f"Expected 2 inset grouped-list section defaults; found {group_count}")
    universal_recycler_path.write_text(universal_recycler, encoding="utf-8")

    # iOS settings rows: larger labels, slightly taller rows and rounder icon tiles.
    settings_path = upstream / "TMessagesProj/src/main/java/org/telegram/ui/SettingsActivity.java"
    settings_source = settings_path.read_text(encoding="utf-8")
    setting_patches = (
        ("titleView.setTextSize(TypedValue.COMPLEX_UNIT_DIP, 16);", "titleView.setTextSize(TypedValue.COMPLEX_UNIT_DIP, 17);", "settings row title size"),
        ("valueView.setTextSize(TypedValue.COMPLEX_UNIT_DIP, 16);", "valueView.setTextSize(TypedValue.COMPLEX_UNIT_DIP, 17);", "settings row value size"),
        ("MeasureSpec.makeMeasureSpec(dp(mini ? 44 : twoLines ? 60 : 50), MeasureSpec.EXACTLY)", "MeasureSpec.makeMeasureSpec(dp(mini ? 44 : twoLines ? 64 : 52), MeasureSpec.EXACTLY)", "settings row height"),
        ("final float r = dp(10);", "final float r = dp(12);", "settings icon tile radius"),
    )
    for old_value, new_value, label in setting_patches:
        if old_value in settings_source:
            settings_source = settings_source.replace(old_value, new_value, 1)
        elif new_value not in settings_source:
            raise RuntimeError("Could not tune " + label)
    settings_path.write_text(settings_source, encoding="utf-8")

    # iOS profile header typography: the profile name is the screen's large title.
    profile2_path = upstream / "TMessagesProj/src/main/java/org/telegram/ui/ProfileActivity2.java"
    profile2 = profile2_path.read_text(encoding="utf-8")
    profile_patches = (
        ("title.setTextSize(25);", "title.setTextSize(27);", "profile large title size"),
        ("subtitle.setTextSize(14);", "subtitle.setTextSize(15);", "profile subtitle size"),
    )
    for old_value, new_value, label in profile_patches:
        if old_value in profile2:
            profile2 = profile2.replace(old_value, new_value, 1)
        elif new_value not in profile2:
            raise RuntimeError("Could not tune " + label)
    profile2_path.write_text(profile2, encoding="utf-8")

    # iOS-style wheel picker: a soft rounded selection band behind the middle value
    # instead of two color lines. Applies to date, time and timer pickers.
    number_picker_path = upstream / "TMessagesProj/src/main/java/org/telegram/ui/Components/NumberPicker.java"
    number_picker = number_picker_path.read_text(encoding="utf-8")
    old_picker_divider = "        mSelectionDivider.setColor(getThemedColor(Theme.key_featuredStickers_addButton));"
    new_picker_divider = "        mSelectionDivider.setColor(getThemedColor(Theme.key_featuredStickers_addButton));\n        mSelectionDivider.setAlpha(0);"
    if old_picker_divider in number_picker:
        number_picker = number_picker.replace(old_picker_divider, new_picker_divider, 1)
    elif new_picker_divider not in number_picker:
        raise RuntimeError("Could not hide the Android picker divider lines")
    old_picker_draw = "        x += textOffset;\n        float y = mCurrentScrollOffset;"
    new_picker_draw = """        x += textOffset;
        float y = mCurrentScrollOffset;
        if (mSelectorElementHeight > 0 && getMeasuredHeight() > 0) {
            Paint razPickerHighlight = new Paint(Paint.ANTI_ALIAS_FLAG);
            razPickerHighlight.setColor(Theme.multAlpha(getThemedColor(Theme.key_windowBackgroundWhiteGrayText), 0.14f));
            float razPickerRow = mSelectorElementHeight * 0.82f;
            float razPickerMid = getMeasuredHeight() / 2f;
            canvas.drawRoundRect(AndroidUtilities.dp(8), razPickerMid - razPickerRow / 2f, getWidth() - AndroidUtilities.dp(8), razPickerMid + razPickerRow / 2f, razPickerRow / 2f, razPickerRow / 2f, razPickerHighlight);
        }"""
    if old_picker_draw in number_picker:
        number_picker = number_picker.replace(old_picker_draw, new_picker_draw, 1)
    elif "razPickerHighlight" not in number_picker:
        raise RuntimeError("Could not add the iOS wheel picker selection band")
    number_picker_path.write_text(number_picker, encoding="utf-8")

    # iOS alert buttons: 17sp labels with blue tint (color comes from the iOS palette).
    alert_path = upstream / "TMessagesProj/src/main/java/org/telegram/ui/ActionBar/AlertDialog.java"
    alert_source = alert_path.read_text(encoding="utf-8")
    alert_button_size = "TypedValue.COMPLEX_UNIT_DIP, 17);"
    old_alert_button_text = "TypedValue.COMPLEX_UNIT_DIP, 16);"
    if alert_button_size not in alert_source:
        button_count = alert_source.count(old_alert_button_text)
        if button_count < 4:
            raise RuntimeError(f"Expected alert dialog button text sizes; found {button_count}")
        alert_source = alert_source.replace(old_alert_button_text, alert_button_size)
    alert_path.write_text(alert_source, encoding="utf-8")

    # iOS chat-list folder tabs: 15sp labels with a 12sp unread counter.
    filter_tabs_path = upstream / "TMessagesProj/src/main/java/org/telegram/ui/Components/FilterTabsView.java"
    filter_tabs = filter_tabs_path.read_text(encoding="utf-8")
    filter_patches = (
        ("textCounterPaint.setTextSize(dpf2(11f));", "textCounterPaint.setTextSize(dpf2(12f));", "folder tab counter size"),
        ("textPaint.setTextSize(dpf2(14f));", "textPaint.setTextSize(dpf2(15f));", "folder tab label size"),
    )
    for old_value, new_value, label in filter_patches:
        if old_value in filter_tabs:
            filter_tabs = filter_tabs.replace(old_value, new_value, 1)
        elif new_value not in filter_tabs:
            raise RuntimeError("Could not tune " + label)
    filter_tabs_path.write_text(filter_tabs, encoding="utf-8")

    # RAZ uses the same free on-device ML Kit translation approach as the Rooyesh helper.
    # Translation models download on first use and are then reused locally; no Telegram Premium API.
    translate_gradle_path = upstream / "TMessagesProj/build.gradle"
    translate_gradle = translate_gradle_path.read_text(encoding="utf-8")
    old_mlkit_translate_dependency = "//    implementation 'com.google.mlkit:translate:17.0.3'"
    new_mlkit_translate_dependency = "implementation 'com.google.mlkit:translate:17.0.3'"
    if old_mlkit_translate_dependency in translate_gradle:
        translate_gradle = translate_gradle.replace(old_mlkit_translate_dependency, new_mlkit_translate_dependency, 1)
    elif new_mlkit_translate_dependency not in translate_gradle:
        raise RuntimeError("Could not enable the ML Kit on-device translation dependency")
    translate_gradle_path.write_text(translate_gradle, encoding="utf-8")

    translate_alert2_path = upstream / "TMessagesProj/src/main/java/org/telegram/ui/Components/TranslateAlert2.java"
    translate_alert2 = translate_alert2_path.read_text(encoding="utf-8")
    old_mlkit_import = "//import com.google.mlkit.nl.translate.TranslateLanguage;"
    new_mlkit_import = """import com.google.mlkit.nl.translate.TranslateLanguage;
import com.google.mlkit.nl.translate.Translation;
import com.google.mlkit.nl.translate.Translator;
import com.google.mlkit.nl.translate.TranslatorOptions;"""
    if old_mlkit_import in translate_alert2:
        translate_alert2 = translate_alert2.replace(old_mlkit_import, new_mlkit_import, 1)
    elif all(line in translate_alert2 for line in new_mlkit_import.splitlines()):
        pass
    else:
        raise RuntimeError("Could not add ML Kit translation imports")
    old_single_message_request = re.compile(
        r"(?ms)^        TLRPC\.TL_messages_translateText req = new TLRPC\.TL_messages_translateText\(\);.*?^        \}\);\n    \}"
    )
    new_single_message_request = """        // RAZ: use the existing online fallback instead of Telegram's Premium translateText endpoint.
        translateAlt();
    }"""
    if old_single_message_request.search(translate_alert2):
        translate_alert2, single_count = old_single_message_request.subn(new_single_message_request, translate_alert2, count=1)
        if single_count != 1:
            raise RuntimeError("Could not route single-message translation to the online fallback")
    elif "RAZ: use the existing online fallback instead of Telegram's Premium translateText endpoint." not in translate_alert2:
        raise RuntimeError("Could not locate TranslateAlert2's single-message request")
    # Replace Telegram's online fallback with free on-device ML Kit translation.
    # First-use models download dynamically; subsequent translations run locally without Telegram Premium.
    local_translate_pattern = re.compile(
        r"(?ms)^    private static void alternativeTranslateInternal\(String text, String fromLng, String toLng, Utilities\.Callback2<String, Boolean> done\) \{\n.*?^    \}\n"
    )
    new_local_translate_method = """    private static final java.util.HashMap<String, Translator> razTranslatorCache = new java.util.HashMap<>();

    private static Translator getRazTranslator(String fromLng, String toLng) {
        String key = fromLng + "->" + toLng;
        synchronized (razTranslatorCache) {
            Translator translator = razTranslatorCache.get(key);
            if (translator == null) {
                TranslatorOptions options = new TranslatorOptions.Builder()
                        .setSourceLanguage(fromLng)
                        .setTargetLanguage(toLng)
                        .build();
                translator = Translation.getClient(options);
                razTranslatorCache.put(key, translator);
            }
            return translator;
        }
    }

    private static String razCasualizePersian(String text) {
        if (text == null || text.isEmpty()) {
            return text;
        }
        return text
                .replace("نمی‌باشد", "نیست")
                .replace("نمی باشد", "نیست")
                .replace("نمی‌توانید", "نمی‌تونید")
                .replace("نمی‌توانی", "نمی‌تونی")
                .replace("نمی‌توانم", "نمی‌تونم")
                .replace("نمی‌خواهم", "نمی‌خوام")
                .replace("نمی‌خواهد", "نمی‌خواد")
                .replace("می‌باشد", "هست")
                .replace("می باشد", "هست")
                .replace("می‌توانید", "می‌تونی")
                .replace("می‌توانی", "می‌تونی")
                .replace("می‌توانم", "می‌تونم")
                .replace("می‌خواهید", "می‌خوای")
                .replace("می‌خواهی", "می‌خوای")
                .replace("می‌خواهم", "می‌خوام")
                .replace("می‌خواهد", "می‌خواد")
                .replace("می‌گردد", "می‌شه")
                .replace("می گردد", "می‌شه")
                .replace("متشکرم", "ممنون")
                .replace("با تشکر", "ممنون");
    }

    private static void alternativeTranslateInternal(String text, String fromLng, String toLng, Utilities.Callback2<String, Boolean> done) {
        if (done == null) {
            return;
        }
        final String input = Uri.decode(text == null ? "" : text);
        if (input.trim().isEmpty()) {
            AndroidUtilities.runOnUIThread(() -> done.run(input, false));
            return;
        }
        if (org.telegram.messenger.RazConfig.getBool("translator_online", false)) {
            org.telegram.messenger.RazTranslator.translate(input, fromLng, toLng, (result, rateLimit) -> {
                if (result != null && !result.trim().isEmpty()) {
                    done.run(result, false);
                } else {
                    translateWithMlKit(input, fromLng, toLng, done);
                }
            });
            return;
        }
        translateWithMlKit(input, fromLng, toLng, (result, rateLimit) -> {
            if (result != null && !result.trim().isEmpty()) {
                done.run(result, false);
                return;
            }
            org.telegram.messenger.RazTranslator.translate(input, fromLng, toLng, done);
        });
    }

    private static void translateWithMlKit(String input, String fromLng, String toLng, Utilities.Callback2<String, Boolean> done) {
        final String source = TranslateLanguage.fromLanguageTag(fromLng == null || fromLng.isEmpty() ? "en" : fromLng);
        final String target = TranslateLanguage.fromLanguageTag(toLng == null || toLng.isEmpty() ? "en" : toLng);
        if (target == null || source == null) {
            AndroidUtilities.runOnUIThread(() -> done.run(null, true));
            return;
        }
        if (source.equals(target)) {
            AndroidUtilities.runOnUIThread(() -> done.run(input, false));
            return;
        }
        try {
            final Translator translator = getRazTranslator(source, target);
            translator.downloadModelIfNeeded()
                    .addOnSuccessListener(unused -> translator.translate(input)
                            .addOnSuccessListener(result -> {
                                final String translated = "fa".equals(target)
                                        ? razCasualizePersian(result)
                                        : result;
                                if (translated == null || translated.trim().isEmpty()) {
                                    AndroidUtilities.runOnUIThread(() -> done.run(null, true));
                                } else {
                                    AndroidUtilities.runOnUIThread(() -> done.run(translated, false));
                                }
                            })
                            .addOnFailureListener(error -> AndroidUtilities.runOnUIThread(() -> done.run(null, true))))
                    .addOnFailureListener(error -> AndroidUtilities.runOnUIThread(() -> done.run(null, true)));
        } catch (Exception e) {
            org.telegram.messenger.FileLog.e("RAZ ML Kit translation failed to start", e);
            AndroidUtilities.runOnUIThread(() -> done.run(null, true));
        }
    }

    """
    translate_alert2, local_translate_count = local_translate_pattern.subn(
        lambda match: new_local_translate_method,
        translate_alert2,
        count=1,
    )
    if local_translate_count != 1 and "private static void translateWithMlKit(" not in translate_alert2:
        raise RuntimeError("Could not replace TranslateAlert2's translation fallback")
    translate_alert2_path.write_text(translate_alert2, encoding="utf-8")

    # Enable Telegram's native per-message Translate action on fresh installs.
    # This is message translation (TranslateAlert2 / messages.translateText), not a free-text input box.
    # Preserve an explicit user choice if they have already switched the setting off.
    translate_controller_path = upstream / "TMessagesProj/src/main/java/org/telegram/messenger/TranslateController.java"
    translate_controller = translate_controller_path.read_text(encoding="utf-8")
    old_context_translate_default = 'contextTranslateEnabled = messagesController.getMainSettings().getBoolean("translate_button", MessagesController.getGlobalMainSettings().getBoolean("translate_button", false));'
    new_context_translate_default = 'contextTranslateEnabled = messagesController.getMainSettings().getBoolean("translate_button", MessagesController.getGlobalMainSettings().getBoolean("translate_button", true));'
    if old_context_translate_default in translate_controller:
        translate_controller = translate_controller.replace(old_context_translate_default, new_context_translate_default, 1)
    elif new_context_translate_default not in translate_controller:
        raise RuntimeError("Could not enable Telegram's native per-message Translate action")

    # Expose per-message translation even when Telegram's remote feature flag disables its native service.
    old_context_gate = """    public boolean isContextTranslateEnabled() {
        if (!getMessagesController().isTranslationsManualEnabled()) {
            return false;
        }
        if (contextTranslateEnabled == null) {"""
    new_context_gate = """    public boolean isContextTranslateEnabled() {
        if (contextTranslateEnabled == null) {"""
    if old_context_gate in translate_controller:
        translate_controller = translate_controller.replace(old_context_gate, new_context_gate, 1)
    elif new_context_gate not in translate_controller:
        raise RuntimeError("Could not remove the manual-translation feature gate")

    # RAZ chat translation is available without Telegram Premium. The native top bar still
    # respects the user's on/off preference, but not Telegram's server-side Premium gate.
    old_feature_available = """    public boolean isFeatureAvailable() {
        return isChatTranslateEnabled() && UserConfig.getInstance(currentAccount).isPremium();
    }"""
    new_feature_available = """    public boolean isFeatureAvailable() {
        return isChatTranslateEnabled();
    }"""
    if old_feature_available in translate_controller:
        translate_controller = translate_controller.replace(old_feature_available, new_feature_available, 1)
    elif new_feature_available not in translate_controller:
        raise RuntimeError("Could not remove the Premium gate from isFeatureAvailable()")

    old_chat_translate_gate = """    public boolean isChatTranslateEnabled() {
        if (!getMessagesController().isTranslationsAutoEnabled()) {
            return false;
        }
        if (chatTranslateEnabled == null) {"""
    new_chat_translate_gate = """    public boolean isChatTranslateEnabled() {
        if (chatTranslateEnabled == null) {"""
    if old_chat_translate_gate in translate_controller:
        translate_controller = translate_controller.replace(old_chat_translate_gate, new_chat_translate_gate, 1)
    elif new_chat_translate_gate not in translate_controller:
        raise RuntimeError("Could not remove the server feature gate from isChatTranslateEnabled()")

    new_dialog_feature_available = """    public boolean isFeatureAvailable(long dialogId) {
        return isChatTranslateEnabled();
    }"""
    feature_gate_pattern = r"(?ms)^    public boolean isFeatureAvailable\(long dialogId\) \{\n.*?^    \}"
    translate_controller, feature_gate_count = re.subn(
        feature_gate_pattern,
        lambda match: new_dialog_feature_available,
        translate_controller,
        count=1,
    )
    if feature_gate_count != 1 and new_dialog_feature_available not in translate_controller:
        raise RuntimeError("Could not remove the Premium gate from dialog translation")

    # Telegram already includes an online Google Translate fallback. Route full-chat message
    # translations through that existing path instead of messages.translateText, which can
    # require Telegram Premium. This sends message text to Google's translation endpoint.
    old_translation_mode = "final String method = getMessagesController().translationsAutoEnabled;"
    new_translation_mode = 'final String method = "alternative"; // RAZ: use online translation without Telegram Premium'
    if old_translation_mode in translate_controller:
        translate_controller = translate_controller.replace(old_translation_mode, new_translation_mode, 1)
    elif new_translation_mode not in translate_controller:
        raise RuntimeError("Could not route full-chat translation through the online fallback")

    translate_controller_path.write_text(translate_controller, encoding="utf-8")

    # Always show the native translation bar in a conversation unless the user explicitly hid it.
    chat_activity_path = upstream / "TMessagesProj/src/main/java/org/telegram/ui/ChatActivity.java"
    chat_activity = chat_activity_path.read_text(encoding="utf-8")
    old_show_translate = """boolean showTranslate = (
            getUserConfig().isPremium() || currentChat != null && currentChat.autotranslation ?
                getMessagesController().getTranslateController().isDialogTranslatable(getDialogId()) && !getMessagesController().getTranslateController().isTranslateDialogHidden(getDialogId()) :
                !getMessagesController().premiumFeaturesBlocked() && preferences.getInt("dialog_show_translate_count" + did, 5) <= 0
        ) || DEBUG_TOP_PANELS;"""
    new_show_translate = """boolean showTranslate = (
            getDialogId() != 0 &&
            !getMessagesController().getTranslateController().isTranslateDialogHidden(getDialogId())
        ) || DEBUG_TOP_PANELS;"""
    if old_show_translate in chat_activity:
        chat_activity = chat_activity.replace(old_show_translate, new_show_translate, 1)
    elif new_show_translate not in chat_activity:
        raise RuntimeError("Could not locate the official chat translation panel visibility logic")
    chat_activity_path.write_text(chat_activity, encoding="utf-8")

    # Restyle Telegram's existing top-of-chat translation bar as a full-width translucent glass capsule.
    # The bar stays visible even before language detection marks messages as translatable; translation is
    # performed by Telegram's native TranslateController with its online alternativeTranslate fallback.
    translate_button_path = upstream / "TMessagesProj/src/main/java/org/telegram/ui/Components/TranslateButton.java"
    translate_button = translate_button_path.read_text(encoding="utf-8")
    old_update_colors = """    public void updateColors() {
        textView.setTextColor(Theme.getColor(Theme.key_chat_addContact, resourcesProvider));
        textView.setBackground(Theme.createInsetRoundRectDrawable(Theme.getColor(Theme.key_chat_addContact, resourcesProvider) & 0x19ffffff, dp(15), dp(3)));
        menuView.setBackground(Theme.createCircleSelectorDrawable(Theme.getColor(Theme.key_listSelector, resourcesProvider), 0, 0));
        menuView.setColorFilter(new PorterDuffColorFilter(Theme.getColor(Theme.key_chat_topPanelClose, resourcesProvider), PorterDuff.Mode.MULTIPLY));
        translateDrawable.setColorFilter(new PorterDuffColorFilter(Theme.getColor(Theme.key_chat_addContact, resourcesProvider), PorterDuff.Mode.MULTIPLY));
    }"""
    new_update_colors = """    public void updateColors() {
        int razAccent = Theme.getColor(Theme.key_chat_addContact, resourcesProvider);
        textView.setTextColor(razAccent);
        setBackground(new org.telegram.ui.Components.RazGlassDrawable(dp(19), dp(1), razAccent));
        setElevation(dp(2));
        setClipToOutline(true);
        textView.setBackgroundColor(android.graphics.Color.TRANSPARENT);
        menuView.setBackground(Theme.createCircleSelectorDrawable(Theme.getColor(Theme.key_listSelector, resourcesProvider), 0, 0));
        menuView.setColorFilter(new PorterDuffColorFilter(razAccent, PorterDuff.Mode.MULTIPLY));
        translateDrawable.setColorFilter(new PorterDuffColorFilter(razAccent, PorterDuff.Mode.MULTIPLY));
    }"""
    if old_update_colors in translate_button:
        translate_button = translate_button.replace(old_update_colors, new_update_colors, 1)
    elif new_update_colors not in translate_button:
        raise RuntimeError("Could not locate Telegram TranslateButton color styling")
    # Keep the translation settings menu accessible without Premium.
    old_menu_click = """        menuView.setOnClickListener(e -> {
            final TLRPC.Chat chat = MessagesController.getInstance(currentAccount).getChat(-dialogId);
            if (UserConfig.getInstance(currentAccount).isPremium() || chat != null && chat.autotranslation) {
                onMenuClick();
            } else {
                onCloseClick();
            }
        });"""
    new_menu_click = "        menuView.setOnClickListener(e -> onMenuClick());"
    if old_menu_click in translate_button:
        translate_button = translate_button.replace(old_menu_click, new_menu_click, 1)
    elif new_menu_click not in translate_button:
        raise RuntimeError("Could not remove the Premium gate from TranslateButton menu")
    old_premium_menu_icon = "menuView.setImageResource(UserConfig.getInstance(currentAccount).isPremium() || chat != null && chat.autotranslation ? R.drawable.msg_mini_customize : R.drawable.msg_close);"
    new_premium_menu_icon = "menuView.setImageResource(R.drawable.msg_mini_customize);"
    if old_premium_menu_icon in translate_button:
        translate_button = translate_button.replace(old_premium_menu_icon, new_premium_menu_icon, 1)
    elif new_premium_menu_icon not in translate_button:
        raise RuntimeError("Could not remove Premium-dependent icon from translation menu")
    translate_button_path.write_text(translate_button, encoding="utf-8")

    # Remove the Premium upsell from the full-chat translation toggle.
    translate_alert_path = upstream / "TMessagesProj/src/main/java/org/telegram/ui/Components/TranslateAlert3.java"
    translate_alert = translate_alert_path.read_text(encoding="utf-8")
    old_alert_premium_gate = """            } else if (item.id == 2) {
                if (!UserConfig.getInstance(currentAccount).isPremium()) {
                    final BaseFragment fragment = LaunchActivity.getSafeLastFragment();
                    if (fragment == null) return;
                    new PremiumFeatureBottomSheet(getContext(), PremiumPreviewFragment.PREMIUM_FEATURE_TRANSLATIONS, true, resourcesProvider)
                        .show();
                    return;
                }
                MessagesController.getInstance(currentAccount).getTranslateController().toggleTranslatingDialog(dialogId);
                dismiss();
            }"""
    new_alert_premium_gate = """            } else if (item.id == 2) {
                MessagesController.getInstance(currentAccount).getTranslateController().toggleTranslatingDialog(dialogId);
                dismiss();
            }"""
    if old_alert_premium_gate in translate_alert:
        translate_alert = translate_alert.replace(old_alert_premium_gate, new_alert_premium_gate, 1)
    elif new_alert_premium_gate not in translate_alert:
        raise RuntimeError("Could not remove the Premium gate from full-chat translation dialog")
    translate_alert_path.write_text(translate_alert, encoding="utf-8")

    # Route TranslateAlert3's ordinary text/message translation away from Telegram's Premium API too.
    # This sheet has its own requestTranslate() implementation, separate from TranslateAlert2 above.
    ordinary_translate_pattern = re.compile(
        r"(?ms)^        \} else \{\n\n            final TLRPC\.TL_messages_translateText req = new TLRPC\.TL_messages_translateText\(\);.*?^        \}\n\n        adapter\.update\(true\);"
    )
    new_ordinary_translate = """        } else {
            // RAZ: use the same online Google fallback as TranslateAlert2, without the Premium-only API.
            TranslateAlert2.alternativeTranslate(fromText.text == null ? "" : fromText.text, null, to_lang, (result, rateLimit) -> {
                translated = result != null ? result : LocaleController.getString(rateLimit ? R.string.TranslationFailedAlert1 : R.string.TranslationFailedAlert2);
                translatedLoading = false;
                if (onUseListener != null) {
                    button.setLoading(false);
                }
                adapter.update(true);
            });
        }

        adapter.update(true);"""
    translate_alert, ordinary_translate_count = ordinary_translate_pattern.subn(
        lambda match: new_ordinary_translate,
        translate_alert,
        count=1,
    )
    if ordinary_translate_count != 1 and "RAZ: use the same online Google fallback as TranslateAlert2" not in translate_alert:
        raise RuntimeError("Could not route TranslateAlert3 text translation away from the Premium API")
    translate_alert_path.write_text(translate_alert, encoding="utf-8")

    # Remove the remaining Premium upsell when enabling full-chat translation from Language settings.
    language_select_path = upstream / "TMessagesProj/src/main/java/org/telegram/ui/LanguageSelectActivity.java"
    language_select = language_select_path.read_text(encoding="utf-8")
    # Keep the chat-translation option visible even when Telegram's server hides Premium rows.
    old_settings_row_gate = "if (getMessagesController().isTranslationsAutoEnabled() && !getMessagesController().premiumFeaturesBlocked()) {"
    new_settings_row_gate = "if (getMessagesController().isTranslationsManualEnabled() || getMessagesController().isTranslationsAutoEnabled()) {"
    row_gate_count = language_select.count(old_settings_row_gate)
    if row_gate_count:
        language_select = language_select.replace(old_settings_row_gate, new_settings_row_gate)
    elif new_settings_row_gate not in language_select:
        raise RuntimeError("Could not expose translation settings without Telegram Premium")

    old_settings_premium_gate = """                        boolean value = !getChatValue();
                        if (value && !getUserConfig().isPremium()) {
                            showDialog(new PremiumFeatureBottomSheet(LanguageSelectActivity.this, PremiumPreviewFragment.PREMIUM_FEATURE_TRANSLATIONS, false));
                            return;
                        }
                        getMessagesController().getTranslateController().setChatTranslateEnabled(value);"""
    new_settings_premium_gate = """                        boolean value = !getChatValue();
                        getMessagesController().getTranslateController().setChatTranslateEnabled(value);"""
    if old_settings_premium_gate in language_select:
        language_select = language_select.replace(old_settings_premium_gate, new_settings_premium_gate, 1)
    elif new_settings_premium_gate not in language_select:
        raise RuntimeError("Could not remove the remaining Premium gate from translation settings")

    # Do not visually mark full-chat translation as Premium-locked in RAZ.
    old_locked_translate_icon = "cell.setCheckBoxIcon(!getUserConfig().isPremium() ? R.drawable.permission_locked : 0);"
    new_locked_translate_icon = "cell.setCheckBoxIcon(0);"
    if old_locked_translate_icon in language_select:
        language_select = language_select.replace(old_locked_translate_icon, new_locked_translate_icon, 1)
    elif new_locked_translate_icon not in language_select:
        raise RuntimeError("Could not remove the Premium lock icon from translation settings")
    language_select_path.write_text(language_select, encoding="utf-8")

    # Fail the build rather than silently leaving any of the known Premium gates in the patched source.
    translation_sanity = {
        "TranslateAlert3 Premium upsell": (translate_alert, "new PremiumFeatureBottomSheet(getContext(), PremiumPreviewFragment.PREMIUM_FEATURE_TRANSLATIONS"),
        "LanguageSelect Premium upsell": (language_select, "showDialog(new PremiumFeatureBottomSheet(LanguageSelectActivity.this, PremiumPreviewFragment.PREMIUM_FEATURE_TRANSLATIONS"),
        "LanguageSelect lock icon": (language_select, "cell.setCheckBoxIcon(!getUserConfig().isPremium() ? R.drawable.permission_locked : 0);"),
        "TranslateButton Premium menu gate": (translate_button, "if (UserConfig.getInstance(currentAccount).isPremium() || chat != null && chat.autotranslation) {"),
        "TranslateController server manual flag": (translate_controller, "if (!getMessagesController().isTranslationsManualEnabled()) {"),
    }
    remaining = [label for label, (source, needle) in translation_sanity.items() if needle in source]
    if remaining:
        raise RuntimeError("Translation Premium gates remain after RAZ patches: " + ", ".join(remaining))

    # Refine the conversation identity header toward Telegram iOS: a distinct, compact
    # profile image followed by a clear title/status stack. Keep native click targets intact.
    chat_avatar_path = upstream / "TMessagesProj/src/main/java/org/telegram/ui/Components/ChatAvatarContainer.java"
    chat_avatar = chat_avatar_path.read_text(encoding="utf-8")
    header_patches = (
        ("private int avatarSizeInDp = 42;", "private int avatarSizeInDp = 38;", "chat header avatar size"),
        ("private int leftPadding = dp(8);", "private int leftPadding = dp(6);", "chat header leading inset"),
        ("avatarImageView.setRoundRadius(dp(21));", "avatarImageView.setRoundRadius(dp(18));", "chat header avatar radius"),
        ("titleTextView.setTextSize(18);", "titleTextView.setTextSize(17);", "chat header title size"),
        ("titleTextView.setPadding(0, dp(6), 0, dp(12));", "titleTextView.setPadding(0, dp(3), 0, dp(8));", "chat header title spacing"),
        ("animatedSubtitleTextView.setTextSize(dp(14));", "animatedSubtitleTextView.setTextSize(dp(13));", "animated chat status size"),
        ("subtitleTextView.setTextSize(14);", "subtitleTextView.setTextSize(13);", "chat status size"),
        ("dp(glassMode ? 49.66f : 55)", "dp(glassMode ? 45.5f : 51)", "chat header avatar-to-title spacing"),
        ("dp(glassMode ? 23.66f : 24)", "dp(glassMode ? 22.5f : 23)", "chat header status baseline"),
    )
    for old_value, new_value, label in header_patches:
        if old_value in chat_avatar:
            chat_avatar = chat_avatar.replace(old_value, new_value, 1)
        elif new_value not in chat_avatar:
            raise RuntimeError("Could not tune " + label)
    chat_avatar_path.write_text(chat_avatar, encoding="utf-8")

    # Build a composite typeface on Android 10+ so Latin uses Inter and Arabic-script text
    # (including Persian) prefers Noto Sans Arabic; older Android releases fall back safely.
    utilities_path = upstream / "TMessagesProj/src/main/java/org/telegram/messenger/AndroidUtilities.java"
    utilities = utilities_path.read_text(encoding="utf-8")
    if "import android.graphics.fonts.Font;" not in utilities:
        utilities = utilities.replace(
            "import android.graphics.Typeface;\n",
            "import android.graphics.Typeface;\nimport android.graphics.fonts.Font;\nimport android.graphics.fonts.FontFamily;\n",
            1,
        )
    if "private static Typeface razTypeface;" not in utilities:
        utilities = utilities.replace(
            "public static Typeface mediumTypeface;\n",
            "public static Typeface mediumTypeface;\n    private static Typeface razTypeface;\n",
            1,
        )
    helper = r'''
    public static Typeface getRazTypeface() {
        if (razTypeface != null) {
            return razTypeface;
        }
        synchronized (AndroidUtilities.class) {
            if (razTypeface == null) {
                try {
                    if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                        Font latinFont = new Font.Builder(ApplicationLoader.applicationContext.getResources(), R.font.raz_inter)
                                .setWeight(400)
                                .build();
                        Font arabicFont = new Font.Builder(ApplicationLoader.applicationContext.getResources(), R.font.raz_noto_arabic)
                                .setWeight(400)
                                .build();
                        FontFamily latinFamily = new FontFamily.Builder(latinFont).build();
                        FontFamily arabicFamily = new FontFamily.Builder(arabicFont).build();
                        razTypeface = new Typeface.CustomFallbackBuilder(latinFamily)
                                .addCustomFallback(arabicFamily)
                                .setSystemFallback("sans-serif")
                                .build();
                    } else {
                        razTypeface = Typeface.create("sans-serif", Typeface.NORMAL);
                    }
                } catch (Throwable error) {
                    FileLog.e(error);
                    razTypeface = Typeface.create("sans-serif", Typeface.NORMAL);
                }
            }
        }
        return razTypeface;
    }

'''
    if "public static Typeface getRazTypeface()" not in utilities:
        utilities, count = re.subn(
            r'(?m)^    public static Typeface bold\(\) \{',
            helper + '    public static Typeface bold() {',
            utilities,
            count=1,
        )
        if count != 1:
            raise RuntimeError("Could not add RAZ composite typeface helper")

    old_bold = r'''    public static Typeface bold() {
        if (mediumTypeface == null) {
            if (SharedConfig.useSystemBoldFont && Build.VERSION.SDK_INT >= Build.VERSION_CODES.P) {
                mediumTypeface = Typeface.create(null, 500, false);
            } else {
                mediumTypeface = getTypeface(TYPEFACE_ROBOTO_MEDIUM);
            }
        }
        return mediumTypeface;
    }'''
    new_bold = r'''    public static Typeface bold() {
        if (mediumTypeface == null) {
            if (SharedConfig.useSystemBoldFont && Build.VERSION.SDK_INT >= Build.VERSION_CODES.P) {
                mediumTypeface = Typeface.create(getRazTypeface(), 500, false);
            } else {
                mediumTypeface = Typeface.create(getRazTypeface(), Typeface.BOLD);
            }
        }
        return mediumTypeface;
    }'''
    if old_bold in utilities:
        utilities = utilities.replace(old_bold, new_bold, 1)
    elif new_bold not in utilities:
        raise RuntimeError("Could not switch canvas bold text to the RAZ font family")

    get_typeface_anchor = "public static Typeface getTypeface(String assetPath) {\n        synchronized (typefaceCache) {"
    get_typeface_replacement = """public static Typeface getTypeface(String assetPath) {
        synchronized (typefaceCache) {
            if (assetPath != null && assetPath.startsWith("fonts/")) {
                if (!typefaceCache.containsKey(assetPath)) {
                    int razStyle = Typeface.NORMAL;
                    String lowerPath = assetPath.toLowerCase(java.util.Locale.ROOT);
                    if (lowerPath.contains("medium") || lowerPath.contains("bold") || lowerPath.contains("extrabold")) {
                        razStyle = Typeface.BOLD;
                    }
                    if (lowerPath.contains("italic")) {
                        razStyle = razStyle == Typeface.BOLD ? Typeface.BOLD_ITALIC : Typeface.ITALIC;
                    }
                    typefaceCache.put(assetPath, Typeface.create(getRazTypeface(), razStyle));
                }
                return typefaceCache.get(assetPath);
            }"""
    if get_typeface_anchor in utilities:
        utilities = utilities.replace(get_typeface_anchor, get_typeface_replacement, 1)
    elif get_typeface_replacement not in utilities:
        raise RuntimeError("Could not redirect Telegram's shared medium typeface to RAZ fonts")
    utilities_path.write_text(utilities, encoding="utf-8")

    # Use the RAZ font for every canvas/TextView piece of the app: replace hard-coded system
    # typefaces and apply the composite RAZ typeface to Theme's text paints.
    font_root = upstream / "TMessagesProj/src/main/java/org/telegram"
    for java_file in list((font_root / "ui").rglob("*.java")) + list((font_root / "messenger").rglob("*.java")):
        if java_file.name == "AndroidUtilities.java":
            continue
        font_source = java_file.read_text(encoding="utf-8")
        font_patched = font_source
        font_patched = font_patched.replace(
            "Typeface.DEFAULT_BOLD",
            "android.graphics.Typeface.create(org.telegram.messenger.AndroidUtilities.getRazTypeface(), android.graphics.Typeface.BOLD)",
        )
        font_patched = font_patched.replace(
            "Typeface.SANS_SERIF",
            "org.telegram.messenger.AndroidUtilities.getRazTypeface()",
        )
        font_patched = re.sub(
            r"\bTypeface\.DEFAULT\b",
            "org.telegram.messenger.AndroidUtilities.getRazTypeface()",
            font_patched,
        )
        font_patched = re.sub(
            r'Typeface\.create\(\s*"sans-serif[^"]*"\s*,',
            "android.graphics.Typeface.create(org.telegram.messenger.AndroidUtilities.getRazTypeface(),",
            font_patched,
        )
        if font_patched != font_source:
            java_file.write_text(font_patched, encoding="utf-8")

    theme_java = theme_java_path.read_text(encoding="utf-8")
    raz_typeface_helper = '''
    private static void razApplyPaintTypeface(Object value) {
        if (value == null) {
            return;
        }
        if (value instanceof android.graphics.Paint) {
            android.graphics.Paint paint = (android.graphics.Paint) value;
            android.graphics.Typeface current = paint.getTypeface();
            if (current == null || current.equals(android.graphics.Typeface.DEFAULT)
                    || current.equals(android.graphics.Typeface.DEFAULT_BOLD)
                    || current.equals(android.graphics.Typeface.SANS_SERIF)) {
                paint.setTypeface(org.telegram.messenger.AndroidUtilities.getRazTypeface());
            }
        } else if (value instanceof Object[]) {
            Object[] array = (Object[]) value;
            for (int i = 0; i < array.length; i++) {
                razApplyPaintTypeface(array[i]);
            }
        }
    }

    public static void razApplyGlobalTypeface() {
        try {
            java.lang.reflect.Field[] fields = Theme.class.getDeclaredFields();
            for (int i = 0; i < fields.length; i++) {
                java.lang.reflect.Field field = fields[i];
                if (!java.lang.reflect.Modifier.isStatic(field.getModifiers())) {
                    continue;
                }
                field.setAccessible(true);
                razApplyPaintTypeface(field.get(null));
            }
        } catch (Throwable ignored) {
        }
    }

'''
    if "public static void razApplyGlobalTypeface()" not in theme_java:
        theme_java = theme_java.replace(
            "    public static void createCommonMessageResources() {",
            raz_typeface_helper + "    public static void createCommonMessageResources() {",
            1,
        )
        theme_java = theme_java.replace(
            "    public static void applyChatTheme(boolean fontsOnly, boolean bg) {",
            "    public static void applyChatTheme(boolean fontsOnly, boolean bg) {\n        razApplyGlobalTypeface();",
            1,
        )
        theme_java = theme_java.replace(
            "        createCommonDialogResources(context);\n",
            "        createCommonDialogResources(context);\n        razApplyGlobalTypeface();\n",
            1,
        )
    theme_java_path.write_text(theme_java, encoding="utf-8")

    # ------------------------------------------------------------------
    # RAZ built-in features ported from TeleVip Next
    # ------------------------------------------------------------------
    messenger_dir = upstream / "TMessagesProj/src/main/java/org/telegram/messenger"
    ui_dir = upstream / "TMessagesProj/src/main/java/org/telegram/ui"

    (ui_dir / "Components/RazGlassDrawable.java").write_text(r'''package org.telegram.ui.Components;

import android.graphics.Canvas;
import android.graphics.Color;
import android.graphics.ColorFilter;
import android.graphics.LinearGradient;
import android.graphics.Outline;
import android.graphics.Paint;
import android.graphics.PixelFormat;
import android.graphics.RectF;
import android.graphics.Shader;
import android.graphics.drawable.Drawable;

import org.telegram.ui.ActionBar.Theme;

/** A theme-aware glass surface used by RAZ controls in both light and dark mode. */
public class RazGlassDrawable extends Drawable {
    private final Paint fillPaint = new Paint(Paint.ANTI_ALIAS_FLAG);
    private final Paint strokePaint = new Paint(Paint.ANTI_ALIAS_FLAG);
    private final Paint glossPaint = new Paint(Paint.ANTI_ALIAS_FLAG);
    private final RectF rect = new RectF();
    private final float radius;
    private final float stroke;
    private final int accent;
    private final boolean rimOnly;
    private float inset;
    private int alpha = 255;

    public RazGlassDrawable(float radius) {
        this(radius, 2f, 0, false, 0f);
    }

    public RazGlassDrawable(float radius, float stroke) {
        this(radius, stroke, 0, false, 0f);
    }

    public RazGlassDrawable(float radius, float stroke, int accent) {
        this(radius, stroke, accent, false, 0f);
    }

    public RazGlassDrawable(float radius, float stroke, int accent, boolean rimOnly, float inset) {
        this.radius = radius;
        this.stroke = stroke;
        this.accent = accent;
        this.rimOnly = rimOnly;
        this.inset = inset;
        strokePaint.setStyle(Paint.Style.STROKE);
        strokePaint.setStrokeWidth(stroke);
        glossPaint.setStyle(Paint.Style.STROKE);
        glossPaint.setStrokeWidth(Math.max(1f, stroke * 0.9f));
    }

    public static RazGlassDrawable dockRim(float radius, float inset) {
        return new RazGlassDrawable(radius, 2.2f, 0, true, inset);
    }

    private int withAlpha(int color) {
        int a = Math.round(Color.alpha(color) * (alpha / 255f));
        return Color.argb(a, Color.red(color), Color.green(color), Color.blue(color));
    }

    @Override
    public void draw(Canvas canvas) {
        rect.set(getBounds());
        rect.inset(inset, inset);
        if (rect.width() <= 0 || rect.height() <= 0) {
            return;
        }
        final float r = Math.min(radius, Math.min(rect.width(), rect.height()) / 2f);
        final boolean dark = Theme.isCurrentThemeDark();
        int top;
        int bottom;
        int border;
        int gloss;
        if (accent != 0) {
            int ar = Color.red(accent);
            int ag = Color.green(accent);
            int ab = Color.blue(accent);
            if (dark) {
                top = Color.argb(238, Math.min(255, ar + 85), Math.min(255, ag + 95), Math.min(255, ab + 100));
                bottom = Color.argb(242, Math.max(0, ar - 15), Math.max(0, ag - 5), Math.min(255, ab + 10));
                border = Color.argb(170, 255, 255, 255);
            } else {
                top = Color.argb(245, Math.min(255, ar + 110), Math.min(255, ag + 110), Math.min(255, ab + 105));
                bottom = Color.argb(240, ar, ag, ab);
                border = Color.argb(190, 255, 255, 255);
            }
            gloss = Color.argb(120, 255, 255, 255);
        } else if (dark) {
            top = Color.argb(rimOnly ? 26 : 168, 66, 80, 112);
            bottom = Color.argb(rimOnly ? 20 : 208, 20, 25, 38);
            border = Color.argb(rimOnly ? 120 : 100, 186, 212, 255);
            gloss = Color.argb(rimOnly ? 95 : 55, 255, 255, 255);
        } else {
            top = Color.argb(rimOnly ? 42 : 242, 255, 255, 255);
            bottom = Color.argb(rimOnly ? 28 : 212, 235, 242, 255);
            border = Color.argb(rimOnly ? 210 : 160, 255, 255, 255);
            gloss = Color.argb(rimOnly ? 150 : 90, 255, 255, 255);
        }
        fillPaint.setShader(new LinearGradient(rect.left, rect.top, rect.right, rect.bottom, withAlpha(top), withAlpha(bottom), Shader.TileMode.CLAMP));
        canvas.drawRoundRect(rect, r, r, fillPaint);
        fillPaint.setShader(null);
        strokePaint.setColor(withAlpha(border));
        canvas.drawRoundRect(rect, r, r, strokePaint);
        final RectF inner = new RectF(rect);
        inner.inset(stroke, stroke);
        if (inner.width() > 0 && inner.height() > 0) {
            canvas.save();
            canvas.clipRect(inner.left, inner.top, inner.right, inner.top + inner.height() * 0.5f);
            glossPaint.setShader(new LinearGradient(inner.left, inner.top, inner.right, inner.top, new int[] {
                    Color.TRANSPARENT, withAlpha(gloss), Color.TRANSPARENT
            }, null, Shader.TileMode.CLAMP));
            canvas.drawRoundRect(inner, Math.max(0f, r - stroke), Math.max(0f, r - stroke), glossPaint);
            glossPaint.setShader(null);
            canvas.restore();
        }
    }

    @Override
    public void getOutline(Outline outline) {
        rect.set(getBounds());
        rect.inset(inset, inset);
        float r = Math.min(radius, Math.min(rect.width(), rect.height()) / 2f);
        outline.setRoundRect(Math.round(rect.left), Math.round(rect.top), Math.round(rect.right), Math.round(rect.bottom), Math.max(0f, r));
    }

    @Override
    public void setAlpha(int alpha) {
        this.alpha = alpha;
        invalidateSelf();
    }

    @Override
    public int getAlpha() {
        return alpha;
    }

    @Override
    public void setColorFilter(ColorFilter colorFilter) {
        fillPaint.setColorFilter(colorFilter);
        invalidateSelf();
    }

    @Override
    public int getOpacity() {
        return PixelFormat.TRANSLUCENT;
    }
}
''', encoding="utf-8")

    # ------------------------------------------------------------------
    # Phase 3: Telegram iOS main chat list.
    # 60pt avatar, text column at 86pt, rows that follow the text size,
    # iOS pill badges, the 44pt search field and large title metrics.
    # ------------------------------------------------------------------
    R = "org.telegram.ui.Components.RazIos"
    dialog_cell_path = ui_dir / "Cells/DialogCell.java"
    dialog_cell = dialog_cell_path.read_text(encoding="utf-8")
    raz_row_height_helper = (
        "    private int razChatRowHeight(boolean threeLines) {\n"
        "        Paint.FontMetricsInt nameFm = Theme.dialogs_namePaint[1].getFontMetricsInt();\n"
        "        Paint.FontMetricsInt messageFm = Theme.dialogs_messagePaint[1].getFontMetricsInt();\n"
        "        int nameHeight = nameFm.descent - nameFm.ascent;\n"
        "        int messageHeight = messageFm.descent - messageFm.ascent;\n"
        "        int height = dp(" + R + ".CHAT_LIST_ROW_VERTICAL_PADDING_DP) * 2\n"
        "                + nameHeight + dp(" + R + ".CHAT_LIST_ROW_LINE_GAP_DP)\n"
        "                + messageHeight * (threeLines ? 2 : 1);\n"
        "        return Math.max(dp(threeLines ? " + R + ".CHAT_LIST_ROW_THREE_LINES_DP : " + R + ".CHAT_LIST_ROW_DEFAULT_DP), height);\n"
        "    }\n\n"
        "    private int getCollapsedHeight() {"
    )
    if "razChatRowHeight" not in dialog_cell:
        if "    private int getCollapsedHeight() {" not in dialog_cell:
            raise RuntimeError("Could not locate DialogCell.getCollapsedHeight")
        dialog_cell = dialog_cell.replace("    private int getCollapsedHeight() {", raz_row_height_helper, 1)
    dialog_cell_patches = (
        ("public int avatarStart = 11;", "public int avatarStart = " + R + ".CHAT_LIST_AVATAR_START_DP;", 1),
        ("public int messagePaddingStart = 72;", "public int messagePaddingStart = " + R + ".CHAT_LIST_TEXT_START_DP;", 1),
        ("private static final float BADGE_SIZE = 20.666f;", "private static final float BADGE_SIZE = " + R + ".CHAT_LIST_BADGE_SIZE_DP;", 1),
        ("private static final float BADGE_TEXT_PADDING = 6.333f;", "private static final float BADGE_TEXT_PADDING = " + R + ".CHAT_LIST_BADGE_TEXT_PADDING_DP;", 1),
        ("private static final float BADGE_MARGIN = 15.666f;", "private static final float BADGE_MARGIN = " + R + ".CHAT_LIST_BADGE_MARGIN_DP;", 1),
        ("avatarImage.setRoundRadius(dp(28));", "avatarImage.setRoundRadius(dp(" + R + ".CHAT_LIST_AVATAR_SIZE_DP / 2));", 0),
        ("avatarRadius = dp(28);", "avatarRadius = dp(" + R + ".CHAT_LIST_AVATAR_SIZE_DP / 2);", 1),
        ("int height = dp(useForceThreeLines || SharedConfig.useThreeLinesLayout ? heightThreeLines : heightDefault);", "int height = razChatRowHeight(useForceThreeLines || SharedConfig.useThreeLinesLayout);", 0),
        ("avatarTop = dp(9);\n            messageNameTop = dp(31);", "avatarTop = dp(8);\n            messageNameTop = dp(31);", 1),
        ("avatarLeft = getMeasuredWidth() - dp(56 + avatarStart);", "avatarLeft = getMeasuredWidth() - dp(" + R + ".CHAT_LIST_AVATAR_SIZE_DP + avatarStart);", 1),
        ("avatarLeft = getMeasuredWidth() - dp(52 + avatarStart);", "avatarLeft = getMeasuredWidth() - dp(" + R + ".CHAT_LIST_AVATAR_SIZE_DP + avatarStart);", 1),
        ("thumbLeft = avatarLeft + dp(56 + 13);", "thumbLeft = avatarLeft + dp(" + R + ".CHAT_LIST_AVATAR_SIZE_DP + 13);", 1),
        ("thumbLeft = avatarLeft + dp(56 + 11);", "thumbLeft = avatarLeft + dp(" + R + ".CHAT_LIST_AVATAR_SIZE_DP + 11);", 1),
        ("storyParams.originalAvatarRect.set(avatarLeft, avatarTop, avatarLeft + dp(56), avatarTop + dp(56));", "storyParams.originalAvatarRect.set(avatarLeft, avatarTop, avatarLeft + dp(" + R + ".CHAT_LIST_AVATAR_SIZE_DP), avatarTop + dp(" + R + ".CHAT_LIST_AVATAR_SIZE_DP));", 1),
        ("storyParams.originalAvatarRect.set(avatarLeft, avatarTop, avatarLeft + dp(52), avatarTop + dp(52));", "storyParams.originalAvatarRect.set(avatarLeft, avatarTop, avatarLeft + dp(" + R + ".CHAT_LIST_AVATAR_SIZE_DP), avatarTop + dp(" + R + ".CHAT_LIST_AVATAR_SIZE_DP));", 1),
        ("avatarTop + dp(31) + (twoLinesForName", "avatarTop + dp(35) + (twoLinesForName", 1),
        ("avatarTop + dp(30) + (twoLinesForName", "avatarTop + dp(34) + (twoLinesForName", 1),
        ("timeLeft = getMeasuredWidth() - dp(15) - timeWidth;", "timeLeft = getMeasuredWidth() - dp(" + R + ".CHAT_LIST_TEXT_END_DP) - timeWidth;", 1),
        ("timeLeft = dp(15);", "timeLeft = dp(" + R + ".CHAT_LIST_TEXT_END_DP);", 1),
        ("pinLeft = getMeasuredWidth() - Theme.dialogs_pinnedDrawable.getIntrinsicWidth() - dp(14);", "pinLeft = getMeasuredWidth() - Theme.dialogs_pinnedDrawable.getIntrinsicWidth() - dp(" + R + ".CHAT_LIST_TEXT_END_DP);", 1),
        ("pinLeft = dp(14);", "pinLeft = dp(" + R + ".CHAT_LIST_TEXT_END_DP);", 1),
    )
    for old_value, new_value, limit in dialog_cell_patches:
        if old_value in dialog_cell:
            dialog_cell = dialog_cell.replace(old_value, new_value) if limit == 0 else dialog_cell.replace(old_value, new_value, limit)
        elif new_value not in dialog_cell:
            raise RuntimeError("Could not apply iOS chat-list geometry: " + old_value[:70])
    dialog_cell_path.write_text(dialog_cell, encoding="utf-8")

    # 44pt iOS search field and tab labels on the main chat list.
    dialogs_path = ui_dir / "DialogsActivity.java"
    dialogs_source = dialogs_path.read_text(encoding="utf-8")
    old_search_height = "public static final int SEARCH_FIELD_HEIGHT = 48;"
    new_search_height = "public static final int SEARCH_FIELD_HEIGHT = " + R + ".SEARCH_FIELD_HEIGHT_DP;"
    if old_search_height in dialogs_source:
        dialogs_source = dialogs_source.replace(old_search_height, new_search_height, 1)
    elif new_search_height not in dialogs_source:
        raise RuntimeError("Could not set the iOS search field height on the chat list")
    dialogs_path.write_text(dialogs_source, encoding="utf-8")

    raz_ios_patch(ui_dir / "Components/FragmentSearchField.java", (
        ("editText.setTextSize(TypedValue.COMPLEX_UNIT_DIP, 15);", "editText.setTextSize(TypedValue.COMPLEX_UNIT_DIP, " + R + ".SEARCH_TEXT_SIZE_SP);"),
    ), "chat-list search field text")
    raz_ios_patch(ui_dir / "Components/FilterTabsView.java", (
        ("textPaint.setTextSize(dpf2(15f));", "textPaint.setTextSize(dpf2(" + R + ".CHAT_LIST_TAB_SIZE_SP));"),
    ), "chat-list folder tab label")

    # ------------------------------------------------------------------
    # Phase 4: Telegram iOS conversation screen and its components.
    # 34pt bubble-free message avatar, 15pt compact media corners with 7pt
    # grouped corners, 8pt reply thumbnails, a 40dp compose capsule with a
    # 40x34 send capsule inset 3dp and rounder service/date capsules.
    # ------------------------------------------------------------------
    raz_ios_patch(ui_dir / "Cells/ChatMessageCell.java", (
        ("avatarImage.setRoundRadius(dp(21));", "avatarImage.setRoundRadius(dp(" + R + ".CHAT_AVATAR_SIZE_DP / 2));"),
        ("replyImageReceiver.setRoundRadius(dp(4));", "replyImageReceiver.setRoundRadius(dp(" + R + ".BUBBLE_REPLY_RADIUS_DP));", 0),
        ("photoImage.setRoundRadius(dp(22));", "photoImage.setRoundRadius(" + R + ".compactBubbleRadius(SharedConfig.bubbleRadius));"),
        (
            "                if (SharedConfig.bubbleRadius > 2) {\n"
            "                    rad = dp(SharedConfig.bubbleRadius - 2);\n"
            "                } else {\n"
            "                    rad = dp(SharedConfig.bubbleRadius);\n"
            "                }\n"
            "                int nearRad = Math.min(dp(3), rad);",
            "                rad = " + R + ".compactBubbleRadius(SharedConfig.bubbleRadius);\n"
            "                int nearRad = " + R + ".bubbleMergedRadius(SharedConfig.bubbleRadius);",
        ),
        (
            "avatarImage.setImageCoords(dp(currentMessageObject.isRepostPreview ? 15 : 6), avatarImage.getImageY(), dp(currentMessageObject.isRepostPreview ? 36 : 42), dp(currentMessageObject.isRepostPreview ? 36 : 42));",
            "avatarImage.setImageCoords(dp(currentMessageObject.isRepostPreview ? 15 : " + R + ".CHAT_AVATAR_INSET_DP), avatarImage.getImageY(), dp(currentMessageObject.isRepostPreview ? 36 : " + R + ".CHAT_AVATAR_SIZE_DP), dp(currentMessageObject.isRepostPreview ? 36 : " + R + ".CHAT_AVATAR_SIZE_DP));",
        ),
    ), "conversation message bubbles")
    raz_ios_patch(ui_dir / "ChatActivity.java", (
        ("imageReceiver.setImageY(y - dp(44));", "imageReceiver.setImageY(y - dp(" + R + ".CHAT_AVATAR_SIZE_DP + 2));"),
    ), "conversation bubble-free avatar position")
    raz_ios_patch(ui_dir / "Components/ChatActivityEnterView.java", (
        ("    public static final int DEFAULT_HEIGHT = 44;", "    public static final int DEFAULT_HEIGHT = " + R + ".COMPOSE_FIELD_RESERVED_DP;"),
        ("                final int height = Math.max(dp(44), getMeasuredHeight());", "                final int height = Math.max(dp(" + R + ".COMPOSE_FIELD_RESERVED_DP), getMeasuredHeight());"),
        ("        messageEditText.setPadding(0, dp(9), 0, dp(10));", "        messageEditText.setPadding(0, dp(" + R + ".COMPOSE_FIELD_TOP_INSET_DP), 0, dp(" + R + ".COMPOSE_FIELD_BOTTOM_INSET_DP));"),
        ("            messageEditText.setPadding(0, dp(9), padding, dp(10));", "            messageEditText.setPadding(0, dp(" + R + ".COMPOSE_FIELD_TOP_INSET_DP), padding, dp(" + R + ".COMPOSE_FIELD_BOTTOM_INSET_DP));"),
        (
            "        public int getCircleWidth() {\n"
            "            if (circleWidth >= 0)\n"
            "                return circleWidth;\n"
            "            return getMeasuredHeight() - dp(10);\n"
            "        }",
            "        public int getCircleWidth() {\n"
            "            if (circleWidth >= 0)\n"
            "                return circleWidth;\n"
            "            return dp(" + R + ".SEND_BUTTON_WIDTH_DP);\n"
            "        }",
        ),
        (
            "        public int getCircleHeight() {\n"
            "            if (circleHeight >= 0)\n"
            "                return circleHeight;\n"
            "            return getMeasuredHeight() - dp(10);\n"
            "        }",
            "        public int getCircleHeight() {\n"
            "            if (circleHeight >= 0)\n"
            "                return circleHeight;\n"
            "            return dp(" + R + ".SEND_BUTTON_HEIGHT_DP);\n"
            "        }",
        ),
        ("            final float right = getMeasuredWidth() - dp(4) - circlePadX;", "            final float right = getMeasuredWidth() - dp(" + R + ".SEND_BUTTON_INSET_DP) - circlePadX;"),
        ("            final float bottom = getMeasuredHeight() - dp(4) - circlePadY;", "            final float bottom = getMeasuredHeight() - dp(" + R + ".SEND_BUTTON_INSET_DP) - circlePadY;"),
        ("                setPivotX(w - dp(22));\n                setPivotY(h - dp(22));", "                setPivotX(w - dp(" + R + ".SEND_BUTTON_WIDTH_DP / 2 + " + R + ".SEND_BUTTON_INSET_DP));\n                setPivotY(h - dp(" + R + ".SEND_BUTTON_HEIGHT_DP / 2 + " + R + ".SEND_BUTTON_INSET_DP));"),
        (
            "        private void checkBackgroundRect() {\n"
            "            final float margin = dpf2(3);\n"
            "            final float height = dpf2(38);\n"
            "            final float width = lerp(\n"
            "                Math.max(height, dpf2(10 + 10) + priceText.getCurrentWidth()),\n"
            "                height, sameWidthFactor);\n"
            "            backgroundRect.set(\n"
            "                    getMeasuredWidth() - width - margin,\n"
            "                    getMeasuredHeight() - height - margin,\n"
            "                    getMeasuredWidth() - margin,\n"
            "                    getMeasuredHeight() - margin\n"
            "            );\n"
            "        }",
            "        private void checkBackgroundRect() {\n"
            "            final float margin = dpf2(" + R + ".SEND_BUTTON_INSET_DP);\n"
            "            final float height = getCircleHeight();\n"
            "            final float width = lerp(\n"
            "                Math.max(getCircleWidth(), dpf2(10 + 10) + priceText.getCurrentWidth()),\n"
            "                height, sameWidthFactor);\n"
            "            backgroundRect.set(\n"
            "                    getMeasuredWidth() - width - margin,\n"
            "                    getMeasuredHeight() - height - margin,\n"
            "                    getMeasuredWidth() - margin,\n"
            "                    getMeasuredHeight() - margin\n"
            "            );\n"
            "        }",
        ),
        (
            "                canvas.drawRoundRect(backgroundRect, dp(RADIUS), dp(RADIUS), backgroundPaint);",
            "                final float backgroundRadius = Math.min(backgroundRect.width(), backgroundRect.height()) / 2f;\n"
            "                canvas.drawRoundRect(backgroundRect, backgroundRadius, backgroundRadius, backgroundPaint);",
        ),
        (
            "                x = Math.round(backgroundRect.right - backgroundRect.height() / 2f - drawable.getIntrinsicWidth() / 2f);\n"
            "                y = Math.round(backgroundRect.top + backgroundRect.height() / 2f - drawable.getIntrinsicHeight() / 2f);",
            "                x = Math.round(backgroundRect.centerX() - drawable.getIntrinsicWidth() / 2f);\n"
            "                y = Math.round(backgroundRect.centerY() - drawable.getIntrinsicHeight() / 2f);",
        ),
    ), "conversation compose row")
    raz_ios_patch(ui_dir / "Cells/ChatActionCell.java", (
        ("            final int corner = dp(11);", "            final int corner = dp(14);"),
    ), "conversation service and date capsules")

    # ------------------------------------------------------------------
    # Phase 5: Telegram iOS profile, settings, search, menus and sheets.
    # Profile header scale, 17sp list/settings/search rows, 17sp search field,
    # 270pt phone alerts and rounder context menus.
    # ------------------------------------------------------------------
    raz_ios_patch(ui_dir / "ProfileActivity2.java", (
        (
            "final float titleScale = lerp3(dpf2(18), dpf2(22), dpf2(25), top) / dpf2(25);",
            "final float titleScale = lerp3(dpf2(18), dpf2(22), dpf2(" + R + ".PROFILE_NAME_SIZE_SP), top) / dpf2(" + R + ".PROFILE_NAME_SIZE_SP);",
        ),
    ), "profile header title scale")
    raz_ios_patch(ui_dir / "SettingsActivity.java", (
        ("        titleView.setTextSize(TypedValue.COMPLEX_UNIT_DIP, 22);", "        titleView.setTextSize(TypedValue.COMPLEX_UNIT_DIP, (int) " + R + ".PROFILE_NAME_SIZE_SP);"),
        ("        subtitleView.setTextSize(TypedValue.COMPLEX_UNIT_DIP, 13);", "        subtitleView.setTextSize(TypedValue.COMPLEX_UNIT_DIP, (int) " + R + ".PROFILE_STATUS_SIZE_SP);"),
    ), "settings profile header")
    raz_ios_patch(ui_dir / "Cells/TextCell.java", (
        ("        textView.setTextSize(16);", "        textView.setTextSize((int) " + R + ".SETTINGS_ROW_SIZE_SP);"),
        ("        valueTextView.setTextSize(dp(16));", "        valueTextView.setTextSize(dp(" + R + ".SETTINGS_ROW_SIZE_SP));"),
        ("        valueSpoilersTextView.setTextSize(16);", "        valueSpoilersTextView.setTextSize((int) " + R + ".SETTINGS_ROW_SIZE_SP);"),
    ), "settings text cell type")
    raz_ios_patch(ui_dir / "Cells/TextDetailCell.java", (
        ("        textView.setTextSize(TypedValue.COMPLEX_UNIT_DIP, 16);", "        textView.setTextSize(TypedValue.COMPLEX_UNIT_DIP, " + R + ".SETTINGS_ROW_SIZE_SP);"),
    ), "profile detail cell type")
    raz_ios_patch(ui_dir / "Cells/TextSettingsCell.java", (
        ("        textView.setTextSize(TypedValue.COMPLEX_UNIT_DIP, 16);", "        textView.setTextSize(TypedValue.COMPLEX_UNIT_DIP, " + R + ".SETTINGS_ROW_SIZE_SP);"),
        ("        valueTextView.setTextSize(AndroidUtilities.dp(16));", "        valueTextView.setTextSize(AndroidUtilities.dp(" + R + ".SETTINGS_ROW_SIZE_SP));"),
    ), "settings row cell type")
    raz_ios_patch(ui_dir / "Cells/TextDetailSettingsCell.java", (
        ("        textView.setTextSize(TypedValue.COMPLEX_UNIT_DIP, 16);", "        textView.setTextSize(TypedValue.COMPLEX_UNIT_DIP, " + R + ".SETTINGS_ROW_SIZE_SP);"),
    ), "settings detail cell type")
    raz_ios_patch(ui_dir / "Cells/SettingsSearchCell.java", (
        ("        textView.setTextSize(TypedValue.COMPLEX_UNIT_DIP, 16);", "        textView.setTextSize(TypedValue.COMPLEX_UNIT_DIP, " + R + ".SETTINGS_ROW_SIZE_SP);"),
    ), "settings search cell type")
    raz_ios_patch(ui_dir / "Components/SearchField.java", (
        ("        searchEditText.setTextSize(TypedValue.COMPLEX_UNIT_DIP, 16);", "        searchEditText.setTextSize(TypedValue.COMPLEX_UNIT_DIP, " + R + ".SEARCH_TEXT_SIZE_SP);"),
    ), "in-chat search field type")
    raz_ios_patch(ui_dir / "ActionBar/ActionBarMenuItem.java", (
        ("            searchFieldCaption.setTextSize(TypedValue.COMPLEX_UNIT_DIP, 18);", "            searchFieldCaption.setTextSize(TypedValue.COMPLEX_UNIT_DIP, " + R + ".SEARCH_TEXT_SIZE_SP);"),
        ("            searchField.setTextSize(TypedValue.COMPLEX_UNIT_DIP, 18);", "            searchField.setTextSize(TypedValue.COMPLEX_UNIT_DIP, " + R + ".SEARCH_TEXT_SIZE_SP);"),
    ), "action bar search field type")
    raz_ios_patch(ui_dir / "Components/ItemOptions.java", (
        ("                .setRadius(dp(12))", "                .setRadius(dp(" + R + ".MENU_CORNER_RADIUS_DP - 2))"),
        ("                    .makeDrawable(offsetX + ox + layout.getX(), offsetY + oy + layout.getY(), baseDrawable, dp(12))", "                    .makeDrawable(offsetX + ox + layout.getX(), offsetY + oy + layout.getY(), baseDrawable, dp(" + R + ".MENU_CORNER_RADIUS_DP - 2))"),
        ("                            .makeDrawable(offsetX + ox + layout.getX() + child.getX(), offsetY + oy + layout.getY() + child.getY(), baseDrawable, dp(12))", "                            .makeDrawable(offsetX + ox + layout.getX() + child.getX(), offsetY + oy + layout.getY() + child.getY(), baseDrawable, dp(" + R + ".MENU_CORNER_RADIUS_DP - 2))"),
        ("                .setRadius(dp(12));", "                .setRadius(dp(" + R + ".MENU_CORNER_RADIUS_DP - 2));"),
        ("        titleText.setTextSize(TypedValue.COMPLEX_UNIT_DIP, 16);", "        titleText.setTextSize(TypedValue.COMPLEX_UNIT_DIP, " + R + ".MENU_ROW_SIZE_SP);"),
    ), "context menu corners and user row")
    raz_ios_patch(ui_dir / "ActionBar/AlertDialog.java", (
        ("                            maxWidth = dp(356);", "                            maxWidth = dp(" + R + ".ALERT_WIDTH_DP);"),
        ("                maxWidth = dp(356);", "                maxWidth = dp(" + R + ".ALERT_WIDTH_DP);"),
    ), "phone alert width")

    # ------------------------------------------------------------------
    # Phase 6: Telegram iOS motion and dark-mode refinements.
    # Eased, calmer sheet, compose-panel, list and theme transitions, a
    # subtle incoming screen settle, and iOS bubble metadata colors in both
    # light and dark themes (see the palettes above).
    # ------------------------------------------------------------------
    EASE_OUT = "org.telegram.ui.Components.CubicBezierInterpolator.EASE_OUT_QUINT"
    raz_ios_patch(ui_dir / "ActionBar/BottomSheet.java", (
        (
            "                currentAnimation.setInterpolator(CubicBezierInterpolator.DEFAULT);",
            "                currentAnimation.setInterpolator(" + EASE_OUT + ");",
        ),
        (
            "                        animator.setInterpolator(CubicBezierInterpolator.DEFAULT);\n                        animator.setDuration(220);",
            "                        animator.setInterpolator(" + EASE_OUT + ");\n                        animator.setDuration(260);",
        ),
        (
            "        currentSheetAnimation.setDuration(cellType == Builder.CELL_TYPE_CALL ? 330 : 180);\n        currentSheetAnimation.setInterpolator(CubicBezierInterpolator.EASE_OUT);",
            "        currentSheetAnimation.setDuration(cellType == Builder.CELL_TYPE_CALL ? 330 : 230);\n        currentSheetAnimation.setInterpolator(" + EASE_OUT + ");",
        ),
        (
            "                    currentSheetAnimation.setDuration(duration = 250);\n                    currentSheetAnimation.setInterpolator(CubicBezierInterpolator.EASE_OUT);",
            "                    currentSheetAnimation.setDuration(duration = 280);\n                    currentSheetAnimation.setInterpolator(" + EASE_OUT + ");",
        ),
    ), "sheet motion")
    raz_ios_patch(ui_dir / "Components/ChatActivityEnterView.java", (
        (
            "                        runningAnimation2.setDuration(100);",
            "                        runningAnimation2.setDuration(160);\n                        runningAnimation2.setInterpolator(" + EASE_OUT + ");",
            0,
        ),
        (
            "                    runningAnimation2.setDuration(100);",
            "                    runningAnimation2.setDuration(160);\n                    runningAnimation2.setInterpolator(" + EASE_OUT + ");",
            0,
        ),
        (
            "            recordPannelAnimation.setDuration(150);",
            "            recordPannelAnimation.setDuration(220);\n            recordPannelAnimation.setInterpolator(" + EASE_OUT + ");",
        ),
        (
            "            exitAnimation.setDuration(200);",
            "            exitAnimation.setDuration(220);\n            exitAnimation.setInterpolator(" + EASE_OUT + ");",
        ),
        (
            "                attachIconAnimator.setDuration(150);",
            "                attachIconAnimator.setDuration(200);\n                attachIconAnimator.setInterpolator(" + EASE_OUT + ");",
        ),
        (
            "            iconsEndAnimator.setDuration(150);",
            "            iconsEndAnimator.setDuration(200);\n            iconsEndAnimator.setInterpolator(" + EASE_OUT + ");",
        ),
    ), "compose panel motion")
    raz_ios_patch(ui_dir / "ActionBar/ActionBarLayout.java", (
        (
            "                themeAnimatorSet.setDuration(settings.duration);",
            "                themeAnimatorSet.setDuration(Math.max(settings.duration, 280));",
        ),
        (
            "                    } else {\n                        containerView.setTranslationX(dp(48) * (1.0f - interpolated));\n                    }",
            "                    } else {\n                        containerView.setTranslationX(dp(48) * (1.0f - interpolated));\n                        containerView.setScaleX(0.985f + 0.015f * clampedInterpolated);\n                        containerView.setScaleY(0.985f + 0.015f * clampedInterpolated);\n                    }",
        ),
    ), "page transition settle and theme fade")
    raz_ios_patch(ui_dir / "recyclerview/ChatListItemAnimator.java", (
        (
            "    public static final long DEFAULT_DURATION = 250;",
            "    public static final long DEFAULT_DURATION = " + R + ".navTransitionMillis();",
        ),
    ), "list item motion")

    # ------------------------------------------------------------------
    # Phase 7: deeper Telegram iOS pass for the call screen, stories, the
    # media viewer and the camera/story recorder. Typography and geometry
    # move to RazIos tokens: iOS call labels, a larger story header type,
    # rounder album thumbnails and 17sp media/camera titles. Checked locally
    # with tree-sitter parsing of every touched Java file.
    # ------------------------------------------------------------------
    raz_ios_patch(ui_dir / "VoIPFragment.java", (
        (
            "callingUserPhotoViewMini.setRoundRadius(AndroidUtilities.dp(135) / 2);",
            "callingUserPhotoViewMini.setRoundRadius(AndroidUtilities.dp(" + R + ".CALL_AVATAR_SIZE_DP) / 2);",
        ),
        (
            "callingUserTitle.setTextSize(TypedValue.COMPLEX_UNIT_DIP, 28);",
            "callingUserTitle.setTextSize(TypedValue.COMPLEX_UNIT_DIP, " + R + ".CALL_NAME_SIZE_SP);",
        ),
    ), "call screen avatar and name")
    raz_ios_patch(ui_dir / "Components/voip/VoIPToggleButton.java", (
        (
            "            textView.setTextSize(TypedValue.COMPLEX_UNIT_DIP, 11);",
            "            textView.setTextSize(TypedValue.COMPLEX_UNIT_DIP, " + R + ".CALL_BUTTON_LABEL_SIZE_SP);",
        ),
        (
            "textLayoutContainer.addView(textView, LayoutHelper.createFrame(LayoutHelper.MATCH_PARENT, LayoutHelper.WRAP_CONTENT, 0, 0, diameter + 6, 0, 0));",
            "textLayoutContainer.addView(textView, LayoutHelper.createFrame(LayoutHelper.MATCH_PARENT, LayoutHelper.WRAP_CONTENT, 0, 0, diameter + " + R + ".CALL_BUTTON_LABEL_GAP_DP, 0, 0));",
        ),
    ), "call button labels")
    raz_ios_patch(ui_dir / "Components/voip/VoIpSwitchLayout.java", (
        (
            "        currentTextView.setTextSize(TypedValue.COMPLEX_UNIT_DIP, 11);",
            "        currentTextView.setTextSize(TypedValue.COMPLEX_UNIT_DIP, " + R + ".CALL_BUTTON_LABEL_SIZE_SP);",
        ),
        (
            "        newTextView.setTextSize(TypedValue.COMPLEX_UNIT_DIP, 11);",
            "        newTextView.setTextSize(TypedValue.COMPLEX_UNIT_DIP, " + R + ".CALL_BUTTON_LABEL_SIZE_SP);",
        ),
    ), "call switch labels")
    raz_ios_patch(ui_dir / "Components/voip/VoIPStatusTextView.java", (
        (
            "            textView[i].setTextSize(TypedValue.COMPLEX_UNIT_DIP, 15);",
            "            textView[i].setTextSize(TypedValue.COMPLEX_UNIT_DIP, " + R + ".CALL_STATUS_SIZE_SP);",
        ),
        (
            "        badConnectionTextView.setTextSize(TypedValue.COMPLEX_UNIT_DIP, 15);",
            "        badConnectionTextView.setTextSize(TypedValue.COMPLEX_UNIT_DIP, " + R + ".CALL_STATUS_SIZE_SP);",
        ),
        (
            "        reconnectTextView.setTextSize(TypedValue.COMPLEX_UNIT_DIP, 15);",
            "        reconnectTextView.setTextSize(TypedValue.COMPLEX_UNIT_DIP, " + R + ".CALL_STATUS_SIZE_SP);",
        ),
    ), "call status text")
    raz_ios_patch(ui_dir / "Components/voip/VoIPTimerView.java", (
        (
            "        textPaint.setTextSize(AndroidUtilities.dp(15));",
            "        textPaint.setTextSize(AndroidUtilities.dp(" + R + ".CALL_STATUS_SIZE_SP));",
        ),
    ), "call timer text")
    raz_ios_patch(ui_dir / "Components/voip/AcceptDeclineView.java", (
        (
            "        textPaint.setTextSize(dp(11));",
            "        textPaint.setTextSize(dp(" + R + ".CALL_BUTTON_LABEL_SIZE_SP));",
        ),
    ), "incoming call labels")
    raz_ios_patch(ui_dir / "Stories/PeerStoriesView.java", (
        (
            "            backupImageView.setRoundRadius(dp(16));",
            "            backupImageView.setRoundRadius(dp(" + R + ".STORY_HEADER_AVATAR_RADIUS_DP));",
        ),
        (
            "            titleView.setTextSize(14);",
            "            titleView.setTextSize((int) " + R + ".STORY_HEADER_NAME_SIZE_SP);",
        ),
        (
            "                subtitleView[a].setTextSize(TypedValue.COMPLEX_UNIT_DIP, 12);",
            "                subtitleView[a].setTextSize(TypedValue.COMPLEX_UNIT_DIP, " + R + ".STORY_HEADER_SUBTITLE_SIZE_SP);",
        ),
    ), "story header type and avatar")
    raz_ios_patch(ui_dir / "Stories/StoriesIntro.java", (
        (
            "        header.setTextSize(TypedValue.COMPLEX_UNIT_DIP, 20);",
            "        header.setTextSize(TypedValue.COMPLEX_UNIT_DIP, " + R + ".STORY_INTRO_TITLE_SIZE_SP);",
        ),
        (
            "        subHeader.setTextSize(TypedValue.COMPLEX_UNIT_DIP, 14);",
            "        subHeader.setTextSize(TypedValue.COMPLEX_UNIT_DIP, " + R + ".STORY_INTRO_SUBTITLE_SIZE_SP);",
        ),
    ), "stories intro type")
    raz_ios_patch(ui_dir / "PhotoViewer.java", (
        (
            "        docNameTextView.setTextSize(TypedValue.COMPLEX_UNIT_DIP, 15);",
            "        docNameTextView.setTextSize(TypedValue.COMPLEX_UNIT_DIP, " + R + ".MEDIA_DOC_NAME_SIZE_SP);",
        ),
        (
            "        doneButtonFullWidth.setTextSize(TypedValue.COMPLEX_UNIT_DIP, 15);",
            "        doneButtonFullWidth.setTextSize(TypedValue.COMPLEX_UNIT_DIP, " + R + ".MEDIA_ACTION_BUTTON_SIZE_SP);",
        ),
        (
            "        videoAvatarTooltip.setTextSize(TypedValue.COMPLEX_UNIT_DIP, 14);",
            "        videoAvatarTooltip.setTextSize(TypedValue.COMPLEX_UNIT_DIP, " + R + ".MEDIA_TOOLTIP_SIZE_SP);",
        ),
    ), "media viewer typography")
    raz_ios_patch(ui_dir / "Stories/recorder/GalleryListView.java", (
        (
            "        dropDown.setTextSize(!AndroidUtilities.isTablet() && AndroidUtilities.displaySize.x > AndroidUtilities.displaySize.y ? 18 : 20);",
            "        dropDown.setTextSize((int) " + R + ".CAMERA_GALLERY_TITLE_SIZE_SP);",
        ),
        (
            "        searchEmptyView.title.setTextSize(TypedValue.COMPLEX_UNIT_DIP, 16);",
            "        searchEmptyView.title.setTextSize(TypedValue.COMPLEX_UNIT_DIP, " + R + ".CAMERA_GALLERY_TITLE_SIZE_SP);",
        ),
        (
            "            textView.setTextSize(TypedValue.COMPLEX_UNIT_DIP, 16);",
            "            textView.setTextSize(TypedValue.COMPLEX_UNIT_DIP, " + R + ".CAMERA_ALBUM_NAME_SIZE_SP);",
        ),
    ), "camera gallery typography")
    raz_ios_patch(ui_dir / "Stories/recorder/AlbumButton.java", (
        (
            "        namePaintLayout.setTextSize(dp(16));",
            "        namePaintLayout.setTextSize(dp(" + R + ".CAMERA_ALBUM_NAME_SIZE_SP));",
        ),
        (
            "        imageReceiver.setRoundRadius(dp(4));",
            "        imageReceiver.setRoundRadius(dp(" + R + ".CAMERA_ALBUM_THUMB_RADIUS_DP));",
        ),
    ), "camera album button")

    # ------------------------------------------------------------------
    # Phase 8: Telegram iOS tablet and landscape pass. Split-view and
    # landscape navigation bars keep the phone iOS type (17/13), the stories
    # row title no longer shrinks in landscape, and the tablet split side
    # panel is driven by RazIos tokens (320dp minimum, 35% of the width).
    # ------------------------------------------------------------------
    raz_ios_patch(ui_dir / "ActionBar/ActionBar.java", (
        (
            "subtitleTextView.setTextSize(AndroidUtilities.isTablet() ? 14 : 13);",
            "subtitleTextView.setTextSize((int) " + R + ".TABLET_NAV_SUBTITLE_SIZE_SP);",
        ),
        (
            "additionalSubtitleTextView.setTextSize(AndroidUtilities.isTablet() ? 14 : 13);",
            "additionalSubtitleTextView.setTextSize((int) " + R + ".TABLET_NAV_SUBTITLE_SIZE_SP);",
        ),
    ), "tablet action bar subtitle type")
    raz_ios_patch(ui_dir / "ChatActivity.java", (
        (
            "webBotTitle.setTextSize(!AndroidUtilities.isTablet() && getResources().getConfiguration().orientation == Configuration.ORIENTATION_LANDSCAPE ? 18 : 20);",
            "webBotTitle.setTextSize(" + R + ".TABLET_NAV_TITLE_SIZE_SP);",
        ),
    ), "landscape web bot title type")
    raz_ios_patch(ui_dir / "Stories/DialogStoriesCell.java", (
        (
            "titleView.setTextSize(dp(!AndroidUtilities.isTablet() && getResources().getConfiguration().orientation == Configuration.ORIENTATION_LANDSCAPE ? 18 : 20));",
            "titleView.setTextSize(dp(" + R + ".STORY_ROW_TITLE_SIZE_SP));",
            0,
        ),
    ), "stories row title type")
    raz_ios_patch(upstream / "TMessagesProj/src/main/java/org/telegram/messenger/AndroidUtilities.java", (
        (
            "return insetLeft + Math.max(dp(320), (fullWidth - insetLeft - insetRight) * 35 / 100);",
            "return insetLeft + Math.max(dp(" + R + ".TABLET_SPLIT_MIN_SIDE_DP), (fullWidth - insetLeft - insetRight) * " + R + ".TABLET_SPLIT_PERCENT / 100);",
        ),
    ), "tablet split side panel size")

    # ------------------------------------------------------------------
    # Phase 10: Telegram iOS detail pass for the real profile page
    # (ProfileActivity), profile action buttons, the undo bar and the
    # emoji/sticker search field.
    # ------------------------------------------------------------------
    raz_ios_patch(ui_dir / "ProfileActivity.java", (
        (
            "            nameTextView[a].setTextSizePx(dp(17.5f));",
            "            nameTextView[a].setTextSizePx(dp(" + R + ".NAV_TITLE_SIZE_SP));",
        ),
        (
            "            onlineTextView[a].setTextSizePx(dp(13.5f));",
            "            onlineTextView[a].setTextSizePx(dp(" + R + ".NAV_SUBTITLE_SIZE_SP));",
        ),
        (
            "                textView.setTextSize(TypedValue.COMPLEX_UNIT_PX, AndroidUtilities.dp(13.5f));",
            "                textView.setTextSize(TypedValue.COMPLEX_UNIT_PX, AndroidUtilities.dp(" + R + ".NAV_SUBTITLE_SIZE_SP));",
        ),
        (
            "                        nameTextView[1].setScaleX(1.38f);\n                        nameTextView[1].setScaleY(1.38f);",
            "                        nameTextView[1].setScaleX(" + R + ".PROFILE_NAME_EXPANDED_SCALE);\n                        nameTextView[1].setScaleY(" + R + ".PROFILE_NAME_EXPANDED_SCALE);",
        ),
        (
            "            nameTextView[1].setScaleX(AndroidUtilities.lerp(1f + 0.12f * diff, 1.38f, value));\n            nameTextView[1].setScaleY(AndroidUtilities.lerp(1f + 0.12f * diff, 1.38f, value));",
            "            nameTextView[1].setScaleX(AndroidUtilities.lerp(1f + 0.12f * diff, " + R + ".PROFILE_NAME_EXPANDED_SCALE, value));\n            nameTextView[1].setScaleY(AndroidUtilities.lerp(1f + 0.12f * diff, " + R + ".PROFILE_NAME_EXPANDED_SCALE, value));",
        ),
        (
            "                nameTextView[1].setScaleX(1.38f);\n                nameTextView[1].setScaleY(1.38f);",
            "                nameTextView[1].setScaleX(" + R + ".PROFILE_NAME_EXPANDED_SCALE);\n                nameTextView[1].setScaleY(" + R + ".PROFILE_NAME_EXPANDED_SCALE);",
        ),
        (
            "                layoutParams.width = (int) ((AndroidUtilities.displaySize.x - dp(32)) / 1.38f);",
            "                layoutParams.width = (int) ((AndroidUtilities.displaySize.x - dp(32)) / " + R + ".PROFILE_NAME_EXPANDED_SCALE);",
        ),
    ), "profile header type")
    raz_ios_patch(ui_dir / "Components/ProfileActionsView.java", (
        (
            "        xpadding = dpf2(14);",
            "        xpadding = dpf2(" + R + ".PROFILE_ACTION_SIDE_PADDING_DP);",
        ),
        (
            "            this.text = new Text(cs, 11, AndroidUtilities.bold())",
            "            this.text = new Text(cs, " + R + ".PROFILE_ACTION_LABEL_SIZE_SP, AndroidUtilities.bold())",
        ),
    ), "profile action buttons")
    raz_ios_patch(ui_dir / "Components/UndoView.java", (
        (
            "        undoTextView.setTextSize(TypedValue.COMPLEX_UNIT_DIP, 14);",
            "        undoTextView.setTextSize(TypedValue.COMPLEX_UNIT_DIP, " + R + ".UNDO_ACTION_SIZE_SP);",
        ),
        (
            "        backgroundDrawable = Theme.createRoundRectDrawable(AndroidUtilities.dp(10), getThemedColor(Theme.key_undo_background));",
            "        backgroundDrawable = Theme.createRoundRectDrawable(AndroidUtilities.dp(" + R + ".UNDO_CORNER_RADIUS_DP), getThemedColor(Theme.key_undo_background));",
        ),
    ), "undo bar")
    raz_ios_patch(ui_dir / "Components/EmojiView.java", (
        (
            "            searchEditText.setTextSize(TypedValue.COMPLEX_UNIT_DIP, 16);",
            "            searchEditText.setTextSize(TypedValue.COMPLEX_UNIT_DIP, " + R + ".SEARCH_TEXT_SIZE_SP);",
        ),
    ), "emoji search field type")

    # ------------------------------------------------------------------
    # Phase 11: Telegram iOS attachment panel and reaction picker.
    # The attachment cells get the iOS 26dp glyph, 12sp label and lower
    # label offset; the action bar uses 17sp type and the shared search
    # field already uses 17sp from an earlier phase. The reaction picker gets larger 36dp emojis, even
    # spacing, a softer selected highlight, a 13sp hint and the 16dp
    # rounded corners of the iOS expanded reactions panel.
    # ------------------------------------------------------------------
    raz_ios_patch(ui_root / "Components/glass/GlassTabView.java", (
        (
            "        tab.textView.setTextSize(TypedValue.COMPLEX_UNIT_DIP, 11);",
            "        tab.textView.setTextSize(TypedValue.COMPLEX_UNIT_DIP, org.telegram.ui.Components.RazIos.ATTACH_LABEL_SIZE_SP);",
            0,
        ),
        (
            "        tab.textView.setPadding(dp(8), 0, dp(8), 0);\n        tab.checkPlayAnimation(false);\n        tab.imageView.setLayoutParams(LayoutHelper.createFrame(24, 24, Gravity.CENTER_HORIZONTAL | Gravity.TOP, 0, 4, 0, 0));",
            "        tab.textView.setPadding(dp(8), dp(org.telegram.ui.Components.RazIos.ATTACH_LABEL_TOP_PADDING_DP), dp(8), 0);\n        tab.checkPlayAnimation(false);\n        tab.imageView.setLayoutParams(LayoutHelper.createFrame(org.telegram.ui.Components.RazIos.ATTACH_ICON_SIZE_DP, org.telegram.ui.Components.RazIos.ATTACH_ICON_SIZE_DP, Gravity.CENTER_HORIZONTAL | Gravity.TOP, 0, org.telegram.ui.Components.RazIos.ATTACH_ICON_TOP_DP, 0, 0));",
        ),
        (
            "        tab.textView.setPadding(dp(8), 0, dp(8), 0);",
            "        tab.textView.setPadding(dp(8), dp(org.telegram.ui.Components.RazIos.ATTACH_LABEL_TOP_PADDING_DP), dp(8), 0);",
            0,
        ),
        (
            "        tab.addView(tab.backupImageView, LayoutHelper.createFrame(24, 24, Gravity.CENTER_HORIZONTAL | Gravity.TOP, 0, 4, 0, 0));",
            "        tab.addView(tab.backupImageView, LayoutHelper.createFrame(org.telegram.ui.Components.RazIos.ATTACH_ICON_SIZE_DP, org.telegram.ui.Components.RazIos.ATTACH_ICON_SIZE_DP, Gravity.CENTER_HORIZONTAL | Gravity.TOP, 0, org.telegram.ui.Components.RazIos.ATTACH_ICON_TOP_DP, 0, 0));",
        ),
        (
            "        backupImageView.setSize(dp(24), dp(24));",
            "        backupImageView.setSize(dp(org.telegram.ui.Components.RazIos.ATTACH_ICON_SIZE_DP), dp(org.telegram.ui.Components.RazIos.ATTACH_ICON_SIZE_DP));",
        ),
        (
            "        backupImageView.setLayoutParams(LayoutHelper.createFrame(24, 24, Gravity.CENTER_HORIZONTAL | Gravity.TOP, 0, 4, 0, 0));",
            "        backupImageView.setLayoutParams(LayoutHelper.createFrame(org.telegram.ui.Components.RazIos.ATTACH_ICON_SIZE_DP, org.telegram.ui.Components.RazIos.ATTACH_ICON_SIZE_DP, Gravity.CENTER_HORIZONTAL | Gravity.TOP, 0, org.telegram.ui.Components.RazIos.ATTACH_ICON_TOP_DP, 0, 0));",
        ),
    ), "attachment panel cells")
    raz_ios_patch(ui_dir / "Components/ChatAttachAlert.java", (
        (
            "        doneItem.setTextSize(TypedValue.COMPLEX_UNIT_DIP, 14);",
            "        doneItem.setTextSize(TypedValue.COMPLEX_UNIT_DIP, " + R + ".NAV_TITLE_SIZE_SP);",
        ),
        (
            "        selectedTextView.setTextSize(TypedValue.COMPLEX_UNIT_DIP, 16);",
            "        selectedTextView.setTextSize(TypedValue.COMPLEX_UNIT_DIP, " + R + ".NAV_TITLE_SIZE_SP);",
        ),
        (
            "        mediaPreviewTextView.setTextSize(TypedValue.COMPLEX_UNIT_DIP, 16);",
            "        mediaPreviewTextView.setTextSize(TypedValue.COMPLEX_UNIT_DIP, " + R + ".NAV_TITLE_SIZE_SP);",
        ),
    ), "attachment panel action bar")
    raz_ios_patch(ui_dir / "Components/ReactionsContainerLayout.java", (
        (
            "            addView(enterImageView, LayoutHelper.createFrame(34, 34, Gravity.CENTER));",
            "            addView(enterImageView, LayoutHelper.createFrame(RazIos.REACTION_PICKER_EMOJI_SIZE_DP, RazIos.REACTION_PICKER_EMOJI_SIZE_DP, Gravity.CENTER));",
        ),
        (
            "            addView(pressedBackupImageView, LayoutHelper.createFrame(34, 34, Gravity.CENTER));",
            "            addView(pressedBackupImageView, LayoutHelper.createFrame(RazIos.REACTION_PICKER_EMOJI_SIZE_DP, RazIos.REACTION_PICKER_EMOJI_SIZE_DP, Gravity.CENTER));",
        ),
        (
            "            addView(loopImageView, LayoutHelper.createFrame(34, 34, Gravity.CENTER));",
            "            addView(loopImageView, LayoutHelper.createFrame(RazIos.REACTION_PICKER_EMOJI_SIZE_DP, RazIos.REACTION_PICKER_EMOJI_SIZE_DP, Gravity.CENTER));",
        ),
        (
            "                loopImageView.getLayoutParams().width = loopImageView.getLayoutParams().height = dp(34);",
            "                loopImageView.getLayoutParams().width = loopImageView.getLayoutParams().height = dp(RazIos.REACTION_PICKER_EMOJI_SIZE_DP);",
        ),
        (
            "                enterImageView.getLayoutParams().width = enterImageView.getLayoutParams().height = dp(34);",
            "                enterImageView.getLayoutParams().width = enterImageView.getLayoutParams().height = dp(RazIos.REACTION_PICKER_EMOJI_SIZE_DP);",
        ),
        (
            "            int n = (AndroidUtilities.displaySize.x - dp(36)) / dp(34);",
            "            int n = (AndroidUtilities.displaySize.x - dp(36)) / dp(RazIos.REACTION_PICKER_EMOJI_SIZE_DP);",
        ),
        (
            "                canvas.drawCircle(getMeasuredWidth() >> 1, getMeasuredHeight() >> 1, (getMeasuredWidth() >> 1) - dp(1), currentReaction != null && currentReaction.isStar ? starSelectedPaint : selectedPaint);",
            "                canvas.drawCircle(getMeasuredWidth() >> 1, getMeasuredHeight() >> 1, (getMeasuredWidth() >> 1) - dp(RazIos.REACTION_SELECTED_INSET_DP), currentReaction != null && currentReaction.isStar ? starSelectedPaint : selectedPaint);",
        ),
        (
            "                    if (position == 0) {\n                        outRect.left = dp(6);\n                    }\n                    outRect.right = dp(4);",
            "                    if (position == 0) {\n                        outRect.left = dp(RazIos.REACTION_PICKER_SIDE_INSET_DP);\n                    }\n                    outRect.right = dp(RazIos.REACTION_PICKER_ITEM_GAP_DP);",
        ),
        (
            "                        } else {\n                            outRect.right = dp(6);\n                        }",
            "                        } else {\n                            outRect.right = dp(RazIos.REACTION_PICKER_SIDE_INSET_DP);\n                        }",
        ),
        (
            "            hintView.setTextSize(TypedValue.COMPLEX_UNIT_DIP, 12);",
            "            hintView.setTextSize(TypedValue.COMPLEX_UNIT_DIP, RazIos.REACTION_HINT_SIZE_SP);",
        ),
    ), "reaction picker cells")
    raz_ios_patch(ui_dir / "Components/Reactions/CustomEmojiReactionsWindow.java", (
        (
            "                    float radius = AndroidUtilities.lerp(fromRadius, dp(8), enterTransitionProgress);",
            "                    float radius = AndroidUtilities.lerp(fromRadius, dp(org.telegram.ui.Components.RazIos.REACTION_PICKER_WINDOW_RADIUS_DP), enterTransitionProgress);",
        ),
        (
            "            .setRadius(dp(12))",
            "            .setRadius(dp(org.telegram.ui.Components.RazIos.REACTION_PICKER_WINDOW_RADIUS_DP))",
        ),
        (
            "            float radius = AndroidUtilities.lerp(fromRadius, dp(type == TYPE_MESSAGE_EFFECTS ? 20 : 8), enterTransitionProgress);",
            "            float radius = AndroidUtilities.lerp(fromRadius, dp(type == TYPE_MESSAGE_EFFECTS ? 20 : org.telegram.ui.Components.RazIos.REACTION_PICKER_WINDOW_RADIUS_DP), enterTransitionProgress);",
        ),
    ), "reaction picker window radius")

    # ------------------------------------------------------------------
    # Phase 12: iOS glass navigation bar and collapsing large title.
    # The main chat list title shrinks from the 28sp large title to the
    # 17sp navigation title while the list scrolls, and the navigation bar
    # fades from transparent to the frosted glass scrim over 52dp of scroll.
    # ------------------------------------------------------------------
    raz_ios_patch(ui_root / "ActionBar/ActionBar.java", (
        (
            "    private boolean razLargeTitle;\n",
            "    private boolean razLargeTitle;\n    private float razLargeTitleProgress;\n",
        ),
        (
            "            razLargeTitle = value;\n            requestLayout();\n        }\n    }\n",
            "            razLargeTitle = value;\n            requestLayout();\n        }\n        applyRazLargeTitleProgress();\n    }\n",
        ),
        (
            "    public void setMenuOffsetSuppressed(boolean menuOffsetSuppressed) {\n",
            "    public void setRazLargeTitleProgress(float progress) {\n"
            "        if (progress < 0f) {\n"
            "            progress = 0f;\n"
            "        } else if (progress > 1f) {\n"
            "            progress = 1f;\n"
            "        }\n"
            "        if (razLargeTitleProgress == progress) {\n"
            "            return;\n"
            "        }\n"
            "        razLargeTitleProgress = progress;\n"
            "        applyRazLargeTitleProgress();\n"
            "    }\n\n"
            "    private void applyRazLargeTitleProgress() {\n"
            "        final float scale = razLargeTitle\n"
            "            ? 1f + (org.telegram.ui.Components.RazIos.NAV_LARGE_TITLE_COLLAPSED_SCALE - 1f) * razLargeTitleProgress\n"
            "            : 1f;\n"
            "        for (int i = 0; i < titleTextView.length; i++) {\n"
            "            SimpleTextView titleView = titleTextView[i];\n"
            "            if (titleView == null) {\n"
            "                continue;\n"
            "            }\n"
            "            titleView.setPivotX(0f);\n"
            "            titleView.setPivotY(titleView.getTextHeight() / 2f);\n"
            "            titleView.setScaleX(scale);\n"
            "            titleView.setScaleY(scale);\n"
            "        }\n"
            "    }\n\n"
            "    public void setMenuOffsetSuppressed(boolean menuOffsetSuppressed) {\n",
        ),
        (
            "            child.layout(childLeft, childTop, childLeft + width, childTop + height);\n        }\n    }\n\n    public void onMenuButtonPressed() {\n",
            "            child.layout(childLeft, childTop, childLeft + width, childTop + height);\n        }\n        applyRazLargeTitleProgress();\n    }\n\n    public void onMenuButtonPressed() {\n",
        ),
    ), "collapsing large title")

    raz_ios_patch(ui_root / "DialogsActivity.java", (
        (
            "    private float scrollYOffset;\n",
            "    private float scrollYOffset;\n    private float razLargeTitleProgress;\n",
        ),
        (
            "        @Override\n        public void drawBlurRect(Canvas canvas, float y, Rect rectTmp, Paint blurScrimPaint, boolean top) {\n            if (Build.VERSION.SDK_INT < Build.VERSION_CODES.Q || !SharedConfig.chatBlurEnabled() || iBlur3SourceGlassFrosted == null || !BlurredBackgroundProviderImpl.checkBlurEnabled(currentAccount, resourceProvider)) {\n                canvas.drawRect(rectTmp, blurScrimPaint);\n                return;\n            }\n\n            final boolean isThemeLight = resourceProvider != null ? !resourceProvider.isDark() : !Theme.isCurrentThemeDark();\n            int blurAlpha = isThemeLight ? 216 : ChatActivity.ACTION_BAR_BLUR_ALPHA;\n",
            "        @Override\n        public void drawBlurRect(Canvas canvas, float y, Rect rectTmp, Paint blurScrimPaint, boolean top) {\n            final float razHeaderFactor = top && hasMainTabs && progressToActionMode == 0f && searchAnimationProgress == 0f\n                ? Utilities.clamp01(razLargeTitleProgress) : 1f;\n            if (razHeaderFactor <= 0f) {\n                return;\n            }\n            if (Build.VERSION.SDK_INT < Build.VERSION_CODES.Q || !SharedConfig.chatBlurEnabled() || iBlur3SourceGlassFrosted == null || !BlurredBackgroundProviderImpl.checkBlurEnabled(currentAccount, resourceProvider)) {\n                if (razHeaderFactor < 1f) {\n                    final int razOldAlpha = blurScrimPaint.getAlpha();\n                    blurScrimPaint.setAlpha(Math.round(razOldAlpha * razHeaderFactor));\n                    canvas.drawRect(rectTmp, blurScrimPaint);\n                    blurScrimPaint.setAlpha(razOldAlpha);\n                } else {\n                    canvas.drawRect(rectTmp, blurScrimPaint);\n                }\n                return;\n            }\n\n            final boolean isThemeLight = resourceProvider != null ? !resourceProvider.isDark() : !Theme.isCurrentThemeDark();\n            int blurAlpha = isThemeLight ? 216 : ChatActivity.ACTION_BAR_BLUR_ALPHA;\n            if (razHeaderFactor < 1f) {\n                blurAlpha = Math.round(blurAlpha * razHeaderFactor);\n            }\n",
        ),
        (
            "                blurBounds.set(0, top, getMeasuredWidth(), top + actionBarHeight - dp(2 * searchAnimationProgress));\n                if (searchAnimationProgress < 0) {\n                    drawBlurRect(canvas, 0, blurBounds, searchAnimationProgress == 1f ? actionBarSearchPaint : actionBarDefaultPaint, true);\n                }\n",
            "                blurBounds.set(0, top, getMeasuredWidth(), top + actionBarHeight - dp(2 * searchAnimationProgress));\n                if (hasMainTabs && searchAnimationProgress == 0f && progressToActionMode == 0f && razLargeTitleProgress > 0f && (rightSlidingDialogContainer == null || !rightSlidingDialogContainer.hasFragment())) {\n                    blurBounds.set(0, Math.max(0, top), getMeasuredWidth(), Math.max(0, top) + actionBar.getHeight());\n                    drawBlurRect(canvas, 0, blurBounds, actionBarDefaultPaint, true);\n                }\n                if (searchAnimationProgress < 0) {\n                    drawBlurRect(canvas, 0, blurBounds, searchAnimationProgress == 1f ? actionBarSearchPaint : actionBarDefaultPaint, true);\n                }\n",
        ),
        (
            "        scrollYOffset = value;\n        if (topBulletin != null) {\n",
            "        scrollYOffset = value;\n        if (hasMainTabs) {\n            final float razCollapseDistance = dp(org.telegram.ui.Components.RazIos.LARGE_TITLE_COLLAPSE_DP);\n            razLargeTitleProgress = razCollapseDistance <= 0 ? 0f : Utilities.clamp01(-value / razCollapseDistance);\n            if (actionBar != null) {\n                actionBar.setRazLargeTitleProgress(razLargeTitleProgress);\n            }\n        }\n        if (topBulletin != null) {\n",
        ),
    ), "glass navigation bar")

    # ------------------------------------------------------------------
    # iOS source review: context menus, alerts, the music player and the
    # settings cells that still used Android defaults.
    # ------------------------------------------------------------------
    raz_ios_patch(ui_dir / "ActionBar/ActionBarMenuSubItem.java", (
        (
            "            subtextView.setTextSize(TypedValue.COMPLEX_UNIT_DIP, 13);",
            "            subtextView.setTextSize(TypedValue.COMPLEX_UNIT_DIP, 14);",
        ),
    ), "context menu subtext")
    raz_ios_patch(ui_dir / "Components/ItemOptions.java", (
        (
            "        subtitleText.setTextSize(TypedValue.COMPLEX_UNIT_DIP, 13);",
            "        subtitleText.setTextSize(TypedValue.COMPLEX_UNIT_DIP, 14);",
        ),
    ), "context menu user row subtitle")
    raz_ios_patch(ui_dir / "ActionBar/AlertDialog.java", (
        (
            "            titleTextView.setTextSize(TypedValue.COMPLEX_UNIT_DIP, 20);",
            "            titleTextView.setTextSize(TypedValue.COMPLEX_UNIT_DIP, org.telegram.ui.Components.RazIos.ALERT_TITLE_SIZE_SP);",
        ),
        (
            "        messageTextView.setTextColor(getThemedColor(topAnimationIsNew ? Theme.key_windowBackgroundWhiteGrayText : Theme.key_dialogTextBlack));\n        messageTextView.setTextSize(TypedValue.COMPLEX_UNIT_DIP, 17);",
            "        messageTextView.setTextColor(getThemedColor(topAnimationIsNew ? Theme.key_windowBackgroundWhiteGrayText : Theme.key_dialogTextBlack));\n        messageTextView.setTextSize(TypedValue.COMPLEX_UNIT_DIP, 13);",
        ),
        (
            "                paint.setTextSize(dp(16));\n                paint.setTypeface(AndroidUtilities.bold());",
            "                paint.setTextSize(dp(org.telegram.ui.Components.RazIos.ALERT_BUTTON_SIZE_SP));\n                paint.setTypeface(AndroidUtilities.bold());",
        ),
    ), "alert typography")
    raz_ios_patch(ui_dir / "Components/AudioPlayerAlert.java", (
        (
            "                textView.setTextSize(TypedValue.COMPLEX_UNIT_DIP, 13);\n                textView.setEllipsize(TextUtils.TruncateAt.END);",
            "                textView.setTextSize(TypedValue.COMPLEX_UNIT_DIP, 15);\n                textView.setEllipsize(TextUtils.TruncateAt.END);",
        ),
        (
            "        seekBarView.setLineWidth(4);",
            "        seekBarView.setLineWidth(7);",
        ),
        (
            "                imageViews[i].setRoundRadius(dp(4));",
            "                imageViews[i].setRoundRadius(dp(10));",
        ),
        (
            "        bigAlbumConver.setRoundRadius(dp(8));",
            "        bigAlbumConver.setRoundRadius(dp(4));",
        ),
        (
            "playerLayout.addView(coverContainer, LayoutHelper.createFrame(44, 44, Gravity.TOP | Gravity.RIGHT, 0, 20, 20, 0));",
            "playerLayout.addView(coverContainer, LayoutHelper.createFrame(46, 46, Gravity.TOP | Gravity.RIGHT, 0, 20, 20, 0));",
        ),
        (
            "final int padding = (b != null && imageReceiver.hasImageLoaded() || imageReceiver.hasBitmapImage()) ? AndroidUtilities.dp(64) : 0;",
            "final int padding = (b != null && imageReceiver.hasImageLoaded() || imageReceiver.hasBitmapImage()) ? AndroidUtilities.dp(66) : 0;",
        ),
        (
            "        timeTextView.setTextSize(12);\n        timeTextView.setText(\"0:00\");\n        timeTextView.setTextColor(getThemedColor(Theme.key_player_time));",
            "        timeTextView.setTextSize(12);\n        timeTextView.setTypeface(AndroidUtilities.bold());\n        timeTextView.setText(\"0:00\");\n        timeTextView.setTextColor(getThemedColor(Theme.key_player_time));",
        ),
        (
            "        durationTextView.setTextSize(TypedValue.COMPLEX_UNIT_DIP, 12);\n        durationTextView.setTextColor(getThemedColor(Theme.key_player_time));",
            "        durationTextView.setTextSize(TypedValue.COMPLEX_UNIT_DIP, 12);\n        durationTextView.setTypeface(AndroidUtilities.bold());\n        durationTextView.setTextColor(getThemedColor(Theme.key_player_time));",
        ),
    ), "music player")
    raz_ios_patch(ui_dir / "Cells/HeaderCell.java", (
        (
            "            animatedTextView.setTextSize(AndroidUtilities.dp(14));",
            "            animatedTextView.setTextSize(AndroidUtilities.dp(13));",
        ),
        (
            "            textView.setTextSize(TypedValue.COMPLEX_UNIT_DIP, 14);",
            "            textView.setTextSize(TypedValue.COMPLEX_UNIT_DIP, 13);",
        ),
    ), "list section headers")
    raz_ios_patch(ui_dir / "Cells/GraySectionCell.java", (
        (
            "        textView.setTextSize(TypedValue.COMPLEX_UNIT_DIP, 14);",
            "        textView.setTextSize(TypedValue.COMPLEX_UNIT_DIP, 13);",
        ),
        (
            "        rightTextView.setTextSize(dp(14));",
            "        rightTextView.setTextSize(dp(13));",
        ),
    ), "gray section headers")
    raz_ios_patch(ui_dir / "Cells/TextInfoPrivacyCell.java", (
        (
            "        textView.setTextSize(TypedValue.COMPLEX_UNIT_DIP, 14);",
            "        textView.setTextSize(TypedValue.COMPLEX_UNIT_DIP, 13);",
        ),
    ), "settings footer text")
    raz_ios_patch(ui_dir / "Cells/TextCheckCell.java", (
        (
            "        textView.setTextSize(TypedValue.COMPLEX_UNIT_DIP, 16);",
            "        textView.setTextSize(TypedValue.COMPLEX_UNIT_DIP, 17);",
        ),
        (
            "        valueTextView.setTextSize(TypedValue.COMPLEX_UNIT_DIP, 13);",
            "        valueTextView.setTextSize(TypedValue.COMPLEX_UNIT_DIP, 14);",
        ),
    ), "settings switch cell")
    raz_ios_patch(ui_dir / "Cells/TextCheckCell2.java", (
        (
            "        textView.setTextSize(TypedValue.COMPLEX_UNIT_DIP, 16);",
            "        textView.setTextSize(TypedValue.COMPLEX_UNIT_DIP, 17);",
        ),
        (
            "        valueTextView.setTextSize(TypedValue.COMPLEX_UNIT_DIP, 13);",
            "        valueTextView.setTextSize(TypedValue.COMPLEX_UNIT_DIP, 14);",
        ),
    ), "settings switch cell 2")
    raz_ios_patch(ui_dir / "Cells/TextCheckBoxCell.java", (
        (
            "        textView.setTextSize(TypedValue.COMPLEX_UNIT_DIP, 16);",
            "        textView.setTextSize(TypedValue.COMPLEX_UNIT_DIP, 17);",
        ),
    ), "settings checkbox cell")
    raz_ios_patch(ui_dir / "Cells/TextColorCell.java", (
        (
            "        textView.setTextSize(TypedValue.COMPLEX_UNIT_DIP, 16);",
            "        textView.setTextSize(TypedValue.COMPLEX_UNIT_DIP, 17);",
        ),
    ), "settings color cell")
    raz_ios_patch(ui_dir / "Cells/TextRightIconCell.java", (
        (
            "        textView.setTextSize(16);",
            "        textView.setTextSize(17);",
        ),
    ), "settings right icon cell")
    raz_ios_patch(ui_dir / "Cells/EditTextSettingsCell.java", (
        (
            "        textView.setTextSize(TypedValue.COMPLEX_UNIT_DIP, 16);",
            "        textView.setTextSize(TypedValue.COMPLEX_UNIT_DIP, 17);",
        ),
    ), "settings input cell")
    raz_ios_patch(ui_dir / "Cells/TextPriceCell.java", (
        (
            "        textView.setTextSize(TypedValue.COMPLEX_UNIT_DIP, 16);",
            "        textView.setTextSize(TypedValue.COMPLEX_UNIT_DIP, 17);",
        ),
        (
            "        valueTextView.setTextSize(TypedValue.COMPLEX_UNIT_DIP, 16);",
            "        valueTextView.setTextSize(TypedValue.COMPLEX_UNIT_DIP, 17);",
        ),
    ), "settings price cell")
    raz_ios_patch(ui_dir / "Cells/TextDetailCell.java", (
        (
            "        valueTextView.setTextSize(TypedValue.COMPLEX_UNIT_DIP, 13);",
            "        valueTextView.setTextSize(TypedValue.COMPLEX_UNIT_DIP, 14);",
        ),
        (
            "        rightValueTextView.setTextSize(TypedValue.COMPLEX_UNIT_DIP, 13);",
            "        rightValueTextView.setTextSize(TypedValue.COMPLEX_UNIT_DIP, 14);",
        ),
    ), "profile detail cell")
    raz_ios_patch(ui_dir / "Cells/TextDetailSettingsCell.java", (
        (
            "        valueTextView.setTextSize(TypedValue.COMPLEX_UNIT_DIP, 13);",
            "        valueTextView.setTextSize(TypedValue.COMPLEX_UNIT_DIP, 14);",
        ),
    ), "settings detail cell")
    raz_ios_patch(ui_dir / "Cells/SettingsSearchCell.java", (
        (
            "        valueTextView.setTextSize(TypedValue.COMPLEX_UNIT_DIP, 13);",
            "        valueTextView.setTextSize(TypedValue.COMPLEX_UNIT_DIP, 14);",
        ),
    ), "settings search value")
    raz_ios_patch(ui_dir / "SettingsActivity.java", (
        (
            "            subtitleView.setTextSize(TypedValue.COMPLEX_UNIT_DIP, 13);\n            textLayout.addView(subtitleView",
            "            subtitleView.setTextSize(TypedValue.COMPLEX_UNIT_DIP, 14);\n            textLayout.addView(subtitleView",
        ),
    ), "settings home rows")

    (ui_dir / "Components/RazIos.java").write_text(r'''package org.telegram.ui.Components;

import android.graphics.Paint;
import android.graphics.Path;
import android.graphics.RectF;
import android.util.TypedValue;
import android.widget.TextView;

import org.telegram.messenger.AndroidUtilities;
import org.telegram.ui.ActionBar.Theme;

/**
 * Shared Telegram iOS design tokens and small helpers for RAZ.
 * Every iOS-style screen uses these values so spacing, radius, type and motion stay
 * consistent across the redesign phases.
 */
public final class RazIos {
    private RazIos() {
    }

    // Navigation and chrome (dp).
    public static final int NAV_BAR_HEIGHT_DP = 44;
    public static final int NAV_LARGE_TITLE_HEIGHT_DP = 60;
    public static final int SEARCH_FIELD_HEIGHT_DP = 44;
    public static final int SEARCH_FIELD_GLASS_HEIGHT_DP = 54;

    // Bubble-free message avatar.
    public static final int CHAT_AVATAR_SIZE_DP = 34;
    public static final int CHAT_AVATAR_INSET_DP = 7;
    public static final int CHAT_AVATAR_GAP_DP = 10;

    // Main chat list (Telegram iOS): 60pt avatar, 16pt edge inset, 8pt gap, 16pt end.
    public static final int CHAT_LIST_AVATAR_SIZE_DP = 60;
    public static final int CHAT_LIST_AVATAR_START_DP = 16;
    public static final int CHAT_LIST_TEXT_GAP_DP = 8;
    public static final int CHAT_LIST_TEXT_START_DP = CHAT_LIST_AVATAR_START_DP + CHAT_LIST_AVATAR_SIZE_DP + CHAT_LIST_TEXT_GAP_DP;
    public static final int CHAT_LIST_TEXT_END_DP = 16;
    public static final int CHAT_LIST_ROW_DEFAULT_DP = 76;
    public static final int CHAT_LIST_ROW_THREE_LINES_DP = 82;
    public static final int CHAT_LIST_ROW_VERTICAL_PADDING_DP = 11;
    public static final int CHAT_LIST_ROW_LINE_GAP_DP = 2;
    public static final int CHAT_LIST_BADGE_SIZE_DP = 20;
    public static final int CHAT_LIST_BADGE_MARGIN_DP = 16;
    public static final int CHAT_LIST_BADGE_TEXT_PADDING_DP = 6;
    public static final float CHAT_LIST_TAB_SIZE_SP = 15f;

    // Message bubbles. The iOS bubble setting is clamped to 8..16; grouped corners
    // merge at 7 and compact media bubbles use 15.
    public static final int BUBBLE_RADIUS_MIN_DP = 8;
    public static final int BUBBLE_RADIUS_MAX_DP = 16;
    public static final int BUBBLE_RADIUS_DEFAULT_DP = 16;
    public static final int BUBBLE_MERGED_RADIUS_DP = 7;
    public static final int BUBBLE_COMPACT_RADIUS_DP = 15;
    public static final int BUBBLE_REPLY_RADIUS_DP = 8;

    // Compose bar. iOS input capsule at 17pt: 31pt field + 5pt top and 4pt
    // bottom internal insets = 40pt tall, corner radius 20pt. The send capsule
    // is 40x34pt with corner radius 17pt, inset 3pt from the field's edge.
    public static final int SEND_BUTTON_SIZE_DP = 34;
    public static final int SEND_BUTTON_WIDTH_DP = 40;
    public static final int SEND_BUTTON_HEIGHT_DP = 34;
    public static final int SEND_BUTTON_INSET_DP = 3;
    public static final int SEND_CAPSULE_HEIGHT_DP = 40;
    public static final int COMPOSE_FIELD_TOP_INSET_DP = 5;
    public static final int COMPOSE_FIELD_BOTTOM_INSET_DP = 4;
    public static final int COMPOSE_FIELD_RESERVED_DP = 40;
    public static final int COMPOSE_FIELD_RADIUS_DP = 20;

    // Menus, sheets and alerts.
    public static final int MENU_ICON_SIZE_DP = 30;
    public static final int MENU_CORNER_RADIUS_DP = 16;
    public static final int MENU_ROW_HEIGHT_DP = 50;
    public static final int SHEET_CORNER_RADIUS_DP = 16;
    public static final int SHEET_ITEM_HEIGHT_DP = 57;
    public static final int ALERT_WIDTH_DP = 270;
    public static final int ALERT_CORNER_RADIUS_DP = 14;
    public static final float SHEET_DIM_ALPHA = 0.5f;

    // Typography (sp; Telegram draws text with dp-sized paint).
    public static final float MESSAGE_TEXT_SIZE_SP = 17f;
    public static final float MESSAGE_TIME_SIZE_SP = 13f;
    public static final float DATE_PILL_SIZE_SP = 13f;
    public static final float REPLY_TEXT_SIZE_SP = 15f;
    public static final float CHAT_LIST_NAME_SIZE_SP = 17f;
    public static final float CHAT_LIST_PREVIEW_SIZE_SP = 15f;
    public static final float CHAT_LIST_TIME_SIZE_SP = 13f;
    public static final float SECTION_HEADER_SIZE_SP = 13f;
    public static final float NAV_TITLE_SIZE_SP = 17f;
    public static final float NAV_LARGE_TITLE_SIZE_SP = 28f;
    // Phase 12: the large title collapses into the 17sp navigation title over 52dp of scroll.
    public static final float NAV_LARGE_TITLE_COLLAPSED_SCALE = 17f / 28f;
    public static final int LARGE_TITLE_COLLAPSE_DP = 52;
    public static final float NAV_SUBTITLE_SIZE_SP = 13f;
    public static final float SEARCH_TEXT_SIZE_SP = 17f;
    public static final float MENU_ROW_SIZE_SP = 17f;
    public static final float SHEET_ITEM_SIZE_SP = 20f;
    public static final float SHEET_TITLE_SIZE_SP = 15f;
    public static final float SHEET_CAPTION_SIZE_SP = 13f;
    public static final float SETTINGS_ROW_SIZE_SP = 17f;
    public static final float PROFILE_NAME_SIZE_SP = 28f;
    public static final float PROFILE_STATUS_SIZE_SP = 17f;
    // Phase 10: iOS PeerInfoHeaderNode shows the profile name at 28pt (medium)
    // while the collapsed navigation title is 17pt; the Android header scales
    // the 17pt name view by this factor when expanded.
    public static final float PROFILE_NAME_EXPANDED_SCALE = 28f / 17f;
    public static final float INPUT_TEXT_SIZE_SP = 17f;
    public static final float UNREAD_CAPSULE_SIZE_SP = 13f;
    public static final float ALERT_TITLE_SIZE_SP = 17f;
    public static final float ALERT_BUTTON_SIZE_SP = 17f;

    // Calls (Telegram iOS call screen).
    public static final int CALL_AVATAR_SIZE_DP = 135;
    public static final float CALL_NAME_SIZE_SP = 28f;
    public static final float CALL_STATUS_SIZE_SP = 16f;
    public static final float CALL_BUTTON_LABEL_SIZE_SP = 13f;
    public static final int CALL_BUTTON_LABEL_GAP_DP = 8;

    // Stories viewer.
    public static final int STORY_HEADER_AVATAR_DP = 32;
    public static final int STORY_HEADER_AVATAR_RADIUS_DP = 16;
    public static final float STORY_HEADER_NAME_SIZE_SP = 14f;
    public static final float STORY_HEADER_SUBTITLE_SIZE_SP = 11f;
    public static final float STORY_INTRO_TITLE_SIZE_SP = 22f;
    public static final float STORY_INTRO_SUBTITLE_SIZE_SP = 15f;

    // Media viewer.
    public static final float MEDIA_DOC_NAME_SIZE_SP = 17f;
    public static final float MEDIA_ACTION_BUTTON_SIZE_SP = 17f;
    public static final float MEDIA_TOOLTIP_SIZE_SP = 15f;

    // Camera, gallery and story recorder.
    public static final float CAMERA_GALLERY_TITLE_SIZE_SP = 17f;
    public static final float CAMERA_ALBUM_NAME_SIZE_SP = 21f;
    public static final int CAMERA_ALBUM_THUMB_RADIUS_DP = 8;

    // Tablet and landscape. The split layout keeps the phone iOS navigation type
    // and the iPad-like side panel is 320dp or 35% of the width.
    public static final float TABLET_NAV_TITLE_SIZE_SP = 17f;
    public static final float TABLET_NAV_SUBTITLE_SIZE_SP = 13f;
    public static final float STORY_ROW_TITLE_SIZE_SP = 20f;
    public static final int TABLET_SPLIT_MIN_SIDE_DP = 320;
    public static final int TABLET_SPLIT_PERCENT = 35;

    // Phase 10: real profile page, undo bar and emoji search details.
    public static final float PROFILE_ACTION_LABEL_SIZE_SP = 11f;
    public static final int PROFILE_ACTION_SIDE_PADDING_DP = 16;
    public static final int UNDO_CORNER_RADIUS_DP = 10;
    public static final float UNDO_ACTION_SIZE_SP = 15f;

    // Phase 11: attachment panel cells and the reaction picker.
    public static final float ATTACH_LABEL_SIZE_SP = 10f;
    public static final int ATTACH_ICON_SIZE_DP = 30;
    public static final int ATTACH_ICON_TOP_DP = 2;
    public static final int ATTACH_LABEL_TOP_PADDING_DP = 4;
    public static final int REACTION_PICKER_EMOJI_SIZE_DP = 36;
    public static final int REACTION_SELECTED_INSET_DP = 0;
    public static final int REACTION_PICKER_ITEM_GAP_DP = 8;
    public static final int REACTION_PICKER_SIDE_INSET_DP = 6;
    public static final float REACTION_HINT_SIZE_SP = 13f;
    public static final int REACTION_PICKER_WINDOW_RADIUS_DP = 26;

    // Motion (seconds).
    public static final float NAV_TRANSITION_SECONDS = 0.3f;
    public static final float MENU_ANIMATION_SECONDS = 0.33f;
    public static final float INPUT_PANEL_SECONDS = 0.4f;
    public static final float ATTACH_PANEL_SECONDS = 0.5f;

    // iOS system colors.
    public static final int SYSTEM_BLUE_LIGHT = 0xFF007AFF;
    public static final int SYSTEM_BLUE_DARK = 0xFF0A84FF;
    public static final int SYSTEM_GREEN_LIGHT = 0xFF34C759;
    public static final int SYSTEM_GREEN_DARK = 0xFF30D158;
    public static final int SYSTEM_RED_LIGHT = 0xFFFF3B30;
    public static final int SYSTEM_RED_DARK = 0xFFFF453A;
    public static final int SYSTEM_ORANGE_LIGHT = 0xFFFF9500;
    public static final int SYSTEM_ORANGE_DARK = 0xFFFF9F0A;
    public static final int SYSTEM_GRAY_LIGHT = 0xFF8E8E93;
    public static final int SYSTEM_GRAY_DARK = 0xFF98989E;
    public static final int GROUPED_BACKGROUND_LIGHT = 0xFFF2F2F7;
    public static final int GROUPED_BACKGROUND_DARK = 0xFF000000;
    public static final int CARD_BACKGROUND_LIGHT = 0xFFFFFFFF;
    public static final int CARD_BACKGROUND_DARK = 0xFF1C1C1E;
    public static final int CARD_SECONDARY_LIGHT = 0xFFF2F2F7;
    public static final int CARD_SECONDARY_DARK = 0xFF2C2C2E;
    public static final int SEPARATOR_LIGHT = 0xFFC6C6C8;
    public static final int SEPARATOR_DARK = 0xFF38383A;
    public static final int LABEL_LIGHT = 0xFF000000;
    public static final int LABEL_DARK = 0xFFFFFFFF;
    public static final int SECONDARY_LABEL_LIGHT = 0x993C3C43;
    public static final int SECONDARY_LABEL_DARK = 0x99EBEBF5;

    private static boolean isDark() {
        return Theme.isCurrentThemeDark();
    }

    public static int color(int light, int dark) {
        return isDark() ? dark : light;
    }

    public static int accent() {
        return color(SYSTEM_BLUE_LIGHT, SYSTEM_BLUE_DARK);
    }

    public static int positive() {
        return color(SYSTEM_GREEN_LIGHT, SYSTEM_GREEN_DARK);
    }

    public static int destructive() {
        return color(SYSTEM_RED_LIGHT, SYSTEM_RED_DARK);
    }

    public static int warning() {
        return color(SYSTEM_ORANGE_LIGHT, SYSTEM_ORANGE_DARK);
    }

    public static int groupedBackground() {
        return color(GROUPED_BACKGROUND_LIGHT, GROUPED_BACKGROUND_DARK);
    }

    public static int cardBackground() {
        return color(CARD_BACKGROUND_LIGHT, CARD_BACKGROUND_DARK);
    }

    public static int cardSecondaryBackground() {
        return color(CARD_SECONDARY_LIGHT, CARD_SECONDARY_DARK);
    }

    public static int separator() {
        return color(SEPARATOR_LIGHT, SEPARATOR_DARK);
    }

    public static int label() {
        return color(LABEL_LIGHT, LABEL_DARK);
    }

    public static int secondaryLabel() {
        return color(SECONDARY_LABEL_LIGHT, SECONDARY_LABEL_DARK);
    }

    public static int clampBubbleRadius(int settingDp) {
        return Math.max(BUBBLE_RADIUS_MIN_DP, Math.min(BUBBLE_RADIUS_MAX_DP, settingDp));
    }

    public static int bubbleRadius(int settingDp) {
        return AndroidUtilities.dp(clampBubbleRadius(settingDp));
    }

    public static int bubbleMergedRadius(int settingDp) {
        return AndroidUtilities.dp(Math.min(BUBBLE_MERGED_RADIUS_DP, clampBubbleRadius(settingDp)));
    }

    public static int compactBubbleRadius(int settingDp) {
        return AndroidUtilities.dp(Math.min(BUBBLE_COMPACT_RADIUS_DP, clampBubbleRadius(settingDp)));
    }

    public static void applyTextSize(TextView view, float sizeSp) {
        if (view != null) {
            view.setTextSize(TypedValue.COMPLEX_UNIT_DIP, sizeSp);
        }
    }

    public static void applyTextStyle(TextView view, float sizeSp, int color, boolean bold) {
        if (view == null) {
            return;
        }
        view.setTextSize(TypedValue.COMPLEX_UNIT_DIP, sizeSp);
        if (color != 0) {
            view.setTextColor(color);
        }
        view.setTypeface(bold ? AndroidUtilities.bold() : null);
    }

    public static void applyTextPaint(Paint paint, float sizeSp, int color, boolean bold) {
        if (paint == null) {
            return;
        }
        paint.setTextSize(AndroidUtilities.dp(sizeSp));
        if (color != 0) {
            paint.setColor(color);
        }
        paint.setTypeface(bold ? AndroidUtilities.bold() : null);
    }

    public static int millis(float seconds) {
        return Math.max(1, Math.round(seconds * 1000f));
    }

    public static int navTransitionMillis() {
        return millis(NAV_TRANSITION_SECONDS);
    }

    public static int menuAnimationMillis() {
        return millis(MENU_ANIMATION_SECONDS);
    }

    public static int inputPanelMillis() {
        return millis(INPUT_PANEL_SECONDS);
    }

    public static int attachPanelMillis() {
        return millis(ATTACH_PANEL_SECONDS);
    }

    public static android.view.animation.Interpolator easeOut() {
        return CubicBezierInterpolator.EASE_OUT_QUINT;
    }

    public static android.view.animation.Interpolator easeInOut() {
        return CubicBezierInterpolator.EASE_BOTH;
    }

    public static android.view.animation.Interpolator spring() {
        return CubicBezierInterpolator.EASE_OUT_BACK;
    }

    public static RazGlassDrawable glass(float radiusDp) {
        return new RazGlassDrawable(AndroidUtilities.dp(radiusDp), AndroidUtilities.dp(0.5f));
    }

    public static RazGlassDrawable glassPill() {
        return new RazGlassDrawable(AndroidUtilities.dp(1000f), AndroidUtilities.dp(0.5f));
    }

    public static RazIosBubbleDrawable bubble(int color, boolean outgoing) {
        return new RazIosBubbleDrawable(color, outgoing);
    }

    public static void addRoundRect(Path path, RectF rect, float topLeft, float topRight, float bottomRight, float bottomLeft) {
        if (path == null || rect == null) {
            return;
        }
        final float limit = Math.min(rect.width(), rect.height()) / 2f;
        final float tl = Math.max(0f, Math.min(topLeft, limit));
        final float tr = Math.max(0f, Math.min(topRight, limit));
        final float br = Math.max(0f, Math.min(bottomRight, limit));
        final float bl = Math.max(0f, Math.min(bottomLeft, limit));
        path.addRoundRect(rect, new float[] { tl, tl, tr, tr, br, br, bl, bl }, Path.Direction.CW);
    }
}
''', encoding="utf-8")

    (ui_dir / "Components/RazIosBubbleDrawable.java").write_text(r'''package org.telegram.ui.Components;

import android.graphics.Canvas;
import android.graphics.ColorFilter;
import android.graphics.Outline;
import android.graphics.Paint;
import android.graphics.Path;
import android.graphics.PixelFormat;
import android.graphics.RectF;
import android.graphics.drawable.Drawable;

import org.telegram.messenger.AndroidUtilities;

/**
 * Reusable Telegram iOS bubble shape: clamped corner radius, 7pt merged corners for
 * grouped messages, 15pt compact media corners and an optional bottom tail.
 */
public class RazIosBubbleDrawable extends Drawable {
    public static final int TAIL_NONE = 0;
    public static final int TAIL_LEFT = 1;
    public static final int TAIL_RIGHT = 2;

    private final Paint fillPaint = new Paint(Paint.ANTI_ALIAS_FLAG);
    private final Paint strokePaint = new Paint(Paint.ANTI_ALIAS_FLAG);
    private final Path bodyPath = new Path();
    private final Path tailPath = new Path();
    private final RectF rect = new RectF();

    private float radius;
    private float mergedRadius;
    private float compactRadius;
    private boolean compact;
    private boolean attachedTop;
    private boolean attachedBottom;
    private int tail;
    private int alpha = 255;
    private float strokeWidth;

    public RazIosBubbleDrawable(int color, boolean outgoing) {
        this(color, outgoing ? TAIL_RIGHT : TAIL_LEFT);
    }

    public RazIosBubbleDrawable(int color, int tail) {
        this.tail = tail;
        fillPaint.setColor(color);
        strokePaint.setStyle(Paint.Style.STROKE);
        setBubbleRadius(RazIos.BUBBLE_RADIUS_DEFAULT_DP);
    }

    /** Applies the shared 8..16 bubble radius setting and its 7pt/15pt companions. */
    public RazIosBubbleDrawable setBubbleRadius(int settingDp) {
        radius = RazIos.bubbleRadius(settingDp);
        mergedRadius = RazIos.bubbleMergedRadius(settingDp);
        compactRadius = RazIos.compactBubbleRadius(settingDp);
        invalidateSelf();
        return this;
    }

    public RazIosBubbleDrawable setColor(int color) {
        fillPaint.setColor(color);
        fillPaint.setAlpha(alpha);
        invalidateSelf();
        return this;
    }

    public RazIosBubbleDrawable setStroke(int color, float widthDp) {
        strokeWidth = AndroidUtilities.dp(widthDp);
        strokePaint.setStrokeWidth(strokeWidth);
        strokePaint.setColor(color);
        strokePaint.setAlpha(alpha);
        invalidateSelf();
        return this;
    }

    public RazIosBubbleDrawable setTail(int tail) {
        this.tail = tail;
        invalidateSelf();
        return this;
    }

    public RazIosBubbleDrawable setCompact(boolean compact) {
        this.compact = compact;
        invalidateSelf();
        return this;
    }

    /** Marks corners that join adjacent bubbles in a group (7pt instead of the bubble radius). */
    public RazIosBubbleDrawable setAttached(boolean top, boolean bottom) {
        attachedTop = top;
        attachedBottom = bottom;
        invalidateSelf();
        return this;
    }

    private float tailWidth(float outer) {
        return Math.max(AndroidUtilities.dp(7f), outer * 0.45f);
    }

    private float tailHeight(float outer) {
        return Math.max(AndroidUtilities.dp(9f), outer * 0.6f);
    }

    @Override
    public void draw(Canvas canvas) {
        rect.set(getBounds());
        if (rect.width() <= 0f || rect.height() <= 0f) {
            return;
        }
        final float outer = compact ? compactRadius : radius;
        final float join = mergedRadius;
        final float tailW = tailWidth(outer);
        final float tailH = tailHeight(outer);
        final float inset = strokeWidth / 2f;
        final float left = rect.left + inset;
        final float top = rect.top + inset;
        final float right = rect.right - inset;
        final float bottom = rect.bottom - inset;
        final boolean hasTail = tail != TAIL_NONE && bottom - top > tailH * 2f;
        final float bodyBottom = hasTail ? bottom - tailH : bottom;
        rect.set(left, top, right, bodyBottom);
        bodyPath.reset();
        RazIos.addRoundRect(
                bodyPath,
                rect,
                attachedTop ? join : outer,
                attachedTop ? join : outer,
                attachedBottom ? join : outer,
                attachedBottom ? join : outer
        );
        if (hasTail) {
            tailPath.reset();
            if (tail == TAIL_RIGHT) {
                float base = right - outer;
                tailPath.moveTo(base, bodyBottom);
                tailPath.cubicTo(base + tailW * 0.25f, bodyBottom + tailH * 0.25f, right + tailW * 0.55f, bottom - tailH * 0.15f, right + tailW, bottom);
                tailPath.cubicTo(right - tailW * 0.05f, bottom - tailH * 0.2f, right - outer * 0.45f, bodyBottom + tailH * 0.55f, base, bodyBottom);
                tailPath.close();
            } else {
                float base = left + outer;
                tailPath.moveTo(base, bodyBottom);
                tailPath.cubicTo(base - tailW * 0.25f, bodyBottom + tailH * 0.25f, left - tailW * 0.55f, bottom - tailH * 0.15f, left - tailW, bottom);
                tailPath.cubicTo(left + tailW * 0.05f, bottom - tailH * 0.2f, left + outer * 0.45f, bodyBottom + tailH * 0.55f, base, bodyBottom);
                tailPath.close();
            }
            if (strokeWidth > 0f) {
                canvas.drawPath(tailPath, strokePaint);
            }
            canvas.drawPath(tailPath, fillPaint);
        }
        canvas.drawPath(bodyPath, fillPaint);
        if (strokeWidth > 0f) {
            canvas.drawPath(bodyPath, strokePaint);
        }
    }

    @Override
    public void getOutline(Outline outline) {
        rect.set(getBounds());
        if (rect.width() <= 0f || rect.height() <= 0f) {
            outline.setEmpty();
            return;
        }
        final float outer = compact ? compactRadius : radius;
        final boolean hasTail = tail != TAIL_NONE;
        final float bottom = hasTail ? rect.bottom - tailHeight(outer) : rect.bottom;
        outline.setRoundRect(Math.round(rect.left), Math.round(rect.top), Math.round(rect.right), Math.round(bottom), outer);
    }

    @Override
    public void setAlpha(int alpha) {
        this.alpha = alpha;
        fillPaint.setAlpha(alpha);
        strokePaint.setAlpha(alpha);
        invalidateSelf();
    }

    @Override
    public int getAlpha() {
        return alpha;
    }

    @Override
    public void setColorFilter(ColorFilter colorFilter) {
        fillPaint.setColorFilter(colorFilter);
        strokePaint.setColorFilter(colorFilter);
        invalidateSelf();
    }

    @Override
    public int getOpacity() {
        return PixelFormat.TRANSLUCENT;
    }
}
''', encoding="utf-8")

    (messenger_dir / "RazConfig.java").write_text('''package org.telegram.messenger;

import android.content.Context;
import android.content.SharedPreferences;
import org.telegram.tgnet.TLRPC;

public final class RazConfig {
    private RazConfig() {
    }

    public static final String[] KEYS = new String[] {
            "local_premium",
            "disable_logging",
            "hide_online",
            "hide_typing",
            "hide_seen",
            "hide_story_read",
            "hide_phone",
            "disable_stories",
            "reveal_spoilers",
            "show_seconds",
            "disable_number_rounding",
            "hide_pinned",
            "hide_ads",
            "hide_proxy_sponsor",
            "hide_new_chat",
            "always_show_proxy",
            "always_show_downloads",
            "disable_channel_swipe",
            "disable_profile_swipe",
            "disable_next_channel",
            "remove_saving_restriction",
            "download_boost",
            "upload_boost",
            "show_msg_id",
            "show_file_size",
            "save_secret_media",
            "voice_as_music",
            "prevent_media_deletion",
            "mutual_badge",
            "show_profile_id_dc",
            "copy_attribution",
            "save_protected_stories",
            "local_unlimited_pins",
            "message_filters",
            "custom_calendar",
            "liquid_glass",
            "settings_backup",
            "translator_online",
            "deleted_vault",
            "keep_deleted_messages",
            "auto_translate_inline",
            "track_profile_changes",
            "track_account_all"
    };

    public static final String[] TITLES = new String[] {
            "Local Telegram Premium",
            "Disable app logging",
            "Hide online status",
            "Hide typing indicator",
            "Hide seen status",
            "Hide story view status",
            "Hide phone number",
            "Disable stories",
            "Auto reveal spoilers",
            "Show time seconds",
            "Disable number rounding",
            "Hide pinned messages banner",
            "Hide sponsored ads",
            "Hide proxy sponsor",
            "Hide new chat button",
            "Always show proxy button",
            "Always show downloads button",
            "Disable channel swipe back",
            "Disable profile swipe back",
            "Disable next channel swipe",
            "Remove saving restrictions",
            "Download speed boost",
            "Upload speed boost",
            "Show message ID",
            "Show media file size",
            "Save secret media",
            "Save voice as music",
            "Prevent media deletion",
            "Mutual contact badge",
            "Show ID and DC in profile",
            "Copy attribution",
            "Save protected stories",
            "Local unlimited pinned chats",
            "Message filters (keyword)",
            "Custom Jalali calendar",
            "Liquid glass navigation",
            "Settings backup and restore",
            "Online translator provider",
            "Deleted messages and edit history vault",
            "Keep deleted messages in chat",
            "Auto translate foreign messages inline",
            "Profile change tracker",
            "Track all account deletes and history clears"
    };

    public static final boolean[] DEFAULTS = new boolean[] {
            true, true, true, true, true, true, true, true, true, true, true, true,
            true, true, true, true, true, true, true, true, true, true, true,
            true, true, true, true, false, true, true, true,             true, true, true, true, true, true, false, true, true,
            true, true, true
    };

    private static SharedPreferences prefs() {
        return ApplicationLoader.applicationContext.getSharedPreferences("raz_settings", Context.MODE_PRIVATE);
    }

    public static boolean getBool(String key, boolean defaultValue) {
        try {
            return prefs().getBoolean(key, defaultValue);
        } catch (Throwable error) {
            return defaultValue;
        }
    }

    public static void setBool(String key, boolean value) {
        prefs().edit().putBoolean(key, value).apply();
    }

    public static String getFilterKeywords() {
        try {
            return prefs().getString("filter_keywords", "");
        } catch (Throwable error) {
            return "";
        }
    }

    public static void setFilterKeywords(String value) {
        prefs().edit().putString("filter_keywords", value == null ? "" : value).apply();
    }

    public static CharSequence filterMessageText(CharSequence text) {
        if (text == null || !getBool("message_filters", true)) {
            return text;
        }
        String raw = getFilterKeywords();
        if (raw == null || raw.trim().isEmpty()) {
            return text;
        }
        String lower = text.toString().toLowerCase();
        for (String keyword : raw.split(",")) {
            String clean = keyword.trim();
            if (clean.isEmpty()) {
                continue;
            }
            if (clean.length() > 2 && clean.startsWith("/") && clean.endsWith("/")) {
                try {
                    if (java.util.regex.Pattern.compile(clean.substring(1, clean.length() - 1), java.util.regex.Pattern.CASE_INSENSITIVE | java.util.regex.Pattern.DOTALL).matcher(text).find()) {
                        return "[filtered]";
                    }
                    continue;
                } catch (Throwable ignored) {
                }
            }
            if (lower.contains(clean.toLowerCase())) {
                return "[filtered]";
            }
        }
        return text;
    }

    public static String mediaSizeSuffix(TLRPC.Message message) {
        if (message == null || message.media == null || !getBool("show_file_size", true)) {
            return null;
        }
        long size = 0;
        try {
            if (message.media.document != null) {
                size = message.media.document.size;
            } else if (message.media.photo != null && message.media.photo.sizes != null) {
                for (TLRPC.PhotoSize photoSize : message.media.photo.sizes) {
                    if (photoSize != null && photoSize.size > size) {
                        size = photoSize.size;
                    }
                }
            }
        } catch (Throwable ignored) {
            return null;
        }
        if (size <= 0) {
            return null;
        }
        if (size >= 1024L * 1024L) {
            return String.format(java.util.Locale.US, "%.1f MB", size / (1024.0 * 1024.0));
        }
        if (size >= 1024L) {
            return String.format(java.util.Locale.US, "%.1f KB", size / 1024.0);
        }
        return size + " B";
    }

    public static String getString(String key, String defaultValue) {
        try {
            return prefs().getString(key, defaultValue);
        } catch (Throwable error) {
            return defaultValue;
        }
    }

    public static void setString(String key, String value) {
        prefs().edit().putString(key, value == null ? "" : value).apply();
    }

    public static String getCalendarType() {
        return getString("calendar_type", "jalali");
    }

    public static String todayHijri() {
        try {
            java.util.Calendar cal = java.util.Calendar.getInstance();
            int gy = cal.get(java.util.Calendar.YEAR);
            int gm = cal.get(java.util.Calendar.MONTH) + 1;
            int gd = cal.get(java.util.Calendar.DAY_OF_MONTH);
            int jd = gregorianToJdn(gy, gm, gd);
            int l = jd - 1948440 + 10632;
            int n = (l - 1) / 10631;
            l = l - 10631 * n + 354;
            int j = ((10985 - l) / 5316) * ((50 * l) / 17719) + (l / 5670) * ((43 * l) / 15238);
            l = l - ((30 - j) / 15) * ((17719 * j) / 50) - (j / 16) * ((15238 * j) / 43) + 29;
            int month = (24 * l) / 709;
            int day = l - (709 * month) / 24;
            int year = 30 * n + j - 30;
            return year + "/" + month + "/" + day;
        } catch (Throwable error) {
            return "";
        }
    }

    private static int gregorianToJdn(int y, int m, int d) {
        int a = (14 - m) / 12;
        int yy = y + 4800 - a;
        int mm = m + 12 * a - 3;
        return d + (153 * mm + 2) / 5 + 365 * yy + yy / 4 - yy / 100 + yy / 400 - 32045;
    }

    public static String todayJalali() {
        try {
            java.util.Calendar cal = java.util.Calendar.getInstance();
            int gy = cal.get(java.util.Calendar.YEAR);
            int gm = cal.get(java.util.Calendar.MONTH) + 1;
            int gd = cal.get(java.util.Calendar.DAY_OF_MONTH);
            int[] gDays = {0, 31, 59, 90, 120, 151, 181, 212, 243, 273, 304, 334};
            int gy2 = gm > 2 ? gy + 1 : gy;
            int days = 355666 + (365 * gy) + ((gy2 + 3) / 4) - ((gy2 + 99) / 100) + ((gy2 + 399) / 400) + gd + gDays[gm - 1];
            int jy = -1595 + (33 * (days / 12053));
            days %= 12053;
            jy += 4 * (days / 1461);
            days %= 1461;
            if (days > 365) {
                jy += (days - 1) / 365;
                days = (days - 1) % 365;
            }
            int jm;
            int jd;
            if (days < 186) {
                jm = 1 + days / 31;
                jd = 1 + days % 31;
            } else {
                jm = 7 + (days - 186) / 30;
                jd = 1 + (days - 186) % 30;
            }
            return jy + "/" + jm + "/" + jd;
        } catch (Throwable error) {
            return "";
        }
    }

    public static String todayCalendar() {
        String type = getCalendarType();
        if ("gregorian".equals(type)) {
            java.util.Calendar cal = java.util.Calendar.getInstance();
            return cal.get(java.util.Calendar.YEAR) + "/" + (cal.get(java.util.Calendar.MONTH) + 1) + "/" + cal.get(java.util.Calendar.DAY_OF_MONTH);
        }
        if ("hijri".equals(type)) {
            return todayHijri() + " AH";
        }
        return todayJalali() + " SH";
    }

    public static String nextCalendarType() {
        String type = getCalendarType();
        if ("jalali".equals(type)) {
            setString("calendar_type", "hijri");
            return "Hijri";
        }
        if ("hijri".equals(type)) {
            setString("calendar_type", "gregorian");
            return "Gregorian";
        }
        setString("calendar_type", "jalali");
        return "Jalali";
    }

    private static final String[] JALALI_MONTHS = new String[]{"فروردین", "اردیبهشت", "خرداد", "تیر", "مرداد", "شهریور", "مهر", "آبان", "آذر", "دی", "بهمن", "اسفند"};
    private static final String[] HIJRI_MONTHS = new String[]{"محرم", "صفر", "ربیع‌الاول", "ربیع‌الثانی", "جمادی‌الاول", "جمادی‌الثانی", "رجب", "شعبان", "رمضان", "شوال", "ذی‌القعده", "ذی‌الحجه"};

    private static int[] toJalali(int gy, int gm, int gd) {
        int[] gDays = {0, 31, 59, 90, 120, 151, 181, 212, 243, 273, 304, 334};
        int gy2 = gm > 2 ? gy + 1 : gy;
        int days = 355666 + (365 * gy) + ((gy2 + 3) / 4) - ((gy2 + 99) / 100) + ((gy2 + 399) / 400) + gd + gDays[gm - 1];
        int jy = -1595 + (33 * (days / 12053));
        days %= 12053;
        jy += 4 * (days / 1461);
        days %= 1461;
        if (days > 365) {
            jy += (days - 1) / 365;
            days = (days - 1) % 365;
        }
        int jm;
        int jd;
        if (days < 186) {
            jm = 1 + days / 31;
            jd = 1 + days % 31;
        } else {
            jm = 7 + (days - 186) / 30;
            jd = 1 + (days - 186) % 30;
        }
        return new int[]{jy, jm, jd};
    }

    private static int[] toHijri(int gy, int gm, int gd) {
        int jd = gregorianToJdn(gy, gm, gd);
        int l = jd - 1948440 + 10632;
        int n = (l - 1) / 10631;
        l = l - 10631 * n + 354;
        int j = ((10985 - l) / 5316) * ((50 * l) / 17719) + (l / 5670) * ((43 * l) / 15238);
        l = l - ((30 - j) / 15) * ((17719 * j) / 50) - (j / 16) * ((15238 * j) / 43) + 29;
        int month = (24 * l) / 709;
        int day = l - (709 * month) / 24;
        int year = 30 * n + j - 30;
        return new int[]{year, month, day};
    }

    private static int[] dateParts(String type, java.util.Calendar cal) {
        int gy = cal.get(java.util.Calendar.YEAR);
        int gm = cal.get(java.util.Calendar.MONTH) + 1;
        int gd = cal.get(java.util.Calendar.DAY_OF_MONTH);
        if ("hijri".equals(type)) {
            return toHijri(gy, gm, gd);
        }
        return toJalali(gy, gm, gd);
    }

    private static String monthName(String type, int month) {
        String[] names = "hijri".equals(type) ? HIJRI_MONTHS : JALALI_MONTHS;
        if (month < 1 || month > 12) {
            return String.valueOf(month);
        }
        return names[month - 1];
    }

    public static boolean customCalendarActive() {
        if (!getBool("custom_calendar", true)) {
            return false;
        }
        return !"gregorian".equals(getCalendarType());
    }

    public static String formatCalendarPattern(String pattern, long millis) {
        if (!customCalendarActive() || pattern == null || pattern.isEmpty()) {
            return null;
        }
        boolean hasDate = false;
        for (int i = 0; i < pattern.length(); i++) {
            char c = pattern.charAt(i);
            if (c == '\\'') {
                i++;
                continue;
            }
            if (c == 'y' || c == 'M' || c == 'd') {
                hasDate = true;
                break;
            }
        }
        if (!hasDate) {
            return null;
        }
        try {
            String type = getCalendarType();
            java.util.Calendar cal = java.util.Calendar.getInstance();
            cal.setTimeInMillis(millis);
            int[] p = dateParts(type, cal);
            String month = monthName(type, p[1]);
            StringBuilder out = new StringBuilder();
            boolean quoted = false;
            for (int i = 0; i < pattern.length();) {
                char c = pattern.charAt(i);
                if (c == '\\'') {
                    quoted = !quoted;
                    out.append(c);
                    i++;
                    continue;
                }
                if (!quoted && (c == 'y' || c == 'M' || c == 'd')) {
                    int j = i;
                    while (j < pattern.length() && pattern.charAt(j) == c) {
                        j++;
                    }
                    int count = j - i;
                    if (c == 'y') {
                        if (count <= 2) {
                            out.append(String.format(java.util.Locale.US, "%02d", p[0] % 100));
                        } else {
                            out.append(p[0]);
                        }
                    } else if (c == 'M') {
                        if (count >= 3) {
                            out.append('\\'').append(month).append('\\'');
                        } else if (count == 2) {
                            out.append(String.format(java.util.Locale.US, "%02d", p[1]));
                        } else {
                            out.append(p[1]);
                        }
                    } else {
                        if (count >= 2) {
                            out.append(String.format(java.util.Locale.US, "%02d", p[2]));
                        } else {
                            out.append(p[2]);
                        }
                    }
                    i = j;
                } else {
                    out.append(c);
                    i++;
                }
            }
            return new java.text.SimpleDateFormat(out.toString(), java.util.Locale.getDefault()).format(new java.util.Date(millis));
        } catch (Throwable error) {
            return null;
        }
    }

    public static String formatCalendarChatDate(long dateSeconds, boolean checkYear) {
        if (!customCalendarActive()) {
            return null;
        }
        try {
            String type = getCalendarType();
            java.util.Calendar cal = java.util.Calendar.getInstance();
            cal.setTimeInMillis(dateSeconds * 1000L);
            java.util.Calendar now = java.util.Calendar.getInstance();
            int[] p = dateParts(type, cal);
            int[] today = dateParts(type, now);
            String result = p[2] + " " + monthName(type, p[1]);
            if (p[0] != today[0]) {
                result = result + " " + p[0];
            }
            return result;
        } catch (Throwable error) {
            return null;
        }
    }

    public static String formatCalendarListDate(long dateSeconds) {
        if (!customCalendarActive()) {
            return null;
        }
        try {
            String type = getCalendarType();
            java.util.Calendar now = java.util.Calendar.getInstance();
            java.util.Calendar cal = java.util.Calendar.getInstance();
            cal.setTimeInMillis(dateSeconds * 1000L);
            long diff = System.currentTimeMillis() - dateSeconds * 1000L;
            int dayDiff = cal.get(java.util.Calendar.DAY_OF_YEAR) - now.get(java.util.Calendar.DAY_OF_YEAR);
            if (cal.get(java.util.Calendar.YEAR) == now.get(java.util.Calendar.YEAR) && (dayDiff == 0 || dayDiff == -1 && diff < 8L * 60L * 60L * 1000L)) {
                return LocaleController.getInstance().getFormatterDay().format(new java.util.Date(dateSeconds * 1000L));
            }
            int[] p = dateParts(type, cal);
            int[] today = dateParts(type, now);
            String result = p[2] + " " + monthName(type, p[1]);
            if (p[0] != today[0]) {
                result = result + " " + p[0];
            }
            return result;
        } catch (Throwable error) {
            return null;
        }
    }

    public static String formatCalendarShortDate(long dateSeconds, boolean withToday, boolean small) {
        if (!customCalendarActive()) {
            return null;
        }
        try {
            String type = getCalendarType();
            java.util.Calendar now = java.util.Calendar.getInstance();
            java.util.Calendar cal = java.util.Calendar.getInstance();
            cal.setTimeInMillis(dateSeconds * 1000L);
            boolean sameYear = cal.get(java.util.Calendar.YEAR) == now.get(java.util.Calendar.YEAR);
            if (sameYear && cal.get(java.util.Calendar.DAY_OF_YEAR) == now.get(java.util.Calendar.DAY_OF_YEAR)) {
                if (withToday) {
                    return LocaleController.getString(R.string.ShortToday);
                }
                return LocaleController.getInstance().getFormatterDay().format(new java.util.Date(dateSeconds * 1000L));
            }
            if (sameYear && cal.get(java.util.Calendar.DAY_OF_YEAR) + 1 == now.get(java.util.Calendar.DAY_OF_YEAR)) {
                return LocaleController.getString("Yesterday", R.string.Yesterday);
            }
            int[] p = dateParts(type, cal);
            int[] today = dateParts(type, now);
            String result = p[2] + " " + monthName(type, p[1]);
            if (!small && p[0] != today[0]) {
                result = result + " " + p[0];
            }
            return result;
        } catch (Throwable error) {
            return null;
        }
    }

    private static final java.util.HashSet<Long> razAutoTranslateDialogs = new java.util.HashSet<>();

    public static boolean shouldAutoTranslate(long dialogId) {
        if (!getBool("auto_translate_inline", true) || dialogId == 0) {
            return false;
        }
        return razAutoTranslateDialogs.add(dialogId);
    }

    public static java.util.Map<String, ?> allPrefs() {
        try {
            return prefs().getAll();
        } catch (Throwable error) {
            return new java.util.HashMap<String, Object>();
        }
    }

    public static String getTranslatorProvider() {
        return getString("translator_provider", "google");
    }

    public static String getTranslatorKey(String provider) {
        return getString("translator_key_" + provider, "");
    }

    public static String exportJson() {
        org.json.JSONObject json = new org.json.JSONObject();
        try {
            java.util.Map<String, ?> all = prefs().getAll();
            for (java.util.Map.Entry<String, ?> entry : all.entrySet()) {
                json.put(entry.getKey(), entry.getValue());
            }
        } catch (Throwable ignored) {
        }
        return json.toString();
    }

    public static boolean importJson(String raw) {
        try {
            org.json.JSONObject json = new org.json.JSONObject(raw);
            android.content.SharedPreferences.Editor editor = prefs().edit();
            java.util.Iterator<String> keys = json.keys();
            while (keys.hasNext()) {
                String key = keys.next();
                Object value = json.opt(key);
                if (value instanceof Boolean) {
                    editor.putBoolean(key, (Boolean) value);
                } else if (value instanceof String) {
                    editor.putString(key, (String) value);
                } else if (value instanceof Number) {
                    editor.putInt(key, ((Number) value).intValue());
                }
            }
            editor.apply();
            return true;
        } catch (Throwable error) {
            return false;
        }
    }
}
''', encoding="utf-8")

    (messenger_dir / "RazDateFormatter.java").write_text('''package org.telegram.messenger;

import org.telegram.messenger.time.FastDateFormat;

import java.text.FieldPosition;
import java.util.Calendar;
import java.util.Date;
import java.util.Locale;
import java.util.TimeZone;

public class RazDateFormatter extends FastDateFormat {
    private final String razPattern;
    private final FastDateFormat razFallback;

    public RazDateFormatter(String pattern, Locale locale) {
        super(pattern, TimeZone.getDefault(), locale);
        this.razPattern = pattern;
        this.razFallback = FastDateFormat.getInstance(pattern, locale);
    }

    private String convert(long millis) {
        String converted = RazConfig.formatCalendarPattern(razPattern, millis);
        return converted != null ? converted : razFallback.format(millis);
    }

    private String convert(Date date) {
        if (date == null) {
            return null;
        }
        return convert(date.getTime());
    }

    @Override
    public String format(long millis) {
        return convert(millis);
    }

    @Override
    public String format(Date date) {
        return convert(date);
    }

    @Override
    public String format(Calendar calendar) {
        if (calendar == null) {
            return null;
        }
        return convert(calendar.getTimeInMillis());
    }

    @Override
    public StringBuffer format(long millis, StringBuffer buf) {
        return buf.append(convert(millis));
    }

    @Override
    public StringBuffer format(Date date, StringBuffer buf) {
        if (date == null) {
            return buf;
        }
        return buf.append(convert(date.getTime()));
    }

    @Override
    public StringBuffer format(Calendar calendar, StringBuffer buf) {
        if (calendar == null) {
            return buf;
        }
        return buf.append(convert(calendar.getTimeInMillis()));
    }

    @Override
    public StringBuffer format(Object obj, StringBuffer toAppendTo, FieldPosition pos) {
        if (obj instanceof Date) {
            return format((Date) obj, toAppendTo);
        }
        if (obj instanceof Number) {
            return format(((Number) obj).longValue(), toAppendTo);
        }
        if (obj instanceof Calendar) {
            return format((Calendar) obj, toAppendTo);
        }
        return razFallback.format(obj, toAppendTo, pos);
    }
}
''', encoding="utf-8")

    (ui_dir / "RazSettingsActivity.java").write_text('''package org.telegram.ui;

import android.content.Context;
import android.util.TypedValue;
import android.view.View;
import android.widget.FrameLayout;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.Switch;
import android.widget.TextView;

import org.telegram.messenger.AndroidUtilities;
import org.telegram.messenger.R;
import org.telegram.messenger.RazConfig;
import org.telegram.ui.ActionBar.ActionBar;
import org.telegram.ui.ActionBar.BaseFragment;
import org.telegram.ui.ActionBar.Theme;
import org.telegram.ui.Components.LayoutHelper;

public class RazSettingsActivity extends BaseFragment {

    @Override
    public boolean onFragmentCreate() {
        if (org.telegram.messenger.RazLock.needsSettingsUnlock()) {
            AndroidUtilities.runOnUIThread(() -> {
                if (org.telegram.ui.LaunchActivity.instance == null) {
                    return;
                }
                org.telegram.messenger.RazLock.promptUnlock(org.telegram.ui.LaunchActivity.instance, 0L,
                    () -> AndroidUtilities.runOnUIThread(() -> {
                        if (org.telegram.ui.LaunchActivity.instance != null) {
                            org.telegram.ui.LaunchActivity.instance.presentFragment(new RazSettingsActivity());
                        }
                    }), null);
            });
            return false;
        }
        return super.onFragmentCreate();
    }

    @Override
    public View createView(Context context) {
        actionBar.setBackButtonImage(R.drawable.ic_ab_back);
        actionBar.setAllowOverlayTitle(true);
        actionBar.setTitle("RAZ Settings");
        actionBar.setActionBarMenuOnItemClick(new ActionBar.ActionBarMenuOnItemClick() {
            @Override
            public void onItemClick(int id) {
                if (id == -1) {
                    finishFragment();
                }
            }
        });

        ScrollView scrollView = new ScrollView(context);
        scrollView.setBackgroundColor(Theme.getColor(Theme.key_windowBackgroundGray));

        LinearLayout list = new LinearLayout(context);
        list.setOrientation(LinearLayout.VERTICAL);
        int padding = AndroidUtilities.dp(16);
        list.setPadding(padding, padding, padding, padding);
        scrollView.addView(list, new FrameLayout.LayoutParams(LayoutHelper.MATCH_PARENT, LayoutHelper.WRAP_CONTENT));

        for (int i = 0; i < RazConfig.KEYS.length; i++) {
            final String key = RazConfig.KEYS[i];
            final boolean defaultValue = RazConfig.DEFAULTS[i];

            LinearLayout row = new LinearLayout(context);
            row.setOrientation(LinearLayout.HORIZONTAL);
            row.setPadding(0, AndroidUtilities.dp(12), 0, AndroidUtilities.dp(12));

            TextView title = new TextView(context);
            title.setText(RazConfig.TITLES[i]);
            title.setTextSize(TypedValue.COMPLEX_UNIT_DIP, 16);
            title.setTextColor(Theme.getColor(Theme.key_windowBackgroundWhiteBlackText));
            row.addView(title, new LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f));

            Switch toggle = new Switch(context);
            toggle.setChecked(RazConfig.getBool(key, defaultValue));
            toggle.setOnCheckedChangeListener((buttonView, isChecked) -> RazConfig.setBool(key, isChecked));
            row.addView(toggle);

            list.addView(row, new LinearLayout.LayoutParams(LayoutHelper.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT));
        }

        fragmentView = scrollView;
        return fragmentView;
    }
}
''', encoding="utf-8")

    # Add RAZ Settings entry to the main settings screen.
    settings_path = ui_dir / "SettingsActivity.java"
    settings_source = settings_path.read_text(encoding="utf-8")
    settings_source = one(
        r'(        items\.add\(UItem\.asHeader\(getString\(R\.string\.SettingsHelp\)\)\);\n)',
        '        items.add(UItem.asHeader("RAZ"));\n'
        '        items.add(SettingCell.Factory.of(99, 0xFF0A84FF, 0xFF0A84FF, R.drawable.settings_premium, "RAZ Settings", "Privacy, media and UI options"));\n'
        '        items.add(UItem.asShadow(null));\n'
        r'\1',
        settings_source,
        "RAZ settings entry",
    )
    settings_source = one(
        r'(            case 11:\n                presentSettingFragment\(new PremiumPreviewFragment\("settings"\)\);\n                break;\n)',
        '            case 99:\n                presentSettingFragment(new RazSettingsActivity());\n                break;\n'
        r'\1',
        settings_source,
        "RAZ settings click handler",
    )
    # Hide the account phone number in the settings header when requested.
    settings_source = settings_source.replace(
        '        if (user != null) {\n            sb.append(PhoneFormat.getInstance().format("+" + user.phone));\n        }',
        '        if (user != null && !org.telegram.messenger.RazConfig.getBool("hide_phone", true)) {\n            sb.append(PhoneFormat.getInstance().format("+" + user.phone));\n        }',
        1,
    )
    settings_path.write_text(settings_source, encoding="utf-8")

    # Local Telegram Premium unlock.
    user_config_path = messenger_dir / "UserConfig.java"
    user_config = user_config_path.read_text(encoding="utf-8")
    user_config = one(
        r'    public boolean isPremium\(\) \{\n',
        '    public boolean isPremium() {\n'
        '        if (RazConfig.getBool("local_premium", true)) {\n'
        '            return true;\n'
        '        }\n',
        user_config,
        "UserConfig.isPremium",
    )
    user_config_path.write_text(user_config, encoding="utf-8")

    # Disable app logging.
    file_log_path = messenger_dir / "FileLog.java"
    file_log = file_log_path.read_text(encoding="utf-8")
    for signature in (
        r'public static void e\(final String message, final Throwable exception\) \{\n',
        r'public static void e\(final String message\) \{\n',
        r'public static void e\(final Throwable e\) \{\n',
        r'public static void e\(final Throwable e, boolean logToAppCenter\) \{\n',
        r'public static void d\(final String message\) \{\n',
        r'public static void w\(final String message\) \{\n',
    ):
        file_log, count = re.subn(
            signature,
            lambda match: match.group(0) + '        if (RazConfig.getBool("disable_logging", true)) {\n            return;\n        }\n',
            file_log,
            count=1,
        )
        if count != 1:
            raise RuntimeError("Could not patch FileLog method: " + signature)
    file_log_path.write_text(file_log, encoding="utf-8")

    messages_controller_path = messenger_dir / "MessagesController.java"
    messages_controller = messages_controller_path.read_text(encoding="utf-8")

    # Hide seen status: suppress outgoing read receipts while keeping local unread state.
    messages_controller = one(
        r'(    private void completeReadTask\(ReadTask task\) \{\n)',
        r'\1        if (RazConfig.getBool("hide_seen", true)) {\n            return;\n        }\n',
        messages_controller,
        "MessagesController.completeReadTask",
    )

    # Hide seen status for mentions, reactions and poll votes too.
    messages_controller = one(
        r'(        TLRPC\.TL_messages_readMentions req = new TLRPC\.TL_messages_readMentions\(\);\n        req\.peer = getInputPeer\(dialogId\);\n        if \(topicId != 0\) \{\n            req\.top_msg_id = \(int\) topicId;\n            req\.flags \|= 1;\n        \}\n        getConnectionsManager\(\)\.sendRequest\(req, null\);)',
        '        TLRPC.TL_messages_readMentions req = new TLRPC.TL_messages_readMentions();\n'
        '        req.peer = getInputPeer(dialogId);\n'
        '        if (topicId != 0) {\n'
        '            req.top_msg_id = (int) topicId;\n'
        '            req.flags |= 1;\n'
        '        }\n'
        '        if (!RazConfig.getBool("hide_seen", true)) {\n'
        '            getConnectionsManager().sendRequest(req, null);\n'
        '        }',
        messages_controller,
        "MessagesController readMentions hide",
    )
    messages_controller = one(
        r'(        TLRPC\.TL_messages_readReactions req = new TLRPC\.TL_messages_readReactions\(\);\n        req\.peer = getInputPeer\(dialogId\);\n\n        if \(topicId != 0\) \{\n            if \(isMonoForum\(dialogId\)\) \{\n                req\.saved_peer_id = getInputPeer\(topicId\);\n                req\.flags \|= 2;\n            \} else \{\n                req\.top_msg_id = \(int\) topicId;\n                req\.flags \|= 1;\n            \}\n        \}\n        getConnectionsManager\(\)\.sendRequest\(req, \(response, error\) -> \{\n\n        \}\);)',
        '        TLRPC.TL_messages_readReactions req = new TLRPC.TL_messages_readReactions();\n'
        '        req.peer = getInputPeer(dialogId);\n'
        '        if (topicId != 0) {\n'
        '            if (isMonoForum(dialogId)) {\n'
        '                req.saved_peer_id = getInputPeer(topicId);\n'
        '                req.flags |= 2;\n'
        '            } else {\n'
        '                req.top_msg_id = (int) topicId;\n'
        '                req.flags |= 1;\n'
        '            }\n'
        '        }\n'
        '        if (!RazConfig.getBool("hide_seen", true)) {\n'
        '            getConnectionsManager().sendRequest(req, (response, error) -> {\n'
        '            });\n'
        '        }',
        messages_controller,
        "MessagesController readReactions hide",
    )
    messages_controller = one(
        r'(        TLRPC\.TL_messages_readPollVotes req = new TLRPC\.TL_messages_readPollVotes\(\);\n        req\.peer = getInputPeer\(dialogId\);\n\n        if \(topicId != 0\) \{\n            if \(isMonoForum\(dialogId\)\) \{\n                //req\.saved_peer_id = getInputPeer\(topicId\);\n                //req\.flags \|= 2;\n            \} else \{\n                req\.top_msg_id = \(int\) topicId;\n                req\.flags \|= 1;\n            \}\n        \}\n        getConnectionsManager\(\)\.sendRequest\(req, \(response, error\) -> \{\}\);)',
        '        TLRPC.TL_messages_readPollVotes req = new TLRPC.TL_messages_readPollVotes();\n'
        '        req.peer = getInputPeer(dialogId);\n'
        '        if (topicId != 0) {\n'
        '            if (isMonoForum(dialogId)) {\n'
        '            } else {\n'
        '                req.top_msg_id = (int) topicId;\n'
        '                req.flags |= 1;\n'
        '            }\n'
        '        }\n'
        '        if (!RazConfig.getBool("hide_seen", true)) {\n'
        '            getConnectionsManager().sendRequest(req, (response, error) -> {});\n'
        '        }',
        messages_controller,
        "MessagesController readPollVotes hide",
    )

    # Hide typing indicator.
    messages_controller = one(
        r'(    public boolean sendTyping\(long dialogId, long threadMsgId, int action, String emojicon, int classGuid\) \{\n)',
        r'\1        if (RazConfig.getBool("hide_typing", true)) {\n            return false;\n        }\n',
        messages_controller,
        "MessagesController.sendTyping",
    )

    # Hide online status: never report the account as online.
    messages_controller = one(
        r'if \(!ignoreSetOnline && getConnectionsManager\(\)\.getPauseTime\(\) == 0 && ApplicationLoader\.isScreenOn && !ApplicationLoader\.mainInterfacePausedStageQueue\)',
        'if (!ignoreSetOnline && !RazConfig.getBool("hide_online", true) && getConnectionsManager().getPauseTime() == 0 && ApplicationLoader.isScreenOn && !ApplicationLoader.mainInterfacePausedStageQueue)',
        messages_controller,
        "MessagesController online status",
    )

    # Disable stories UI.
    messages_controller = one(
        r'(    public boolean storiesEnabled\(\) \{\n)',
        r'\1        if (RazConfig.getBool("disable_stories", true)) {\n            return false;\n        }\n',
        messages_controller,
        "MessagesController.storiesEnabled",
    )

    # Hide sponsored ads.
    messages_controller = one(
        r'(    public SponsoredMessagesInfo getSponsoredMessages\(long dialogId\) \{\n)',
        r'\1        if (RazConfig.getBool("hide_ads", true)) {\n            return null;\n        }\n',
        messages_controller,
        "MessagesController.getSponsoredMessages",
    )

    # Hide proxy sponsor dialog.
    messages_controller = one(
        r'(    private void checkPromoInfoInternal\(boolean reset\) \{\n)',
        r'\1        if (RazConfig.getBool("hide_proxy_sponsor", true)) {\n            removePromoDialog();\n            return;\n        }\n',
        messages_controller,
        "MessagesController.checkPromoInfoInternal",
    )

    # Remove content saving/forwarding restrictions.
    messages_controller = one(
        r'(    public boolean isChatNoForwards\(TLRPC\.Chat chat\) \{\n)',
        r'\1        if (RazConfig.getBool("remove_saving_restriction", true)) {\n            return false;\n        }\n',
        messages_controller,
        "MessagesController.isChatNoForwards",
    )
    messages_controller = one(
        r'(    public boolean isUserNoForwards\(TLRPC\.UserFull userFull\) \{\n)',
        r'\1        if (RazConfig.getBool("remove_saving_restriction", true)) {\n            return false;\n        }\n',
        messages_controller,
        "MessagesController.isUserNoForwards",
    )
    messages_controller_path.write_text(messages_controller, encoding="utf-8")

    # Hide story view receipts.
    stories_controller_path = ui_dir / "Stories/StoriesController.java"
    stories_controller = stories_controller_path.read_text(encoding="utf-8")
    stories_controller = one(
        r'            ConnectionsManager\.getInstance\(currentAccount\)\.sendRequest\(req, null\);\n            NotificationCenter\.getInstance\(currentAccount\)\.postNotificationName\(NotificationCenter\.storiesReadUpdated\);',
        '            if (!org.telegram.messenger.RazConfig.getBool("hide_story_read", true)) {\n'
        '                ConnectionsManager.getInstance(currentAccount).sendRequest(req, null);\n'
        '            }\n'
        '            NotificationCenter.getInstance(currentAccount).postNotificationName(NotificationCenter.storiesReadUpdated);',
        stories_controller,
        "StoriesController readStories receipt",
    )
    stories_controller_path.write_text(stories_controller, encoding="utf-8")

    # Reveal text spoilers unless the user is composing or editing a message.
    spoiler_path = ui_dir / "Components/spoilers/SpoilerEffect.java"
    spoiler = spoiler_path.read_text(encoding="utf-8")
    spoiler = one(
        r'(    public static void addSpoilers\(@Nullable View v, Layout textLayout, int layoutLeft, int layoutRight, Spanned spannable, @Nullable Stack<SpoilerEffect> spoilersPool, List<SpoilerEffect> spoilers, ArrayList<QuoteSpan\.Block> quoteBlocks\) \{\n)',
        r'\1        if (org.telegram.messenger.RazConfig.getBool("reveal_spoilers", true) && !(v instanceof android.widget.EditText)) {\n'
        '            if (spoilersPool != null) {\n'
        '                spoilersPool.clear();\n'
        '            }\n'
        '            if (spoilers != null) {\n'
        '                spoilers.clear();\n'
        '            }\n'
        '            return;\n'
        '        }\n',
        spoiler,
        "SpoilerEffect.addSpoilers",
    )
    spoiler_path.write_text(spoiler, encoding="utf-8")

    # Reveal media spoilers while keeping view-once and 18+ filters intact.
    message_object_path = messenger_dir / "MessageObject.java"
    message_object = message_object_path.read_text(encoding="utf-8")
    message_object = one(
        r'    public boolean hasMediaSpoilers\(\) \{\n        return !isRepostPreview && \(messageOwner\.media != null && messageOwner\.media\.spoiler \|\| needDrawBluredPreview\(\)\) \|\| isHiddenSensitive\(\);\n    \}',
        '    public boolean hasMediaSpoilers() {\n'
        '        if (org.telegram.messenger.RazConfig.getBool("reveal_spoilers", true)) {\n'
        '            return needDrawBluredPreview() || isHiddenSensitive();\n'
        '        }\n'
        '        return !isRepostPreview && (messageOwner.media != null && messageOwner.media.spoiler || needDrawBluredPreview()) || isHiddenSensitive();\n'
        '    }',
        message_object,
        "MessageObject.hasMediaSpoilers",
    )
    message_object = one(
        r'        return !\(messageOwner instanceof TLRPC\.TL_message_secret\) && !needDrawBluredPreview\(\) && !isLiveLocation\(\) && type != MessageObject\.TYPE_PHONE_CALL && !isSponsored\(\) && !messageOwner\.noforwards;',
        '        if (org.telegram.messenger.RazConfig.getBool("remove_saving_restriction", true)) {\n'
        '            return true;\n'
        '        }\n'
        '        return !(messageOwner instanceof TLRPC.TL_message_secret) && !needDrawBluredPreview() && !isLiveLocation() && type != MessageObject.TYPE_PHONE_CALL && !isSponsored() && !messageOwner.noforwards;',
        message_object,
        "MessageObject.canForwardMessage",
    )
    message_object_path.write_text(message_object, encoding="utf-8")

    # Time seconds and number formatting.
    locale_path = messenger_dir / "LocaleController.java"
    locale = locale_path.read_text(encoding="utf-8")
    locale = one(
        r'(    private FastDateFormat createFormatter\(Locale locale, String format, String defaultFormat\) \{\n        if \(format == null \|\| format\.length\(\) == 0\) \{\n            format = defaultFormat;\n        \}\n)',
        r'\1        if (org.telegram.messenger.RazConfig.customCalendarActive()) {\n'
        '            try {\n'
        '                return new org.telegram.messenger.RazDateFormatter(format, locale);\n'
        '            } catch (Throwable ignored) {\n'
        '            }\n'
        '        }\n',
        locale,
        "LocaleController createFormatter calendar",
    )
    locale = one(
        r'(    public FastDateFormat getFormatterDay\(\) \{\n)',
        r'\1        if (org.telegram.messenger.RazConfig.getBool("show_seconds", true)) {\n            return getFormatterDayWithSeconds();\n        }\n',
        locale,
        "LocaleController.getFormatterDay",
    )
    locale = one(
        r'(    public static String formatShortNumber\(int number, int\[\] rounded\) \{\n)',
        r'\1        if (org.telegram.messenger.RazConfig.getBool("disable_number_rounding", true)) {\n'
        '            if (rounded != null) {\n'
        '                rounded[0] = number;\n'
        '            }\n'
        '            return String.valueOf(number);\n'
        '        }\n',
        locale,
        "LocaleController.formatShortNumber",
    )
    locale = one(
        r'(    public static String formatDateChat\(long date, boolean checkYear\) \{\n)',
        r'\1        String razDate = org.telegram.messenger.RazConfig.formatCalendarChatDate(date, checkYear);\n'
        '        if (razDate != null) {\n'
        '            return razDate;\n'
        '        }\n',
        locale,
        "LocaleController.formatDateChat calendar",
    )
    locale = one(
        r'(    public static String formatSmallDateChat\(long date, boolean full\) \{\n)',
        r'\1        String razSmallDate = org.telegram.messenger.RazConfig.formatCalendarShortDate(date, false, !full);\n'
        '        if (razSmallDate != null) {\n'
        '            return razSmallDate;\n'
        '        }\n',
        locale,
        "LocaleController.formatSmallDateChat calendar",
    )
    locale = one(
        r'(    public static String formatDate\(long date, boolean withToday\) \{\n)',
        r'\1        String razShortDate = org.telegram.messenger.RazConfig.formatCalendarShortDate(date, withToday, false);\n'
        '        if (razShortDate != null) {\n'
        '            return razShortDate;\n'
        '        }\n',
        locale,
        "LocaleController.formatDate calendar",
    )
    locale = one(
        r'(    public static String stringForMessageListDate\(long date\) \{\n)',
        r'\1        String razListDate = org.telegram.messenger.RazConfig.formatCalendarListDate(date);\n'
        '        if (razListDate != null) {\n'
        '            return razListDate;\n'
        '        }\n',
        locale,
        "LocaleController.stringForMessageListDate calendar",
    )
    locale_path.write_text(locale, encoding="utf-8")

    # Hide phone number in profile screens.
    profile_path = ui_dir / "ProfileActivity.java"
    profile = profile_path.read_text(encoding="utf-8")
    profile = one(
        r'(                        detailCell\.setTextAndValue\(text, LocaleController\.getString\(isFragmentPhoneNumber \? R\.string\.AnonymousNumber : R\.string\.PhoneMobile\), false\);\n)',
        '                        if (org.telegram.messenger.RazConfig.getBool("hide_phone", true)) {\n'
        '                            text = "\u2022\u2022\u2022 \u2022\u2022\u2022 \u2022\u2022\u2022";\n'
        '                        }\n'
        r'\1',
        profile,
        "ProfileActivity phone row",
    )
    profile = one(
        r'(                        detailCell\.setTextAndValue\(value, LocaleController\.getString\(R\.string\.TapToChangePhone\), true\);\n)',
        '                        if (org.telegram.messenger.RazConfig.getBool("hide_phone", true)) {\n'
        '                            value = "\u2022\u2022\u2022 \u2022\u2022\u2022 \u2022\u2022\u2022";\n'
        '                        }\n'
        r'\1',
        profile,
        "ProfileActivity own phone row",
    )
    # Disable profile swipe back.
    profile = one(
        r'(    public boolean isSwipeBackEnabled\(MotionEvent event\) \{\n)',
        r'\1        if (org.telegram.messenger.RazConfig.getBool("disable_profile_swipe", true)) {\n            return false;\n        }\n',
        profile,
        "ProfileActivity.isSwipeBackEnabled",
    )
    profile_path.write_text(profile, encoding="utf-8")

    # ChatActivity: hide pinned banner, disable channel swipe back and next-channel pull.
    chat_path = ui_dir / "ChatActivity.java"
    chat = chat_path.read_text(encoding="utf-8")
    chat = one(
        r'if \(currentEncryptedChat != null \|\| pinnedMessageView != null \|\| getContext\(\) == null\) \{',
        'if (currentEncryptedChat != null || pinnedMessageView != null || getContext() == null || org.telegram.messenger.RazConfig.getBool("hide_pinned", true)) {',
        chat,
        "ChatActivity hide pinned banner",
    )
    chat = one(
        r'(    private void updatePinnedMessageView\(boolean animated, int animateToNext\) \{\n        if \(currentEncryptedChat != null \|\| chatMode != 0\) \{\n)',
        '    private void updatePinnedMessageView(boolean animated, int animateToNext) {\n'
        '        if (currentEncryptedChat != null || chatMode != 0 || org.telegram.messenger.RazConfig.getBool("hide_pinned", true)) {\n',
        chat,
        "ChatActivity updatePinnedMessageView",
    )
    chat = one(
        r'(    public boolean isSwipeBackEnabled\(MotionEvent event\) \{\n)',
        r'\1        if (org.telegram.messenger.RazConfig.getBool("disable_channel_swipe", true)) {\n            return false;\n        }\n',
        chat,
        "ChatActivity.isSwipeBackEnabled",
    )
    chat = one(
        r'(    private void animateToNextChat\(\) \{\n)',
        r'\1        if (org.telegram.messenger.RazConfig.getBool("disable_next_channel", true)) {\n            return;\n        }\n',
        chat,
        "ChatActivity.animateToNextChat",
    )
    chat = one(
        r'if \(e\.getAction\(\) == MotionEvent\.ACTION_UP && progress == 1 && pullingDownDrawable != null && !pullingDownDrawable\.emptyStub\)',
        'if (e.getAction() == MotionEvent.ACTION_UP && !org.telegram.messenger.RazConfig.getBool("disable_next_channel", true) && progress == 1 && pullingDownDrawable != null && !pullingDownDrawable.emptyStub)',
        chat,
        "ChatActivity next-channel pull gesture",
    )
    chat_path.write_text(chat, encoding="utf-8")

    # DialogsActivity: hide new chat button, always show proxy and downloads buttons.
    dialogs_path = ui_dir / "DialogsActivity.java"
    dialogs = dialogs_path.read_text(encoding="utf-8")
    dialogs = one(
        r'final boolean isVisible = !\(onlySelect && initialDialogsType != 10 \|\| folderId != 0 \|\| communityId != 0 \|\| inPreviewMode \|\| \(searching && !onlySelect\) \|\| floatingButtonHidden\);',
        'final boolean isVisible = org.telegram.messenger.RazConfig.getBool("hide_new_chat", true) ? false : !(onlySelect && initialDialogsType != 10 || folderId != 0 || communityId != 0 || inPreviewMode || (searching && !onlySelect) || floatingButtonHidden);',
        dialogs,
        "DialogsActivity new chat button",
    )
    dialogs = one(
        r'(            if \(proxyVisible\) \{\n                io\.addGap\(\);\n                io\.add\(proxyMenuSubItem\);\n            \})',
        '            if (proxyVisible || org.telegram.messenger.RazConfig.getBool("always_show_proxy", true)) {\n'
        '                io.addGap();\n'
        '                io.add(proxyMenuSubItem);\n'
        '            }',
        dialogs,
        "DialogsActivity proxy menu visibility",
    )
    dialogs = one(
        r'        if \(\(getDownloadController\(\)\.hasUnviewedDownloads\(\) \|\| showDownloads \|\| \(downloadsItem\.getVisibility\(\) == View\.VISIBLE && downloadsItem\.getAlpha\(\) == 1 && !force\)\)\) \{\n            downloadsItemVisible = true;\n        \} else \{\n            downloadsItemVisible = false;\n        \}',
        '        if (org.telegram.messenger.RazConfig.getBool("always_show_downloads", true)) {\n'
        '            downloadsItemVisible = true;\n'
        '        } else if ((getDownloadController().hasUnviewedDownloads() || showDownloads || (downloadsItem.getVisibility() == View.VISIBLE && downloadsItem.getAlpha() == 1 && !force))) {\n'
        '            downloadsItemVisible = true;\n'
        '        } else {\n'
        '            downloadsItemVisible = false;\n'
        '        }',
        dialogs,
        "DialogsActivity downloads button visibility",
    )
    dialogs_path.write_text(dialogs, encoding="utf-8")

    # Download and upload speed boost.
    file_load_path = messenger_dir / "FileLoadOperation.java"
    file_load = file_load_path.read_text(encoding="utf-8")
    file_load = one(
        r'(        maxCdnParts = \(int\) \(FileLoader\.DEFAULT_MAX_FILE_SIZE / downloadChunkSizeBig\);\n    \})',
        '        maxCdnParts = (int) (FileLoader.DEFAULT_MAX_FILE_SIZE / downloadChunkSizeBig);\n'
        '        if (org.telegram.messenger.RazConfig.getBool("download_boost", true)) {\n'
        '            downloadChunkSizeBig = 1024 * 1024;\n'
        '            maxDownloadRequests = 12;\n'
        '            maxDownloadRequestsBig = 12;\n'
        '            maxCdnParts = (int) (FileLoader.DEFAULT_MAX_FILE_SIZE / downloadChunkSizeBig);\n'
        '        }\n'
        '    }',
        file_load,
        "FileLoadOperation.updateParams",
    )
    file_load_path.write_text(file_load, encoding="utf-8")

    file_upload_path = messenger_dir / "FileUploadOperation.java"
    file_upload = file_upload_path.read_text(encoding="utf-8")
    file_upload = one(
        r'(                uploadChunkSize = \(int\) Math\.max\(slowNetwork \? minUploadChunkSlowNetworkSize : minUploadChunkSize, \(totalFileSize \+ 1024L \* maxUploadParts - 1\) / \(1024L \* maxUploadParts\)\);\n)',
        r'\1                if (org.telegram.messenger.RazConfig.getBool("upload_boost", true) && uploadChunkSize < 256) {\n'
        '                    uploadChunkSize = 256;\n'
        '                }\n',
        file_upload,
        "FileUploadOperation upload chunk boost",
    )
    file_upload_path.write_text(file_upload, encoding="utf-8")

    # ------------------------------------------------------------------
    # Remaining TeleVip Next features
    # ------------------------------------------------------------------
    (messenger_dir / "RazTranslator.java").write_text('''package org.telegram.messenger;

import java.io.BufferedReader;
import java.io.InputStream;
import java.io.InputStreamReader;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.net.URLEncoder;

public final class RazTranslator {
    private RazTranslator() {
    }

    private static String readAll(InputStream stream) throws Exception {
        BufferedReader reader = new BufferedReader(new InputStreamReader(stream, "UTF-8"));
        StringBuilder builder = new StringBuilder();
        String line;
        while ((line = reader.readLine()) != null) {
            builder.append(line);
        }
        reader.close();
        return builder.toString();
    }

    private static String encode(String value) throws Exception {
        return URLEncoder.encode(value == null ? "" : value, "UTF-8");
    }

    private static String get(String url, String headerName, String headerValue) throws Exception {
        HttpURLConnection connection = (HttpURLConnection) new URL(url).openConnection();
        connection.setConnectTimeout(15000);
        connection.setReadTimeout(25000);
        connection.setRequestProperty("User-Agent", "Mozilla/5.0 (Linux; Android 14) RAZ/1.0");
        if (headerName != null) {
            connection.setRequestProperty(headerName, headerValue);
        }
        if (connection.getResponseCode() >= 400) {
            throw new IllegalStateException("HTTP " + connection.getResponseCode());
        }
        String result = readAll(connection.getInputStream());
        connection.disconnect();
        return result;
    }

    private static String post(String url, String body, String contentType, String... headers) throws Exception {
        HttpURLConnection connection = (HttpURLConnection) new URL(url).openConnection();
        connection.setRequestMethod("POST");
        connection.setDoOutput(true);
        connection.setConnectTimeout(15000);
        connection.setReadTimeout(30000);
        connection.setRequestProperty("Content-Type", contentType);
        connection.setRequestProperty("User-Agent", "Mozilla/5.0 (Linux; Android 14) RAZ/1.0");
        for (int i = 0; i + 1 < headers.length; i += 2) {
            if (headers[i + 1] != null && !headers[i + 1].isEmpty()) {
                connection.setRequestProperty(headers[i], headers[i + 1]);
            }
        }
        OutputStream output = connection.getOutputStream();
        output.write(body.getBytes("UTF-8"));
        output.close();
        if (connection.getResponseCode() >= 400) {
            throw new IllegalStateException("HTTP " + connection.getResponseCode());
        }
        String result = readAll(connection.getInputStream());
        connection.disconnect();
        return result;
    }

    private static String google(String text, String source, String target) throws Exception {
        if (text == null) {
            text = "";
        }
        if (text.length() > 3200) {
            StringBuilder joined = new StringBuilder();
            int start = 0;
            while (start < text.length()) {
                int end = Math.min(text.length(), start + 3200);
                if (end < text.length()) {
                    int cut = Math.max(text.lastIndexOf((char) 10, end), Math.max(text.lastIndexOf('.', end), text.lastIndexOf((char) 1548, end)));
                    if (cut > start + 400) {
                        end = cut + 1;
                    }
                }
                if (joined.length() > 0) {
                    joined.append((char) 10);
                }
                joined.append(googleShort(text.substring(start, end), source, target));
                start = end;
            }
            return joined.toString();
        }
        return googleShort(text, source, target);
    }

    private static String googleShort(String text, String source, String target) throws Exception {
        Exception lastError = null;
        String[] hosts = new String[] {
                "https://translate.googleapis.com",
                "https://translate.google.com",
                "https://clients5.google.com"
        };
        for (int attempt = 0; attempt < 6; attempt++) {
            String host = hosts[attempt % hosts.length];
            try {
                String url = host + "/translate_a/single?client=gtx&dt=t&sl=" + encode(source)
                        + "&tl=" + encode(target) + "&q=" + encode(text);
                org.json.JSONArray root = new org.json.JSONArray(get(url, null, null));
                org.json.JSONArray sentences = root.getJSONArray(0);
                StringBuilder translated = new StringBuilder();
                for (int i = 0; i < sentences.length(); i++) {
                    org.json.JSONArray part = sentences.getJSONArray(i);
                    if (part.length() > 0 && !part.isNull(0)) {
                        translated.append(part.getString(0));
                    }
                }
                String result = translated.toString();
                if (result != null && !result.trim().isEmpty()) {
                    return result;
                }
                lastError = new IllegalStateException("Empty translation");
            } catch (Throwable error) {
                lastError = error instanceof Exception ? (Exception) error : new Exception(error);
            }
            try {
                Thread.sleep(350L * (attempt + 1));
            } catch (InterruptedException ignored) {
            }
        }
        if (lastError != null) {
            throw lastError;
        }
        return "";
    }

    private static String bing(String text, String source, String target, String key) throws Exception {
        String region = RazConfig.getTranslatorKey("bing_region");
        String url = "https://api.cognitive.microsofttranslator.com/translate?api-version=3.0&to=" + encode(target);
        if (source != null && !"auto".equals(source)) {
            url += "&from=" + encode(source);
        }
        org.json.JSONArray body = new org.json.JSONArray();
        org.json.JSONObject item = new org.json.JSONObject();
        item.put("Text", text);
        body.put(item);
        String raw = post(url, body.toString(), "application/json",
                "Ocp-Apim-Subscription-Key", key, "Ocp-Apim-Subscription-Region", region);
        return new org.json.JSONArray(raw).getJSONObject(0).getJSONArray("translations").getJSONObject(0).getString("text");
    }

    private static String yandex(String text, String source, String target, String key) throws Exception {
        String lang = ("auto".equals(source) ? "" : encode(source) + "-") + encode(target);
        String url = "https://translate.yandex.net/api/v1.5/tr.json/translate?key=" + encode(key)
                + "&lang=" + lang + "&format=plain&text=" + encode(text);
        org.json.JSONArray array = new org.json.JSONObject(get(url, null, null)).getJSONArray("text");
        StringBuilder builder = new StringBuilder();
        for (int i = 0; i < array.length(); i++) {
            builder.append(array.optString(i));
        }
        return builder.toString();
    }

    private static String deepl(String text, String source, String target, String key) throws Exception {
        String endpoint = key.endsWith(":fx") ? "https://api-free.deepl.com/v2/translate" : "https://api.deepl.com/v2/translate";
        String body = "text=" + encode(text) + "&target_lang=" + encode(target.toUpperCase());
        if (source != null && !"auto".equals(source)) {
            body += "&source_lang=" + encode(source.toUpperCase());
        }
        String raw = post(endpoint, body, "application/x-www-form-urlencoded", "Authorization", "DeepL-Auth-Key " + key);
        return new org.json.JSONObject(raw).getJSONArray("translations").getJSONObject(0).getString("text");
    }

    private static String openai(String text, String source, String target, String key) throws Exception {
        String model = RazConfig.getString("openai_model", "gpt-4o-mini");
        org.json.JSONObject body = new org.json.JSONObject();
        body.put("model", model);
        body.put("temperature", 0);
        org.json.JSONArray messages = new org.json.JSONArray();
        org.json.JSONObject system = new org.json.JSONObject();
        system.put("role", "system");
        system.put("content", "Translate the user text to " + target + " (" + (source == null || "auto".equals(source) ? "auto-detect source language" : source) + "). Return only the translation.");
        messages.put(system);
        org.json.JSONObject user = new org.json.JSONObject();
        user.put("role", "user");
        user.put("content", text);
        messages.put(user);
        body.put("messages", messages);
        String raw = post("https://api.openai.com/v1/chat/completions", body.toString(), "application/json",
                "Authorization", "Bearer " + key);
        return new org.json.JSONObject(raw).getJSONArray("choices").getJSONObject(0).getJSONObject("message").getString("content").trim();
    }

    public static void translate(String text, String fromLang, String toLang, Utilities.Callback2<String, Boolean> done) {
        if (done == null) {
            return;
        }
        if (text == null || text.trim().isEmpty()) {
            done.run(text == null ? "" : text, false);
            return;
        }
        final String source = fromLang == null || fromLang.isEmpty() ? "auto" : fromLang;
        final String target = toLang == null || toLang.isEmpty() ? "en" : toLang;
        final String provider = RazConfig.getTranslatorProvider();
        new Thread(() -> {
            String result = null;
            try {
                String key = RazConfig.getTranslatorKey(provider);
                if ("bing".equals(provider) && !key.isEmpty()) {
                    result = bing(text, source, target, key);
                } else if ("yandex".equals(provider) && !key.isEmpty()) {
                    result = yandex(text, source, target, key);
                } else if ("deepl".equals(provider) && !key.isEmpty()) {
                    result = deepl(text, source, target, key);
                } else if ("openai".equals(provider) && !key.isEmpty()) {
                    result = openai(text, source, target, key);
                }
                if (result == null || result.isEmpty()) {
                    result = google(text, source, target);
                }
            } catch (Throwable error) {
                FileLog.e("RAZ online translator failed", error);
                try {
                    result = google(text, source, target);
                } catch (Throwable fallbackError) {
                    FileLog.e("RAZ Google fallback failed", fallbackError);
                }
            }
            final String finalResult = result;
            AndroidUtilities.runOnUIThread(() -> done.run(finalResult, false));
        }).start();
    }
}
''', encoding="utf-8")

    (messenger_dir / "RazVault.java").write_text('''package org.telegram.messenger;

import android.content.Context;
import android.content.SharedPreferences;
import android.util.Base64;
import org.json.JSONArray;
import org.json.JSONObject;
import org.telegram.tgnet.TLRPC;
import java.io.ByteArrayInputStream;
import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.InputStream;
import java.security.SecureRandom;
import java.text.SimpleDateFormat;
import java.util.Date;
import java.util.List;
import java.util.Locale;
import javax.crypto.Cipher;
import javax.crypto.SecretKey;
import javax.crypto.SecretKeyFactory;
import javax.crypto.spec.IvParameterSpec;
import javax.crypto.spec.PBEKeySpec;
import javax.crypto.spec.SecretKeySpec;
import java.util.zip.ZipEntry;
import java.util.zip.ZipInputStream;
import java.util.zip.ZipOutputStream;

public final class RazVault {
    private static final int MAX_ENTRIES = 2000;

    private RazVault() {
    }

    private static SharedPreferences prefs() {
        return ApplicationLoader.applicationContext.getSharedPreferences("raz_vault", Context.MODE_PRIVATE);
    }

    private static JSONArray read() {
        try {
            return new JSONArray(prefs().getString("entries", "[]"));
        } catch (Throwable error) {
            return new JSONArray();
        }
    }

    private static void write(JSONArray array) {
        try {
            prefs().edit().putString("entries", array.toString()).apply();
        } catch (Throwable ignored) {
        }
    }

    private static File mediaDir() {
        File dir = new File(ApplicationLoader.applicationContext.getFilesDir(), "raz_vault_media");
        if (!dir.exists()) {
            dir.mkdirs();
        }
        return dir;
    }

    private static void prepend(JSONObject item) {
        try {
            JSONArray array = read();
            JSONArray next = new JSONArray();
            next.put(item);
            for (int i = 0; i < array.length() && i < MAX_ENTRIES - 1; i++) {
                next.put(array.get(i));
            }
            write(next);
        } catch (Throwable ignored) {
        }
    }

    private static String saveMediaFile(int account, long dialogId, int messageId, TLRPC.Message message) {
        try {
            if (message == null || account <= 0 || DialogObject.isEncryptedDialog(dialogId)) {
                return "";
            }
            File source = null;
            if (message.attachPath != null && !message.attachPath.isEmpty()) {
                File candidate = new File(message.attachPath);
                if (candidate.exists() && candidate.isFile() && candidate.length() > 0) {
                    source = candidate;
                }
            }
            if (source == null) {
                File candidate = FileLoader.getInstance(account).getPathToMessage(message);
                if (candidate != null && candidate.exists() && candidate.isFile() && candidate.length() > 0) {
                    source = candidate;
                }
            }
            if (source == null && message.media != null) {
                if (message.media.document != null) {
                    File candidate = FileLoader.getInstance(account).getPathToAttach(message.media.document, true);
                    if (candidate != null && candidate.exists() && candidate.isFile() && candidate.length() > 0) {
                        source = candidate;
                    }
                } else if (message.media.photo != null && message.media.photo.sizes != null) {
                    for (TLRPC.PhotoSize size : message.media.photo.sizes) {
                        if (size != null && size.location != null) {
                            File candidate = FileLoader.getInstance(account).getPathToAttach(size, true);
                            if (candidate != null && candidate.exists() && candidate.isFile() && candidate.length() > 0) {
                                source = candidate;
                                break;
                            }
                        }
                    }
                }
            }
            if (source == null) {
                return "";
            }
            String suffix = "";
            String sourceName = source.getName();
            int dot = sourceName.lastIndexOf('.');
            if (dot >= 0 && dot + 1 < sourceName.length()) {
                suffix = sourceName.substring(dot);
                if (suffix.length() > 10) {
                    suffix = suffix.substring(0, 10);
                }
            }
            String name = "vault_" + dialogId + "_" + messageId + suffix;
            File target = new File(mediaDir(), name);
            FileInputStream input = new FileInputStream(source);
            FileOutputStream output = new FileOutputStream(target);
            byte[] buffer = new byte[32768];
            int read;
            while ((read = input.read(buffer)) > 0) {
                output.write(buffer, 0, read);
            }
            output.close();
            input.close();
            return name;
        } catch (Throwable error) {
            return "";
        }
    }

    private static void add(String type, long dialogId, long messageId, String oldText, String newText) {
        try {
            JSONArray array = read();
            JSONObject item = new JSONObject();
            item.put("type", type);
            item.put("dialog", dialogId);
            item.put("message", messageId);
            item.put("text", oldText == null ? "" : oldText);
            if (newText != null && !newText.isEmpty()) {
                item.put("new_text", newText);
            }
            item.put("time", System.currentTimeMillis());
            JSONArray next = new JSONArray();
            next.put(item);
            for (int i = 0; i < array.length() && i < MAX_ENTRIES - 1; i++) {
                next.put(array.get(i));
            }
            write(next);
        } catch (Throwable ignored) {
        }
    }

    public static void recordDelete(int account, long dialogId, List<Integer> ids) {
        if (ids == null || !RazConfig.getBool("deleted_vault", true)) {
            return;
        }
        for (Integer id : ids) {
            if (id != null) {
                add("deleted", dialogId, id, "", "");
            }
        }
    }

    public static void markDeleted(long dialogId, int messageId) {
        if (messageId <= 0 || dialogId == 0 || !RazConfig.getBool("keep_deleted_messages", true)) {
            return;
        }
        try {
            prefs().edit().putBoolean("del_" + dialogId + "_" + messageId, true).apply();
        } catch (Throwable ignored) {
        }
    }

    public static boolean isDeleted(long dialogId, int messageId) {
        if (messageId <= 0 || dialogId == 0 || !RazConfig.getBool("keep_deleted_messages", true)) {
            return false;
        }
        try {
            return prefs().getBoolean("del_" + dialogId + "_" + messageId, false);
        } catch (Throwable error) {
            return false;
        }
    }

    public static void recordDelete(int account, long dialogId, List<Integer> ids, MessagesController controller) {
        if (ids == null || !RazConfig.getBool("deleted_vault", true)) {
            return;
        }
        for (Integer id : ids) {
            if (id == null) {
                continue;
            }
            String text = "";
            String media = "";
            try {
                TLRPC.Message message = controller.getMessagesStorage().getMessage(dialogId, id);
                if (message != null) {
                    text = message.message == null ? "" : message.message;
                    if ((text.isEmpty()) && message.media != null) {
                        if (message.media.document != null) {
                            text = "[media " + message.media.document.mime_type + " " + message.media.document.size + " bytes]";
                        } else if (message.media.photo != null) {
                            text = "[photo]";
                        }
                    }
                    media = saveMediaFile(account, dialogId, id, message);
                }
            } catch (Throwable error) {
                FileLog.e("RAZ vault read delete message", error);
            }
            try {
                JSONObject item = new JSONObject();
                item.put("type", "deleted");
                item.put("dialog", dialogId);
                item.put("message", id);
                item.put("text", text);
                item.put("media", media);
                item.put("time", System.currentTimeMillis());
                prepend(item);
            } catch (Throwable ignored) {
            }
        }
    }

    public static void recordEdit(int account, long dialogId, int messageId, String text) {
        if (!RazConfig.getBool("deleted_vault", true)) {
            return;
        }
        add("edited", dialogId, messageId, text, "");
    }

    public static void recordEdit(int account, long dialogId, int messageId, String oldText, String newText) {
        if (!RazConfig.getBool("deleted_vault", true)) {
            return;
        }
        if (oldText == null) {
            oldText = "";
        }
        if (newText == null) {
            newText = "";
        }
        if (oldText.equals(newText)) {
            return;
        }
        try {
            JSONArray array = read();
            for (int i = 0; i < array.length(); i++) {
                JSONObject item = array.getJSONObject(i);
                if ("edited".equals(item.optString("type")) && item.optLong("dialog") == dialogId && item.optLong("message") == messageId) {
                    JSONArray history = item.optJSONArray("history");
                    if (history == null) {
                        history = new JSONArray();
                        String first = item.optString("text", "");
                        String last = item.optString("new_text", "");
                        if (!first.isEmpty()) {
                            history.put(first);
                        }
                        if (!last.isEmpty() && !last.equals(first)) {
                            history.put(last);
                        }
                    }
                    String lastText = history.length() > 0 ? history.optString(history.length() - 1, "") : "";
                    if (newText.equals(lastText)) {
                        return;
                    }
                    if (!oldText.isEmpty() && !oldText.equals(lastText)) {
                        history.put(oldText);
                    }
                    history.put(newText);
                    item.put("history", history);
                    item.put("text", history.optString(0, oldText));
                    item.put("new_text", newText);
                    item.put("time", System.currentTimeMillis());
                    write(array);
                    return;
                }
            }
            JSONObject item = new JSONObject();
            item.put("type", "edited");
            item.put("dialog", dialogId);
            item.put("message", messageId);
            item.put("text", oldText);
            item.put("new_text", newText);
            JSONArray history = new JSONArray();
            if (!oldText.isEmpty()) {
                history.put(oldText);
            }
            history.put(newText);
            item.put("history", history);
            item.put("time", System.currentTimeMillis());
            prepend(item);
        } catch (Throwable ignored) {
        }
    }

    private static String formatTime(long time) {
        try {
            String custom = RazConfig.formatCalendarPattern("yyyy-MM-dd HH:mm", time);
            if (custom != null) {
                return custom;
            }
            return new SimpleDateFormat("yyyy-MM-dd HH:mm", Locale.US).format(new Date(time));
        } catch (Throwable ignored) {
            return "";
        }
    }

    public static String listText() {
        return searchText("");
    }

    public static String describeEntry(JSONObject item) {
        StringBuilder builder = new StringBuilder();
        String text = item.optString("text", "");
        String newText = item.optString("new_text", "");
        String media = item.optString("media", "");
        builder.append("[").append(item.optString("type", "?")).append("] ").append(formatTime(item.optLong("time")))
                .append(" | dialog ").append(item.optLong("dialog")).append(" | message #").append(item.optLong("message")).append("\\n");
        JSONArray history = item.optJSONArray("history");
        if (history != null && history.length() > 0) {
            for (int i = 0; i < history.length(); i++) {
                builder.append("  v").append(i + 1).append(": ").append(history.optString(i, "")).append("\\n");
            }
        } else {
            if (!text.isEmpty()) {
                builder.append("Old: ").append(text).append("\\n");
            }
            if (!newText.isEmpty()) {
                builder.append("New: ").append(newText).append("\\n");
            }
        }
        if (!media.isEmpty()) {
            builder.append("Media saved: ").append(media).append("\\n");
        }
        return builder.toString();
    }

    public static JSONArray entries(String query) {
        JSONArray array = read();
        JSONArray result = new JSONArray();
        String needle = query == null ? "" : query.trim().toLowerCase(Locale.ROOT);
        for (int i = 0; i < array.length(); i++) {
            try {
                JSONObject item = array.getJSONObject(i);
                if (needle.isEmpty() || describeEntry(item).toLowerCase(Locale.ROOT).contains(needle)) {
                    result.put(item);
                }
            } catch (Throwable ignored) {
            }
        }
        return result;
    }

    public static File exportMedia(Context context, String mediaName) throws Exception {
        if (mediaName == null || mediaName.isEmpty()) {
            return null;
        }
        File source = new File(mediaDir(), mediaName);
        if (!source.exists()) {
            return null;
        }
        File target = new File(context.getCacheDir(), mediaName);
        FileInputStream input = new FileInputStream(source);
        FileOutputStream output = new FileOutputStream(target);
        byte[] buffer = new byte[32768];
        int read;
        while ((read = input.read(buffer)) > 0) {
            output.write(buffer, 0, read);
        }
        output.close();
        input.close();
        return target;
    }

    public static String searchText(String query) {
        JSONArray array = entries(query);
        if (array.length() == 0) {
            return read().length() == 0 ? "No deleted or edited messages saved yet." : "No vault entries match the search.";
        }
        StringBuilder builder = new StringBuilder();
        for (int i = 0; i < array.length(); i++) {
            try {
                builder.append(describeEntry(array.getJSONObject(i))).append("\\n");
            } catch (Throwable ignored) {
            }
        }
        return builder.toString();
    }

    public static File exportZip(Context context) throws Exception {
        File file = new File(context.getCacheDir(), "raz_vault_backup.zip");
        ZipOutputStream zip = new ZipOutputStream(new FileOutputStream(file));
        zip.putNextEntry(new ZipEntry("vault.json"));
        zip.write(prefs().getString("entries", "[]").getBytes("UTF-8"));
        zip.closeEntry();
        zip.putNextEntry(new ZipEntry("settings.json"));
        zip.write(RazConfig.exportJson().getBytes("UTF-8"));
        zip.closeEntry();
        File[] mediaFiles = mediaDir().listFiles();
        if (mediaFiles != null) {
            for (File mediaFile : mediaFiles) {
                if (mediaFile != null && mediaFile.isFile()) {
                    zip.putNextEntry(new ZipEntry("media/" + mediaFile.getName()));
                    FileInputStream mediaInput = new FileInputStream(mediaFile);
                    byte[] buffer = new byte[32768];
                    int read;
                    while ((read = mediaInput.read(buffer)) > 0) {
                        zip.write(buffer, 0, read);
                    }
                    mediaInput.close();
                    zip.closeEntry();
                }
            }
        }
        zip.close();
        return file;
    }

    public static void recordProfile(int account, long userId, String field, String oldValue, String newValue) {
        try {
            JSONObject item = new JSONObject();
            item.put("type", "profile");
            item.put("dialog", userId);
            item.put("message", 0);
            item.put("text", field + ": " + (oldValue == null ? "" : oldValue) + " -> " + (newValue == null ? "" : newValue));
            item.put("time", System.currentTimeMillis());
            prepend(item);
        } catch (Throwable ignored) {
        }
    }

    public static void recordHistoryClear(int account, long dialogId, MessagesController controller) {
        if (!RazConfig.getBool("track_account_all", true) || dialogId == 0 || controller == null) {
            return;
        }
        try {
            TLRPC.Dialog dialog = controller.dialogs_dict.get(dialogId);
            int top = dialog != null ? dialog.top_message : 0;
            if (top <= 0) {
                return;
            }
            StringBuilder snapshot = new StringBuilder();
            int found = 0;
            for (int i = 0; i < 40 && top - i > 0 && found < 8; i++) {
                try {
                    TLRPC.Message message = controller.getMessagesStorage().getMessage(dialogId, top - i);
                    if (message != null && message.message != null && !message.message.trim().isEmpty()) {
                        snapshot.insert(0, message.message + "\\n");
                        found++;
                    }
                } catch (Throwable ignored) {
                }
            }
            if (snapshot.length() == 0) {
                return;
            }
            JSONObject item = new JSONObject();
            item.put("type", "history_cleared");
            item.put("dialog", dialogId);
            item.put("message", top);
            item.put("text", snapshot.toString());
            item.put("time", System.currentTimeMillis());
            prepend(item);
        } catch (Throwable error) {
            FileLog.e("RAZ vault history clear", error);
        }
    }

    private static byte[] readFileBytes(File file) throws Exception {
        FileInputStream input = new FileInputStream(file);
        ByteArrayOutputStream output = new ByteArrayOutputStream();
        byte[] buffer = new byte[32768];
        int read;
        while ((read = input.read(buffer)) > 0) {
            output.write(buffer, 0, read);
        }
        input.close();
        return output.toByteArray();
    }

    private static String readStreamText(InputStream input) throws Exception {
        ByteArrayOutputStream output = new ByteArrayOutputStream();
        byte[] buffer = new byte[8192];
        int read;
        while ((read = input.read(buffer)) > 0) {
            output.write(buffer, 0, read);
        }
        return new String(output.toByteArray(), "UTF-8");
    }

    private static byte[] encryptBytes(byte[] data, String password) throws Exception {
        byte[] salt = new byte[16];
        byte[] iv = new byte[16];
        SecureRandom random = new SecureRandom();
        random.nextBytes(salt);
        random.nextBytes(iv);
        SecretKeyFactory factory = SecretKeyFactory.getInstance("PBKDF2WithHmacSHA1");
        SecretKey key = factory.generateSecret(new PBEKeySpec(password.toCharArray(), salt, 12000, 256));
        Cipher cipher = Cipher.getInstance("AES/CBC/PKCS5Padding");
        cipher.init(Cipher.ENCRYPT_MODE, new SecretKeySpec(key.getEncoded(), "AES"), new IvParameterSpec(iv));
        byte[] encrypted = cipher.doFinal(data);
        ByteArrayOutputStream output = new ByteArrayOutputStream();
        output.write(salt);
        output.write(iv);
        output.write(encrypted);
        return output.toByteArray();
    }

    private static byte[] decryptBytes(byte[] data, String password) throws Exception {
        if (data == null || data.length < 33) {
            throw new IllegalStateException("Invalid encrypted backup");
        }
        byte[] salt = new byte[16];
        byte[] iv = new byte[16];
        System.arraycopy(data, 0, salt, 0, 16);
        System.arraycopy(data, 16, iv, 0, 16);
        SecretKeyFactory factory = SecretKeyFactory.getInstance("PBKDF2WithHmacSHA1");
        SecretKey key = factory.generateSecret(new PBEKeySpec(password.toCharArray(), salt, 12000, 256));
        Cipher cipher = Cipher.getInstance("AES/CBC/PKCS5Padding");
        cipher.init(Cipher.DECRYPT_MODE, new SecretKeySpec(key.getEncoded(), "AES"), new IvParameterSpec(iv));
        byte[] encrypted = new byte[data.length - 32];
        System.arraycopy(data, 32, encrypted, 0, encrypted.length);
        return cipher.doFinal(encrypted);
    }

    public static File exportEncrypted(Context context, String password) throws Exception {
        byte[] zipData = readFileBytes(exportZip(context));
        byte[] encrypted = encryptBytes(zipData, password);
        File file = new File(context.getCacheDir(), "raz_backup_encrypted.raz");
        FileOutputStream output = new FileOutputStream(file);
        output.write(encrypted);
        output.close();
        return file;
    }

    public static String exportEncryptedBase64(Context context, String password) throws Exception {
        byte[] zipData = readFileBytes(exportZip(context));
        return Base64.encodeToString(encryptBytes(zipData, password), Base64.NO_WRAP);
    }

    public static boolean importEncrypted(String base64, String password) {
        try {
            byte[] raw = Base64.decode(base64, Base64.DEFAULT);
            byte[] zipData = decryptBytes(raw, password);
            ZipInputStream zip = new ZipInputStream(new ByteArrayInputStream(zipData));
            ZipEntry entry;
            while ((entry = zip.getNextEntry()) != null) {
                if ("vault.json".equals(entry.getName())) {
                    prefs().edit().putString("entries", readStreamText(zip)).apply();
                } else if ("settings.json".equals(entry.getName())) {
                    RazConfig.importJson(readStreamText(zip));
                }
            }
            zip.close();
            return true;
        } catch (Throwable error) {
            FileLog.e("RAZ encrypted restore", error);
            return false;
        }
    }

    public static void clear() {
        prefs().edit().remove("entries").apply();
        File[] mediaFiles = mediaDir().listFiles();
        if (mediaFiles != null) {
            for (File mediaFile : mediaFiles) {
                if (mediaFile != null) {
                    mediaFile.delete();
                }
            }
        }
    }
}
''', encoding="utf-8")

    (ui_dir / "RazVaultActivity.java").write_text('''package org.telegram.ui;

import android.content.ClipData;
import android.content.ClipboardManager;
import android.content.Context;
import android.content.Intent;
import android.net.Uri;
import android.text.Editable;
import android.text.TextWatcher;
import android.util.TypedValue;
import android.view.View;
import android.widget.Button;
import android.widget.EditText;
import android.widget.FrameLayout;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.TextView;
import android.widget.Toast;

import androidx.core.content.FileProvider;

import org.json.JSONArray;
import org.json.JSONObject;
import org.telegram.messenger.AndroidUtilities;
import org.telegram.messenger.R;
import org.telegram.messenger.RazVault;
import org.telegram.ui.ActionBar.ActionBar;
import org.telegram.ui.ActionBar.BaseFragment;
import org.telegram.ui.ActionBar.Theme;
import org.telegram.ui.Components.LayoutHelper;

import java.io.File;

public class RazVaultActivity extends BaseFragment {

    private void rebuild(Context context, LinearLayout listBox, String query) {
        listBox.removeAllViews();
        JSONArray items = RazVault.entries(query);
        if (items.length() == 0) {
            TextView empty = new TextView(context);
            empty.setText(query == null || query.trim().isEmpty() ? "No deleted or edited messages saved yet." : "No vault entries match the search.");
            empty.setTextColor(Theme.getColor(Theme.key_windowBackgroundWhiteBlackText));
            listBox.addView(empty);
            return;
        }
        for (int i = 0; i < items.length(); i++) {
            try {
                final JSONObject item = items.getJSONObject(i);
                LinearLayout card = new LinearLayout(context);
                card.setOrientation(LinearLayout.VERTICAL);
                card.setPadding(0, AndroidUtilities.dp(8), 0, AndroidUtilities.dp(8));
                TextView body = new TextView(context);
                body.setText(RazVault.describeEntry(item));
                body.setTextSize(TypedValue.COMPLEX_UNIT_DIP, 14);
                body.setTextColor(Theme.getColor(Theme.key_windowBackgroundWhiteBlackText));
                card.addView(body, new LinearLayout.LayoutParams(LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT));
                LinearLayout row = new LinearLayout(context);
                row.setOrientation(LinearLayout.HORIZONTAL);
                final long dialogId = item.optLong("dialog", 0);
                final int messageId = item.optInt("message", 0);
                if (dialogId != 0 && messageId > 0) {
                    Button open = new Button(context);
                    open.setText("Open in chat");
                    open.setOnClickListener(v -> presentFragment(ChatActivity.of(dialogId, messageId)));
                    row.addView(open);
                }
                final String media = item.optString("media", "");
                if (!media.isEmpty()) {
                    Button share = new Button(context);
                    share.setText("Save / share media");
                    share.setOnClickListener(v -> shareMedia(context, media));
                    row.addView(share);
                }
                card.addView(row);
                listBox.addView(card);
            } catch (Throwable ignored) {
            }
        }
    }

    private void shareMedia(Context context, String mediaName) {
        try {
            File file = RazVault.exportMedia(context, mediaName);
            if (file == null) {
                Toast.makeText(context, "Media file not found", Toast.LENGTH_SHORT).show();
                return;
            }
            Uri uri = FileProvider.getUriForFile(context, context.getPackageName() + ".provider", file);
            Intent intent = new Intent(Intent.ACTION_SEND);
            intent.setType("*/*");
            intent.putExtra(Intent.EXTRA_STREAM, uri);
            intent.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION);
            if (getParentActivity() != null) {
                getParentActivity().startActivity(Intent.createChooser(intent, "Save or share media"));
            }
        } catch (Throwable error) {
            Toast.makeText(context, "Media export failed: " + error.getMessage(), Toast.LENGTH_SHORT).show();
        }
    }

    @Override
    public View createView(Context context) {
        actionBar.setBackButtonImage(R.drawable.ic_ab_back);
        actionBar.setAllowOverlayTitle(true);
        actionBar.setTitle("RAZ Vault");
        actionBar.setActionBarMenuOnItemClick(new ActionBar.ActionBarMenuOnItemClick() {
            @Override
            public void onItemClick(int id) {
                if (id == -1) {
                    finishFragment();
                }
            }
        });

        LinearLayout root = new LinearLayout(context);
        root.setOrientation(LinearLayout.VERTICAL);
        root.setBackgroundColor(Theme.getColor(Theme.key_windowBackgroundGray));
        int padding = AndroidUtilities.dp(16);
        root.setPadding(padding, padding, padding, padding);

        EditText search = new EditText(context);
        search.setHint("Search vault");
        root.addView(search, new LinearLayout.LayoutParams(LayoutHelper.MATCH_PARENT, LayoutHelper.WRAP_CONTENT));

        ScrollView scrollView = new ScrollView(context);
        LinearLayout listBox = new LinearLayout(context);
        listBox.setOrientation(LinearLayout.VERTICAL);
        scrollView.addView(listBox, new FrameLayout.LayoutParams(FrameLayout.LayoutParams.MATCH_PARENT, FrameLayout.LayoutParams.WRAP_CONTENT));
        root.addView(scrollView, new LinearLayout.LayoutParams(LinearLayout.LayoutParams.MATCH_PARENT, 0, 1f));
        rebuild(context, listBox, "");

        search.addTextChangedListener(new TextWatcher() {
            @Override
            public void beforeTextChanged(CharSequence s, int start, int count, int after) {
            }

            @Override
            public void onTextChanged(CharSequence s, int start, int before, int count) {
                rebuild(context, listBox, s == null ? "" : s.toString());
            }

            @Override
            public void afterTextChanged(Editable s) {
            }
        });

        Button copy = new Button(context);
        copy.setText("Copy vault");
        copy.setOnClickListener(v -> {
            try {
                ClipboardManager cm = (ClipboardManager) context.getSystemService(Context.CLIPBOARD_SERVICE);
                cm.setPrimaryClip(ClipData.newPlainText("RAZ Vault", RazVault.searchText(search.getText().toString())));
                Toast.makeText(context, "Vault copied", Toast.LENGTH_SHORT).show();
            } catch (Throwable ignored) {
            }
        });
        root.addView(copy);

        Button export = new Button(context);
        export.setText("Export ZIP backup (vault + media + settings)");
        export.setOnClickListener(v -> {
            try {
                File file = RazVault.exportZip(context);
                Uri uri = FileProvider.getUriForFile(context, context.getPackageName() + ".provider", file);
                Intent intent = new Intent(Intent.ACTION_SEND);
                intent.setType("application/zip");
                intent.putExtra(Intent.EXTRA_STREAM, uri);
                intent.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION);
                if (getParentActivity() != null) getParentActivity().startActivity(Intent.createChooser(intent, "Export RAZ backup"));
            } catch (Throwable error) {
                Toast.makeText(context, "Export failed: " + error.getMessage(), Toast.LENGTH_SHORT).show();
            }
        });
        root.addView(export);

        Button clear = new Button(context);
        clear.setText("Clear vault");
        clear.setOnClickListener(v -> {
            RazVault.clear();
            rebuild(context, listBox, search.getText().toString());
            Toast.makeText(context, "Vault cleared", Toast.LENGTH_SHORT).show();
        });
        root.addView(clear);

        Button aiVault = new Button(context);
        aiVault.setText("Ask AI about the vault");
        aiVault.setOnClickListener(v -> {
            EditText question = new EditText(context);
            question.setHint("Ask about deleted or edited messages");
            new android.app.AlertDialog.Builder(context).setTitle("AI vault search").setView(question)
                .setPositiveButton("Ask", (d, w) -> {
                    final String q = question.getText().toString().trim();
                    if (q.isEmpty()) return;
                    Toast.makeText(context, "Searching...", Toast.LENGTH_SHORT).show();
                    new Thread(() -> {
                        try {
                            org.json.JSONArray req = new org.json.JSONArray();
                            org.json.JSONObject sys = new org.json.JSONObject();
                            sys.put("role", "system");
                            sys.put("content", "You search the user's RAZ Vault of deleted and edited messages. Answer the question using only the vault entries. List matching entries briefly.");
                            req.put(sys);
                            org.json.JSONObject user = new org.json.JSONObject();
                            user.put("role", "user");
                            user.put("content", "Question: " + q + "\\nVault entries:\\n" + RazVault.searchText(""));
                            req.put(user);
                            org.telegram.messenger.RazAI.complete(req, (text, error) -> {
                                final String message = error != null ? "Error: " + error : (text == null ? "Empty response" : text);
                                AndroidUtilities.runOnUIThread(() -> {
                                    if (getParentActivity() != null) {
                                        new android.app.AlertDialog.Builder(getParentActivity()).setTitle("AI answer").setMessage(message)
                                            .setPositiveButton("Copy", (dd, ww) -> { try { ClipboardManager cm = (ClipboardManager) context.getSystemService(Context.CLIPBOARD_SERVICE); cm.setPrimaryClip(ClipData.newPlainText("RAZ AI answer", message)); Toast.makeText(context, "Copied", Toast.LENGTH_SHORT).show(); } catch (Throwable ignored) {} })
                                            .setNegativeButton("Close", null).show();
                                    } else {
                                        Toast.makeText(context, message, Toast.LENGTH_LONG).show();
                                    }
                                });
                            });
                        } catch (Throwable error) {
                            AndroidUtilities.runOnUIThread(() -> Toast.makeText(context, "AI error: " + error.getMessage(), Toast.LENGTH_LONG).show());
                        }
                    }).start();
                }).setNegativeButton("Cancel", null).show();
        });
        root.addView(aiVault);

        Button encExport = new Button(context);
        encExport.setText("Encrypted backup (password, ZIP + media + settings)");
        encExport.setOnClickListener(v -> {
            EditText pass = new EditText(context);
            pass.setHint("Backup password (at least 4 characters)");
            pass.setInputType(android.text.InputType.TYPE_CLASS_TEXT | android.text.InputType.TYPE_TEXT_VARIATION_PASSWORD);
            new android.app.AlertDialog.Builder(context).setTitle("Encrypted backup").setView(pass)
                .setPositiveButton("Create", (d, w) -> {
                    String password = pass.getText().toString();
                    if (password.length() < 4) {
                        Toast.makeText(context, "Password must be at least 4 characters", Toast.LENGTH_SHORT).show();
                        return;
                    }
                    try {
                        String base64 = RazVault.exportEncryptedBase64(context, password);
                        File file = RazVault.exportEncrypted(context, password);
                        try {
                            ClipboardManager cm = (ClipboardManager) context.getSystemService(Context.CLIPBOARD_SERVICE);
                            cm.setPrimaryClip(ClipData.newPlainText("RAZ encrypted backup", base64));
                        } catch (Throwable ignored) {
                        }
                        Uri uri = FileProvider.getUriForFile(context, context.getPackageName() + ".provider", file);
                        Intent intent = new Intent(Intent.ACTION_SEND);
                        intent.setType("application/octet-stream");
                        intent.putExtra(Intent.EXTRA_STREAM, uri);
                        intent.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION);
                        if (getParentActivity() != null) getParentActivity().startActivity(Intent.createChooser(intent, "Share encrypted RAZ backup"));
                        Toast.makeText(context, "Encrypted backup copied to clipboard and ready to share", Toast.LENGTH_LONG).show();
                    } catch (Throwable error) {
                        Toast.makeText(context, "Encrypted backup failed: " + error.getMessage(), Toast.LENGTH_LONG).show();
                    }
                }).setNegativeButton("Cancel", null).show();
        });
        root.addView(encExport);

        Button encImport = new Button(context);
        encImport.setText("Restore encrypted backup from clipboard");
        encImport.setOnClickListener(v -> {
            EditText pass = new EditText(context);
            pass.setHint("Backup password");
            pass.setInputType(android.text.InputType.TYPE_CLASS_TEXT | android.text.InputType.TYPE_TEXT_VARIATION_PASSWORD);
            EditText data = new EditText(context);
            data.setHint("Paste encrypted backup text (base64)");
            LinearLayout box = new LinearLayout(context);
            box.setOrientation(LinearLayout.VERTICAL);
            box.addView(pass);
            box.addView(data);
            new android.app.AlertDialog.Builder(context).setTitle("Restore encrypted backup").setView(box)
                .setPositiveButton("Restore", (d, w) -> {
                    try {
                        boolean ok = RazVault.importEncrypted(data.getText().toString().trim(), pass.getText().toString());
                        Toast.makeText(context, ok ? "Backup restored" : "Wrong password or invalid backup", Toast.LENGTH_LONG).show();
                        if (ok) rebuild(context, listBox, search.getText().toString());
                    } catch (Throwable error) {
                        Toast.makeText(context, "Restore failed: " + error.getMessage(), Toast.LENGTH_LONG).show();
                    }
                }).setNegativeButton("Cancel", null).show();
        });
        root.addView(encImport);

        fragmentView = root;
        return fragmentView;
    }
}
''', encoding="utf-8")

    (messenger_dir / "RazProxyScraper.java").write_text(r'''package org.telegram.messenger;

import android.content.Context;
import android.widget.Toast;

import org.telegram.utils.proxy.ProxySettings;

import java.io.BufferedReader;
import java.io.InputStreamReader;
import java.net.HttpURLConnection;
import java.net.InetSocketAddress;
import java.net.Socket;
import java.net.URL;
import java.net.URLDecoder;
import java.util.HashSet;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

public final class RazProxyScraper {
    private RazProxyScraper() {
    }

    private static boolean isAlive(String server, int port) {
        try (Socket socket = new Socket()) {
            socket.connect(new InetSocketAddress(server, port), 2500);
            return true;
        } catch (Throwable error) {
            return false;
        }
    }

    public static void scrape(Context context) {
        new Thread(() -> {
            int added = 0;
            int dead = 0;
            int duplicates = 0;
            try {
                HttpURLConnection connection = (HttpURLConnection) new URL("https://t.me/s/ProxyMTProto").openConnection();
                connection.setConnectTimeout(15000);
                connection.setReadTimeout(20000);
                connection.setRequestProperty("User-Agent", "Mozilla/5.0");
                BufferedReader reader = new BufferedReader(new InputStreamReader(connection.getInputStream(), "UTF-8"));
                StringBuilder html = new StringBuilder();
                String line;
                while ((line = reader.readLine()) != null) {
                    html.append(line).append('\n');
                }
                reader.close();
                connection.disconnect();
                Pattern pattern = Pattern.compile("tg://proxy\\?server=([^&<> ]+)&port=(\\d+)&secret=([^&<> ]+)");
                Matcher matcher = pattern.matcher(html.toString());
                HashSet<String> seen = new HashSet<>();
                while (matcher.find()) {
                    try {
                        String server = URLDecoder.decode(matcher.group(1), "UTF-8");
                        int port = Integer.parseInt(matcher.group(2));
                        String secret = URLDecoder.decode(matcher.group(3), "UTF-8");
                        if (secret.endsWith("\"")) secret = secret.substring(0, secret.length() - 1);
                        if (server.endsWith("\"")) server = server.substring(0, server.length() - 1);
                        String key = server + ":" + port + ":" + secret;
                        if (!seen.add(key)) {
                            duplicates++;
                            continue;
                        }
                        if (!isAlive(server, port)) {
                            dead++;
                            continue;
                        }
                        ProxySettings settings = ProxySettings.builder()
                                .setAddress(server)
                                .setPort(port)
                                .setUser("")
                                .setPassword("")
                                .setSecret(secret)
                                .setType(ProxySettings.Type.MTPROTO)
                                .build();
                        SharedConfig.addProxy(new SharedConfig.ProxyInfo(settings));
                        added++;
                    } catch (Throwable ignored) {
                    }
                }
            } catch (Throwable error) {
                FileLog.e("RAZ proxy scraper failed", error);
            }
            final int total = added;
            final int skippedDead = dead;
            final int skippedDuplicate = duplicates;
            AndroidUtilities.runOnUIThread(() -> Toast.makeText(context,
                    "Added " + total + " live proxies (dead " + skippedDead + ", duplicate " + skippedDuplicate + ")",
                    Toast.LENGTH_LONG).show());
        }).start();
    }
}
''', encoding="utf-8")

    (messenger_dir / "RazAIMemory.java").write_text('''package org.telegram.messenger;

import android.content.Context;
import android.content.SharedPreferences;
import org.json.JSONArray;
import org.json.JSONObject;

import java.util.ArrayList;

public final class RazAIMemory {
    private static final String NL = new String(new char[]{(char) 10});
    private static final int MAX_TURNS = 24;
    private static final int MAX_NOTES = 40;
    private static final int MAX_RECENT = 300;
    private static final int MAX_RECENT_CHARS = 24000;

    private RazAIMemory() {
    }

    private static SharedPreferences prefs() {
        return ApplicationLoader.applicationContext.getSharedPreferences("raz_ai_memory", Context.MODE_PRIVATE);
    }

    private static String key(long dialogId) {
        return "chat_" + dialogId;
    }

    private static JSONObject load(long dialogId) {
        try {
            return new JSONObject(prefs().getString(key(dialogId), "{}"));
        } catch (Throwable ignored) {
            return new JSONObject();
        }
    }

    private static void save(long dialogId, JSONObject obj) {
        try {
            prefs().edit().putString(key(dialogId), obj.toString()).apply();
        } catch (Throwable ignored) {
        }
    }

    public static synchronized void addTurn(long dialogId, String role, String content) {
        if (dialogId == 0 || content == null || content.trim().isEmpty()) {
            return;
        }
        try {
            JSONObject obj = load(dialogId);
            JSONArray turns = obj.optJSONArray("turns");
            if (turns == null) {
                turns = new JSONArray();
            }
            JSONObject item = new JSONObject();
            item.put("role", role == null ? "user" : role);
            item.put("content", content.trim());
            item.put("time", System.currentTimeMillis());
            JSONArray next = new JSONArray();
            next.put(item);
            for (int i = 0; i < turns.length() && i < MAX_TURNS - 1; i++) {
                next.put(turns.get(i));
            }
            obj.put("turns", next);
            save(dialogId, obj);
        } catch (Throwable ignored) {
        }
    }

    public static synchronized void addNote(long dialogId, String note) {
        if (dialogId == 0 || note == null || note.trim().isEmpty()) {
            return;
        }
        try {
            String clean = note.trim();
            if (clean.length() > 400) {
                clean = clean.substring(0, 400);
            }
            JSONObject obj = load(dialogId);
            JSONArray notes = obj.optJSONArray("notes");
            if (notes == null) {
                notes = new JSONArray();
            }
            ArrayList<String> list = new ArrayList<>();
            list.add(clean);
            for (int i = 0; i < notes.length() && list.size() < MAX_NOTES; i++) {
                String old = notes.optString(i, "");
                if (!old.isEmpty() && !old.equals(clean) && !list.contains(old)) {
                    list.add(old);
                }
            }
            JSONArray next = new JSONArray();
            for (String s : list) {
                next.put(s);
            }
            obj.put("notes", next);
            save(dialogId, obj);
        } catch (Throwable ignored) {
        }
    }

    public static synchronized void appendRecent(long dialogId, ArrayList<String> lines) {
        if (dialogId == 0 || lines == null || lines.isEmpty()) {
            return;
        }
        try {
            JSONObject obj = load(dialogId);
            JSONArray recent = obj.optJSONArray("recent");
            if (recent == null) {
                recent = new JSONArray();
            }
            ArrayList<String> existing = new ArrayList<>();
            for (int i = 0; i < recent.length(); i++) {
                existing.add(recent.optString(i, ""));
            }
            int start = 0;
            if (!existing.isEmpty()) {
                String lastStored = existing.get(existing.size() - 1);
                int found = -1;
                for (int i = lines.size() - 1; i >= 0; i--) {
                    if (lines.get(i).equals(lastStored)) {
                        found = i;
                        break;
                    }
                }
                if (found >= 0) {
                    start = found + 1;
                } else {
                    boolean allKnown = true;
                    for (String line : lines) {
                        if (!existing.contains(line)) {
                            allKnown = false;
                            break;
                        }
                    }
                    if (allKnown) {
                        return;
                    }
                }
            }
            for (int i = start; i < lines.size(); i++) {
                existing.add(lines.get(i));
            }
            while (existing.size() > MAX_RECENT) {
                existing.remove(0);
            }
            int total = 0;
            for (String s : existing) {
                total += s.length() + 1;
            }
            while (existing.size() > 20 && total > MAX_RECENT_CHARS) {
                total -= existing.remove(0).length() + 1;
            }
            JSONArray next = new JSONArray();
            for (String s : existing) {
                next.put(s);
            }
            obj.put("recent", next);
            save(dialogId, obj);
        } catch (Throwable ignored) {
        }
    }

    public static synchronized String context(long dialogId) {
        if (dialogId == 0) {
            return "";
        }
        try {
            JSONObject obj = load(dialogId);
            StringBuilder out = new StringBuilder();
            JSONArray notes = obj.optJSONArray("notes");
            if (notes != null && notes.length() > 0) {
                out.append("Saved memory notes for this chat:").append(NL);
                for (int i = notes.length() - 1; i >= 0 && out.length() < 2500; i--) {
                    String note = notes.optString(i, "");
                    if (!note.isEmpty()) {
                        out.append("- ").append(note).append(NL);
                    }
                }
            }
            JSONArray recent = obj.optJSONArray("recent");
            if (recent != null && recent.length() > 0) {
                ArrayList<String> tail = new ArrayList<>();
                int chars = 0;
                for (int i = recent.length() - 1; i >= 0; i--) {
                    String line = recent.optString(i, "");
                    if (line.isEmpty()) {
                        continue;
                    }
                    tail.add(0, line);
                    chars += line.length() + 1;
                    if (chars > 5000) {
                        break;
                    }
                }
                out.append("Earlier stored messages of this chat:").append(NL);
                for (String line : tail) {
                    out.append(line).append(NL);
                }
            }
            JSONArray turns = obj.optJSONArray("turns");
            if (turns != null && turns.length() > 0) {
                out.append("Previous conversations with the assistant in this chat:").append(NL);
                int chars = 0;
                ArrayList<String> lines = new ArrayList<>();
                for (int i = turns.length() - 1; i >= 0; i--) {
                    JSONObject turn = turns.optJSONObject(i);
                    if (turn == null) {
                        continue;
                    }
                    String line = turn.optString("role", "user") + ": " + turn.optString("content", "");
                    lines.add(0, line);
                    chars += line.length() + 2;
                    if (chars > 3000) {
                        break;
                    }
                }
                for (String line : lines) {
                    out.append(line).append(NL);
                }
            }
            if (out.length() > 9000) {
                return out.substring(out.length() - 9000);
            }
            return out.toString();
        } catch (Throwable ignored) {
            return "";
        }
    }
}
''', encoding="utf-8")

    (messenger_dir / "RazAI.java").write_text('''package org.telegram.messenger;

import android.app.AlertDialog;
import android.content.Context;
import android.text.InputType;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.Toast;

import org.json.JSONArray;
import org.json.JSONObject;
import org.telegram.tgnet.TLRPC;

import java.io.BufferedReader;
import java.io.InputStream;
import java.io.InputStreamReader;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.util.ArrayList;

public final class RazAI {
    private RazAI() {
    }

    public interface Callback {
        void onResult(String text, String error);
    }

    public static String getProvider() {
        return RazConfig.getString("ai_provider", "openai");
    }

    public static String getApiKey() {
        return RazConfig.getString("ai_api_key", "");
    }

    private static String resolvedProvider() {
        String provider = getProvider().trim().toLowerCase(java.util.Locale.ROOT);
        String key = getApiKey().trim();
        if (provider.isEmpty() || "openai".equals(provider) || "auto".equals(provider)) {
            if (key.startsWith("AIza")) {
                return "gemini";
            }
            if (key.startsWith("sk-or-")) {
                return "openrouter";
            }
            if (key.startsWith("gsk_")) {
                return "groq";
            }
        }
        return provider.isEmpty() ? "openai" : provider;
    }

    public static String getModel() {
        String model = RazConfig.getString("ai_model", "").trim();
        if (!model.isEmpty()) {
            return model;
        }
        String provider = resolvedProvider();
        if ("gemini".equals(provider)) {
            return "gemini-2.5-flash";
        }
        if ("openrouter".equals(provider)) {
            return "openai/gpt-4o-mini";
        }
        if ("groq".equals(provider)) {
            return "llama-3.3-70b-versatile";
        }
        return "gpt-4o-mini";
    }

    public static String getBaseUrl() {
        String custom = RazConfig.getString("ai_base_url", "").trim();
        if (!custom.isEmpty()) {
            while (custom.endsWith("/")) {
                custom = custom.substring(0, custom.length() - 1);
            }
            if (custom.endsWith("/chat/completions")) {
                return custom;
            }
            return custom + "/chat/completions";
        }
        String provider = resolvedProvider();
        if ("gemini".equals(provider)) {
            return "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions";
        }
        if ("openrouter".equals(provider)) {
            return "https://openrouter.ai/api/v1/chat/completions";
        }
        if ("groq".equals(provider)) {
            return "https://api.groq.com/openai/v1/chat/completions";
        }
        return "https://api.openai.com/v1/chat/completions";
    }

    private static String postJson(String url, String key, String payload, boolean geminiNative) throws Exception {
        HttpURLConnection connection = (HttpURLConnection) new URL(url).openConnection();
        connection.setRequestMethod("POST");
        connection.setDoOutput(true);
        connection.setConnectTimeout(20000);
        connection.setReadTimeout(180000);
        connection.setRequestProperty("Content-Type", "application/json");
        connection.setRequestProperty("Accept", "application/json");
        connection.setRequestProperty("User-Agent", "RAZ/1.0 (Android)");
        if (!geminiNative) {
            connection.setRequestProperty("Authorization", "Bearer " + key);
        }
        if ("openrouter".equals(resolvedProvider())) {
            connection.setRequestProperty("HTTP-Referer", "https://github.com/RM007-UI/RAZ-Messenger-Android");
            connection.setRequestProperty("X-Title", "RAZ");
        }
        OutputStream output = connection.getOutputStream();
        output.write(payload.getBytes("UTF-8"));
        output.close();
        int code = connection.getResponseCode();
        InputStream stream = code >= 400 ? connection.getErrorStream() : connection.getInputStream();
        StringBuilder raw = new StringBuilder();
        if (stream != null) {
            BufferedReader reader = new BufferedReader(new InputStreamReader(stream, "UTF-8"));
            String line;
            while ((line = reader.readLine()) != null) {
                raw.append(line);
                raw.append((char) 10);
            }
            reader.close();
        }
        connection.disconnect();
        if (code >= 400) {
            String message = raw.toString().trim();
            try {
                JSONObject errorJson = new JSONObject(message);
                Object err = errorJson.opt("error");
                if (err instanceof JSONObject) {
                    message = ((JSONObject) err).optString("message", message);
                } else if (err != null) {
                    message = String.valueOf(err);
                }
            } catch (Throwable ignored) {
            }
            if (message.length() > 300) {
                message = message.substring(0, 300);
            }
            throw new IllegalStateException("HTTP " + code + ": " + message);
        }
        return raw.toString();
    }

    private static String executeRequest(JSONArray messages, String key) throws Exception {
        String provider = resolvedProvider();
        String custom = RazConfig.getString("ai_base_url", "").trim();
        String model = getModel();
        if ("gemini".equals(provider) && custom.isEmpty()) {
            String cleanModel = model.startsWith("models/") ? model.substring(7) : model;
            StringBuilder systemText = new StringBuilder();
            JSONArray contents = new JSONArray();
            for (int i = 0; i < messages.length(); i++) {
                JSONObject msg = messages.optJSONObject(i);
                if (msg == null) {
                    continue;
                }
                String role = msg.optString("role", "user");
                String text = msg.optString("content", "");
                if ("system".equals(role)) {
                    if (systemText.length() > 0) {
                        systemText.append((char) 10);
                    }
                    systemText.append(text);
                    continue;
                }
                JSONObject content = new JSONObject();
                content.put("role", "assistant".equals(role) ? "model" : "user");
                JSONArray parts = new JSONArray();
                JSONObject part = new JSONObject();
                part.put("text", text);
                parts.put(part);
                content.put("parts", parts);
                contents.put(content);
            }
            JSONObject body = new JSONObject();
            body.put("contents", contents);
            if (systemText.length() > 0) {
                JSONObject sysObj = new JSONObject();
                JSONArray sysParts = new JSONArray();
                JSONObject sysPart = new JSONObject();
                sysPart.put("text", systemText.toString());
                sysParts.put(sysPart);
                sysObj.put("parts", sysParts);
                body.put("system_instruction", sysObj);
            }
            JSONObject config = new JSONObject();
            config.put("temperature", 0.7);
            config.put("maxOutputTokens", 2048);
            body.put("generationConfig", config);
            String url = "https://generativelanguage.googleapis.com/v1beta/models/" + cleanModel
                    + ":generateContent?key=" + java.net.URLEncoder.encode(key, "UTF-8");
            String raw = postJson(url, key, body.toString(), true);
            JSONObject json = new JSONObject(raw);
            JSONArray candidates = json.optJSONArray("candidates");
            StringBuilder out = new StringBuilder();
            if (candidates != null && candidates.length() > 0) {
                JSONObject content = candidates.getJSONObject(0).optJSONObject("content");
                JSONArray parts = content == null ? null : content.optJSONArray("parts");
                if (parts != null) {
                    for (int i = 0; i < parts.length(); i++) {
                        JSONObject part = parts.optJSONObject(i);
                        if (part != null) {
                            out.append(part.optString("text", ""));
                        }
                    }
                }
            }
            return out.toString().trim();
        }
        JSONObject body = new JSONObject();
        body.put("model", model);
        body.put("messages", messages);
        body.put("temperature", 0.7);
        String raw = postJson(getBaseUrl(), key, body.toString(), false);
        JSONObject json = new JSONObject(raw);
        String result = "";
        JSONArray choices = json.optJSONArray("choices");
        if (choices != null && choices.length() > 0) {
            JSONObject message = choices.getJSONObject(0).optJSONObject("message");
            if (message != null) {
                Object content = message.opt("content");
                if (content instanceof String) {
                    result = ((String) content).trim();
                } else if (content instanceof JSONArray) {
                    StringBuilder builder = new StringBuilder();
                    JSONArray parts = (JSONArray) content;
                    for (int i = 0; i < parts.length(); i++) {
                        Object part = parts.opt(i);
                        if (part instanceof JSONObject) {
                            builder.append(((JSONObject) part).optString("text", ""));
                        }
                    }
                    result = builder.toString().trim();
                }
            }
        }
        return result;
    }

    public static void complete(final JSONArray messages, final Callback callback) {
        if (callback == null) {
            return;
        }
        final String key = getApiKey();
        if (key == null || key.trim().isEmpty()) {
            AndroidUtilities.runOnUIThread(() -> callback.onResult(null, "Set your AI API key in RAZ AI settings first."));
            return;
        }
        new Thread(() -> {
            String result = null;
            String error = null;
            try {
                result = executeRequest(messages, key.trim());
                if (result == null || result.isEmpty()) {
                    try {
                        Thread.sleep(500);
                        result = executeRequest(messages, key.trim());
                    } catch (Throwable retryError) {
                        error = retryError.getMessage() == null ? retryError.getClass().getSimpleName() : retryError.getMessage();
                    }
                }
                if (error == null && (result == null || result.isEmpty())) {
                    error = "The AI returned an empty response.";
                }
            } catch (Throwable throwable) {
                try {
                    Thread.sleep(500);
                    result = executeRequest(messages, key.trim());
                    error = null;
                } catch (Throwable retryError) {
                    Throwable cause = retryError;
                    error = cause.getMessage() == null ? cause.getClass().getSimpleName() : cause.getMessage();
                }
                if (error != null) {
                    FileLog.e("RAZ AI request failed", throwable);
                }
            }
            final String finalResult = result;
            final String finalError = error;
            AndroidUtilities.runOnUIThread(() -> callback.onResult(finalResult, finalError));
        }).start();
    }

    public static boolean hasApiKey() {
        String key = getApiKey();
        return key != null && !key.trim().isEmpty();
    }

    public static void showApiSettings(final Context context, final Runnable onSaved) {
        if (context == null) {
            return;
        }
        LinearLayout box = new LinearLayout(context);
        box.setOrientation(LinearLayout.VERTICAL);
        int padding = AndroidUtilities.dp(16);
        box.setPadding(padding, padding, padding, padding);
        EditText provider = new EditText(context);
        provider.setHint("Provider: openai, gemini, openrouter, groq, custom");
        provider.setText(getProvider());
        box.addView(provider);
        EditText key = new EditText(context);
        key.setHint("API key (Gemini, OpenAI, OpenRouter or Groq)");
        key.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_VARIATION_PASSWORD);
        key.setText(getApiKey());
        box.addView(key);
        EditText model = new EditText(context);
        model.setHint("Model (optional, leave empty for default)");
        model.setText(RazConfig.getString("ai_model", ""));
        box.addView(model);
        EditText base = new EditText(context);
        base.setHint("Base URL (optional, for custom OpenAI-compatible API)");
        base.setText(RazConfig.getString("ai_base_url", ""));
        box.addView(base);
        ScrollView scroll = new ScrollView(context);
        scroll.addView(box);
        new AlertDialog.Builder(context).setTitle("RAZ AI settings").setView(scroll)
                .setPositiveButton("Save", (dialog, which) -> {
                    String p = provider.getText().toString().trim().toLowerCase(java.util.Locale.ROOT);
                    if (p.isEmpty()) {
                        p = "openai";
                    }
                    RazConfig.setString("ai_provider", p);
                    RazConfig.setString("ai_api_key", key.getText().toString().trim());
                    RazConfig.setString("ai_model", model.getText().toString().trim());
                    RazConfig.setString("ai_base_url", base.getText().toString().trim());
                    Toast.makeText(context, "AI settings saved", Toast.LENGTH_SHORT).show();
                    if (onSaved != null) {
                        onSaved.run();
                    }
                })
                .setNegativeButton("Cancel", null)
                .show();
    }

    public static String transcriptFromMessages(int account, ArrayList<MessageObject> list, int maxMessages) {
        if (list == null || list.isEmpty() || maxMessages <= 0) {
            return "";
        }
        try {
            String nl = new String(new char[]{(char) 10});
            ArrayList<String> lines = new ArrayList<>();
            for (int i = list.size() - 1; i >= 0 && lines.size() < maxMessages; i--) {
                try {
                    MessageObject mo = list.get(i);
                    if (mo == null || mo.messageOwner == null || mo.messageOwner.action != null) {
                        continue;
                    }
                    String text = null;
                    if (mo.messageOwner.message != null && !mo.messageOwner.message.trim().isEmpty()) {
                        text = mo.messageOwner.message.trim();
                    } else if (mo.caption != null) {
                        String caption = mo.caption.toString().trim();
                        if (!caption.isEmpty()) {
                            text = caption;
                        }
                    }
                    if (text == null) {
                        continue;
                    }
                    if (text.length() > 500) {
                        text = text.substring(0, 500) + "...";
                    }
                    String time = new java.text.SimpleDateFormat("HH:mm", java.util.Locale.US).format(new java.util.Date((long) mo.messageOwner.date * 1000L));
                    String name = fromName(account, mo.messageOwner);
                    lines.add(0, name + " [" + time + "]: " + text);
                } catch (Throwable ignored) {
                }
            }
            StringBuilder builder = new StringBuilder();
            for (int i = 0; i < lines.size(); i++) {
                builder.append(lines.get(i)).append(nl);
            }
            return builder.toString();
        } catch (Throwable error) {
            FileLog.e("RAZ AI live transcript", error);
            return "";
        }
    }

    public static ArrayList<Long> getAllowedChats() {
        ArrayList<Long> ids = new ArrayList<>();
        try {
            String raw = RazConfig.getString("ai_allowed_chats", "");
            for (String part : raw.split(",")) {
                part = part.trim();
                if (part.isEmpty()) {
                    continue;
                }
                try {
                    long value = Long.parseLong(part);
                    if (value != 0 && !ids.contains(value)) {
                        ids.add(value);
                    }
                } catch (Throwable ignored) {
                }
            }
        } catch (Throwable ignored) {
        }
        return ids;
    }

    public static boolean isChatAllowed(long dialogId) {
        return dialogId != 0 && getAllowedChats().contains(dialogId);
    }

    public static void setChatAllowed(long dialogId, boolean allowed) {
        if (dialogId == 0) {
            return;
        }
        ArrayList<Long> ids = getAllowedChats();
        if (allowed) {
            if (!ids.contains(dialogId)) {
                ids.add(dialogId);
            }
        } else {
            ids.remove(Long.valueOf(dialogId));
        }
        StringBuilder builder = new StringBuilder();
        for (Long id : ids) {
            if (builder.length() > 0) {
                builder.append(",");
            }
            builder.append(id);
        }
        RazConfig.setString("ai_allowed_chats", builder.toString());
    }

    public static String chatTitle(int account, long dialogId) {
        try {
            MessagesController controller = MessagesController.getInstance(account);
            if (dialogId > 0) {
                TLRPC.User user = controller.getUser(dialogId);
                if (user != null) {
                    return UserObject.getUserName(user);
                }
            } else if (dialogId < 0) {
                TLRPC.Chat chat = controller.getChat(-dialogId);
                if (chat != null && chat.title != null) {
                    return chat.title;
                }
            }
        } catch (Throwable ignored) {
        }
        String saved = RazConfig.getString("chat_title_" + dialogId, "");
        return saved.isEmpty() ? ("Chat " + dialogId) : saved;
    }

    private static String fromName(int account, TLRPC.Message message) {
        try {
            long fromId = 0;
            if (message.from_id instanceof TLRPC.TL_peerUser) {
                fromId = message.from_id.user_id;
            } else if (message.from_id instanceof TLRPC.TL_peerChat) {
                fromId = -message.from_id.chat_id;
            } else if (message.from_id instanceof TLRPC.TL_peerChannel) {
                fromId = -message.from_id.channel_id;
            } else if (message.dialog_id > 0) {
                fromId = message.dialog_id;
            }
            MessagesController controller = MessagesController.getInstance(account);
            if (fromId > 0) {
                TLRPC.User user = controller.getUser(fromId);
                if (user != null) {
                    return UserObject.getUserName(user);
                }
            } else if (fromId < 0) {
                TLRPC.Chat chat = controller.getChat(-fromId);
                if (chat != null && chat.title != null) {
                    return chat.title;
                }
            }
        } catch (Throwable ignored) {
        }
        return "Unknown";
    }

    public static String chatHistory(int account, long dialogId, int maxMessages) {
        StringBuilder builder = new StringBuilder();
        try {
            MessagesController controller = MessagesController.getInstance(account);
            TLRPC.Dialog dialog = controller.dialogs_dict.get(dialogId);
            int top = dialog != null ? dialog.top_message : 0;
            if (top <= 0) {
                return "";
            }
            ArrayList<TLRPC.Message> messages = new ArrayList<>();
            for (int i = 0; i < maxMessages * 3 && top - i > 0 && messages.size() < maxMessages; i++) {
                try {
                    TLRPC.Message message = controller.getMessagesStorage().getMessage(dialogId, top - i);
                    if (message != null && message.message != null && !message.message.trim().isEmpty()) {
                        messages.add(0, message);
                    }
                } catch (Throwable ignored) {
                }
            }
            for (int i = 0; i < messages.size(); i++) {
                TLRPC.Message message = messages.get(i);
                builder.append(fromName(account, message)).append(": ").append(message.message).append("\\n");
                if (builder.length() > 12000) {
                    break;
                }
            }
        } catch (Throwable error) {
            FileLog.e("RAZ AI history", error);
        }
        return builder.toString();
    }

    public static String allowedContext(int account, int maxPerChat) {
        StringBuilder builder = new StringBuilder();
        for (Long id : getAllowedChats()) {
            if (id == null) {
                continue;
            }
            String history = chatHistory(account, id, maxPerChat);
            if (!history.isEmpty()) {
                builder.append("### Chat: ").append(chatTitle(account, id)).append("\\n").append(history).append("\\n");
            }
            if (builder.length() > 16000) {
                break;
            }
        }
        return builder.toString();
    }
}
''', encoding="utf-8")

    (messenger_dir / "RazTracker.java").write_text('''package org.telegram.messenger;

import android.content.Context;
import android.content.SharedPreferences;
import org.json.JSONArray;
import org.json.JSONObject;
import org.telegram.tgnet.TLRPC;

import java.text.SimpleDateFormat;
import java.util.Date;
import java.util.Locale;

public final class RazTracker {
    private static final int MAX_PER_USER = 100;

    private RazTracker() {
    }

    private static SharedPreferences prefs() {
        return ApplicationLoader.applicationContext.getSharedPreferences("raz_tracker", Context.MODE_PRIVATE);
    }

    private static void record(int account, long userId, String field, String oldValue, String newValue) {
        if (!RazConfig.getBool("track_profile_changes", true) || userId <= 0 || field == null) {
            return;
        }
        try {
            JSONArray array = new JSONArray(prefs().getString("user_" + userId, "[]"));
            JSONObject item = new JSONObject();
            item.put("time", System.currentTimeMillis());
            item.put("field", field);
            item.put("old", oldValue == null ? "" : oldValue);
            item.put("new", newValue == null ? "" : newValue);
            JSONArray next = new JSONArray();
            next.put(item);
            for (int i = 0; i < array.length() && i < MAX_PER_USER - 1; i++) {
                next.put(array.get(i));
            }
            prefs().edit().putString("user_" + userId, next.toString()).apply();
            RazVault.recordProfile(account, userId, field, oldValue, newValue);
        } catch (Throwable ignored) {
        }
    }

    public static void observeUser(int account, TLRPC.User oldUser, TLRPC.User newUser) {
        if (!RazConfig.getBool("track_profile_changes", true) || oldUser == null || newUser == null || newUser.id <= 0 || newUser.min) {
            return;
        }
        try {
            String oldName = UserObject.getUserName(oldUser);
            String newName = UserObject.getUserName(newUser);
            if (oldName != null && newName != null && !oldName.equals(newName)) {
                record(account, newUser.id, "Name", oldName, newName);
            }
            String oldUsername = oldUser.username == null ? "" : oldUser.username;
            String newUsername = newUser.username == null ? "" : newUser.username;
            if (!oldUsername.equals(newUsername)) {
                record(account, newUser.id, "Username", oldUsername, newUsername);
            }
            String oldPhone = oldUser.phone == null ? "" : oldUser.phone;
            String newPhone = newUser.phone == null ? "" : newUser.phone;
            if (!oldPhone.isEmpty() && !newPhone.isEmpty() && !oldPhone.equals(newPhone)) {
                record(account, newUser.id, "Phone", oldPhone, newPhone);
            }
            long oldPhoto = oldUser.photo != null ? oldUser.photo.photo_id : 0;
            long newPhoto = newUser.photo != null ? newUser.photo.photo_id : 0;
            if (oldPhoto != newPhoto) {
                record(account, newUser.id, "Photo", oldPhoto > 0 ? ("#" + oldPhoto) : "none", newPhoto > 0 ? ("#" + newPhoto) : "none");
            }
        } catch (Throwable ignored) {
        }
    }

    public static void observeUserFull(int account, long userId, TLRPC.UserFull oldInfo, TLRPC.UserFull newInfo) {
        if (!RazConfig.getBool("track_profile_changes", true) || oldInfo == null || newInfo == null || userId <= 0) {
            return;
        }
        try {
            String oldAbout = oldInfo.about == null ? "" : oldInfo.about;
            String newAbout = newInfo.about == null ? "" : newInfo.about;
            if (!oldAbout.equals(newAbout) && !newAbout.isEmpty()) {
                record(account, userId, "Bio", oldAbout, newAbout);
            }
        } catch (Throwable ignored) {
        }
    }

    private static String formatTime(long time) {
        try {
            String custom = RazConfig.formatCalendarPattern("yyyy-MM-dd HH:mm", time);
            if (custom != null && !custom.isEmpty()) {
                return custom;
            }
            return new SimpleDateFormat("yyyy-MM-dd HH:mm", Locale.US).format(new Date(time));
        } catch (Throwable ignored) {
            return "";
        }
    }

    public static String profileChanges(long userId) {
        if (!RazConfig.getBool("track_profile_changes", true) || userId <= 0) {
            return "";
        }
        try {
            JSONArray array = new JSONArray(prefs().getString("user_" + userId, "[]"));
            if (array.length() == 0) {
                return "";
            }
            StringBuilder builder = new StringBuilder();
            builder.append("\\nProfile changes (RAZ):");
            int shown = 0;
            for (int i = 0; i < array.length() && shown < 4; i++) {
                JSONObject item = array.getJSONObject(i);
                builder.append("\\n• ").append(item.optString("field", "")).append(": ");
                String oldValue = item.optString("old", "");
                String newValue = item.optString("new", "");
                if (!oldValue.isEmpty()) {
                    builder.append(oldValue).append(" -> ");
                }
                builder.append(newValue).append(" (").append(formatTime(item.optLong("time", 0))).append(")");
                shown++;
            }
            return builder.toString();
        } catch (Throwable ignored) {
            return "";
        }
    }
}
''', encoding="utf-8")

    (messenger_dir / "RazLock.java").write_text('''package org.telegram.messenger;

import android.app.AlertDialog;
import android.content.Context;
import android.text.InputType;
import android.widget.EditText;
import android.widget.Toast;

import org.telegram.ui.LaunchActivity;

import java.util.ArrayList;
import java.util.HashSet;
import java.util.Map;

public final class RazLock {
    private static final HashSet<Long> unlocked = new HashSet<>();

    private RazLock() {
    }

    public static String getPin() {
        return RazConfig.getString("lock_pin", "");
    }

    public static boolean hasPin() {
        return !getPin().isEmpty();
    }

    public static void setPin(String pin) {
        RazConfig.setString("lock_pin", pin == null ? "" : pin.trim());
        unlocked.clear();
    }

    public static boolean checkPin(String pin) {
        return hasPin() && getPin().equals(pin == null ? "" : pin.trim());
    }

    public static boolean isLocked(long dialogId) {
        return dialogId != 0 && RazConfig.getBool("locked_chat_" + dialogId, false);
    }

    public static boolean isHidden(long dialogId) {
        return dialogId != 0 && RazConfig.getBool("hidden_chat_" + dialogId, false);
    }

    public static void setLocked(long dialogId, String title, boolean locked) {
        if (dialogId == 0) {
            return;
        }
        RazConfig.setBool("locked_chat_" + dialogId, locked);
        if (title != null && !title.isEmpty()) {
            RazConfig.setString("chat_title_" + dialogId, title);
        }
        unlocked.remove(dialogId);
    }

    public static void setHidden(long dialogId, String title, boolean hidden) {
        if (dialogId == 0) {
            return;
        }
        RazConfig.setBool("hidden_chat_" + dialogId, hidden);
        if (title != null && !title.isEmpty()) {
            RazConfig.setString("chat_title_" + dialogId, title);
        }
    }

    public static void markUnlocked(long dialogId) {
        unlocked.add(dialogId);
    }

    public static boolean needsUnlock(long dialogId) {
        return dialogId != 0 && isLocked(dialogId) && !unlocked.contains(dialogId);
    }

    public static boolean needsSettingsUnlock() {
        return hasPin() && !unlocked.contains(0L);
    }

    public static void markSettingsUnlocked() {
        unlocked.add(0L);
    }

    public static ArrayList<Long> markedDialogs(String prefix) {
        ArrayList<Long> ids = new ArrayList<>();
        try {
            Map<String, ?> all = RazConfig.allPrefs();
            for (String key : all.keySet()) {
                if (key != null && key.startsWith(prefix)) {
                    try {
                        long id = Long.parseLong(key.substring(prefix.length()));
                        if (RazConfig.getBool(key, false)) {
                            ids.add(id);
                        }
                    } catch (Throwable ignored) {
                    }
                }
            }
        } catch (Throwable ignored) {
        }
        return ids;
    }

    public static boolean canUseBiometric(Context context) {
        try {
            if (context == null) {
                return false;
            }
            return androidx.biometric.BiometricManager.from(context).canAuthenticate(androidx.biometric.BiometricManager.Authenticators.BIOMETRIC_WEAK) == androidx.biometric.BiometricManager.BIOMETRIC_SUCCESS;
        } catch (Throwable error) {
            return false;
        }
    }

    public static void promptUnlock(final Context context, final long dialogId, final Runnable onUnlocked, final Runnable onCancelled) {
        if (context == null) {
            if (onCancelled != null) {
                AndroidUtilities.runOnUIThread(onCancelled);
            }
            return;
        }
        if (canUseBiometric(context) && promptBiometric(context, dialogId, onUnlocked, onCancelled)) {
            return;
        }
        if (!hasPin()) {
            Toast.makeText(context, "Set a RAZ lock PIN or enroll a fingerprint first", Toast.LENGTH_LONG).show();
            if (onCancelled != null) {
                AndroidUtilities.runOnUIThread(onCancelled);
            }
            return;
        }
        showPinDialog(context, dialogId, onUnlocked, onCancelled);
    }

    private static boolean promptBiometric(final Context context, final long dialogId, final Runnable onUnlocked, final Runnable onCancelled) {
        try {
            androidx.fragment.app.FragmentActivity activity = LaunchActivity.instance;
            if (activity == null && context instanceof androidx.fragment.app.FragmentActivity) {
                activity = (androidx.fragment.app.FragmentActivity) context;
            }
            if (activity == null || activity.isFinishing() || activity.isDestroyed()) {
                return false;
            }
            final androidx.biometric.BiometricPrompt prompt = new androidx.biometric.BiometricPrompt(activity,
                    androidx.core.content.ContextCompat.getMainExecutor(activity),
                    new androidx.biometric.BiometricPrompt.AuthenticationCallback() {
                        @Override
                        public void onAuthenticationSucceeded(androidx.biometric.BiometricPrompt.AuthenticationResult result) {
                            markUnlocked(dialogId);
                            if (onUnlocked != null) {
                                AndroidUtilities.runOnUIThread(onUnlocked);
                            }
                        }

                        @Override
                        public void onAuthenticationError(int errorCode, CharSequence errString) {
                            if (errorCode == androidx.biometric.BiometricPrompt.ERROR_NEGATIVE_BUTTON) {
                                if (hasPin()) {
                                    showPinDialog(context, dialogId, onUnlocked, onCancelled);
                                } else if (onCancelled != null) {
                                    AndroidUtilities.runOnUIThread(onCancelled);
                                }
                            } else if (errorCode == androidx.biometric.BiometricPrompt.ERROR_USER_CANCELED
                                    || errorCode == androidx.biometric.BiometricPrompt.ERROR_CANCELED) {
                                if (onCancelled != null) {
                                    AndroidUtilities.runOnUIThread(onCancelled);
                                }
                            } else if (hasPin()) {
                                showPinDialog(context, dialogId, onUnlocked, onCancelled);
                            } else if (onCancelled != null) {
                                AndroidUtilities.runOnUIThread(onCancelled);
                            }
                        }
                    });
            androidx.biometric.BiometricPrompt.PromptInfo info = new androidx.biometric.BiometricPrompt.PromptInfo.Builder()
                    .setTitle("Unlock chat")
                    .setSubtitle("Confirm your fingerprint or biometrics")
                    .setAllowedAuthenticators(androidx.biometric.BiometricManager.Authenticators.BIOMETRIC_WEAK)
                    .setNegativeButtonText(hasPin() ? "Use PIN" : "Cancel")
                    .setConfirmationRequired(false)
                    .build();
            prompt.authenticate(info);
            return true;
        } catch (Throwable error) {
            FileLog.e("RAZ biometric unlock failed", error);
            return false;
        }
    }

    private static void showPinDialog(final Context context, final long dialogId, final Runnable onUnlocked, final Runnable onCancelled) {
        try {
            EditText input = new EditText(context);
            input.setInputType(InputType.TYPE_CLASS_NUMBER | InputType.TYPE_NUMBER_VARIATION_PASSWORD);
            input.setHint("Enter RAZ PIN");
            new AlertDialog.Builder(context)
                    .setTitle("Locked chat")
                    .setView(input)
                    .setPositiveButton("Unlock", (dialog, which) -> {
                        if (checkPin(input.getText().toString())) {
                            markUnlocked(dialogId);
                            if (onUnlocked != null) {
                                AndroidUtilities.runOnUIThread(onUnlocked);
                            }
                        } else {
                            Toast.makeText(context, "Wrong PIN", Toast.LENGTH_SHORT).show();
                            if (onCancelled != null) {
                                AndroidUtilities.runOnUIThread(onCancelled);
                            }
                        }
                    })
                    .setNegativeButton("Cancel", (dialog, which) -> {
                        if (onCancelled != null) {
                            AndroidUtilities.runOnUIThread(onCancelled);
                        }
                    })
                    .setOnCancelListener(dialog -> {
                        if (onCancelled != null) {
                            AndroidUtilities.runOnUIThread(onCancelled);
                        }
                    })
                    .show();
        } catch (Throwable error) {
            if (onCancelled != null) {
                AndroidUtilities.runOnUIThread(onCancelled);
            }
        }
    }
}
''', encoding="utf-8")

    (ui_dir / "RazAiOverlay.java").write_text(r'''package org.telegram.ui;

import android.content.Context;
import android.text.InputType;
import android.util.TypedValue;
import android.view.Gravity;
import android.view.View;
import android.widget.Button;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.TextView;

import org.json.JSONArray;
import org.json.JSONObject;
import org.telegram.messenger.AndroidUtilities;
import org.telegram.messenger.RazAI;
import org.telegram.messenger.RazAIMemory;
import org.telegram.ui.ActionBar.Theme;
import org.telegram.ui.Components.RazGlassDrawable;

import java.util.ArrayList;
import java.util.Locale;

/** Inline live AI assistant panel shown above the message input box. */
public class RazAiOverlay {
    private static final String NL = new String(new char[]{(char) 10});

    public interface Source {
        String liveTranscript();
        String draft();
        void useText(String text);
    }

    private RazAiOverlay() {
    }

    public static void show(final Context context, final int account, final long dialogId, final Source source) {
        if (context == null || dialogId == 0 || source == null) {
            return;
        }
        final Panel panel = new Panel(context, account, dialogId, source, null);
        final android.app.AlertDialog dialog = new android.app.AlertDialog.Builder(context)
                .setView(panel)
                .setNegativeButton("Close", null)
                .create();
        panel.setOnClose(() -> dialog.dismiss());
        dialog.show();
        panel.open();
    }

    public static class Panel extends LinearLayout {
        private final Context context;
        private final int account;
        private final long dialogId;
        private final Source source;
        private final TextView answerView;
        private final TextView statusView;
        private final LinearLayout suggestionsBox;
        private final EditText input;
        private final Button sendButton;
        private Runnable onClose;
        private boolean started;
        private boolean busy;

        public Panel(Context context, int account, long dialogId, Source source, Runnable onClose) {
            super(context);
            this.context = context;
            this.account = account;
            this.dialogId = dialogId;
            this.source = source;
            this.onClose = onClose;
            setOrientation(VERTICAL);
            setPadding(AndroidUtilities.dp(14), AndroidUtilities.dp(10), AndroidUtilities.dp(14), AndroidUtilities.dp(12));
            setBackground(new RazGlassDrawable(AndroidUtilities.dp(24), AndroidUtilities.dp(1)));
            setClipToOutline(true);
            setElevation(AndroidUtilities.dp(6));

            LinearLayout header = new LinearLayout(context);
            header.setOrientation(HORIZONTAL);
            header.setGravity(Gravity.CENTER_VERTICAL);
            TextView title = new TextView(context);
            title.setText("✦ RAZ AI");
            title.setTypeface(AndroidUtilities.bold());
            title.setTextSize(TypedValue.COMPLEX_UNIT_DIP, 15);
            title.setTextColor(Theme.getColor(Theme.key_windowBackgroundWhiteBlackText));
            header.addView(title, new LayoutParams(0, LayoutParams.WRAP_CONTENT, 1f));
            TextView api = new TextView(context);
            api.setText("API key");
            api.setTextSize(TypedValue.COMPLEX_UNIT_DIP, 12);
            api.setTextColor(Theme.getColor(Theme.key_chat_addContact));
            api.setPadding(AndroidUtilities.dp(8), AndroidUtilities.dp(4), AndroidUtilities.dp(8), AndroidUtilities.dp(4));
            api.setOnClickListener(v -> RazAI.showApiSettings(context, this::refreshLabels));
            header.addView(api);
            TextView close = new TextView(context);
            close.setText("✕");
            close.setTextSize(TypedValue.COMPLEX_UNIT_DIP, 16);
            close.setTextColor(Theme.getColor(Theme.key_windowBackgroundWhiteGrayText));
            close.setPadding(AndroidUtilities.dp(10), AndroidUtilities.dp(4), AndroidUtilities.dp(4), AndroidUtilities.dp(4));
            close.setOnClickListener(v -> {
                if (onClose != null) {
                    onClose.run();
                } else {
                    setVisibility(GONE);
                }
            });
            header.addView(close);
            addView(header, new LayoutParams(LayoutParams.MATCH_PARENT, LayoutParams.WRAP_CONTENT));

            statusView = new TextView(context);
            statusView.setText("Live · " + RazAI.getProvider() + " · " + RazAI.getModel());
            statusView.setTextSize(TypedValue.COMPLEX_UNIT_DIP, 10.5f);
            statusView.setTextColor(Theme.getColor(Theme.key_windowBackgroundWhiteGrayText));
            addView(statusView, new LayoutParams(LayoutParams.MATCH_PARENT, LayoutParams.WRAP_CONTENT));

            ScrollView scroll = new ScrollView(context);
            scroll.setVerticalScrollBarEnabled(true);
            answerView = new TextView(context);
            answerView.setText("Reading the latest messages of this chat...");
            answerView.setTextSize(TypedValue.COMPLEX_UNIT_DIP, 13.5f);
            answerView.setTextColor(Theme.getColor(Theme.key_windowBackgroundWhiteBlackText));
            answerView.setLineSpacing(AndroidUtilities.dp(2), 1f);
            answerView.setPadding(0, AndroidUtilities.dp(6), 0, AndroidUtilities.dp(6));
            answerView.setTextIsSelectable(true);
            scroll.addView(answerView, new LayoutParams(LayoutParams.MATCH_PARENT, LayoutParams.WRAP_CONTENT));
            addView(scroll, new LayoutParams(LayoutParams.MATCH_PARENT, AndroidUtilities.dp(138)));

            suggestionsBox = new LinearLayout(context);
            suggestionsBox.setOrientation(VERTICAL);
            addView(suggestionsBox, new LayoutParams(LayoutParams.MATCH_PARENT, LayoutParams.WRAP_CONTENT));

            LinearLayout inputRow = new LinearLayout(context);
            inputRow.setOrientation(HORIZONTAL);
            inputRow.setGravity(Gravity.CENTER_VERTICAL);
            input = new EditText(context);
            input.setHint("Ask about this chat...");
            input.setTextSize(TypedValue.COMPLEX_UNIT_DIP, 14);
            input.setTextColor(Theme.getColor(Theme.key_windowBackgroundWhiteBlackText));
            input.setHintTextColor(Theme.getColor(Theme.key_windowBackgroundWhiteGrayText));
            input.setMaxLines(3);
            input.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_FLAG_MULTI_LINE | InputType.TYPE_TEXT_FLAG_CAP_SENTENCES);
            inputRow.addView(input, new LayoutParams(0, LayoutParams.WRAP_CONTENT, 1f));
            sendButton = new Button(context);
            sendButton.setAllCaps(false);
            sendButton.setText("Send");
            sendButton.setOnClickListener(v -> {
                final String prompt = input.getText().toString().trim();
                if (prompt.isEmpty()) {
                    ask(null, true);
                } else {
                    input.setText("");
                    ask(prompt, false);
                }
            });
            inputRow.addView(sendButton, new LayoutParams(LayoutParams.WRAP_CONTENT, AndroidUtilities.dp(40)));
            addView(inputRow, new LayoutParams(LayoutParams.MATCH_PARENT, LayoutParams.WRAP_CONTENT));
        }

        public void setOnClose(Runnable onClose) {
            this.onClose = onClose;
        }

        public void open() {
            if (started) {
                if (!busy) {
                    ask(null, true);
                }
                return;
            }
            started = true;
            ask(null, true);
        }

        public void refreshLabels() {
            statusView.setText("Live · " + RazAI.getProvider() + " · " + RazAI.getModel());
        }

        private void ask(final String typedPrompt, final boolean auto) {
            if (busy) {
                return;
            }
            if (!RazAI.hasApiKey()) {
                answerView.setText("Add your AI API key to start. It is stored only on this device.");
                RazAI.showApiSettings(context, () -> {
                    refreshLabels();
                    started = true;
                    ask(null, true);
                });
                return;
            }
            final String transcript;
            try {
                String live = source.liveTranscript();
                transcript = live == null ? "" : live;
            } catch (Throwable error) {
                answerView.setText("Could not read this chat.");
                return;
            }
            busy = true;
            sendButton.setEnabled(false);
            suggestionsBox.removeAllViews();
            answerView.setText("Thinking...");
            final String memory = RazAIMemory.context(dialogId);
            final String chatTitle = RazAI.chatTitle(account, dialogId);
            final String draft = source.draft() == null ? "" : source.draft().trim();
            final String finalPrompt;
            if (auto) {
                StringBuilder p = new StringBuilder();
                p.append("Look at the latest live messages of this chat and tell the user briefly what is happening and what they should do next.");
                if (!draft.isEmpty()) {
                    p.append(" Draft in the message box: ").append(draft);
                }
                p.append(" Suggest up to 3 short replies. Answer in the language of the chat.");
                finalPrompt = p.toString();
            } else {
                finalPrompt = typedPrompt == null ? "" : typedPrompt;
            }
            new Thread(() -> {
                try {
                    if (!transcript.isEmpty()) {
                        ArrayList<String> lines = new ArrayList<>();
                        for (String line : transcript.split(NL)) {
                            if (line != null && !line.trim().isEmpty()) {
                                lines.add(line.trim());
                            }
                        }
                        RazAIMemory.appendRecent(dialogId, lines);
                    }
                    StringBuilder system = new StringBuilder();
                    system.append("You are RAZ AI, a live assistant inside the RAZ Telegram app, embedded above the message box of the chat ").append(chatTitle).append(". ");
                    system.append("You see the live messages of the current chat only and keep a private memory for this chat only. Never use other chats. ");
                    system.append("Reply briefly and clearly in the language of the chat. For reply suggestions, put each suggestion on its own line exactly as: REPLY: <text>. ");
                    system.append("If you learn a durable fact about this chat or its people, add up to 2 lines at the end as: MEMORY: <fact>. ");
                    system.append("Do not invent messages.").append(NL);
                    system.append(NL).append("[Memory of this chat]").append(NL).append(memory == null || memory.isEmpty() ? "(empty)" : memory).append(NL);
                    system.append(NL).append("[Live messages of this chat, newest last]").append(NL).append(transcript.isEmpty() ? "(no text messages)" : transcript);
                    JSONArray request = new JSONArray();
                    JSONObject sys = new JSONObject();
                    sys.put("role", "system");
                    sys.put("content", system.toString());
                    request.put(sys);
                    JSONObject user = new JSONObject();
                    user.put("role", "user");
                    user.put("content", finalPrompt);
                    request.put(user);
                    RazAI.complete(request, (text, error) -> {
                        busy = false;
                        sendButton.setEnabled(true);
                        if (error != null || text == null) {
                            answerView.setText("Error: " + (error == null ? "empty response" : error) + NL + "Tap API key to check your key, provider and model.");
                            return;
                        }
                        RazAIMemory.addTurn(dialogId, "user", finalPrompt);
                        RazAIMemory.addTurn(dialogId, "assistant", text);
                        ArrayList<String> replies = new ArrayList<>();
                        StringBuilder shown = new StringBuilder();
                        for (String rawLine : text.split(NL)) {
                            String line = rawLine.trim();
                            String upper = line.toUpperCase(Locale.ROOT);
                            if (upper.startsWith("MEMORY:")) {
                                String note = line.substring(7).trim();
                                if (!note.isEmpty()) {
                                    RazAIMemory.addNote(dialogId, note);
                                }
                                continue;
                            }
                            if (upper.startsWith("REPLY:")) {
                                String reply = cleanReply(line.substring(6).trim());
                                if (!reply.isEmpty() && !replies.contains(reply)) {
                                    replies.add(reply);
                                }
                                continue;
                            }
                            if (!line.isEmpty()) {
                                shown.append(rawLine).append(NL);
                            }
                        }
                        String visible = shown.toString().trim();
                        if (visible.isEmpty()) {
                            visible = replies.isEmpty() ? "Done." : "Suggested replies:";
                        }
                        answerView.setText(visible);
                        suggestionsBox.removeAllViews();
                        for (int i = 0; i < replies.size() && i < 4; i++) {
                            final String reply = replies.get(i);
                            Button button = new Button(context);
                            button.setAllCaps(false);
                            button.setText(reply);
                            button.setTextSize(TypedValue.COMPLEX_UNIT_DIP, 12.5f);
                            button.setOnClickListener(v -> {
                                try {
                                    source.useText(reply);
                                } catch (Throwable ignored) {
                                }
                            });
                            suggestionsBox.addView(button, new LayoutParams(LayoutParams.MATCH_PARENT, AndroidUtilities.dp(38)));
                        }
                    });
                } catch (Throwable error) {
                    busy = false;
                    AndroidUtilities.runOnUIThread(() -> {
                        sendButton.setEnabled(true);
                        answerView.setText("Error: " + (error.getMessage() == null ? error.getClass().getSimpleName() : error.getMessage()));
                    });
                }
            }).start();
        }

        private static String cleanReply(String reply) {
            String result = reply == null ? "" : reply.trim();
            while (result.startsWith("-") || result.startsWith("*") || result.startsWith("•")) {
                result = result.substring(1).trim();
            }
            if (result.length() > 2 && Character.isDigit(result.charAt(0)) && (result.charAt(1) == '.' || result.charAt(1) == ')')) {
                result = result.substring(2).trim();
            }
            char doubleQuote = (char) 34;
            char singleQuote = (char) 39;
            if (result.length() >= 2 && ((result.charAt(0) == doubleQuote && result.charAt(result.length() - 1) == doubleQuote) || (result.charAt(0) == singleQuote && result.charAt(result.length() - 1) == singleQuote))) {
                result = result.substring(1, result.length() - 1).trim();
            }
            return result;
        }
    }
}
''', encoding="utf-8")

    (ui_dir / "RazLockActivity.java").write_text('''package org.telegram.ui;

import android.content.Context;
import android.util.TypedValue;
import android.view.View;
import android.widget.Button;
import android.widget.FrameLayout;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.TextView;
import android.widget.Toast;

import org.telegram.messenger.AndroidUtilities;
import org.telegram.messenger.R;
import org.telegram.messenger.RazAI;
import org.telegram.messenger.RazLock;
import org.telegram.ui.ActionBar.ActionBar;
import org.telegram.ui.ActionBar.BaseFragment;
import org.telegram.ui.ActionBar.Theme;
import org.telegram.ui.Components.LayoutHelper;

import java.util.ArrayList;

public class RazLockActivity extends BaseFragment {

    private void rebuild(Context context, LinearLayout list) {
        list.removeAllViews();
        ArrayList<Long> locked = RazLock.markedDialogs("locked_chat_");
        ArrayList<Long> hidden = RazLock.markedDialogs("hidden_chat_");
        if (locked.isEmpty() && hidden.isEmpty()) {
            TextView empty = new TextView(context);
            empty.setText("No locked or hidden chats. Open a chat menu and use the RAZ items to lock or hide it.");
            empty.setTextColor(Theme.getColor(Theme.key_windowBackgroundWhiteBlackText));
            list.addView(empty);
            return;
        }
        for (int i = 0; i < locked.size(); i++) {
            final long id = locked.get(i);
            addRow(context, list, "Locked", id, v -> {
                RazLock.setLocked(id, null, false);
                rebuild(context, list);
                Toast.makeText(context, "Chat unlocked", Toast.LENGTH_SHORT).show();
            }, "Unlock");
        }
        for (int i = 0; i < hidden.size(); i++) {
            final long id = hidden.get(i);
            addRow(context, list, "Hidden", id, v -> {
                RazLock.setHidden(id, null, false);
                rebuild(context, list);
                Toast.makeText(context, "Chat visible again", Toast.LENGTH_SHORT).show();
            }, "Show");
        }
    }

    private void addRow(Context context, LinearLayout list, String type, long dialogId, View.OnClickListener action, String actionLabel) {
        LinearLayout row = new LinearLayout(context);
        row.setOrientation(LinearLayout.HORIZONTAL);
        row.setPadding(0, AndroidUtilities.dp(8), 0, AndroidUtilities.dp(8));
        TextView text = new TextView(context);
        text.setText(type + ": " + RazAI.chatTitle(currentAccount, dialogId) + " (" + dialogId + ")");
        text.setTextColor(Theme.getColor(Theme.key_windowBackgroundWhiteBlackText));
        text.setTextSize(TypedValue.COMPLEX_UNIT_DIP, 15);
        row.addView(text, new LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f));
        Button button = new Button(context);
        button.setText(actionLabel);
        button.setOnClickListener(action);
        row.addView(button);
        list.addView(row, new LinearLayout.LayoutParams(LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT));
    }

    @Override
    public View createView(Context context) {
        actionBar.setBackButtonImage(R.drawable.ic_ab_back);
        actionBar.setAllowOverlayTitle(true);
        actionBar.setTitle("Locked and hidden chats");
        actionBar.setActionBarMenuOnItemClick(new ActionBar.ActionBarMenuOnItemClick() {
            @Override
            public void onItemClick(int id) {
                if (id == -1) {
                    finishFragment();
                }
            }
        });

        ScrollView scrollView = new ScrollView(context);
        scrollView.setBackgroundColor(Theme.getColor(Theme.key_windowBackgroundGray));
        LinearLayout list = new LinearLayout(context);
        list.setOrientation(LinearLayout.VERTICAL);
        int padding = AndroidUtilities.dp(16);
        list.setPadding(padding, padding, padding, padding);
        scrollView.addView(list, new FrameLayout.LayoutParams(LayoutHelper.MATCH_PARENT, LayoutHelper.WRAP_CONTENT));
        rebuild(context, list);
        fragmentView = scrollView;
        return fragmentView;
    }
}
''', encoding="utf-8")

    # Add filter keywords and backup/vault buttons to RazSettingsActivity.
    raz_settings_path = ui_dir / "RazSettingsActivity.java"
    raz_settings = raz_settings_path.read_text(encoding="utf-8")
    raz_settings = one(
        r'import android\.content\.Context;\n',
        'import android.content.ClipData;\nimport android.content.ClipboardManager;\nimport android.content.Context;\nimport android.content.Intent;\nimport android.net.Uri;\nimport android.widget.Button;\nimport android.widget.EditText;\nimport android.widget.Toast;\n',
        raz_settings,
        "RazSettingsActivity imports",
    )
    raz_settings = one(
        r'(        fragmentView = scrollView;\n        return fragmentView;\n    \}\n\})',
        '        EditText keywords = new EditText(context);\n'
        '        keywords.setHint("Filter keywords, separated by comma");\n'
        '        keywords.setText(RazConfig.getFilterKeywords());\n'
        '        list.addView(keywords, new LinearLayout.LayoutParams(LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT));\n'
        '        Button saveKeywords = new Button(context);\n'
        '        saveKeywords.setText("Save filter keywords");\n'
        '        saveKeywords.setOnClickListener(v -> { RazConfig.setFilterKeywords(keywords.getText().toString()); Toast.makeText(context, "Filter saved", Toast.LENGTH_SHORT).show(); });\n'
        '        list.addView(saveKeywords);\n'
        '        Button export = new Button(context);\n'
        '        export.setText("Backup settings to clipboard");\n'
        '        export.setOnClickListener(v -> { try { ClipboardManager cm = (ClipboardManager) context.getSystemService(Context.CLIPBOARD_SERVICE); cm.setPrimaryClip(ClipData.newPlainText("RAZ settings", RazConfig.exportJson())); Toast.makeText(context, "Settings copied", Toast.LENGTH_SHORT).show(); } catch (Throwable ignored) {} });\n'
        '        list.addView(export);\n'
        '        Button importButton = new Button(context);\n'
        '        importButton.setText("Restore settings from clipboard");\n'
        '        importButton.setOnClickListener(v -> { try { ClipboardManager cm = (ClipboardManager) context.getSystemService(Context.CLIPBOARD_SERVICE); String raw = cm.getPrimaryClip().getItemAt(0).coerceToText(context).toString(); boolean ok = RazConfig.importJson(raw); Toast.makeText(context, ok ? "Settings restored" : "Invalid backup", Toast.LENGTH_SHORT).show(); } catch (Throwable ignored) { Toast.makeText(context, "Invalid backup", Toast.LENGTH_SHORT).show(); } });\n'
        '        list.addView(importButton);\n'
        '        Button vault = new Button(context);\n'
        '        vault.setText("Open RAZ Vault (deleted / edited messages)");\n'
        '        vault.setOnClickListener(v -> presentFragment(new RazVaultActivity()));\n'
        '        list.addView(vault);\n'
        '        Button proxy = new Button(context);\n'
        '        proxy.setText("Fetch MTProto proxies from @ProxyMTProto");\n'
        '        proxy.setOnClickListener(v -> org.telegram.messenger.RazProxyScraper.scrape(context));\n'
        '        list.addView(proxy);\n'
        '        Button calendar = new Button(context);\n'
        '        calendar.setText("Calendar: " + RazConfig.getCalendarType() + " (tap to switch)");\n'
        '        calendar.setOnClickListener(v -> { String next = RazConfig.nextCalendarType(); calendar.setText("Calendar: " + next + " (tap to switch)"); Toast.makeText(context, "Calendar: " + next, Toast.LENGTH_SHORT).show(); });\n'
        '        list.addView(calendar);\n'
        '        Button translator = new Button(context);\n'
        '        translator.setText("Translation provider: " + RazConfig.getTranslatorProvider() + " (tap to configure)");\n'
        '        translator.setOnClickListener(v -> {\n'
        '            LinearLayout box = new LinearLayout(context);\n'
        '            box.setOrientation(LinearLayout.VERTICAL);\n'
        '            int pad = AndroidUtilities.dp(16);\n'
        '            box.setPadding(pad, pad, pad, pad);\n'
        '            EditText providerInput = new EditText(context);\n'
        '            providerInput.setHint("Provider: google, bing, yandex, deepl, openai");\n'
        '            providerInput.setText(RazConfig.getTranslatorProvider());\n'
        '            box.addView(providerInput);\n'
        '            EditText keyInput = new EditText(context);\n'
        '            keyInput.setHint("API key for selected provider (empty for Google)");\n'
        '            keyInput.setText(RazConfig.getTranslatorKey(RazConfig.getTranslatorProvider()));\n'
        '            box.addView(keyInput);\n'
        '            new android.app.AlertDialog.Builder(context).setTitle("Translator provider").setView(box)\n'
        '                .setPositiveButton("Save", (d, w) -> { String p = providerInput.getText().toString().trim().toLowerCase(java.util.Locale.ROOT); if (p.isEmpty()) p = "google"; RazConfig.setString("translator_provider", p); RazConfig.setString("translator_key_" + p, keyInput.getText().toString().trim()); RazConfig.setBool("translator_online", true); translator.setText("Translation provider: " + p + " (tap to configure)"); Toast.makeText(context, "Translator saved", Toast.LENGTH_SHORT).show(); })\n'
        '                .setNegativeButton("Cancel", null).show();\n'
        '        });\n'
        '        list.addView(translator);\n'
        '        Button aiButton = new Button(context);\n'
        '        aiButton.setText("RAZ AI assistant API settings (your own key and model)");\n'
        '        aiButton.setOnClickListener(v -> org.telegram.messenger.RazAI.showApiSettings(context, null));\n'
        '        list.addView(aiButton);\n'
        '        Button videoQuality = new Button(context);\n'
        '        final Runnable razVideoLabel = () -> {\n'
        '            String label;\n'
        '            try {\n'
        '                label = org.telegram.utils.settings.SharedSettings.roundVideoOutputResolution.get().getSize() + "p · " + org.telegram.utils.settings.SharedSettings.roundVideoFrameRate.get().getValue() + "fps";\n'
        '            } catch (Throwable error) {\n'
        '                label = "480p · 30fps";\n'
        '            }\n'
        '            videoQuality.setText("Video message quality: " + label + " (tap to switch 480/1080/4K)");\n'
        '        };\n'
        '        razVideoLabel.run();\n'
        '        videoQuality.setOnClickListener(v -> {\n'
        '            try {\n'
        '                org.telegram.utils.camera.roundvideo.RoundVideoSession.OutputResolution current = org.telegram.utils.settings.SharedSettings.roundVideoOutputResolution.get();\n'
        '                org.telegram.utils.settings.SharedSettings.roundVideoCamera2Enabled.set(true);\n'
        '                org.telegram.utils.settings.SharedSettings.roundVideoCameraResolution.set(org.telegram.utils.camera.roundvideo.RoundVideoSession.CameraResolution.HIGH);\n'
        '                if (current == org.telegram.utils.camera.roundvideo.RoundVideoSession.OutputResolution.P480 || current == org.telegram.utils.camera.roundvideo.RoundVideoSession.OutputResolution.P360) {\n'
        '                    org.telegram.utils.settings.SharedSettings.roundVideoOutputResolution.set(org.telegram.utils.camera.roundvideo.RoundVideoSession.OutputResolution.P1080);\n'
        '                    org.telegram.utils.settings.SharedSettings.roundVideoFrameRate.set(org.telegram.utils.camera.roundvideo.RoundVideoSession.FrameRate.FPS_60);\n'
        '                    org.telegram.utils.settings.SharedSettings.roundVideoVideoBitrate.set(8000000);\n'
        '                } else if (current == org.telegram.utils.camera.roundvideo.RoundVideoSession.OutputResolution.P1080) {\n'
        '                    org.telegram.utils.settings.SharedSettings.roundVideoOutputResolution.set(org.telegram.utils.camera.roundvideo.RoundVideoSession.OutputResolution.P2160);\n'
        '                    org.telegram.utils.settings.SharedSettings.roundVideoFrameRate.set(org.telegram.utils.camera.roundvideo.RoundVideoSession.FrameRate.FPS_30);\n'
        '                    org.telegram.utils.settings.SharedSettings.roundVideoVideoBitrate.set(28000000);\n'
        '                } else {\n'
        '                    org.telegram.utils.settings.SharedSettings.roundVideoOutputResolution.set(org.telegram.utils.camera.roundvideo.RoundVideoSession.OutputResolution.P480);\n'
        '                    org.telegram.utils.settings.SharedSettings.roundVideoFrameRate.set(org.telegram.utils.camera.roundvideo.RoundVideoSession.FrameRate.FPS_30);\n'
        '                    org.telegram.utils.settings.SharedSettings.roundVideoVideoBitrate.set(1200000);\n'
        '                }\n'
        '                Toast.makeText(context, "Video message quality saved. New recordings use it.", Toast.LENGTH_SHORT).show();\n'
        '            } catch (Throwable error) {\n'
        '                Toast.makeText(context, "Video quality error: " + error.getMessage(), Toast.LENGTH_LONG).show();\n'
        '            }\n'
        '            razVideoLabel.run();\n'
        '        });\n'
        '        list.addView(videoQuality);\n'
        '        Button pinButton = new Button(context);\n'
        '        pinButton.setText(RazConfig.getString("lock_pin", "").isEmpty() ? "Set chat lock PIN (fingerprint also works if enrolled)" : "Change or clear chat lock PIN (fingerprint also works)");\n'
        '        pinButton.setOnClickListener(v -> {\n'
        '            EditText pinInput = new EditText(context);\n'
        '            pinInput.setHint("Lock PIN (4+ digits, empty clears it)");\n'
        '            pinInput.setInputType(android.text.InputType.TYPE_CLASS_NUMBER | android.text.InputType.TYPE_NUMBER_VARIATION_PASSWORD);\n'
        '            pinInput.setText(RazConfig.getString("lock_pin", ""));\n'
        '            new android.app.AlertDialog.Builder(context).setTitle("Chat lock PIN").setView(pinInput)\n'
        '                .setPositiveButton("Save", (d, w) -> { String pin = pinInput.getText().toString().trim(); if (!pin.isEmpty() && pin.length() < 4) { Toast.makeText(context, "PIN must be at least 4 digits", Toast.LENGTH_SHORT).show(); return; } org.telegram.messenger.RazLock.setPin(pin); pinButton.setText(pin.isEmpty() ? "Set chat lock PIN (fingerprint also works if enrolled)" : "Change or clear chat lock PIN (fingerprint also works)"); Toast.makeText(context, pin.isEmpty() ? "Lock PIN cleared" : "Lock PIN saved", Toast.LENGTH_SHORT).show(); })\n'
        '                .setNegativeButton("Cancel", null).show();\n'
        '        });\n'
        '        list.addView(pinButton);\n'
        '        Button lockManager = new Button(context);\n'
        '        lockManager.setText("Locked and hidden chats");\n'
        '        lockManager.setOnClickListener(v -> presentFragment(new RazLockActivity()));\n'
        '        list.addView(lockManager);\n'
        '        fragmentView = scrollView;\n'
        '        return fragmentView;\n'
        '    }\n'
        '}',
        raz_settings,
        "RazSettingsActivity tools",
    )
    raz_settings_path.write_text(raz_settings, encoding="utf-8")

    # Message filters: filter message text before display.
    message_object = message_object_path.read_text(encoding="utf-8")
    message_object = one(
        r'        messageText = formattedMessage;\n',
        '        messageText = org.telegram.messenger.RazConfig.filterMessageText(formattedMessage);\n',
        message_object,
        "MessageObject filter text",
    )
    # Save secret media: treat TTL media as normal when enabled.
    message_object = one(
        r'(    public boolean isSecretMedia\(\) \{\n)',
        r'\1        if (org.telegram.messenger.RazConfig.getBool("save_secret_media", true)) {\n            return false;\n        }\n',
        message_object,
        "MessageObject.isSecretMedia",
    )
    message_object = one(
        r'(    public boolean isSecret\(\) \{\n)',
        r'\1        if (org.telegram.messenger.RazConfig.getBool("save_secret_media", true)) {\n            return false;\n        }\n',
        message_object,
        "MessageObject.isSecret",
    )
    message_object = one(
        r'(    public static boolean isSecretPhotoOrVideo\(TLRPC\.Message message\) \{\n)',
        r'\1        if (org.telegram.messenger.RazConfig.getBool("save_secret_media", true)) {\n            return false;\n        }\n',
        message_object,
        "MessageObject.isSecretPhotoOrVideo",
    )
    message_object = one(
        r'(    public boolean deleted;\n)',
        r'\1    public boolean razDeleted;\n',
        message_object,
        "MessageObject razDeleted field",
    )
    message_object_path.write_text(message_object, encoding="utf-8")

    # Message ID and media size next to the timestamp, plus voice-to-music save.
    message_cell_path = ui_dir / "Cells/ChatMessageCell.java"
    message_cell = message_cell_path.read_text(encoding="utf-8")
    message_cell = one(
        r'(        if \(signString != null\) \{\n)',
        '        if (currentMessageObject.messageOwner != null) {\n'
        '            if (org.telegram.messenger.RazConfig.getBool("show_msg_id", true) && currentMessageObject.getId() > 0) {\n'
        '                timeString = timeString + " #" + currentMessageObject.getId();\n'
        '            }\n'
        '            if (org.telegram.messenger.RazConfig.getBool("show_file_size", true)) {\n'
        '                String razSize = org.telegram.messenger.RazConfig.mediaSizeSuffix(currentMessageObject.messageOwner);\n'
        '                if (razSize != null) {\n'
        '                    timeString = timeString + " " + razSize;\n'
        '                }\n'
        '            }\n'
        '        }\n'
        r'\1',
        message_cell,
        "ChatMessageCell time extra",
    )
    message_cell = one(
        r'(        timeTextWidth = timeWidth = \(int\) Math\.ceil\(Theme\.chat_timePaint\.measureText\(currentTimeString, 0, currentTimeString == null \? 0 : currentTimeString\.length\(\)\)\);\n)',
        '        if (messageObject != null && (messageObject.razDeleted || org.telegram.messenger.RazVault.isDeleted(messageObject.getDialogId(), messageObject.getId()))) {\n'
        '            messageObject.razDeleted = true;\n'
        '            android.text.SpannableStringBuilder razTime = new android.text.SpannableStringBuilder();\n'
        '            if (currentTimeString != null) {\n'
        '                razTime.append(currentTimeString);\n'
        '            }\n'
        '            if (razTime.length() > 0) {\n'
        '                razTime.append("  ");\n'
        '            }\n'
        '            int razStart = razTime.length();\n'
        '            razTime.append("deleted");\n'
        '            razTime.setSpan(new android.text.style.ForegroundColorSpan(0xFFE53935), razStart, razTime.length(), android.text.Spanned.SPAN_EXCLUSIVE_EXCLUSIVE);\n'
        '            currentTimeString = razTime;\n'
        '        }\n'
        r'\1',
        message_cell,
        "ChatMessageCell deleted badge",
    )
    message_cell_path.write_text(message_cell, encoding="utf-8")

    chat = chat_path.read_text(encoding="utf-8")
    chat = one(
        r'                    if \(messageObject\.isMusic\(\) && !noforwards\) \{\n                        canSaveMusicCount\+\+;\n',
        '                    if (org.telegram.messenger.RazConfig.getBool("voice_as_music", true) && messageObject.isVoice() && !messageObject.isVoiceOnce() && !noforwards) {\n'
        '                        canSaveMusicCount++;\n'
        '                    } else if (messageObject.isMusic() && !noforwards) {\n'
        '                        canSaveMusicCount++;\n',
        chat,
        "ChatActivity voice save as music",
    )
    # Copy attribution in the main copy path.
    chat = one(
        r'                    CharSequence caption = getMessageCaption\(selectedObject, selectedObjectGroup\);\n                    if \(caption != null\) \{\n                        AndroidUtilities\.addToClipboard\(caption\);\n                    \} else \{\n                        AndroidUtilities\.addToClipboard\(getMessageContent\(selectedObject, 0, false\)\);\n                    \}',
        '                    CharSequence caption = getMessageCaption(selectedObject, selectedObjectGroup);\n'
        '                    CharSequence razCopy = caption != null ? caption : getMessageContent(selectedObject, 0, false);\n'
        '                    if (org.telegram.messenger.RazConfig.getBool("copy_attribution", true)) {\n'
        '                        String razName = currentChat != null && currentChat.title != null ? currentChat.title : (currentUser != null ? UserObject.getUserName(currentUser) : "");\n'
        '                        if (!TextUtils.isEmpty(razName)) {\n'
        '                            razCopy = TextUtils.concat("[", razName, "] " + (char) 10, razCopy);\n'
        '                        }\n'
        '                    }\n'
        '                    AndroidUtilities.addToClipboard(razCopy);',
        chat,
        "ChatActivity copy attribution",
    )
    # Save all secret media modes: photos, videos, voice-once and round-once.
    chat = one(
        r'\} else if \(message\.needDrawBluredPreview\(\)\) \{\n                Runnable openAction = sendSecretMessageRead',
        '} else if (message.needDrawBluredPreview() && !(org.telegram.messenger.RazConfig.getBool("save_secret_media", true) && !message.hasExtendedMediaPreview())) {\n                Runnable openAction = sendSecretMessageRead',
        chat,
        "ChatActivity secret media tap path",
    )
    chat = one(
        r'\} else if \(selectedObject\.isMusic\(\) && !noforwardsOrPaidMedia && !selectedObject\.isVoiceOnce\(\) && !selectedObject\.isRoundOnce\(\)\) \{',
        '} else if (selectedObject.isMusic() && (!noforwardsOrPaidMedia || org.telegram.messenger.RazConfig.getBool("save_secret_media", true)) && ((!selectedObject.isVoiceOnce() && !selectedObject.isRoundOnce()) || org.telegram.messenger.RazConfig.getBool("save_secret_media", true))) {',
        chat,
        "ChatActivity secret media music menu",
    )
    chat = one(
        r'\} else if \(selectedObject\.isDocument\(\) && !noforwardsOrPaidMedia && !selectedObject\.isVoiceOnce\(\) && !selectedObject\.isRoundOnce\(\)\) \{',
        '} else if ((selectedObject.isDocument() || (org.telegram.messenger.RazConfig.getBool("save_secret_media", true) && (selectedObject.isVoiceOnce() || selectedObject.isRoundOnce()))) && (!noforwardsOrPaidMedia || org.telegram.messenger.RazConfig.getBool("save_secret_media", true)) && ((!selectedObject.isVoiceOnce() && !selectedObject.isRoundOnce()) || org.telegram.messenger.RazConfig.getBool("save_secret_media", true))) {',
        chat,
        "ChatActivity secret media document menu",
    )
    chat = one(
        r'\} else if \(type == 6 && !noforwardsOrPaidMedia && !selectedObject\.hasRevealedExtendedMedia\(\)\) \{\n                    if \(!selectedObject\.needDrawBluredPreview\(\) && !selectedObject\.isVoiceOnce\(\) && !selectedObject\.isRoundOnce\(\)\) \{',
        '} else if (type == 6 && (!noforwardsOrPaidMedia || org.telegram.messenger.RazConfig.getBool("save_secret_media", true)) && !selectedObject.hasRevealedExtendedMedia()) {\n                    if ((!selectedObject.needDrawBluredPreview() && !selectedObject.isVoiceOnce() && !selectedObject.isRoundOnce()) || org.telegram.messenger.RazConfig.getBool("save_secret_media", true)) {',
        chat,
        "ChatActivity secret media gallery menu",
    )
    chat = one(
        r'if \(type == 4 && !noforwardsOrPaidMedia && !selectedObject\.hasRevealedExtendedMedia\(\) && !selectedObject\.needDrawBluredPreview\(\)\) \{',
        'if (type == 4 && (!noforwardsOrPaidMedia || org.telegram.messenger.RazConfig.getBool("save_secret_media", true)) && !selectedObject.hasRevealedExtendedMedia() && (!selectedObject.needDrawBluredPreview() || org.telegram.messenger.RazConfig.getBool("save_secret_media", true))) {',
        chat,
        "ChatActivity secret media video menu",
    )
    chat = one(
        r'\} else if \(selectedObject\.isMusic\(\) && !selectedObject\.isVoiceOnce\(\) && !selectedObject\.isRoundOnce\(\)\) \{',
        '} else if (selectedObject.isMusic() && ((!selectedObject.isVoiceOnce() && !selectedObject.isRoundOnce()) || org.telegram.messenger.RazConfig.getBool("save_secret_media", true))) {',
        chat,
        "ChatActivity secret media video music menu",
    )
    chat = one(
        r'\} else if \(!selectedObject\.isVideo\(\) && selectedObject\.getDocument\(\) != null && !selectedObject\.isVoiceOnce\(\) && !selectedObject\.isRoundOnce\(\)\) \{',
        '} else if (!selectedObject.isVideo() && selectedObject.getDocument() != null && ((!selectedObject.isVoiceOnce() && !selectedObject.isRoundOnce()) || org.telegram.messenger.RazConfig.getBool("save_secret_media", true))) {',
        chat,
        "ChatActivity secret media video document menu",
    )
    chat = one(
        r'if \(messageObject\.isVoiceOnce\(\) \|\| messageObject\.isRoundOnce\(\)\) \{\n                if \(secretVoicePlayer != null && secretVoicePlayer\.isShown\(\)\) return false;',
        'if ((messageObject.isVoiceOnce() || messageObject.isRoundOnce()) && !org.telegram.messenger.RazConfig.getBool("save_secret_media", true)) {\n                if (secretVoicePlayer != null && secretVoicePlayer.isShown()) return false;',
        chat,
        "ChatActivity secret voice normal playback",
    )
    chat = one(
        r'(        \} else if \(id == NotificationCenter\.messagesDeleted\) \{\n            boolean scheduled = \(Boolean\) args\[2\];\n            if \(scheduled != \(chatMode == MODE_SCHEDULED\)\) \{\n                return;\n            \}\n)',
        r'\1            if (!scheduled && org.telegram.messenger.RazConfig.getBool("keep_deleted_messages", true) && !(args.length > 4 && (boolean) args[4]) && !(args.length > 3 && (boolean) args[3])) {\n'
        '                long razChannelId = (Long) args[1];\n'
        '                if (ChatObject.isChannel(currentChat) ? (razChannelId != 0 && razChannelId != -dialog_id) : razChannelId != 0) {\n'
        '                    return;\n'
        '                }\n'
        '                ArrayList<Integer> razKeepIds = (ArrayList<Integer>) args[0];\n'
        '                if (razKeepIds != null) {\n'
        '                    for (int razIndex = 0; razIndex < razKeepIds.size(); razIndex++) {\n'
        '                        int razId = razKeepIds.get(razIndex);\n'
        '                        org.telegram.messenger.RazVault.markDeleted(dialog_id, razId);\n'
        '                        MessageObject razMsg = messagesDict[0] != null ? messagesDict[0].get(razId) : null;\n'
        '                        if (razMsg == null && messagesDict.length > 1 && messagesDict[1] != null) {\n'
        '                            razMsg = messagesDict[1].get(razId);\n'
        '                        }\n'
        '                        if (razMsg != null) {\n'
        '                            razMsg.razDeleted = true;\n'
        '                            razMsg.deleted = false;\n'
        '                        }\n'
        '                    }\n'
        '                    if (chatAdapter != null) {\n'
        '                        chatAdapter.notifyDataSetChanged(true);\n'
        '                    }\n'
        '                }\n'
        '                return;\n'
        '            }\n',
        chat,
        "ChatActivity keep deleted messages",
    )
    chat_path.write_text(chat, encoding="utf-8")

    # Profile: mutual contact badge and ID/DC display.
    profile = profile_path.read_text(encoding="utf-8")
    profile = one(
        r'            CharSequence newString = UserObject\.getUserName\(user\);\n',
        '            CharSequence newString = UserObject.getUserName(user);\n'
        '            if (org.telegram.messenger.RazConfig.getBool("mutual_badge", true) && user.mutual_contact) {\n'
        '                newString = TextUtils.concat(newString, " \u2713");\n'
        '            }\n'
        '            if (org.telegram.messenger.RazConfig.getBool("show_profile_id_dc", true)) {\n'
        '                long razId = userId != 0 ? userId : chatId;\n'
        '                if (razId > 0) {\n'
        '                    newString = TextUtils.concat(newString, "  [ID " + razId + " | DC" + getConnectionsManager().getCurrentDatacenterId() + "]");\n'
        '                }\n'
        '            }\n',
        profile,
        "ProfileActivity ID/DC and mutual badge",
    )
    profile = one(
        r'(        \} else if \(position == phoneRow \|\| position == numberRow\) \{\n            if \(editRow\(view, position\)\) return true;\n)',
        '        } else if (position == phoneRow || position == numberRow) {\n'
        '            if (org.telegram.messenger.RazConfig.getBool("hide_phone", true) && position == phoneRow) {\n'
        '                return true;\n'
        '            }\n'
        '            if (editRow(view, position)) return true;\n',
        profile,
        "ProfileActivity hide phone click",
    )
    profile = one(
        r'        \} else if \(position == phoneRow\) \{\n            textToCopy = user\.phone;',
        '        } else if (position == phoneRow) {\n'
        '            if (org.telegram.messenger.RazConfig.getBool("hide_phone", true)) {\n'
        '                return false;\n'
        '            }\n'
        '            textToCopy = user.phone;',
        profile,
        "ProfileActivity hide phone copy",
    )
    profile_path.write_text(profile, encoding="utf-8")

    # Settings header: ID/DC and custom calendar date.
    settings_path = ui_dir / "SettingsActivity.java"
    settings_source = settings_path.read_text(encoding="utf-8")
    settings_source = one(
        r'(        final String username = UserObject\.getPublicUsername\(user\);\n)',
        '        if (user != null) {\n'
        '            sb.append(" \u2022 ID ").append(UserConfig.getInstance(currentAccount).getClientUserId());\n'
        '            sb.append(" \u2022 DC").append(getConnectionsManager().getCurrentDatacenterId());\n'
        '        }\n'
        '        if (org.telegram.messenger.RazConfig.getBool("custom_calendar", true)) {\n'
        '            sb.append(" \u2022 ").append(org.telegram.messenger.RazConfig.todayCalendar());\n'
        '        }\n'
        r'\1',
        settings_source,
        "SettingsActivity header ID/DC and calendar",
    )
    settings_path.write_text(settings_source, encoding="utf-8")

    # Local unlimited pinned chats: raise client-side pin limit.
    dialogs = dialogs_path.read_text(encoding="utf-8")
    dialogs = one(
        r'            int maxPinnedCount;\n            if \(containsFilter && filter != null\) \{',
        '            int maxPinnedCount;\n'
        '            if (org.telegram.messenger.RazConfig.getBool("local_unlimited_pins", true)) {\n'
        '                maxPinnedCount = 1000;\n'
        '            } else if (containsFilter && filter != null) {',
        dialogs,
        "DialogsActivity pinned limit",
    )
    dialogs_path.write_text(dialogs, encoding="utf-8")

    # Save protected stories to gallery.
    peer_stories_path = ui_dir / "Stories/PeerStoriesView.java"
    peer_stories = peer_stories_path.read_text(encoding="utf-8")
    peer_stories = one(
        r'                if \(allowShare\) \{\n                    allowShare = currentStory\.allowScreenshots\(\) && currentStory\.storyItem\.isPublic;\n                \}\n                if \(allowShare\) \{\n                    allowShare = currentStory\.storyItem\.pinned \|\| !StoriesUtilities\.isExpired\(currentAccount, currentStory\.storyItem\);\n                \}\n                allowRepost = allowShare;',
        '                if (org.telegram.messenger.RazConfig.getBool("save_protected_stories", true)) {\n'
        '                    allowShare = allowRepost = true;\n'
        '                } else {\n'
        '                    if (allowShare) {\n'
        '                        allowShare = currentStory.allowScreenshots() && currentStory.storyItem.isPublic;\n'
        '                    }\n'
        '                    if (allowShare) {\n'
        '                        allowShare = currentStory.storyItem.pinned || !StoriesUtilities.isExpired(currentAccount, currentStory.storyItem);\n'
        '                    }\n'
        '                    allowRepost = allowShare;\n'
        '                }',
        peer_stories,
        "PeerStoriesView protected stories",
    )
    peer_stories_path.write_text(peer_stories, encoding="utf-8")

    # Vault capture for deleted and edited messages, plus optional deletion guard.
    messages_controller = messages_controller_path.read_text(encoding="utf-8")
    messages_controller = one(
        r'                arrayList\.addAll\(update\.messages\);\n            \} else if \(baseUpdate instanceof TL_update\.TL_updateDeleteQuickReplyMessages\) \{',
        '                arrayList.addAll(update.messages);\n'
        '                RazVault.recordDelete(currentAccount, 0, update.messages);\n'
        '            } else if (baseUpdate instanceof TL_update.TL_updateDeleteQuickReplyMessages) {',
        messages_controller,
        "MessagesController vault delete",
    )
    messages_controller = one(
        r'                arrayList\.addAll\(update\.messages\);\n            \} else if \(baseUpdate instanceof TL_update\.TL_updateChannel\) \{',
        '                arrayList.addAll(update.messages);\n'
        '                RazVault.recordDelete(currentAccount, dialogId, update.messages, this);\n'
        '            } else if (baseUpdate instanceof TL_update.TL_updateChannel) {',
        messages_controller,
        "MessagesController vault channel delete",
    )
    messages_controller = one(
        r'(                MessageObject\.getDialogId\(message\);\n\n                ConcurrentHashMap<Long, Integer> read_max)',
        '                MessageObject.getDialogId(message);\n'
        '                if (!fromGetDifference) {\n'
        '                    try {\n'
        '                        TLRPC.Message razOld = getMessagesStorage().getMessage(message.dialog_id, message.id);\n'
        '                        RazVault.recordEdit(currentAccount, message.dialog_id, message.id, razOld != null && razOld.message != null ? razOld.message : "", message.message);\n'
        '                    } catch (Throwable ignored) {\n'
        '                    }\n'
        '                }\n'
        '\n'
        '                ConcurrentHashMap<Long, Integer> read_max',
        messages_controller,
        "MessagesController vault edit",
    )
    # Capture local edits before the request is sent so every version is kept.
    send_messages_path = messenger_dir / "SendMessagesHelper.java"
    send_messages = send_messages_path.read_text(encoding="utf-8")
    send_messages = one(
        r'(    public int editMessage\(MessageObject messageObject, String message, boolean searchLinks, final BaseFragment fragment, ArrayList<TLRPC\.MessageEntity> entities, int scheduleDate, int scheduleRepeatPeriod\) \{\n        if \(fragment == null \|\| fragment\.getParentActivity\(\) == null\) \{\n            return 0;\n        \}\n)',
        r'\1        if (messageObject != null && messageObject.messageOwner != null) {\n'
        '            String razOldEdit = messageObject.messageOwner.message == null ? "" : messageObject.messageOwner.message;\n'
        '            RazVault.recordEdit(currentAccount, messageObject.getDialogId(), messageObject.getId(), razOldEdit, message == null ? "" : message);\n'
        '        }\n',
        send_messages,
        "SendMessagesHelper edit history",
    )
    send_messages_path.write_text(send_messages, encoding="utf-8")
    messages_controller = one(
        r'(        final boolean scheduled = mode == ChatActivity\.MODE_SCHEDULED;\n        final boolean quickReplies)',
        '        if (dialogId != 0 && messages != null && !cacheOnly && RazConfig.getBool("deleted_vault", true)) {\n'
        '            RazVault.recordDelete(currentAccount, dialogId, messages, this);\n'
        '        }\n'
        r'\1',
        messages_controller,
        "MessagesController vault delete local text",
    )
    messages_controller = one(
        r'(        maxPinnedDialogsCountDefault = mainPreferences\.getInt\("maxPinnedDialogsCountDefault", 5\);\n        maxPinnedDialogsCountPremium = mainPreferences\.getInt\("maxPinnedDialogsCountPremium", 5\);\n        maxPinnedDialogsCountDefault = mainPreferences\.getInt\("maxPinnedDialogsCountDefault", 5\);\n        maxPinnedDialogsCountPremium = mainPreferences\.getInt\("maxPinnedDialogsCountPremium", 5\);\n)',
        r'\1        if (RazConfig.getBool("local_unlimited_pins", true)) {\n            maxPinnedDialogsCountDefault = 1000;\n            maxPinnedDialogsCountPremium = 1000;\n        }\n',
        messages_controller,
        "MessagesController unlimited pinned count",
    )
    messages_controller = one(
        r'(                if \(channelId == 0\) \{\n                    for \(int a = 0; a < messages\.size\(\); a\+\+\) \{\n                        Integer id = messages\.get\(a\);\n                        MessageObject obj = dialogMessagesByIds\.get\(id\);\n                        if \(obj != null\) \{\n                            obj\.deleted = true;\n                        \}\n                    \}\n                \} else \{\n                    markDialogMessageAsDeleted\(dialogId, messages\);\n                \}\n                getMessagesStorage\(\)\.markMessagesAsDeleted\(dialogId, messages, true, forAll, 0, topicId\);\n                getMessagesStorage\(\)\.updateDialogsWithDeletedMessages\(dialogId, channelId, messages, null\);\n)',
        '                boolean razKeepDeleted = dialogId != 0 && !scheduled && !quickReplies && !welcomeMessages && !movedToScheduled && RazConfig.getBool("keep_deleted_messages", true);\n'
        '                if (razKeepDeleted) {\n'
        '                    for (int a = 0; a < messages.size(); a++) {\n'
        '                        RazVault.markDeleted(dialogId, messages.get(a));\n'
        '                    }\n'
        '                } else {\n'
        '                    if (channelId == 0) {\n'
        '                        for (int a = 0; a < messages.size(); a++) {\n'
        '                            Integer id = messages.get(a);\n'
        '                            MessageObject obj = dialogMessagesByIds.get(id);\n'
        '                            if (obj != null) {\n'
        '                                obj.deleted = true;\n'
        '                            }\n'
        '                        }\n'
        '                    } else {\n'
        '                        markDialogMessageAsDeleted(dialogId, messages);\n'
        '                    }\n'
        '                    getMessagesStorage().markMessagesAsDeleted(dialogId, messages, true, forAll, 0, topicId);\n'
        '                    getMessagesStorage().updateDialogsWithDeletedMessages(dialogId, channelId, messages, null);\n'
        '                }\n',
        messages_controller,
        "MessagesController keep deleted messages local",
    )
    messages_controller = one(
        r'(                    if \(dialogId == 0\) \{\n                        for \(int b = 0, size2 = arrayList\.size\(\); b < size2; b\+\+\) \{\n                            Integer id = arrayList\.get\(b\);\n                            MessageObject obj = dialogMessagesByIds\.get\(id\);\n                            if \(obj != null\) \{\n                                if \(BuildVars\.LOGS_ENABLED\) \{\n                                    FileLog\.d\("mark messages " \+ obj\.getId\(\) \+ " deleted"\);\n                                \}\n                                obj\.deleted = true;\n                            \}\n                        \}\n                    \} else \{)',
        '                    if (dialogId == 0) {\n'
        '                        for (int b = 0, size2 = arrayList.size(); b < size2; b++) {\n'
        '                            Integer id = arrayList.get(b);\n'
        '                            MessageObject obj = dialogMessagesByIds.get(id);\n'
        '                            if (obj != null) {\n'
        '                                if (BuildVars.LOGS_ENABLED) {\n'
        '                                    FileLog.d("mark messages " + obj.getId() + " deleted");\n'
        '                                }\n'
        '                                if (RazConfig.getBool("keep_deleted_messages", true)) {\n'
        '                                    obj.razDeleted = true;\n'
        '                                } else {\n'
        '                                    obj.deleted = true;\n'
        '                                }\n'
        '                            }\n'
        '                        }\n'
        '                    } else {',
        messages_controller,
        "MessagesController keep deleted remote update",
    )
    messages_controller = one(
        r'(                                    for \(int b = 0, size2 = arrayList\.size\(\); b < size2; b\+\+\) \{\n                                        if \(obj\.getId\(\) == arrayList\.get\(b\)\) \{\n                                            obj\.deleted = true;\n                                            break;\n                                        \}\n                                    \})',
        '                                    for (int b = 0, size2 = arrayList.size(); b < size2; b++) {\n'
        '                                        if (obj.getId() == arrayList.get(b)) {\n'
        '                                            if (RazConfig.getBool("keep_deleted_messages", true)) {\n'
        '                                                obj.razDeleted = true;\n'
        '                                            } else {\n'
        '                                                obj.deleted = true;\n'
        '                                            }\n'
        '                                            break;\n'
        '                                        }\n'
        '                                    }',
        messages_controller,
        "MessagesController keep deleted remote dialog",
    )
    messages_controller = one(
        r'(        if \(deletedMessages != null\) \{\n            for \(int a = 0, size = deletedMessages\.size\(\); a < size; a\+\+\) \{\n                long key = deletedMessages\.keyAt\(a\);\n                ArrayList<Integer> arrayList = deletedMessages\.valueAt\(a\);\n                getMessagesStorage\(\)\.getStorageQueue\(\)\.postRunnable\(\(\) -> \{\n                    ArrayList<Long> dialogIds = getMessagesStorage\(\)\.markMessagesAsDeleted\(key, arrayList, false, true, 0, 0\);\n                    getMessagesStorage\(\)\.updateDialogsWithDeletedMessages\(key, -key, arrayList, dialogIds\);\n                \}\);\n            \}\n        \}\n)',
        '        if (deletedMessages != null) {\n'
        '            for (int a = 0, size = deletedMessages.size(); a < size; a++) {\n'
        '                long key = deletedMessages.keyAt(a);\n'
        '                ArrayList<Integer> arrayList = deletedMessages.valueAt(a);\n'
        '                if (RazConfig.getBool("keep_deleted_messages", true)) {\n'
        '                    if (key != 0) {\n'
        '                        for (int b = 0; b < arrayList.size(); b++) {\n'
        '                            RazVault.markDeleted(key, arrayList.get(b));\n'
        '                        }\n'
        '                    }\n'
        '                } else {\n'
        '                    getMessagesStorage().getStorageQueue().postRunnable(() -> {\n'
        '                        ArrayList<Long> dialogIds = getMessagesStorage().markMessagesAsDeleted(key, arrayList, false, true, 0, 0);\n'
        '                        getMessagesStorage().updateDialogsWithDeletedMessages(key, -key, arrayList, dialogIds);\n'
        '                    });\n'
        '                }\n'
        '            }\n'
        '        }\n',
        messages_controller,
        "MessagesController keep deleted storage",
    )
    messages_controller_path.write_text(messages_controller, encoding="utf-8")

    # Complete secret media flow: clear TTL when opening and protect secret
    # media from auto-delete / close-delete when the matching toggle is on.
    chat = chat_path.read_text(encoding="utf-8")
    chat = one(
        r'(        public void didPressImage\(ChatMessageCell cell, float x, float y, boolean fullPreview\) \{\n            MessageObject message = cell\.getMessageObject\(\);\n)',
        r'\1            if (org.telegram.messenger.RazConfig.getBool("save_secret_media", true) && message != null && message.messageOwner != null) {\n'
        '                message.messageOwner.ttl = 0;\n'
        '                message.messageOwner.destroyTime = 0;\n'
        '                if (message.messageOwner.media != null) {\n'
        '                    message.messageOwner.media.ttl_seconds = 0;\n'
        '                }\n'
        '                PhotoViewer.getInstance().setParentActivity(getParentActivity());\n'
        '            }\n',
        chat,
        "ChatActivity secret media reveal",
    )
    chat = one(
        r'(    private Runnable sendSecretMessageRead\(MessageObject messageObject, boolean readNow\) \{\n)',
        r'\1        if (org.telegram.messenger.RazConfig.getBool("prevent_media_deletion", false)) {\n            return null;\n        }\n',
        chat,
        "ChatActivity prevent secret read delete",
    )
    chat = one(
        r'(    private Runnable sendSecretMediaDelete\(MessageObject messageObject\) \{\n)',
        r'\1        if (org.telegram.messenger.RazConfig.getBool("prevent_media_deletion", false)) {\n            return null;\n        }\n',
        chat,
        "ChatActivity prevent secret media delete",
    )
    chat_path.write_text(chat, encoding="utf-8")

    secret_viewer_path = ui_dir / "SecretMediaViewer.java"
    secret_viewer = secret_viewer_path.read_text(encoding="utf-8")
    secret_viewer = one(
        r'(    public boolean closePhoto\(boolean animated, boolean byDelete\) \{\n)',
        r'\1        if (org.telegram.messenger.RazConfig.getBool("prevent_media_deletion", false)) {\n            this.onClose = null;\n        }\n',
        secret_viewer,
        "SecretMediaViewer.closePhoto",
    )
    secret_viewer_path.write_text(secret_viewer, encoding="utf-8")

    # ------------------------------------------------------------------
    # RAZ AI assistant, tracker, chat lock and hidden chats patches
    # ------------------------------------------------------------------
    chat = chat_path.read_text(encoding="utf-8")
    chat = one(
        r'    private final static int open_direct = 70;\n',
        '    private final static int open_direct = 70;\n'
        '    private final static int raz_ai = 75;\n'
        '    private final static int raz_lock = 76;\n'
        '    private final static int raz_hide = 77;\n',
        chat,
        "ChatActivity RAZ menu ids",
    )
    chat = one(
        r'    public boolean onFragmentCreate\(\) \{\n        final long chatId = arguments\.getLong\("chat_id", 0\);\n',
        '    public boolean onFragmentCreate() {\n'
        '        final long razRawChatId = arguments.getLong("chat_id", 0);\n'
        '        final long razRawUserId = arguments.getLong("user_id", 0);\n'
        '        final int razRawEncId = arguments.getInt("enc_id", 0);\n'
        '        final long razCheckDialogId = razRawUserId != 0 ? razRawUserId : (razRawChatId != 0 ? -razRawChatId : (razRawEncId != 0 ? DialogObject.makeEncryptedDialogId(razRawEncId) : 0));\n'
        '        if (org.telegram.messenger.RazLock.needsUnlock(razCheckDialogId)) {\n'
        '            final long razLockId = razCheckDialogId;\n'
        '            AndroidUtilities.runOnUIThread(() -> {\n'
        '                if (org.telegram.ui.LaunchActivity.instance == null) {\n'
        '                    return;\n'
        '                }\n'
        '                org.telegram.messenger.RazLock.promptUnlock(org.telegram.ui.LaunchActivity.instance, razLockId,\n'
        '                    () -> AndroidUtilities.runOnUIThread(() -> {\n'
        '                        Bundle razUnlockArgs = new Bundle();\n'
        '                        if (DialogObject.isEncryptedDialog(razLockId)) {\n'
        '                            razUnlockArgs.putInt("enc_id", DialogObject.getEncryptedChatId(razLockId));\n'
        '                        } else if (DialogObject.isUserDialog(razLockId)) {\n'
        '                            razUnlockArgs.putLong("user_id", razLockId);\n'
        '                        } else {\n'
        '                            razUnlockArgs.putLong("chat_id", -razLockId);\n'
        '                        }\n'
        '                        org.telegram.ui.LaunchActivity.instance.presentFragment(new ChatActivity(razUnlockArgs));\n'
        '                    }),\n'
        '                    null);\n'
        '            });\n'
        '            return false;\n'
        '        }\n'
        '        final long chatId = arguments.getLong("chat_id", 0);\n',
        chat,
        "ChatActivity lock check",
    )
    chat = one(
        r'    public MessagePreviewParams messagePreviewParams;\n',
        '    public MessagePreviewParams messagePreviewParams;\n'
        '    private org.telegram.ui.RazAiOverlay.Panel razAiInlinePanel;\n'
        '    private TextView razAiBubble;\n'
        '    private int razAiBubbleClicks;\n'
        '    private boolean razAiBubbleLeft;\n',
        chat,
        "ChatActivity AI inline fields",
    )
    chat = one(
        r'    public static ChatActivity of\(long dialogId\) \{\n',
        '    private void razPlayAiBubble(View view) {\n'
        '        if (view == null) {\n'
        '            return;\n'
        '        }\n'
        '        android.animation.ObjectAnimator sx = android.animation.ObjectAnimator.ofFloat(view, View.SCALE_X, 1f, 1.38f, 0.9f, 1.06f, 1f).setDuration(560);\n'
        '        sx.setInterpolator(new android.view.animation.OvershootInterpolator(1.4f));\n'
        '        sx.start();\n'
        '        android.animation.ObjectAnimator sy = android.animation.ObjectAnimator.ofFloat(view, View.SCALE_Y, 1f, 1.38f, 0.9f, 1.06f, 1f).setDuration(560);\n'
        '        sy.setInterpolator(new android.view.animation.OvershootInterpolator(1.4f));\n'
        '        sy.start();\n'
        '    }\n'
        '    private void razUpdateAiLayout() {\n'
        '        try {\n'
        '            if (contentView == null || chatActivityEnterView == null) {\n'
        '                return;\n'
        '            }\n'
        '            int[] enterLoc = new int[2];\n'
        '            int[] contentLoc = new int[2];\n'
        '            chatActivityEnterView.getLocationInWindow(enterLoc);\n'
        '            contentView.getLocationInWindow(contentLoc);\n'
        '            int margin = contentView.getHeight() - (enterLoc[1] - contentLoc[1]) + AndroidUtilities.dp(6);\n'
        '            if (margin < AndroidUtilities.dp(56) || margin > contentView.getHeight()) {\n'
        '                margin = AndroidUtilities.dp(72);\n'
        '            }\n'
        '            if (razAiBubble != null) {\n'
        '                ViewGroup.LayoutParams lp = razAiBubble.getLayoutParams();\n'
        '                if (lp instanceof FrameLayout.LayoutParams && ((FrameLayout.LayoutParams) lp).bottomMargin != margin) {\n'
        '                    ((FrameLayout.LayoutParams) lp).bottomMargin = margin;\n'
        '                    razAiBubble.setLayoutParams(lp);\n'
        '                }\n'
        '            }\n'
        '            if (razAiInlinePanel != null) {\n'
        '                ViewGroup.LayoutParams lp2 = razAiInlinePanel.getLayoutParams();\n'
        '                int panelMargin = margin + AndroidUtilities.dp(2);\n'
        '                if (lp2 instanceof FrameLayout.LayoutParams && ((FrameLayout.LayoutParams) lp2).bottomMargin != panelMargin) {\n'
        '                    ((FrameLayout.LayoutParams) lp2).bottomMargin = panelMargin;\n'
        '                    razAiInlinePanel.setLayoutParams(lp2);\n'
        '                }\n'
        '            }\n'
        '        } catch (Throwable ignored) {\n'
        '        }\n'
        '    }\n'
        '    private void razHandleAiBubbleClick() {\n'
        '        if (razAiBubble == null || contentView == null) {\n'
        '            return;\n'
        '        }\n'
        '        razPlayAiBubble(razAiBubble);\n'
        '        razAiBubbleClicks++;\n'
        '        if (razAiBubbleClicks % 3 != 0) {\n'
        '            razAiBubbleLeft = !razAiBubbleLeft;\n'
        '            float travel = Math.max(0f, contentView.getWidth() - razAiBubble.getWidth() - AndroidUtilities.dp(32));\n'
        '            float target = razAiBubbleLeft ? -travel : 0f;\n'
        '            android.animation.ObjectAnimator move = android.animation.ObjectAnimator.ofFloat(razAiBubble, View.TRANSLATION_X, razAiBubble.getTranslationX(), target).setDuration(420);\n'
        '            move.setInterpolator(new android.view.animation.OvershootInterpolator(1.6f));\n'
        '            move.start();\n'
        '            return;\n'
        '        }\n'
        '        razAiBubbleClicks = 0;\n'
        '        razAiBubbleLeft = false;\n'
        '        android.animation.ObjectAnimator back = android.animation.ObjectAnimator.ofFloat(razAiBubble, View.TRANSLATION_X, razAiBubble.getTranslationX(), 0f).setDuration(260);\n'
        '        back.start();\n'
        '        razOpenAiAssistant();\n'
        '    }\n'
        '    private void razOpenAiAssistant() {\n'
        '        if (getParentActivity() == null || contentView == null) {\n'
        '            return;\n'
        '        }\n'
        '        if (razAiInlinePanel == null) {\n'
        '            razAiInlinePanel = new org.telegram.ui.RazAiOverlay.Panel(getParentActivity(), currentAccount, dialog_id, new org.telegram.ui.RazAiOverlay.Source() {\n'
        '                @Override\n'
        '                public String liveTranscript() {\n'
        '                    try {\n'
        '                        if (chatAdapter != null && chatAdapter.getMessages() != null && !chatAdapter.getMessages().isEmpty()) {\n'
        '                            String live = org.telegram.messenger.RazAI.transcriptFromMessages(currentAccount, chatAdapter.getMessages(), 60);\n'
        '                            if (!live.isEmpty()) {\n'
        '                                return live;\n'
        '                            }\n'
        '                        }\n'
        '                    } catch (Throwable ignored) {\n'
        '                    }\n'
        '                    return org.telegram.messenger.RazAI.chatHistory(currentAccount, dialog_id, 60);\n'
        '                }\n'
        '                @Override\n'
        '                public String draft() {\n'
        '                    try {\n'
        '                        if (chatActivityEnterView != null) {\n'
        '                            CharSequence text = chatActivityEnterView.getFieldText();\n'
        '                            if (text != null) {\n'
        '                                return text.toString();\n'
        '                            }\n'
        '                        }\n'
        '                    } catch (Throwable ignored) {\n'
        '                    }\n'
        '                    return "";\n'
        '                }\n'
        '                @Override\n'
        '                public void useText(String text) {\n'
        '                    try {\n'
        '                        if (chatActivityEnterView != null && text != null) {\n'
        '                            chatActivityEnterView.setFieldText(text);\n'
        '                            chatActivityEnterView.openKeyboard();\n'
        '                        }\n'
        '                    } catch (Throwable ignored) {\n'
        '                    }\n'
        '                }\n'
        '            }, () -> razSetAiPanelVisible(false));\n'
        '            razAiInlinePanel.setVisibility(View.GONE);\n'
        '        }\n'
        '        razSetAiPanelVisible(razAiInlinePanel.getVisibility() != View.VISIBLE);\n'
        '    }\n'
        '    private void razSetAiPanelVisible(boolean show) {\n'
        '        if (razAiInlinePanel == null || contentView == null) {\n'
        '            return;\n'
        '        }\n'
        '        if (show && !org.telegram.messenger.RazAI.hasApiKey()) {\n'
        '            org.telegram.messenger.RazAI.showApiSettings(getParentActivity(), () -> razSetAiPanelVisible(true));\n'
        '            return;\n'
        '        }\n'
        '        if (!show) {\n'
        '            razAiInlinePanel.animate().alpha(0f).translationY(AndroidUtilities.dp(12)).setDuration(150).withEndAction(() -> {\n'
        '                if (razAiInlinePanel != null) {\n'
        '                    razAiInlinePanel.setVisibility(View.GONE);\n'
        '                    razAiInlinePanel.setAlpha(1f);\n'
        '                    razAiInlinePanel.setTranslationY(0f);\n'
        '                }\n'
        '            }).start();\n'
        '            return;\n'
        '        }\n'
        '        if (razAiInlinePanel.getParent() == null) {\n'
        '            FrameLayout.LayoutParams lp = LayoutHelper.createFrame(LayoutHelper.MATCH_PARENT, LayoutHelper.WRAP_CONTENT, Gravity.BOTTOM | Gravity.LEFT, 8, 0, 8, 80);\n'
        '            contentView.addView(razAiInlinePanel, lp);\n'
        '        }\n'
        '        razAiInlinePanel.setVisibility(View.VISIBLE);\n'
        '        razAiInlinePanel.setAlpha(0f);\n'
        '        razAiInlinePanel.setTranslationY(AndroidUtilities.dp(16));\n'
        '        razAiInlinePanel.animate().alpha(1f).translationY(0f).setDuration(200).start();\n'
        '        razUpdateAiLayout();\n'
        '        razAiInlinePanel.open();\n'
        '    }\n'
        '    public static ChatActivity of(long dialogId) {\n',
        chat,
        "ChatActivity AI inline panel helper",
    )
    chat = one(
        r'        contentView\.addView\(chatInputViewsContainer, LayoutHelper\.createFrame\(LayoutHelper\.MATCH_PARENT, LayoutHelper\.MATCH_PARENT\)\);\n',
        '        contentView.addView(chatInputViewsContainer, LayoutHelper.createFrame(LayoutHelper.MATCH_PARENT, LayoutHelper.MATCH_PARENT));\n'
        '        razAiBubble = new TextView(context);\n'
        '        razAiBubble.setText("✦ AI");\n'
        '        razAiBubble.setTextSize(android.util.TypedValue.COMPLEX_UNIT_DIP, 11);\n'
        '        razAiBubble.setTypeface(AndroidUtilities.bold());\n'
        '        razAiBubble.setTextColor(0xFFFFFFFF);\n'
        '        razAiBubble.setGravity(Gravity.CENTER);\n'
        '        razAiBubble.setPadding(AndroidUtilities.dp(11), AndroidUtilities.dp(6), AndroidUtilities.dp(11), AndroidUtilities.dp(6));\n'
        '        razAiBubble.setBackground(new org.telegram.ui.Components.RazGlassDrawable(AndroidUtilities.dp(24), AndroidUtilities.dp(1), 0xFF2AABEE));\n'
        '        razAiBubble.setElevation(AndroidUtilities.dp(4));\n'
        '        razAiBubble.setClipToOutline(true);\n'
        '        contentView.addView(razAiBubble, LayoutHelper.createFrame(LayoutHelper.WRAP_CONTENT, LayoutHelper.WRAP_CONTENT, Gravity.RIGHT | Gravity.BOTTOM, 0, 0, 16, 72));\n'
        '        razAiBubble.setOnClickListener(v -> razHandleAiBubbleClick());\n'
        '        chatActivityEnterView.addOnLayoutChangeListener((razV, razL, razT, razR, razB, razOL, razOT, razOR, razOB) -> {\n'
        '            try {\n'
        '                if (razAiBubble != null) {\n'
        '                    razAiBubble.setVisibility(chatActivityEnterView.getVisibility() == View.VISIBLE ? View.VISIBLE : View.GONE);\n'
        '                }\n'
        '                razUpdateAiLayout();\n'
        '            } catch (Throwable ignored) {\n'
        '            }\n'
        '        });\n',
        chat,
        "ChatActivity live AI bubble button",
    )
    chat = one(
        r'            if \(currentChat != null\) \{\n                headerItem\.lazilyAddSubItem\(open_direct, R\.drawable\.msg_markunread, getString\(R\.string\.ChannelOpenDirect\)\);\n                headerItem\.setSubItemShown\(open_direct, ChatObject\.isChannel\(currentChat\) && !ChatObject\.isMonoForum\(currentChat\) && currentChat\.linked_monoforum_id != 0 && ChatObject\.canManageMonoForum\(currentAccount, -currentChat\.linked_monoforum_id\)\);\n            \}\n',
        '            if (currentChat != null) {\n'
        '                headerItem.lazilyAddSubItem(open_direct, R.drawable.msg_markunread, getString(R.string.ChannelOpenDirect));\n'
        '                headerItem.setSubItemShown(open_direct, ChatObject.isChannel(currentChat) && !ChatObject.isMonoForum(currentChat) && currentChat.linked_monoforum_id != 0 && ChatObject.canManageMonoForum(currentAccount, -currentChat.linked_monoforum_id));\n'
        '            }\n'
        '            headerItem.lazilyAddSubItem(raz_ai, R.drawable.msg_bot, "RAZ AI assistant");\n'
        '            headerItem.lazilyAddSubItem(raz_lock, R.drawable.ic_lock_header, "RAZ: toggle chat lock");\n'
        '            headerItem.lazilyAddSubItem(raz_hide, R.drawable.msg_archive, "RAZ: toggle hidden chat");\n',
        chat,
        "ChatActivity RAZ menu items",
    )
    chat = one(
        r'                \} else if \(id == copy\) \{\n',
        '                } else if (id == raz_ai) {\n'
        '                    razOpenAiAssistant();\n'
        '                } else if (id == raz_lock) {\n'
        '                    String razChatTitle = currentChat != null && currentChat.title != null ? currentChat.title : (currentUser != null ? UserObject.getUserName(currentUser) : "");\n'
        '                    boolean razNextLock = !org.telegram.messenger.RazLock.isLocked(dialog_id);\n'
        '                    org.telegram.messenger.RazLock.setLocked(dialog_id, razChatTitle, razNextLock);\n'
        '                    android.widget.Toast.makeText(org.telegram.messenger.ApplicationLoader.applicationContext, razNextLock ? "Chat locked. Set a PIN in RAZ Settings if you have not yet." : "Chat unlocked", android.widget.Toast.LENGTH_SHORT).show();\n'
        '                } else if (id == raz_hide) {\n'
        '                    String razChatTitle = currentChat != null && currentChat.title != null ? currentChat.title : (currentUser != null ? UserObject.getUserName(currentUser) : "");\n'
        '                    boolean razNextHide = !org.telegram.messenger.RazLock.isHidden(dialog_id);\n'
        '                    org.telegram.messenger.RazLock.setHidden(dialog_id, razChatTitle, razNextHide);\n'
        '                    android.widget.Toast.makeText(org.telegram.messenger.ApplicationLoader.applicationContext, razNextHide ? "Chat hidden from the chat list" : "Chat visible again", android.widget.Toast.LENGTH_SHORT).show();\n'
        '                } else if (id == copy) {\n',
        chat,
        "ChatActivity RAZ menu clicks",
    )
    chat = one(
        r'        translateItem\.setVisibility\(getMessagesController\(\)\.getTranslateController\(\)\.isTranslateDialogHidden\(getDialogId\(\)\) && getMessagesController\(\)\.getTranslateController\(\)\.isDialogTranslatable\(getDialogId\(\)\) \? View\.VISIBLE : View\.GONE\);\n    \}\n',
        '        translateItem.setVisibility(getMessagesController().getTranslateController().isTranslateDialogHidden(getDialogId()) && getMessagesController().getTranslateController().isDialogTranslatable(getDialogId()) ? View.VISIBLE : View.GONE);\n'
        '        if (org.telegram.messenger.RazConfig.shouldAutoTranslate(getDialogId()) && getMessagesController().getTranslateController().isDialogTranslatable(getDialogId())) {\n'
        '            getMessagesController().getTranslateController().toggleTranslatingDialog(getDialogId(), true);\n'
        '        }\n'
        '    }\n',
        chat,
        "ChatActivity auto translate inline",
    )
    chat_path.write_text(chat, encoding="utf-8")

    dialogs_path = ui_dir / "DialogsActivity.java"
    dialogs_src = dialogs_path.read_text(encoding="utf-8")
    dialogs_src = one(
        r'        if \(dialogId == 0\) \{\n            return;\n        \}\n\n        if \(onlySelect\) \{\n',
        '        if (dialogId == 0) {\n'
        '            return;\n'
        '        }\n\n'
        '        if (!onlySelect && org.telegram.messenger.RazLock.needsUnlock(dialogId)) {\n'
        '            final long razLockDialogId = dialogId;\n'
        '            final View razLockView = view;\n'
        '            final int razLockPosition = position;\n'
        '            final RecyclerListView.Adapter razLockAdapter = adapter;\n'
        '            final float razLockX = x;\n'
        '            final float razLockY = y;\n'
        '            org.telegram.messenger.RazLock.promptUnlock(getParentActivity(), razLockDialogId,\n'
        '                () -> AndroidUtilities.runOnUIThread(() -> onItemClick(razLockView, razLockPosition, razLockAdapter, razLockX, razLockY)),\n'
        '                null);\n'
        '            return;\n'
        '        }\n\n'
        '        if (onlySelect) {\n',
        dialogs_src,
        "DialogsActivity locked chat gate",
    )
    dialogs_src = one(
        r'    public boolean showChatPreview\(DialogCell cell\) \{\n',
        '    public boolean showChatPreview(DialogCell cell) {\n'
        '        final long razPreviewId = cell.getDialogId();\n'
        '        if (org.telegram.messenger.RazLock.needsUnlock(razPreviewId)) {\n'
        '            final DialogCell razPreviewCell = cell;\n'
        '            org.telegram.messenger.RazLock.promptUnlock(getParentActivity(), razPreviewId,\n'
        '                () -> AndroidUtilities.runOnUIThread(() -> showChatPreview(razPreviewCell)), null);\n'
        '            return true;\n'
        '        }\n',
        dialogs_src,
        "DialogsActivity preview lock gate",
    )
    dialogs_path.write_text(dialogs_src, encoding="utf-8")
    topics_path = ui_dir / "TopicsFragment.java"
    if topics_path.is_file():
        topics_src = topics_path.read_text(encoding="utf-8")
        if "RazLock.needsUnlock" not in topics_src:
            topics_src, topics_gate_count = re.subn(
                r'(    (?:private|public) boolean showChatPreview\(DialogCell cell\) \{\n)',
                lambda match: match.group(1)
                    + '        final long razPreviewId = cell.getDialogId();\n'
                    + '        if (org.telegram.messenger.RazLock.needsUnlock(razPreviewId)) {\n'
                    + '            final DialogCell razPreviewCell = cell;\n'
                    + '            org.telegram.messenger.RazLock.promptUnlock(getParentActivity(), razPreviewId,\n'
                    + '                () -> AndroidUtilities.runOnUIThread(() -> showChatPreview(razPreviewCell)), null);\n'
                    + '            return true;\n'
                    + '        }\n',
                topics_src,
                count=1,
            )
            if topics_gate_count == 1:
                topics_path.write_text(topics_src, encoding="utf-8")


    profile = profile_path.read_text(encoding="utf-8")
    profile = one(
        r'            if \(org\.telegram\.messenger\.RazConfig\.getBool\("show_profile_id_dc", true\)\) \{\n                long razId = userId != 0 \? userId : chatId;\n                if \(razId > 0\) \{\n                    newString = TextUtils\.concat\(newString, "  \[ID " \+ razId \+ " \| DC" \+ getConnectionsManager\(\)\.getCurrentDatacenterId\(\) \+ "\]"\);\n                \}\n            \}\n',
        '            if (org.telegram.messenger.RazConfig.getBool("show_profile_id_dc", true)) {\n'
        '                long razId = userId != 0 ? userId : chatId;\n'
        '                if (razId > 0) {\n'
        '                    newString = TextUtils.concat(newString, "  [ID " + razId + " | DC" + getConnectionsManager().getCurrentDatacenterId() + "]");\n'
        '                }\n'
        '            }\n'
        '            if (org.telegram.messenger.RazConfig.getBool("track_profile_changes", true)) {\n'
        '                newString = TextUtils.concat(newString, org.telegram.messenger.RazTracker.profileChanges(userId != 0 ? userId : chatId));\n'
        '            }\n',
        profile,
        "ProfileActivity profile change tracker",
    )
    profile_path.write_text(profile, encoding="utf-8")

    dialogs_adapter_path = ui_dir / "Adapters/DialogsAdapter.java"
    dialogs_adapter = dialogs_adapter_path.read_text(encoding="utf-8")
    dialogs_adapter = one(
        r'            if \(array == null\) \{\n                array = new ArrayList<>\(\);\n            \}\n        \}\n\n        dialogsCount = array\.size\(\);\n',
        '            if (array == null) {\n                array = new ArrayList<>();\n            }\n        }\n\n        if (dialogsType == DialogsActivity.DIALOGS_TYPE_DEFAULT || dialogsType == 7 || dialogsType == 8) {\n'
        '            ArrayList<TLRPC.Dialog> razVisibleDialogs = new ArrayList<>();\n'
        '            for (int razIndex = 0; razIndex < array.size(); razIndex++) {\n'
        '                TLRPC.Dialog razDialog = array.get(razIndex);\n'
        '                if (razDialog == null || !org.telegram.messenger.RazLock.isHidden(razDialog.id)) {\n'
        '                    razVisibleDialogs.add(razDialog);\n'
        '                }\n'
        '            }\n'
        '            array = razVisibleDialogs;\n'
        '        }\n\n        dialogsCount = array.size();\n',
        dialogs_adapter,
        "DialogsAdapter hidden chats",
    )
    dialogs_adapter_path.write_text(dialogs_adapter, encoding="utf-8")

    messages_controller = messages_controller_path.read_text(encoding="utf-8")
    messages_controller = one(
        r'        fromCache = fromCache && user\.id / 1000 != 333 && user\.id != 777000;\n        TLRPC\.User oldUser = users\.get\(user\.id\);\n',
        '        fromCache = fromCache && user.id / 1000 != 333 && user.id != 777000;\n'
        '        TLRPC.User oldUser = users.get(user.id);\n'
        '        if (oldUser != null && oldUser != user && !fromCache) {\n'
        '            RazTracker.observeUser(currentAccount, oldUser, user);\n'
        '        }\n',
        messages_controller,
        "MessagesController profile tracker",
    )
    messages_controller = one(
        r'            if \(info != null\) \{\n                if \(fullUsers\.get\(user\.id\) == null\) \{\n',
        '            if (info != null) {\n'
        '                if (fullUsers.get(user.id) != null && fullUsers.get(user.id) != info) {\n'
        '                    RazTracker.observeUserFull(currentAccount, user.id, fullUsers.get(user.id), info);\n'
        '                }\n'
        '                if (fullUsers.get(user.id) == null) {\n',
        messages_controller,
        "MessagesController profile bio tracker",
    )
    messages_controller = one(
        r'    public void deleteDialog\(final long did, int onlyHistory, boolean revoke\) \{\n        deleteDialog\(did, 1, onlyHistory, 0, revoke, null, 0\);\n    \}\n',
        '    public void deleteDialog(final long did, int onlyHistory, boolean revoke) {\n'
        '        if (RazConfig.getBool("track_account_all", true)) {\n'
        '            RazVault.recordHistoryClear(currentAccount, did, this);\n'
        '        }\n'
        '        deleteDialog(did, 1, onlyHistory, 0, revoke, null, 0);\n'
        '    }\n',
        messages_controller,
        "MessagesController history clear snapshot",
    )
    messages_controller_path.write_text(messages_controller, encoding="utf-8")

    # RAZ video message quality: support 1080p at 60fps and 4K at 30fps in the round-video recorder.
    round_session_path = upstream / "TMessagesProj/src/main/java/org/telegram/utils/camera/roundvideo/RoundVideoSession.java"
    round_session = round_session_path.read_text(encoding="utf-8")
    if "P2160(2160)" not in round_session:
        round_session = one(
            r"        /\*\* 480 x 480 output\. \*/\n        P480\(480\),\n        /\*\* 360 x 360 output\. \*/\n        P360\(360\);\n",
            "        /** 4K output (2160 x 2160). */\n        P2160(2160),\n        /** 1080p output (1080 x 1080). */\n        P1080(1080),\n        /** 480 x 480 output. */\n        P480(480),\n        /** 360 x 360 output. */\n        P360(360);\n",
            round_session,
            "RoundVideoSession output resolutions",
        )
        round_session_path.write_text(round_session, encoding="utf-8")

    round_settings_activity_path = ui_dir / "RoundVideoSettingsActivity.java"
    round_settings_activity = round_settings_activity_path.read_text(encoding="utf-8")
    if "4K · 30fps" not in round_settings_activity:
        round_settings_activity = one(
            r'                    new CharSequence\[]\{"480p", "360p"\},\n                    index -> SharedSettings\.roundVideoOutputResolution\.set\(index == 0\n                            \? RoundVideoSession\.OutputResolution\.P480\n                            : RoundVideoSession\.OutputResolution\.P360\)',
            '                    new CharSequence[]{"4K · 30fps", "1080p · 60fps", "1080p · 30fps", "480p · 30fps", "360p · 30fps"},\n'
            '                    index -> {\n'
            '                        if (index == 0) {\n'
            '                            SharedSettings.roundVideoOutputResolution.set(RoundVideoSession.OutputResolution.P2160);\n'
            '                            SharedSettings.roundVideoFrameRate.set(RoundVideoSession.FrameRate.FPS_30);\n'
            '                            SharedSettings.roundVideoVideoBitrate.set(28000000);\n'
            '                        } else if (index == 1) {\n'
            '                            SharedSettings.roundVideoOutputResolution.set(RoundVideoSession.OutputResolution.P1080);\n'
            '                            SharedSettings.roundVideoFrameRate.set(RoundVideoSession.FrameRate.FPS_60);\n'
            '                            SharedSettings.roundVideoVideoBitrate.set(8000000);\n'
            '                        } else if (index == 2) {\n'
            '                            SharedSettings.roundVideoOutputResolution.set(RoundVideoSession.OutputResolution.P1080);\n'
            '                            SharedSettings.roundVideoFrameRate.set(RoundVideoSession.FrameRate.FPS_30);\n'
            '                            SharedSettings.roundVideoVideoBitrate.set(4000000);\n'
            '                        } else if (index == 3) {\n'
            '                            SharedSettings.roundVideoOutputResolution.set(RoundVideoSession.OutputResolution.P480);\n'
            '                            SharedSettings.roundVideoFrameRate.set(RoundVideoSession.FrameRate.FPS_30);\n'
            '                            SharedSettings.roundVideoVideoBitrate.set(1200000);\n'
            '                        } else {\n'
            '                            SharedSettings.roundVideoOutputResolution.set(RoundVideoSession.OutputResolution.P360);\n'
            '                            SharedSettings.roundVideoFrameRate.set(RoundVideoSession.FrameRate.FPS_30);\n'
            '                            SharedSettings.roundVideoVideoBitrate.set(1000000);\n'
            '                        }\n'
            '                    }',
            round_settings_activity,
            "RoundVideoSettingsActivity resolution presets",
        )
        round_settings_activity = one(
            r'    private static final int\[\] BITRATES = \{\n            750_000,\n            1_000_000,\n            1_200_000,\n            2_000_000\n    \};',
            '    private static final int[] BITRATES = {\n            1_000_000,\n            2_000_000,\n            4_000_000,\n            8_000_000,\n            16_000_000,\n            28_000_000\n    };',
            round_settings_activity,
            "RoundVideoSettingsActivity bitrates",
        )
        round_settings_activity = round_settings_activity.replace(
            "for (int i = 0; i < (BITRATES.length - (BuildConfig.DEBUG_PRIVATE_VERSION ? 0 : 1)); i++) {",
            "for (int i = 0; i < BITRATES.length; i++) {",
            1,
        )
        round_settings_activity_path.write_text(round_settings_activity, encoding="utf-8")

    round_camera_path = upstream / "TMessagesProj/src/main/java/org/telegram/utils/camera/roundvideo/RoundVideoCameraController.java"
    round_camera = round_camera_path.read_text(encoding="utf-8")
    if "MAXIMUM_SOURCE_SHORT_SIDE = 2160" not in round_camera:
        round_camera = one(
            r"    private static final int MAXIMUM_SOURCE_SHORT_SIDE = 1088;\n    private static final int MAXIMUM_SOURCE_LONG_SIDE = 1920;",
            "    private static final int MAXIMUM_SOURCE_SHORT_SIDE = 2160;\n    private static final int MAXIMUM_SOURCE_LONG_SIDE = 4096;",
            round_camera,
            "RoundVideoCameraController source size limits",
        )
    old_crop_helper = """        if (cameraResolution == RoundVideoSession.CameraResolution.LOW) {
            return outputResolution.getSize();
        }
        if (outputResolution == RoundVideoSession.OutputResolution.P480) {
            return cameraResolution == RoundVideoSession.CameraResolution.HIGH ? 960 : 720;
        }
        return cameraResolution == RoundVideoSession.CameraResolution.HIGH ? 720 : 540;"""
    new_crop_helper = """        int target = outputResolution.getSize();
        if (cameraResolution == RoundVideoSession.CameraResolution.LOW) {
            return target;
        }
        if (outputResolution == RoundVideoSession.OutputResolution.P480) {
            return cameraResolution == RoundVideoSession.CameraResolution.HIGH ? 960 : 720;
        }
        if (outputResolution == RoundVideoSession.OutputResolution.P360) {
            return cameraResolution == RoundVideoSession.CameraResolution.HIGH ? 720 : 540;
        }
        if (outputResolution == RoundVideoSession.OutputResolution.P2160) {
            return 2160;
        }
        return cameraResolution == RoundVideoSession.CameraResolution.HIGH ? 2160 : 1440;"""
    if old_crop_helper in round_camera:
        round_camera = round_camera.replace(old_crop_helper, new_crop_helper, 1)
    elif "outputResolution == RoundVideoSession.OutputResolution.P2160" not in round_camera:
        raise RuntimeError("Could not extend round-video camera crop sizes")
    round_camera_path.write_text(round_camera, encoding="utf-8")

    round_codec_path = upstream / "TMessagesProj/src/main/java/org/telegram/utils/camera/roundvideo/RoundVideoCodecRecorder.java"
    round_codec = round_codec_path.read_text(encoding="utf-8")
    old_codec_check = """        videoCodec = MediaCodec.createEncoderByType(MediaFormat.MIMETYPE_VIDEO_AVC);
        MediaCodecInfo.VideoCapabilities capabilities = videoCodec.getCodecInfo()
                .getCapabilitiesForType(MediaFormat.MIMETYPE_VIDEO_AVC)
                .getVideoCapabilities();
        if (!capabilities.isSizeSupported(outputSize, outputSize)
                || !capabilities.areSizeAndRateSupported(
                outputSize,
                outputSize,
                videoFrameRate
        )) {
            throw new IOException("Video encoder does not support "
                    + outputSize + "x" + outputSize + " at " + videoFrameRate + " fps");
        }"""
    new_codec_check = """        videoCodec = MediaCodec.createEncoderByType(MediaFormat.MIMETYPE_VIDEO_AVC);
        MediaCodecInfo.VideoCapabilities capabilities = videoCodec.getCodecInfo()
                .getCapabilitiesForType(MediaFormat.MIMETYPE_VIDEO_AVC)
                .getVideoCapabilities();
        if (!capabilities.isSizeSupported(outputSize, outputSize)
                || !capabilities.areSizeAndRateSupported(
                outputSize,
                outputSize,
                videoFrameRate
        )) {
            try {
                videoCodec.release();
            } catch (Throwable ignored) {
            }
            String hevcMime = MediaFormat.MIMETYPE_VIDEO_HEVC;
            format = MediaFormat.createVideoFormat(hevcMime, outputSize, outputSize);
            format.setInteger(MediaFormat.KEY_COLOR_FORMAT, MediaCodecInfo.CodecCapabilities.COLOR_FormatSurface);
            format.setInteger(MediaFormat.KEY_BIT_RATE, videoBitrate);
            format.setInteger(MediaFormat.KEY_FRAME_RATE, videoFrameRate);
            format.setInteger(MediaFormat.KEY_I_FRAME_INTERVAL, 1);
            videoCodec = MediaCodec.createEncoderByType(hevcMime);
            capabilities = videoCodec.getCodecInfo()
                    .getCapabilitiesForType(hevcMime)
                    .getVideoCapabilities();
            if (!capabilities.isSizeSupported(outputSize, outputSize)
                    || !capabilities.areSizeAndRateSupported(
                    outputSize,
                    outputSize,
                    videoFrameRate
            )) {
                throw new IOException("Video encoder does not support "
                        + outputSize + "x" + outputSize + " at " + videoFrameRate + " fps");
            }
        }"""
    if old_codec_check in round_codec:
        round_codec = round_codec.replace(old_codec_check, new_codec_check, 1)
    elif "MIMETYPE_VIDEO_HEVC" not in round_codec:
        raise RuntimeError("Could not add HEVC fallback to the round-video encoder")
    round_codec_path.write_text(round_codec, encoding="utf-8")

    # Telegram iOS page transitions: a slightly longer, eased push/pop with a wider
    # horizontal slide for both the incoming and outgoing screens.
    layout_path = upstream / "TMessagesProj/src/main/java/org/telegram/ui/ActionBar/ActionBarLayout.java"
    layout_source = layout_path.read_text(encoding="utf-8")
    transition_patches = (
        (
            "                float duration = preview && open ? 190.0f : 150.0f;",
            "                float duration = preview && open ? 190.0f : (open ? 300.0f : 280.0f);",
            "iOS page transition duration",
        ),
        (
            "                    interpolated = decelerateInterpolator.getInterpolation(animationProgress);",
            "                    interpolated = CubicBezierInterpolator.EASE_OUT_QUINT.getInterpolation(animationProgress);",
            "iOS page transition easing",
        ),
        (
            "                        containerView.setTranslationX(dp(48) * (1.0f - interpolated));",
            "                        containerView.setTranslationX(dp(96) * (1.0f - interpolated));",
            "iOS page open slide distance",
        ),
        (
            "                        containerViewBack.setTranslationX(dp(48) * interpolated);",
            "                        containerViewBack.setTranslationX(dp(96) * interpolated);",
            "iOS page close slide distance",
        ),
        (
            "                        containerView.setTranslationX(48.0f);",
            "                        containerView.setTranslationX(96.0f);",
            "iOS page open start offset",
        ),
    )
    for old_value, new_value, label in transition_patches:
        if old_value in layout_source:
            layout_source = layout_source.replace(old_value, new_value, 1)
        elif new_value not in layout_source:
            raise RuntimeError("Could not apply " + label)
    layout_path.write_text(layout_source, encoding="utf-8")

    icon_src = ROOT / "assets/icons/raz_launcher.xml"
    icon_dst = upstream / "TMessagesProj/src/main/res/drawable/raz_launcher.xml"
    if not icon_src.is_file():
        raise SystemExit(f"Missing bundled vector icon: {icon_src}")
    icon_dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(icon_src, icon_dst)

    # ------------------------------------------------------------------
    # Cherrygram UI port, slice 1.
    # Source: https://github.com/arsLan4k1390/Cherrygram @ 7686fe17d85d8cf9529e21fcc1117f7db05bb08d
    # (Cherrygram 11.8.0, Telegram for Android 13.4.6 base).
    # RAZ pins Telegram 13.0.2, so the Solar icon pack wrapper and icon map are
    # Java ports of uz.unnarsx.cherrygram.core.icons (the 13.0.2 build has no Kotlin
    # plugin). CGSnowflakesEffect and the Solar drawables are copied unchanged.
    # ------------------------------------------------------------------
    cherry_assets = ROOT / "assets/cherrygram"
    cherry_solar_src = cherry_assets / "solar/drawable"
    cherry_solar_dst = upstream / "TMessagesProj/src/main/res-solar/drawable"
    solar_files = sorted(cherry_solar_src.glob("*.xml"))
    if len(solar_files) < 300:
        raise RuntimeError(f"Cherrygram Solar icon pack is incomplete: {len(solar_files)} files")
    cherry_solar_dst.mkdir(parents=True, exist_ok=True)
    for solar_file in solar_files:
        shutil.copy2(solar_file, cherry_solar_dst / solar_file.name)

    cherry_java_src = cherry_assets / "java"
    cherry_java_dst = upstream / "TMessagesProj/src/main/java"
    cherry_java_files = sorted(cherry_java_src.rglob("*.java"))
    cherry_required = {
        "uz/unnarsx/cherrygram/core/icons/CherryResources.java",
        "uz/unnarsx/cherrygram/core/icons/icon_replaces/BaseIconReplace.java",
        "uz/unnarsx/cherrygram/core/icons/icon_replaces/SolarIconReplace.java",
        "uz/unnarsx/cherrygram/misc/CGSnowflakesEffect.java",
    }
    cherry_present = {p.relative_to(cherry_java_src).as_posix() for p in cherry_java_files}
    missing_cherry = sorted(cherry_required - cherry_present)
    if missing_cherry:
        raise RuntimeError("Missing Cherrygram port sources: " + ", ".join(missing_cherry))
    for java_file in cherry_java_files:
        target = cherry_java_dst / java_file.relative_to(cherry_java_src)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(java_file, target)

    # Register the new drawable source set with the library module.
    lib_gradle_path = upstream / "TMessagesProj/build.gradle"
    lib_gradle = lib_gradle_path.read_text(encoding="utf-8")
    if "'src/main/res-solar'" not in lib_gradle:
        lib_gradle, count = re.subn(
            r'(android \{\n)',
            r"\1    sourceSets {\n        main {\n            res.srcDirs = ['src/main/res', 'src/main/res-solar']\n        }\n    }\n\n",
            lib_gradle,
            count=1,
        )
        if count != 1:
            raise RuntimeError("Could not register the res-solar source set")
        lib_gradle_path.write_text(lib_gradle, encoding="utf-8")

    # Wrap LaunchActivity resources so the Solar pack replaces stock Telegram icons.
    launch_path = upstream / "TMessagesProj/src/main/java/org/telegram/ui/LaunchActivity.java"
    launch_source = launch_path.read_text(encoding="utf-8")
    if "CherryResources" not in launch_source:
        launch_source = one(
            r'(public class LaunchActivity extends [^{]+\{\n)',
            r'\1'
            '    // Cherrygram Solar icon pack hook (ported from Cherrygram core/icons/CGUIResources.kt).\n'
            '    private uz.unnarsx.cherrygram.core.icons.CherryResources razCherryResources;\n'
            '    private android.content.res.AssetManager razCherryAssetManager;\n\n'
            '    @Override\n'
            '    public android.content.res.Resources getResources() {\n'
            '        android.content.res.Resources base = super.getResources();\n'
            '        if (razCherryAssetManager != base.getAssets()) {\n'
            '            razCherryResources = new uz.unnarsx.cherrygram.core.icons.CherryResources(base);\n'
            '            razCherryAssetManager = base.getAssets();\n'
            '        }\n'
            '        return razCherryResources;\n'
            '    }\n\n',
            launch_source,
            "LaunchActivity CherryResources hook",
        )
        launch_path.write_text(launch_source, encoding="utf-8")

    # Use Cherrygram's ActionBar snow effect (CGSnowflakesEffect) in place of the stock one.
    action_bar_port_path = upstream / "TMessagesProj/src/main/java/org/telegram/ui/ActionBar/ActionBar.java"
    action_bar_port = action_bar_port_path.read_text(encoding="utf-8")
    if "CGSnowflakesEffect" not in action_bar_port:
        action_bar_port = one(
            r'import org\.telegram\.ui\.Components\.SnowflakesEffect;\n',
            'import org.telegram.ui.Components.SnowflakesEffect;\n'
            'import uz.unnarsx.cherrygram.misc.CGSnowflakesEffect;\n',
            action_bar_port,
            "ActionBar CGSnowflakesEffect import",
        )
        action_bar_port, count = re.subn(
            r'\bnew SnowflakesEffect\(0\)',
            'new CGSnowflakesEffect(0)',
            action_bar_port,
        )
        if count != 2:
            raise RuntimeError(f"Unexpected ActionBar SnowflakesEffect constructor count: {count}")
        action_bar_port = one(
            r'private SnowflakesEffect snowflakesEffect;',
            'private CGSnowflakesEffect snowflakesEffect;',
            action_bar_port,
            "ActionBar snow field type",
        )
        action_bar_port_path.write_text(action_bar_port, encoding="utf-8")

    # Cherrygram attribution in the RAZ Settings legal footer (GPL-3.0-or-later + ADDITIONAL_TERMS).
    raz_settings = raz_settings_path.read_text(encoding="utf-8")
    if "Based on Cherrygram" not in raz_settings:
        raz_settings = one(
            r'(        fragmentView = scrollView;\n        return fragmentView;\n    \}\n\})',
            '        TextView cherryLegal = new TextView(context);\n'
            '        cherryLegal.setText("Based on Cherrygram — https://github.com/arsLan4k1390/Cherrygram\\\\n"\n'
            '                + "RAZ is an independent client and is not Cherrygram or endorsed by its authors.\\\\n"\n'
            '                + "Cherrygram code is licensed under GPL-3.0-or-later with additional terms.");\n'
            '        cherryLegal.setTextSize(TypedValue.COMPLEX_UNIT_DIP, 13);\n'
            '        cherryLegal.setTextColor(Theme.getColor(Theme.key_windowBackgroundWhiteGrayText2));\n'
            '        cherryLegal.setPadding(0, AndroidUtilities.dp(24), 0, AndroidUtilities.dp(8));\n'
            '        list.addView(cherryLegal, new LinearLayout.LayoutParams(LayoutHelper.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT));\n'
            r'\1',
            raz_settings,
            "RazSettingsActivity Cherrygram attribution",
        )
        raz_settings_path.write_text(raz_settings, encoding="utf-8")

    print(f"Applied RAZ branding to {upstream}")
    print(f"Debug application ID: {package_id}.beta")
    print("API credential values were not printed.")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, KeyError, json.JSONDecodeError, RuntimeError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        raise SystemExit(1)
