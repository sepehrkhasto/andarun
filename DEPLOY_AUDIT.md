# ممیزی آمادگی دیپلوی (۲۹ آبان ۱۴۰۵)

**هنوز دیپلوی نشده و تا تأیید صریح تو هیچ تغییری روی سرور واقعی داده نمی‌شه.**

برچسب‌ها: **PASS** = مدرک دارم و پایین نوشتم، **WARNING** = کار می‌کنه ولی ریسک یا کار باقی‌مونده داره، **FAIL** = قبل از دیپلوی باید درست بشه، **NOT TESTED** = امتحان نکردم، **N/A** = توی این معماری وجود نداره.

> معماری پروژه: Django کلاسیک، JavaScript ساده (بدون React، بدون ساخت)، پولینگ (بدون WebSocket)، بدون DRF، بدون آپلود فایل، یک اتاق، SQLite. بندهای ممیزی که به React، WebSocket، Redis، ASGI، آپلود و تعویض گفتگو مربوطه **N/A** علامت خورده‌ن.

## ۱. سرعت
جدول کامل قبل/بعد توی `PERFORMANCE.md`.

| مورد | وضعیت | مدرک |
|---|---|---|
| ارسال و دریافت | PASS | حباب ۱٫۹ms، دریافت میانه ۷۲۹ms (فعال) و ۸۸۵ms (بعد از بیکاری، فقط ۴ نمونه) |
| تاریخچه ۱۰۰ / ۱٬۰۰۰ / ۱۰٬۰۰۰ پیام | PASS | باز شدن اتاق ≈۲۵۰ms در هر سه؛ گلوگاه واقعی (بازسازی کل لیست) پیدا و رفع شد: ۳٬۷۸۲ → ۲۴۸ms |
| ۸ کاربر هم‌زمان، ۴۵ ثانیه | PASS (با قید) | صفر خطا، پولینگ p95 ‏۱۱٫۷ms. روی `runserver` و همون ماشین، **نه** PythonAnywhere |
| قطع اتصال و شبکه‌ی کند | PASS | یک نسخه از هر پیام، بدون پیام خراب؛ بازیابی ≈۱٫۷ثانیه |
| ارسال سمت سرور ≈۵۲ms | WARNING | fsync دیسک؛ کاربر حس نمی‌کنه، ولی روی دیسک شبکه‌ای PA اندازه‌گیری نشده |
| Safari / iOS، دستگاه واقعی، گوشی ضعیف | NOT TESTED | فقط Chromium |
| بیشتر از ۸ کاربر | N/A | سقف اتاق ۸ نفره (`ROOM_MAX_MEMBERS`) |

## ۲. امنیت
| مورد | وضعیت | مدرک |
|---|---|---|
| `DEBUG=False`، `SECRET_KEY`، `ALLOWED_HOSTS` | PASS | کد ستینگ بدون این‌ها شروع نمی‌شه (کلید زیر ۵۰ کاراکتر یا `change-me` رد می‌شه)؛ همه‌ی تست‌ها و اندازه‌گیری‌ها با `DEBUG=False` اجرا شدن |
| راز توی سورس | PASS | جستجوی regex توی کد، قالب‌ها و مستندات؛ فقط مثال‌های تولید کلید. `.env` توی `.gitignore` |
| CSRF، کوکی‌ها، نشست | PASS (localhost) | `__Host-` + Secure + HttpOnly + SameSite، نشست ۳ روزه؛ تست `csrf_is_required`. روی دامنه‌ی HTTPS واقعی NOT TESTED |
| احراز هویت و دسترسی | PASS | بدون ورود ۴۰۱ (تست)؛ ثبت‌نام فقط با دعوت یک‌بارمصرف؛ rate limit ورود/ثبت‌نام/ارسال |
| «دسترسی به گفتگوهای دیگران» | PASS | فقط یک اتاق؛ سرور فقط متن رمزشده داره؛ کسی بدون رمز اتاق چیزی نمی‌خونه (AES-GCM، AAD شامل فرستنده و شناسه‌ی کلید) |
| SQL injection | PASS | جستجو: هیچ `raw()`/`extra()`/`execute()` توی کد برنامه نیست؛ فقط ORM |
| XSS | PASS | بدون `innerHTML`، `eval`، `mark_safe`؛ CSP سخت (بدون inline)، Trusted Types. پیام تست با `<img onerror>` فقط متن نشون داده شد (راند قبل) |
| وابستگی‌ها | PASS | `pip-audit -r requirements.txt`: هیچ آسیب‌پذیری شناخته‌شده‌ای نبود (امروز) |
| `check --deploy` | PASS | فقط `SECURE_SSL_REDIRECT` (روی PA با گزینه‌ی «Force HTTPS» توی تب Web انجام می‌شه) |
| آپلود فایل، CORS، WebSocket | N/A | وجود ندارن؛ هدر CORS هم فعال نیست |
| پنل ادمین | WARNING | با `ADMIN_URL` تصادفی پنهان بشه (متغیر هست، باید ست بشه) |
| IP واقعی پشت پروکسی | WARNING | `CLIENT_IP_HEADER` درست ست نشه، rate limit همه رو یک نفر می‌بینه؛ روی PA امتحان نشده |

