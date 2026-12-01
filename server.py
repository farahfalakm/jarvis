import base64
import binascii
import hashlib
import hmac
import io
import json
import logging
import os
import re
import secrets
import sqlite3
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager, contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional
from urllib.parse import quote_plus, urlparse

import httpx
from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, Query, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from PIL import Image, UnidentifiedImageError

from jarvis_ai import generate_jessica_audio, generate_text


ROOT_DIR = Path(__file__).resolve().parent
DATA_DIR = Path(os.getenv("JARVIS_DATA_DIR", str(ROOT_DIR / "data"))).resolve()
UPLOAD_DIR = DATA_DIR / "media"
DATABASE_PATH = DATA_DIR / "jarvis.sqlite3"
MAX_UPLOAD_BYTES = 10 * 1024 * 1024
SESSION_DAYS = 30
DEFAULT_PROFILE = {
    "city": "Chennai, IN",
    "weather": "Hot and humid",
    "fit_preferences": "Prefer structured tops and wide-leg bottoms",
    "style_preferences": "",
    "sizes": "",
    "preferred_occasion": "",
    "preferred_aesthetic": "",
    "budget_inr": 2500,
}
ASSISTANT_TABS = {"home", "style", "check", "inspo", "wardrobe", "saved", "profile"}
SHOP_SEARCH_URLS = {
    "Myntra": "https://www.myntra.com/search?q={query}",
    "Ajio": "https://www.ajio.com/search/?text={query}",
    "Savana": "https://www.savana.com/search?q={query}",
    "Zara": "https://www.zara.com/in/en/search?searchTerm={query}",
    "H&M": "https://www2.hm.com/en_in/search-results.html?q={query}",
}


class RegisterRequest(BaseModel):
    email: str
    password: str = Field(min_length=8, max_length=128)


class LoginRequest(BaseModel):
    email: str
    password: str


class ProfileUpdate(BaseModel):
    city: Optional[str] = None
    weather: Optional[str] = None
    fit_preferences: Optional[str] = None
    style_preferences: Optional[str] = None
    sizes: Optional[str] = None
    preferred_occasion: Optional[str] = None
    preferred_aesthetic: Optional[str] = None
    budget_inr: Optional[int] = Field(default=None, ge=500, le=50000)


class AssistantHistoryMessage(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(max_length=1000)


class AssistantChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=2000)
    current_tab: Literal["home", "style", "check", "inspo", "wardrobe", "saved", "profile"]
    user_profile: Dict[str, Any] = Field(default_factory=dict)
    chat_history: List[AssistantHistoryMessage] = Field(default_factory=list, max_length=20)
    image_base64: Optional[str] = Field(default=None, max_length=14_000_000)
    narrate_only: bool = False
    result_context: Optional[Dict[str, Any]] = None


class StyleRequest(BaseModel):
    occasion: str = Field(min_length=1, max_length=100)
    aesthetic: str = Field(min_length=1, max_length=100)
    budget_inr: int = Field(ge=500, le=50000)
    city: str = Field(default="Chennai, IN", max_length=100)
    weather: str = Field(default="Hot and humid", max_length=100)
    preferences: Optional[str] = Field(default=None, max_length=1000)


class SavedLookRequest(BaseModel):
    title: str = Field(min_length=1, max_length=120)
    look: Dict[str, Any]


class SavedLookUpdate(BaseModel):
    title: Optional[str] = Field(default=None, min_length=1, max_length=120)
    look: Optional[Dict[str, Any]] = None


class WardrobeUpdate(BaseModel):
    name: Optional[str] = Field(default=None, min_length=1, max_length=120)
    category: Optional[str] = Field(default=None, max_length=80)
    color: Optional[str] = Field(default=None, max_length=80)
    notes: Optional[str] = Field(default=None, max_length=1000)


class InspirationUpdate(BaseModel):
    title: Optional[str] = Field(default=None, min_length=1, max_length=120)
    source_url: Optional[str] = Field(default=None, max_length=2000)
    notes: Optional[str] = Field(default=None, max_length=1000)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    init_db()
    yield


app = FastAPI(title="JARVIS — Your Personal Stylist", version="1.0.0", lifespan=lifespan)
logger = logging.getLogger("jarvis.api")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@contextmanager
def database():
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(DATABASE_PATH)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    try:
        yield connection
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def init_db():
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    with database() as connection:
        connection.executescript(
            """
            CREATE TABLE IF NOT EXISTS users (
                id TEXT PRIMARY KEY,
                email TEXT NOT NULL UNIQUE COLLATE NOCASE,
                password_hash TEXT NOT NULL,
                profile_json TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS sessions (
                token_hash TEXT PRIMARY KEY,
                user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                expires_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS media (
                id TEXT PRIMARY KEY,
                user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                file_path TEXT NOT NULL,
                mime_type TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS wardrobe (
                id TEXT PRIMARY KEY,
                user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                name TEXT NOT NULL,
                category TEXT NOT NULL DEFAULT '',
                color TEXT NOT NULL DEFAULT '',
                notes TEXT NOT NULL DEFAULT '',
                image_id TEXT REFERENCES media(id),
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS inspiration_pins (
                id TEXT PRIMARY KEY,
                user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                title TEXT NOT NULL,
                source_url TEXT NOT NULL DEFAULT '',
                notes TEXT NOT NULL DEFAULT '',
                image_id TEXT REFERENCES media(id),
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS saved_looks (
                id TEXT PRIMARY KEY,
                user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                title TEXT NOT NULL,
                look_json TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS sessions_user_idx ON sessions(user_id);
            CREATE INDEX IF NOT EXISTS media_user_idx ON media(user_id);
            CREATE INDEX IF NOT EXISTS wardrobe_user_idx ON wardrobe(user_id);
            CREATE INDEX IF NOT EXISTS pins_user_idx ON inspiration_pins(user_id);
            CREATE INDEX IF NOT EXISTS saved_looks_user_idx ON saved_looks(user_id);
            """
        )


