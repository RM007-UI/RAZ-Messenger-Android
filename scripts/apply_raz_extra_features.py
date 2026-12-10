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


def insert_at_method_start(path: Path, signature_pattern: str, body: str, label: str) -> None:
    source = path.read_text(encoding="utf-8")
    if body.strip() in source:
        return
    matches = list(re.finditer(signature_pattern, source, re.MULTILINE))
    if len(matches) != 1:
        raise RuntimeError(f"Expected exactly one method entry for {label}; found {len(matches)} in {path}")
    match = matches[0]
    source = source[:match.end()] + "\n" + body + "\n" + source[match.end():]
    path.write_text(source, encoding="utf-8")


PREFERENCES_SOURCE = r'''package org.telegram.messenger;

import android.content.Context;
import android.content.SharedPreferences;

import org.telegram.tgnet.TLRPC;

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

    public static int getInt(String key, int defaultValue) {
        SharedPreferences prefs = preferences();
        return prefs == null ? defaultValue : prefs.getInt(key, defaultValue);
    }

    public static void setInt(String key, int value) {
        SharedPreferences prefs = preferences();
        if (prefs != null) prefs.edit().putInt(key, value).apply();
    }

    public static int getDownloadSpeedMode() {
        return Math.max(0, Math.min(2, getInt("download_speed_mode", 0)));
    }

    public static boolean shouldShowDeletedMessages() {
        SharedPreferences prefs = preferences();
        return prefs == null || prefs.getBoolean("show_deleted_messages", true);
    }

    public static boolean isEnabledOrDefault(String key, boolean defaultValue) {
        SharedPreferences prefs = preferences();
        return prefs == null ? defaultValue : prefs.getBoolean(key, defaultValue);
    }

    public static boolean shouldKeepDeletedMessages(long dialogId, MessagesController controller) {
        if (!shouldShowDeletedMessages() || dialogId == 0
                || DialogObject.isEncryptedDialog(dialogId)) {
            return false;
        }
        if (dialogId > 0) {
            return isEnabledOrDefault("show_deleted_private", true);
        }
        TLRPC.Chat chat = controller != null ? controller.getChat(-dialogId) : null;
        if (chat != null && chat.broadcast && !chat.megagroup) {
            return isEnabledOrDefault("show_deleted_channels", true);
        }
        return isEnabledOrDefault("show_deleted_groups", true);
    }

    public static void markMessageDeleted(long dialogId, int messageId) {
        if (dialogId != 0 && messageId != 0) {
            RazMessageArchive.markDeleted(dialogId, messageId);
        }
    }

    public static boolean isMessageDeleted(long dialogId, int messageId) {
        if (!shouldShowDeletedMessages() || dialogId == 0 || messageId == 0) return false;
        return RazMessageArchive.isDeleted(dialogId, messageId);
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

ARCHIVE_SOURCE = r'''package org.telegram.messenger;

import android.app.AlertDialog;
import android.content.ContentValues;
import android.content.Context;
import android.database.Cursor;
import android.database.sqlite.SQLiteDatabase;
import android.database.sqlite.SQLiteOpenHelper;
import android.database.sqlite.SQLiteStatement;
import android.text.TextUtils;
import android.content.SharedPreferences;
import android.util.LruCache;

import java.util.ArrayList;
import java.util.Collections;
import java.util.HashSet;
import java.util.Set;

import org.telegram.tgnet.TLRPC;

public final class RazMessageArchive extends SQLiteOpenHelper {
    private static final String DB_NAME = "raz_message_archive.db";
    private static final String TABLE = "archive";
    private static final String DELETED_TABLE = "deleted_messages";
    private static final String LEGACY_PREFS = "raz_native_features";
    private static final String LEGACY_DELETED_IDS = "deleted_message_ids";
    private static final LruCache<String, Boolean> DELETED_CACHE = new LruCache<>(4096);
    private static volatile boolean legacyDeletedIdsMigrated;
    private static volatile RazMessageArchive instance;

    private RazMessageArchive(Context context) {
        super(context.getApplicationContext(), DB_NAME, null, 3);
    }

    private static synchronized RazMessageArchive instance(Context context) {
        if (instance == null && context != null) {
            instance = new RazMessageArchive(context);
        }
        return instance;
    }

    @Override
    public void onCreate(SQLiteDatabase db) {
        db.execSQL("CREATE TABLE " + TABLE + " (" +
                "_id INTEGER PRIMARY KEY AUTOINCREMENT, " +
                "dialog_id INTEGER NOT NULL, " +
                "message_id INTEGER NOT NULL, " +
                "kind TEXT NOT NULL, " +
                "content TEXT NOT NULL, " +
                "message_date INTEGER NOT NULL, " +
                "saved_at INTEGER NOT NULL)");
        db.execSQL("CREATE INDEX archive_message_idx ON " + TABLE + "(dialog_id, message_id)");
        createDeletedMessagesTable(db);
    }

    private static void createDeletedMessagesTable(SQLiteDatabase db) {
        db.execSQL("CREATE TABLE IF NOT EXISTS " + DELETED_TABLE + " (" +
                "dialog_id INTEGER NOT NULL, " +
                "message_id INTEGER NOT NULL, " +
                "PRIMARY KEY(dialog_id, message_id))");
    }

    @Override
    public void onUpgrade(SQLiteDatabase db, int oldVersion, int newVersion) {
        if (oldVersion < 2) {
            db.delete(TABLE, "kind=?", new String[]{"Deleted"});
        }
        if (oldVersion < 3) {
            createDeletedMessagesTable(db);
        }
    }

    private static String deletedKey(long dialogId, int messageId) {
        return dialogId + ":" + messageId;
    }

    private void migrateLegacyDeletedIds(SQLiteDatabase db) {
        if (legacyDeletedIdsMigrated) return;
        synchronized (RazMessageArchive.class) {
            if (legacyDeletedIdsMigrated) return;
            Context context = ApplicationLoader.applicationContext;
            if (context == null) return;

            SharedPreferences prefs = context.getSharedPreferences(LEGACY_PREFS, Context.MODE_PRIVATE);
            Set<String> stored = prefs.getStringSet(LEGACY_DELETED_IDS, Collections.emptySet());
            if (stored != null && !stored.isEmpty()) {
                HashSet<String> legacyIds = new HashSet<>(stored);
                SQLiteStatement insert = db.compileStatement(
                        "INSERT OR IGNORE INTO " + DELETED_TABLE + "(dialog_id, message_id) VALUES(?, ?)");
                db.beginTransaction();
                try {
                    for (String value : legacyIds) {
                        if (value == null) continue;
                        int separator = value.lastIndexOf(':');
                        if (separator <= 0 || separator >= value.length() - 1) continue;
                        try {
                            long dialogId = Long.parseLong(value.substring(0, separator));
                            int messageId = Integer.parseInt(value.substring(separator + 1));
                            if (dialogId == 0 || messageId == 0) continue;
                            insert.clearBindings();
                            insert.bindLong(1, dialogId);
                            insert.bindLong(2, messageId);
                            insert.executeInsert();
                            DELETED_CACHE.put(deletedKey(dialogId, messageId), true);
                        } catch (NumberFormatException ignored) {
                            // Skip malformed legacy entries; keep valid message IDs.
                        }
                    }
                    db.setTransactionSuccessful();
                } finally {
                    db.endTransaction();
                    insert.close();
                }
                // Remove old preferences only after the SQL transaction committed.
                prefs.edit().remove(LEGACY_DELETED_IDS).apply();
            }
            legacyDeletedIdsMigrated = true;
        }
    }

    public static void markDeleted(long dialogId, int messageId) {
        if (dialogId == 0 || messageId == 0) return;
        RazMessageArchive archive = instance(ApplicationLoader.applicationContext);
        if (archive == null) return;
        try {
            SQLiteDatabase db = archive.getWritableDatabase();
            archive.migrateLegacyDeletedIds(db);
            ContentValues values = new ContentValues();
            values.put("dialog_id", dialogId);
            values.put("message_id", messageId);
            db.insertWithOnConflict(DELETED_TABLE, null, values, SQLiteDatabase.CONFLICT_IGNORE);
            DELETED_CACHE.put(deletedKey(dialogId, messageId), true);
        } catch (Throwable error) {
            FileLog.e(error);
        }
    }

    public static boolean isDeleted(long dialogId, int messageId) {
        if (dialogId == 0 || messageId == 0) return false;
        String key = deletedKey(dialogId, messageId);
        Boolean cached = DELETED_CACHE.get(key);
        if (cached != null) return cached;

        RazMessageArchive archive = instance(ApplicationLoader.applicationContext);
        if (archive == null) return false;
        Cursor cursor = null;
        try {
            SQLiteDatabase db = archive.getReadableDatabase();
            archive.migrateLegacyDeletedIds(db);
            cursor = db.rawQuery(
                    "SELECT 1 FROM " + DELETED_TABLE + " WHERE dialog_id=? AND message_id=? LIMIT 1",
                    new String[]{String.valueOf(dialogId), String.valueOf(messageId)});
            boolean deleted = cursor.moveToFirst();
            DELETED_CACHE.put(key, deleted);
            return deleted;
        } catch (Throwable error) {
            FileLog.e(error);
            return false;
        } finally {
            if (cursor != null) cursor.close();
        }
    }

