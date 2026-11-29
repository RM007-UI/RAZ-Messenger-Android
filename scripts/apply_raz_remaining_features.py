#!/usr/bin/env python3
"""Additional native RAZ fixes/features applied to the pinned Telegram source."""
from __future__ import annotations

import re
import sys
from pathlib import Path


def replace_once(path: Path, old: str, new: str, label: str) -> None:
    source = path.read_text(encoding="utf-8")
    if old in source:
        source = source.replace(old, new, 1)
    elif new not in source:
        raise RuntimeError(f"Could not locate anchor for {label}: {path}")
    path.write_text(source, encoding="utf-8")


def insert_after_once(path: Path, anchor: str, addition: str, label: str) -> None:
    source = path.read_text(encoding="utf-8")
    if addition.strip() in source:
        return
    if source.count(anchor) != 1:
        raise RuntimeError(f"Expected one anchor for {label}; found {source.count(anchor)} in {path}")
    path.write_text(source.replace(anchor, anchor + addition, 1), encoding="utf-8")


def insert_at_method_start(path: Path, signature: str, body: str, label: str) -> None:
    source = path.read_text(encoding="utf-8")
    if body.strip() in source:
        return
    matches = list(re.finditer(signature, source, re.MULTILINE))
    if len(matches) != 1:
        raise RuntimeError(f"Expected exactly one method for {label}; found {len(matches)}")
    match = matches[0]
    path.write_text(source[:match.end()] + "\n" + body + "\n" + source[match.end():], encoding="utf-8")


