"""Persian strings for Pre-flight review, source test, inspector, startup UI & skeuomorphic UI additions."""
FA: dict[str, str] = {
    # Settings sidebar & new controls
    "Appearance": "ظاهر",
    "Cleanup & data": "پاک‌سازی و داده‌ها",
    "Release cooldown": "مکث روی نسخه‌های تازه",
    "Wait before offering brand-new non-security releases in Update all and auto-updates.":
        "پیش از پیشنهاد نسخه‌های غیر‌امنیتیِ خیلی تازه در به‌روزرسانی همه و خودکار صبر کن.",
    "{n} hour": "{n} ساعت",
    "{n} hours": "{n} ساعت",
    "Check for Upstream updates": "بررسی نسخهٔ جدید Upstream",
    "Let you know when a newer version of Upstream is on GitHub.":
        "وقتی نسخهٔ جدیدتری از Upstream روی GitHub باشد به تو خبر می‌دهد.",
    "Rules backup": "پشتیبان قوانین",
    "Overrides, pins and rules": "منابع دستی، سنجاق‌ها و قوانین",
    "Back up or restore your manual sources, pins, ignored apps and auto-update choices.":
        "از منابع دستی، سنجاق‌ها، برنامه‌های نادیده‌گرفته و انتخاب‌های به‌روزرسانی خودکار پشتیبان بگیر یا بازگردانی کن.",
    "Export…": "خروجی…",
    "Import…": "ورودی…",
    # Source dialog test & validation
    "Test source": "آزمایش منبع",
    "Testing source…": "در حال آزمایش منبع…",
    "The site page address must start with https:// or http://.":
        "آدرس صفحهٔ سایت باید با https:// یا http:// شروع شود.",
    "The download link must start with https:// or http://.":
        "لینک دانلود باید با https:// یا http:// شروع شود.",
    "The download link has an invalid placeholder: {error}":
        "جای‌گذار لینک دانلود نامعتبر است: {error}",
    # Startup tab UI
    "Startup": "راه‌اندازی",
    "Enabled": "فعال",
    "Disabled": "غیرفعال",
    "Enable": "فعال کردن",
    "Disable": "غیرفعال کردن",
    "Registry · Current user": "رجیستری · کاربر فعلی",
    "Registry · All users": "رجیستری · همهٔ کاربران",
    "Startup folder": "پوشهٔ راه‌اندازی",
    "Search startup apps": "جست‌وجو در برنامه‌های راه‌اندازی",
    "Refresh": "تازه‌سازی",
    "{enabled} of {n} enabled": "{enabled} از {n} فعال",
    "No startup items found": "مورد راه‌اندازی پیدا نشد",
    "Programs registered to launch with Windows appear here.":
        "برنامه‌هایی که برای اجرا همراه ویندوز ثبت شده‌اند اینجا نشان داده می‌شوند.",
    # Pre-flight update review dialog
    "Review & update…": "بازبینی و به‌روزرسانی…",
    "Review updates": "بازبینی به‌روزرسانی‌ها",
    "Review updates before starting": "بازبینی به‌روزرسانی‌ها پیش از شروع",
    "Untick anything you want to skip this time. New releases held by your cooldown setting start unticked.":
        "تیک هر موردی را که الان نمی‌خواهی بردار. نسخه‌های تازه‌ای که در دورهٔ مکث‌اند بدون تیک شروع می‌شوند.",
    "App": "برنامه",
    "Notes": "توضیحات",
    "Needs administrator": "نیازمند دسترسی مدیر",
    "New release (held)": "نسخهٔ تازه (در دورهٔ مکث)",
    "{n} update selected": "{n} به‌روزرسانی انتخاب‌شده",
    "{n} updates selected": "{n} به‌روزرسانی انتخاب‌شده",
    "Download: {size}": "دانلود: {size}",
    "{n} needs administrator": "{n} مورد نیاز به دسترسی مدیر دارد",
    "{n} need administrator": "{n} مورد نیاز به دسترسی مدیر دارند",
    "Free space: {size}": "فضای خالی: {size}",
    "Start updates": "شروع به‌روزرسانی‌ها",
    "Start updates ({n})": "شروع به‌روزرسانی‌ها ({n})",
    # Import apps dialog
    "Import list…": "ورودی فهرست…",
    "Import apps": "ورودی برنامه‌ها",
    "Install apps from list": "نصب برنامه‌ها از فهرست",
    "Apps with a winget ID that aren't installed yet can be queued through Upstream's safe installer.":
        "برنامه‌هایی که شناسهٔ winget دارند و هنوز نصب نیستند، از مسیر ایمن Upstream در صف نصب قرار می‌گیرند.",
    "Status": "وضعیت",
    "Already installed": "قبلاً نصب شده",
    "Ready to install": "آمادهٔ نصب",
    "No winget ID": "بدون شناسهٔ winget",
    "Install selected": "نصب انتخاب‌شده‌ها",
    "Install selected ({n})": "نصب انتخاب‌شده‌ها ({n})",
    # Side Inspector, Live Queue Strip, Self-Update & Health summary
    "Inspector": "پیش‌نمایش",
    "Select an app to see its release notes and update details.":
        "روی یک برنامه کلیک کن تا یادداشت‌های انتشار و جزئیات به‌روزرسانی آن اینجا دیده شود.",
    "No release notes for this app.": "یادداشت انتشاری برای این برنامه در دسترس نیست.",
    "Upstream {version} is available.": "نسخهٔ جدید Upstream ({version}) منتشر شده است.",
    "Open release": "باز کردن صفحهٔ انتشار",
    "Running {done} of {total} · {name}": "در حال انجام {done} از {total} · {name}",
    "{n} security fix": "{n} اصلاح امنیتی",
    "{n} security fixes": "{n} اصلاح امنیتی",
    "{n} end of life": "{n} پایان پشتیبانی",
    "Check failed": "بررسی ناموفق بود",
    "Couldn't open the folder: {error}": "باز کردن پوشه ممکن نشد: {error}",
    "Exported {n} rule": "{n} قانون ذخیره شد",
    "Exported {n} rules": "{n} قانون ذخیره شد",
    "Imported {n} rule": "{n} قانون وارد شد",
    "Imported {n} rules": "{n} قانون وارد شد",
    "Couldn't read the file: {error}": "خواندن فایل ممکن نشد: {error}",
    "Clean up broken entry…": "پاک‌سازی ورودی خراب…",
}