    public static ArrayList<long[]> getDeletedBatch(int limit) {
        ArrayList<long[]> rows = new ArrayList<>();
        RazMessageArchive archive = instance(ApplicationLoader.applicationContext);
        if (archive == null) return rows;
        Cursor cursor = null;
        try {
            SQLiteDatabase db = archive.getWritableDatabase();
            archive.migrateLegacyDeletedIds(db);
            int safeLimit = Math.max(1, Math.min(1000, limit));
            cursor = db.rawQuery(
                    "SELECT dialog_id,message_id FROM " + DELETED_TABLE +
                            " ORDER BY dialog_id,message_id LIMIT " + safeLimit,
                    null);
            while (cursor.moveToNext()) {
                rows.add(new long[]{cursor.getLong(0), cursor.getInt(1)});
            }
        } catch (Throwable error) {
            FileLog.e(error);
        } finally {
            if (cursor != null) cursor.close();
        }
        return rows;
    }

    public static void removeDeleted(long dialogId, int messageId) {
        if (dialogId == 0 || messageId == 0) return;
        String key = deletedKey(dialogId, messageId);
        DELETED_CACHE.remove(key);
        RazMessageArchive archive = instance(ApplicationLoader.applicationContext);
        if (archive == null) return;
        try {
            archive.getWritableDatabase().delete(
                    DELETED_TABLE, "dialog_id=? AND message_id=?",
                    new String[]{String.valueOf(dialogId), String.valueOf(messageId)});
        } catch (Throwable error) {
            FileLog.e(error);
        }
    }

    public static void savePreviousEdit(TLRPC.Message message) {
        save(message, "Previous edit");
    }

    private static void save(TLRPC.Message message, String kind) {
        if (message == null || TextUtils.isEmpty(message.message)) return;
        RazMessageArchive archive = instance(ApplicationLoader.applicationContext);
        if (archive == null) return;

        try {
            long dialogId = message.dialog_id != 0 ? message.dialog_id : MessageObject.getDialogId(message);
            if (dialogId == 0 || message.id == 0) return;
            SQLiteDatabase db = archive.getWritableDatabase();
            Cursor duplicate = db.rawQuery(
                    "SELECT 1 FROM " + TABLE + " WHERE dialog_id=? AND message_id=? AND kind=? AND content=? LIMIT 1",
                    new String[]{
                            String.valueOf(dialogId),
                            String.valueOf(message.id),
                            kind,
                            message.message
                    });
            boolean exists;
            try {
                exists = duplicate.moveToFirst();
            } finally {
                duplicate.close();
            }
            if (exists) return;

            ContentValues values = new ContentValues();
            values.put("dialog_id", dialogId);
            values.put("message_id", message.id);
            values.put("kind", kind);
            values.put("content", message.message);
            values.put("message_date", message.date);
            values.put("saved_at", System.currentTimeMillis());
            db.insert(TABLE, null, values);
        } catch (Throwable error) {
            FileLog.e(error);
        }
    }

    public static void show(Context context) {
        if (context == null) return;
        RazMessageArchive archive = instance(context);
        if (archive == null) return;
        ArrayList<Entry> entries = new ArrayList<>();
        try {
            Cursor cursor = archive.getReadableDatabase().rawQuery(
                    "SELECT dialog_id,message_id,kind,content,message_date FROM " + TABLE + " WHERE kind='Previous edit' ORDER BY _id DESC LIMIT 100",
                    null);
            try {
                while (cursor.moveToNext()) {
                    entries.add(new Entry(
                            cursor.getLong(0),
                            cursor.getInt(1),
                            cursor.getString(2),
                            cursor.getString(3),
                            cursor.getLong(4)
                    ));
                }
            } finally {
                cursor.close();
            }
        } catch (Throwable error) {
            FileLog.e(error);
        }

        if (entries.isEmpty()) {
            new AlertDialog.Builder(context)
                    .setTitle("RAZ Edit History")
                    .setMessage("No saved edit history yet.")
                    .setPositiveButton("Close", null)
                    .show();
            return;
        }

        String[] labels = new String[entries.size()];
        for (int i = 0; i < entries.size(); i++) {
            Entry entry = entries.get(i);
            String preview = entry.content.replace('\n', ' ').trim();
            if (preview.length() > 64) preview = preview.substring(0, 61) + "...";
            labels[i] = entry.kind + " · #" + entry.messageId + " · " + preview;
        }

        new AlertDialog.Builder(context)
                .setTitle("RAZ Edit History")
                .setItems(labels, (dialog, which) -> showEntry(context, entries.get(which)))
                .setPositiveButton("Clear edit history", (dialog, which) -> {
                    try {
                        archive.getWritableDatabase().delete(TABLE, null, null);
                    } catch (Throwable error) {
                        FileLog.e(error);
                    }
                })
                .setNegativeButton("Close", null)
                .show();
    }

    private static void showEntry(Context context, Entry entry) {
        new AlertDialog.Builder(context)
                .setTitle(entry.kind + " · Message #" + entry.messageId)
                .setMessage(entry.content)
                .setPositiveButton("Close", null)
                .show();
    }

    private static final class Entry {
        final long dialogId;
        final int messageId;
        final String kind;
        final String content;
        final long date;

        Entry(long dialogId, int messageId, String kind, String content, long date) {
            this.dialogId = dialogId;
            this.messageId = messageId;
            this.kind = kind;
            this.content = content;
            this.date = date;
        }
    }
}
'''

CALENDAR_SOURCE = r'''package org.telegram.messenger;

import java.time.Instant;
import java.time.ZoneId;
import java.time.chrono.HijrahDate;
import java.time.temporal.ChronoField;
import java.util.Calendar;

public final class RazCalendarUtils {
    private static final String[] JALALI_FA = {
            "فروردین", "اردیبهشت", "خرداد", "تیر", "مرداد", "شهریور",
            "مهر", "آبان", "آذر", "دی", "بهمن", "اسفند"
    };
    private static final String[] JALALI_EN = {
            "Farvardin", "Ordibehesht", "Khordad", "Tir", "Mordad", "Shahrivar",
            "Mehr", "Aban", "Azar", "Dey", "Bahman", "Esfand"
    };
    private static final String[] HIJRI_FA = {
            "محرم", "صفر", "ربیع‌الاول", "ربیع‌الثانی", "جمادی‌الاول",
            "جمادی‌الثانی", "رجب", "شعبان", "رمضان", "شوال", "ذی‌القعده", "ذی‌الحجه"
    };
    private static final String[] HIJRI_EN = {
            "Muharram", "Safar", "Rabi al-Awwal", "Rabi al-Thani", "Jumada al-Awwal",
            "Jumada al-Thani", "Rajab", "Shaban", "Ramadan", "Shawwal", "Dhul Qadah", "Dhul Hijjah"
    };

    private RazCalendarUtils() {}

    public static String formatYearMonth(long epochSeconds, boolean alwaysShowYear, int mode) {
        long millis = epochSeconds * 1000L;
        boolean rtl = LocaleController.isRTL;
        int year;
        int month;
        String monthName;
        if (mode == 1) {
            HijrahDate date = HijrahDate.from(
                    Instant.ofEpochMilli(millis).atZone(ZoneId.systemDefault()));
            year = date.get(ChronoField.YEAR);
            month = date.get(ChronoField.MONTH_OF_YEAR);
            monthName = (rtl ? HIJRI_FA : HIJRI_EN)[month - 1];
        } else if (mode == 2) {
            Calendar calendar = Calendar.getInstance();
            calendar.setTimeInMillis(millis);
            int[] jalali = gregorianToJalali(
                    calendar.get(Calendar.YEAR),
                    calendar.get(Calendar.MONTH) + 1,
                    calendar.get(Calendar.DAY_OF_MONTH));
            year = jalali[0];
            month = jalali[1];
            monthName = (rtl ? JALALI_FA : JALALI_EN)[month - 1];
        } else {
            return null;
        }

        Calendar now = Calendar.getInstance();
        if (mode == 1) {
            HijrahDate current = HijrahDate.from(
                    Instant.ofEpochMilli(now.getTimeInMillis()).atZone(ZoneId.systemDefault()));
            if (!alwaysShowYear && year == current.get(ChronoField.YEAR)) return monthName;
        } else {
            int[] current = gregorianToJalali(
                    now.get(Calendar.YEAR), now.get(Calendar.MONTH) + 1, now.get(Calendar.DAY_OF_MONTH));
            if (!alwaysShowYear && year == current[0]) return monthName;
        }
        return monthName + " " + year;
    }

    private static int[] gregorianToJalali(int gy, int gm, int gd) {
        int[] gdm = {0, 31, 59, 90, 120, 151, 181, 212, 243, 273, 304, 334};
        int gy2 = gm > 2 ? gy + 1 : gy;
        int dayNo = 355666 + 365 * gy + (gy2 + 3) / 4
                - (gy2 + 99) / 100 + (gy2 + 399) / 400 + gd + gdm[gm - 1];
        int jy = -1595 + 33 * (dayNo / 12053);
        dayNo %= 12053;
        jy += 4 * (dayNo / 1461);
        dayNo %= 1461;
        if (dayNo > 365) {
            jy += (dayNo - 1) / 365;
            dayNo = (dayNo - 1) % 365;
        }
        int jm;
        int jd;
        if (dayNo < 186) {
            jm = 1 + dayNo / 31;
            jd = 1 + dayNo % 31;
        } else {
            jm = 7 + (dayNo - 186) / 30;
            jd = 1 + (dayNo - 186) % 30;
        }
        return new int[]{jy, jm, jd};
    }
}
'''


DELETED_TOOLS_SOURCE = r'''package org.telegram.messenger;