## ۳. دیتابیس
| مورد | وضعیت | مدرک |
|---|---|---|
| migrationها | PASS | `makemigrations --check`: بدون تغییر معلق. migration جدید `0002` فقط یه ایندکس یکتا روی `iv` می‌سازه (غیرمخرب) |
| ایندکس و کوئری | PASS | `EXPLAIN QUERY PLAN`: صفحه‌بندی روی کلید اصلی، پاک‌سازی روی ایندکس `created_at`؛ `tail=50` با ۱۰٬۰۰۰ پیام ≈۷ms |
| تکراری نشدن پیام | PASS | `iv` یکتا + ارسال idempotent (تست‌های `retried_send…` و `reused_iv…`)؛ در آزمایش قطع اتصال هر پیام یک بار ثبت شد |
| ترتیب پیام | PASS | ترتیب با `id`؛ ارسال‌های یک کاربر با صف یکی‌یکی |
| تراکنش‌ها | PASS | ثبت پیام atomic؛ rate limit با تراکنش IMMEDIATE |
| پیام‌های نخونده | N/A | شمارنده‌ی سمت سرور نداریم (حریم خصوصی)؛ فقط توی مرورگر |
| حذف کاربر | WARNING | `sender` با `CASCADE`: حذف یک عضو **همه‌ی پیام‌هاش** رو پاک می‌کنه. به‌جاش کاربر رو غیرفعال کن |
| SQLite با چند worker | WARNING | `runserver` تک‌پروسه تست شد؛ چند worker روی PA (دیسک شبکه‌ای) امتحان نشده. قفل‌ها با IMMEDIATE + timeout مدیریت می‌شن |
| پشتیبان | **FAIL** | هیچ پشتیبان خودکاری نیست. پایین ببین |
| بازیابی از پشتیبان | NOT TESTED | |

## ۴. اتصال زنده (پولینگ)
| مورد | وضعیت | مدرک |
|---|---|---|
| WebSocket، Redis، ASGI | N/A | عمداً پولینگ |
| قطع و وصل اتصال | PASS | اندازه‌گیری بالا؛ backoff تا ۶۰ثانیه؛ ارسال تا ۲ بار خودکار تلاش مجدد و بعد دکمه‌ی دستی |
| پیام تکراری | PASS | سرور (IV یکتا) و مرورگر (شناسه‌ی `u` داخل پیام) |
| ریستارت سرور | NOT TESTED | پولینگ بعد از برگشتن سرور ادامه می‌ده (backoff)، ولی ریستارت واقعی نزدم |
| پیام ارسال‌نشده بعد از قفل شدن یا بستن صفحه | WARNING | از بین می‌ره (نباید متن باز روی صفحه بمونه) |

