# Multi-user AI reply bot (default Heroku worker)

Anyone can turn their own Telegram account into an AI reply assistant without sharing a login
code or session. It uses Telegram's official connected-bot feature, and users can disconnect
the bot in their Telegram settings at any time.

## Deploy on Heroku

1. In @BotFather create a bot and enable **Secretary Mode / Business Mode** in its settings.
2. In MongoDB Atlas create a free M0 cluster and a database user. Under Network Access allow
   `0.0.0.0/0` (Heroku IPs change, so use a strong password).
3. Deploy:

```bash
heroku create
heroku config:set BOT_TOKEN=... MONGODB_URI='mongodb+srv://...' \
  LLM_BASE_URL=... LLM_API_KEY=... LLM_MODEL=... DAILY_LIMIT=100
git push heroku HEAD:main
heroku ps:scale worker=1
```

Run only one worker. Postgres also works: set `DATABASE_URL` instead of `MONGODB_URI`.

## For users

Send the bot /start and /agree, then connect it in Telegram Settings → Chat Automation
(or Business → Chatbots). Send /help for all commands: modes (off, draft, auto), per-chat
rules and notes, drafts, pause, quiet hours, delay, summaries, reminders, translate and more.

Replies are written in the language of the person messaging the user.

## Notes

- Chat content is kept in memory only (last 50 messages per chat) and is lost on restart, so
  /summary, /search and /catchup cover messages seen since the last restart.
- `DAILY_LIMIT` caps AI calls per user per day, because the operator pays for the AI API.
- Business bots can reply only in private chats with a message in the last 24 hours.

The older single-user userbot is still included: `python -m twin` (it needs `TG_SESSION`,
and a different Procfile line).

---

# TG Twin

Aapke apne Telegram account pe chalne wala AI userbot. Aapke style mein reply karta hai, aur raat ko Saved Messages mein batata hai ki aaj kis se kya baat hui.

## Features

| Feature | Command |
|---|---|
| Auto reply aapke style mein | `.mode auto` |
| Draft mode: pehle aapko dikhaye, phir bheje | `.mode draft`, `.ok 3`, `.edit 3 text`, `.no 3` |
| Har insaan ke liye alag mode | `.chat @rahul auto` |
| Apni personality set karo | `.persona 21 saal, Delhi, short Hinglish` |
| Abhi kya kar rahe ho | `.away exam chal rahe hai` |
| Har contact pe private note | `.note @rahul college dost` |
| Aaj ki poori summary | `.summary` |
| Pichle N ghante ki summary | `.summary 6h` |
| Roz automatic summary | `.daily 22:30` |
| Ek chat ka catch-up | `.catchup @rahul` |
| AI se sawaal | `.ask ...` |
| Translate | `.tr english kya haal hai` |
| Saare messages mein search | `.search hotel` |
| Reminders | `.remind 30m call karna`, `.reminders`, `.unremind 2` |
| Raat ko auto ki jagah draft | `.quiet 23-7` |
| Human jaisa delay + typing | `.delay 3 12` |
| Thodi der band | `.pause 2h`, `.resume` |
| Panic button | `.stop` |
| Settings dekho | `.status`, `.help` |

Saare commands sirf **Saved Messages** mein likhne hai.

## Built-in safety

- Default mode `off` hai. Jab tak aap on nahi karte, kisi ko kuch nahi jaata.
- OTP, password, bank, UPI, paise jaise messages pe auto reply nahi hota.
- AI unsure ho to khud jawab dene ke bajay aapko bolta hai.
- Aap khud kisi chat mein likho to bot wahan 10 minute chup rehta hai.
- Ek chat mein max 15 auto replies per hour, uske baad draft.
- Bots, groups aur Telegram ke login-code wale chat (777000) pe reply nahi.
- Forward kiya hua message command ki tarah nahi chalta.

## Setup (5 step)

**1. Telegram API keys.** https://my.telegram.org pe login karo, *API development tools* mein app banao, `api_id` aur `api_hash` lo.

**2. AI key.** Koi bhi OpenAI-compatible API chalega: Gemini, Groq, OpenRouter, ya local Ollama. `.env.example` mein URLs hai. Model ka naam apne provider ke dashboard se lo.

**3. Config.**

```bash
cp .env.example .env
# .env kholo aur values bharo
```

**4. Run.**

Laptop / VPS:

```bash
python3 -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python -m twin
```

Ya Docker:

```bash
docker compose build
docker compose run --rm twin     # pehli baar: phone + code daalo, phir Ctrl+C
docker compose up -d             # ab 24/7
```

Pehli baar phone number, Telegram code aur (agar hai to) 2FA password terminal mein poochega. Session `data/twin.session` mein save ho jaata hai.

**5. Use.** Telegram > Saved Messages:

```
.persona main Aman hoon, short Hinglish mein baat karta hoon, emoji kam
.mode draft
.daily 22:30
```

Kuch din `draft` mein dekho. Replies sahi lage to close dosto pe `.chat @username auto`.

## Heroku deploy

Kharcha: Basic dyno $7/month (+ MongoDB Atlas free M0). Postgres chahiye to `heroku addons:create heroku-postgresql:essential-0` (~$5). Heroku ka free plan nahi hai.

```bash
# 1. Apne computer pe session banao
pip install -r requirements.txt
python -m twin.login

# 2. App, database, config
heroku login
git init && git add . && git commit -m "tg twin"
heroku create my-tg-twin
heroku config:set TG_API_ID=... TG_API_HASH=... TG_SESSION=... \
  LLM_BASE_URL=... LLM_API_KEY=... LLM_MODEL=... TIMEZONE=Asia/Kolkata

# 3. Deploy
git push heroku HEAD:main
heroku ps:scale worker=1
heroku logs --tail
```

- Sirf `worker` chalana hai, `web` dyno nahi.
- Ek `TG_SESSION` ek hi jagah chalao. Laptop aur Heroku dono pe saath chalaya to session invalid ho sakta hai.
- Local ka `twin.db` data apne aap Postgres mein nahi jaata: `.persona`, `.mode` dobara set karo.
- `localhost` wala Ollama Heroku se nahi chalega; hosted AI API use karo.

## Koi aur bhi use karna chahe?

Wo yahi repo clone kare, apna `.env` banaye aur **apne machine pe** login kare. Code same, session sabka alag.

Kisi ka session file ya login code kabhi mat lo aur apna kabhi mat do. Session = poora account bina password ke. Isliye isme "apna session yahan daalo" wala system jaan-bujhkar nahi hai.

## Dhyan do

- `data/` aur `.env` kabhi share ya commit mat karna (`.gitignore` mein already hai).
- Session leak ho jaaye: Telegram > Settings > Devices > us session ko terminate karo.
- Reply aur summary ke liye chat ka text aapke AI provider ko jaata hai. Sensitive filter keyword-based hai, 100% nahi. Fully private chahiye to Ollama use karo.
- Userbots pe Telegram account limit ya ban kar sakta hai, especially zyada automated messages pe ([API Terms](https://core.telegram.org/api/terms)). Strangers pe `auto` mat lagao.

## Project structure

```
twin/
  __main__.py   entry point
  bot.py        auto reply, commands, summary, reminders
  policy.py     sensitive filter, quiet hours, parsing
  prompts.py    AI prompts (yahan edit karke tone badlo)
  llm.py        AI API client
  db.py         SQLite storage
  config.py     .env loading
tests/          57 tests, bina internet ke chalte hai
```

## Development

```bash
pip install -r requirements-dev.txt
ruff check . && mypy twin && pytest
```