import android.content.Context;
import android.widget.Toast;

import java.util.ArrayList;
import java.util.HashMap;
import java.util.Map;

import org.telegram.tgnet.TLRPC;

public final class RazDeletedMessageTools {
    private static final int BATCH_SIZE = 200;

    private RazDeletedMessageTools() {}

    public static void deleteLocalMessage(int account, long dialogId, long channelId,
                                          int messageId, int topicId) {
        if (account < 0 || dialogId == 0 || messageId <= 0) return;
        MessagesStorage storage = MessagesStorage.getInstance(account);
        if (storage == null || storage.getStorageQueue() == null) return;

        storage.getStorageQueue().postRunnable(() -> {
            try {
                ArrayList<Integer> ids = new ArrayList<>(1);
                ids.add(messageId);
                storage.markMessagesAsDeleted(dialogId, ids, false, true, 0, topicId);
                storage.updateDialogsWithDeletedMessages(dialogId, channelId, ids, null);
                RazMessageArchive.removeDeleted(dialogId, messageId);
                AndroidUtilities.runOnUIThread(() ->
                        NotificationCenter.getInstance(account).postNotificationName(
                                NotificationCenter.messagesDeleted, ids, channelId, false));
            } catch (Throwable error) {
                FileLog.e(error);
            }
        });
    }

    public static void clearAll(Context context, int account) {
        if (account < 0) return;
        MessagesStorage storage = MessagesStorage.getInstance(account);
        if (storage == null || storage.getStorageQueue() == null) return;
        Context appContext = context != null
                ? context.getApplicationContext()
                : ApplicationLoader.applicationContext;

        storage.getStorageQueue().postRunnable(() -> {
            int removedCount = 0;
            String previousFirst = null;
            try {
                while (true) {
                    ArrayList<long[]> batch = RazMessageArchive.getDeletedBatch(BATCH_SIZE);
                    if (batch.isEmpty()) break;
                    String firstKey = batch.get(0)[0] + ":" + batch.get(0)[1];
                    if (firstKey.equals(previousFirst)) {
                        FileLog.e("RAZ retained-message cleanup stopped because the database made no progress");
                        break;
                    }
                    previousFirst = firstKey;

                    Map<Long, ArrayList<Integer>> notifications = new HashMap<>();
                    for (long[] ref : batch) {
                        long dialogId = ref[0];
                        int messageId = (int) ref[1];
                        long channelId = resolveChannelId(dialogId, account);

                        ArrayList<Integer> ids = new ArrayList<>(1);
                        ids.add(messageId);
                        storage.markMessagesAsDeleted(dialogId, ids, false, true, 0, 0);
                        storage.updateDialogsWithDeletedMessages(dialogId, channelId, ids, null);
                        RazMessageArchive.removeDeleted(dialogId, messageId);
                        notifications.computeIfAbsent(channelId, key -> new ArrayList<>()).add(messageId);
                        removedCount++;
                    }

                    AndroidUtilities.runOnUIThread(() -> {
                        for (Map.Entry<Long, ArrayList<Integer>> entry : notifications.entrySet()) {
                            NotificationCenter.getInstance(account).postNotificationName(
                                    NotificationCenter.messagesDeleted, entry.getValue(), entry.getKey(), false);
                        }
                    });
                }
            } catch (Throwable error) {
                FileLog.e(error);
            }

            final int totalRemoved = removedCount;
            AndroidUtilities.runOnUIThread(() -> {
                if (appContext != null) {
                    Toast.makeText(appContext,
                            "Removed " + totalRemoved + " retained messages from this device",
                            Toast.LENGTH_LONG).show();
                }
            });
        });
    }

    private static long resolveChannelId(long dialogId, int account) {
        if (dialogId >= 0) return 0;
        try {
            TLRPC.Chat chat = MessagesController.getInstance(account).getChat(-dialogId);
            return ChatObject.isChannel(chat) ? chat.id : 0;
        } catch (Throwable error) {
            FileLog.e(error);
            return 0;
        }
    }
}
'''

MARK_READ_AFTER_SEND_SOURCE = r'''package org.telegram.messenger;

import org.telegram.SQLite.SQLiteCursor;
import org.telegram.tgnet.TLObject;
import org.telegram.tgnet.TLRPC;

public final class RazMarkReadAfterSend {
    private static final java.util.concurrent.ConcurrentHashMap<String, Long> FORCED_READS =
            new java.util.concurrent.ConcurrentHashMap<>();

    private RazMarkReadAfterSend() {}

    public static void onSuccessfulRequest(int account, TLObject request) {
        if (request == null) return;

        final boolean reactionRequest = request instanceof TLRPC.TL_messages_sendReaction;
        final boolean messageRequest = request instanceof TLRPC.TL_messages_sendMessage
                || request instanceof TLRPC.TL_messages_sendMedia
                || request instanceof TLRPC.TL_messages_sendMultiMedia
                || request instanceof TLRPC.TL_messages_sendInlineBotResult;
        if (!messageRequest && !reactionRequest) return;

        if (!RazFeaturePreferences.isEnabled("mark_read_after_send")) {
            FileLog.d("RAZ auto-read: option disabled for " + request.getClass().getSimpleName());
            return;
        }

        final TLRPC.InputPeer peer;
        final int reactionMessageId;
        if (request instanceof TLRPC.TL_messages_sendMessage) {
            peer = ((TLRPC.TL_messages_sendMessage) request).peer;
            reactionMessageId = 0;
        } else if (request instanceof TLRPC.TL_messages_sendMedia) {
            peer = ((TLRPC.TL_messages_sendMedia) request).peer;
            reactionMessageId = 0;
        } else if (request instanceof TLRPC.TL_messages_sendMultiMedia) {
            peer = ((TLRPC.TL_messages_sendMultiMedia) request).peer;
            reactionMessageId = 0;
        } else if (request instanceof TLRPC.TL_messages_sendInlineBotResult) {
            peer = ((TLRPC.TL_messages_sendInlineBotResult) request).peer;
            reactionMessageId = 0;
        } else {
            TLRPC.TL_messages_sendReaction reaction = (TLRPC.TL_messages_sendReaction) request;
            peer = reaction.peer;
            reactionMessageId = reaction.msg_id;
        }

        if (peer == null) {
            FileLog.d("RAZ auto-read: missing peer for " + request.getClass().getSimpleName());
            return;
        }

        final long dialogId;
        if (peer instanceof TLRPC.TL_inputPeerUser) {
            dialogId = ((TLRPC.TL_inputPeerUser) peer).user_id;
        } else if (peer instanceof TLRPC.TL_inputPeerChat) {
            dialogId = -((TLRPC.TL_inputPeerChat) peer).chat_id;
        } else if (peer instanceof TLRPC.TL_inputPeerChannel) {
            dialogId = -((TLRPC.TL_inputPeerChannel) peer).channel_id;
        } else if (peer instanceof TLRPC.TL_inputPeerSelf) {
            dialogId = UserConfig.getInstance(account).getClientUserId();
        } else if (peer instanceof TLRPC.TL_inputPeerUserFromMessage) {
            dialogId = ((TLRPC.TL_inputPeerUserFromMessage) peer).user_id;
        } else if (peer instanceof TLRPC.TL_inputPeerChannelFromMessage) {
            dialogId = -((TLRPC.TL_inputPeerChannelFromMessage) peer).channel_id;
        } else {
            FileLog.d("RAZ auto-read: unsupported peer type " + peer.getClass().getSimpleName());
            return;
        }

        FileLog.d("RAZ auto-read: successful " + request.getClass().getSimpleName()
                + " for dialog " + dialogId);

        AndroidUtilities.runOnUIThread(() -> {
            try {
                MessagesController controller = MessagesController.getInstance(account);
                ensurePeerLoaded(controller, account, dialogId, reactionMessageId,
                        reactionRequest, request.getClass().getSimpleName());
            } catch (Throwable error) {
                FileLog.e(error);
            }
        });
    }

    // Mirror Telegram's AutoMessageHeardReceiver: resolve User/Chat objects from
    // MessagesStorage before calling markDialogAsRead, so getInputPeer() can build
    // a valid readHistory request for dialogs that are not currently in memory.
    private static void ensurePeerLoaded(MessagesController controller, int account,
                                         long dialogId, int reactionMessageId,
                                         boolean reactionRequest, String requestName) {
        MessagesStorage storage = MessagesStorage.getInstance(account);
        if (DialogObject.isUserDialog(dialogId) && controller.getUser(dialogId) == null) {
            Utilities.globalQueue.postRunnable(() -> {
                TLRPC.User user = storage != null ? storage.getUserSync(dialogId) : null;
                AndroidUtilities.runOnUIThread(() -> {
                    if (user != null) controller.putUser(user, true);
                    performRead(controller, account, dialogId, reactionMessageId, reactionRequest, requestName);
                });
            });
            return;
        }

        if (DialogObject.isChatDialog(dialogId) && controller.getChat(-dialogId) == null) {
            Utilities.globalQueue.postRunnable(() -> {
                TLRPC.Chat chat = storage != null ? storage.getChatSync(-dialogId) : null;
                AndroidUtilities.runOnUIThread(() -> {
                    if (chat != null) controller.putChat(chat, true);
                    performRead(controller, account, dialogId, reactionMessageId, reactionRequest, requestName);
                });
            });
            return;
        }

        performRead(controller, account, dialogId, reactionMessageId, reactionRequest, requestName);
    }