TRANSLATOR_SOURCE = r'''package org.telegram.messenger;

import android.app.ProgressDialog;
import android.content.Context;
import android.content.SharedPreferences;
import android.text.TextUtils;
import android.app.AlertDialog;
import android.widget.Toast;

import com.google.mlkit.nl.languageid.LanguageIdentification;
import com.google.mlkit.nl.languageid.LanguageIdentifier;
import com.google.mlkit.common.model.DownloadConditions;
import com.google.mlkit.nl.translate.TranslateLanguage;
import com.google.mlkit.nl.translate.Translation;
import com.google.mlkit.nl.translate.Translator;
import com.google.mlkit.nl.translate.TranslatorOptions;

import java.util.ArrayList;
import java.util.Collections;
import java.util.HashSet;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;
import java.util.WeakHashMap;

public final class RazLocalTranslator {
    private static final int MAX_MESSAGES = 35;
    private static final String PREFS = "raz_local_translation";
    private static final Map<MessageObject, CharSequence> ORIGINAL_TEXTS =
            Collections.synchronizedMap(new WeakHashMap<>());
    private static final Set<Long> TRANSLATED_DIALOGS =
            Collections.synchronizedSet(new HashSet<>());

    private RazLocalTranslator() {}

    public static boolean isDialogTranslated(long dialogId) {
        return TRANSLATED_DIALOGS.contains(dialogId);
    }

    private static String resolveTargetLanguage(Context context, String fallback) {
        if (context == null) return fallback;
        SharedPreferences preferences = context.getSharedPreferences(PREFS, Context.MODE_PRIVATE);
        String selected = preferences.getString("target_language", fallback);
        return TextUtils.isEmpty(selected) ? Locale.getDefault().getLanguage() : selected;
    }

    public static void showLanguagePicker(Context context) {
        if (context == null) return;
        List<String> languages = TranslateLanguage.getAllLanguages();
        Locale appLocale = LocaleController.getInstance().getCurrentLocale();
        if (appLocale == null) appLocale = Locale.getDefault();
        SharedPreferences preferences = context.getSharedPreferences(PREFS, Context.MODE_PRIVATE);
        String selected = preferences.getString("target_language", appLocale.getLanguage());
        String[] labels = new String[languages.size()];
        int selectedIndex = -1;
        for (int i = 0; i < languages.size(); i++) {
            String code = languages.get(i);
            String display = new Locale(code).getDisplayName(appLocale);
            labels[i] = (TextUtils.isEmpty(display) ? code : display) + " (" + code + ")";
            if (code.equals(selected)) selectedIndex = i;
        }
        new AlertDialog.Builder(context)
                .setTitle("Translate with Google · Target language")
                .setSingleChoiceItems(labels, selectedIndex, (dialog, which) -> {
                    if (which >= 0 && which < languages.size()) {
                        String code = languages.get(which);
                        preferences.edit().putString("target_language", code).apply();
                        Toast.makeText(context, "Translation language: " + labels[which],
                                Toast.LENGTH_SHORT).show();
                    }
                    dialog.dismiss();
                })
                .setNegativeButton("Cancel", null)
                .show();
    }

    public static void translateMessage(Context context, MessageObject message, String targetLanguage) {
        ArrayList<MessageObject> selected = new ArrayList<>();
        if (message != null) selected.add(message);
        translateConversation(context, selected, targetLanguage);
    }

    public static void translateConversation(Context context, List<MessageObject> source, String targetLanguage) {
        if (context == null || source == null || source.isEmpty()) return;
        String target = TranslateLanguage.fromLanguageTag(resolveTargetLanguage(context, targetLanguage));
        if (target == null) {
            new AlertDialog.Builder(context)
                    .setTitle("RAZ Local Translation")
                    .setMessage("The selected language is not supported by the on-device translation model.")
                    .setPositiveButton("OK", null)
                    .show();
            return;
        }

        ArrayList<Entry> entries = new ArrayList<>();
        for (int i = source.size() - 1; i >= 0 && entries.size() < MAX_MESSAGES; i--) {
            MessageObject message = source.get(i);
            if (message == null || message.messageOwner == null || message.isOut()
                    || message.isEphemeral() || message.isSponsored()) continue;
            String value = message.messageOwner.message;
            if (TextUtils.isEmpty(value) && message.caption != null) value = message.caption.toString();
            if (TextUtils.isEmpty(value)) continue;
            entries.add(new Entry(message.getId(), value));
        }
        if (entries.isEmpty()) {
            new AlertDialog.Builder(context)
                    .setTitle("RAZ Local Translation")
                    .setMessage("There are no incoming text messages available to translate in the loaded chat history.")
                    .setPositiveButton("OK", null)
                    .show();
            return;
        }

        ProgressDialog progress = new ProgressDialog(context);
        progress.setMessage("Translating on this device…");
        progress.setIndeterminate(true);
        progress.setCancelable(true);
        progress.show();

        ArrayList<String> translated = new ArrayList<>();
        translateNext(context, entries, 0, target, translated, progress);
    }

    private static void translateNext(Context context, ArrayList<Entry> entries, int index,
                                      String target, ArrayList<String> translated,
                                      ProgressDialog progress) {
        if (index >= entries.size()) {
            if (progress.isShowing()) progress.dismiss();
            StringBuilder output = new StringBuilder();
            for (int i = 0; i < entries.size(); i++) {
                Entry entry = entries.get(i);
                output.append("Message #").append(entry.id).append('\n')
                        .append(entry.source).append('\n')
                        .append("→ ").append(translated.get(i)).append("\n\n");
            }
            output.append("\nPowered by Google Translate\n\n")
                    .append("THIS SERVICE MAY CONTAIN TRANSLATIONS POWERED BY GOOGLE. GOOGLE DISCLAIMS ALL WARRANTIES RELATED TO THE TRANSLATIONS, EXPRESS OR IMPLIED, INCLUDING ANY WARRANTIES OF ACCURACY, RELIABILITY, AND ANY IMPLIED WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT.");
            new AlertDialog.Builder(context)
                    .setTitle("Google Translate · On-device")
                    .setMessage(output.toString().trim())
                    .setPositiveButton("Close", null)
                    .show();
            return;
        }
        if (!progress.isShowing()) return;

        Entry entry = entries.get(index);
        LanguageIdentifier identifier = LanguageIdentification.getClient();
        identifier.identifyLanguage(entry.source)
                .addOnSuccessListener(sourceTag -> {
                    identifier.close();
                    String sourceLanguage = TranslateLanguage.fromLanguageTag(sourceTag);
                    if (sourceLanguage == null || "und".equals(sourceTag)) {
                        translated.add("[Language not detected]");
                        translateNext(context, entries, index + 1, target, translated, progress);
                        return;
                    }
                    if (sourceLanguage.equals(target)) {
                        translated.add("[Already in the selected language]\n" + entry.source);
                        translateNext(context, entries, index + 1, target, translated, progress);
                        return;
                    }
                    TranslatorOptions options = new TranslatorOptions.Builder()
                            .setSourceLanguage(sourceLanguage)
                            .setTargetLanguage(target)
                            .build();
                    Translator translator = Translation.getClient(options);
                    translator.downloadModelIfNeeded(new DownloadConditions.Builder().build())
                            .addOnSuccessListener(unused -> translator.translate(entry.source)
                                    .addOnSuccessListener(result -> {
                                        translator.close();
                                        translated.add(result);
                                        translateNext(context, entries, index + 1, target, translated, progress);
                                    })
                                    .addOnFailureListener(error -> {
                                        translator.close();
                                        translated.add("[Translation failed: " + safeMessage(error) + "]");
                                        translateNext(context, entries, index + 1, target, translated, progress);
                                    }))
                            .addOnFailureListener(error -> {
                                translator.close();
                                translated.add("[Model download failed: " + safeMessage(error) + "]");
                                translateNext(context, entries, index + 1, target, translated, progress);
                            });
                })
                .addOnFailureListener(error -> {
                    identifier.close();
                    translated.add("[Language detection failed: " + safeMessage(error) + "]");
                    translateNext(context, entries, index + 1, target, translated, progress);
                });
    }

    public static void toggleConversationInline(Context context, List<MessageObject> source,
                                                long dialogId, String targetLanguage, Runnable onChanged) {
        if (context == null || source == null || source.isEmpty() || dialogId == 0) return;

        if (TRANSLATED_DIALOGS.contains(dialogId)) {
            restoreOriginals(source);
            TRANSLATED_DIALOGS.remove(dialogId);
            if (onChanged != null) AndroidUtilities.runOnUIThread(onChanged);
            Toast.makeText(context, "Original messages restored", Toast.LENGTH_SHORT).show();
            return;
        }

        String target = TranslateLanguage.fromLanguageTag(resolveTargetLanguage(context, targetLanguage));
        if (target == null) {
            Toast.makeText(context, "Selected translation language is not supported", Toast.LENGTH_LONG).show();
            return;
        }

        ArrayList<Entry> entries = new ArrayList<>();
        for (int i = source.size() - 1; i >= 0 && entries.size() < MAX_MESSAGES; i--) {
            MessageObject message = source.get(i);
            if (message == null || message.messageOwner == null || message.isOut()
                    || message.isEphemeral() || message.isSponsored()
                    || message.type != MessageObject.TYPE_TEXT
                    || TextUtils.isEmpty(message.messageOwner.message)) {
                continue;
            }
            entries.add(new Entry(message, message.messageOwner.message));
        }
        if (entries.isEmpty()) {
            Toast.makeText(context, "No incoming text messages in the loaded history", Toast.LENGTH_LONG).show();
            return;
        }

        SharedPreferences preferences = context.getSharedPreferences(PREFS, Context.MODE_PRIVATE);
        if (!preferences.getBoolean("disclaimer_shown", false)) {
            String disclaimer = "Powered by Google Translate. This service may contain translations powered by Google. Google disclaims all warranties related to the translations, express or implied, including any warranties of accuracy, reliability, and any implied warranties of merchantability, fitness for a particular purpose and noninfringement.";
            new AlertDialog.Builder(context)
                    .setTitle("Google Translate")
                    .setMessage(disclaimer + "\n\nContinue with on-device translation?")
                    .setPositiveButton("Continue", (d, w) -> {
                        preferences.edit().putBoolean("disclaimer_shown", true).apply();
                        startInlineTranslation(context, entries, target, dialogId, onChanged);
                    })
                    .setNegativeButton("Cancel", null)
                    .show();
            return;
        }
        startInlineTranslation(context, entries, target, dialogId, onChanged);
    }

    private static void startInlineTranslation(Context context, ArrayList<Entry> entries,
                                               String target, long dialogId, Runnable onChanged) {
        ProgressDialog progress = new ProgressDialog(context);
        progress.setMessage("Translating messages on this device…");
        progress.setIndeterminate(true);
        progress.setCancelable(true);
        final boolean[] cancelled = {false};
        progress.setOnCancelListener(dialog -> {
            cancelled[0] = true;
            restoreEntries(entries);
            TRANSLATED_DIALOGS.remove(dialogId);
            if (onChanged != null) AndroidUtilities.runOnUIThread(onChanged);
        });
        progress.show();
        translateNextInline(context, entries, 0, target, progress, dialogId, onChanged, cancelled);
    }

    private static void restoreEntries(List<Entry> entries) {
        for (Entry entry : entries) {
            if (entry.message == null) continue;
            CharSequence original = ORIGINAL_TEXTS.remove(entry.message);
            if (original != null) {
                entry.message.applyNewText(original);
                entry.message.forceUpdate = true;
            }
        }
    }

    private static void restoreOriginals(List<MessageObject> source) {
        for (MessageObject message : source) {
            if (message == null) continue;
            CharSequence original = ORIGINAL_TEXTS.remove(message);
            if (original != null) {
                message.applyNewText(original);
                message.forceUpdate = true;
            }
        }
    }

    private static void translateNextInline(Context context, ArrayList<Entry> entries, int index,
                                            String target, ProgressDialog progress, long dialogId,
                                            Runnable onChanged, boolean[] cancelled) {
        if (cancelled[0] || !progress.isShowing()) return;
        if (index >= entries.size()) {
            TRANSLATED_DIALOGS.add(dialogId);
            progress.dismiss();
            if (onChanged != null) AndroidUtilities.runOnUIThread(onChanged);
            Toast.makeText(context, "Translated messages with Google on this device", Toast.LENGTH_SHORT).show();
            return;
        }

        Entry entry = entries.get(index);
        LanguageIdentifier identifier = LanguageIdentification.getClient();
        identifier.identifyLanguage(entry.source)
                .addOnSuccessListener(sourceTag -> {
                    identifier.close();
                    if (cancelled[0] || !progress.isShowing()) return;
                    String sourceLanguage = TranslateLanguage.fromLanguageTag(sourceTag);
                    if (sourceLanguage == null || "und".equals(sourceTag) || sourceLanguage.equals(target)) {
                        translateNextInline(context, entries, index + 1, target, progress,
                                dialogId, onChanged, cancelled);
                        return;
                    }
                    TranslatorOptions options = new TranslatorOptions.Builder()
                            .setSourceLanguage(sourceLanguage)
                            .setTargetLanguage(target)
                            .build();
                    Translator translator = Translation.getClient(options);
                    translator.downloadModelIfNeeded(new DownloadConditions.Builder().build())
                            .addOnSuccessListener(unused -> translator.translate(entry.source)
                                    .addOnSuccessListener(result -> {
                                        translator.close();
                                        if (cancelled[0] || !progress.isShowing()) return;
                                        AndroidUtilities.runOnUIThread(() -> {
                                            if (cancelled[0] || !progress.isShowing()) return;
                                            ORIGINAL_TEXTS.put(entry.message,
                                                    entry.message.messageText != null
                                                            ? entry.message.messageText : entry.source);
                                            entry.message.applyNewText(result);
                                            entry.message.forceUpdate = true;
                                            if (onChanged != null) onChanged.run();
                                            translateNextInline(context, entries, index + 1, target, progress,
                                                    dialogId, onChanged, cancelled);
                                        });
                                    })
                                    .addOnFailureListener(error -> {
                                        translator.close();
                                        translateNextInline(context, entries, index + 1, target, progress,
                                                dialogId, onChanged, cancelled);
                                    }))
                            .addOnFailureListener(error -> {
                                translator.close();
                                translateNextInline(context, entries, index + 1, target, progress,
                                        dialogId, onChanged, cancelled);
                            });
                })
                .addOnFailureListener(error -> {
                    identifier.close();
                    translateNextInline(context, entries, index + 1, target, progress,
                            dialogId, onChanged, cancelled);
                });
    }

    private static String safeMessage(Exception error) {
        return error == null || TextUtils.isEmpty(error.getLocalizedMessage())
                ? "unknown error" : error.getLocalizedMessage();
    }

    private static final class Entry {
        final int id;
        final String source;
        final MessageObject message;

        Entry(int id, String source) {
            this(null, id, source);
        }

        Entry(MessageObject message, String source) {
            this(message, message == null ? 0 : message.getId(), source);
        }

        Entry(MessageObject message, int id, String source) {
            this.message = message;
            this.id = id;
            this.source = source;
        }
    }
}
'''