def now_utc():
    return datetime.now(timezone.utc).isoformat()


def is_http_url(value: str):
    parsed = urlparse(value)
    return parsed.scheme in {"http", "https"} and bool(parsed.netloc)


def hash_password(password: str, salt: Optional[bytes] = None) -> str:
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, 310000)
    return f"{salt.hex()}:{digest.hex()}"


def verify_password(password: str, encoded: str) -> bool:
    salt_hex, digest_hex = encoded.split(":", 1)
    candidate = hash_password(password, bytes.fromhex(salt_hex)).split(":", 1)[1]
    return hmac.compare_digest(candidate, digest_hex)


def create_session(user_id: str):
    token = secrets.token_urlsafe(32)
    expires_at = datetime.now(timezone.utc) + timedelta(days=SESSION_DAYS)
    token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
    with database() as connection:
        connection.execute(
            "INSERT INTO sessions (token_hash, user_id, expires_at) VALUES (?, ?, ?)",
            (token_hash, user_id, expires_at.isoformat()),
        )
    return token, expires_at.isoformat()


def current_user(authorization: Optional[str] = Header(default=None)):
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="A valid bearer token is required.")
    token = authorization[7:].strip()
    token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
    with database() as connection:
        row = connection.execute(
            """SELECT users.id, users.email
               FROM sessions JOIN users ON users.id = sessions.user_id
               WHERE sessions.token_hash = ? AND sessions.expires_at > ?""",
            (token_hash, now_utc()),
        ).fetchone()
    if not row:
        raise HTTPException(status_code=401, detail="Session is invalid or expired.")
    return {"id": row["id"], "email": row["email"]}


def ensure_user_owns(user_id: str, table: str, record_id: str):
    allowed_tables = {"wardrobe", "inspiration_pins", "saved_looks"}
    if table not in allowed_tables:
        raise ValueError("Unsupported ownership table.")
    with database() as connection:
        row = connection.execute(
            f"SELECT id FROM {table} WHERE id = ? AND user_id = ?",
            (record_id, user_id),
        ).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Item not found.")


def parse_model_json(text: str):
    content = text.strip()
    if content.startswith("```"):
        content = re.sub(r"^```(?:json)?\s*|\s*```$", "", content, flags=re.IGNORECASE)
    try:
        return json.loads(content)
    except json.JSONDecodeError:
        start = content.find("{")
        end = content.rfind("}")
        if start >= 0 and end > start:
            try:
                return json.loads(content[start : end + 1])
            except json.JSONDecodeError as error:
                raise HTTPException(status_code=502, detail="AI returned invalid structured data.") from error
        raise HTTPException(status_code=502, detail="AI returned invalid structured data.")


def profile_for(user_id: str):
    with database() as connection:
        row = connection.execute("SELECT profile_json FROM users WHERE id = ?", (user_id,)).fetchone()
    return {**DEFAULT_PROFILE, **json.loads(row["profile_json"])}


def decode_assistant_image(encoded_image: Optional[str]):
    if not encoded_image:
        return None
    mime_type = None
    payload = encoded_image
    if encoded_image.startswith("data:"):
        header, separator, payload = encoded_image.partition(",")
        if not separator:
            raise HTTPException(status_code=422, detail="Image data URL is malformed.")
        mime_type = header[5:].split(";", 1)[0].lower()
        if mime_type not in {"image/jpeg", "image/png", "image/webp"}:
            raise HTTPException(status_code=415, detail="Attach a JPEG, PNG, or WebP image.")
    try:
        content = base64.b64decode(payload, validate=True)
    except (binascii.Error, ValueError) as error:
        raise HTTPException(status_code=422, detail="Image data is not valid base64.") from error
    if not content or len(content) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="Attached image must be no larger than 10 MB.")
    try:
        image = Image.open(io.BytesIO(content))
        if image.width * image.height > 40_000_000:
            raise HTTPException(status_code=413, detail="Attached image dimensions are too large.")
        image.verify()
        image = Image.open(io.BytesIO(content)).convert("RGB")
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as error:
        raise HTTPException(status_code=400, detail="The attached file is not a valid image.") from error
    return image