    private static void performRead(MessagesController controller, int account,
                                    long dialogId, int reactionMessageId,
                                    boolean reactionRequest, String requestName) {
        TLRPC.Dialog dialog = controller.getDialog(dialogId);
        int maxReadId = dialog != null ? Math.max(0, dialog.top_message) : 0;
        if (reactionMessageId > maxReadId) {
            maxReadId = reactionMessageId;
        }

        if (maxReadId > 0) {
            markDialogRead(controller, account, dialogId, maxReadId,
                    reactionRequest, requestName);
        } else {
            MessagesStorage storage = MessagesStorage.getInstance(account);
            if (storage == null || storage.getStorageQueue() == null) {
                FileLog.d("RAZ auto-read: no dialog or storage for " + dialogId);
            } else {
                storage.getStorageQueue().postRunnable(() -> {
                    SQLiteCursor cursor = null;
                    int storedMaxId = 0;
                    try {
                        cursor = storage.getDatabase().queryFinalized(
                                "SELECT MAX(mid) FROM messages_v2 WHERE uid = " + dialogId + " AND mid > 0");
                        if (cursor != null && cursor.next()) {
                            storedMaxId = cursor.intValue(0);
                        }
                    } catch (Throwable error) {
                        FileLog.e(error);
                    } finally {
                        if (cursor != null) {
                            try { cursor.dispose(); } catch (Throwable ignored) {}
                        }
                    }
                    final int fallbackMaxId = Math.max(storedMaxId, reactionMessageId);
                    AndroidUtilities.runOnUIThread(() -> {
                        if (fallbackMaxId > 0) {
                            markDialogRead(controller, account, dialogId, fallbackMaxId,
                                    reactionRequest, requestName);
                        } else {
                            FileLog.d("RAZ auto-read: no positive message ID for " + dialogId);
                            if (reactionRequest) controller.markReactionsAsRead(dialogId, 0);
                        }
                    });
                });
            }
        }

        // Match Telegram's own AutoMessageHeardReceiver behavior: after an explicit
        // user action in a dialog, clear both its unread history and unread reactions.
        controller.markReactionsAsRead(dialogId, 0);
        FileLog.d("RAZ auto-read: read-reactions RPC queued for dialog " + dialogId
                + " after " + requestName);
    }

    private static void markDialogRead(MessagesController controller, int account,
                                       long dialogId, int maxId, boolean reactionRequest,
                                       String requestName) {
        if (maxId <= 0) return;
        FORCED_READS.put(key(account, dialogId), System.currentTimeMillis());
        controller.markDialogAsRead(
                dialogId, maxId, maxId, 0, false, 0, 0, true, 0);
        FileLog.d("RAZ auto-read: markDialogAsRead queued for dialog " + dialogId
                + " through " + maxId
                + (reactionRequest ? " after reaction " : " after send ")
                + requestName);
    }

    private static String key(int account, long dialogId) {
        return account + ":" + dialogId;
    }

    public static boolean consumeForcedRead(int account, long dialogId) {
        Long createdAt = FORCED_READS.remove(key(account, dialogId));
        return createdAt != null && System.currentTimeMillis() - createdAt < 60_000L;
    }
}
'''


DIALOG_SOURCE = r'''package org.telegram.ui;

import android.app.AlertDialog;
import android.content.Context;

import org.telegram.messenger.RazFeaturePreferences;
import org.telegram.messenger.RazMessageArchive;
import org.telegram.messenger.RazDeletedMessageTools;
import org.telegram.messenger.UserConfig;
import org.telegram.messenger.SharedConfig;

public final class RazFeaturesDialog {
    private RazFeaturesDialog() {}

    public static void show(Context context) {
        if (context == null) return;
        final String[] labels = {
                "Hide typing indicator",
                "Hide read receipts in private chats",
                "Hide read receipts in groups",
                "Hide read receipts in channels",
                "Hide story view status",
                "Hide online status",
                "Hide phone number in profiles",
                "Show message ID beside timestamps and in the copy menu",
                "Show seconds in message timestamps",
                "Keep deleted messages in chat and show Deleted label",
                "Keep deleted messages in private chats",
                "Keep deleted messages in groups",
                "Keep deleted messages in channels",
                "Save previous text when messages are edited",
                "Hide pinned-message banner",
                "Hide new-chat button",
                "Disable channel swipe-back",
                "Disable profile swipe-back",
                "Disable number rounding",
                "Boost uploads",
                "Hide sponsored messages",
                "Hide proxy sponsor",
                "Hide in-app update prompt",
                "Hide Stories locally",
                "Always show Downloads",
                "Hide bottom navigation bar",
                "Show profile ID and active DC",
                "Always show Proxy in overflow menu",
                "Show ordinary voice messages as Music",
                "Enable Telegram native glass blur",
                "Mark chat and unread reactions read after sending a message or reaction"
        };
        final String[] keys = {
                "hide_typing",
                "hide_seen_private",
                "hide_seen_groups",
                "hide_seen_channels",
                "hide_story_views",
                "hide_online",
                "hide_phone",
                "show_message_id",
                "show_time_seconds",
                "show_deleted_messages",
                "show_deleted_private",
                "show_deleted_groups",
                "show_deleted_channels",
                "save_edit_history",
                "hide_pinned_messages",
                "hide_new_chat_button",
                "disable_channel_swipe",
                "disable_profile_swipe",
                "disable_number_rounding",
                "upload_speed_boost",
                "hide_sponsored_ads",
                "hide_proxy_sponsor",
                "hide_update_app",
                "hide_stories",
                "always_show_downloads",
                "hide_bottom_bar",
                "show_profile_id_dc",
                "always_show_proxy",
                "voice_to_music",
                "native_glass_blur",
                "mark_read_after_send"
        };
        boolean[] checked = new boolean[keys.length];
        for (int i = 0; i < keys.length; i++) {
            if ("native_glass_blur".equals(keys[i])) {
                checked[i] = SharedConfig.chatBlurEnabled();
            } else if ("show_deleted_messages".equals(keys[i])) {
                checked[i] = RazFeaturePreferences.shouldShowDeletedMessages();
            } else if ("show_deleted_private".equals(keys[i])
                    || "show_deleted_groups".equals(keys[i])
                    || "show_deleted_channels".equals(keys[i])) {
                checked[i] = RazFeaturePreferences.isEnabledOrDefault(keys[i], true);
            } else {
                checked[i] = RazFeaturePreferences.isEnabled(keys[i]);
            }
        }
        new AlertDialog.Builder(context)
                .setTitle("RAZ Features")
                .setMultiChoiceItems(labels, checked, (dialog, which, enabled) -> {
                    if ("native_glass_blur".equals(keys[which])) {
                        SharedConfig.toggleChatBlur();
                    } else {
                        RazFeaturePreferences.setEnabled(keys[which], enabled);
                    }
                })
                .setPositiveButton("Done", null)
                .setNeutralButton("Manage", (dialog, which) -> showManagement(context))
                .setNegativeButton("Edit history", (dialog, which) -> RazMessageArchive.show(context))
                .show();
    }

    private static void showManagement(Context context) {
        final String[] actions = {
                "Download speed",
                "Calendar",
                "Clear all retained deleted messages"
        };
        new AlertDialog.Builder(context)
                .setTitle("RAZ Management")
                .setItems(actions, (dialog, which) -> {
                    if (which == 0) {
                        showSpeedControls(context);
                    } else if (which == 1) {
                        showCalendarControls(context);
                    } else if (which == 2) {
                        new AlertDialog.Builder(context)
                                .setTitle("Clear retained messages?")
                                .setMessage("This removes retained copies only from this device. It does not send delete requests to Telegram.")
                                .setPositiveButton("Clear on this device", (confirm, action) ->
                                        RazDeletedMessageTools.clearAll(context, UserConfig.selectedAccount))
                                .setNegativeButton("Cancel", null)
                                .show();
                    }
                })
                .setNegativeButton("Close", null)
                .show();
    }

    private static void showSpeedControls(Context context) {
        final String[] modes = {"Off", "Fast", "Ultra"};
        new AlertDialog.Builder(context)
                .setTitle("Download speed boost")
                .setSingleChoiceItems(modes, RazFeaturePreferences.getDownloadSpeedMode(), (dialog, which) -> {
                    RazFeaturePreferences.setInt("download_speed_mode", which);
                    dialog.dismiss();
                })
                .setPositiveButton("Close", null)
                .show();
    }