## ۵. فرانت‌اند
| مورد | وضعیت | مدرک |
|---|---|---|
| ساخت production | PASS | build نداریم؛ `collectstatic` با اسم هش‌دار بدون خطا اجرا شد؛ هر صفحه ۴ تا ۷ درخواست دارد، همه ۲۰۰ و بدون خطای کنسول |
| وابستگی dev توی production | PASS | `requirements.txt` فقط Django، argon2، dotenv و وابسته‌هاشون؛ بدون Node |
| ریسپانسیو | PASS | ۳۹۰px و ۱۲۸۰px، روشن و تیره، بدون اسکرول افقی |
| حالت‌های بارگذاری و خطا | PASS | اسکلتون، لودر، ارسال‌نشد، قطع اتصال، صفحه‌های ۴۰۰/۴۰۳/۴۰۴/۴۲۹/۵۰۰ |
| بهینه‌سازی تصویر | N/A | تصویر نداریم |

## ۶. زیرساخت (PythonAnywhere)
| مورد | وضعیت | مدرک |
|---|---|---|
| سرور وب / استاتیک | NOT TESTED | روی PA امتحان نشده؛ استاتیک باید از تب Web (مسیر `/static/` به `staticfiles`) سرو بشه |
| HTTPS | NOT TESTED | PA گواهی می‌ده؛ «Force HTTPS» باید روشن بشه |
| متغیرهای محیطی | WARNING | فایل `.env` با دسترسی ۶۰۰ |
| لاگ | WARNING | لاگ امنیتی توی error log هست؛ مانیتورینگ خطا (مثل Sentry) نیست و پیام‌ها هم نباید توی لاگ برن (نمی‌رن) |
| health check | WARNING | آدرس مخصوص نداریم؛ برای پایش، `/accounts/login/` که ۲۰۰ می‌ده کافیه |
| ریستارت | NOT TESTED | PA خودش ریلود می‌کنه؛ بعد از `git pull` باید دستی Reload بزنی |
| سقف CPU | PASS | طبق راهنمای PA، سهمیه‌ی CPU روی وب‌اپ‌ها اعمال نمی‌شه (فقط کنسول و taskها) |

## ۷. مشکلات باقی‌مونده (به ترتیب اهمیت)
1. **پشتیبان‌گیری نیست (FAIL).** پایین، اسکریپتش هست.
2. حذف کاربر پیام‌هاش رو پاک می‌کنه؛ فقط غیرفعال کن.
3. هیچ چیز روی PA واقعی امتحان نشده: HTTPS، `CLIENT_IP_HEADER`، چند worker، استاتیک.
4. Safari/iOS امتحان نشده (کیبورد، فاصله‌ی پایین کامپوزر).
5. دریافت بعد از بیکاری تا ≈۲ثانیه (محدودیت پولینگ).
6. مانیتورینگ خطا نداریم.

## ۸. تغییرات لازم قبل از دیپلوی
- [ ] پشتیبان خودکار (اسکریپت پایین) راه بیفته و **یک بار بازیابی** امتحان بشه.
- [ ] `.env` واقعی: همه‌ی متغیرهای زیر.
- [ ] `ADMIN_URL` تصادفی.
- [ ] «Force HTTPS» روی PA روشن.
- [ ] بعد از دیپلوی: ورود، ثبت‌نام با دعوت، ساخت رمز اتاق، دو مرورگر و ارسال/دریافت، `check --deploy`.

---

# دروازه‌ی دیپلوی

## معماری پیشنهادی
یک وب‌اپ PythonAnywhere (WSGI، `config.wsgi`)، SQLite روی دیسک خود حساب، استاتیک از `staticfiles` با mapping تب Web، HTTPS از PA. بدون Redis، ASGI، Celery و WebSocket. اتاق ۸ نفره با پولینگ ≈۴ درخواست در ثانیه‌ست و روی یک worker هم جا می‌شه (اندازه‌گیری: پولینگ ≈۵ms، CPU ≈۸٪ یک هسته روی ماشین من).

