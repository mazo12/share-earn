# ShareEarn — منصة "شارك الفيديو واربح" / Share-Videos-to-Earn platform

FastAPI + Jinja2 + SQLite **أو** PostgreSQL · عربي (RTL، افتراضي) / English · يعمل كموقع عادي وكـ Telegram Mini App.

طريقتا نشر / Two ways to deploy: **استضافة مجانية Render + Neon (webhook)** أو **VPS (systemd + nginx + bot.py polling)**.

---

## 🇸🇦 بالعربية

### الفكرة
1. الأدمن يضيف حملات فيديو (رفع ملف، رابط MP4، يوتيوب، أو كود embed).
2. المستخدم يسجّل (بريد + كلمة مرور، أو تلقائياً من تيليجرام)، يختار حملة ويحصل على رابط خاص `/v/<code>`.
3. الزائر يفتح الرابط ويشاهد الفيديو في صفحة تحتوي إعلاناتك (أكواد شبكة الإعلانات التي يلصقها الأدمن).
4. كل مشاهدة **صالحة** تضيف للمستخدم: `سعر الـ1000 لفئة الدولة ÷ 1000`.
5. الإحالة: صاحب الدعوة يحصل تلقائياً على X% (افتراضي 10%) من أرباح من دعاه.
6. ربح المنصة = دخل الإعلانات − ما يُدفع للمستخدمين (يظهر في لوحة الأدمن بعد إدخال دخل الإعلانات يدوياً).

### التشغيل محلياً
```bash
cd share_earn
python3.11 -m venv venv && source venv/bin/activate
pip install -r requirements.txt
cp .env.example .env        # عدّل SECRET_KEY و BOT_TOKEN و BASE_URL=http://localhost:8000
# محلياً بدون HTTPS اجعل: SESSION_SAMESITE=lax و SESSION_HTTPS_ONLY=0 و TRUST_PROXY_HEADERS=0
python run.py               # أو: uvicorn app.main:app --reload
```
افتح http://localhost:8000 — ولوحة الأدمن http://localhost:8000/admin

### بيانات الأدمن الافتراضية
- اسم المستخدم: `admin` (أو قيمة `ADMIN_USERNAME`).
- كلمة المرور: إن تركت `ADMIN_PASSWORD` فارغة تُولَّد **كلمة مرور عشوائية** عند أول تشغيل وتُطبع في سجل الخادم (Logs). الـ hash يُحفظ في قاعدة البيانات (لا يعتمد على ملف)، وعلى VPS فقط تُكتب أيضاً في `data/initial_admin.txt`.
- ⚠️ **غيّرها فوراً** من `/admin/password` (واحذف `data/initial_admin.txt` إن وُجد).

### الاختبارات
```bash
pip install -r requirements.txt
python -m pytest -q                                   # SQLite (65 اختباراً)
TEST_DATABASE_URL=postgresql://user:pw@localhost/test python -m pytest -q   # نفس الاختبارات على PostgreSQL
```

### النشر على VPS (Ubuntu) — systemd + nginx + certbot (SQLite + bot.py polling)
```bash
# على الخادم كـ root، من داخل مجلد المشروع:
bash deploy/install.sh example.com
nano /opt/share_earn/.env      # ضع BOT_TOKEN ثم: systemctl restart share_earn
certbot --nginx -d example.com -d www.example.com
```
يدوياً: انسخ المشروع إلى `/opt/share_earn`، أنشئ venv وثبّت المتطلبات، انسخ `deploy/share_earn.service` إلى `/etc/systemd/system/` و `deploy/nginx.conf` إلى `/etc/nginx/sites-available/`، ثم `systemctl enable --now share_earn` و `certbot --nginx`.
- خلف nginx اجعل `TRUST_PROXY_HEADERS=1`. خلف Cloudflare (Proxy) اجعل أيضاً `TRUST_CLOUDFLARE=1` لقراءة الدولة من `CF-IPCountry`.
- استخدم **عامل (worker) واحد** فقط (محدد المعدّل وقفل التحقق في الذاكرة).
- نسخ احتياطي: انسخ `data/app.db` و `data/uploads/` دورياً.

