# Y Downloader Backend (YouTube ডাউনলোড সার্ভার)

Netlify-তে yt-dlp চলে না, তাই YouTube ডাউনলোডের জন্য এই ছোট সার্ভারটা
**Render-এর ফ্রি প্ল্যানে** বসাতে হবে। Y Downloader ওয়েব অ্যাপ তখন এই
সার্ভার থেকে ভিডিও নামাবে।

> শুধু নিজের বা অনুমতি পাওয়া ভিডিও ডাউনলোড করুন।

## Render-এ বসানোর নিয়ম (ফ্রি)

1. **GitHub-এ কোড তুলুন** — github.com-এ নতুন repository বানান
   (যেমন `y-downloader-backend`), এই ফোল্ডারের সব ফাইল সেখানে upload করুন।
   (GitHub অ্যাকাউন্ট না থাকলে ফ্রি খুলে নিন।)
2. **Render-এ যান** — render.com → **Get Started** → GitHub দিয়ে লগইন করুন।
3. **New +** → **Blueprint** → আপনার `y-downloader-backend` repository বেছে নিন।
   Render নিজেই `render.yaml` পড়ে Docker সার্ভিস বানাবে।
   - Blueprint না পেলে: **New +** → **Web Service** → repository বেছে নিন →
     Runtime: **Docker**, Instance Type: **Free** → **Create Web Service**।
4. ডিপ্লয় শেষ হতে কয়েক মিনিট লাগবে। শেষ হলে উপরে লিংক পাবেন, যেমন:
   `https://y-downloader-backend.onrender.com`
5. লিংকটা খুলে দেখুন — `{"ok":true,...}` দেখালে সার্ভার চলছে।

## Y Downloader অ্যাপে সার্ভার যোগ করুন

দুইভাবে করা যায়, যেকোনো একটা:

- **সহজ:** Y Downloader অ্যাপ খুলুন → নিচে **"YouTube সার্ভার (Backend) সেটিং"**
  খুলুন → Render-এর লিংক বসিয়ে **Save** চাপুন। ব্যস, এখন YouTube লিংক নামবে।
  (এটা আপনার ব্রাউজারেই সেভ থাকে।)
- **স্থায়ী:** Netlify প্যাকেজের `config.js` ফাইলে
  `window.YDL_BACKEND_URL = "https://y-downloader-backend.onrender.com";`
  বসিয়ে আবার Netlify-তে ডিপ্লয় করুন — তখন সবার জন্যই কাজ করবে।

## YouTube কুকি বসানো (bot check এড়াতে)

Render-এর IP ডেটাসেন্টারের বলে YouTube প্রায়ই
"Sign in to confirm you're not a bot" বলে আটকে দেয়। আলাদা খালি Google
অ্যাকাউন্টের cookies.txt বসালে সাধারণত ঠিক হয়ে যায়।

1. কম্পিউটারে Chrome-এ আলাদা অ্যাকাউন্ট দিয়ে youtube.com-এ লগইন করুন,
   "Get cookies.txt LOCALLY" এক্সটেনশন দিয়ে Export করে cookies.txt নামান।
2. ফাইলটা base64 করুন:
   - Linux/Mac: `base64 -w0 cookies.txt`
   - Windows PowerShell:
     `[Convert]::ToBase64String([IO.File]::ReadAllBytes("cookies.txt"))`
3. Render ড্যাশবোর্ডে সার্ভিস → **Environment** → **Add Environment
   Variable**: Key `YT_COOKIES_B64`, Value ওই base64 লেখাটা → Save।
   সার্ভিস নিজে থেকে আবার ডিপ্লয় হবে।
4. সার্ভারের লিংক খুলে দেখুন — `"cookies":true` দেখালে কুকি বসেছে।

বিকল্প: Render-এর **Secret Files**-এ cookies.txt তুলে Environment-এ
`YT_COOKIES_FILE=/etc/secrets/cookies.txt` বসানো যায়।

> ⚠️ কুকি মানে লগইনের চাবি — GitHub-এ কখনো তুলবেন না, মূল চ্যানেলের
> অ্যাকাউন্টের কুকি দেবেন না। কুকির মেয়াদ শেষ হলে (কয়েক সপ্তাহ/মাস)
> আবার Export করে নতুনটা বসাতে হবে।

## PO Token (কুকি ছাড়া চেষ্টা)

Docker ইমেজের ভেতরেই **bgutil PO-token provider** (2.0.2) সাইডকার হিসেবে
চলে (`127.0.0.1:4416`, বাইরে খোলা নয়) আর yt-dlp প্লাগইন সেখান থেকে
proof-of-origin টোকেন নেয়। আলাদা সার্ভিস/সেটিং লাগে না — GitHub-এ নতুন
কোড তুললেই Render আবার ডিপ্লয় করবে। সার্ভারের লিংকে
`"pot_provider":true` দেখালে চালু আছে। বন্ধ করতে চাইলে Environment-এ
`POT_PROVIDER_URL` খালি (`""`) বসান।

> সৎ কথা: PO token থাকলেও ডেটাসেন্টার IP-তে YouTube bot check আটকাতে
> পারে — তখন কুকিও লাগতে পারে। দুটো একসঙ্গে থাকাই সবচেয়ে ভালো।

## সৎ সতর্কতা

- **ফ্রি প্ল্যান ঘুমায়:** ১৫ মিনিট ব্যবহার না হলে সার্ভার ঘুমিয়ে যায়;
  পরের প্রথম ডাউনলোড শুরু হতে ৩০–৬০ সেকেন্ড দেরি হতে পারে।
- **YouTube ব্লক করতে পারে:** Render-এর IP ডেটাসেন্টারের, তাই মাঝে মাঝে
  YouTube "Sign in to confirm you're not a bot" বলে আটকে দিতে পারে।
  তখন কিছুক্ষণ পরে আবার চেষ্টা করুন; সব ভিডিও সবসময় নামবে এমন গ্যারান্টি নেই।
- বড় ভিডিওতে সময় ও মেমরি বেশি লাগে; ফ্রি প্ল্যানে ছোট/মাঝারি ভিডিও ভালো চলে।
  সর্বোচ্চ ফাইল সাইজ `MAX_FILE_MB` (ডিফল্ট 500) দিয়ে বদলানো যায়।

## API

| Endpoint | কাজ |
|---|---|
| `GET /` | সার্ভার চলছে কিনা |
| `GET /api/info?url=<লিংক>` | ভিডিওর নাম, ছবি, দৈর্ঘ্য, কোয়ালিটি তালিকা |
| `GET /api/download?url=<লিংক>&quality=best\|1080\|720\|480\|mp3` | ফাইল ডাউনলোড (streaming) |

## নিজের কম্পিউটারে চালানো (টেস্ট)

```bash
pip install -r requirements.txt   # ffmpeg-ও লাগবে
uvicorn app.main:app --port 8000
# ব্রাউজারে: http://localhost:8000/
```
