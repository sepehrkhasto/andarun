# اندرون

[English](README.md)

اندرون یه چت‌روم گروهی خصوصی و رمزنگاری‌شده برای یه جمع کوچیک از دوستاست، ساخته‌شده با Django. پیام‌ها تو مرورگر رمز می‌شن و سرور فقط متن رمزشده رو نگه می‌داره.

## ویژگی‌ها

- حداکثر ۸ حساب؛ ثبت‌نام فقط با کد دعوت یک‌بارمصرف. هر عضو می‌تونه گروه بسازه، برای دیگران درخواست پیام خصوصی بده و پیام‌های ذخیره‌شده داشته باشه
- رمزنگاری پیام‌ها تو مرورگر با AES-256-GCM؛ کلید هر گروه تصادفیه و برای هر عضو با کلید حسابش قفل می‌شه (رمز مشترک وجود نداره)
- پولینگ به‌جای WebSocket، برای اجرا روی PythonAnywhere با SQLite
- پاک شدن خودکار پیام‌ها بعد از مدتی که مدیر گروه تعیین می‌کنه
- امنیت سخت‌گیرانه: CSP و Trusted Types، محدودیت تعداد تلاش، Argon2id، هدرهای امنیتی

اینکه دقیقاً جلوی چه چیزهایی رو می‌گیره و جلوی چه چیزهایی رو نمی‌تونه بگیره: [SECURITY.md](SECURITY.md).

## نام مستعار

نام کاربری رو بقیه‌ی اعضا و سرور می‌بینن. موقع ثبت‌نام باید تأیید کنی که اسم واقعیت نیست؛ اسم، فامیلی، شماره یا آیدی شبکه‌های دیگه‌ات رو نذار.

## دو رمز

- **رمز حساب:** برای ورود، از ۴ کاراکتر به بالا. به سرور فرستاده می‌شه و سرور هش Argon2 اون رو نگه می‌داره؛ پیام‌ها رو باز نمی‌کنه.
- **رمز کلید حساب:** بار اول بعد از ورود ساخته می‌شه (حداقل ۸ نویسه) و **هیچ‌وقت** به سرور نمی‌رسه. کلید خصوصی‌ات رو قفل می‌کنه و همه‌ی گروه‌ها و پیام‌های خصوصی با اون باز می‌شن. اگه فراموشش کنی راه بازیابی نیست، پس یه رمز بلند و یادآوری‌پذیر بذار.

این دو رو یکی نکن.

## اجرا روی کامپیوتر خودت

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
python -c "import secrets; open('.env','x').write('SECRET_KEY='+secrets.token_urlsafe(50)+chr(10)+'DEBUG=True'+chr(10)+'ALLOWED_HOSTS=localhost,127.0.0.1'+chr(10))"
python manage.py migrate
python manage.py createsuperuser
python manage.py runserver
```

بعد <http://localhost:8000/> رو باز کن، وارد شو و رمز کلید حساب رو بساز.

ساخت کد دعوت:

```powershell
python manage.py create_invite --hours 48
```

تست‌ها:

```powershell
python manage.py test
```

## استقرار روی PythonAnywhere

`yourname` رو با نام کاربریت تو PythonAnywhere عوض کن.

**۱. کد و محیط مجازی** (تو یه Bash console):

```bash
git clone https://github.com/sepehrkhasto/andarun.git
cd andarun
python3.12 -m venv ~/.venvs/andarun
source ~/.venvs/andarun/bin/activate
pip install -r requirements.txt
```

اگه ریپو خصوصیه، `git clone` یه توکن GitHub می‌خواد (Settings → Developer settings → Fine-grained tokens، فقط دسترسی خواندن همین ریپو).

**۲. فایل `.env`:**

```bash
python -c "import secrets; print('SECRET_KEY=' + secrets.token_urlsafe(50))" > .env
cat >> .env <<'END'
DEBUG=False
ALLOWED_HOSTS=yourname.pythonanywhere.com
CSRF_TRUSTED_ORIGINS=https://yourname.pythonanywhere.com
CLIENT_IP_HEADER=HTTP_X_REAL_IP
BEHIND_HTTPS_PROXY=True
END
python -c "import secrets; print('ADMIN_URL=manage-' + secrets.token_hex(6) + '/')" >> .env
chmod 600 .env
```

**۳. دیتابیس و فایل‌های ثابت:**

```bash
python manage.py check --deploy
python manage.py migrate
python manage.py collectstatic --noinput
python manage.py createsuperuser
```

**۴. تب Web:**

- Add a new web app → Manual configuration → همون نسخه‌ی پایتون
- **Virtualenv:** `/home/yourname/.venvs/andarun`
- **Source code:** `/home/yourname/andarun`
- **WSGI configuration file:** محتواش رو کلاً با این عوض کن:

  ```python
  import os, sys
  path = "/home/yourname/andarun"
  if path not in sys.path:
      sys.path.insert(0, path)
  os.environ["DJANGO_SETTINGS_MODULE"] = "config.settings"
  from django.core.wsgi import get_wsgi_application
  application = get_wsgi_application()
  ```

- **Static files:** URL `/static/` → Directory `/home/yourname/andarun/staticfiles`
- **Force HTTPS:** روشن
- دکمه‌ی **Reload**

**۵. پاک‌سازی روزانه** (تب Tasks، یه scheduled task روزانه):

```bash
cd /home/yourname/andarun && /home/yourname/.venvs/andarun/bin/python manage.py purge_messages
```

**۶. بررسی:**

```bash
curl -sI https://yourname.pythonanywhere.com/accounts/login/
```

باید `Strict-Transport-Security` و `Content-Security-Policy` رو تو خروجی ببینی.

**به‌روزرسانی بعدی:**

```bash
cd ~/andarun && git pull && source ~/.venvs/andarun/bin/activate
pip install -r requirements.txt && python manage.py migrate && python manage.py collectstatic --noinput
```

بعد تو تب Web دکمه‌ی Reload رو بزن.

**نکته‌ها:**

- وب‌اپ‌های رایگان PythonAnywhere باید هر سه ماه یه بار با دکمه‌ی «Run until 3 months from today» تمدید بشن.
- PythonAnywhere سرور خارجیه. موقع قطعی اینترنت بین‌المللی در دسترس نیست.
- لاگ امنیتی (ورود، تلاش ناموفق، رسیدن به محدودیت، عوض شدن رمز چت‌روم) تو error log همون وب‌اپ دیده می‌شه.

## کار با چت‌روم

- **مدیر سایت** همون حسابیه که با `createsuperuser` ساختی: کد دعوت می‌سازه، اعضا رو فعال یا غیرفعال می‌کنه و پشتیبان می‌گیره. گروه‌ها رو نمی‌سازه.
- **گروه:** هر عضو می‌تونه گروه بسازه و می‌شه مدیر همون گروه (اعضا، نام، عکس، مدت نگهداری، حذف). فقط کسانی که رمز کلید حساب ساخته‌ن اضافه می‌شن.
- **وقتی کسی رو از گروه برمی‌داری:** کلید گروه برای بقیه عوض می‌شه و پیام‌های قبلی پاک می‌شن. کسی که خودش بیرون بره یا حسابش غیرفعال بشه، کلید قدیمی رو همچنان داره؛ مدیر گروه باید حذفش کنه.
- **پیام خصوصی:** از «افراد» درخواست بده؛ وقتی طرف قبول کنه گفتگو شروع می‌شه.
- چت‌روم با رفرش صفحه، دکمه‌ی «قفل کن» یا ۱۵ دقیقه بی‌کاری قفل می‌شه و باید رمز کلید حساب رو دوباره وارد کنی.