def normalize_assistant_action(raw_action: Any):
    empty_params = {"occasion": None, "aesthetic": None, "budget": None, "location": None}
    allowed_types = {"NONE", "NAVIGATE", "AUTO_STYLE_ME", "PROMPT_UPLOAD", "UPDATE_PROFILE"}
    if not isinstance(raw_action, dict) or raw_action.get("type") not in allowed_types:
        return {"type": "NONE", "target_tab": None, "params": empty_params}
    action_type = raw_action["type"]
    if action_type == "NONE":
        return {"type": "NONE", "target_tab": None, "params": empty_params}
    default_tab = {
        "AUTO_STYLE_ME": "style",
        "PROMPT_UPLOAD": "check",
        "UPDATE_PROFILE": "profile",
    }.get(action_type)
    target_tab = raw_action.get("target_tab") or default_tab
    if target_tab not in ASSISTANT_TABS:
        return {"type": "NONE", "target_tab": None, "params": empty_params}
    if default_tab:
        target_tab = default_tab

    raw_params = raw_action.get("params")
    raw_params = raw_params if isinstance(raw_params, dict) else {}
    params = dict(empty_params)
    for key in ("occasion", "aesthetic", "location"):
        value = raw_params.get(key)
        if isinstance(value, str) and value.strip():
            params[key] = value.strip()[:120]
    budget = raw_params.get("budget")
    if isinstance(budget, int) and not isinstance(budget, bool) and 500 <= budget <= 50000:
        params["budget"] = budget
    return {"type": action_type, "target_tab": target_tab, "params": params}


def normalize_quick_replies(raw_replies):
    if isinstance(raw_replies, list):
        replies = [
            item.strip()
            for item in raw_replies
            if isinstance(item, str) and item.strip() and len(item.split()) <= 7 and len(item) <= 48
        ][:3]
        if len(replies) >= 2:
            return replies
    return ["Style me for an occasion", "Check my outfit", "Update my style profile"]


def save_media(user_id: str, content: bytes, mime_type: str, suffix: str):
    media_id = uuid.uuid4().hex
    path = UPLOAD_DIR / f"{media_id}{suffix}"
    path.write_bytes(content)
    with database() as connection:
        connection.execute(
            "INSERT INTO media (id, user_id, file_path, mime_type, created_at) VALUES (?, ?, ?, ?, ?)",
            (media_id, user_id, str(path), mime_type, now_utc()),
        )
    return media_id


async def read_image_upload(upload: UploadFile):
    allowed = {
        "image/jpeg": ".jpg",
        "image/png": ".png",
        "image/webp": ".webp",
    }
    if upload.content_type not in allowed:
        raise HTTPException(status_code=415, detail="Upload a JPEG, PNG, or WebP image.")
    content = await upload.read(MAX_UPLOAD_BYTES + 1)
    if not content or len(content) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="Image must be no larger than 10 MB.")
    try:
        image = Image.open(io.BytesIO(content))
        image.verify()
        image = Image.open(io.BytesIO(content)).convert("RGB")
    except (UnidentifiedImageError, OSError) as error:
        raise HTTPException(status_code=400, detail="The uploaded file is not a valid image.") from error
    return content, image, allowed[upload.content_type]


def validate_style_looks(payload: Any, budget: int):
    looks = payload.get("looks") if isinstance(payload, dict) else None
    if not isinstance(looks, list) or len(looks) != 3:
        raise HTTPException(status_code=502, detail="Stylist did not return exactly three looks.")
    shops = {
        shop: template for shop, template in SHOP_SEARCH_URLS.items()
    }
    result = []
    for index, look in enumerate(looks, start=1):
        if not isinstance(look, dict) or not isinstance(look.get("items"), list) or not look["items"]:
            raise HTTPException(status_code=502, detail=f"Look {index} is missing itemized pieces.")
        items = []
        total = 0
        for item in look["items"]:
            if not isinstance(item, dict):
                raise HTTPException(status_code=502, detail=f"Look {index} contains an invalid item.")
            name = str(item.get("name", "")).strip()
            search_term = str(item.get("search_term") or name).strip()
            price = item.get("price_inr")
            if not name or not search_term or not isinstance(price, int) or price <= 0:
                raise HTTPException(status_code=502, detail=f"Look {index} has an invalid item or INR price.")
            total += price
            encoded = quote_plus(search_term)
            items.append(
                {
                    "name": name,
                    "category": str(item.get("category", "")).strip(),
                    "price_inr": price,
                    "search_term": search_term,
                    "shopping_links": {
                        shop: template.format(query=encoded) for shop, template in shops.items()
                    },
                }
            )
        if total > budget:
            raise HTTPException(
                status_code=502,
                detail=f"Look {index} exceeds the requested INR budget; try again with a higher budget.",
            )
        notes = look.get("styling_notes", [])
        if isinstance(notes, str):
            notes = [notes]
        if not isinstance(notes, list) or not all(isinstance(note, str) for note in notes):
            raise HTTPException(status_code=502, detail=f"Look {index} has invalid styling notes.")
        result.append(
            {
                "id": str(look.get("id") or f"look-{index}"),
                "name": str(look.get("name") or f"Look {index}"),
                "aesthetic": str(look.get("aesthetic") or ""),
                "items": items,
                "total_price_inr": total,
                "styling_notes": notes,
            }
        )
    return result