ID_ESTIMATOR_SOURCE = r'''package org.telegram.messenger;

import java.text.SimpleDateFormat;
import java.util.Locale;
import java.util.Map;
import java.util.TimeZone;
import java.util.TreeMap;

public final class RazIdDateEstimator {
    private static final TreeMap<Long, Long> ID_TO_TIME = new TreeMap<>();

    static {
        put(2768409L, 1383264000000L);
        put(7679610L, 1388448000000L);
        put(11538514L, 1391212000000L);
        put(15835244L, 1392940000000L);
        put(23646077L, 1393459000000L);
        put(38015510L, 1393632000000L);
        put(44634663L, 1399334000000L);
        put(46145305L, 1400198000000L);
        put(54845238L, 1411257000000L);
        put(63263518L, 1414454000000L);
        put(101260938L, 1425600000000L);
        put(101323197L, 1426204000000L);
        put(111220210L, 1429574000000L);
        put(103151531L, 1433376000000L);
        put(103258382L, 1432771000000L);
        put(116812045L, 1437696000000L);
        put(122600695L, 1437782000000L);
        put(109393468L, 1439078000000L);
        put(112594714L, 1439683000000L);
        put(124872445L, 1439856000000L);
        put(130029930L, 1441324000000L);
        put(125828524L, 1444003000000L);
        put(133909606L, 1444176000000L);
        put(157242073L, 1446768000000L);
        put(143445125L, 1448928000000L);
        put(148670295L, 1452211000000L);
        put(152079341L, 1453420000000L);
        put(171295414L, 1457481000000L);
        put(181783990L, 1460246000000L);
        put(222021233L, 1465344000000L);
        put(225034354L, 1466208000000L);
        put(278941742L, 1473465000000L);
        put(285253072L, 1476835000000L);
        put(294851037L, 1479600000000L);
        put(297621225L, 1481846000000L);
        put(328594461L, 1482968000000L);
        put(337808429L, 1487707000000L);
        put(341546272L, 1487782000000L);
        put(352940995L, 1487894000000L);
        put(369669043L, 1490918000000L);
        put(400169472L, 1501459000000L);
        put(805158066L, 1563208000000L);
        put(1974255900L, 1634000000000L);
        put(5795034000L, 1662076800000L);
        put(6227468000L, 1679270400000L);
        put(7583599300L, 1739664000000L);
        put(7947063900L, 1754092800000L);
        put(8235679900L, 1758758400000L);
    }

    private RazIdDateEstimator() {}

    private static void put(long id, long timestamp) {
        ID_TO_TIME.put(id, timestamp);
    }

    public static String estimate(long userId) {
        if (ID_TO_TIME.size() < 2 || userId < ID_TO_TIME.firstKey() || userId > ID_TO_TIME.lastKey()) {
            return "not enough data";
        }
        Map.Entry<Long, Long> lower = ID_TO_TIME.floorEntry(userId);
        Map.Entry<Long, Long> upper = ID_TO_TIME.ceilingEntry(userId);
        if (lower == null || upper == null) return "not enough data";
        long estimatedTime;
        if (lower.getKey().equals(upper.getKey())) {
            estimatedTime = lower.getValue();
        } else {
            double ratio = (double) (userId - lower.getKey()) / (double) (upper.getKey() - lower.getKey());
            estimatedTime = lower.getValue() + (long) ((upper.getValue() - lower.getValue()) * ratio);
        }
        SimpleDateFormat formatter = new SimpleDateFormat("MM/yyyy", Locale.ENGLISH);
        formatter.setTimeZone(TimeZone.getTimeZone("UTC"));
        return "≈ " + formatter.format(new java.util.Date(estimatedTime));
    }
}
'''


