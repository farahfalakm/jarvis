# JARVIS — Your Personal Stylist

JARVIS pairs the existing Streamlit styling demo with a FastAPI service and a React editorial app. Gemini powers outfit suggestions and image critiques; ElevenLabs generates Jessica's spoken critique. User accounts and their profile, wardrobe, inspiration pins, saved looks, and generated audio are stored locally in SQLite and the `data/` folder.

## Configuration

The backend reads `GEMINI_API_KEY`, `ELEVENLABS_API_KEY`, and `JESSICA_VOICE_ID` from the existing `.env` file. For outfit photography, optionally add `SERPAPI_KEY` (Pinterest, then Google Images) or `PEXELS_API_KEY`; without either, JARVIS tries public Unsplash search and then a generated editorial image fallback. Keep `.env` private. The app does not print or expose provider keys. No additional authentication secret is needed: random bearer tokens are stored hashed in SQLite.

## Run locally

1. Install Python dependencies: `python -m pip install -r requirements.txt`
2. Start the API from the workspace root: `python -m uvicorn server:app --reload --port 8001`
3. In `frontend/`, install dependencies with `npm install`, then start Vite with `npm run dev`.
4. Open the Vite URL (normally `http://localhost:5173`) and create an account.

The frontend calls the API at `http://localhost:8001` by default; override it with `VITE_API_URL` if needed. FastAPI CORS is limited to the local Vite origins.

## API surface

- `POST /api/auth/register`, `POST /api/auth/login`, and `POST /api/auth/logout` manage local accounts and bearer sessions.
- `POST /api/style-me` generates three budget-validated looks with itemized estimates and retailer search links.
- `GET /api/inspiration/search?q=...` finds portrait outfit images and source links for the Pinterest Inspo board.
- `POST /api/outfit-check` accepts an image and stylist mode, then returns critique data and Jessica's protected MP3 URL.
- `POST /api/assistant/chat` powers Jessica's voice concierge, guided walkthroughs, quick replies, and validated UI actions.
- Authenticated profile, wardrobe, inspiration-pin, and saved-look routes provide user-scoped persistent storage.
- `GET /api/health` is public. All other user data and media routes require `Authorization: Bearer <token>`.

## Existing Streamlit app

The existing UI remains available with `streamlit run app.py`; both interfaces use the shared Gemini and ElevenLabs helpers in `jarvis_ai.py`.

## Visual assets and AI integrations

The campaign hero uses CSS-created editorial/chrome artwork as an explicitly illustrative visual placeholder, not a real garment or generated shopping result. Outfit suggestions and critiques are generated through Gemini; outfit cards and inspiration searches use fetched editorial photos (with a generated-image fallback); retailer links are live search URLs; and Jessica audio is generated through ElevenLabs. Live Call uses the browser Web Speech API and requires microphone permission in a supported browser.

## Local data

SQLite and protected uploaded/generated media are kept in `data/` by default. Set `JARVIS_DATA_DIR` to use another local data directory. Uploaded images are limited to JPEG, PNG, or WebP up to 10 MB.