## مشخصات
- Python ≥ ۳٫۱۲ (Django 6.1.2 رو نسخه‌ی پایتون PA پشتیبانی کنه؛ **تأیید نشده**، توی تب Web چک کن).
- حساب Beginner (رایگان) طبق صفحه‌ی PA یک worker و دامنه‌ی `.pythonanywhere.com` داره و باید هر ماه تمدید دستی بشه؛ اگه دامنه‌ی خودت یا ۲ worker می‌خوای، پلن پولی. قیمت و امکانات رو خودت توی صفحه‌ی Plans ببین، چون عوض می‌شه.
- دیسک: کمتر از ۱۰۰MB برای ده‌ها هزار پیام رمزشده.

## متغیرهای محیطی (فقط اسم‌ها؛ مقدار رو خودت بساز)
| نام | مقدار |
|---|---|
| `SECRET_KEY` | تصادفی، ≥۵۰ کاراکتر (`python -c "import secrets; print(secrets.token_urlsafe(60))"`) |
| `DEBUG` | `False` |
| `ALLOWED_HOSTS` | `yourname.pythonanywhere.com` |
| `CSRF_TRUSTED_ORIGINS` | `https://yourname.pythonanywhere.com` |
| `BEHIND_HTTPS_PROXY` | `True` |
| `CLIENT_IP_HEADER` | `HTTP_X_REAL_IP` (بعد از دیپلوی تأیید کن) |
| `ADMIN_URL` | مسیر تصادفی مثل `manage-xxxxxx/` |

## دستورها (کنسول Bash روی PA)
```bash
cd ~ && git clone https://github.com/sepehrkhasto/andarun.git && cd andarun
python3.12 -m venv ~/.virtualenvs/andarun   # بالاترین نسخه‌ی ≥3.12 که PA داره
source ~/.virtualenvs/andarun/bin/activate
pip install -r requirements.txt
cp .env.example .env && chmod 600 .env       # بعد ویرایش با مقدارهای بالا
python manage.py migrate
python manage.py collectstatic --noinput
python manage.py check --deploy
python manage.py createsuperuser             # این حساب مالکِ ساخت رمز اتاقه
python manage.py create_invite               # کد دعوت، فقط یک بار نشون داده می‌شه
```
تب Web: Source code و Working directory = `~/andarun`، Virtualenv = مسیر بالا، فایل WSGI فقط `sys.path` رو به `~/andarun` اضافه کنه و `config.wsgi.application` رو import کنه، Static: `/static/` → `~/andarun/staticfiles`، Force HTTPS روشن، Reload.

## پشتیبان
فقط متن رمزشده داخلشه، پس نگه‌داشتنش از نظر حریم خصوصی کم‌خطره؛ ولی یادت باشه پشتیبان پیام‌های منقضی‌شده رو هم نگه می‌داره، پس چند نسخه‌ی اخیر بسه.
```bash
# Scheduled task روزانه
mkdir -p ~/backups
sqlite3 ~/andarun/db.sqlite3 ".backup '$HOME/backups/db-$(date +%F).sqlite3'"
find ~/backups -name 'db-*.sqlite3' -mtime +7 -delete
```
بازیابی: Web را متوقف کن، `cp ~/backups/db-DATE.sqlite3 ~/andarun/db.sqlite3`، دوباره Reload. **قبل از اولین `migrate` روی دیتابیس واقعی هم یک پشتیبان بگیر.**

## برگشت (rollback)
```bash
cd ~/andarun && git log --oneline -5          # نسخه‌ی سالم قبلی
git checkout <commit-قبلی> && python manage.py collectstatic --noinput   # بعد Reload
```
migration `0002` فقط ایندکس اضافه می‌کنه و با کد قدیمی هم سازگاره؛ برگشت کد نیازی به برگشت دیتابیس نداره.

## منتظر تأییدت می‌مونم
هیچ دستوری روی سرور اجرا نشده. بگو «تأیید» تا قدم‌به‌قدم کنارت باشم.
