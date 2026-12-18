# Multi-user bot (default Heroku worker)

Log bina OTP ya session diye apna account jodte hain (Telegram connected bot).

1. @BotFather mein bot banao, uski settings mein **Secretary Mode / Business Mode** on karo.
2. MongoDB Atlas mein free (M0) cluster banao, user/password banao. **Network Access mein `0.0.0.0/0` allow karo** (Heroku ka IP fix nahi hota, isliye password mazboot rakho).
3. `heroku create` phir `heroku config:set MONGODB_URI='mongodb+srv://...' BOT_TOKEN=... LLM_BASE_URL=... LLM_API_KEY=... LLM_MODEL=...`
4. `git push heroku HEAD:main && heroku ps:scale worker=1`

User: bot ko /start, /agree, phir Settings > Chat Automation (ya Business > Chatbots) mein bot jodo.

Drafts aur chat context memory mein hain, restart par mit jaate hain. Sirf ek worker chalao.

Purana single-user userbot: `python -m twin` (Procfile badalna hoga; neeche ke Heroku steps usi ke liye hain).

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