CALENDAR_SOURCE = r'''package org.telegram.messenger;

import java.text.SimpleDateFormat;
import java.time.Instant;
import java.time.ZoneId;
import java.time.chrono.HijrahDate;
import java.time.temporal.ChronoField;
import java.util.Calendar;
import java.util.Date;
import java.util.Locale;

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
    private static final String[] GREGORIAN_EN = {
            "January", "February", "March", "April", "May", "June",
            "July", "August", "September", "October", "November", "December"
    };
    private static final String[] GREGORIAN_FA = {
            "ژانویه", "فوریه", "مارس", "آوریل", "مه", "ژوئن",
            "ژوئیه", "اوت", "سپتامبر", "اکتبر", "نوامبر", "دسامبر"
    };

    private RazCalendarUtils() {}

    private static boolean rtl() {
        return LocaleController.isRTL;
    }

    private static Parts parts(long epochSeconds, int mode) {
        long millis = epochSeconds * 1000L;
        if (mode == 1) {
            HijrahDate date = HijrahDate.from(Instant.ofEpochMilli(millis).atZone(ZoneId.systemDefault()));
            return new Parts(date.get(ChronoField.YEAR), date.get(ChronoField.MONTH_OF_YEAR),
                    date.get(ChronoField.DAY_OF_MONTH));
        } else if (mode == 2) {
            Calendar date = Calendar.getInstance();
            date.setTimeInMillis(millis);
            int[] jalali = gregorianToJalali(date.get(Calendar.YEAR),
                    date.get(Calendar.MONTH) + 1, date.get(Calendar.DAY_OF_MONTH));
            return new Parts(jalali[0], jalali[1], jalali[2]);
        }
        Calendar date = Calendar.getInstance();
        date.setTimeInMillis(millis);
        return new Parts(date.get(Calendar.YEAR), date.get(Calendar.MONTH) + 1,
                date.get(Calendar.DAY_OF_MONTH));
    }

    private static String monthName(int month, int mode) {
        if (month < 1 || month > 12) return "";
        if (mode == 1) return (rtl() ? HIJRI_FA : HIJRI_EN)[month - 1];
        if (mode == 2) return (rtl() ? JALALI_FA : JALALI_EN)[month - 1];
        return (rtl() ? GREGORIAN_FA : GREGORIAN_EN)[month - 1];
    }

    private static String time(long epochSeconds) {
        Locale locale = LocaleController.getInstance().getCurrentLocale();
        if (locale == null) locale = Locale.getDefault();
        String pattern = LocaleController.is24HourFormat ? "HH:mm" : "h:mm a";
        return new SimpleDateFormat(pattern, locale).format(new Date(epochSeconds * 1000L));
    }

    private static boolean sameDay(long left, long right) {
        Calendar a = Calendar.getInstance();
        Calendar b = Calendar.getInstance();
        a.setTimeInMillis(left * 1000L);
        b.setTimeInMillis(right * 1000L);
        return a.get(Calendar.ERA) == b.get(Calendar.ERA)
                && a.get(Calendar.YEAR) == b.get(Calendar.YEAR)
                && a.get(Calendar.DAY_OF_YEAR) == b.get(Calendar.DAY_OF_YEAR);
    }

    private static boolean isYesterday(long epochSeconds) {
        Calendar target = Calendar.getInstance();
        target.setTimeInMillis(epochSeconds * 1000L);
        Calendar yesterday = Calendar.getInstance();
        yesterday.add(Calendar.DAY_OF_YEAR, -1);
        return target.get(Calendar.ERA) == yesterday.get(Calendar.ERA)
                && target.get(Calendar.YEAR) == yesterday.get(Calendar.YEAR)
                && target.get(Calendar.DAY_OF_YEAR) == yesterday.get(Calendar.DAY_OF_YEAR);
    }

    private static String relativePrefix(boolean today) {
        return LocaleController.getString(today ? org.telegram.messenger.R.string.ShortToday
                : org.telegram.messenger.R.string.Yesterday);
    }

    public static String formatYearMonth(long epochSeconds, boolean alwaysShowYear, int mode) {
        if (mode == 0) return null;
        Parts value = parts(epochSeconds, mode);
        Parts now = parts(System.currentTimeMillis() / 1000L, mode);
        String month = monthName(value.month, mode);
        return !alwaysShowYear && value.year == now.year ? month : month + " " + value.year;
    }

    public static String formatDayMonth(long epochSeconds, boolean alwaysShowYear, int mode) {
        if (mode == 0) return null;
        Parts value = parts(epochSeconds, mode);
        Parts now = parts(System.currentTimeMillis() / 1000L, mode);
        String result = value.day + " " + monthName(value.month, mode);
        return alwaysShowYear || value.year != now.year ? result + " " + value.year : result;
    }

    public static String formatChatDate(long epochSeconds, boolean alwaysShowYear, int mode) {
        if (mode == 0) return null;
        Parts value = parts(epochSeconds, mode);
        Parts now = parts(System.currentTimeMillis() / 1000L, mode);
        String result = value.day + " " + monthName(value.month, mode);
        return alwaysShowYear || value.year != now.year ? result + ", " + value.year : result;
    }

    public static String formatShortDate(long epochSeconds, boolean withToday, int mode) {
        if (mode == 0) return null;
        long now = System.currentTimeMillis() / 1000L;
        if (sameDay(epochSeconds, now)) {
            return withToday ? relativePrefix(true) : time(epochSeconds);
        }
        if (isYesterday(epochSeconds)) return relativePrefix(false);
        Parts value = parts(epochSeconds, mode);
        Parts current = parts(now, mode);
        String date = value.day + " " + monthName(value.month, mode);
        return value.year == current.year ? date : date + " " + value.year;
    }

    public static String formatWithTime(long epochSeconds, boolean shortFormat, int mode) {
        if (mode == 0) return null;
        long now = System.currentTimeMillis() / 1000L;
        String clock = time(epochSeconds);
        if (sameDay(epochSeconds, now)) {
            return LocaleController.formatString(org.telegram.messenger.R.string.TodayAtFormatted, clock);
        }
        if (isYesterday(epochSeconds)) {
            return LocaleController.formatString(org.telegram.messenger.R.string.YesterdayAtFormatted, clock);
        }
        Parts value = parts(epochSeconds, mode);
        Parts current = parts(now, mode);
        String date = value.day + " " + monthName(value.month, mode);
        if (!shortFormat || value.year != current.year) date += " " + value.year;
        return date + ", " + clock;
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

    private static final class Parts {
        final int year;
        final int month;
        final int day;
        Parts(int year, int month, int day) {
            this.year = year;
            this.month = month;
            this.day = day;
        }
    }
}
'''