### 🆓 الاستضافة المجانية: Render + Neon
كل شيء (الموقع + البوت) في **خدمة ويب واحدة مجانية** على Render، وقاعدة البيانات PostgreSQL مجانية على Neon. البوت يعمل عبر **Webhook** داخل نفس العملية (لا حاجة لخدمة polling منفصلة).

**1) قاعدة البيانات (Neon)**
1. أنشئ حساباً على https://neon.com ← New Project ← المنطقة **AWS Frankfurt (eu-central-1)** (الأقرب لـ Render Frankfurt).
2. من Connect انسخ **connection string** (يُفضّل نسخة **Pooled** التي يحتوي اسم مضيفها `-pooler`). مثال:
   `postgresql://neondb_owner:xxxx@ep-xxx-pooler.eu-central-1.aws.neon.tech/neondb?sslmode=require`
3. لا تحتاج لإنشاء جداول: التطبيق ينشئها تلقائياً عند أول تشغيل.

**2) الكود على GitHub**
```bash
cd share_earn
git remote add origin https://github.com/<you>/share-earn.git
git push -u origin main
```
(المستودع مُهيّأ و`.gitignore` يستبعد `.env` و `data/` و `*.db`.)

**3) Render**
1. https://render.com ← **New → Blueprint** ← اختر المستودع. سيقرأ `render.yaml` (خطة free، `pip install -r requirements.txt`، تشغيل `uvicorn app.main:app --host 0.0.0.0 --port $PORT`، فحص الصحة `/healthz`، بايثون 3.11 من `.python-version`).
2. سيطلب منك القيم السرية (`sync: false`):
   - `DATABASE_URL` = رابط Neon.
   - `BOT_TOKEN` = توكن @BotFather.
   - `ADMIN_TELEGRAM_IDS` = رقمك في تيليجرام (مثلاً `81918540`).
   - `ADMIN_PASSWORD` = كلمة مرور الأدمن (أو اتركها فارغة لتوليدها؛ ستظهر مرة واحدة في تبويب **Logs**).
   - `SECRET_KEY` و `WEBHOOK_SECRET` تُولَّد تلقائياً.
3. بعد النشر يصبح الرابط `https://<name>.onrender.com`. عند الإقلاع يقوم التطبيق تلقائياً بـ `setWebhook` إلى `https://<name>.onrender.com/tg/webhook/<مسار سري>` مع `secret_token`، ويضبط زر القائمة (Menu Button) ليفتح الـ Mini App.
4. في @BotFather: `/newapp` (أو Bot Settings ← Menu Button) وضع رابط الويب `https://<name>.onrender.com/`.
5. ادخل `/admin` وغيّر كلمة المرور. للتحقق مما يراه الخادم خلف البروكسي: `/admin/debug/request` (IP، الدولة، الإعدادات).
6. نطاق خاص (اختياري): أضفه في Render ثم ضع `PUBLIC_URL=https://yourdomain.com` (يُعاد ضبط الـ webhook تلقائياً عند الإقلاع).

**متغيرات البيئة على Render** (موجودة في `render.yaml`):
| المتغير | القيمة |
|---|---|
| `DATABASE_URL` | رابط Neon (سري) |
| `BOT_TOKEN` | توكن البوت (سري) |
| `ADMIN_TELEGRAM_IDS` | أرقام الأدمن في تيليجرام |
| `ADMIN_PASSWORD` | اختياري (سري) |
| `SECRET_KEY`, `WEBHOOK_SECRET` | تُولَّد تلقائياً |
| `BOT_MODE=webhook` · `STORAGE_EPHEMERAL=1` · `TRUST_PROXY_HEADERS=1` · `TRUST_CLOUDFLARE=1` · `SESSION_HTTPS_ONLY=1` · `SESSION_SAMESITE=none` | ثابتة |
| `PUBLIC_URL` | فقط مع نطاق خاص (الافتراضي `RENDER_EXTERNAL_URL`) |

