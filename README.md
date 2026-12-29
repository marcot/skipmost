# Skipmost

Follow a few hundred YouTube channels and you end up with more videos than you can watch, behind titles that rarely tell you what is in them. Skipmost helps you decide what is worth your time.

It is a small self-hosted web app that reads the subscriptions from your Google account and shows the latest videos in chronological order. One click turns a video's transcript into a summary with timestamped key points, written by a local model or any OpenAI-compatible API. If the video is worth it, open it on YouTube or save it to one of your playlists.

It runs in a single Docker container on your home network, so you can use it from every device in the house.

> The interface is in English or Italian and follows your browser language. Summaries are written in the language spoken in the video.

## Features

- **Chronological feed** of your real subscriptions, never reordered
- **Summaries on demand**: an overview plus detailed key points, more of them for longer videos, each linked to the right moment
- **Favorite channels**: star a channel and its new videos are summarized automatically
- **To watch**: bookmark the videos you want to go back to, summarize them from there, then turn the whole list into a YouTube playlist or clear it
- **Picked for you**: a mark and a tab for videos from the channels you actually watch, worked out on your server without AI. It learns from the videos you open, summarize, read or save, and older choices fade over time. Importing your YouTube history once, from the account menu, gives it a head start
- **Playlists**: add a video to an existing YouTube playlist, or create a new private one
- **Filters**: combine one of your lists (to watch, picked for you, favorites, summarized, hidden) with one YouTube tab, everything since yesterday or a category, plus search by title or channel
- **Recent uploads**: videos from the last 24 hours
- **New for you**: the latest video of each channel from the last 7 days, until you open it
- **Shorts out of the way**: videos up to 3 minutes stay out of the feed
- **Hide and restore**: hide videos you do not care about, undo on the spot, or get them back later from the *Hidden* tab
- **Pick up where you left off**: watched videos and read summaries are dimmed, and a line marks your last visit
- **Keyboard shortcuts**: `J`/`K` to move, `R` to summarize or read, `S` for the To watch list, `P` for playlists, `H` to hide, `U` to undo. Turn them off in the account menu
- **English and Italian**: the browser language decides, and the IT/EN switch in the header overrides it
- Dark, compact interface for desktop, tablet and phone

## Requirements

