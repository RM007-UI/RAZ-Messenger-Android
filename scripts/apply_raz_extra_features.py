#!/usr/bin/env python3
"""Port the first native TeleVip-style controls directly into the RAZ Telegram source tree.

This script modifies the Telegram source that is compiled into the main RAZ APK.
It does not create an Xposed module, a companion APK, or an external dependency.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path


def replace_once(path: Path, old: str, new: str, label: str) -> None:
    source = path.read_text(encoding="utf-8")
    if old in source:
        source = source.replace(old, new, 1)
    elif new not in source:
        raise RuntimeError(f"Could not locate upstream anchor for {label}: {path}")
    path.write_text(source, encoding="utf-8")


def insert_after_once(path: Path, anchor: str, addition: str, label: str) -> None:
    source = path.read_text(encoding="utf-8")
    if addition.strip() in source:
        return
    if source.count(anchor) != 1:
        raise RuntimeError(f"Expected exactly one anchor for {label}; found {source.count(anchor)} in {path}")
    source = source.replace(anchor, anchor + addition, 1)
    path.write_text(source, encoding="utf-8")


def write_new_file(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        existing = path.read_text(encoding="utf-8")
        if existing != content:
            raise RuntimeError(f"Refusing to overwrite an existing non-matching RAZ feature file: {path}")
        return
    path.write_text(content, encoding="utf-8")


PREFERENCES_SOURCE = r'''package org.telegram.messenger;

import android.content.Context;
import android.content.SharedPreferences;

public final class RazFeaturePreferences {
    private static final String PREFS = "raz_native_features";

    private RazFeaturePreferences() {}

    private static SharedPreferences preferences() {
        Context context = ApplicationLoader.applicationContext;
        return context == null ? null : context.getSharedPreferences(PREFS, Context.MODE_PRIVATE);
    }

    public static boolean isEnabled(String key) {
        SharedPreferences prefs = preferences();
        return prefs != null && prefs.getBoolean(key, false);
    }

    public static void setEnabled(String key, boolean enabled) {
        SharedPreferences prefs = preferences();
        if (prefs != null) {
            prefs.edit().putBoolean(key, enabled).apply();
        }
    }

    public static boolean shouldHideReadReceipt(long dialogId, MessagesController controller) {
        if (controller == null || dialogId == 0 || DialogObject.isEncryptedDialog(dialogId)) {
            return false;
        }
        if (dialogId > 0) {
            return isEnabled("hide_seen_private");
        }
        TLRPC.Chat chat = controller.getChat(-dialogId);
        if (chat != null && chat.broadcast && !chat.megagroup) {
            return isEnabled("hide_seen_channels");
        }
        return isEnabled("hide_seen_groups");
    }
}
'''

DIALOG_SOURCE = r'''package org.telegram.ui;

import android.app.AlertDialog;
import android.content.Context;

import org.telegram.messenger.RazFeaturePreferences;

public final class RazFeaturesDialog {
    private RazFeaturesDialog() {}

    public static void show(Context context) {
        if (context == null) return;
        final String[] categories = {
                "Privacy & Ghost Mode",
                "Messages",
                "Media",
                "Interface",
                "Connections",
                "Other"
        };
        new AlertDialog.Builder(context)
                .setTitle("RAZ Features")
                .setItems(categories, (dialog, which) -> {
                    switch (which) {
                        case 0:
                            showOptions(context, "Privacy & Ghost Mode",
                                    new String[] {
                                            "Hide typing indicator",
                                            "Hide read receipts in private chats",
                                            "Hide read receipts in groups",
                                            "Hide read receipts in channels",
                                            "Hide story view status"
                                    },
                                    new String[] {
                                            "hide_typing",
                                            "hide_seen_private",
                                            "hide_seen_groups",
                                            "hide_seen_channels",
                                            "hide_story_views"
                                    });
                            break;
                        case 1:
                            showOptions(context, "Messages",
                                    new String[] {
                                            "Show deleted messages (private chats)",
                                            "Show deleted messages (groups)",
                                            "Show deleted messages (channels)",
                                            "Save message edit history",
                                            "Show message ID",
                                            "Show seconds in timestamps"
                                    },
                                    new String[] {
                                            "show_deleted_private",
                                            "show_deleted_groups",
                                            "show_deleted_channels",
                                            "save_edit_history",
                                            "show_message_id",
                                            "show_time_seconds"
                                    });
                            break;
                        case 2:
                            showOptions(context, "Media",
                                    new String[] {
                                            "Save self-destructing media",
                                            "Prevent local media deletion",
                                            "Save protected stories",
                                            "Save voice messages"
                                    },
                                    new String[] {
                                            "save_secret_media",
                                            "prevent_media_deletion",
                                            "save_protected_stories",
                                            "save_voice_messages"
                                    });
                            break;
                        case 3:
                            showOptions(context, "Interface",
                                    new String[] {
                                            "Hide pinned-message banner",
                                            "Hide new-chat button",
                                            "Hide sponsored messages",
                                            "Hide proxy sponsor",
                                            "Always show proxy shortcut",
                                            "Always show downloads shortcut",
                                            "Hide bottom navigation tabs",
                                            "Disable channel swipe-back",
                                            "Disable profile swipe-back"
                                    },
                                    new String[] {
                                            "hide_pinned_messages",
                                            "hide_new_chat_button",
                                            "hide_sponsored_ads",
                                            "hide_proxy_sponsor",
                                            "always_show_proxy",
                                            "always_show_downloads",
                                            "hide_bottom_tabs",
                                            "disable_channel_swipe",
                                            "disable_profile_swipe"
                                    });
                            break;
                        case 4:
                            showOptions(context, "Connections",
                                    new String[] {
                                            "Increase download concurrency",
                                            "Increase upload concurrency"
                                    },
                                    new String[] {
                                            "download_speed_boost",
                                            "upload_speed_boost"
                                    });
                            break;
                        case 5:
                            showOptions(context, "Other",
                                    new String[] {
                                            "Hide phone number in profile",
                                            "Hide online status where supported",
                                            "Show account ID and data center",
                                            "Disable number rounding",
                                            "Remove local content-saving restrictions",
                                            "Local Premium interface preview",
                                            "Hide update prompts"
                                    },
                                    new String[] {
                                            "hide_phone",
                                            "hide_online",
                                            "show_profile_id_dc",
                                            "disable_number_rounding",
                                            "remove_content_saving_restrictions",
                                            "local_premium_preview",
                                            "hide_update_prompts"
                                    });
                            break;
                    }
                })
                .setNegativeButton("Close", null)
                .show();
    }

    private static void showOptions(Context context, String title, String[] labels, String[] keys) {
        boolean[] checked = new boolean[keys.length];
        for (int i = 0; i < keys.length; i++) {
            checked[i] = RazFeaturePreferences.isEnabled(keys[i]);
        }
        new AlertDialog.Builder(context)
                .setTitle(title)
                .setMultiChoiceItems(labels, checked, (dialog, which, enabled) ->
                        RazFeaturePreferences.setEnabled(keys[which], enabled))
                .setPositiveButton("Done", null)
                .show();
    }
}
'''


def main() -> int:
    if len(sys.argv) != 2 or sys.argv[1] in ("-h", "--help"):
        print("Usage: python3 scripts/apply_raz_extra_features.py <telegram-source-dir>")
        return 0 if len(sys.argv) == 2 else 2

    upstream = Path(sys.argv[1]).resolve()
    if not upstream.is_dir():
        raise SystemExit(f"Telegram source checkout not found: {upstream}")

    java = upstream / "TMessagesProj/src/main/java"
    messenger = java / "org/telegram/messenger"
    ui = java / "org/telegram/ui"

    settings = ui / "SettingsActivity.java"
    messages_controller = messenger / "MessagesController.java"
    stories_controller = messenger / "StoriesController.java"

    required = (settings, messages_controller, stories_controller)
    missing = [str(path.relative_to(upstream)) for path in required if not path.is_file()]
    if missing:
        raise SystemExit("Unexpected Telegram source layout; missing: " + ", ".join(missing))

    write_new_file(messenger / "RazFeaturePreferences.java", PREFERENCES_SOURCE)
    write_new_file(ui / "RazFeaturesDialog.java", DIALOG_SOURCE)

    # Expose the feature controls in the actual RAZ Settings screen.
    settings_row_anchor = (
        '        items.add(SettingCell.Factory.of(10, IconBackgroundColors.PURPLE.top, '
        'IconBackgroundColors.PURPLE.bottom, R.drawable.settings_language, getString(R.string.SettingsLanguage), '
        'LocaleController.getCurrentLanguageName()));'
    )
    settings_row = '''
        items.add(SettingCell.Factory.of(26, IconBackgroundColors.BLUE.top, IconBackgroundColors.BLUE.bottom,
                R.drawable.settings_privacy, "RAZ Features", "Native privacy, message, media and interface controls"));'''
    insert_after_once(settings, settings_row_anchor, "\n" + settings_row, "RAZ Settings row")

    click_anchor = '''            case 24: {
                presentFragment(new RoundVideoSettingsActivity());
                break;
            }'''
    click_case = '''
            case 26: {
                RazFeaturesDialog.show(getContext());
                break;
            }'''
    insert_after_once(settings, click_anchor, click_case, "RAZ Settings click handler")

    # Hide Typing: stop the outgoing typing/action request while keeping normal local input.
    typing_anchor = '''    public boolean sendTyping(long dialogId, long threadMsgId, int action, String emojicon, int classGuid) {
        if (action < 0 || action >= sendingTypings.length || dialogId == 0) {'''
    typing_replacement = '''    public boolean sendTyping(long dialogId, long threadMsgId, int action, String emojicon, int classGuid) {
        if (RazFeaturePreferences.isEnabled("hide_typing")) {
            return false;
        }
        if (action < 0 || action >= sendingTypings.length || dialogId == 0) {'''
    replace_once(messages_controller, typing_anchor, typing_replacement, "hide typing")

    # Hide Seen: local read state still updates, but the outgoing server read task is suppressed.
    read_anchor = '''    private void completeReadTask(ReadTask task) {
        if (task.replyId != 0 && task.monoForumPeerId == 0) {'''
    read_replacement = '''    private void completeReadTask(ReadTask task) {
        if (RazFeaturePreferences.shouldHideReadReceipt(task.dialogId, this)) {
            return;
        }
        if (task.replyId != 0 && task.monoForumPeerId == 0) {'''
    replace_once(messages_controller, read_anchor, read_replacement, "hide read receipts")

    # Hide Story View: retain local story progress but suppress the read/view RPC.
    story_anchor = '''            TL_stories.TL_stories_readStories req = new TL_stories.TL_stories_readStories();
            req.peer = MessagesController.getInstance(currentAccount).getInputPeer(dialogId);
            req.max_id = storyItem.id;
            ConnectionsManager.getInstance(currentAccount).sendRequest(req, null);'''
    story_replacement = '''            TL_stories.TL_stories_readStories req = new TL_stories.TL_stories_readStories();
            req.peer = MessagesController.getInstance(currentAccount).getInputPeer(dialogId);
            req.max_id = storyItem.id;
            if (!RazFeaturePreferences.isEnabled("hide_story_views")) {
                ConnectionsManager.getInstance(currentAccount).sendRequest(req, null);
            }'''
    replace_once(stories_controller, story_anchor, story_replacement, "hide story read status")

    # Scope is the same signed-in RAZ process; preferences are stored locally in the main app.
    checks = {
        settings: ("RAZ Features", "RazFeaturesDialog.show(getContext());"),
        messages_controller: (
            'RazFeaturePreferences.isEnabled("hide_typing")',
            "RazFeaturePreferences.shouldHideReadReceipt(task.dialogId, this)",
        ),
        stories_controller: ('RazFeaturePreferences.isEnabled("hide_story_views")',),
    }
    for file_path, needles in checks.items():
        source = file_path.read_text(encoding="utf-8")
        for needle in needles:
            if needle not in source:
                raise RuntimeError(f"Native RAZ feature patch verification failed: {needle} in {file_path}")

    print("Applied native RAZ feature controls to the main Telegram/RAZ source tree:")
    print("  - Settings entry: RAZ Features")
    print("  - Hide Typing")
    print("  - Hide Seen (private chats / groups / channels)")
    print("  - Hide Story View status")
    print("  - Additional TeleVip-style controls are exposed for subsequent native ports;")
    print("    they remain inactive until their corresponding core implementation is added.")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, RuntimeError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        raise SystemExit(1)
