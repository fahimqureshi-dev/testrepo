"""Instagram Graph API client for messaging."""
import httpx
from typing import Optional

GRAPH_URL = "https://graph.facebook.com/v20.0"


class InstagramClient:
    def __init__(self, access_token: str, page_id: str):
        self.access_token = access_token
        self.page_id = page_id
        self._http = httpx.AsyncClient(timeout=30)

    async def _get(self, path: str, **params) -> dict:
        params["access_token"] = self.access_token
        r = await self._http.get(f"{GRAPH_URL}/{path}", params=params)
        r.raise_for_status()
        return r.json()

    async def _post(self, path: str, payload: dict) -> dict:
        payload["access_token"] = self.access_token
        r = await self._http.post(f"{GRAPH_URL}/{path}", json=payload)
        r.raise_for_status()
        return r.json()

    async def get_conversations(self) -> list[dict]:
        """Return all Instagram DM conversations for the page."""
        data = await self._get(
            f"{self.page_id}/conversations",
            platform="instagram",
            fields="id,updated_time,participants",
        )
        return data.get("data", [])

    async def get_messages(self, conversation_id: str) -> list[dict]:
        """Return messages in a conversation, newest first."""
        data = await self._get(
            f"{conversation_id}/messages",
            fields="id,message,from,created_time",
        )
        return data.get("data", [])

    async def get_user_profile(self, instagram_scoped_id: str) -> dict:
        """Return name and profile pic for an Instagram user."""
        try:
            return await self._get(
                instagram_scoped_id,
                fields="name,profile_pic",
            )
        except httpx.HTTPStatusError:
            return {"id": instagram_scoped_id, "name": "Unknown"}

    async def send_message(self, recipient_id: str, text: str) -> dict:
        """Send a text reply to an Instagram user."""
        return await self._post(
            f"{self.page_id}/messages",
            {
                "recipient": {"id": recipient_id},
                "message": {"text": text},
                "messaging_type": "RESPONSE",
            },
        )

    async def close(self):
        await self._http.aclose()