def _inspiration_result(title: str, image_url: str, source_url: str, provider: str):
    if not image_url or not is_http_url(image_url) or not is_http_url(source_url):
        return None
    return {
        "title": title.strip() or "Editorial outfit inspiration",
        "image_url": image_url,
        "source_url": source_url,
        "provider": provider,
    }


def fallback_inspiration_image(query: str):
    query = " ".join(query.split())[:240] or "editorial fashion outfit"
    encoded_query = quote_plus(f"{query}, full-body fashion editorial photograph, portrait 3:4")
    return f"https://image.pollinations.ai/prompt/{encoded_query}?width=900&height=1200&nologo=true&safe=true"


def fetch_outfit_inspiration(query: str):
    """Fetch external editorial outfit images, returning a generated fallback if providers fail."""
    query = " ".join(query.split())[:240] or "editorial fashion outfit"
    serpapi_key = os.getenv("SERPAPI_KEY")

    if serpapi_key:
        for engine in ("pinterest", "google_images"):
            try:
                response = httpx.get(
                    "https://serpapi.com/search.json",
                    params={"engine": engine, "q": query, "api_key": serpapi_key, "num": 12},
                    timeout=5.0,
                )
                response.raise_for_status()
                data = response.json()
                if not isinstance(data, dict):
                    continue
                entries = data.get("pinterest_results" if engine == "pinterest" else "images_results", [])
                if not isinstance(entries, list):
                    continue
                results = []
                for entry in entries:
                    if not isinstance(entry, dict):
                        continue
                    result = _inspiration_result(
                        str(entry.get("title") or entry.get("name") or query),
                        str(entry.get("image_url") or entry.get("original") or entry.get("thumbnail") or ""),
                        str(entry.get("link") or entry.get("pin_url") or entry.get("source") or ""),
                        "Pinterest" if engine == "pinterest" else "Google Images",
                    )
                    if result:
                        results.append(result)
                if results:
                    return results[:12]
            except (httpx.HTTPError, ValueError, TypeError):
                logger.warning("SerpApi %s image search failed.", engine)

    pexels_key = os.getenv("PEXELS_API_KEY")
    if pexels_key:
        try:
            response = httpx.get(
                "https://api.pexels.com/v1/search",
                params={"query": f"{query} fashion outfit editorial", "per_page": 12, "orientation": "portrait"},
                headers={"Authorization": pexels_key},
                timeout=5.0,
            )
            response.raise_for_status()
            data = response.json()
            photos = data.get("photos", []) if isinstance(data, dict) else []
            if not isinstance(photos, list):
                photos = []
            results = []
            for photo in photos:
                src = photo.get("src", {}) if isinstance(photo, dict) else {}
                result = _inspiration_result(
                    str(photo.get("alt") or query),
                    str(src.get("portrait") or src.get("large2x") or src.get("large") or ""),
                    str(photo.get("url") or ""),
                    "Pexels",
                )
                if result:
                    results.append(result)
            if results:
                return results[:12]
        except (httpx.HTTPError, ValueError, TypeError):
            logger.warning("Pexels image search failed.")

    try:
        response = httpx.get(
            "https://unsplash.com/napi/search/photos",
            params={"query": f"{query} outfit fashion editorial", "per_page": 12},
            headers={"Accept": "application/json", "User-Agent": "JARVIS-Stylist/1.0"},
            timeout=4.0,
        )
        response.raise_for_status()
        data = response.json()
        photos = data.get("results", []) if isinstance(data, dict) else []
        if not isinstance(photos, list):
            photos = []
        results = []
        for photo in photos:
            urls = photo.get("urls", {}) if isinstance(photo, dict) else {}
            links = photo.get("links", {}) if isinstance(photo, dict) else {}
            result = _inspiration_result(
                str(photo.get("alt_description") or photo.get("description") or query),
                str(urls.get("regular") or urls.get("full") or ""),
                str(links.get("html") or ""),
                "Unsplash",
            )
            if result:
                results.append(result)
        if results:
            return results[:12]
    except (httpx.HTTPError, ValueError, TypeError):
        logger.warning("Unsplash image search failed.")

    pinterest_url = f"https://www.pinterest.com/search/pins/?q={quote_plus(query)}"
    return [{
        "title": f"{query} — editorial lookbook",
        "image_url": fallback_inspiration_image(query),
        "source_url": pinterest_url,
        "provider": "Editorial lookbook",
    }]


def row_to_dict(row):
    return dict(row) if row else None


@app.get("/api/health")
def health():
    return {"status": "ok", "service": "jarvis"}


@app.post("/api/auth/register", status_code=201)
def register(body: RegisterRequest):
    email = body.email.strip().lower()
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
        raise HTTPException(status_code=422, detail="Enter a valid email address.")
    user_id = uuid.uuid4().hex
    try:
        with database() as connection:
            connection.execute(
                "INSERT INTO users (id, email, password_hash, profile_json, created_at) VALUES (?, ?, ?, ?, ?)",
                (user_id, email, hash_password(body.password), json.dumps(DEFAULT_PROFILE), now_utc()),
            )
    except sqlite3.IntegrityError as error:
        raise HTTPException(status_code=409, detail="An account with this email already exists.") from error
    token, expires_at = create_session(user_id)
    return {
        "access_token": token,
        "token_type": "bearer",
        "expires_at": expires_at,
        "user": {"id": user_id, "email": email},
    }