    private static void showCalendarControls(Context context) {
        final String[] calendars = {"Gregorian", "Hijri", "Jalali"};
        new AlertDialog.Builder(context)
                .setTitle("Calendar")
                .setSingleChoiceItems(calendars,
                        Math.max(0, Math.min(2, RazFeaturePreferences.getInt("custom_calendar_mode", 0))),
                        (dialog, which) -> {
                            RazFeaturePreferences.setInt("custom_calendar_mode", which);
                            dialog.dismiss();
                        })
                .setPositiveButton("Close", null)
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
    stories_controller = ui / "Stories/StoriesController.java"
    locale_controller = messenger / "LocaleController.java"
    profile_activity = ui / "ProfileActivity.java"
    chat_activity = ui / "ChatActivity.java"
    chat_message_cell = ui / "Cells/ChatMessageCell.java"
    dialogs_activity = ui / "DialogsActivity.java"
    features_dialog = ui / "RazFeaturesDialog.java"
    file_load_operation = messenger / "FileLoadOperation.java"
    file_upload_operation = messenger / "FileUploadOperation.java"
    shared_config = messenger / "SharedConfig.java"
    main_tabs_activity = ui / "MainTabsActivity.java"
    message_object = messenger / "MessageObject.java"
    connections_manager = java / "org/telegram/tgnet/ConnectionsManager.java"

    required = (settings, messages_controller, stories_controller, locale_controller, profile_activity, chat_activity, chat_message_cell, dialogs_activity, file_load_operation, file_upload_operation, shared_config, main_tabs_activity, message_object, connections_manager)
    missing = [str(path.relative_to(upstream)) for path in required if not path.is_file()]
    if missing:
        raise SystemExit("Unexpected Telegram source layout; missing: " + ", ".join(missing))

    write_new_file(messenger / "RazFeaturePreferences.java", PREFERENCES_SOURCE)
    write_new_file(messenger / "RazMessageArchive.java", ARCHIVE_SOURCE)
    write_new_file(messenger / "RazCalendarUtils.java", CALENDAR_SOURCE)
    write_new_file(messenger / "RazDeletedMessageTools.java", DELETED_TOOLS_SOURCE)
    write_new_file(messenger / "RazMarkReadAfterSend.java", MARK_READ_AFTER_SEND_SOURCE)
    write_new_file(ui / "RazFeaturesDialog.java", DIALOG_SOURCE)

    # Download boost: preserve Telegram's forced-small-chunk path and only use moderate,
    # bounded request counts for normal file transfers.
    insert_after_once(file_load_operation, "package org.telegram.messenger;",
            "\n\nimport org.telegram.messenger.RazFeaturePreferences;", "download speed preference import")
    download_boost_body = '''        int razDownloadMode = RazFeaturePreferences.getDownloadSpeedMode();
        if (razDownloadMode > 0 && !forceSmallChunk) {
            int razChunkSize = razDownloadMode == 2 ? 1024 * 1024 : 1024 * 512;
            downloadChunkSizeBig = razChunkSize;
            maxDownloadRequests = razDownloadMode == 2 ? 12 : 8;
            maxDownloadRequestsBig = razDownloadMode == 2 ? 12 : 8;
            maxCdnParts = (int) ((1024L * 1024L * 2000L) / razChunkSize);
            return;
        }'''
    insert_at_method_start(file_load_operation, r'\bvoid\s+updateParams\s*\(\s*\)\s*\{',
            download_boost_body, "download speed boost")

    # Upload boost: raise the native request concurrency modestly on non-slow networks.
    # The patch is placed before Telegram allocates encryption IV buffers.
    upload_anchor = '''                maxRequestsCount = Math.max(1, (slowNetwork ? maxUploadingSlowNetworkKBytes : maxUploadingKBytes) / uploadChunkSize);'''
    upload_replacement = '''                maxRequestsCount = Math.max(1, (slowNetwork ? maxUploadingSlowNetworkKBytes : maxUploadingKBytes) / uploadChunkSize);
                if (RazFeaturePreferences.isEnabled("upload_speed_boost") && !slowNetwork) {
                    maxRequestsCount = Math.min(64, maxRequestsCount + 4);
                }'''
    replace_once(file_upload_operation, upload_anchor, upload_replacement, "upload speed boost")

    dialogs_source = dialogs_activity.read_text(encoding="utf-8")
    if "import org.telegram.messenger.RazFeaturePreferences;" not in dialogs_source:
        insert_after_once(dialogs_activity, "import org.telegram.messenger.R;",
                "\nimport org.telegram.messenger.RazFeaturePreferences;", "dialogs feature import")

    stories_source = stories_controller.read_text(encoding="utf-8")
    if "import org.telegram.messenger.RazFeaturePreferences;" not in stories_source:
        insert_after_once(stories_controller, "package org.telegram.ui.Stories;",
                "\n\nimport org.telegram.messenger.RazFeaturePreferences;", "stories feature import")

    tabs_source = main_tabs_activity.read_text(encoding="utf-8")
    if "import org.telegram.messenger.RazFeaturePreferences;" not in tabs_source:
        insert_after_once(main_tabs_activity, "import org.telegram.messenger.R;",
                "\nimport org.telegram.messenger.RazFeaturePreferences;", "main tabs preference import")
    tabs_anchor = '''    private void checkUi_tabsPosition() {
        final boolean isUpdateLayoutVisible = updateLayoutWrapper.isUpdateLayoutVisible();'''
    tabs_replacement = '''    private void checkUi_tabsPosition() {
        if (RazFeaturePreferences.isEnabled("hide_bottom_bar")) {
            if (tabsViewWrapper != null) tabsViewWrapper.setVisibility(View.GONE);
            if (fadeView != null) fadeView.setVisibility(View.GONE);
            return;
        }
        if (tabsViewWrapper != null && tabsViewWrapper.getVisibility() != View.VISIBLE) {
            tabsViewWrapper.setVisibility(View.VISIBLE);
        }
        final boolean isUpdateLayoutVisible = updateLayoutWrapper.isUpdateLayoutVisible();'''
    replace_once(main_tabs_activity, tabs_anchor, tabs_replacement, "hide bottom navigation bar")
    fade_anchor = '''    private void checkUi_fadeView() {
        if (viewPager == null || fadeView == null) {'''
    fade_replacement = '''    private void checkUi_fadeView() {
        if (RazFeaturePreferences.isEnabled("hide_bottom_bar")) {
            if (fadeView != null) fadeView.setVisibility(View.GONE);
            return;
        }
        if (viewPager == null || fadeView == null) {'''
    replace_once(main_tabs_activity, fade_anchor, fade_replacement, "hide bottom navigation fade")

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
        boolean razForcedRead = RazMarkReadAfterSend.consumeForcedRead(currentAccount, task.dialogId);
        if (RazFeaturePreferences.shouldHideReadReceipt(task.dialogId, this) && !razForcedRead) {
            return;
        }
        if (task.replyId != 0 && task.monoForumPeerId == 0) {'''
    replace_once(messages_controller, read_anchor, read_replacement, "hide read receipts")

    # Archive cached text before Telegram removes a deleted message from its local database.
    delete_plain_anchor = '''            } else if (baseUpdate instanceof TL_update.TL_updateDeleteMessages) {
                TL_update.TL_updateDeleteMessages update = (TL_update.TL_updateDeleteMessages) baseUpdate;
                if (deletedMessages == null) {'''
    delete_plain_replacement = '''            } else if (baseUpdate instanceof TL_update.TL_updateDeleteMessages) {
                TL_update.TL_updateDeleteMessages update = (TL_update.TL_updateDeleteMessages) baseUpdate;
                if (update.messages != null) {
                    boolean keptAnyDeleted = false;
                    for (int messageId : new ArrayList<>(update.messages)) {
                        MessageObject existing = dialogMessagesByIds.get(messageId);
                        if (existing != null && existing.messageOwner != null) {
                            long existingDialogId = existing.messageOwner.dialog_id != 0
                                    ? existing.messageOwner.dialog_id
                                    : MessageObject.getDialogId(existing.messageOwner);
                            if (RazFeaturePreferences.shouldKeepDeletedMessages(existingDialogId, this)) {
                                RazFeaturePreferences.markMessageDeleted(existingDialogId, messageId);
                                existing.forceUpdate = true;
                                update.messages.remove(Integer.valueOf(messageId));
                                keptAnyDeleted = true;
                            }
                        }
                    }
                    if (keptAnyDeleted) {
                        NotificationCenter.getInstance(currentAccount).postNotificationName(
                                NotificationCenter.updateInterfaces, UPDATE_MASK_ALL);
                    }
                }
                if (deletedMessages == null) {'''
    replace_once(messages_controller, delete_plain_anchor, delete_plain_replacement, "archive deleted plain messages")

    delete_channel_anchor = '''                long dialogId = -update.channel_id;
                ArrayList<Integer> arrayList = deletedMessages.get(dialogId);'''
    delete_channel_replacement = '''                long dialogId = -update.channel_id;
                if (update.messages != null
                        && RazFeaturePreferences.shouldKeepDeletedMessages(dialogId, this)) {
                    ArrayList<MessageObject> cachedMessages = dialogMessage.get(dialogId);
                    for (int messageId : new ArrayList<>(update.messages)) {
                        RazFeaturePreferences.markMessageDeleted(dialogId, messageId);
                        update.messages.remove(Integer.valueOf(messageId));
                        if (cachedMessages != null) {
                            for (MessageObject existing : cachedMessages) {
                                if (existing != null && existing.getId() == messageId) {
                                    existing.forceUpdate = true;
                                    break;
                                }
                            }
                        }
                    }
                    NotificationCenter.getInstance(currentAccount).postNotificationName(
                            NotificationCenter.updateInterfaces, UPDATE_MASK_ALL);
                }
                ArrayList<Integer> arrayList = deletedMessages.get(dialogId);'''
    replace_once(messages_controller, delete_channel_anchor, delete_channel_replacement, "archive deleted channel messages")

    # Save the previous in-memory text before an edited object replaces it.
    edit_anchor = '''                MessageObject.getDialogId(message);

                ConcurrentHashMap<Long, Integer> read_max = message.out ? dialogs_read_outbox_max : dialogs_read_inbox_max;'''
    edit_replacement = '''                MessageObject.getDialogId(message);
                if (RazFeaturePreferences.isEnabled("save_edit_history")) {
                    MessageObject previous = null;
                    if (message.peer_id.channel_id == 0) {
                        previous = dialogMessagesByIds.get(message.id);
                    } else {
                        ArrayList<MessageObject> cachedMessages = dialogMessage.get(message.dialog_id);
                        for (int cachedIndex = 0; cachedMessages != null && cachedIndex < cachedMessages.size(); cachedIndex++) {
                            MessageObject candidate = cachedMessages.get(cachedIndex);
                            if (candidate != null && candidate.getId() == message.id) {
                                previous = candidate;
                                break;
                            }
                        }
                    }
                    if (previous != null && previous.messageOwner != null
                            && !TextUtils.equals(previous.messageOwner.message, message.message)) {
                        RazMessageArchive.savePreviousEdit(previous.messageOwner);
                    }
                }

                ConcurrentHashMap<Long, Integer> read_max = message.out ? dialogs_read_outbox_max : dialogs_read_inbox_max;'''
    replace_once(messages_controller, edit_anchor, edit_replacement, "save previous message text on edit")

    # Calendar selection: apply Jalali/Hijri conversion to the month/year heading formatter.
    insert_at_method_start(locale_controller,
            r'\bformatYearMont\s*\(\s*long\s+\w+\s*,\s*boolean\s+\w+\s*\)\s*\{',
            '''        int razCalendarMode = RazFeaturePreferences.getInt("custom_calendar_mode", 0);
        if (razCalendarMode != 0) {
            return RazCalendarUtils.formatYearMonth(date, alwaysShowYear, razCalendarMode);
        }''',
            "custom calendar month headers")

    # Hide Sponsored Ads: suppress the sponsored-message controller result locally.
    insert_at_method_start(messages_controller,
            r"\bgetSponsoredMessages\s*\(\s*long\s+\w+\s*\)\s*\{",
            '        if (RazFeaturePreferences.isEnabled("hide_sponsored_ads")) return null;',
            "hide sponsored messages")

    # Hide Proxy Sponsor: remove the cached proxy-promo record and skip its refresh while enabled.
    insert_at_method_start(messages_controller,
            r"\bcheckPromoInfoInternal\s*\(\s*boolean\s+\w+\s*\)\s*\{",
            '''        if (RazFeaturePreferences.isEnabled("hide_proxy_sponsor")) {
            getGlobalMainSettings().edit()
                    .remove("proxy_dialog")
                    .remove("proxyDialogAddress")
                    .remove("nextPromoInfoCheckTime")
                    .apply();
            return;
        }''',
            "hide proxy sponsor")

    # Hide app-update prompts without altering Telegram Premium or server-side access flags.
    insert_at_method_start(shared_config,
            r"\bisAppUpdateAvailable\s*\(\s*\)\s*\{",
            '        if (RazFeaturePreferences.isEnabled("hide_update_app")) return false;',
            "hide app update prompt")

    # Hide Stories in the chat list locally; this does not delete other users' stories.
    insert_at_method_start(stories_controller,
            r"\bhasStories\s*\(\s*long\s+\w+\s*\)\s*\{",
            '        if (RazFeaturePreferences.isEnabled("hide_stories")) return false;',
            "hide stories locally")

    # Always Show Downloads: force the native visibility flag before Telegram calculates the toolbar.
    insert_at_method_start(dialogs_activity,
            r"\bcheckUi_itemDownloadsVisibility\s*\(\s*\)\s*\{",
            '''        if (RazFeaturePreferences.isEnabled("always_show_downloads")) {
            downloadsItemVisible = true;
        }''',
            "always show downloads")

    if "import org.telegram.messenger.RazFeaturePreferences;" not in message_object.read_text(encoding="utf-8"):
        insert_after_once(message_object, "package org.telegram.messenger;",
                "\n\nimport org.telegram.messenger.RazFeaturePreferences;", "voice-to-music preference import")
    music_anchor = '''    public boolean isMusic() {
        return isMusicMessage(messageOwner) && !isVideo() && !isRoundVideo();
    }'''
    music_replacement = '''    private boolean isRazVoiceToMusicEligible() {
        return RazFeaturePreferences.isEnabled("voice_to_music")
                && messageOwner != null
                && messageOwner.media != null
                && messageOwner.media.ttl_seconds != 0x7FFFFFFF
                && isVoiceMessage(messageOwner);
    }

    public boolean isMusic() {
        return (isMusicMessage(messageOwner) || isRazVoiceToMusicEligible())
                && !isVideo() && !isRoundVideo();
    }'''
    replace_once(message_object, music_anchor, music_replacement, "voice notes as Music")
    voice_anchor = '''    public boolean isVoice() {
        return isVoiceMessage(messageOwner);
    }'''
    voice_replacement = '''    public boolean isVoice() {
        return isVoiceMessage(messageOwner) && !isRazVoiceToMusicEligible();
    }'''
    replace_once(message_object, voice_anchor, voice_replacement, "voice note classification")

    # Always show Telegram's native Proxy item in the overflow menu.
    proxy_anchor = '''            final boolean proxyVisible = proxyEnabled && !TextUtils.isEmpty(proxyAddress)
                    || getMessagesController().blockedCountry && !SharedConfig.proxyList.isEmpty();'''
    proxy_replacement = '''            final boolean proxyVisible = RazFeaturePreferences.isEnabled("always_show_proxy")
                    || proxyEnabled && !TextUtils.isEmpty(proxyAddress)
                    || getMessagesController().blockedCountry && !SharedConfig.proxyList.isEmpty();'''
    replace_once(dialogs_activity, proxy_anchor, proxy_replacement, "always show Proxy menu item")

    # Mark Read After Send: only run after Telegram returns a successful response.
    if "import org.telegram.messenger.RazMarkReadAfterSend;" not in connections_manager.read_text(encoding="utf-8"):
        insert_after_once(connections_manager, "import org.telegram.messenger.MessagesController;",
                "\nimport org.telegram.messenger.RazMarkReadAfterSend;", "mark-read feature import")
    response_anchor = '''                        if (finalResponse != null) {
                            finalResponse.freeResources();
                        }'''
    response_replacement = '''                        if (finalResponse != null && finalError == null) {
                            RazMarkReadAfterSend.onSuccessfulRequest(currentAccount, object);
                        }
                        if (finalResponse != null) {
                            finalResponse.freeResources();
                        }'''
    replace_once(connections_manager, response_anchor, response_replacement,
            "mark chat read after successful message/reaction response")

    # Hide Online: route the app's active-status transition through its existing offline branch.
    online_anchor = '''            if (!ignoreSetOnline && getConnectionsManager().getPauseTime() == 0 && ApplicationLoader.isScreenOn && !ApplicationLoader.mainInterfacePausedStageQueue) {'''
    online_replacement = '''            if (!RazFeaturePreferences.isEnabled("hide_online") && !ignoreSetOnline && getConnectionsManager().getPauseTime() == 0 && ApplicationLoader.isScreenOn && !ApplicationLoader.mainInterfacePausedStageQueue) {'''
    replace_once(messages_controller, online_anchor, online_replacement, "hide online status")


    # Also suppress the increment-views RPC used by the story viewer itself.
    increment_anchor = '''            TL_stories.TL_stories_incrementStoryViews req = new TL_stories.TL_stories_incrementStoryViews();
            req.peer = MessagesController.getInstance(currentAccount).getInputPeer(dialogId);
            req.id.add(storyId);
            ConnectionsManager.getInstance(currentAccount).sendRequest(req, (response, error) -> {});'''
    increment_replacement = '''            TL_stories.TL_stories_incrementStoryViews req = new TL_stories.TL_stories_incrementStoryViews();
            req.peer = MessagesController.getInstance(currentAccount).getInputPeer(dialogId);
            req.id.add(storyId);
            if (!RazFeaturePreferences.isEnabled("hide_story_views")) {
                ConnectionsManager.getInstance(currentAccount).sendRequest(req, (response, error) -> {});
            }'''
    replace_once(stories_controller, increment_anchor, increment_replacement, "hide story increment views")

    # Show seconds using Telegram's own locale- and 12/24-hour-aware formatter.
    formatter_anchor = '''    public FastDateFormat getFormatterDay() {
        if (formatterDay == null) {'''
    formatter_replacement = '''    public FastDateFormat getFormatterDay() {
        if (RazFeaturePreferences.isEnabled("show_time_seconds")) {
            return getFormatterDayWithSeconds();
        }
        if (formatterDay == null) {'''
    replace_once(locale_controller, formatter_anchor, formatter_replacement, "show timestamp seconds")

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

    # Hide Phone: mask the profile value and block the local phone-row action.
    profile_import_anchor = "import org.telegram.messenger.R;"
    insert_after_once(profile_activity, profile_import_anchor,
            "\nimport org.telegram.messenger.RazFeaturePreferences;", "profile feature import")
    phone_click_anchor = '''        } else if (position == phoneRow || position == numberRow) {
            if (editRow(view, position)) return true;'''
    phone_click_replacement = '''        } else if (position == phoneRow || position == numberRow) {
            if (RazFeaturePreferences.isEnabled("hide_phone")) return true;
            if (editRow(view, position)) return true;'''
    replace_once(profile_activity, phone_click_anchor, phone_click_replacement, "hide phone click")

    phone_vcard_anchor = '''                        if (user != null && !TextUtils.isEmpty(vcardPhone)) {'''
    phone_vcard_replacement = '''                        if (!RazFeaturePreferences.isEnabled("hide_phone") && user != null && !TextUtils.isEmpty(vcardPhone)) {'''
    replace_once(profile_activity, phone_vcard_anchor, phone_vcard_replacement, "hide vCard phone")
    phone_value_anchor = '''                        } else if (user != null && !TextUtils.isEmpty(user.phone)) {'''
    phone_value_replacement = '''                        } else if (!RazFeaturePreferences.isEnabled("hide_phone") && user != null && !TextUtils.isEmpty(user.phone)) {'''
    replace_once(profile_activity, phone_value_anchor, phone_value_replacement, "hide account phone")

    # Hide pinned-message banner without changing pinned-message state on the server.
    pinned_anchor = '''    private void updatePinnedMessageView(boolean animated, int animateToNext) {
        if (currentEncryptedChat != null || chatMode != 0) {
            return;
        }'''
    pinned_replacement = '''    private void updatePinnedMessageView(boolean animated, int animateToNext) {
        if (currentEncryptedChat != null || chatMode != 0) {
            return;
        }
        if (RazFeaturePreferences.isEnabled("hide_pinned_messages")) {
            hidePinnedMessageView(animated);
            return;
        }'''
    replace_once(chat_activity, pinned_anchor, pinned_replacement, "hide pinned-message banner")

    # Disable the swipe-back gesture only in channels/groups, leaving private chats unaffected.
    channel_swipe_anchor = '''    public boolean isSwipeBackEnabled(MotionEvent event) {
        if (chatMode == MODE_QUICK_REPLIES && (messages.isEmpty() || threadMessageId == 0)) {'''
    channel_swipe_replacement = '''    public boolean isSwipeBackEnabled(MotionEvent event) {
        if (RazFeaturePreferences.isEnabled("disable_channel_swipe")
                && currentChat != null
                && (currentChat.broadcast || currentChat.megagroup)) {
            return false;
        }
        if (chatMode == MODE_QUICK_REPLIES && (messages.isEmpty() || threadMessageId == 0)) {'''
    replace_once(chat_activity, channel_swipe_anchor, channel_swipe_replacement, "disable channel swipe-back")

    # Hide the profile-screen swipe-back gesture while retaining normal back-button behavior.
    profile_swipe_anchor = '''    public boolean isSwipeBackEnabled(MotionEvent event) {
        if (avatarsViewPager != null && avatarsViewPager.getVisibility() == View.VISIBLE && avatarsViewPager.getRealCount() > 1) {'''
    profile_swipe_replacement = '''    public boolean isSwipeBackEnabled(MotionEvent event) {
        if (RazFeaturePreferences.isEnabled("disable_profile_swipe")) {
            return false;
        }
        if (avatarsViewPager != null && avatarsViewPager.getVisibility() == View.VISIBLE && avatarsViewPager.getRealCount() > 1) {'''
    replace_once(profile_activity, profile_swipe_anchor, profile_swipe_replacement, "disable profile swipe-back")
    profile_row_field_anchor = '''    private int infoStartRow, infoEndRow;
    private int infoSectionRow;'''
    insert_after_once(profile_activity, profile_row_field_anchor,
            "\n    private int razIdDcRow;", "profile ID/DC row field")
    replace_once(profile_activity, '''        infoStartRow = -1;
        infoEndRow = -1;''',
            '''        infoStartRow = -1;
        infoEndRow = -1;
        razIdDcRow = -1;''', "reset profile ID/DC row")

    profile_user_row_anchor = '''                if (isBot && user != null && user.bot_has_main_app) {
                    botAppRow = rowCount++;
                }
                infoEndRow = rowCount - 1;
                infoSectionRow = rowCount++;'''
    profile_user_row_replacement = '''                if (isBot && user != null && user.bot_has_main_app) {
                    botAppRow = rowCount++;
                }
                if (RazFeaturePreferences.isEnabled("show_profile_id_dc") && (userId != 0 || chatId != 0)) {
                    razIdDcRow = rowCount++;
                }
                infoEndRow = rowCount - 1;
                infoSectionRow = rowCount++;'''
    replace_once(profile_activity, profile_user_row_anchor, profile_user_row_replacement, "add user ID/DC row")

    profile_chat_row_anchor = '''            if (rowCount > 0) {
                infoSectionRow = rowCount++;
            }

            if (currentChat != null && currentChat.linked_community_id != 0) {'''
    profile_chat_row_replacement = '''            if (rowCount > 0) {
                if (RazFeaturePreferences.isEnabled("show_profile_id_dc") && (userId != 0 || chatId != 0)) {
                    razIdDcRow = rowCount++;
                }
                infoSectionRow = rowCount++;
            }

            if (currentChat != null && currentChat.linked_community_id != 0) {'''
    replace_once(profile_activity, profile_chat_row_anchor, profile_chat_row_replacement, "add chat ID/DC row")

    replace_once(profile_activity,
            "position == phoneRow || position == locationRow || position == numberRow || position == birthdayRow",
            "position == phoneRow || position == locationRow || position == numberRow || position == birthdayRow || position == razIdDcRow",
            "profile ID/DC row view type")
    replace_once(profile_activity,
            '''                    } else if (position == phoneRow) {
                        String text;''',
            '''                    } else if (position == razIdDcRow) {
                        long razProfileId = userId != 0 ? userId : Math.abs(chatId);
                        int activeDc = org.telegram.tgnet.ConnectionsManager
                                .getInstance(currentAccount).getCurrentDatacenterId();
                        detailCell.setTextAndValue(
                                "ID: " + razProfileId,
                                "Active DC: " + activeDc,
                                false
                        );
                    } else if (position == phoneRow) {
                        String text;''',
            "bind profile ID and active DC")

    # Hide only the new-chat FAB; leave the story-posting control and normal navigation intact.
    fab_anchor = '''    private void updateFloatingButtonVisibility(boolean animated) {
        final boolean isVisible = !(onlySelect && initialDialogsType != 10 || folderId != 0 || communityId != 0 || inPreviewMode || (searching && !onlySelect) || floatingButtonHidden);

        if (floatingButton3 != null) {
            floatingButton3.setButtonVisible(isVisible, animated);'''
    fab_replacement = '''    private void updateFloatingButtonVisibility(boolean animated) {
        final boolean isVisible = !(onlySelect && initialDialogsType != 10 || folderId != 0 || communityId != 0 || inPreviewMode || (searching && !onlySelect) || floatingButtonHidden);

        if (floatingButton3 != null) {
            floatingButton3.setButtonVisible(isVisible && !RazFeaturePreferences.isEnabled("hide_new_chat_button"), animated);'''
    replace_once(dialogs_activity, fab_anchor, fab_replacement, "hide new-chat button")

    # Display exact integers instead of abbreviated K/M counters when requested.
    rounding_anchor = '''    public static String formatShortNumber(int number, int[] rounded) {
        StringBuilder K = new StringBuilder();'''
    rounding_replacement = '''    public static String formatShortNumber(int number, int[] rounded) {
        if (RazFeaturePreferences.isEnabled("disable_number_rounding")) {
            if (rounded != null) {
                rounded[0] = number;
            }
            return Integer.toString(number);
        }
        StringBuilder K = new StringBuilder();'''
    replace_once(locale_controller, rounding_anchor, rounding_replacement, "disable number rounding")

    # Show Message ID: add a native context-menu action that copies the selected message ID.
    chat_import_anchor = "import org.telegram.messenger.R;"
    chat_source = chat_activity.read_text(encoding="utf-8")
    if "import org.telegram.messenger.RazFeaturePreferences;" not in chat_source:
        insert_after_once(chat_activity, chat_import_anchor,
                "\nimport org.telegram.messenger.RazFeaturePreferences;", "chat feature import")
    if "import org.telegram.messenger.RazDeletedMessageTools;" not in chat_source:
        insert_after_once(chat_activity, "import org.telegram.messenger.RazFeaturePreferences;",
                "\nimport org.telegram.messenger.RazDeletedMessageTools;", "local delete manager import")

    option_anchor = "    public final static int OPTION_SEND_MONEY = 117;"
    option_addition = "\n    public final static int OPTION_COPY_MESSAGE_ID = 118;\n    public final static int OPTION_DELETE_RETAINED_MESSAGE = 119;"
    insert_after_once(chat_activity, option_anchor, option_addition, "copy message ID option constant")

    menu_anchor = '''        final boolean isEphemeralFromBot = isEphemeral && !message.isOut();'''
    menu_addition = '''
        if (RazFeaturePreferences.isEnabled("show_message_id") && message != null && message.getId() > 0) {
            items.add("Copy Message ID");
            options.add(OPTION_COPY_MESSAGE_ID);
            icons.add(R.drawable.msg_copy);
        }
        if (message != null && message.messageOwner != null
                && RazFeaturePreferences.isMessageDeleted(message.getDialogId(), message.getId())) {
            items.add("Delete locally from this device");
            options.add(OPTION_DELETE_RETAINED_MESSAGE);
            icons.add(R.drawable.msg_delete);
        }'''
    insert_after_once(chat_activity, menu_anchor, menu_addition, "copy message ID menu item")

    option_handler_anchor = '''            case OPTION_RETRY: {'''
    option_handler = '''            case OPTION_COPY_MESSAGE_ID: {
                AndroidUtilities.addToClipboard(String.valueOf(selectedObject.getId()));
                break;
            }
            case OPTION_DELETE_RETAINED_MESSAGE: {
                if (selectedObject != null && selectedObject.messageOwner != null) {
                    long dialogId = selectedObject.getDialogId();
                    long channelId = currentChat != null && ChatObject.isChannel(currentChat)
                            ? currentChat.id : 0;
                    RazDeletedMessageTools.deleteLocalMessage(
                            currentAccount, dialogId, channelId, selectedObject.getId(), 0);
                }
                break;
            }
            case OPTION_RETRY: {'''
    replace_once(chat_activity, option_handler_anchor, option_handler, "copy message ID handler")
    # Show Message ID beside the native message timestamp as well as in the context menu.
    cell_source = chat_message_cell.read_text(encoding="utf-8")
    if "import org.telegram.messenger.RazFeaturePreferences;" not in cell_source:
        insert_after_once(chat_message_cell, "import org.telegram.messenger.R;",
                "\nimport org.telegram.messenger.RazFeaturePreferences;", "message-cell feature import")
    if "import android.text.SpannableString;" not in cell_source:
        insert_after_once(chat_message_cell, "package org.telegram.ui.Cells;",
                "\n\nimport android.text.SpannableString;", "inline deleted marker import")
    time_anchor = '''        } else {
            currentTimeString = timeString;
        }
        if (currentMessageObject.isStakedDice()) {'''
    time_replacement = '''        } else {
            currentTimeString = timeString;
        }
        if (RazFeaturePreferences.isEnabled("show_message_id")
                && messageObject.getId() > 0
                && !messageObject.notime
                && !messageObject.isSponsored()) {
            currentTimeString = TextUtils.concat("ID ", String.valueOf(messageObject.getId()), " ", currentTimeString);
        }
        if (RazFeaturePreferences.isMessageDeleted(
                MessageObject.getDialogId(messageObject.messageOwner), messageObject.getId())) {
            SpannableString deletedLabel = new SpannableString("Deleted");
            deletedLabel.setSpan(new android.text.style.ForegroundColorSpan(0xFFD32F2F),
                    0, deletedLabel.length(), android.text.Spanned.SPAN_EXCLUSIVE_EXCLUSIVE);
            currentTimeString = TextUtils.concat(currentTimeString, " · ", deletedLabel);
        }
        if (currentMessageObject.isStakedDice()) {'''
    replace_once(chat_message_cell, time_anchor, time_replacement, "message ID timestamp")


    # Scope is the same signed-in RAZ process; preferences are stored locally in the main app.
    checks = {
        settings: ("RAZ Features", "RazFeaturesDialog.show(getContext());"),
        features_dialog: ("RazMessageArchive.show(context)", "show_deleted_messages", "save_edit_history", "Clear all retained deleted messages", "RazDeletedMessageTools.clearAll(", "SharedConfig.chatBlurEnabled()", "SharedConfig.toggleChatBlur()"),
        messages_controller: (
            'RazFeaturePreferences.isEnabled("hide_typing")',
            "RazFeaturePreferences.shouldHideReadReceipt(task.dialogId, this)",
            "RazMarkReadAfterSend.consumeForcedRead(currentAccount, task.dialogId)",
            'RazFeaturePreferences.markMessageDeleted(existingDialogId, messageId)',
            'RazFeaturePreferences.shouldKeepDeletedMessages(existingDialogId, this)',
            'RazMessageArchive.savePreviousEdit(previous.messageOwner)',
        ),
        stories_controller: ('RazFeaturePreferences.isEnabled("hide_story_views")', 'TL_stories_incrementStoryViews'),
        locale_controller: ('RazFeaturePreferences.isEnabled("show_time_seconds")', 'RazFeaturePreferences.isEnabled("disable_number_rounding")'),
        profile_activity: ('RazFeaturePreferences.isEnabled("hide_phone")', 'RazFeaturePreferences.isEnabled("disable_profile_swipe")', 'razIdDcRow', '"Active DC: "'),
        main_tabs_activity: ('RazFeaturePreferences.isEnabled("hide_bottom_bar")', 'tabsViewWrapper.setVisibility(View.GONE)'),
        message_object: ('isRazVoiceToMusicEligible()', 'RazFeaturePreferences.isEnabled("voice_to_music")'),
        dialogs_activity: ('RazFeaturePreferences.isEnabled("hide_new_chat_button")', 'RazFeaturePreferences.isEnabled("always_show_proxy")'),
        chat_activity: (
            'OPTION_COPY_MESSAGE_ID',
            'OPTION_DELETE_RETAINED_MESSAGE',
            'RazDeletedMessageTools.deleteLocalMessage(',
            'RazFeaturePreferences.isEnabled("show_message_id")',
            'RazFeaturePreferences.isEnabled("hide_pinned_messages")',
            'RazFeaturePreferences.isEnabled("disable_channel_swipe")',
        ),
        chat_message_cell: ('RazFeaturePreferences.isEnabled("show_message_id")', 'TextUtils.concat("ID "', 'RazFeaturePreferences.isMessageDeleted(', '"Deleted"'),
        messenger / "RazMessageArchive.java": ('CREATE TABLE IF NOT EXISTS " + DELETED_TABLE', 'INSERT OR IGNORE INTO " + DELETED_TABLE', 'public static boolean isDeleted(', 'new LruCache<>(4096)'),
        messenger / "RazFeaturePreferences.java": ('shouldKeepDeletedMessages(', 'show_deleted_private', 'show_deleted_groups', 'show_deleted_channels'),
        messenger / "RazCalendarUtils.java": ('HijrahDate.from(', 'gregorianToJalali(', 'formatYearMonth('),
        messenger / "RazDeletedMessageTools.java": ('storage.markMessagesAsDeleted(', 'storage.updateDialogsWithDeletedMessages(', 'getDeletedBatch(', 'removeDeleted('),
        messenger / "RazMarkReadAfterSend.java": ('mark_read_after_send', 'markDialogAsRead(', 'markReactionsAsRead(', 'instanceof TLRPC.TL_messages_sendMessage', 'instanceof TLRPC.TL_messages_sendReaction', 'ensurePeerLoaded(', 'MessagesStorage.getInstance(account)', 'storage.getUserSync(dialogId)', 'storage.getChatSync(-dialogId)', 'reactionMessageId > maxReadId', 'markDialogRead(controller, account, dialogId, maxReadId', 'RAZ auto-read: successful', 'consumeForcedRead('),
        connections_manager: ('RazMarkReadAfterSend.onSuccessfulRequest(currentAccount, object)', 'finalError == null'),
        file_load_operation: ('RazFeaturePreferences.getDownloadSpeedMode()', 'maxDownloadRequestsBig = razDownloadMode == 2 ? 12 : 8'),
        file_upload_operation: ('RazFeaturePreferences.isEnabled("upload_speed_boost")', 'maxRequestsCount = Math.min(64, maxRequestsCount + 4)'),
        shared_config: ('RazFeaturePreferences.isEnabled("hide_update_app")',),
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
    print("  - Hide Online status")
    print("  - Hide Phone in profiles")
    print("  - Copy and display Message ID")
    print("  - Show seconds in message timestamps")
    print("  - Keep deleted messages inline and mark them Deleted")
    print("  - Per-type deleted-message filters (private / groups / channels)")
    print("  - Store deleted-message IDs in SQLite without an artificial row cap")
    print("  - Migrate existing deleted-message IDs from SharedPreferences")
    print("  - Unlimited edit-history retention")
    print("  - Download speed modes (Off / Fast / Ultra)")
    print("  - Bounded upload speed boost")
    print("  - Hide sponsored messages and proxy sponsor")
    print("  - Hide in-app update prompts")
    print("  - Hide Stories locally")
    print("  - Always show Downloads icon")
    print("  - Hide bottom navigation bar")
    print("  - Show profile ID and active datacenter")
    print("  - Always show Proxy in overflow menu")
    print("  - Show ordinary voice messages as Music")
    print("  - Native Telegram glass blur toggle")
    print("  - Mark previous messages as read after sending")
    print("  - Jalali / Hijri / Gregorian calendar mode for month headings")
    print("  - Remove one retained deleted message locally")
    print("  - Clear all retained deleted messages locally")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, RuntimeError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        raise SystemExit(1)
