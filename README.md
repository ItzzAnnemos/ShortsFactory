# ShortsFactory

A free, local **OpusClip alternative** that runs on your Mac:
- Paste any public YouTube URL
- **Google Gemini (`gemini-3.8-flash` free tier)** analyzes the video directly (with automatic transcript fallback) to extract and rank the most viral short-form moments (`0–100` Virality Score + Hook/Flow/Value/Shareability breakdown + AI reasoning + social captions)
- **`yt-dlp` + `ffmpeg`** cuts and renders 9:16 vertical (`1080x1920`) MP4 clips with optional OpusClip-style burned-in captions
- **Buffer GraphQL API (Free Tier)** lets you queue or schedule clips to up to 3 connected social channels (YouTube Shorts, TikTok, Instagram Reels, etc.)

## Prerequisites

1. **System tools** (`yt-dlp` and `ffmpeg`):
   ```bash
   brew install yt-dlp ffmpeg
   ```
2. **Python 3.9+ virtual environment**:
   ```bash
   python3 -m venv .venv
   source .venv/bin/activate
   pip install -r requirements.txt
   ```

## Free API Keys Setup

You can enter these directly in the **Settings** modal in the web UI (saved locally in `config.json`), or copy `.env.example` to `.env`:

1. **Google Gemini API Key (Free)**:
   - Create one at [Google AI Studio](https://aistudio.google.com/apikey)
   - Free tier includes YouTube URL video understanding (up to 8 hours of public YouTube video/day).
2. **Buffer API Key (Free Tier)**:
   - Connect up to 3 social channels on Buffer's Free plan (10 queued posts per channel at a time, 3,000 API requests/month).
   - Generate an API key in Buffer and paste it in **Settings**.
3. **Public Video Host (for Buffer)**:
   - Buffer's GraphQL API requires a publicly reachable `.mp4` URL when scheduling posts.
   - **Catbox.moe** is enabled by default with zero configuration.
   - **Cloudinary (Free Tier)** is recommended for scheduled posts in the future: create a free account at [Cloudinary](https://cloudinary.com), add an **Unsigned** upload preset, and enter your Cloud Name + Preset in Settings.

## Run

```bash
source .venv/bin/activate
python run.py
```

Then open [http://127.0.0.1:8000](http://127.0.0.1:8000).
