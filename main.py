"""FastAPI backend for the Instagram inbox application."""
import os
import secrets
from typing import Optional

import anthropic
import httpx
from dotenv import load_dotenv
from fastapi import Cookie, FastAPI, HTTPException, Request, Response
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel

from ai_assistant import suggest_reply
from instagram_client import InstagramClient

load_dotenv()

META_APP_ID = os.environ["META_APP_ID"]
META_APP_SECRET = os.environ["META_APP_SECRET"]
META_REDIRECT_URI = os.environ["META_REDIRECT_URI"]
ANTHROPIC_API_KEY = os.environ["ANTHROPIC_API_KEY"]
SESSION_SECRET = os.getenv("SESSION_SECRET", secrets.token_hex(32))

GRAPH_URL = "https://graph.facebook.com/v20.0"
META_AUTH_URL = "https://www.facebook.com/v20.0/dialog/oauth"
META_TOKEN_URL = "https://graph.facebook.com/v20.0/oauth/access_token"

# Permissions required for Instagram messaging
SCOPES = "pages_manage_metadata,pages_messaging,instagram_manage_messages,instagram_basic"

app = FastAPI(title="Instagram Inbox")
templates = Jinja2Templates(directory="templates")

# In-memory session store (use Redis for production)
_sessions: dict[str, dict] = {}

anthropic_client = anthropic.AsyncAnthropic(api_key=ANTHROPIC_API_KEY)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _session(session_id: Optional[str]) -> Optional[dict]:
    if session_id and session_id in _sessions:
        return _sessions[session_id]
    return None


def _get_instagram_client(session_id: Optional[str]) -> InstagramClient:
    sess = _session(session_id)
    if not sess:
        raise HTTPException(status_code=401, detail="Not authenticated")
    return InstagramClient(sess["access_token"], sess["page_id"])


# ---------------------------------------------------------------------------
# Auth routes
# ---------------------------------------------------------------------------

@app.get("/", response_class=HTMLResponse)
async def root(request: Request, session_id: Optional[str] = Cookie(None)):
    sess = _session(session_id)
    return templates.TemplateResponse("index.html", {"request": request, "authenticated": bool(sess)})


@app.get("/auth/login")
async def login():
    state = secrets.token_urlsafe(16)
    url = (
        f"{META_AUTH_URL}"
        f"?client_id={META_APP_ID}"
        f"&redirect_uri={META_REDIRECT_URI}"
        f"&scope={SCOPES}"
        f"&response_type=code"
        f"&state={state}"
    )
    return RedirectResponse(url)


@app.get("/auth/callback")
async def auth_callback(code: str, response: Response):
    async with httpx.AsyncClient() as http:
        # Exchange code for short-lived token
        token_resp = await http.get(
            META_TOKEN_URL,
            params={
                "client_id": META_APP_ID,
                "client_secret": META_APP_SECRET,
                "redirect_uri": META_REDIRECT_URI,
                "code": code,
            },
        )
        token_resp.raise_for_status()
        token_data = token_resp.json()
        short_token = token_data["access_token"]

        # Exchange for long-lived token
        ll_resp = await http.get(
            f"{GRAPH_URL}/oauth/access_token",
            params={
                "grant_type": "fb_exchange_token",
                "client_id": META_APP_ID,
                "client_secret": META_APP_SECRET,
                "fb_exchange_token": short_token,
            },
        )
        ll_resp.raise_for_status()
        long_token = ll_resp.json()["access_token"]

        # Fetch the connected Facebook Pages
        pages_resp = await http.get(
            f"{GRAPH_URL}/me/accounts",
            params={"access_token": long_token, "fields": "id,name,access_token"},
        )
        pages_resp.raise_for_status()
        pages = pages_resp.json().get("data", [])

    if not pages:
        raise HTTPException(status_code=400, detail="No Facebook Pages found. Connect a Page to your Instagram account.")

    # Use the first page (UI can let user choose later)
    page = pages[0]

    session_id = secrets.token_urlsafe(32)
    _sessions[session_id] = {
        "access_token": page["access_token"],
        "page_id": page["id"],
        "page_name": page["name"],
    }

    resp = RedirectResponse(url="/inbox")
    resp.set_cookie("session_id", session_id, httponly=True, samesite="lax")
    return resp


@app.get("/auth/logout")
async def logout(response: Response, session_id: Optional[str] = Cookie(None)):
    if session_id and session_id in _sessions:
        del _sessions[session_id]
    resp = RedirectResponse(url="/")
    resp.delete_cookie("session_id")
    return resp


# ---------------------------------------------------------------------------
# Inbox routes
# ---------------------------------------------------------------------------

@app.get("/inbox", response_class=HTMLResponse)
async def inbox(request: Request, session_id: Optional[str] = Cookie(None)):
    sess = _session(session_id)
    if not sess:
        return RedirectResponse(url="/")
    return templates.TemplateResponse("inbox.html", {"request": request, "page_name": sess["page_name"]})


# ---------------------------------------------------------------------------
# API routes (called by the frontend JS)
# ---------------------------------------------------------------------------

@app.get("/api/conversations")
async def api_conversations(session_id: Optional[str] = Cookie(None)):
    client = _get_instagram_client(session_id)
    try:
        conversations = await client.get_conversations()
        # Enrich with participant names
        enriched = []
        for conv in conversations:
            participants = conv.get("participants", {}).get("data", [])
            # Find the non-page participant (the customer)
            customer = next(
                (p for p in participants if p["id"] != _session(session_id)["page_id"]),
                participants[0] if participants else {"id": conv["id"], "name": "Unknown"},
            )
            enriched.append({
                "id": conv["id"],
                "updated_time": conv.get("updated_time"),
                "customer_id": customer["id"],
                "customer_name": customer.get("name", "Unknown"),
            })
        return enriched
    finally:
        await client.close()


@app.get("/api/conversations/{conversation_id}/messages")
async def api_messages(conversation_id: str, session_id: Optional[str] = Cookie(None)):
    client = _get_instagram_client(session_id)
    try:
        messages = await client.get_messages(conversation_id)
        return messages
    finally:
        await client.close()


class SendMessageRequest(BaseModel):
    recipient_id: str
    text: str


@app.post("/api/send")
async def api_send(body: SendMessageRequest, session_id: Optional[str] = Cookie(None)):
    client = _get_instagram_client(session_id)
    try:
        result = await client.send_message(body.recipient_id, body.text)
        return result
    finally:
        await client.close()


class SuggestRequest(BaseModel):
    messages: list[dict]  # [{"role": "user"|"assistant", "content": str}]


@app.post("/api/suggest")
async def api_suggest(body: SuggestRequest, session_id: Optional[str] = Cookie(None)):
    _get_instagram_client(session_id)  # ensure authenticated
    suggestion = await suggest_reply(body.messages, anthropic_client)
    return {"suggestion": suggestion}