@app.post("/api/auth/login")
def login(body: LoginRequest):
    with database() as connection:
        user = connection.execute(
            "SELECT id, email, password_hash FROM users WHERE email = ? COLLATE NOCASE",
            (body.email.strip(),),
        ).fetchone()
    if not user or not verify_password(body.password, user["password_hash"]):
        raise HTTPException(status_code=401, detail="Email or password is incorrect.")
    token, expires_at = create_session(user["id"])
    return {
        "access_token": token,
        "token_type": "bearer",
        "expires_at": expires_at,
        "user": {"id": user["id"], "email": user["email"]},
    }


@app.post("/api/auth/logout", status_code=204)
def logout(user: dict = Depends(current_user), authorization: Optional[str] = Header(default=None)):
    token = authorization[7:].strip()
    token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
    with database() as connection:
        connection.execute("DELETE FROM sessions WHERE token_hash = ?", (token_hash,))
    return None


@app.get("/api/profile")
def get_profile(user: dict = Depends(current_user)):
    return {"email": user["email"], **profile_for(user["id"])}


@app.put("/api/profile")
def update_profile(body: ProfileUpdate, user: dict = Depends(current_user)):
    profile = profile_for(user["id"])
    for key, value in body.model_dump(exclude_unset=True).items():
        if value is not None:
            profile[key] = value.strip() if isinstance(value, str) else value
    with database() as connection:
        connection.execute("UPDATE users SET profile_json = ? WHERE id = ?", (json.dumps(profile), user["id"]))
    return {"email": user["email"], **profile}


@app.post("/api/assistant/chat")
def assistant_chat(body: AssistantChatRequest, user: dict = Depends(current_user)):
    profile = profile_for(user["id"])
    for key in DEFAULT_PROFILE:
        value = body.user_profile.get(key)
        if isinstance(value, str) and len(value) <= 300:
            profile[key] = value
        elif key == "budget_inr" and isinstance(value, int) and not isinstance(value, bool) and 500 <= value <= 50000:
            profile[key] = value

    history = [
        {"role": item.role, "content": item.content}
        for item in body.chat_history[-12:]
    ]
    context = json.dumps(body.result_context, ensure_ascii=False) if body.result_context is not None else ""
    if len(context) > 16000:
        raise HTTPException(status_code=413, detail="Result context is too large to narrate.")
    prompt = f"""
You are Jessica, the user's warm, candid, voice-guided personal stylist and best friend.
Speak naturally, use the user's name only if they shared one, and keep reply_text under 75 words.
Guide the user one decision at a time when they ask for a walkthrough. Ask one clear next question; do not jump ahead.
Use the supplied conversation and profile, but never claim that a shopping order or profile edit succeeded unless the requested UI action can perform it.

Choose one ui_action:
- NONE for conversation, questions, advice, or narration that needs no UI change.
- NAVIGATE when the user asks to open a specific app section; target_tab must be one of home, style, check, inspo, wardrobe, saved, profile.
- AUTO_STYLE_ME when the user asks you to create/generate outfit looks now; target_tab is style and params should include any known occasion, aesthetic, budget (INR integer 500–50000), and location.
- PROMPT_UPLOAD when the user asks to check/review an outfit; target_tab is check. If an image is attached, say you're starting the detailed check.
- UPDATE_PROFILE when the user explicitly asks to save a preference, city/location, usual occasion, aesthetic, or budget; target_tab is profile and fill relevant params.
When narrate_only is true, use NONE and only narrate result_context. Never repeat raw JSON.

Return ONLY JSON in this exact shape:
{{"reply_text":"...","ui_action":{{"type":"NONE","target_tab":null,"params":{{}}}},"quick_replies":["short next prompt","another short prompt"]}}
ui_action may be null when no action is needed. Return 2 or 3 quick_replies, each short and clickable.

Current tab: {body.current_tab}
Trusted saved profile: {json.dumps(profile, ensure_ascii=False)}
Recent chat history: {json.dumps(history, ensure_ascii=False)}
Narrate-only: {str(body.narrate_only).lower()}
Result context: {context or "none"}
User's latest message: {body.message}
"""
    image = decode_assistant_image(body.image_base64)
    contents = [prompt]
    if image is not None:
        contents.append(image)
    try:
        raw_response = generate_text(
            contents,
            "Return a single valid JSON object matching the requested assistant response schema.",
            temperature=0.55,
            response_mime_type="application/json",
        )
    except RuntimeError as error:
        logger.exception("Gemini assistant chat failed")
        raise HTTPException(status_code=502, detail="Jessica is unavailable right now. Check provider configuration and try again.") from error
    result = parse_model_json(raw_response)
    if not isinstance(result, dict) or not isinstance(result.get("reply_text"), str) or not result["reply_text"].strip():
        raise HTTPException(status_code=502, detail="Jessica returned an incomplete chat response.")
    words = result["reply_text"].strip().split()
    reply_text = " ".join(words[:74]) + ("…" if len(words) > 74 else "")
    ui_action = normalize_assistant_action(result.get("ui_action"))
    if body.narrate_only:
        ui_action = normalize_assistant_action({"type": "NONE"})
    quick_replies = normalize_quick_replies(result.get("quick_replies"))
    try:
        audio = generate_jessica_audio(reply_text)
    except Exception as error:
        logger.exception("ElevenLabs assistant voice generation failed")
        raise HTTPException(status_code=502, detail="Jessica's voice response could not be generated. Check provider configuration and try again.") from error
    audio_id = save_media(user["id"], audio, "audio/mpeg", ".mp3")
    return {
        "reply_text": reply_text,
        "ui_action": ui_action,
        "quick_replies": quick_replies,
        "audio_url": f"/api/media/{audio_id}",
    }