def main() -> int:
    if len(sys.argv) != 2:
        print("Usage: python3 scripts/apply_raz_remaining_features.py <telegram-source-dir>")
        return 2
    upstream = Path(sys.argv[1]).resolve()
    if not upstream.is_dir():
        raise SystemExit(f"Telegram source checkout not found: {upstream}")

    java = upstream / "TMessagesProj/src/main/java"
    messenger = java / "org/telegram/messenger"
    ui = java / "org/telegram/ui"
    translate_button = ui / "Components/TranslateButton.java"
    locale = messenger / "LocaleController.java"
    chat = ui / "ChatActivity.java"
    tabs = ui / "MainTabsActivity.java"
    dialog = ui / "RazFeaturesDialog.java"
    profile = ui / "ProfileActivity.java"
    archive = messenger / "RazMessageArchive.java"
    gradle = upstream / "TMessagesProj/build.gradle"

    for file in (locale, chat, tabs, dialog, archive, gradle, translate_button, profile):
        if not file.is_file():
            raise SystemExit("Missing expected pinned Telegram/RAZ file: " + str(file))

    # Replace the earlier month-heading-only converter with one shared date converter
    # and route every major chat/date formatter through it.
    (messenger / "RazCalendarUtils.java").write_text(CALENDAR_SOURCE, encoding="utf-8")
    for pattern, body, label in [
        (r'\bpublic\s+static\s+String\s+formatYearMont\s*\(\s*long\s+\w+\s*,\s*boolean\s+\w+\s*\)\s*\{',
         '''        int razCalendarModeOverride = RazFeaturePreferences.getInt("custom_calendar_mode", 0);
        if (razCalendarModeOverride != 0) return RazCalendarUtils.formatYearMonth(date, alwaysShowYear, razCalendarModeOverride);''',
         "full calendar year-month headings"),
        (r'\bpublic\s+static\s+String\s+formatYearMonthDay\s*\(\s*long\s+\w+\s*,\s*boolean\s+\w+\s*\)\s*\{',
         '''        int razCalendarModeOverride = RazFeaturePreferences.getInt("custom_calendar_mode", 0);
        if (razCalendarModeOverride != 0) return RazCalendarUtils.formatDayMonth(date, alwaysShowYear, razCalendarModeOverride);''',
         "full calendar day-month headings"),
        (r'\bpublic\s+static\s+String\s+formatDateChat\s*\(\s*long\s+\w+\s*,\s*boolean\s+\w+\s*\)\s*\{',
         '''        int razCalendarModeOverride = RazFeaturePreferences.getInt("custom_calendar_mode", 0);
        if (razCalendarModeOverride != 0) return RazCalendarUtils.formatChatDate(date, checkYear, razCalendarModeOverride);''',
         "chat date labels"),
        (r'\bpublic\s+static\s+String\s+formatSmallDateChat\s*\(\s*long\s+\w+\s*,\s*boolean\s+\w+\s*\)\s*\{',
         '''        int razCalendarModeOverride = RazFeaturePreferences.getInt("custom_calendar_mode", 0);
        if (razCalendarModeOverride != 0) return RazCalendarUtils.formatChatDate(date, full, razCalendarModeOverride);''',
         "small chat date labels"),
        (r'\bpublic\s+static\s+String\s+formatDate\s*\(\s*long\s+\w+\s*,\s*boolean\s+\w+\s*\)\s*\{',
         '''        int razCalendarModeOverride = RazFeaturePreferences.getInt("custom_calendar_mode", 0);
        if (razCalendarModeOverride != 0) return RazCalendarUtils.formatShortDate(date, withToday, razCalendarModeOverride);''',
         "media and dialog date labels"),
        (r'\bpublic\s+static\s+String\s+formatDateAudio\s*\(\s*long\s+\w+\s*,\s*boolean\s+\w+\s*\)\s*\{',
         '''        int razCalendarModeOverride = RazFeaturePreferences.getInt("custom_calendar_mode", 0);
        if (razCalendarModeOverride != 0) return RazCalendarUtils.formatWithTime(date, shortFormat, razCalendarModeOverride);''',
         "audio date labels"),
    ]:
        insert_at_method_start(locale, pattern, body, label)

    # ML Kit runs locally after the language-pair models are downloaded; never pretends
    # the user's Telegram account is Premium and never invokes Telegram's cloud translate RPC.
    source = gradle.read_text(encoding="utf-8")
    if "com.google.mlkit:translate:17.0.3" not in source:
        if source.count("dependencies {") != 1:
            raise RuntimeError("Could not uniquely locate the Telegram library dependencies block")
        source = source.replace("dependencies {",
                "dependencies {\n    implementation 'com.google.mlkit:translate:17.0.3'", 1)
        gradle.write_text(source, encoding="utf-8")
    (messenger / "RazLocalTranslator.java").write_text(TRANSLATOR_SOURCE, encoding="utf-8")
    (messenger / "RazIdDateEstimator.java").write_text(ID_ESTIMATOR_SOURCE, encoding="utf-8")

    # Import the local account-age helper in the profile screen.
    if "import org.telegram.messenger.RazIdDateEstimator;" not in profile.read_text(encoding="utf-8"):
        insert_after_once(profile, "import org.telegram.messenger.RazFeaturePreferences;",
                "\nimport org.telegram.messenger.RazIdDateEstimator;", "profile account-age estimator import")

    # Copy the displayed profile name from the header when tapped.
    replace_once(profile,
            '''                if (a == 0 && onlineTextOverride != null) {''',
            '''                final SimpleTextView razCopyNameView = nameTextView[a];
                razCopyNameView.setOnClickListener(v -> {
                    CharSequence copyText = razCopyNameView.getText();
                    if (!TextUtils.isEmpty(copyText)) {
                        AndroidUtilities.addToClipboard(copyText.toString());
                    }
                });
                if (a == 0 && onlineTextOverride != null) {''',
            "copy profile display name")

    # Show only a bounded, explicitly approximate user-account creation estimate.
    replace_once(profile,
            '''                        detailCell.setTextAndValue(
                                "ID: " + razProfileId,
                                "Active DC: " + activeDc,
                                false
                        );''',
            '''                        String razAccountEstimate = userId != 0
                                ? RazIdDateEstimator.estimate(userId) : "not available";
                        detailCell.setTextAndValue(
                                "ID: " + razProfileId,
                                "Active DC: " + activeDc + " · Account est.: " + razAccountEstimate,
                                false
                        );''',
            "approximate account creation month in profile")

    if "import org.telegram.messenger.RazLocalTranslator;" not in dialog.read_text(encoding="utf-8"):
        insert_after_once(dialog, "import org.telegram.messenger.RazDeletedMessageTools;",
                "\nimport org.telegram.messenger.RazLocalTranslator;", "RAZ management language-picker import")
    replace_once(dialog,
            '''        final String[] actions = {
                "Download speed",
                "Calendar",
                "Clear all retained deleted messages"
        };''',
            '''        final String[] actions = {
                "Download speed",
                "Calendar",
                "Translation language",
                "Clear all retained deleted messages"
        };''',
            "add translation language to RAZ Management")
    replace_once(dialog,
            '''                    } else if (which == 2) {
                        new AlertDialog.Builder(context)
                                .setTitle("Clear retained messages?")''',
            '''                    } else if (which == 2) {
                        RazLocalTranslator.showLanguagePicker(context);
                    } else if (which == 3) {
                        new AlertDialog.Builder(context)
                                .setTitle("Clear retained messages?")''',
            "open translation language picker from RAZ Management")


    # Keep Telegram's native close icon for the top bar. Language selection lives in RAZ Management.
    if "import org.telegram.messenger.RazFeaturePreferences;" not in translate_button.read_text(encoding="utf-8"):
        insert_after_once(translate_button, "package org.telegram.ui.Components;",
                "\n\nimport org.telegram.messenger.RazFeaturePreferences;", "translate button local preference import")
    if "import org.telegram.messenger.RazLocalTranslator;" not in translate_button.read_text(encoding="utf-8"):
        insert_after_once(translate_button, "import org.telegram.messenger.RazFeaturePreferences;",
                "\nimport org.telegram.messenger.RazLocalTranslator;", "translate button local translator import")
    insert_at_method_start(translate_button, r'\bpublic\s+void\s+updateText\s*\(\s*\)\s*\{',
            '''        if (RazFeaturePreferences.isEnabledOrDefault("local_live_translation", true)) {
            String localLabel = RazLocalTranslator.isDialogTranslated(dialogId) ? "Show original" : "Translate with Google";
            textView.setText(TextUtils.concat(translateIcon, " ", localLabel));
            menuView.setImageResource(R.drawable.msg_close);
            return;
        }''', "local translation button attribution label")

    # Add a message-level local translation action, retaining Telegram's normal translate action.
    chat_source = chat.read_text(encoding="utf-8")
    if "import org.telegram.messenger.RazLocalTranslator;" not in chat_source:
        insert_after_once(chat, "import org.telegram.messenger.RazFeaturePreferences;",
                "\nimport org.telegram.messenger.RazLocalTranslator;", "local translation import")
    if "OPTION_TRANSLATE_LOCAL = 120" not in chat.read_text(encoding="utf-8"):
        replace_once(chat, "    public final static int OPTION_SEND_MONEY = 117;",
                "    public final static int OPTION_SEND_MONEY = 117;\n    public final static int OPTION_TRANSLATE_LOCAL = 120;",
                "local translation menu action id")
    menu_anchor = "        final boolean isEphemeralFromBot = isEphemeral && !message.isOut();"
    menu_addition = '''
        if (message != null && message.messageOwner != null && !message.isOut()
                && !message.isEphemeral() && !message.isSponsored()
                && !TextUtils.isEmpty(message.messageOwner.message)) {
            items.add("Translate with Google");
            options.add(OPTION_TRANSLATE_LOCAL);
            icons.add(R.drawable.msg_translate);
        }
'''
    insert_after_once(chat, menu_anchor, menu_addition, "local message translation menu item")
    replace_once(chat, "            case OPTION_RETRY: {",
            '''            case OPTION_TRANSLATE_LOCAL: {
                RazLocalTranslator.translateMessage(getParentActivity(), selectedObject,
                        LocaleController.getInstance().getCurrentLocale().getLanguage());
                break;
            }
            case OPTION_RETRY: {''',
            "local message translation handler")

    # Convert the existing top-of-chat translation button into an on-device conversation action.
    native_translate_click = '''                if (getUserConfig().isPremium() || currentChat != null && currentChat.autotranslation) {
                    getMessagesController().getTranslateController().toggleTranslatingDialog(getDialogId());
                } else {
                    MessagesController.getNotificationsSettings(currentAccount).edit().putInt("dialog_show_translate_count" + getDialogId(), 14).commit();
                    showDialog(new PremiumFeatureBottomSheet(ChatActivity.this, PremiumPreviewFragment.PREMIUM_FEATURE_TRANSLATIONS, false));
                }
                updateTopPanel(true);'''
    local_translate_click = '''                RazLocalTranslator.toggleConversationInline(getParentActivity(), messages, getDialogId(),
                        LocaleController.getInstance().getCurrentLocale().getLanguage(), () -> {
                            updateVisibleRows();
                            updateTopPanel(true);
                        });'''
    replace_once(chat, native_translate_click, local_translate_click, "local conversation translation button")
    replace_once(chat,
            '''                MessagesController.getNotificationsSettings(currentAccount).edit().putInt("dialog_show_translate_count" + getDialogId(), 140).commit();
                updateTopPanel(true);''',
            '''                RazFeaturePreferences.setEnabled("local_live_translation", false);
                updateTopPanel(true);''',
            "close local translation bar")
    # Keep the source patch resilient to whitespace changes in Telegram's upstream expression.
    replace_once(chat,
            "        boolean showTranslate = (",
            '        boolean showTranslate = RazFeaturePreferences.isEnabledOrDefault("local_live_translation", true) || (',
            "show local translation bar without Telegram Premium")

    # Expose local translation and independent bottom-tab controls in RAZ settings.
    labels_anchor = '''                "Show profile ID and active DC",
                "Always show Proxy in overflow menu",'''
    labels_new = '''                "Show profile ID and active DC",
                "Show local chat translation bar (on-device, no Telegram Premium)",
                "Hide Contacts bottom tab",
                "Hide Calls / Settings bottom tab",
                "Hide Profile bottom tab",
                "Always show Proxy in overflow menu",'''
    replace_once(dialog, labels_anchor, labels_new, "new RAZ feature labels")
    keys_anchor = '''                "show_profile_id_dc",
                "always_show_proxy",'''
    keys_new = '''                "show_profile_id_dc",
                "local_live_translation",
                "hide_bottom_contacts",
                "hide_bottom_calls_settings",
                "hide_bottom_profile",
                "always_show_proxy",'''
    replace_once(dialog, keys_anchor, keys_new, "new RAZ feature preference keys")
    checked_anchor = '''            } else if ("show_deleted_private".equals(keys[i])
                    || "show_deleted_groups".equals(keys[i])
                    || "show_deleted_channels".equals(keys[i])) {'''
    checked_new = '''            } else if ("local_live_translation".equals(keys[i])) {
                checked[i] = RazFeaturePreferences.isEnabledOrDefault(keys[i], true);
            } else if ("show_deleted_private".equals(keys[i])
                    || "show_deleted_groups".equals(keys[i])
                    || "show_deleted_channels".equals(keys[i])) {'''
    replace_once(dialog, checked_anchor, checked_new, "local translation default setting")

    # Apply tab-specific visibility on every native tabs layout pass.
    tabs_source = tabs.read_text(encoding="utf-8")
    if "import org.telegram.messenger.RazFeaturePreferences;" not in tabs_source:
        insert_after_once(tabs, "import org.telegram.messenger.R;",
                "\nimport org.telegram.messenger.RazFeaturePreferences;", "tab visibility preference import")
    tab_position_anchor = '''        tabsView.setVisibility(factor > 0 ? View.VISIBLE : View.GONE);
    }

    private void checkUi_callTabVisible(boolean callTabsVisible, boolean animated) {
        if (tabsView != null) {
            tabsView.setViewVisible(tabs[INDEX_SETTINGS], !callTabsVisible, animated);
            tabsView.setViewVisible(tabs[INDEX_CALLS], callTabsVisible, animated);
        }
    }'''
    tab_position_new = '''        tabsView.setVisibility(factor > 0 ? View.VISIBLE : View.GONE);
        if (tabs != null && tabs.length > INDEX_PROFILE) {
            tabsView.setViewVisible(tabs[INDEX_CONTACTS],
                    !RazFeaturePreferences.isEnabled("hide_bottom_contacts"), false);
            tabsView.setViewVisible(tabs[INDEX_PROFILE],
                    !RazFeaturePreferences.isEnabled("hide_bottom_profile"), false);
        }
    }

    private void checkUi_callTabVisible(boolean callTabsVisible, boolean animated) {
        if (tabsView != null) {
            boolean hideCallsAndSettings = RazFeaturePreferences.isEnabled("hide_bottom_calls_settings");
            tabsView.setViewVisible(tabs[INDEX_SETTINGS], !callTabsVisible && !hideCallsAndSettings, animated);
            tabsView.setViewVisible(tabs[INDEX_CALLS], callTabsVisible && !hideCallsAndSettings, animated);
        }
    }'''
    replace_once(tabs, tab_position_anchor, tab_position_new, "individual bottom tabs")

    # Add real paging to Edit History; storage remains uncapped and every 100-row page is reachable.
    replace_once(archive,
            "    public static void show(Context context) {\n        if (context == null) return;",
            "    public static void show(Context context) { showPage(context, 0); }\n\n    private static void showPage(Context context, int offset) {\n        if (context == null) return;",
            "edit history page entry")
    replace_once(archive,
            '''"SELECT dialog_id,message_id,kind,content,message_date FROM " + TABLE + " WHERE kind='Previous edit' ORDER BY _id DESC LIMIT 100",''',
            '''"SELECT dialog_id,message_id,kind,content,message_date FROM " + TABLE + " WHERE kind='Previous edit' ORDER BY _id DESC LIMIT 100 OFFSET " + Math.max(0, offset),''',
            "edit history page query")
    count_anchor = '''        if (entries.isEmpty()) {
            new AlertDialog.Builder(context)'''
    count_addition = '''        int totalEntries = 0;
        try {
            Cursor countCursor = archive.getReadableDatabase().rawQuery(
                    "SELECT COUNT(*) FROM " + TABLE + " WHERE kind='Previous edit'", null);
            try {
                if (countCursor.moveToFirst()) totalEntries = countCursor.getInt(0);
            } finally {
                countCursor.close();
            }
        } catch (Throwable error) {
            FileLog.e(error);
        }
        final int pageTotalEntries = totalEntries;

'''
    replace_once(archive, count_anchor, count_addition + count_anchor, "edit history count")
    old_buttons = '''                .setPositiveButton("Clear edit history", (dialog, which) -> {
                    try {
                        archive.getWritableDatabase().delete(TABLE, null, null);
                    } catch (Throwable error) {
                        FileLog.e(error);
                    }
                })
                .setNegativeButton("Close", null)
                .show();'''
    new_buttons = '''                .setPositiveButton(offset + entries.size() < pageTotalEntries ? "Older →" : "Close", (dialog, which) -> {
                    if (offset + entries.size() < pageTotalEntries) showPage(context, offset + 100);
                })
                .setNeutralButton(offset > 0 ? "← Newer" : "Close", (dialog, which) -> {
                    if (offset > 0) showPage(context, Math.max(0, offset - 100));
                })
                .setNegativeButton("Clear edit history", (dialog, which) -> {
                    try {
                        archive.getWritableDatabase().delete(TABLE, null, null);
                    } catch (Throwable error) {
                        FileLog.e(error);
                    }
                })
                .show();'''
    replace_once(archive, old_buttons, new_buttons, "edit history pagination controls")

    # Static verification prevents silently producing a partly patched source overlay.
    checks = [
        (locale, "RazCalendarUtils.formatWithTime(date, shortFormat, razCalendarModeOverride)"),
        (locale, "RazCalendarUtils.formatChatDate(date, checkYear, razCalendarModeOverride)"),
        (chat, "RazLocalTranslator.toggleConversationInline(getParentActivity(), messages"),
        (chat, "OPTION_TRANSLATE_LOCAL"),
        (chat, "RazLocalTranslator.translateMessage(getParentActivity(), selectedObject"),
        (tabs, 'RazFeaturePreferences.isEnabled("hide_bottom_contacts")'),
        (tabs, 'RazFeaturePreferences.isEnabled("hide_bottom_profile")'),
        (archive, "LIMIT 100 OFFSET "),
        (archive, "showPage(context, offset + 100)"),
        (messenger / "RazLocalTranslator.java", "translator.downloadModelIfNeeded"),
        (messenger / "RazLocalTranslator.java", "toggleConversationInline"),
        (messenger / "RazLocalTranslator.java", "isDialogTranslated"),
        (messenger / "RazIdDateEstimator.java", "public static String estimate"),
        (profile, "import org.telegram.messenger.RazIdDateEstimator;"),
        (profile, "razCopyNameView.setOnClickListener"),
        (profile, "Account est.: "),
        (dialog, "RazLocalTranslator.showLanguagePicker(context)"),
        (messenger / "RazLocalTranslator.java", "showLanguagePicker"),
        (translate_button, 'String localLabel = RazLocalTranslator.isDialogTranslated(dialogId) ? "Show original" : "Translate with Google";'),
        (gradle, "com.google.mlkit:translate:17.0.3"),
    ]
    for path, needle in checks:
        if needle not in path.read_text(encoding="utf-8"):
            raise RuntimeError(f"Verification failed: {needle} in {path}")

    print("Applied additional native RAZ features:")
    print("  - Jalali / Hijri dates across chat date headers, small dates, media dates and year-month labels")
    print("  - On-device ML Kit translation in message bubbles with show-original toggle (no Telegram Premium gate)")
    print("  - RAZ Management target-language picker and per-message Translate with Google action")
    print("  - Individually hide Contacts, Calls/Settings and Profile bottom tabs")
    print("  - Paginated edit history (100 entries per page, no storage row cap)")
    print("  - Tap-to-copy profile display name")
    print("  - Approximate account creation month from known ID/time anchors (bounded range)")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, RuntimeError) as exc:
        print("ERROR: " + str(exc), file=sys.stderr)
        raise SystemExit(1)
