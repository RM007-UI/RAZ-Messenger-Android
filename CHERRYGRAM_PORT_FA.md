# پورت رابط کاربری Cherrygram به RAZ — مسیر ساخت و وضعیت

منبع مرجع: <https://github.com/arsLan4k1390/Cherrygram>
- کامیت پایه: `7686fe17d85d8cf9529e21fcc1117f7db05bb08d` (Cherrygram 11.8.0 / Telegram Android 13.4.6)
- چند فایل لازم برای ساخت (از جمله `Extra.kt` و `chats/ui/*`) در شاخهٔ `main_Reproducible_Builds` کامیت `2b70c7430f31f9d02309187b533f4faa2fdd70b8` قرار دارند و در بستهٔ پوشش RAZ گنجانده شده‌اند.
- مجوز: GPL-3.0-or-later به‌همراه `ADDITIONAL_TERMS.md` (انتساب، منع معرفی به‌عنوان Cherrygram، منع استفاده از نام/آیکون Cherrygram). فایل‌های مجوز در `assets/cherrygram/` هستند.

## ۱. مسیر ساخت جدید

پایهٔ ساخت RAZ از Telegram 13.0.2 به سورس Cherrygram (تلگرام 13.4.6) تغییر کرد و همهٔ تغییرات RAZ به‌صورت یک پوشش منبعی اعمال می‌شوند:

1. گردش کار `.github/workflows/build-android.yml` سورس Cherrygram را در کامیت `7686fe17…` clone می‌کند (همراه ساب‌ماژول‌ها).
2. `scripts/apply_cherrygram_port.py upstream` بستهٔ `assets/raz-port/overlay.tar.xz` (۱۷۲ فایل تغییر‌یافته/جدید) را روی درخت باز می‌کند، `Extra.kt` را با `TG_API_ID`/`TG_API_HASH` (یا API آزمایشی تلگرام در حالت تست) تنظیم می‌کند و `secrets_for_ci.env` را می‌سازد.
3. نسخه، کلید امضا و بررسی هر دو معماری `armeabi-v7a` و `arm64-v8a` تنظیم می‌شود.
4. APK دیباگ/ریلیز با نام `RAZ-<version>-universal.apk` ساخته و نام بسته (`com.rm007.raz.beta` برای دیباگ، `com.rm007.raz` برای ریلیز)، برچسب `RAZ` و هر دو ABI بررسی می‌شود.

`scripts/apply_branding.py` (مسیر قدیمی روی Telegram 13.0.2) برای مرجع تاریخی در مخزن مانده و در ساخت جدید استفاده نمی‌شود.

## ۲. آنچه از Cherrygram منتقل شده است

- کل رابط کاربری پایهٔ Cherrygram 11.8.0 روی تلگرام 13.4.6: آیکون‌های Solar، تنظیمات Cherrygram، صفحۀ‌های پیش‌نمایش (تب‌ها، حباب، منوی پیام، هدر چت، کادر ورودی)، کادر ورودی و ویرایشگر، تم‌ها/پوسته‌های شیشه‌ای، تب‌های اصلی شیشه‌ای `MainTabsActivity`، دوربین CameraX، پروفایل و هدیه‌ها، منوی پیام، JSON Sheet، Gemini، ترجمه، اسنویفلِیک نوار بالا، پوشش `CGUIResources`.
- فایل‌های ناقص شاخهٔ اصلی Cherrygram (`Extra.kt`، `chats/ui/*`، `chats/filters/*`، `core/ui/folders/*`) از شاخهٔ `main_Reproducible_Builds` اضافه شده‌اند.

## ۳. آنچه از RAZ حفظ و دوباره اعمال شده است