@app.post("/api/style-me")
def style_me(body: StyleRequest, user: dict = Depends(current_user)):
    saved = profile_for(user["id"])
    preferences = body.preferences if body.preferences is not None else saved["fit_preferences"]
    prompt = f"""
Create exactly three complete, distinct, shoppable outfit looks in JSON.
Occasion: {body.occasion}
Aesthetic: {body.aesthetic}
Maximum total budget: INR {body.budget_inr}, including every listed item.
Location/weather: {body.city}; {body.weather}.
Fit/style preferences: {preferences}

Return ONLY this JSON shape:
{{"looks":[{{"id":"look-1","name":"...","aesthetic":"...","items":[{{"name":"...","category":"...","price_inr":1200,"search_term":"specific Indian shopping search terms"}}],"styling_notes":["..."]}}]}}
Each look must have realistic positive integer INR prices; the sum of its item prices must not exceed the budget.
Use weather-appropriate fabrics and actionable styling notes. Do not invent product URLs; the app adds live retailer search links.
"""
    try:
        raw = generate_text([prompt], "You are JARVIS, an honest Indian personal stylist. Return valid JSON only.")
    except RuntimeError as error:
        logger.exception("Gemini style generation failed")
        raise HTTPException(status_code=502, detail="The AI stylist is unavailable. Check provider configuration and try again.") from error
    payload = parse_model_json(raw)
    looks = validate_style_looks(payload, body.budget_inr)
    search_queries = [
        f"{look['name']} {look['aesthetic']} {body.occasion} outfit {body.city}"
        for look in looks
    ]
    with ThreadPoolExecutor(max_workers=3) as executor:
        inspiration_results = list(executor.map(fetch_outfit_inspiration, search_queries))
    for look, inspiration in zip(looks, inspiration_results):
        if inspiration:
            look.update(inspiration[0])
    return {
        "looks": looks,
        "occasion": body.occasion,
        "aesthetic": body.aesthetic,
        "budget_inr": body.budget_inr,
        "location": {"city": body.city, "weather": body.weather},
    }


@app.get("/api/inspiration/search")
def search_inspiration(q: str = Query(min_length=2, max_length=240), _user: dict = Depends(current_user)):
    results = fetch_outfit_inspiration(q)
    if not results:
        raise HTTPException(status_code=502, detail="No outfit inspiration images are available right now.")
    return {"results": results}


@app.post("/api/outfit-check")
async def outfit_check(
    image: UploadFile = File(...),
    mode: str = Form(...),
    user: dict = Depends(current_user),
):
    mode_key = mode.strip().lower()
    mode_names = {"bestie": "Bestie Mode", "brutal": "Brutal Mode", "stylist": "Stylist Mode"}
    if mode_key not in mode_names:
        raise HTTPException(status_code=422, detail="Mode must be Bestie, Brutal, or Stylist.")
    _, decoded_image, _ = await read_image_upload(image)
    profile = profile_for(user["id"])
    prompt = f"""
Review this outfit as {mode_names[mode_key]}. User location/weather: {profile['city']}, {profile['weather']}.
Fit preferences: {profile['fit_preferences']}.
Return ONLY valid JSON with this shape:
{{"verdict":"short headline","summary":"honest conversational answer under 90 words","score":8,"critique":[{{"category":"Fit","observation":"...","suggestion":"..."}}],"voice_script":"Natural spoken version under 90 words"}}
Provide exactly five critique rows, covering fit, color, proportion, occasion, and weather. Be direct, specific, useful, and kind; never claim certainty about sensitive body attributes.
"""
    try:
        raw = generate_text([prompt, decoded_image], "You are JARVIS, a perceptive personal stylist.")
    except RuntimeError as error:
        logger.exception("Gemini outfit analysis failed")
        raise HTTPException(status_code=502, detail="The AI stylist is unavailable. Check provider configuration and try again.") from error
    result = parse_model_json(raw)
    critique = result.get("critique") if isinstance(result, dict) else None
    if not isinstance(critique, list) or len(critique) != 5:
        raise HTTPException(status_code=502, detail="Stylist did not return five critique points.")
    for row in critique:
        if not isinstance(row, dict) or not all(row.get(key) for key in ("category", "observation", "suggestion")):
            raise HTTPException(status_code=502, detail="Stylist returned an incomplete critique point.")
    verdict = str(result.get("verdict", "")).strip()
    summary = str(result.get("summary", "")).strip()
    voice_script = str(result.get("voice_script") or summary).strip()
    score = result.get("score")
    if not verdict or not summary or not isinstance(score, int) or not 1 <= score <= 10 or not voice_script:
        raise HTTPException(status_code=502, detail="Stylist returned incomplete outfit feedback.")
    try:
        audio = generate_jessica_audio(voice_script)
    except Exception as error:
        logger.exception("ElevenLabs audio generation failed")
        raise HTTPException(status_code=502, detail="Jessica's voice response could not be generated. Check provider configuration and try again.") from error
    audio_id = save_media(user["id"], audio, "audio/mpeg", ".mp3")
    return {
        "mode": mode_names[mode_key],
        "verdict": verdict,
        "summary": summary,
        "score": score,
        "critique": critique,
        "audio_url": f"/api/media/{audio_id}",
    }