**ما الذي يتغير على الاستضافة المجانية؟**
- **القرص مؤقت** (يُمسح عند كل إعادة تشغيل/نشر): رفع ملفات الفيديو **معطّل** (`STORAGE_EPHEMERAL=1`) ويظهر تنبيه في نموذج الحملة. استخدم رابط يوتيوب أو رابط MP4 خارجي (Cloudflare R2 / Backblaze B2 / bunny.net…) أو embed. الشعار وصور الحملات المصغّرة تُرفع وتُخزَّن **داخل قاعدة البيانات** (حتى `MAX_IMAGE_KB`، افتراضي 1MB). الإعدادات وأكواد الإعلانات والأدمن كلها في القاعدة أصلاً.
- **الخدمة تنام** بعد ~15 دقيقة بلا زيارات، وأول طلب بعدها يستغرق ~30–60 ثانية (ومنها رسائل البوت: تيليجرام يعيد المحاولة فلا تضيع). لإبقائها مستيقظة يمكنك ضبط مراقب مجاني (مثل UptimeRobot) على `https://<name>.onrender.com/healthz` كل 10 دقائق — 750 ساعة مجانية شهرياً تكفي خدمة واحدة طوال الشهر. `/healthz` لا يلمس قاعدة البيانات فتبقى Neon قادرة على النوم.
- **إشعارات السحب**: تُرسل للأدمن فوراً من نفس العملية بعد كل طلب سحب، وتُجرى مراجعة واحدة عند الإقلاع (مؤشر محمي بـ compare-and-swap فلا تكرار).
- **الدولة**: من `CF-IPCountry` (Render خلف Cloudflare)، وإلا من ip-api مع تخزين النتيجة في القاعدة 7 أيام.
- **عملية واحدة**: محدد المعدل والأقفال في الذاكرة — مناسب لنسخة واحدة (الخطة المجانية نسخة واحدة).
- Neon المجانية: 100 CU-hour شهرياً و 1GB تخزين، وتنام بعد 5 دقائق خمول وتستيقظ خلال أجزاء من الثانية.
- لا تشغّل `bot.py` (polling) بنفس التوكن أثناء عمل Render (يحذف الـ webhook).

### إعداده كـ Telegram Mini App
1. في @BotFather: `/newbot` ← احصل على التوكن وضعه في `BOT_TOKEN` داخل `.env`.
2. `/newapp` ← اختر البوت، أدخل العنوان والوصف والصورة، وضع رابط الويب `https://example.com/` ثم اختر اسماً قصيراً (short name) مثل `earn`.
3. `/mybots` ← البوت ← Bot Settings ← **Menu Button** ← ضع `https://example.com/` ونصاً مثل "ابدأ الربح".
4. في الأدمن ← Settings: ضع اسم البوت (بدون @) والاسم القصير للتطبيق، ليظهر رابط إحالة تيليجرام: `https://t.me/<bot>/<short>?startapp=ref_<code>`.
5. لعمل التطبيق داخل Telegram Web (iframe) يجب HTTPS مع `SESSION_SAMESITE=none` و `SESSION_HTTPS_ONLY=1` (القيم الافتراضية في `.env.example`).
- عند فتح التطبيق داخل تيليجرام، يُرسَل `initData` ويتحقق الخادم من توقيع HMAC بـ `BOT_TOKEN` ثم يسجّل الدخول أو ينشئ الحساب تلقائياً (مع ربط الإحالة من `start_param`).

