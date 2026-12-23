# پورت رابط کاربری Cherrygram به RAZ — تحلیل منبع و وضعیت اجرا

منبع مرجع: <https://github.com/arsLan4k1390/Cherrygram>
- HEAD تأییدشده در این بررسی: `7686fe17d85d8cf9529e21fcc1117f7db05bb08d` («Fix some bugs»)
- نسخهٔ Cherrygram: 11.8.0؛ پایهٔ تلگرام آن: **Telegram Android 13.4.6** (کد 7424)، تأییدشده روی `DrKLO/Telegram` HEAD `4a0740dc` (نسخهٔ 13.4.6).
- مجوز: GPL-3.0-or-later به‌همراه `ADDITIONAL_TERMS.md` (الزام انتساب، منع معرفی به‌عنوان Cherrygram، منع استفاده از نام/آیکون Cherrygram). فایل‌های مجوز و شرایط به `assets/cherrygram/` کپی شدند.

## ۱. تحلیل منبع (فاز ۱)

### تفاوت پایهٔ RAZ و Cherrygram
- RAZ در `.github/workflows/build-android.yml` به `f32ffeec763f0bdbf4bec25b52d654f77bff733d` قفل است؛ این کامیت **Telegram 13.0.2** (کد 7175) است.
- Cherrygram روی **13.4.6** است. مقایسهٔ درختی نشان داد از ۴۴۴ فایل جاوا/کاتلین تغییر‌یافتهٔ Cherrygram در `org.telegram`، فقط ۷۹ فایل پایهٔ یکسان با 13.0.2 دارند؛ ۳۶۵ فایل بین 13.0.2 و 13.4.6 هم تغییر کرده‌اند.
- ارتقای قفل به 13.4.6 بدون بازنویسی لنگرهای ۹۰۰۰ خطی `scripts/apply_branding.py` و بدون ساخت/آزمون روی گوشی ممکن نیست؛ بنابراین قفل فعلی حفظ شد و انتقال‌ها به‌صورت ماژولار روی 13.0.2 انجام می‌شود.

### آمار مخزن Cherrygram در مقایسه با DrKLO 13.4.6
- `TMessagesProj/src/main/java/uz/unnarsx/cherrygram`: **۱۷۰ فایل**، حدود **۵۳٬۰۰۰ خط** (کاتلین و جاوا).
- فایل‌های جدید در `org.telegram`: ۶ فایل (`AutoBackupUserAgent.kt`، `KotlinFragmentsManager.kt`، `SamsungDatastore.kt`، `car/CarVoiceAttachment.java`، سه فایل `utils/recorder/round/RoundVideo*`).
- فایل‌های تغییر‌یافتهٔ `org.telegram`: **۴۴۴ فایل** (بزرگ‌ترین‌ها: `ChatActivity` ~۲۱۰۰ خط، `ChatActivityEnterView` ~۱۵۵۰، `ProfileActivity` ~۱۳۱۰، `ActionBar` ~۸۶۰، `ChatAttachAlertPhotoLayout` ~۸۴۰، `MainTabsActivity` ~۸۰۰، `DialogsActivity` و `SettingsActivity` ~۷۰۰).
- منابع: ۲۷ فایل `res` تغییر کرده؛ `res-solar` شامل ۳۵۸ آیکون برداری، `res-tabs` شامل ۳۰ آیکون/طرح تب پوشه، و `res-cherrygram` شامل آیکون‌های لانچر، اسپلش و رشته‌ها.

### فهرست مؤلفه‌های رابط کاربری Cherrygram (دسته‌بندی از پوشه‌ها و دیف)
1. **آیکون‌ها:** `core/icons` (پوشش `CGUIResources` روی `Resources` + نقشهٔ `SolarIconReplace` با ۳۸۵ جفت + ۳۵۸ وکتور `res-solar`؛ حالت پیش‌فرض در Cherrygram).
2. **اعلان‌ها و افکت‌ها:** `misc/CGSnowflakesEffect` (برف در نوار بالا)، `misc/LogoOverlayView`، `core/ui/CGBulletinCreator`.
3. **تنظیمات Cherrygram:** ۲۳ فایل `preferences/*` (~۱۰٬۴۰۰ خط) شامل صفحه‌های اصلی/ظاهر/چت‌ها/حباب‌ها/تب‌ها/پوشه‌ها/منوی پیام/دوربین/حریم خصوصی/درباره، سلول‌های پیش‌نمایش (فولدِر، منوی پیام، تب‌ها، اندازهٔ پیام، پیش‌نمایش هدر چت و کادر ورودی) و جست‌وجوی تنظیمات.
4. **منوی پیام و چت:** `chats/CGMessageMenuInjector`، `CGChatMenuInjector`، `JsonBottomSheet`، منوی آیتم‌های منوی پیام، `Gemini*` (پنل و شیت نتایج AI)، `translator/*`.
5. **دوربین:** ۱۸ فایل `camera/*` (~۸٬۸۰۰ خط) شامل `CameraXController/View`، زوم‌اسلایدر، انتخابگر افکت و دوربین، کنترل‌های کشویی، قفل نوردهی و ویدیوی گرد.
6. **پروفایل:** `profile/CGProfileGiftsView`، `CGProfileAvatarEffectsLayout`، `CGGiftBubble`، `CGProfileMusicBeat` و دیزاین پروفایل در `ProfileActivity`.
7. **کادر ورودی/چت:** دیف‌های `ChatActivityEnterView`، `ChatActivity`، `ChatAvatarContainer`، `MainTabsActivity/Layout`، `DialogsActivity` (تب‌های شیشه‌ای، عنوان وسط‌چین، نشان خوانده‌نشده روی دکمهٔ بازگشت، مخفی‌کردن نوار جست‌وجو).
8. **لانچر/برند:** ۱۸ آیکون لانچر و اسپلش در `res-cherrygram` — **طبق شرایط مجوز قابل انتقال به RAZ نیست** (نام و آیکون Cherrygram نباید برند RAZ شود).