- Docker with Compose
- A Google account and a free Google Cloud project
- An OpenAI-compatible LLM endpoint, such as [Ollama](https://ollama.com) or [LM Studio](https://lmstudio.ai)

## Setup

### 1. Create the Google credentials

In the [Google Cloud Console](https://console.cloud.google.com/):

1. Create a project and enable **YouTube Data API v3**.
2. Open **Google Auth Platform** and configure the app with user type **External**.
3. Under **Audience**, add the Google account that holds your subscriptions as a **test user**.
4. Under **Clients**, create an OAuth client of type **TVs and Limited Input devices**. Copy its ID and secret.

While the app is in *Testing* status, Google expires the authorization every 7 days. Skipmost tells you when to reconnect, and your feed and summaries are kept. Publishing the app removes the limit, but Google may first ask for a public home page and privacy policy.

### 2. Configure

```bash
git clone https://github.com/marcot/skipmost.git skipmost
cd skipmost
cp .env.example .env
```

Fill in `GOOGLE_CLIENT_ID` and `GOOGLE_CLIENT_SECRET`, then point the app to your model:

| Provider | `LLM_BASE_URL` | `LLM_MODEL` |
|---|---|---|
| Ollama on the Docker host | `http://host.docker.internal:11434/v1` | a model you have pulled |
| LM Studio on another machine | `http://<host>:1234/v1` | the loaded model |
| [FreeLLMAPI](https://github.com/tashfeenahmed/freellmapi) | `http://<host>:3001/v1` | `auto` |
| OpenAI | `https://api.openai.com/v1` | a model name |

Ollama and LM Studio must accept connections from the network, not only from localhost.

### 3. Run

```bash
mkdir -p data
sudo chown 99:100 data
docker compose up -d --build
```

Open `http://<server>:8080`, press **Get the code** and confirm the code on Google. Google warns that the app is unverified: it is the one you just created.

The container runs as `99:100`, the default user on Unraid.

## Setup with an AI assistant

If you use a coding agent such as Claude Code, Codex or Cursor, open it in an empty folder on the machine that will run the app and paste this prompt.

```text
Set up Skipmost on this machine: https://github.com/marcot/skipmost.git

1. Clone the repository and read README.md, .env.example and docker-compose.yml
   before running anything.
2. Check that Docker and Docker Compose work and that port 8080 is free. If the
   port is taken, suggest another one and set PORT in .env.
3. Ask me which LLM endpoint and model to use (Ollama, LM Studio, FreeLLMAPI,
   OpenAI or another OpenAI-compatible API) and which language I want for the
   summaries. Check that the endpoint is reachable from inside a container.
4. Create .env from .env.example with permissions 600 and fill in everything
   except the secrets.
5. Guide me step by step through the Google Cloud Console: enable YouTube Data
   API v3, configure the consent screen as External, add my account as a test
   user, and create an OAuth client of type "TVs and Limited Input devices".
   I will accept any terms myself.
6. Tell me which file to open so that I can type GOOGLE_CLIENT_ID,
   GOOGLE_CLIENT_SECRET and LLM_API_KEY myself. Do not ask me to paste them in
   the chat, and never print or commit them.
7. Create the data folder owned by 99:100, build the image and start the
   container. Confirm that /healthz returns {"status":"ok"} and that the logs
   show no errors.
8. Give me the address to open and explain how to connect my Google account.

Ask before using sudo or changing anything outside the project folder. Do not
stop or modify other containers, and do not expose the app to the internet: it
has no login.
```

## Configuration

| Variable | Default | Description |
|---|---|---|
| `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET` | | OAuth client credentials |
| `LLM_BASE_URL` | `http://host.docker.internal:11434/v1` | OpenAI-compatible endpoint |
| `LLM_API_KEY` | | Leave empty if the endpoint needs no key |
| `LLM_MODEL` | `auto` | Model name, or several separated by commas in order of preference: when one is busy or fails, the next one is used |
| `LLM_CHUNK_CHARS` | `40000` | Transcript characters per request, roughly 4 per token |
| `PORT` | `8080` | Published port |
| `DATA_PATH` | `./data` | Folder for the SQLite database |
| `ALLOWED_HOSTS` | | Extra host names, comma separated |
| `TZ` | | Time zone used for dates |

`.env.example` sets `LLM_MODEL` to a different starting value.

## How it works

- **Sign-in** uses the OAuth device flow, which needs no public domain or redirect URL.
- **The feed** comes from the YouTube Data API and covers the last 30 days. Each refresh costs about one unit per channel out of 10,000 free units a day, so the interval adapts: every hour up to 200 channels, about every 4 hours with 850.
- **Transcripts** are YouTube captions fetched with [yt-dlp](https://github.com/yt-dlp/yt-dlp). No video is downloaded.
- **Videos longer than about ten minutes** are summarized in parts, so the key points cover them to the end. This takes a few more LLM requests.
- **The queue** handles one video at a time and retries when YouTube or the model is busy.

Built with FastAPI, HTMX and SQLite.

## Privacy and security

- **Do not expose the app to the internet.** It has no login: anyone who can reach it can use it, playlists included. Use a VPN for remote access.
- The `data` folder contains the token for your Google account and, if you import it, your watch history (video, channel and date only). Keep it private, backups included.
- The title, channel name and transcript of each summarized video go to the LLM endpoint you configure. Use a local model to keep them at home.

## Limitations

- YouTube's recommended home feed and Watch Later are not available through its API.
- Videos without captions cannot be summarized.
- Videos up to 3 minutes are left out to skip Shorts, so regular videos that short are missing too.
- yt-dlp is not an official YouTube interface and can break when YouTube changes. To update it:

  ```bash
  uv lock --upgrade-package yt-dlp
  docker compose up -d --build
  ```

## Development

Requires [uv](https://docs.astral.sh/uv/).

```bash
uv sync
uv run pytest
uv run --env-file .env uvicorn app.main:create_app --factory --reload --port 8080
```

## License

[MIT](LICENSE). This project is not affiliated with YouTube or Google.
