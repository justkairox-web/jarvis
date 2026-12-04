# Jarvis — Phase 1 (text brain)

Text-only assistant with tool-calling and memory, using the Anthropic, xAI Grok or NVIDIA API.

## Run on your computer
```
pip3 install -r requirements.txt
cp .env.example .env          # put your Anthropic API key in .env
python3 main.py               # terminal chat
python3 web.py                # browser chat at http://localhost:8000
```
Tests: `pip3 install -r requirements-dev.txt && python3 -m pytest -q tests`

## Host on Vercel (from a GitHub repo)
Environment variables to set in Vercel (never commit them):
- `JARVIS_PROVIDER` — `anthropic` (default), `xai` (Grok) or `nvidia`
- The key for that provider: `ANTHROPIC_API_KEY`, `XAI_API_KEY` or `NVIDIA_API_KEY`
- `JARVIS_MODEL` — required for `xai` and `nvidia`: copy a model id from console.x.ai or
  build.nvidia.com (pick one that supports tool calling)
- `JARVIS_PASSWORD` — password the chat page asks for (required on Vercel)
- `JARVIS_USER_NAME` — optional, the name shown in the sidebar
- Upstash Redis store connected to the project (adds the database variables)

## Files
- `memory.py` — SQLite memory (local) and Redis memory (Vercel)
- `tools.py` — tools (time, calculator, remember, recall, search_chats); add new ones here
- `notes.py` — turns each chat into a title, keywords and gist that Jarvis can search
- `llm.py` — model clients: Anthropic (default claude-haiku-5-5), plus xAI Grok and NVIDIA through one OpenAI-compatible client
- `agent.py` — system prompt + tool loop (max 5 steps)
- `webapp.py` — request handling + password check, shared by local and Vercel
- `api/chat.py`, `api/history.py`, `api/chats.py`, `api/settings.py` — Vercel functions (must live in `api/`)
- `public/index.html` — the chat page, sidebar and settings
- `public/sw.js`, `public/manifest.webmanifest` — makes it installable as an app (PWA)
- `web.py` / `main.py` — local browser / terminal chat

## Not yet (deliberately)
Voice, wake word, smart home. Don't start these until Phase 1 is solid in daily use.