### الأدمن عبر تيليجرام + البوت (bot.py)
- `ADMIN_TELEGRAM_IDS` في `.env` (قائمة مفصولة بفواصل، القيمة الحالية `81918540`): أي مستخدم تيليجرام في هذه القائمة يفتح الـ Mini App يصبح أدمن تلقائياً ويفتح `/admin` بدون كلمة مرور (بعد التحقق من توقيع initData). يُنشأ له حساب أدمن باسم `tg_<id>`.
- لإزالة أدمن تيليجرام: احذف رقمه من `.env` وأعد التشغيل، واحذف حساب `tg_<id>` من `/admin/admins` لإنهاء جلساته.
- على Render (webhook) البوت يعمل داخل تطبيق الويب ولا تحتاج `bot.py`. على VPS: `python bot.py` (نفس `.env` وقاعدة البيانات، واجعل `BOT_MODE=off`). `/start` يعرض زر WebApp يفتح `WEBAPP_URL`، و `/start <code>` أو `ref_<code>` يمرر الإحالة للمنصة (`?ref=`)، ويُرسل لكل أدمن في `ADMIN_TELEGRAM_IDS` إشعاراً بكل طلب سحب جديد (يفحص القاعدة كل `BOT_POLL_SECONDS` ثانية). رابط الإحالة عبر البوت: `https://t.me/<bot>?start=<code>`.
- على الخادم: `deploy/share_earn_bot.service` (يفعّله `install.sh` تلقائياً بعد وضع `BOT_TOKEN`). يجب أن يضغط الأدمن `/start` في البوت مرة واحدة ليستقبل الإشعارات.

### ⚠️ الأسعار — مهم جداً
القيم الافتراضية للفئات حسب المواصفات هي **$30 / $10 / $5 لكل 1000 مشاهدة**، وهي أعلى بكثير مما تدفعه شبكات الإعلانات فعلياً لهذا النوع من الزيارات (غالباً $0.3–$3 لكل 1000). **ننصح بشدة بتخفيضها إلى حوالي $3 / $1.5 / $0.5** من `/admin/tiers` قبل الإطلاق، وإلا ستخسر المنصة المال. راقب "Est. platform profit" في لوحة الأدمن.

### مكافحة الاحتيال (ملخص)
- توكن موقّع لمرة واحدة يصدر عند فتح الصفحة؛ لا تُحتسب المشاهدة إلا بعد مرور N ثانية (افتراضي 15) يقيسها **الخادم**.
- تفرد: مشاهدة واحدة لكل رابط لكل IP **أو** لكل جهاز (كوكي `_vfp` + بصمة خفيفة) خلال 24 ساعة.
- حد يومي لكل رابط ولكل IP، منع مشاهدة صاحب الرابط (الجلسة، آخر IP، الجهاز)، فلترة البوتات بالـ User-Agent، توكن يجب أن يكتمل من نفس الـ IP.
- اختياري: حظر مراكز البيانات/VPN (رؤوس proxy، سلسلة X-Forwarded-For، ip-api `hosting/proxy`، كلمات ASN).
- كل رفض يُسجَّل في سجل الاحتيال، والأدمن يستطيع خصم مشاهدات مقبولة (فردياً أو حسب IP) مع عكس أرباح الإحالة.

---

## 🇬🇧 English

### Model
Admin creates video campaigns → users sign up (email/password or Telegram Mini App auto-login) → each user gets a personal link `/v/<code>` per campaign → visitors watch the video on a page carrying your ad-network code → each **valid** view credits `tier_rate_per_1000 / 1000` → referrers automatically get X% (default 10%) of their invitees' earnings → platform profit = ad revenue − payouts.

### Run locally
```bash
cd share_earn
python3.11 -m venv venv && source venv/bin/activate
pip install -r requirements.txt
cp .env.example .env   # set SECRET_KEY, BOT_TOKEN, BASE_URL=http://localhost:8000
# local http: SESSION_SAMESITE=lax, SESSION_HTTPS_ONLY=0, TRUST_PROXY_HEADERS=0
python run.py          # or: uvicorn app.main:app --reload
```
Site: http://localhost:8000 · Admin: http://localhost:8000/admin

### Default admin credentials
- Username `admin` (or `ADMIN_USERNAME`).
- Password: if `ADMIN_PASSWORD` is empty, a **random password is generated on first start** and printed to the server log (Render: **Logs** tab). Its bcrypt hash is stored in the database (the source of truth); on a persistent disk (VPS) it is also written to `data/initial_admin.txt` (chmod 600).
- **Change it immediately** at `/admin/password` (and delete `data/initial_admin.txt` if present).