- بسته `com.rm007.raz` / `com.rm007.raz.beta`، نام `RAZ`، آیکون لانچر `raz_launcher` و اسپلش RAZ (اسپلش‌های Cherry نباید برند RAZ شوند).
- **RAZ Settings**: ورودی `RAZ` در تنظیمات + صفحهٔ کامل `RazSettingsActivity` با کلیدهای حریم خصوصی، پیام، رسانه، استوری، پروفایل، ترجمه، پروکسی، تقویم، پشتیبان تنظیمات.
- **RAZ Vault** (پیام‌های حذف‌شده/ویرایش‌شده، رسانه، جست‌وجو، خروجی ZIP و رمزگذاری‌شده) در `MessagesController`، `SendMessagesHelper`، `ChatActivity`، `ChatMessageCell` و `ProfileActivity`.
- **RAZ Lock / مخفی‌سازی چت** با قفل‌گذاری و منوی هدر چت.
- **RAZ AI** (پنل درون‌خطی `RazAiOverlay` و حافظهٔ `RazAIMemory`).
- **ترجمهٔ آنلاین بدون پرمیوم**: `TranslateController` (حذف شرط پرمیوم، روش `alternative`)، نمایش همیشگی نوار ترجمه در بالای پیام‌ها در چت (نه داخل کادر ورودی)، `RazTranslator` در `TranslateAlert2`.
- فیلتر پیام، نمایش ID پیام و حجم فایل، افشای خودکار اسپویلر، حذف محدودیت ذخیره/فوروارد، ذخیرهٔ رسانهٔ سکرت/یک‌بارمصرف، صدا به‌موسیقی، مخفی‌کردن شماره تلفن/ID/DC/تقویم در هدر تنظیمات و پروفایل، مخفی‌کردن آنلاین/تایپ/سین، مخفی‌کردن استوری‌ها، پروکسی همیشگی و اسکرپر پروکسی، تقویم جلالی/هجری، عدد بدون گردکردن، پین نامحدود محلی، Liquid Glass، تقویت دانلود/آپلود، حذف لاگ، پشتیبان تنظیمات.
- تِم‌های iOS و فونت `Inter`/`Noto Sans Arabic` از پوشش RAZ اعمال شدند؛ بخشی از تنظیمات بصری iOS که با رابط Cherrygram هم‌پوشانی داشت در تعارض‌ها کنار گذاشته شد و رابط Cherrygram پایه ماند.

## ۴. برندسازی و حذف هویت Cherrygram

- `CG_AppName` به `RAZ` تغییر کرد؛ برچسب برنامه و صفحهٔ «درباره» نام RAZ را نشان می‌دهد.
- آیکون پیش‌فرض لانچر `CG_Icon_Cherry` به `@drawable/raz_launcher` وصل شد؛ اسپلش استاتیک و اسپلش اندروید ۱۲+ و لوگوی `IntroActivity` به همان نشان RAZ تغییر کرد.
- `google-services.json` پروژهٔ Firebase تلگرام است (نه پروژهٔ Cherrygram) و شامل بسته‌های `com.rm007.raz` و `com.rm007.raz.beta` است؛ API از `Extra.kt` خوانده می‌شود و مقادیر واقعی از Secrets می‌آیند.
- انتساب «Based on Cherrygram — https://github.com/arsLan4k1390/Cherrygram» در پایین RAZ Settings و در `THIRD_PARTY_NOTICES.md`/`README.md` هست.
- آیکون‌های لانچر جایگزین Cherry و اسپلش‌های دارای نام Cherry به‌عنوان دارایی‌های مجوزی در مخزن Cherrygram باقی مانده‌اند و در انتخابگر آیکون Cherrygram قابل انتخاب‌اند، اما آیکون و اسپلش پیش‌فرض RAZ است. حذف کامل انتخابگر آیکون Cherrygram نیازمند تصمیم جداگانه است.

## ۵. تأییدها

- محلی: `python3 -m py_compile scripts/apply_cherrygram_port.py` موفق؛ اعمال پوشش روی درخت تمیز Cherrygram موفق؛ `:TMessagesProj:compileDebugJavaWithJavac`، `:TMessagesProj_App:processAfatDebugResources`، `:TMessagesProj_App:compileAfatDebugJavaWithJavac` و `:TMessagesProj_App:processAfatDebugManifest` همگی BUILD SUCCESSFUL.
- ساخت کامل APK (شامل کامپایل بومی NDK/CMake): در GitHub Actions اجرای ۱۷۸ روی کامیت `a3a610f` موفق شد و APK دیباگ با نام بستهٔ `com.rm007.raz.beta`، برچسب `RAZ` و هر دو ABI در Artifact `RAZ-debug-armv7-arm64` قرار دارد.
- برای کامپایل بومی، سه ماژول خصوصی Cherrygram که در مخزن عمومی منتشر نشده‌اند با پوشش خالی جای‌گزین شدند: `jni/colorado/*`، `jni/security/secure_validator.{hpp,cpp}` (شامل `tgnetPrepareRuntime`) و `jni/security/skCrypter.hpp` (نسخهٔ متن ساده). این جای‌گزین‌ها اعتبارسنجی امضا/مسیر و مبهم‌سازی رشتهٔ Cherrygram را غیرفعال می‌کنند و روی قابلیت‌های RAZ اثری ندارند.
- آزمون روی گوشی انجام نشده است.
