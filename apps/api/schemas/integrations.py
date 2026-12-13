"""Notification ack schemas."""

from pydantic import BaseModel


class NotificationAckOut(BaseModel):
    received: int
    duplicates: int