### Tests
```bash
python -m pytest -q                                                       # 65 tests on SQLite
TEST_DATABASE_URL=postgresql://user:pw@localhost/testdb python -m pytest -q   # same suite on PostgreSQL
```

### Deploy on a Linux VPS (systemd + nginx + certbot; SQLite + bot.py polling)
```bash
sudo bash deploy/install.sh example.com     # installs deps, venv, systemd unit, nginx site
sudo nano /opt/share_earn/.env              # set BOT_TOKEN, then: sudo systemctl restart share_earn
sudo certbot --nginx -d example.com -d www.example.com
```
Files: `deploy/share_earn.service`, `deploy/nginx.conf`, `deploy/install.sh`.
Behind nginx keep `TRUST_PROXY_HEADERS=1`; behind Cloudflare proxy also set `TRUST_CLOUDFLARE=1` (country from `CF-IPCountry`). Run **one worker** (in-process rate limiter + validation lock). Back up `data/app.db` and `data/uploads/`.

### 🆓 Free hosting: Render + Neon
One **free Render web service** runs the site *and* the Telegram bot (via **webhook**, inside the same process — no polling worker); data lives in a **free Neon PostgreSQL**.

**1) Neon** — https://neon.com → New Project → region **AWS Frankfurt (eu-central-1)** (next to Render Frankfurt) → Connect → copy the connection string, preferably the **pooled** one (host contains `-pooler`):
`postgresql://neondb_owner:xxxx@ep-xxx-pooler.eu-central-1.aws.neon.tech/neondb?sslmode=require`.
Tables are created automatically on first boot. `postgres://` / `postgresql://` are both accepted (normalized to `postgresql+psycopg://`, `sslmode=require` added for remote hosts; prepared statements are disabled so the PgBouncer pooler works).

**2) GitHub** — the repo is already initialised and committed:
```bash
git remote add origin https://github.com/<you>/share-earn.git && git push -u origin main
```

**3) Render** — https://render.com → **New → Blueprint** → select the repo. `render.yaml` defines: free plan, build `pip install -r requirements.txt`, start `uvicorn app.main:app --host 0.0.0.0 --port $PORT --proxy-headers --forwarded-allow-ips="*"`, health check `/healthz`, Python 3.11 via `.python-version`. You'll be prompted for the `sync: false` secrets:

