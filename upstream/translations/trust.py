"""Persian strings for one feature. English text is the key; see i18n.py."""
FA: dict[str, str] = {
    "{name} is normally published by {usual}, but this file is signed by {signer}.":
        "برنامهٔ {name} معمولاً از طرف {usual} منتشر می‌شود، ولی این فایل را {signer} امضا کرده است.",
    "This can happen when a company is renamed or sold, but it can also mean the download was swapped. "
    "If you didn't expect it, choose “Don't install” and get the update from the app's official website.":
        "این وقتی پیش می‌آید که شرکتی نامش را عوض کند یا فروخته شود، ولی ممکن است فایل دانلود‌شده هم دست‌کاری یا "
        "جایگزین شده باشد. اگر انتظارش را نداشتی، «نصب نکن» را بزن و به‌روزرسانی را از سایت رسمی برنامه بگیر.",
    "Blocked: {name} is normally published by {usual}, but this file is signed by {signer}. "
    "Nothing was installed. You can change this in Settings.":
        "مسدود شد: برنامهٔ {name} معمولاً از طرف {usual} منتشر می‌شود، ولی این فایل را {signer} امضا کرده است. "
        "چیزی نصب نشد. این رفتار را در تنظیمات می‌توانی عوض کنی.",
    "{name} is normally signed by {usual}, but this file isn't digitally signed.":
        "برنامهٔ {name} معمولاً با امضای {usual} منتشر می‌شود، ولی این فایل امضای دیجیتال ندارد.",
    "Without a signature there is no way to tell who made the file. If you didn't expect this, choose "
    "“Don't install” and get the update from the app's official website.":
        "بدون امضا نمی‌شود فهمید فایل را چه کسی ساخته است. اگر انتظارش را نداشتی، «نصب نکن» را بزن و "
        "به‌روزرسانی را از سایت رسمی برنامه بگیر.",
    "Blocked: {name} is normally signed by {usual}, but this file isn't digitally signed. "
    "Nothing was installed. You can change this in Settings.":
        "مسدود شد: برنامهٔ {name} معمولاً با امضای {usual} منتشر می‌شود، ولی این فایل امضای دیجیتال ندارد. "
        "چیزی نصب نشد. این رفتار را در تنظیمات می‌توانی عوض کنی.",
    "{name} is normally signed by {usual}, but Windows couldn't verify this file's signature.":
        "برنامهٔ {name} معمولاً با امضای {usual} منتشر می‌شود، ولی ویندوز نتوانست امضای این فایل را تأیید کند.",
    "The certificate may be untrusted, revoked or expired, or the file may have been altered. If you didn't "
    "expect this, choose “Don't install” and get the update from the app's official website.":
        "ممکن است گواهی مورد اعتماد نباشد، باطل یا منقضی شده باشد، یا فایل دست‌کاری شده باشد. اگر انتظارش را نداشتی، "
        "«نصب نکن» را بزن و به‌روزرسانی را از سایت رسمی برنامه بگیر.",
    "Blocked: {name} is normally signed by {usual}, but Windows couldn't verify this file's signature. "
    "Nothing was installed. You can change this in Settings.":
        "مسدود شد: برنامهٔ {name} معمولاً با امضای {usual} منتشر می‌شود، ولی ویندوز نتوانست امضای این فایل را "
        "تأیید کند. چیزی نصب نشد. این رفتار را در تنظیمات می‌توانی عوض کنی.",
    "Windows couldn't verify the digital signature of this file for {name}.":
        "ویندوز نتوانست امضای دیجیتال این فایل را برای برنامهٔ {name} تأیید کند.",
    "Blocked: Windows couldn't verify the digital signature of this file for {name}. "
    "Nothing was installed. You can change this in Settings.":
        "مسدود شد: ویندوز نتوانست امضای دیجیتال این فایل را برای برنامهٔ {name} تأیید کند. چیزی نصب نشد. "
        "این رفتار را در تنظیمات می‌توانی عوض کنی.",
    "Not updated automatically: {name} has no published checksum and its signature doesn't match the app's usual "
    "publisher. Update it yourself from the list.":
        "به‌صورت خودکار به‌روز نشد: برای برنامهٔ {name} چک‌سام منتشر نشده و امضای فایل با ناشر همیشگی برنامه نمی‌خواند. "
        "خودت از فهرست به‌روزش کن.",
    "Blocked: Upstream couldn't check the installed copy of {name}'s signature to compare it with {signer}. "
    "Nothing was installed. You can change this in Settings.":
        "مسدود شد: برنامهٔ Upstream نتوانست امضای نسخهٔ نصب‌شدهٔ {name} را برای مقایسه با {signer} بررسی کند. "
        "چیزی نصب نشد. این رفتار را در تنظیمات می‌توانی عوض کنی.",
    "Upstream couldn't check the installed copy of {name}'s signature, so it can't confirm {signer} is the usual publisher.":
        "برنامهٔ Upstream نتوانست امضای نسخهٔ نصب‌شدهٔ {name} را بررسی کند، برای همین نمی‌تواند مطمئن شود {signer} "
        "ناشر همیشگی است.",
    "Blocked: Upstream couldn't check the installed copy of {name}'s signature, and this file isn't digitally "
    "signed. Nothing was installed. You can change this in Settings.":
        "مسدود شد: برنامهٔ Upstream نتوانست امضای نسخهٔ نصب‌شدهٔ {name} را بررسی کند و این فایل هم امضای دیجیتال ندارد. "
        "چیزی نصب نشد. این رفتار را در تنظیمات می‌توانی عوض کنی.",
    "Upstream couldn't check the installed copy of {name}'s signature, and this file isn't digitally signed.":
        "برنامهٔ Upstream نتوانست امضای نسخهٔ نصب‌شدهٔ {name} را بررسی کند و این فایل هم امضای دیجیتال ندارد.",
}
