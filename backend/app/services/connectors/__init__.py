"""Optional school connectors: import answers from Google Classroom or Microsoft Teams and send grades back."""
from typing import Dict

from backend.app.services.connectors.base import BaseConnector
from backend.app.services.connectors.google_classroom import GoogleClassroomConnector
from backend.app.services.connectors.microsoft_teams import MicrosoftTeamsConnector

CONNECTORS: Dict[str, BaseConnector] = {
    c.provider: c for c in (GoogleClassroomConnector(), MicrosoftTeamsConnector())
}


def get_connector(provider: str) -> BaseConnector:
    return CONNECTORS[provider]