## ۲. انتقال انجام‌شده در این مرحله (برش ۱)

همه از طریق `scripts/apply_branding.py` و دارایی‌های `assets/cherrygram/` اعمال می‌شوند:

| مؤلفه | منبع Cherrygram | روش انتقال | وضعیت |
| --- | --- | --- | --- |
| پکیج آیکون Solar (۳۵۹ وکتور) | `res-solar/drawable/*` + `res-cherrygram/drawable/ic_ab_other_solar.xml` | کپی بدون تغییر به `res-solar` + ثبت `sourceSets` در `TMessagesProj/build.gradle` | PARTIAL (منبع منتقل شد؛ تأیید بصری و CI در انتظار) |
| نقشهٔ جایگزینی آیکون (۳۸۱ جفت) | `core/icons/icon_replaces/SolarIconReplace.kt` | پورت جاوا (به‌دلیل نبود افزونهٔ Kotlin در پایهٔ 13.0.2)؛ ۴ جفت حذف شد که منبع آن‌ها در 13.0.2 نیست (`msg_channel_14/hw/ny`، `ic_upward`) | PARTIAL |
| پوشش `Resources` | `core/icons/CGUIResources.kt` + `BaseIconReplace.kt` | پورت جاوا به `uz.unnarsx.cherrygram.core.icons.CherryResources` و اتصال در `LaunchActivity.getResources()` | PARTIAL |
| افکت برف نوار بالا | `misc/CGSnowflakesEffect.java` | کپی بدون تغییر + جای‌گزینی نوع در `ActionBar.java` | PARTIAL |
| انتساب قانونی | الزام `ADDITIONAL_TERMS.md` بند ۱ | افزودن «Based on Cherrygram — https://github.com/arsLan4k1390/Cherrygram» در پایین RAZ Settings + به‌روزرسانی `THIRD_PARTY_NOTICES.md` و `README.md` | COMPLETE (متن منبع) |

## ۳. ماتریس تأیید رابط کاربری

| بخش / مؤلفه | وضعیت | توضیح |
| --- | --- | --- |
| پکیج آیکون Solar در کل برنامه | PARTIAL | منبع و اتصال پیاده شد؛ ساخت CI و دیدن روی گوشی تأیید نشده |
| برف نوار بالا (`CGSnowflakesEffect`) | PARTIAL | کد اصلی منتقل شد؛ رفتار فقط در ایام تعطیل/مناسبت دیده می‌شود |
| انتساب Cherrygram در RAZ Settings | COMPLETE (منبع) | متن و اسناد اضافه شد؛ نمایش روی گوشی بررسی نشده |
| صفحه‌های تنظیمات Cherrygram و سلول‌های پیش‌نمایش | BLOCKED | به `CherrygramConfig`، `SharedPrefsExtensions` و وابستگی‌های 13.4.6 وابسته‌اند؛ تنظیمات RAZ نباید با آن‌ها جای‌گزین شود |
| منوی پیام Cherrygram، QR، JSON Sheet، Gemini | BLOCKED | به `ChatActivity` نسخهٔ 13.4.6 و سرویس/کلیدهای Cherrygram وابسته‌اند |
| دوربین CameraX و کنترل‌های آن | BLOCKED | نیاز به وابستگی‌های CameraX و بازنویسی روی کد 13.0.2 دارد |
| دیزاین پروفایل و هدیه‌ها | BLOCKED | به `ProfileActivity` نسخهٔ 13.4.6 و APIهای هدیه وابسته است |
| تب‌های اصلی شیشه‌ای، عنوان وسط‌چین، نشان روی دکمهٔ بازگشت | BLOCKED | فایل‌های پایه بین 13.0.2 و 13.4.6 تفاوت دارند؛ نیاز به پاس جداگانهٔ سازگاری |
| کادر ورودی و تغییرات چت (دیف ~۳۶۰۰ خطی) | BLOCKED | با پچ‌های iOS فعلی RAZ هم‌پوشانی و تعارض دارد |
| آیکون‌های لانچر، اسپلش و نام Cherrygram | BLOCKED (عمدی) | طبق `ADDITIONAL_TERMS.md` بند ۳ نباید به برند RAZ منتقل شود |
| Firebase/Crashlytics/Ads/Donate | BLOCKED (عمدی) | طبق درخواست، سرویس‌های خارجی و پشتیبان Cherrygram منتقل نمی‌شوند |

## ۴. نتیجهٔ ساخت و آزمون
- بررسی محلی: `python3 -m py_compile scripts/apply_branding.py` موفق؛ اجرای کامل اسکریپت روی کپی تازه از `f32ffeec` موفق (کد خروج ۰)؛ تجزیهٔ tree-sitter همهٔ فایل‌های تغییریافته بدون خطا؛ همهٔ ۶۸۷ ارجاع `R.drawable` در نقشهٔ آیکون در منابع موجودند.
- ساخت APK از طریق GitHub Actions در حال پیگیری است؛ نتیجه در پیام نهایی گزارش می‌شود.
- آزمون روی گوشی/دستگاه انجام نشده است.