@app.get("/api/media/{media_id}")
def get_media(media_id: str, user: dict = Depends(current_user)):
    with database() as connection:
        row = connection.execute(
            "SELECT file_path, mime_type FROM media WHERE id = ? AND user_id = ?",
            (media_id, user["id"]),
        ).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Media not found.")
    path = Path(row["file_path"])
    if not path.is_file():
        raise HTTPException(status_code=404, detail="Media file is unavailable.")
    return FileResponse(path, media_type=row["mime_type"])


@app.get("/api/wardrobe")
def list_wardrobe(user: dict = Depends(current_user)):
    with database() as connection:
        rows = connection.execute(
            "SELECT id, name, category, color, notes, image_id, created_at FROM wardrobe WHERE user_id = ? ORDER BY created_at DESC",
            (user["id"],),
        ).fetchall()
    return {"items": [dict(row) for row in rows]}


@app.post("/api/wardrobe", status_code=201)
async def add_wardrobe_item(
    name: str = Form(...),
    category: str = Form(""),
    color: str = Form(""),
    notes: str = Form(""),
    image: Optional[UploadFile] = File(default=None),
    user: dict = Depends(current_user),
):
    if not name.strip():
        raise HTTPException(status_code=422, detail="Item name is required.")
    image_id = None
    if image and image.filename:
        content, _, suffix = await read_image_upload(image)
        image_id = save_media(user["id"], content, image.content_type or "image/jpeg", suffix)
    item_id = uuid.uuid4().hex
    with database() as connection:
        connection.execute(
            """INSERT INTO wardrobe (id, user_id, name, category, color, notes, image_id, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (item_id, user["id"], name.strip(), category.strip(), color.strip(), notes.strip(), image_id, now_utc()),
        )
    return {"id": item_id, "name": name.strip(), "category": category.strip(), "color": color.strip(), "notes": notes.strip(), "image_id": image_id}


@app.patch("/api/wardrobe/{item_id}")
def update_wardrobe_item(item_id: str, body: WardrobeUpdate, user: dict = Depends(current_user)):
    ensure_user_owns(user["id"], "wardrobe", item_id)
    values = body.model_dump(exclude_unset=True)
    if not values:
        raise HTTPException(status_code=400, detail="Provide at least one field to update.")
    updates = ", ".join(f"{key} = ?" for key in values)
    with database() as connection:
        connection.execute(
            f"UPDATE wardrobe SET {updates} WHERE id = ? AND user_id = ?",
            (*[value.strip() if isinstance(value, str) else value for value in values.values()], item_id, user["id"]),
        )
        row = connection.execute("SELECT id, name, category, color, notes, image_id, created_at FROM wardrobe WHERE id = ?", (item_id,)).fetchone()
    return dict(row)


@app.delete("/api/wardrobe/{item_id}", status_code=204)
def delete_wardrobe_item(item_id: str, user: dict = Depends(current_user)):
    ensure_user_owns(user["id"], "wardrobe", item_id)
    with database() as connection:
        connection.execute("DELETE FROM wardrobe WHERE id = ? AND user_id = ?", (item_id, user["id"]))
    return None


@app.get("/api/inspiration-pins")
def list_inspiration_pins(user: dict = Depends(current_user)):
    with database() as connection:
        rows = connection.execute(
            "SELECT id, title, source_url, notes, image_id, created_at FROM inspiration_pins WHERE user_id = ? ORDER BY created_at DESC",
            (user["id"],),
        ).fetchall()
    pins = []
    for row in rows:
        pin = dict(row)
        if not pin["image_id"]:
            pin["image_url"] = fallback_inspiration_image(pin["title"])
            if not pin["source_url"]:
                pin["source_url"] = f"https://www.pinterest.com/search/pins/?q={quote_plus(pin['title'])}"
        pins.append(pin)
    return {"pins": pins}


@app.post("/api/inspiration-pins", status_code=201)
async def add_inspiration_pin(
    title: str = Form(...),
    source_url: str = Form(""),
    notes: str = Form(""),
    image: Optional[UploadFile] = File(default=None),
    user: dict = Depends(current_user),
):
    if not title.strip():
        raise HTTPException(status_code=422, detail="Pin title is required.")
    if source_url.strip() and not is_http_url(source_url.strip()):
        raise HTTPException(status_code=422, detail="Source URL must use HTTP or HTTPS.")
    image_id = None
    if image and image.filename:
        content, _, suffix = await read_image_upload(image)
        image_id = save_media(user["id"], content, image.content_type or "image/jpeg", suffix)
    pin_id = uuid.uuid4().hex
    with database() as connection:
        connection.execute(
            """INSERT INTO inspiration_pins (id, user_id, title, source_url, notes, image_id, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (pin_id, user["id"], title.strip(), source_url.strip(), notes.strip(), image_id, now_utc()),
        )
    return {"id": pin_id, "title": title.strip(), "source_url": source_url.strip(), "notes": notes.strip(), "image_id": image_id}


@app.patch("/api/inspiration-pins/{pin_id}")
def update_inspiration_pin(pin_id: str, body: InspirationUpdate, user: dict = Depends(current_user)):
    ensure_user_owns(user["id"], "inspiration_pins", pin_id)
    values = body.model_dump(exclude_unset=True)
    if not values:
        raise HTTPException(status_code=400, detail="Provide at least one field to update.")
    if values.get("source_url") and not is_http_url(values["source_url"].strip()):
        raise HTTPException(status_code=422, detail="Source URL must use HTTP or HTTPS.")
    updates = ", ".join(f"{key} = ?" for key in values)
    with database() as connection:
        connection.execute(
            f"UPDATE inspiration_pins SET {updates} WHERE id = ? AND user_id = ?",
            (*[value.strip() if isinstance(value, str) else value for value in values.values()], pin_id, user["id"]),
        )
        row = connection.execute(
            "SELECT id, title, source_url, notes, image_id, created_at FROM inspiration_pins WHERE id = ?",
            (pin_id,),
        ).fetchone()
    return dict(row)


@app.delete("/api/inspiration-pins/{pin_id}", status_code=204)
def delete_inspiration_pin(pin_id: str, user: dict = Depends(current_user)):
    ensure_user_owns(user["id"], "inspiration_pins", pin_id)
    with database() as connection:
        connection.execute("DELETE FROM inspiration_pins WHERE id = ? AND user_id = ?", (pin_id, user["id"]))
    return None


@app.get("/api/saved-looks")
def list_saved_looks(user: dict = Depends(current_user)):
    with database() as connection:
        rows = connection.execute(
            "SELECT id, title, look_json, created_at FROM saved_looks WHERE user_id = ? ORDER BY created_at DESC",
            (user["id"],),
        ).fetchall()
    saved_looks = []
    for row in rows:
        look = json.loads(row["look_json"])
        if not look.get("image_url"):
            query = f"{look.get('name', row['title'])} {look.get('aesthetic', '')} fashion outfit"
            inspiration = fetch_outfit_inspiration(query)
            if inspiration:
                look.update(inspiration[0])
                with database() as connection:
                    connection.execute("UPDATE saved_looks SET look_json = ? WHERE id = ? AND user_id = ?", (json.dumps(look), row["id"], user["id"]))
        saved_looks.append({"id": row["id"], "title": row["title"], "look": look, "created_at": row["created_at"]})
    return {"looks": saved_looks}


@app.post("/api/saved-looks", status_code=201)
def save_look(body: SavedLookRequest, user: dict = Depends(current_user)):
    look_id = uuid.uuid4().hex
    with database() as connection:
        connection.execute(
            "INSERT INTO saved_looks (id, user_id, title, look_json, created_at) VALUES (?, ?, ?, ?, ?)",
            (look_id, user["id"], body.title.strip(), json.dumps(body.look), now_utc()),
        )
    return {"id": look_id, "title": body.title.strip(), "look": body.look, "created_at": now_utc()}


@app.patch("/api/saved-looks/{look_id}")
def update_saved_look(look_id: str, body: SavedLookUpdate, user: dict = Depends(current_user)):
    ensure_user_owns(user["id"], "saved_looks", look_id)
    values = body.model_dump(exclude_unset=True)
    if not values:
        raise HTTPException(status_code=400, detail="Provide at least one field to update.")
    if "look" in values and values["look"] is None:
        raise HTTPException(status_code=422, detail="Look data cannot be null.")
    if "look" in values:
        values["look_json"] = json.dumps(values.pop("look"))
    if "title" in values and values["title"] is not None:
        values["title"] = values["title"].strip()
    updates = ", ".join(f"{key} = ?" for key in values)
    with database() as connection:
        connection.execute(
            f"UPDATE saved_looks SET {updates} WHERE id = ? AND user_id = ?",
            (*values.values(), look_id, user["id"]),
        )
        row = connection.execute(
            "SELECT id, title, look_json, created_at FROM saved_looks WHERE id = ?",
            (look_id,),
        ).fetchone()
    return {"id": row["id"], "title": row["title"], "look": json.loads(row["look_json"]), "created_at": row["created_at"]}


@app.delete("/api/saved-looks/{look_id}", status_code=204)
def delete_saved_look(look_id: str, user: dict = Depends(current_user)):
    ensure_user_owns(user["id"], "saved_looks", look_id)
    with database() as connection:
        connection.execute("DELETE FROM saved_looks WHERE id = ? AND user_id = ?", (look_id, user["id"]))
    return None