| Env var | Value |
|---|---|
| `DATABASE_URL` | Neon connection string (secret) |
| `BOT_TOKEN` | @BotFather token (secret) |
| `ADMIN_TELEGRAM_IDS` | your numeric Telegram id(s), comma-separated |
| `ADMIN_PASSWORD` | optional (secret); empty → generated, shown once in Logs |
| `SECRET_KEY`, `WEBHOOK_SECRET` | `generateValue: true` (Render generates them) |
| `BOT_MODE=webhook`, `STORAGE_EPHEMERAL=1`, `TRUST_PROXY_HEADERS=1`, `TRUST_CLOUDFLARE=1`, `SESSION_HTTPS_ONLY=1`, `SESSION_SAMESITE=none`, `ENV=production`, `IP_LOOKUP=1`, `RATE_LIMIT=1`, `ADMIN_USERNAME=admin`, `DB_POOL_SIZE=3`, `DB_MAX_OVERFLOW=2` | fixed values in `render.yaml` |
| `PUBLIC_URL` | only for a custom domain (defaults to Render's `RENDER_EXTERNAL_URL`) |
| optional | `WEBHOOK_PATH_SECRET`, `WITHDRAW_SWEEP_SECONDS` (0), `MAX_IMAGE_KB` (1024), `DB_SSLMODE` (require) |

On boot the app calls `setWebhook(PUBLIC_URL/tg/webhook/<path secret>, secret_token=WEBHOOK_SECRET, allowed_updates=["message"])` and sets the chat **menu button** to the Mini App (`WEBAPP_URL`, default `PUBLIC_URL`). The endpoint returns 404 for a wrong path and 403 unless `X-Telegram-Bot-Api-Secret-Token` matches. Then in @BotFather set the Mini App URL (`/newapp` or Menu Button) to `https://<name>.onrender.com/`, open `/admin`, change the password, and check `/admin/debug/request` to see the IP/country/scheme the app detects behind Render's proxy.

**Free-tier behaviour**
- **Ephemeral disk**: video *file* upload is disabled (`STORAGE_EPHEMERAL=1`, the campaign form shows a note); use YouTube, an external MP4 URL (R2/B2/bunny.net…) or an embed. Logo and thumbnail uploads are stored **in the database** (`media_files`, served at `/m/<key>`, ≤ `MAX_IMAGE_KB`). Settings, ad codes, tiers and admins were already DB-backed.
- **Sleeps after ~15 min idle**; the first request then takes ~30–60 s. Telegram retries webhook deliveries, so `/start` is answered once the instance wakes. Optional: an external uptime monitor hitting `/healthz` every 10 min keeps it awake (750 free instance-hours/month ≈ one service 24/7). `/healthz` doesn't touch the DB (`/healthz?db=1` does), so Neon can still scale to zero.
- **Withdrawal alerts**: sent to `ADMIN_TELEGRAM_IDS` right after each request from the web process, plus one sweep at boot; the cursor is advanced with a compare-and-swap UPDATE so nothing is sent twice. `WITHDRAW_SWEEP_SECONDS>0` adds a periodic sweep (costs Neon compute).
- **Client IP / country**: Render is behind Cloudflare → `CF-Connecting-IP` and `CF-IPCountry` (Cloudflare overwrites client-sent values); otherwise ip-api.com with a 7-day DB cache. Render's normal `X-Forwarded-For` chain (`client, cf-edge, 10.x`) is not flagged as a proxy chain.
- **Cookies**: `Secure` + `SameSite=None` so the Mini App works inside web.telegram.org.
- **Single instance**: rate limiter and the view-validation lock are in memory (fine: the free plan is one instance).
- Neon free: 100 CU-hours/month, 1 GB storage, scales to zero after 5 min idle (wakes in a few hundred ms).
- Don't run `bot.py` (polling) with the same token while Render is live: it deletes the webhook.

### Telegram Mini App via BotFather
1. `/newbot` → put the token in `BOT_TOKEN`.
2. `/newapp` → pick the bot, title/description/photo, Web App URL `https://example.com/`, short name e.g. `earn`.
3. `/mybots` → your bot → Bot Settings → **Menu Button** → URL `https://example.com/`, label "Start earning".
4. Admin → Settings: bot username (no @) and app short name → users see a Telegram referral link `https://t.me/<bot>/<short>?startapp=ref_<code>`.
5. Telegram Web loads Mini Apps in an iframe, so use HTTPS with `SESSION_SAMESITE=none` + `SESSION_HTTPS_ONLY=1` (defaults in `.env.example`).
The page loads `telegram-web-app.js`; when `initData` is present it POSTs it to `/auth/telegram`, the server verifies the HMAC-SHA256 signature with `BOT_TOKEN` (and `auth_date` freshness) and logs in / registers the user, attaching a referrer from `start_param`.

### Telegram admins + bot (bot.py)
- `ADMIN_TELEGRAM_IDS` in `.env` (comma-separated; currently `81918540`, also in `.env.example`, so `install.sh` writes it into the generated `.env`). A Mini App user whose verified Telegram ID is listed gets an admin session automatically and can open `/admin` with no password (admin row `tg_<id>`, super admin, unusable random password). To revoke: remove the ID from `.env`, restart, and delete `tg_<id>` in `/admin/admins` to end existing sessions.
- On Render the bot runs inside the web app via webhook (no `bot.py`). On a VPS: `python bot.py` (aiogram 3 long polling, same `.env` + database, keep `BOT_MODE=off` for the web app): `/start` shows a WebApp button opening `WEBAPP_URL` and sets the chat menu button; `/start <code>` / `ref_<code>` passes the referral to the Mini App as `?ref=<code>` (attached on Telegram registration); every new withdrawal request is pushed to each ID in `ADMIN_TELEGRAM_IDS` (DB poll every `BOT_POLL_SECONDS`, cursor stored in settings, old requests not replayed). Bot referral link: `https://t.me/<bot>?start=<code>`.
- systemd: `deploy/share_earn_bot.service` (enabled by `install.sh` once `BOT_TOKEN` is set). Each admin must press /start in the bot once, or Telegram won't let it message them.

### ⚠️ Rates
Spec defaults are **$30 / $10 / $5 per 1000 views**. Real ad revenue for this traffic is usually far lower (≈ $0.3–$3 CPM). **Lower them to about $3 / $1.5 / $0.5** in `/admin/tiers` before launch and enter real network revenue in `/admin/revenue` to watch the profit figure.

### Anti-fraud
Signed one-time view token issued on page load; server-measured minimum watch time (default 15 s); uniqueness per link per IP **or** device cookie (+ client fingerprint) in 24 h; daily caps per link and per IP; self-view blocking (owner session, owner's last IP, owner's device cookie); bot user-agent filter; token must complete from the issuing IP; optional datacenter/VPN block (proxy headers, XFF chain, ip-api `hosting`/`proxy`, ASN keywords); country from `CF-IPCountry` or cached ip-api lookup; every rejection logged in the fraud log; admin can deduct views individually or per IP (owner + referral earnings reversed). Endpoints are rate-limited.

### Money & security
Money is integer micro-dollars (`1 USD = 1_000_000`), parsed with `Decimal`, never float. Balance changes are single atomic `UPDATE … SET balance = balance + x` statements with a ledger row (`transactions`); withdrawals debit with `WHERE balance >= amount`; approve/reject are guarded by `WHERE status='pending'` (no double refunds). bcrypt passwords, signed session cookies (itsdangerous), CSRF tokens on every form/JSON POST, session-fixation reset on login, password change invalidates other sessions, banning logs a user out.

### Project layout
```
app/
  main.py          app factory, middleware (sessions, maintenance, headers), /healthz, /m/<key>
  config.py        .env settings + DATABASE_URL normalisation + Render defaults
  db.py            engine/session (SQLite or PostgreSQL/psycopg), sum_int()
  telegram_bot.py  aiogram dispatcher/handlers, webhook setup, withdrawal alerts (both modes)
  models.py        SQLAlchemy models      money.py   micro-dollar helpers
  security.py      bcrypt, CSRF, Telegram initData HMAC, signed tokens, rate limiter, client IP
  i18n.py          Arabic/English strings web.py     render(), auth dependencies, flash
  routers/         public.py auth.py user.py watch.py admin.py tg_webhook.py
  services/        views.py (anti-fraud + crediting) ledger.py geo.py settings.py seed.py users.py
  templates/       base + user/ + admin/ Jinja2 templates
  static/          css/app.css  js/app.js  js/watch.js
tests/             pytest suite
bot.py             polling runner for VPS (same handlers as the webhook)
deploy/            systemd units (web + bot), nginx site, install.sh
render.yaml        Render Blueprint (free web service)   .python-version  3.11
```

### Limitations
- Admin panel UI is English only (user side is bilingual).
- Rate limiter / validation lock are in-memory: run a single uvicorn worker (or swap in Redis).
- Watch-time is enforced server-side by elapsed time since the token was issued; the server cannot prove the video actually played (no ad-network/player callbacks).
- VPN detection is heuristic; ip-api free tier is HTTP-only and limited to 45 req/min (results cached 7 days). For serious traffic use Cloudflare or a paid IP-intel API.
- Payouts are manual: admin sends USDT/TON and pastes the tx hash (no on-chain automation).
- SQLite for a single server, PostgreSQL via `DATABASE_URL` (tested on PostgreSQL 16). Tables are created with `create_all`; there are no Alembic migrations, and existing SQLite data is not migrated to Postgres automatically.
- Free hosting: no video file uploads (ephemeral disk), cold starts after idle, one instance only.
